"""Unit tests for the job-overview parsing/ordering (no ssh, no cluster)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from cluster_tunnel import constants, ssh
from cluster_tunnel.jobs import (
    Job,
    _order,
    count_gpus,
    parse_cluster_name,
    parse_line,
    query,
    query_ids,
)


def test_parse_line_basic() -> None:
    job = parse_line(
        "active|966737|RUNNING|14:44|7:00:00|booster|1|2026-10-13T13:00:00||2026-10-13T14:02:11||8||train.sh"
    )
    assert job == Job(
        "active", "966737", "RUNNING", "14:44", "7:00:00", "booster", "1", "2026-10-13T14:02:11", "train.sh",
        submit="2026-10-13T13:00:00", eligible="", end="", cpus="8", gpus="",
    )
    assert job.active is True


def test_parse_line_of_a_finished_job() -> None:
    job = parse_line(
        "done|7|COMPLETED|10:00:00|12:00:00|gpu|1|2026-10-13T08:00:00|2026-10-13T08:30:00"
        "|2026-10-13T09:30:00|2026-10-13T19:30:00|32|billing=32,cpu=32,gres/gpu=4,node=1|a|b"
    )
    assert job == Job(
        "done", "7", "COMPLETED", "10:00:00", "12:00:00", "gpu", "1", "2026-10-13T09:30:00", "a|b",
        submit="2026-10-13T08:00:00", eligible="2026-10-13T08:30:00", end="2026-10-13T19:30:00", cpus="32", gpus="4",
    )


@pytest.mark.parametrize("missing", ["Unknown", "None", "N/A"])
def test_parse_line_empties_unknown_times_except_start(missing: str) -> None:
    job = parse_line(f"done|7|CANCELLED|0:00|1:00|p|1|{missing}|{missing}|{missing}|{missing}|1||n")
    assert job is not None
    assert (job.submit, job.eligible, job.end) == ("", "", "")
    assert job.start == missing


@pytest.mark.parametrize("tres, gpus", [
    ("", ""),
    ("billing=8,cpu=8,mem=16G,node=1", "0"),
    ("cpu=8,gres/gpu=2,node=1", "2"),
    ("cpu=8,gres/gpu:a100=4,gres/gpu=4,node=1", "4"),  # the total already counts the typed ones
    ("cpu=8,gres/gpu:a100=4,gres/gpu:h100=8,node=1", "12"),
    ("cpu=8,gres/gpumem=80G,gres/gpuutil=100", "0"),
])
def test_count_gpus(tres: str, gpus: str) -> None:
    assert count_gpus(tres) == gpus


def test_parse_line_preserves_spaced_state() -> None:
    # sacct reports cancellations as "CANCELLED by <uid>" — a space, never a '|'.
    job = parse_line("done|960652|CANCELLED by 30927|01:56:26|07:00:00|booster|1|||2026-10-13T12:00:00||||run.sh")
    assert job is not None
    assert job.state == "CANCELLED by 30927"
    assert job.active is False


def test_parse_line_name_may_contain_pipe() -> None:
    # The name is the last field and split-limited, so a '|' in it stays intact
    # and never shifts the earlier columns.
    job = parse_line("active|1|RUNNING|1:00|2:00|p|1|||N/A||||weird|name")
    assert job is not None
    assert job.nodes == "1"
    assert job.start == "N/A"
    assert job.name == "weird|name"


def test_parse_line_rejects_malformed() -> None:
    assert parse_line("") is None
    assert parse_line("   ") is None
    assert parse_line("too|few|fields") is None
    assert parse_line("bogus|1|R|0|0|p|1|||N/A||||n") is None  # bad source marker
    assert parse_line("active||R|0|0|p|1|||N/A||||n") is None  # empty jobid


def test_order_active_first_then_finished_newest_first() -> None:
    jobs = [
        parse_line("active|10|RUNNING|1:00|2:00|p|1|||N/A||||a"),
        parse_line("done|1|COMPLETED|0:10|1:00|p|1|||N/A||||old"),
        parse_line("done|2|COMPLETED|0:10|1:00|p|1|||N/A||||new"),
    ]
    ordered = _order([j for j in jobs if j])
    assert [j.jobid for j in ordered] == ["10", "2", "1"]  # active, then reversed finished


def test_order_dedupes_active_over_finished() -> None:
    # A job seen both live and finished (it ended between the two probe calls) is
    # kept only in its active form.
    jobs = [
        parse_line("active|5|RUNNING|1:00|2:00|p|1|||N/A||||x"),
        parse_line("done|5|COMPLETED|1:00|2:00|p|1|||N/A||||x"),
    ]
    ordered = _order([j for j in jobs if j])
    assert len(ordered) == 1
    assert ordered[0].active is True


_SPEC = ssh.ConnSpec("c", "u@c", Path("socket"), "7d", 60, 10, None)


def test_query_completes_the_queues_jobs_from_their_accounting_entries(monkeypatch) -> None:
    output = """\
cluster|haic
active|10|RUNNING|1:00|2:00|p|1|2026-10-13T08:00:00||2026-10-13T09:30:00||8||a
active|11|PENDING|0:00|2:00|p|1|2026-10-13T08:00:00||N/A||8||b
active|13|COMPLETING|1:00|2:00|p|1|2026-10-13T08:00:00||2026-10-13T09:30:00||8||d
unfinished|10|RUNNING|0:59|2:00|p|1|Unknown|2026-10-13T08:30:00|Unknown|Unknown|9|gres/gpu=4|x
unfinished|12|RUNNING|9:00|2:00|p|1|||N/A||8|gres/gpu=4|not in the queue
done|9|COMPLETED|0:10|1:00|p|1|||N/A||1|cpu=1|c
done|13|COMPLETED|1:00|2:00|p|1||2026-10-13T08:30:00||2026-10-13T10:30:00|8|gres/gpu=2|d
accounting_error|sacct: error: a|b
"""
    monkeypatch.setattr(ssh, "feed_script", lambda *args, **kwargs: subprocess.CompletedProcess([], 0, output, ""))
    overview = query(_SPEC, "u", 60)
    assert overview.accounting_error == "sacct: error: a|b"
    running, pending, completing, finished = overview.jobs
    assert running == Job(
        "active", "10", "RUNNING", "1:00", "2:00", "p", "1", "2026-10-13T09:30:00", "a",
        submit="2026-10-13T08:00:00", eligible="2026-10-13T08:30:00", cpus="8", gpus="4",
    )
    assert (pending.jobid, pending.eligible, pending.gpus) == ("11", "", "")
    assert (completing.source, completing.state, completing.end) == ("active", "COMPLETING", "")
    assert (completing.eligible, completing.gpus) == ("2026-10-13T08:30:00", "2")
    assert (finished.jobid, finished.gpus) == ("9", "0")


def test_query_ids_splits_many_ids_over_calls(monkeypatch) -> None:
    calls: list[list[str]] = []

    def feed_script(spec, script_path, args, timeout=None):
        user, since_minutes, *job_ids = args
        assert (user, since_minutes) == ("u", 0)
        calls.append(job_ids)
        lines = ["cluster|haic", "active|50000000|RUNNING|1:00|2:00|p|1|||N/A||8||a"]
        lines += [f"done|{job_id}|COMPLETED|1:00|2:00|p|1|||N/A||8||n" for job_id in job_ids]
        if len(calls) == 2:
            lines.append("accounting_error|sacct: error: timeout")
        return subprocess.CompletedProcess([], 0, "\n".join(lines), "")

    monkeypatch.setattr(ssh, "feed_script", feed_script)
    newest_first = [str(job_id) for job_id in range(30_010_000, 30_000_000, -1)]
    overview = query_ids(_SPEC, "u", newest_first)
    assert len(calls) == 4
    assert all(len(" ".join(job_ids)) <= constants.MAX_CALL_CHARS for job_ids in calls)
    assert [job.jobid for job in overview.jobs] == ["50000000", *newest_first]
    assert overview.accounting_error == "sacct: error: timeout"


def test_query_ids_without_ids_still_lists_the_queue(monkeypatch) -> None:
    output = "cluster|haic\nactive|1|RUNNING|1:00|2:00|p|1|||N/A||8||a\n"
    monkeypatch.setattr(ssh, "feed_script", lambda *args, **kwargs: subprocess.CompletedProcess([], 0, output, ""))
    overview = query_ids(_SPEC, "u", [])
    assert overview.slurm_cluster == "haic" and [job.jobid for job in overview.jobs] == ["1"]


def test_parse_cluster_name() -> None:
    lines = ["cluster|haic", "active|1|RUNNING|0:01|1:00|gpu|1|||N/A||||train"]
    assert parse_cluster_name(lines) == "haic"
    assert parse_cluster_name(lines[1:]) is None
