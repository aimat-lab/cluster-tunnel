"""Job overview: run the bundled ``jobs.sh`` probe over the tunnel and parse it.

``ctun jobs`` ships :data:`SCRIPT_PATH` to a cluster's login node via
``bash -s`` (see :func:`cluster_tunnel.ssh.feed_script`) and reads back one
pipe-delimited line per job. This module owns the wire format — the field order,
the split, and the active/finished ordering — so the CLI layer only renders.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path

from cluster_tunnel import constants, ssh
from cluster_tunnel.ssh import ConnSpec

PACKAGE_DIR = Path(__file__).parent

_SUBMITTED_JOB = re.compile(r"^Submitted batch job (\d+)", re.MULTILINE)

#: The bundled probe shipped over the tunnel; universal across Slurm clusters.
SCRIPT_PATH = PACKAGE_DIR / "scripts" / "jobs.sh"

#: Number of ``|``-separated columns each data line carries. The name is last,
#: so it is captured with ``split('|', _N_FIELDS - 1)`` and may itself contain
#: a stray ``|`` without shifting the earlier columns.
_N_FIELDS = 14

#: The probe's line naming the Slurm ClusterName: ``cluster|<name>``.
_CLUSTER_PREFIX = "cluster|"

#: The probe's line saying why finished jobs are missing: ``accounting_error|<reason>``.
_ACCOUNTING_ERROR_PREFIX = "accounting_error|"

#: What Slurm prints for a time it does not know.
_UNKNOWN_TIMES = ("Unknown", "None", "N/A")


@dataclass
class Job:
    """One Slurm job as reported by the probe."""

    source: str  # "active" (live queue) or "done" (finished)
    jobid: str
    state: str
    elapsed: str
    timelimit: str
    partition: str
    nodes: str
    start: str  # as Slurm prints it; for a pending job its estimate, or N/A
    name: str
    #: The fields below are "" when unknown. Times are the cluster's local time, as Slurm prints them.
    submit: str = ""
    eligible: str = ""  # when the job could start: its submit time, or later after a dependency or --begin
    end: str = ""
    cpus: str = ""
    gpus: str = ""

    @property
    def active(self) -> bool:
        return self.source == "active"

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Overview:
    """What the probe reports for one cluster."""

    #: Slurm's ``ClusterName`` (what jobs see as ``SLURM_CLUSTER_NAME``); ``None`` if unknown.
    slurm_cluster: str | None
    jobs: list[Job]
    #: Why finished jobs are missing or incomplete; ``None`` if they were read or not asked for.
    accounting_error: str | None = None


def submitted_job_ids(output: str) -> list[str]:
    """The job IDs of every ``Submitted batch job <N>`` line in ``output``."""
    return _SUBMITTED_JOB.findall(output)


def parse_cluster_name(lines: list[str]) -> str | None:
    """The ClusterName from the probe's ``cluster|<name>`` line, or ``None`` without one."""
    return _text_after(_CLUSTER_PREFIX, lines)


def parse_accounting_error(lines: list[str]) -> str | None:
    """The reason from the probe's ``accounting_error|<reason>`` line, or ``None`` without one."""
    return _text_after(_ACCOUNTING_ERROR_PREFIX, lines)


def _text_after(prefix: str, lines: list[str]) -> str | None:
    for line in lines:
        if line.startswith(prefix):
            return line[len(prefix):].strip() or None
    return None


def count_gpus(tres: str) -> str:
    """The GPUs in Slurm's TRES text, e.g. "2" for ``cpu=8,gres/gpu=2``; "0" without one, "" for an empty text."""
    if not tres:
        return ""
    total = re.search(r"gres/gpu=(\d+)", tres)
    if total:
        return total.group(1)
    per_type = re.findall(r"gres/gpu:[^=,]+=(\d+)", tres)
    return str(sum(int(count) for count in per_type))


def _known_time(text: str) -> str:
    return "" if text in _UNKNOWN_TIMES else text


def parse_line(line: str) -> Job | None:
    """Parse one probe output line into a :class:`Job`, or ``None`` if malformed.

    The name field is last and split-limited, so job names containing ``|`` stay
    intact. Lines with too few fields (unexpected noise on stdout) are dropped.
    """
    line = line.rstrip("\n")
    if not line.strip():
        return None
    parts = line.split("|", _N_FIELDS - 1)
    if len(parts) != _N_FIELDS:
        return None
    source, jobid, state, elapsed, timelimit, partition, nodes, submit, eligible, start, end, cpus, tres, name = parts
    if source not in ("active", "done", "unfinished") or not jobid:
        return None
    return Job(
        source, jobid, state, elapsed, timelimit, partition, nodes, start, name,
        submit=_known_time(submit),
        eligible=_known_time(eligible),
        end=_known_time(end),
        cpus=cpus,
        gpus=count_gpus(tres),
    )


def _merge_accounting(jobs: list[Job]) -> list[Job]:
    """The active and finished ``jobs``, the active ones with ``eligible`` and ``gpus`` from their accounting entry.

    An unfinished entry that is not in the queue is dropped: accounting can go on
    calling a job running that is long gone.
    """
    accounting = {job.jobid: job for job in jobs if not job.active}
    for job in jobs:
        if job.active and job.jobid in accounting:
            job.eligible = accounting[job.jobid].eligible
            job.gpus = accounting[job.jobid].gpus
    return [job for job in jobs if job.source != "unfinished"]


def _order(jobs: list[Job]) -> list[Job]:
    """Active jobs first (in queue order), then finished jobs most-recent-first.

    The probe prints active lines in ``squeue`` order and finished lines in
    ``sacct`` chronological order, so reversing the finished group yields
    newest-finished-first. A job seen as both active and finished (it ended
    between the two probe calls) is kept only in its active form, and a job listed
    twice only once.
    """
    seen: set[str] = set()
    active: list[Job] = []
    done: list[Job] = []
    for job in jobs:
        if job.active and job.jobid not in seen:
            seen.add(job.jobid)
            active.append(job)
    for job in jobs:
        if not job.active and job.jobid not in seen:
            seen.add(job.jobid)
            done.append(job)
    done.reverse()
    return active + done


def query(spec: ConnSpec, user: str | None, since_minutes: int) -> Overview:
    """Run the probe on ``spec``'s login node and return the ClusterName and its jobs, ordered.

    ``user`` may be ``None`` (or empty) to let the script resolve it remotely via
    ``id -un``. ``since_minutes`` is the finished-job history window; ``0`` skips
    accounting and returns only the live queue. Raises :class:`RuntimeError` if
    the probe cannot run (e.g. no ``squeue`` on the host).
    """
    return _overview(_probe(spec, [user or "", since_minutes]))


def query_ids(spec: ConnSpec, user: str | None, job_ids: list[str]) -> Overview:
    """Like :func:`query`, but with the finished jobs among ``job_ids``, however old, in place of a window.

    An array's ID stands for all of its tasks. The live queue is returned whole.
    Many IDs take several probe calls.
    """
    # Oldest first across the calls too, as each call lists its finished jobs.
    oldest_first = sorted(job_ids, key=lambda job_id: int(job_id.split("_")[0]))
    batches = ssh.argument_batches([[job_id] for job_id in oldest_first]) or [[]]
    return _overview([line for batch in batches for line in _probe(spec, [user or "", 0, *batch])])


def _probe(spec: ConnSpec, args: list[object]) -> list[str]:
    """The lines the probe prints; raises :class:`RuntimeError` if it fails."""
    res = ssh.feed_script(spec, SCRIPT_PATH, args, timeout=constants.PROBE_TIMEOUT)
    if res.returncode != 0:
        detail = (res.stderr or "").strip() or f"probe exited {res.returncode}"
        raise RuntimeError(detail)
    return res.stdout.splitlines()


def _overview(lines: list[str]) -> Overview:
    jobs = [job for line in lines if (job := parse_line(line))]
    return Overview(parse_cluster_name(lines), _order(_merge_accounting(jobs)), parse_accounting_error(lines))
