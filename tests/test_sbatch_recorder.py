"""The bundled sbatch_recorder.py runs for real, with fake sbatch and Slurm tools on PATH."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from cluster_tunnel.records import SCHEMA_VERSION, JobRecord
from tests.test_records_scripts import SCRIPTS, _fake_tools

# The recorder runs on the cluster: it executes sbatch, and bash from PATH, directly.
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="runs only where the cluster's tools run")

_FAKE_SBATCH = "#!/bin/sh\necho \"args: $*\" >&2\necho 'Submitted batch job 4711'\nexit 0\n"
_FAILING_SBATCH = "#!/bin/sh\necho 'sbatch: error: invalid partition' >&2\nexit 1\n"


def _record(tmp_path: Path, sbatch_body: str) -> subprocess.CompletedProcess:
    binp = _fake_tools(tmp_path, workdir=str(tmp_path))
    sbatch = tmp_path / "real_sbatch"
    sbatch.write_text(sbatch_body, encoding="utf-8", newline="\n")
    sbatch.chmod(0o755)
    env = dict(os.environ, PATH=f"{binp}{os.pathsep}{os.environ['PATH']}", HOME=str(tmp_path / "home"))
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "sbatch_recorder.py"), "--sbatch", str(sbatch),
         "--project", "dft/benchmark", "--", "--parsable", "job.sh"],
        capture_output=True, text=True, encoding="utf-8", env=env,
    )


def test_sbatch_output_passes_through_and_the_job_gets_a_record(tmp_path: Path) -> None:
    result = _record(tmp_path, _FAKE_SBATCH)
    assert result.returncode == 0
    assert result.stdout == "Submitted batch job 4711\n"
    assert result.stderr == "args: --parsable job.sh\n"
    stored = tmp_path / "home" / ".ctun" / "jobs" / "haic" / "4711.json"
    record = JobRecord.from_json(stored.read_text(encoding="utf-8"))
    assert record.schema_version == SCHEMA_VERSION
    assert (record.project, record.job_name, record.slurm_cluster) == ("dft/benchmark", "train job", "haic")
    assert record.command == ["sbatch", "--parsable", "job.sh"]
    assert set(json.loads(stored.read_text(encoding="utf-8"))) == set(record.as_dict())


def test_a_failed_submission_keeps_its_exit_code_and_stores_nothing(tmp_path: Path) -> None:
    result = _record(tmp_path, _FAILING_SBATCH)
    assert result.returncode == 1
    assert result.stderr == "sbatch: error: invalid partition\n"
    assert not (tmp_path / "home" / ".ctun").exists()
