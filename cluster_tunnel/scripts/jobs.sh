#!/usr/bin/env bash
# jobs.sh — ctun job-overview probe. Lists the user's Slurm jobs so `ctun jobs`
# can render them locally. Emits one pipe-delimited line per job on stdout:
#
#   <source>|<jobid>|<state>|<elapsed>|<timelimit>|<partition>|<nodes>|<start>|<name>
#
# Before the jobs comes one line `cluster|<ClusterName>`: Slurm's own name for
# the cluster, the same value jobs see as SLURM_CLUSTER_NAME. It is left out
# when `scontrol` cannot tell.
#
# <source> is "active" for a live queue entry (running or pending, from squeue)
# or "done" for a finished job (from sacct accounting). <start> is the
# start time as Slurm prints it; for a pending job it is Slurm's estimate, or
# N/A while the scheduler has none. The job NAME is
# the LAST field on purpose: a Slurm job name may contain almost anything, so
# keeping it last means a stray delimiter in it can never shift the other
# columns (the caller splits with a bounded maxsplit). State can contain a space
# — "CANCELLED by 123" — but never a '|', so pipe-splitting stays correct.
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

cluster="$(scontrol show config 2>/dev/null | sed -n 's/^ClusterName *= *//p' | head -n 1)"
[ -n "$cluster" ] && echo "cluster|$cluster"

# --- active jobs: running + pending, straight from the live queue ----------
# The literal "active|" prefix plus a trailing "%j" (name) keep every column
# positional. -h drops the header; -u <user> (not --me) works on older Slurm too.
squeue -u "$user" -h -o "active|%i|%T|%M|%l|%P|%D|%S|%j" 2>/dev/null

# --- finished jobs: best-effort from accounting ----------------------------
if [ -z "$job_ids" ]; then
    # A non-numeric / zero window means "active only" — skip accounting entirely.
    case "$since_min" in
        ''|*[!0-9]*) exit 0 ;;
        0) exit 0 ;;
    esac
fi
if ! command -v sacct >/dev/null 2>&1; then
    echo "sacct not available; finished jobs omitted" >&2
    exit 0
fi

if [ -n "$job_ids" ]; then
    since_iso=""   # sorts before every end time, so the loop below keeps them all
    selection=(-j "$job_ids")
else
    now="$(date +%s)"
    since_epoch=$(( now - since_min * 60 ))
    since_iso="$(date -d "@${since_epoch}" +%Y-%m-%dT%H:%M:%S 2>/dev/null)" || since_iso=""
    if [ -z "$since_iso" ]; then
        echo "could not compute finished-window start; recently-finished jobs omitted" >&2
        exit 0
    fi
    selection=(-S "$since_iso")
fi

# -X: one row per job (no steps). End is put first so the read below matches;
# End="Unknown"/"None" means the job has not finished (still running/pending) —
# squeue already covered it, so skip. Keep only jobs that actually ended at or
# after the window start: ISO times in one time zone sort as text, which saves
# starting `date` once per job. JobID, not JobIDRaw: it names an array's task
# 123_4 as squeue does, which is how its record is found.
SLURM_TIME_FORMAT=standard sacct -u "$user" -X -n -P "${selection[@]}" \
      -o End,JobID,State,Elapsed,Timelimit,Partition,NNodes,Start,JobName 2>/dev/null |
while IFS='|' read -r end jobid state elapsed timelimit partition nodes start name; do
    [ -n "$jobid" ] || continue
    case "$end" in ''|Unknown|None) continue ;; esac
    [[ "$end" < "$since_iso" ]] && continue
    printf 'done|%s|%s|%s|%s|%s|%s|%s|%s\n' \
        "$jobid" "$state" "$elapsed" "$timelimit" "$partition" "$nodes" "$start" "$name"
done
exit 0
