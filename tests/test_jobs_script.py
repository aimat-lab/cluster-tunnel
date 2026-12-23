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

SCRIPT = Path(__file__).resolve().parent.parent / "cluster_tunnel" / "scripts" / "jobs.sh"

# Fake squeue: ignores its args and prints two already-formatted queue lines
# (squeue itself applies the -o template, so the fake emits the final text). One
# name carries a space to prove spaces survive.
_FAKE_SQUEUE = (
    "#!/bin/sh\n"
    "printf 'active|966737|RUNNING|14:44|7:00:00|booster|1|2026-10-13T14:02:11|train job\\n'\n"
    "printf 'active|966738|PENDING|0:00|7:00:00|booster|1|2026-10-14T09:30:00|eval\\n'\n"
)

# Fake sacct: one job that ended 10 min ago (inside a 60-min window), one that
# ended 100 min ago (outside), and one still running (End=Unknown -> skipped).
_FAKE_SACCT = (
    "#!/bin/sh\n"
    'inside=$(date -d "-10 minutes" +%Y-%m-%dT%H:%M:%S)\n'
    'outside=$(date -d "-100 minutes" +%Y-%m-%dT%H:%M:%S)\n'
    'printf "%s|1001|COMPLETED|00:10:00|01:00:00|small|1|2026-10-13T10:00:00|inside_job\\n" "$inside"\n'
    'printf "%s|1002|COMPLETED|00:10:00|01:00:00|small|1|2026-10-13T10:00:00|outside_job\\n" "$outside"\n'
    'printf "Unknown|1003|RUNNING|00:05:00|01:00:00|small|1|2026-10-13T10:00:00|running_job\\n"\n'
)


# Fake scontrol: the one line of `scontrol show config` the probe reads.
_FAKE_SCONTROL = "#!/bin/sh\nprintf 'ClusterName             = haic\\n'\n"


def _bin(tmp_path: Path, sacct: str) -> Path:
    binp = tmp_path / "bin"
    binp.mkdir(exist_ok=True)
    for name, body in (("squeue", _FAKE_SQUEUE), ("sacct", sacct), ("scontrol", _FAKE_SCONTROL)):
        f = binp / name
        f.write_text(body, encoding="utf-8", newline="\n")  # no CRLF on Windows
        f.chmod(0o755)
    return binp


def _run(tmp_path: Path, since_minutes: str, bash: str, *job_ids: str, sacct: str = _FAKE_SACCT) -> str:
    binp = _bin(tmp_path, sacct)
    env = dict(os.environ, PATH=f"{binp}{os.pathsep}{os.environ['PATH']}")
    r = subprocess.run(
        [bash, str(SCRIPT), "someuser", since_minutes, *job_ids],
        capture_output=True, text=True, encoding="utf-8", env=env,
    )
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_active_jobs_always_listed(tmp_path: Path, bash: str) -> None:
    out = _run(tmp_path, "60", bash)
    assert "active|966737|RUNNING|14:44|7:00:00|booster|1|2026-10-13T14:02:11|train job" in out
    assert "active|966738|PENDING|0:00|7:00:00|booster|1|2026-10-14T09:30:00|eval" in out


def test_names_the_slurm_cluster_first(tmp_path: Path, bash: str) -> None:
    out = _run(tmp_path, "0", bash)
    assert out.splitlines()[0] == "cluster|haic"


def test_finished_window_filters_by_end(tmp_path: Path, bash: str) -> None:
    out = _run(tmp_path, "60", bash)
    # ended 10 min ago -> inside window; Start passes through before the name
    assert "done|1001|COMPLETED|00:10:00|01:00:00|small|1|2026-10-13T10:00:00|inside_job" in out
    assert "1002" not in out                  # ended 100 min ago -> outside window
    assert "1003" not in out                  # still running (End=Unknown) -> skipped


def test_job_ids_replace_the_window(tmp_path: Path, bash: str) -> None:
    calls = tmp_path / "sacct-args"
    fake = _FAKE_SACCT + f'echo "$*" > "{calls.as_posix()}"\n'
    out = _run(tmp_path, "0", bash, "1001", "1002", "1003", sacct=fake)
    assert "done|1001|" in out and "done|1002|" in out  # however old
    assert "1003" not in out                            # still running: squeue lists it
    assert "active|966737" in out
    args = calls.read_text(encoding="utf-8").split()
    assert "-S" not in args and args[args.index("-j") + 1] == "1001,1002,1003"


def test_since_zero_skips_accounting(tmp_path: Path, bash: str) -> None:
    out = _run(tmp_path, "0", bash)
    assert "active|966737" in out             # live queue still shown
    assert "done|" not in out                 # sacct never consulted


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
