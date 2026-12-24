"""The bundled jobs.sh probe runs for real against fake squeue/sacct on PATH.

The fakes shadow the host's real Slurm tools (this machine may itself be a
controller). The finished-window filter is exercised deterministically by
emitting sacct End timestamps *relative to now* (via `date`), so a 60-minute
window keeps a 10-minute-old job and drops a 100-minute-old one regardless of
the wall clock or timezone.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from cluster_tunnel.jobs import Job, parse_accounting_error, parse_line

SCRIPT = Path(__file__).resolve().parent.parent / "cluster_tunnel" / "scripts" / "jobs.sh"

# Fake squeue: ignores its args and prints two already-formatted queue lines
# (squeue itself applies the -o template, so the fake emits the final text). One
# name carries a space to prove spaces survive.
_FAKE_SQUEUE = (
    "#!/bin/sh\n"
    "printf 'active|966737|RUNNING|14:44|7:00:00|booster|1|2026-10-13T13:00:00||2026-10-13T14:02:11||8||train job\\n'\n"
    "printf 'active|966738|PENDING|0:00|7:00:00|booster|1|2026-10-13T13:00:00||2026-10-14T09:30:00||8||eval\\n'\n"
)

# Elapsed, Timelimit, Partition, NNodes, Submit, Eligible and Start of the fake's jobs.
_TIMES = "00:10:00|01:00:00|small|1|2026-10-13T08:00:00|2026-10-13T09:00:00|2026-10-13T10:00:00"

# Fake sacct: one job that ended 10 min ago (inside a 60-min window), one that
# ended 100 min ago (outside), and one still running (End=Unknown).
_FAKE_SACCT = (
    "#!/bin/sh\n"
    'inside=$(date -d "-10 minutes" +%Y-%m-%dT%H:%M:%S)\n'
    'outside=$(date -d "-100 minutes" +%Y-%m-%dT%H:%M:%S)\n'
    f'printf "1001|COMPLETED|{_TIMES}|%s|4|cpu=4,gres/gpu=1|inside|job\\n" "$inside"\n'
    f'printf "1002|COMPLETED|{_TIMES}|%s|4|cpu=4|outside_job\\n" "$outside"\n'
    f'printf "1003|RUNNING|{_TIMES}|Unknown|4|cpu=4,gres/gpu=1|running_job\\n"\n'
)


# Fake scontrol: the one line of `scontrol show config` the probe reads.
_FAKE_SCONTROL = "#!/bin/sh\nprintf 'ClusterName             = haic\\n'\n"


def _bin(tmp_path: Path, squeue: str, sacct: str) -> Path:
    binp = tmp_path / "bin"
    binp.mkdir(exist_ok=True)
    for name, body in (("squeue", squeue), ("sacct", sacct), ("scontrol", _FAKE_SCONTROL)):
        f = binp / name
        f.write_text(body, encoding="utf-8", newline="\n")  # no CRLF on Windows
        f.chmod(0o755)
    return binp


def _run(
    tmp_path: Path, since_minutes: str, bash: str, *job_ids: str,
    squeue: str = _FAKE_SQUEUE, sacct: str = _FAKE_SACCT,
) -> str:
    binp = _bin(tmp_path, squeue, sacct)
    env = dict(os.environ, PATH=f"{binp}{os.pathsep}{os.environ['PATH']}")
    r = subprocess.run(
        [bash, str(SCRIPT), "someuser", since_minutes, *job_ids],
        capture_output=True, text=True, encoding="utf-8", env=env,
    )
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_active_jobs_always_listed(tmp_path: Path, bash: str) -> None:
    out = _run(tmp_path, "60", bash)
    assert "active|966737|RUNNING|14:44|7:00:00|booster|1|2026-10-13T13:00:00||2026-10-13T14:02:11||8||train job" in out
    assert "active|966738|PENDING|0:00|7:00:00|booster|1|2026-10-13T13:00:00||2026-10-14T09:30:00||8||eval" in out


def test_names_the_slurm_cluster_first(tmp_path: Path, bash: str) -> None:
    out = _run(tmp_path, "0", bash)
    assert out.splitlines()[0] == "cluster|haic"


def test_finished_window_filters_by_end(tmp_path: Path, bash: str) -> None:
    out = _run(tmp_path, "60", bash)
    assert f"done|1001|COMPLETED|{_TIMES}|" in out   # ended 10 min ago -> inside window
    assert "|4|cpu=4,gres/gpu=1|inside|job\n" in out  # a '|' in the name passes through
    assert "1002" not in out                         # ended 100 min ago -> outside window
    assert f"unfinished|1003|RUNNING|{_TIMES}|Unknown|4|cpu=4,gres/gpu=1|running_job" in out


def test_job_ids_replace_the_window(tmp_path: Path, bash: str) -> None:
    calls = tmp_path / "sacct-args"
    fake = _FAKE_SACCT + f'echo "$*" > "{calls.as_posix()}"\n'
    out = _run(tmp_path, "0", bash, "1001", "1002", "1003", sacct=fake)
    assert "done|1001|" in out and "done|1002|" in out  # however old
    assert "unfinished|1003|" in out and "done|1003|" not in out
    assert "active|966737" in out
    args = calls.read_text(encoding="utf-8").split()
    assert "-S" not in args and args[args.index("-j") + 1] == "1001,1002,1003"


def test_since_zero_skips_accounting(tmp_path: Path, bash: str) -> None:
    out = _run(tmp_path, "0", bash)
    assert "active|966737" in out             # live queue still shown
    assert "done|" not in out                 # sacct never consulted
    assert "accounting_error" not in out


def _run_with_squeue(tmp_path: Path, bash: str, squeue: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, PATH=f"{_bin(tmp_path, squeue, _FAKE_SACCT)}{os.pathsep}{os.environ['PATH']}")
    return subprocess.run(
        [bash, str(SCRIPT), "someuser", "60"], capture_output=True, text=True, encoding="utf-8", env=env, check=False,
    )


def test_failed_squeue_fails_the_probe(tmp_path: Path, bash: str) -> None:
    timeout = "slurm_load_jobs error: Unable to contact slurm controller (connect failure)"
    r = _run_with_squeue(tmp_path, bash, _FAKE_SQUEUE + f"echo '{timeout}' >&2\necho 'second line' >&2\nexit 1\n")
    assert r.returncode != 0
    assert r.stderr == f"{timeout}\n"

    r = _run_with_squeue(tmp_path, bash, "#!/bin/sh\nexit 7\n")
    assert r.returncode != 0
    assert r.stderr == "squeue exited with code 7\n"


def test_squeue_warning_is_ignored(tmp_path: Path, bash: str) -> None:
    r = _run_with_squeue(tmp_path, bash, _FAKE_SQUEUE + "echo 'squeue: warning: slow' >&2\n")
    assert (r.returncode, r.stderr) == (0, "")
    assert "active|966737|" in r.stdout and "done|1001|" in r.stdout and "slow" not in r.stdout


_TOO_WIDE = "sacct: error: Too wide of a date range in query"


@pytest.mark.parametrize("job_ids", [(), ("1001", "1003")])
def test_failed_sacct_is_reported_with_the_rows_it_printed(tmp_path: Path, bash: str, job_ids: tuple[str, ...]) -> None:
    dies_within_a_row = f"printf '1004|COMPL'\necho '{_TOO_WIDE}' >&2\necho 'second line' >&2\nexit 1\n"
    out = _run(tmp_path, "60", bash, *job_ids, sacct=_FAKE_SACCT + dies_within_a_row)
    assert parse_accounting_error(out.splitlines()) == _TOO_WIDE
    assert "second line" not in out
    assert "active|966737|" in out and "done|1001|" in out


def test_failed_sacct_without_a_message_is_reported_by_its_exit_code(tmp_path: Path, bash: str) -> None:
    out = _run(tmp_path, "60", bash, sacct="#!/bin/sh\nexit 7\n")
    assert parse_accounting_error(out.splitlines()) == "sacct exited with code 7"


def test_sacct_warning_is_no_accounting_error(tmp_path: Path, bash: str) -> None:
    out = _run(tmp_path, "60", bash, sacct=_FAKE_SACCT + "echo 'sacct: warning: slow' >&2\n")
    assert "done|1001|" in out
    assert "accounting_error" not in out and "slow" not in out


def test_window_start_that_cannot_be_computed_is_reported(tmp_path: Path, bash: str) -> None:
    minutes_beyond_any_date = str(10**16)
    out = _run(tmp_path, minutes_beyond_any_date, bash)
    assert parse_accounting_error(out.splitlines()) == "could not compute the start of the window"
    assert "active|966737|" in out


@pytest.mark.skipif(
    sys.platform == "win32", reason="needs symlinks and a PATH of POSIX tools only"
)
@pytest.mark.parametrize("since, error", [("60", "sacct not found on this host"), ("0", None)])
def test_missing_sacct_is_reported_when_finished_jobs_are_asked_for(
    tmp_path: Path, bash: str, since: str, error: str | None
) -> None:
    binp = _bin(tmp_path, _FAKE_SQUEUE, _FAKE_SACCT)
    (binp / "sacct").unlink()
    for tool in ("sh", "sed", "head"):
        (binp / tool).symlink_to(shutil.which(tool))
    r = subprocess.run(
        [bash, str(SCRIPT), "someuser", since],
        capture_output=True, text=True, encoding="utf-8", env=dict(os.environ, PATH=str(binp)), check=False,
    )
    assert r.returncode == 0, r.stderr
    assert parse_accounting_error(r.stdout.splitlines()) == error
    assert "active|966737|" in r.stdout


def test_requested_columns_are_those_the_parser_reads(tmp_path: Path, bash: str) -> None:
    """The columns the script asks Slurm for, filled with values, parse into the right fields of a ``Job``."""
    squeue_args, sacct_args = tmp_path / "squeue-args", tmp_path / "sacct-args"
    _run(
        tmp_path, "60", bash,
        squeue=f'#!/bin/sh\nprintf "%s\\n" "$@" > "{squeue_args.as_posix()}"\n',
        sacct=f'#!/bin/sh\nprintf "%s\\n" "$@" > "{sacct_args.as_posix()}"\n',
    )

    line = _option(squeue_args, "-o")
    for specifier, value in {
        "%i": "7", "%T": "RUNNING", "%M": "0:10", "%l": "1:00", "%P": "gpu", "%D": "2",
        "%V": "submitted", "%S": "started", "%C": "8", "%j": "train",
    }.items():
        line = line.replace(specifier, value)
    assert parse_line(line) == Job(
        "active", "7", "RUNNING", "0:10", "1:00", "gpu", "2", "started", "train", submit="submitted", cpus="8"
    )

    accounting = {
        "JobID": "7", "State": "COMPLETED", "Elapsed": "0:10", "Timelimit": "1:00", "Partition": "gpu", "NNodes": "2",
        "Submit": "submitted", "Eligible": "eligible", "Start": "started", "End": "ended",
        "NCPUS": "8", "AllocTRES": "gres/gpu=4", "JobName": "train",
    }
    columns = [accounting[column] for column in _option(sacct_args, "-o").split(",")]
    assert parse_line("|".join(["done", *columns])) == Job(
        "done", "7", "COMPLETED", "0:10", "1:00", "gpu", "2", "started", "train",
        submit="submitted", eligible="eligible", end="ended", cpus="8", gpus="4",
    )


def _option(recorded_args: Path, option: str) -> str:
    args = recorded_args.read_text(encoding="utf-8").splitlines()
    return args[args.index(option) + 1]


@pytest.mark.skipif(
    sys.platform == "win32", reason="needs symlinks and a PATH of POSIX tools only"
)
def test_squeue_missing_exits_nonzero(tmp_path: Path, bash: str) -> None:
    # A PATH with coreutils but no squeue makes the probe refuse (exit 3) rather
    # than silently report an empty queue.
    binp = tmp_path / "onlycore"
    binp.mkdir()
    # Only expose the coreutils the script may touch (id, date), not squeue/sacct.
    for tool in ("id", "date"):
        src = shutil.which(tool)
        if src:
            (binp / tool).symlink_to(src)
    env = dict(os.environ, PATH=str(binp))
    # `bash` is an absolute path, which matters: the restricted PATH lacks it.
    r = subprocess.run(
        [bash, str(SCRIPT), "someuser", "60"],
        capture_output=True, text=True, encoding="utf-8", env=env,
    )
    assert r.returncode == 3
    assert "squeue not found" in r.stderr
