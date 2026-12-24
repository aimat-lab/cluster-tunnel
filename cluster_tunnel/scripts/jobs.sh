#!/usr/bin/env bash
# jobs.sh — ctun job-overview probe. Lists the user's Slurm jobs so `ctun jobs`
# can render them locally. Emits one pipe-delimited line per job on stdout:
#
#   <source>|<jobid>|<state>|<elapsed>|<timelimit>|<partition>|<nodes>|<submit>|<eligible>|<start>|<end>|<cpus>|<tres>|<name>
#
# Before the jobs comes one line `cluster|<ClusterName>`: Slurm's own name for
# the cluster, the same value jobs see as SLURM_CLUSTER_NAME. It is left out
# when `scontrol` cannot tell. If finished jobs were asked for but accounting
# failed, one line `accounting_error|<reason>` says why they are missing or
# incomplete.
#
# <source> is "active" for a live queue entry (running or pending, from squeue)
# or "done" for a finished job (from sacct accounting). "unfinished" is a job
# that accounting lists without an end: it only adds what squeue cannot tell to
# the queue's entry. The times are as Slurm prints them; <start> of a pending job
# is Slurm's estimate, or N/A while the scheduler has none. <tres> is what Slurm
# allocated, as in "cpu=8,gres/gpu=2". <eligible>, <end> and <tres> are empty for
# an active job. The job NAME is the LAST field on purpose: a Slurm job name may
# contain almost anything, so keeping it last means a stray delimiter in it can
# never shift the other columns (the caller splits with a bounded maxsplit).
# State can contain a space — "CANCELLED by 123" — but never a '|', so
# pipe-splitting stays correct.
#
# Only data lines go to stdout; every diagnostic goes to stderr, so the caller
# parses stdout cleanly. This mirrors the budget probe: the script is shipped
# over the live tunnel via `bash -s` and needs nothing installed on the cluster
# beyond Slurm's own client tools.
#
# Invoked by ctun as `bash -s -- <user> <since_minutes> [job_id...]`:
#   $1 = cluster username (empty -> resolved here via `id -un`)
#   $2 = minutes of finished-job history to include (0/empty -> none)
#   $3... = finished jobs to include in place of that history, however old;
#           an array's ID stands for all of its tasks
set -u
export LC_ALL=C   # locale-independent dates/numbers (e.g. never "2.000,0")

user="${1:-}"
[ -n "$user" ] || user="$(id -un 2>/dev/null || echo "${USER:-}")"
since_min="${2:-0}"
job_ids="$(IFS=,; echo "${*:3}")"

if ! command -v squeue >/dev/null 2>&1; then
    echo "squeue not found on this host (not a Slurm login node?)" >&2
    exit 3
fi

# Runs a Slurm client command, whose rows go to stdout. If it fails, `slurm_error`
# says why in one line; the warnings of a command that succeeds are dropped.
slurm_error=""
try_slurm() {
    local errors status
    # The rows go to stdout through descriptor 3; only stderr ends up in `errors`.
    { errors="$("$@" 2>&1 >&3)"; } 3>&1
    status=$?
    [ "$status" -eq 0 ] && return 0
    errors="${errors:-$1 exited with code $status}"
    slurm_error="${errors%%$'\n'*}"
    return "$status"
}

cluster="$(scontrol show config 2>/dev/null | sed -n 's/^ClusterName *= *//p' | head -n 1)"
[ -n "$cluster" ] && echo "cluster|$cluster"

# --- active jobs: running + pending, straight from the live queue ----------
# The literal "active|" prefix plus a trailing "%j" (name) keep every column
# positional. -h drops the header; -u <user> (not --me) works on older Slurm too.
if ! try_slurm squeue -u "$user" -h -o "active|%i|%T|%M|%l|%P|%D|%V||%S||%C||%j"; then
    echo "$slurm_error" >&2
    exit 1
fi

# --- finished and unfinished jobs: best-effort from accounting -------------
if [ -z "$job_ids" ]; then
    # A non-numeric / zero window means "active only" — skip accounting entirely.
    case "$since_min" in
        ''|*[!0-9]*) exit 0 ;;
        0) exit 0 ;;
    esac
fi
if ! command -v sacct >/dev/null 2>&1; then
    echo "accounting_error|sacct not found on this host"
    exit 0
fi

if [ -n "$job_ids" ]; then
    since_iso=""   # sorts before every end time, so the filter below keeps them all
    selection=(-j "$job_ids")
else
    now="$(date +%s)"
    since_epoch=$(( now - since_min * 60 ))
    since_iso="$(date -d "@${since_epoch}" +%Y-%m-%dT%H:%M:%S 2>/dev/null)" || since_iso=""
    if [ -z "$since_iso" ]; then
        echo "accounting_error|could not compute the start of the window"
        exit 0
    fi
    selection=(-S "$since_iso")
fi

# -X: one row per job (no steps). sacct prints the columns in the order of the
# output line, so awk only puts the <source> in front; $10 is End, which is
# "Unknown" or "None" while the job has not finished.
# Keep only finished jobs that actually ended at or after the window start: ISO
# times in one time zone sort as text. One `awk` reads them all, as a history can
# hold tens of thousands of jobs. JobID, not JobIDRaw: it names an array's task
# 123_4 as squeue does, which is how its record is found.
accounting_rows() {
    export SLURM_TIME_FORMAT=standard
    # The newline in front of the error ends a row that a dying sacct cut off.
    try_slurm sacct -u "$user" -X -n -P "${selection[@]}" \
        -o JobID,State,Elapsed,Timelimit,Partition,NNodes,Submit,Eligible,Start,End,NCPUS,AllocTRES,JobName ||
        printf '\naccounting_error|%s\n' "$slurm_error"
}

accounting_rows | awk -F '|' -v window_start="$since_iso" '
    $1 == "accounting_error"                       { print; next }
    $1 == ""                                       { next }
    $10 == "" || $10 == "Unknown" || $10 == "None" { print "unfinished|" $0; next }
    $10 >= window_start                            { print "done|" $0 }
'
exit 0
