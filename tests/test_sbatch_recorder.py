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


def _sbatch_printing(output: str) -> str:
    """A fake sbatch that prints ``output`` (as the real one does for the arguments under test)."""
    return f"#!/bin/sh\necho \"args: $*\" >&2\nprintf '%s\\n' '{output}'\nexit 0\n"


_FAILING_SBATCH = "#!/bin/sh\necho 'sbatch: error: invalid partition' >&2\nexit 1\n"


def _record(
    tmp_path: Path, sbatch_body: str, *sbatch_args: str, options: tuple[str, ...] = ()
) -> subprocess.CompletedProcess:
    binp = _fake_tools(tmp_path, workdir=str(tmp_path))
    sbatch = tmp_path / "real_sbatch"
    sbatch.write_text(sbatch_body, encoding="utf-8", newline="\n")
    sbatch.chmod(0o755)
    env = dict(os.environ, PATH=f"{binp}{os.pathsep}{os.environ['PATH']}", HOME=str(tmp_path / "home"))
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "sbatch_recorder.py"), "--sbatch", str(sbatch),
         "--project", "dft/benchmark", *options, "--", *(sbatch_args or ("job.sh",))],
        capture_output=True, text=True, encoding="utf-8", env=env,
    )


def _stored(tmp_path: Path) -> Path:
    return tmp_path / "home" / ".ctun" / "jobs" / "haic" / "4711.json"


def test_sbatch_output_passes_through_and_the_job_gets_a_record(tmp_path: Path) -> None:
    result = _record(tmp_path, _sbatch_printing("Submitted batch job 4711"))
    assert result.returncode == 0
    assert result.stdout == "Submitted batch job 4711\n"
    assert result.stderr == "args: job.sh\n"
    record = JobRecord.from_json(_stored(tmp_path).read_text(encoding="utf-8"))
    assert record.schema_version == SCHEMA_VERSION
    assert (record.project, record.job_name, record.slurm_cluster) == ("dft/benchmark", "train job", "haic")
    assert record.note is None
    assert record.command == ["sbatch", "job.sh"]
    assert set(json.loads(_stored(tmp_path).read_text(encoding="utf-8"))) == set(record.as_dict())


@pytest.mark.parametrize("note, stored", [("NiO, relaxed: U 5.17 eV", "NiO, relaxed: U 5.17 eV"), ("", None)])
def test_the_note_is_stored_unconfirmed(tmp_path: Path, note: str, stored: str | None) -> None:
    result = _record(tmp_path, _sbatch_printing("Submitted batch job 4711"), options=("--note", note))
    assert result.stderr == "args: job.sh\n"  # sbatch does not get the note
    record = JobRecord.from_json(_stored(tmp_path).read_text(encoding="utf-8"))
    assert (record.note, record.note_confirmed) == (stored, False)


@pytest.mark.parametrize(
    "args, output, recorded",
    [
        # sbatch --parsable prints the ID alone, which workflow managers such as Snakemake rely on.
        (("--parsable", "job.sh"), "4711", True),
        (("--parsable", "job.sh"), "4711;haic", True),
        (("-M", "haic", "job.sh"), "Submitted batch job 4711 on cluster haic", True),
        # A job sent to another cluster is that cluster's, not this one's.
        (("-M", "other", "job.sh"), "Submitted batch job 4711 on cluster other", False),
        (("--parsable", "-M", "other", "job.sh"), "4711;other", False),
    ],
)
def test_every_way_sbatch_names_a_job(tmp_path: Path, args: tuple, output: str, recorded: bool) -> None:
    result = _record(tmp_path, _sbatch_printing(output), *args)
    assert result.returncode == 0
    assert result.stdout == output + "\n"  # the manager parses it as before
    assert _stored(tmp_path).exists() is recorded
    if recorded:
        assert result.stderr == f"args: {' '.join(args)}\n"
    else:
        assert "ctun: no record for job 4711: it went to cluster other, not to haic" in result.stderr


def test_output_that_names_no_job_stores_nothing(tmp_path: Path) -> None:
    result = _record(tmp_path, _sbatch_printing("sbatch: info: 42 nodes"), "--test-only", "job.sh")
    assert result.returncode == 0 and "no record" not in result.stderr
    assert not (tmp_path / "home" / ".ctun").exists()


def test_a_failed_submission_keeps_its_exit_code_and_stores_nothing(tmp_path: Path) -> None:
    result = _record(tmp_path, _FAILING_SBATCH)
    assert result.returncode == 1
    assert result.stderr == "sbatch: error: invalid partition\n"
    assert not (tmp_path / "home" / ".ctun").exists()
