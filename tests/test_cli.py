"""CLI surface tests via Click's CliRunner (no real ssh)."""

from __future__ import annotations

import re
from pathlib import Path

from click.testing import CliRunner

from cluster_tunnel.budget import Decision
from cluster_tunnel.cli import cli
from cluster_tunnel.constants import ExitCode


def _norm(result) -> str:
    """Collapse rich's line-wrapping so substring asserts are robust.

    Also drops colors and panel borders: on CI (GITHUB_ACTIONS), rich-click
    colors its error panels and highlights option-like words such as `--yes`.
    """
    text = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    return " ".join(re.sub(r"[│╭╮╰╯─]", " ", text).split())


def _cfg(tmp_path: Path, monkeypatch) -> Path:
    p = tmp_path / "config.yaml"
    p.write_text("clusters:\n  localhost:\n    host: localhost\n")
    monkeypatch.setenv("CTUN_CONFIG", str(p))
    return p


def test_help() -> None:
    r = CliRunner().invoke(cli, ["--help"])
    assert r.exit_code == 0
    assert "Usage" in _norm(r)


def test_version() -> None:
    from cluster_tunnel.constants import get_version

    r = CliRunner().invoke(cli, ["--version"])
    assert r.exit_code == 0
    # Assert against the packaged version so this never drifts on a bump.
    assert get_version() in r.output


def test_utf8_console_reconfigures_legacy_streams(monkeypatch) -> None:
    # A piped stdout on Windows uses the ANSI code page (cp1252), which cannot
    # encode the logo's block characters; the streams must end up UTF-8.
    import io
    import sys

    import cluster_tunnel.cli as cli_pkg

    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    err = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    cli_pkg._utf8_console()
    assert out.encoding == "utf-8" and err.encoding == "utf-8"
    out.write("█▀▄")  # raised UnicodeEncodeError under cp1252
    out.flush()
    assert out.buffer.getvalue() == "█▀▄".encode("utf-8")


def test_main_fixes_console_before_running_cli(monkeypatch) -> None:
    import cluster_tunnel.cli as cli_pkg

    calls: list[str] = []
    monkeypatch.setattr(cli_pkg, "_utf8_console", lambda: calls.append("console"))
    monkeypatch.setattr(cli_pkg, "cli", lambda: calls.append("cli"))
    cli_pkg.main()
    assert calls == ["console", "cli"]


def test_run_requires_command(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    r = CliRunner().invoke(cli, ["-t", "localhost", "run"])
    assert r.exit_code != 0
    assert "Provide a command" in _norm(r)


def test_info_without_target_lists_all(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    r = CliRunner().invoke(cli, ["info"])
    assert r.exit_code == 0
    assert "localhost" in _norm(r)


def test_info_shows_password_required(tmp_path: Path, monkeypatch) -> None:
    p = tmp_path / "config.yaml"
    p.write_text(
        "clusters:\n"
        "  otponly:\n"
        "    host: h.example\n"
        "    requires_otp: true\n"
        "    requires_password: false\n"
    )
    monkeypatch.setenv("CTUN_CONFIG", str(p))
    r = CliRunner().invoke(cli, ["-t", "otponly", "info"])
    assert r.exit_code == 0
    out = _norm(r)
    assert "Password required" in out


def test_info_json_includes_requires_password(tmp_path: Path, monkeypatch) -> None:
    import json

    _cfg(tmp_path, monkeypatch)  # localhost cluster, defaults -> requires_password true
    r = CliRunner().invoke(cli, ["-t", "localhost", "info", "--json"])
    assert r.exit_code == 0
    data = json.loads(r.output)
    assert data["requires_password"] is True


def test_unknown_cluster(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    r = CliRunner().invoke(cli, ["-t", "nope", "info"])
    assert r.exit_code != 0
    assert "Unknown cluster" in _norm(r)


def test_logout_without_target_clears_all(tmp_path: Path, monkeypatch) -> None:
    p = tmp_path / "config.yaml"
    p.write_text(
        "clusters:\n"
        "  alpha:\n    host: alpha.example\n"
        "  beta:\n    host: beta.example\n"
    )
    monkeypatch.setenv("CTUN_CONFIG", str(p))
    r = CliRunner().invoke(cli, ["logout"])
    assert r.exit_code == 0
    out = _norm(r)
    assert "alpha" in out
    assert "beta" in out


def test_fresh_login_replaces_stale_session_and_cmdlog(tmp_path: Path, monkeypatch) -> None:
    # Without the systemd logout hook (e.g. on Windows), a reboot leaves the old
    # session and command log behind; the next real login must start both fresh.
    from cluster_tunnel import cmdlog, paths, session, ssh

    _cfg(tmp_path, monkeypatch)
    monkeypatch.setattr(paths, "cache_dir", lambda: tmp_path / "cache")
    session.start("localhost", limit=5.0, unit="units")
    cmdlog.record("localhost", ["sbatch", "old.sh"])

    live = iter([False, True])  # tunnel down before login, up after it
    monkeypatch.setattr(ssh, "is_live", lambda spec: next(live))
    monkeypatch.setattr(ssh, "open_master", lambda spec, verbose=0: 0)

    r = CliRunner().invoke(cli, ["-t", "localhost", "login"])
    assert r.exit_code == 0, r.output
    assert session.load("localhost")["limit"] is None  # the stale 5.0 is gone
    assert cmdlog.summary("localhost")["count"] == 0


def test_webui_placeholder(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    r = CliRunner().invoke(cli, ["webui"])
    assert r.exit_code == 0
    assert "not yet implemented" in _norm(r)


def test_validate_ok(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)  # localhost cluster, no budget block
    r = CliRunner().invoke(cli, ["config", "--validate"])
    assert r.exit_code == 0
    assert "is valid" in _norm(r)


def test_validate_warns_on_missing_budget_script(tmp_path: Path, monkeypatch) -> None:
    p = tmp_path / "config.yaml"
    p.write_text("clusters:\n  c:\n    host: h\n    budget:\n      script: budget/nope.sh\n")
    monkeypatch.setenv("CTUN_CONFIG", str(p))
    r = CliRunner().invoke(cli, ["config", "--validate"])
    assert r.exit_code != 0
    out = _norm(r)
    assert "budget script not found" in out
    assert "warning(s)" in out


def test_validate_warns_on_bad_guard_regex(tmp_path: Path, monkeypatch) -> None:
    script = tmp_path / "x.sh"
    script.write_text("#!/bin/sh\n")
    p = tmp_path / "config.yaml"
    p.write_text(
        "clusters:\n  c:\n    host: h\n    budget:\n"
        "      script: x.sh\n      guard_commands: ['s(run']\n"
    )
    monkeypatch.setenv("CTUN_CONFIG", str(p))
    r = CliRunner().invoke(cli, ["config", "--validate"])
    assert r.exit_code != 0
    assert "not a valid regex" in _norm(r)


# --- descriptions, notes and migration ------------------------------------------

_NOTES = (
    "clusters:\n"
    "  old:\n    host: old.example\n    description: |\n      One string.\n"
    "  new:\n    host: new.example\n    description:\n"
    "      - First fact.\n      - '  '\n      - Second fact.\n"
)


def _notes_cfg(tmp_path: Path, monkeypatch) -> Path:
    p = tmp_path / "config.yaml"
    p.write_text(_NOTES, encoding="utf-8")
    monkeypatch.setenv("CTUN_CONFIG", str(p))
    return p


def test_info_shows_a_description_list_as_bullets(tmp_path: Path, monkeypatch) -> None:
    _notes_cfg(tmp_path, monkeypatch)
    new = CliRunner().invoke(cli, ["-t", "new", "info"])
    assert new.exit_code == 0
    assert "• First fact." in _norm(new) and "• Second fact." in _norm(new)
    old = CliRunner().invoke(cli, ["-t", "old", "info"])
    assert "One string." in _norm(old) and "•" not in _norm(old)


def test_info_json_keeps_the_description_form(tmp_path: Path, monkeypatch) -> None:
    import json

    _notes_cfg(tmp_path, monkeypatch)
    old = json.loads(CliRunner().invoke(cli, ["-t", "old", "info", "-j"]).output)
    new = json.loads(CliRunner().invoke(cli, ["-t", "new", "info", "-j"]).output)
    assert old["description"] == "One string."  # a string stays a string
    assert new["description"] == ["First fact.", "Second fact."]  # blank notes dropped


def test_note_appends_and_info_shows_it(tmp_path: Path, monkeypatch) -> None:
    import json

    p = _notes_cfg(tmp_path, monkeypatch)
    r = CliRunner().invoke(cli, ["-t", "new", "note", "Use -A hk-test for sbatch."])
    assert r.exit_code == 0, r.output
    assert "Note added to new (3 notes)" in _norm(r)
    assert "# added via ctun note, " in p.read_text(encoding="utf-8")
    data = json.loads(CliRunner().invoke(cli, ["-t", "new", "info", "-j"]).output)
    assert data["description"][-1] == "Use -A hk-test for sbatch."


def test_note_on_a_single_string_description_points_to_migrate(tmp_path: Path, monkeypatch) -> None:
    p = _notes_cfg(tmp_path, monkeypatch)
    r = CliRunner().invoke(cli, ["-t", "old", "note", "fact"])
    assert r.exit_code != 0
    assert "ctun config --migrate" in _norm(r)
    assert p.read_text(encoding="utf-8") == _NOTES


def test_note_uses_an_alternate_config_path(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("CTUN_CONFIG", raising=False)
    p = tmp_path / "other.yaml"
    p.write_text("clusters:\n  a:\n    host: h\n", encoding="utf-8")
    r = CliRunner().invoke(cli, ["-c", str(p), "-t", "a", "note", "fact"])
    assert r.exit_code == 0, r.output
    assert "    description:\n      - fact  # added via ctun note, " in p.read_text(encoding="utf-8")


def test_note_rejects_empty_text_and_unknown_clusters(tmp_path: Path, monkeypatch) -> None:
    p = _notes_cfg(tmp_path, monkeypatch)
    r = CliRunner().invoke(cli, ["-t", "new", "note", "   "])
    assert r.exit_code != 0 and "the note is empty" in _norm(r)
    r = CliRunner().invoke(cli, ["-t", "nope", "note", "fact"])
    assert r.exit_code != 0 and "Unknown cluster" in _norm(r)
    assert p.read_text(encoding="utf-8") == _NOTES


def test_show_prints_a_description_list(tmp_path: Path, monkeypatch) -> None:
    import yaml

    _notes_cfg(tmp_path, monkeypatch)
    shown = yaml.safe_load(CliRunner().invoke(cli, ["config", "--show"]).output)
    assert shown["clusters"]["new"]["description"] == ["First fact.", "  ", "Second fact."]
    assert shown["clusters"]["old"]["description"] == "One string.\n"


def test_migrate_needs_a_valid_config(tmp_path: Path, monkeypatch) -> None:
    bad = "clusters:\n  c:\n    description: no host\n"
    p = tmp_path / "config.yaml"
    p.write_text(bad, encoding="utf-8")
    monkeypatch.setenv("CTUN_CONFIG", str(p))
    r = CliRunner().invoke(cli, ["config", "--migrate", "--yes"])
    assert r.exit_code != 0 and "Invalid config" in _norm(r)
    assert p.read_text(encoding="utf-8") == bad


def test_migrate_without_a_config(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CTUN_CONFIG", str(tmp_path / "missing.yaml"))
    r = CliRunner().invoke(cli, ["config", "--migrate"])
    assert r.exit_code != 0 and "No config at" in _norm(r)


def test_note_requires_a_target(tmp_path: Path, monkeypatch) -> None:
    _notes_cfg(tmp_path, monkeypatch)
    r = CliRunner().invoke(cli, ["note", "fact"])
    assert r.exit_code != 0
    assert "No cluster selected" in _norm(r)


def test_migrate_without_a_terminal_only_previews(tmp_path: Path, monkeypatch) -> None:
    p = _notes_cfg(tmp_path, monkeypatch)
    r = CliRunner().invoke(cli, ["config", "--migrate"])
    assert r.exit_code == 0
    assert "old: description string -> 1 item" in _norm(r)
    assert "-    description: |" in r.output
    assert "Nothing written" in _norm(r)
    assert p.read_text(encoding="utf-8") == _NOTES
    assert not (tmp_path / "config.yaml.bak").exists()


def test_migrate_on_a_terminal_asks_first(tmp_path: Path, monkeypatch) -> None:
    from cluster_tunnel.cli import configcmd

    p = _notes_cfg(tmp_path, monkeypatch)
    monkeypatch.setattr(configcmd, "_stdin_is_tty", lambda: True)
    r = CliRunner().invoke(cli, ["config", "--migrate"], input="n\n")
    assert r.exit_code == 0 and "Nothing written" in _norm(r)
    assert p.read_text(encoding="utf-8") == _NOTES
    r = CliRunner().invoke(cli, ["config", "--migrate"], input="y\n")
    assert r.exit_code == 0 and "Migrated" in _norm(r)
    assert "    description:\n      - One string.\n" in p.read_text(encoding="utf-8")


def test_migrate_yes_keeps_a_backup_and_is_idempotent(tmp_path: Path, monkeypatch) -> None:
    p = _notes_cfg(tmp_path, monkeypatch)
    r = CliRunner().invoke(cli, ["config", "--migrate", "--yes"])
    assert r.exit_code == 0
    assert (tmp_path / "config.yaml.bak").read_text(encoding="utf-8") == _NOTES
    assert "    description:\n      - One string.\n" in p.read_text(encoding="utf-8")
    r = CliRunner().invoke(cli, ["config", "--migrate", "--yes"])
    assert r.exit_code == 0 and "Nothing to migrate" in _norm(r)


def test_yes_needs_migrate(tmp_path: Path, monkeypatch) -> None:
    _notes_cfg(tmp_path, monkeypatch)
    r = CliRunner().invoke(cli, ["config", "--yes"])
    assert r.exit_code != 0
    assert "--yes only applies to --migrate" in _norm(r)


def test_validate_mentions_the_optional_migration(tmp_path: Path, monkeypatch) -> None:
    _notes_cfg(tmp_path, monkeypatch)
    r = CliRunner().invoke(cli, ["config", "--validate"])
    assert r.exit_code == 0
    assert "tip: old has a single-string description" in _norm(r)
    assert "is valid" in _norm(r)


# --- shell completion ----------------------------------------------------------


def test_init_completion_emits_script() -> None:
    for shell in ("bash", "zsh", "fish"):
        r = CliRunner().invoke(cli, ["--init-completion", shell])
        assert r.exit_code == 0, shell
        assert "_CTUN_COMPLETE" in r.output


def test_init_completion_rejects_unknown_shell() -> None:
    r = CliRunner().invoke(cli, ["--init-completion", "tcsh"])
    assert r.exit_code != 0


def test_target_completion_lists_clusters(tmp_path: Path) -> None:
    from cluster_tunnel.cli import _complete_clusters

    p = tmp_path / "config.yaml"
    p.write_text("clusters:\n  alpha:\n    host: a\n  beta:\n    host: b\n")

    class _Ctx:
        params = {"config_path": str(p)}

    assert sorted(i.value for i in _complete_clusters(_Ctx(), None, "")) == ["alpha", "beta"]
    assert [i.value for i in _complete_clusters(_Ctx(), None, "al")] == ["alpha"]


def test_target_completion_handles_bad_config() -> None:
    from cluster_tunnel.cli import _complete_clusters

    class _Ctx:
        params = {"config_path": "/nonexistent/does-not-exist.yaml"}

    assert _complete_clusters(_Ctx(), None, "") == []


# --- upload / download ---------------------------------------------------------


def _patch_transfer(monkeypatch, *, live=True, rc=0):
    """Isolate transfer commands from ssh/rsync; capture the run_transfer call."""
    captured = {}
    monkeypatch.setattr("cluster_tunnel.ssh.conn_spec", lambda config, name: object())
    monkeypatch.setattr("cluster_tunnel.ssh.is_live", lambda spec: live)

    def fake_run_transfer(spec, direction, src, dest, *, dry_run=False, extra=()):
        captured.update(direction=direction, src=src, dest=dest,
                        dry_run=dry_run, extra=tuple(extra))
        return rc

    monkeypatch.setattr("cluster_tunnel.transfer.run_transfer", fake_run_transfer)
    return captured


def test_upload_dispatches(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    captured = _patch_transfer(monkeypatch)
    r = CliRunner().invoke(cli, ["-t", "localhost", "upload", "./a", "data"])
    assert r.exit_code == 0
    assert captured == {"direction": "upload", "src": "./a", "dest": "data",
                        "dry_run": False, "extra": ()}


def test_download_dry_run_and_passthrough_and_exit_code(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    captured = _patch_transfer(monkeypatch, rc=23)
    r = CliRunner().invoke(
        cli, ["-t", "localhost", "download", "-n", "results", "out", "--", "--info=progress2"]
    )
    assert r.exit_code == 23  # rsync's exit code propagates
    assert captured["direction"] == "download"
    assert captured["src"] == "results" and captured["dest"] == "out"
    assert captured["dry_run"] is True
    assert captured["extra"] == ("--info=progress2",)


def test_upload_no_live_tunnel_exit_10(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    _patch_transfer(monkeypatch, live=False)
    r = CliRunner().invoke(cli, ["-t", "localhost", "upload", "./a", "data"])
    assert r.exit_code == ExitCode.LOGIN_REQUIRED
    assert "ctun-error: login_required" in r.output


# --- machine-readable JSON surface ---------------------------------------------


def test_info_json_includes_ctun_version(tmp_path: Path, monkeypatch) -> None:
    import json

    from cluster_tunnel.constants import get_version

    _cfg(tmp_path, monkeypatch)  # cluster 'localhost'
    monkeypatch.setattr("cluster_tunnel.ssh.is_live", lambda spec: False)
    monkeypatch.setattr("cluster_tunnel.session.load", lambda name: None)
    r = CliRunner().invoke(cli, ["-t", "localhost", "info", "--json"])
    assert r.exit_code == 0
    payload = json.loads(r.output)
    assert payload["ctun_version"] == get_version()
    assert payload["cluster"] == "localhost"


def test_status_json_always_includes_target_unit_limit(tmp_path: Path, monkeypatch) -> None:
    import json

    p = tmp_path / "config.yaml"
    p.write_text("clusters:\n  c:\n    host: h\n    user: u\n    budget:\n      unit: jobh\n")
    monkeypatch.setenv("CTUN_CONFIG", str(p))
    monkeypatch.setattr("cluster_tunnel.ssh.is_live", lambda spec: False)
    monkeypatch.setattr("cluster_tunnel.session.load", lambda name: None)
    r = CliRunner().invoke(cli, ["status", "--json"])
    assert r.exit_code == 0
    rows = json.loads(r.output)
    assert len(rows) == 1
    row = rows[0]
    for key in ("cluster", "target", "live", "limit", "unit", "used"):
        assert key in row, key
    assert row["target"] == "u@h"
    assert row["unit"] == "jobh"   # no session -> falls back to configured budget unit
    assert row["limit"] is None    # no active session


# --- jobs overview -------------------------------------------------------------


def _patch_jobs(monkeypatch, *, live=True, jobs=None, error=None, accounting_error=None) -> None:
    """Isolate `jobs` from real ssh: stub conn_spec/is_live and jobs.query."""
    monkeypatch.setattr("cluster_tunnel.ssh.conn_spec", lambda config, name: object())
    monkeypatch.setattr("cluster_tunnel.ssh.is_live", lambda spec: live)

    def fake_query(spec, user, since_minutes):
        from cluster_tunnel.jobs import Overview

        if error is not None:
            raise RuntimeError(error)
        return Overview("haic", jobs or [], accounting_error)

    monkeypatch.setattr("cluster_tunnel.jobs.query", fake_query)
    monkeypatch.setattr("cluster_tunnel.records.list_recent", lambda spec, since, ids: [])


def test_jobs_renders_table(tmp_path: Path, monkeypatch) -> None:
    from cluster_tunnel.jobs import Job

    _cfg(tmp_path, monkeypatch)
    _patch_jobs(monkeypatch, jobs=[
        Job("active", "966737", "RUNNING", "14:44", "7:00:00", "booster", "1", "2026-10-13T14:02:11", "train.sh"),
    ])
    r = CliRunner().invoke(cli, ["-t", "localhost", "jobs"])
    assert r.exit_code == 0
    out = _norm(r)
    assert "966737" in out and "RUNNING" in out


def test_jobs_notes_down_tunnel(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    _patch_jobs(monkeypatch, live=False)
    r = CliRunner().invoke(cli, ["-t", "localhost", "jobs"])
    assert r.exit_code == 0
    assert "tunnel down" in _norm(r)


def test_jobs_json_shape(tmp_path: Path, monkeypatch) -> None:
    import json

    from cluster_tunnel.jobs import Job

    _cfg(tmp_path, monkeypatch)
    _patch_jobs(monkeypatch, jobs=[
        Job("done", "960652", "CANCELLED by 30927", "01:56:26", "07:00:00", "booster", "1", "2026-10-13T12:00:00", "r.sh",
            submit="2026-10-13T08:00:00", eligible="2026-10-13T09:00:00", end="2026-10-13T13:56:26", cpus="8", gpus="4"),
    ])
    r = CliRunner().invoke(cli, ["-t", "localhost", "jobs", "--since", "2h", "--json"])
    assert r.exit_code == 0
    payload = json.loads(r.output)
    assert payload["since_minutes"] == 120
    assert payload["clusters"][0]["cluster"] == "localhost"
    assert payload["clusters"][0]["slurm_cluster"] == "haic"
    job = payload["clusters"][0]["jobs"][0]
    assert job["jobid"] == "960652"
    assert job["state"] == "CANCELLED by 30927"  # full raw state kept in JSON
    assert job["start"] == "2026-10-13T12:00:00"
    assert (job["submit"], job["eligible"], job["end"]) == (
        "2026-10-13T08:00:00", "2026-10-13T09:00:00", "2026-10-13T13:56:26"
    )
    assert (job["cpus"], job["gpus"]) == ("8", "4")


def test_jobs_query_error_is_surfaced_not_fatal(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    _patch_jobs(monkeypatch, error="squeue not found")
    r = CliRunner().invoke(cli, ["-t", "localhost", "jobs"])
    assert r.exit_code == 0
    assert "could not query jobs" in _norm(r)


def test_jobs_shows_an_accounting_error_and_still_lists_the_active_jobs(tmp_path: Path, monkeypatch) -> None:
    import json

    from cluster_tunnel.jobs import Job

    _cfg(tmp_path, monkeypatch)
    active = Job("active", "101", "RUNNING", "1:00", "2:00:00", "gpu", "1", "N/A", "train")
    _patch_jobs(monkeypatch, jobs=[active], accounting_error="sacct: error: [too wide]")
    out = _norm(CliRunner().invoke(cli, ["-t", "localhost", "jobs"]))
    assert "finished jobs missing or incomplete: sacct: error: [too wide]" in out and "101" in out

    [entry] = json.loads(CliRunner().invoke(cli, ["-t", "localhost", "jobs", "--json"]).output)["clusters"]
    assert entry["accounting_error"] == "sacct: error: [too wide]"
    assert entry["error"] is None and [job["jobid"] for job in entry["jobs"]] == ["101"]

    _patch_jobs(monkeypatch, jobs=[active])
    [entry] = json.loads(CliRunner().invoke(cli, ["-t", "localhost", "jobs", "--json"]).output)["clusters"]
    assert entry["accounting_error"] is None


def test_jobs_rejects_bad_since(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    r = CliRunner().invoke(cli, ["-t", "localhost", "jobs", "--since", "bogus"])
    assert r.exit_code != 0
    assert "invalid duration" in _norm(r)


# --- run exit codes ------------------------------------------------------------
# `run` gives its own preflight failures stable exit codes + a `ctun-error:` marker,
# while still propagating the remote command's exit code unchanged.


def _patch_run(monkeypatch, *, live=True, decision=None, run_rc=0) -> None:
    """Isolate `run` from real ssh: stub conn_spec/is_live/run + budget.decide."""
    monkeypatch.setattr("cluster_tunnel.ssh.conn_spec", lambda config, name: object())
    monkeypatch.setattr("cluster_tunnel.ssh.is_live", lambda spec: live)
    monkeypatch.setattr("cluster_tunnel.ssh.run", lambda spec, tokens, tty=False, on_line=None: run_rc)
    monkeypatch.setattr("cluster_tunnel.cmdlog.record", lambda name, tokens: None)
    if decision is not None:
        monkeypatch.setattr("cluster_tunnel.budget.decide", lambda *a, **k: decision)


def test_run_no_live_tunnel_exit_10(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    _patch_run(monkeypatch, live=False)
    r = CliRunner().invoke(cli, ["-t", "localhost", "run", "--", "squeue"])
    assert r.exit_code == ExitCode.LOGIN_REQUIRED
    assert "ctun-error: login_required" in r.output


def test_run_budget_exhausted_exit_11(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    d = Decision(False, "session budget exhausted: 150 >= 100 jobh", 150.0, 100.0, "jobh")
    _patch_run(monkeypatch, decision=d)
    r = CliRunner().invoke(cli, ["-t", "localhost", "run", "--", "sbatch", "j"])
    assert r.exit_code == ExitCode.BUDGET_EXHAUSTED
    assert "ctun-error: budget_exhausted" in r.output


def test_run_budget_guard_error_exit_12(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    d = Decision(False, "budget probe failed: boom (fail-closed: blocked)", None, 100.0, "jobh")
    _patch_run(monkeypatch, decision=d)
    r = CliRunner().invoke(cli, ["-t", "localhost", "run", "--", "sbatch", "j"])
    assert r.exit_code == ExitCode.BUDGET_GUARD_ERROR
    assert "ctun-error: budget_guard_error" in r.output


def test_run_dry_run_blocked_exits_with_code(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    d = Decision(False, "session budget exhausted", 150.0, 100.0, "jobh")
    _patch_run(monkeypatch, decision=d)
    r = CliRunner().invoke(cli, ["-t", "localhost", "run", "-n", "--", "sbatch", "j"])
    assert r.exit_code == ExitCode.BUDGET_EXHAUSTED
    assert "ctun-error: budget_exhausted" in r.output
    assert "BLOCK" in _norm(r)


def test_run_dry_run_allowed_exits_zero(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    d = Decision(True, "within budget", 5.0, 100.0, "jobh")
    _patch_run(monkeypatch, decision=d)
    r = CliRunner().invoke(cli, ["-t", "localhost", "run", "-n", "--", "sbatch", "j"])
    assert r.exit_code == 0
    assert "ALLOW" in _norm(r)


def test_run_propagates_remote_exit_code(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    d = Decision(True, "not a guarded command")
    _patch_run(monkeypatch, decision=d, run_rc=3)
    r = CliRunner().invoke(cli, ["-t", "localhost", "run", "--", "false"])
    assert r.exit_code == 3


def test_run_warns_when_near_budget_limit(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    d = Decision(True, "within budget", 90.0, 100.0, "jobh")  # 90% used
    _patch_run(monkeypatch, decision=d, run_rc=0)
    r = CliRunner().invoke(cli, ["-t", "localhost", "run", "--", "sbatch", "j"])
    assert r.exit_code == 0
    out = _norm(r)
    assert "approaching limit" in out
    assert "90% used" in out


def test_run_no_warning_when_well_under_budget(tmp_path: Path, monkeypatch) -> None:
    _cfg(tmp_path, monkeypatch)
    d = Decision(True, "within budget", 10.0, 100.0, "jobh")  # 10% used
    _patch_run(monkeypatch, decision=d, run_rc=0)
    r = CliRunner().invoke(cli, ["-t", "localhost", "run", "--", "sbatch", "j"])
    assert r.exit_code == 0
    out = _norm(r)
    assert "approaching limit" not in out
    assert "10 / 100 jobh used" in out


# --- Windows (WSL bridge) ----------------------------------------------------------


def test_windows_login_stops_on_preflight_problems(tmp_path: Path, monkeypatch) -> None:
    from cluster_tunnel import wsl

    _cfg(tmp_path, monkeypatch)
    monkeypatch.setattr(wsl, "enabled", lambda: True)
    problems = ["WSL distro 'Debian' lacks rsync; install inside WSL."]
    monkeypatch.setattr(wsl, "preflight", lambda distro=None: wsl.Preflight("Debian", problems))
    r = CliRunner().invoke(cli, ["-t", "localhost", "login"])
    assert r.exit_code == 1
    assert "'Debian' lacks rsync" in _norm(r)


def test_windows_login_names_the_wsl_distro(tmp_path: Path, monkeypatch) -> None:
    from cluster_tunnel import paths, ssh, wsl

    _cfg(tmp_path, monkeypatch)
    monkeypatch.setattr(paths, "cache_dir", lambda: tmp_path / "cache")
    monkeypatch.setattr(wsl, "enabled", lambda: True)
    monkeypatch.setattr(wsl, "preflight", lambda distro=None: wsl.Preflight("Ubuntu-24.04"))
    live = iter([False, True])
    monkeypatch.setattr(ssh, "is_live", lambda spec: next(live))
    monkeypatch.setattr(ssh, "open_master", lambda spec, verbose=0: 0)
    r = CliRunner().invoke(cli, ["-t", "localhost", "login"])
    assert r.exit_code == 0, r.output
    assert "WSL distro Ubuntu-24.04" in _norm(r)


def test_transfer_reports_wsl_path_errors(tmp_path: Path, monkeypatch) -> None:
    from cluster_tunnel import wsl

    _cfg(tmp_path, monkeypatch)
    monkeypatch.setattr("cluster_tunnel.ssh.is_live", lambda spec: True)

    def fail_translation(*args, **kwargs):
        raise wsl.WslError("cannot translate 'Z:\\x' to a WSL path: no such drive")

    monkeypatch.setattr("cluster_tunnel.transfer.run_transfer", fail_translation)
    r = CliRunner().invoke(cli, ["-t", "localhost", "upload", "Z:\\x", "data"])
    assert r.exit_code == 1
    assert "cannot translate" in _norm(r)
