"""ctun on Windows: forwarding to the ctun in WSL."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from cluster_tunnel import forward, paths, windows_host, wsl
from cluster_tunnel.constants import ExitCode


@pytest.fixture
def config_dir(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(paths, "config_dir", lambda: tmp_path)
    return tmp_path


@pytest.fixture
def started(config_dir, monkeypatch) -> dict:
    """Stand in for wsl.exe; holds the call it got."""
    call: dict = {}

    def run(argv, **kwargs):
        call.update(argv=argv, **kwargs)
        return subprocess.CompletedProcess(argv, 11)

    monkeypatch.setattr(forward.subprocess, "run", run)
    monkeypatch.setattr(forward.signal, "signal", lambda *args: None)
    monkeypatch.setattr(forward.sys.stdin, "isatty", lambda: False, raising=False)
    monkeypatch.delenv(forward.DISTRO_VARIABLE, raising=False)
    return call


def test_passes_the_arguments_and_the_exit_code_through(started) -> None:
    args = ["-t", "demo", "run", "--", "echo", "a b", "$HOME", ""]
    assert forward.main(args) == 11
    assert started["argv"] == ["wsl.exe", "-e", "sh", "-c", forward._RUN_CTUN, "ctun", *args]


def test_a_variable_picks_the_distro(started, monkeypatch) -> None:
    monkeypatch.setenv(forward.DISTRO_VARIABLE, "Debian")
    forward.main(["status"])
    assert started["argv"][:4] == ["wsl.exe", "-d", "Debian", "-e"]


def test_shares_the_bridge_and_this_python_with_wsl(started, monkeypatch) -> None:
    monkeypatch.setenv("WSLENV", "MINE/p")
    forward.main(["status"])
    shared = started["env"]["WSLENV"].split(":")
    assert {"MINE/p", "CTUN_LOGIN_BRIDGE", "CTUN_WINDOWS_PYTHON/p"} <= set(shared)
    assert started["env"][windows_host.PYTHON_VARIABLE] == sys.executable


@pytest.mark.parametrize(
    "args, reads",
    [
        (["-t", "x", "run", "--", "cat"], True),
        (["-t", "x", "login", "--credentials-stdin"], True),
        (["-t", "x", "status"], False),
        (["-t", "run", "status"], False),
    ],
)
def test_only_commands_that_read_stdin_get_it(started, args: list, reads: bool) -> None:
    forward.main(args)
    assert started["stdin"] == (None if reads else subprocess.DEVNULL)


def test_a_config_left_on_windows_stops_every_command(started, config_dir: Path, capsys) -> None:
    (config_dir / "config.yaml").write_text("clusters: {}\n", encoding="utf-8")
    assert forward.main(["status"]) == ExitCode.WSL_SETUP_NEEDED
    assert "ctun wsl-setup" in capsys.readouterr().err
    assert started == {}
    assert forward.main(["--version"]) == 11


def test_without_wsl_says_how_to_install_it(started, monkeypatch, capsys) -> None:
    def missing(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(forward.subprocess, "run", missing)
    assert forward.main(["status"]) == ExitCode.WSL_SETUP_NEEDED
    assert "wsl --install" in capsys.readouterr().err


# --- the shell code that finds ctun in WSL ---------------------------------------------

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="runs in WSL")


def _run_ctun(home: Path, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "HOME": str(home), "PATH": "/usr/bin:/bin"}
    return subprocess.run(["sh", "-c", forward._RUN_CTUN, "ctun", *args], env=env, capture_output=True, text=True, encoding="utf-8")


def _install(home: Path, content: bytes) -> None:
    program = home / ".local" / "bin" / "ctun"
    program.parent.mkdir(parents=True)
    program.write_bytes(content)
    program.chmod(0o755)


@posix_only
def test_starts_the_ctun_in_the_home_folder(tmp_path: Path) -> None:
    _install(tmp_path, b'#!/bin/sh\nprintf "<%s>" "$@"\nexit 3\n')
    res = _run_ctun(tmp_path, "a b", "", "*")
    assert (res.returncode, res.stdout) == (3, "<a b><><*>")


@posix_only
@pytest.mark.skipif(shutil.which("ctun", path="/usr/bin:/bin") is not None, reason="ctun is installed system-wide")
@pytest.mark.parametrize("content", [None, b"MZ\x90\x00 a Windows program"])
def test_never_starts_a_windows_program(tmp_path: Path, content) -> None:
    if content is not None:
        _install(tmp_path, content)
    res = _run_ctun(tmp_path, "status")
    assert res.returncode == ExitCode.WSL_SETUP_NEEDED
    assert "ctun-error: wsl_setup_needed" in res.stderr
    assert "uv tool install cluster-tunnel" in res.stderr
