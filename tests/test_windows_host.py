"""ctun in WSL, started from Windows: paths, the desktop and named pipes there."""

from __future__ import annotations

import subprocess
import sys

import pytest

from cluster_tunnel import login_bridge, popup, windows_host


@pytest.fixture
def from_windows(monkeypatch):
    monkeypatch.setenv(windows_host.PYTHON_VARIABLE, sys.executable)


def _wslpath(monkeypatch, returncode: int = 0) -> list:
    """Stand in for ``wslpath``; returns the paths it was asked for."""
    asked: list = []

    def run(argv, **kwargs):
        asked.append(argv[-1])
        return subprocess.CompletedProcess(argv, returncode, "/mnt/c/data\n" if returncode == 0 else "", "no such drive")

    monkeypatch.setattr(windows_host.subprocess, "run", run)
    return asked


@pytest.mark.parametrize("path", ["C:\\data", "C:/data", ".\\data", "\\\\srv\\data"])
def test_translates_a_windows_path(from_windows, monkeypatch, path: str) -> None:
    asked = _wslpath(monkeypatch)
    assert windows_host.local_path(path) == "/mnt/c/data"
    assert asked == [path]


@pytest.mark.parametrize("path", ["C:\\data\\", "C:/data/"])
def test_keeps_the_trailing_separator(from_windows, monkeypatch, path: str) -> None:
    _wslpath(monkeypatch)
    assert windows_host.local_path(path) == "/mnt/c/data/"


@pytest.mark.parametrize("path", ["/home/u/data", "data", "./data", "~/data"])
def test_leaves_a_linux_path_alone(from_windows, monkeypatch, path: str) -> None:
    assert _wslpath(monkeypatch) == []
    assert windows_host.local_path(path) == path


def test_a_backslash_is_an_ordinary_character_when_started_in_linux(monkeypatch) -> None:
    monkeypatch.delenv(windows_host.PYTHON_VARIABLE, raising=False)
    assert windows_host.local_path("odd\\name") == "odd\\name"


def test_an_unreachable_path_says_so(from_windows, monkeypatch) -> None:
    _wslpath(monkeypatch, returncode=1)
    with pytest.raises(FileNotFoundError, match="WSL cannot reach 'Z:.*no such drive"):
        windows_host.local_path("Z:\\data")


@pytest.mark.skipif(sys.platform == "win32", reason="ctun in WSL")
def test_the_login_dialog_runs_on_the_windows_desktop(from_windows, monkeypatch) -> None:
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert popup._candidate_pythons() == [sys.executable]


@pytest.mark.skipif(sys.platform == "win32", reason="ctun in WSL")
def test_the_login_bridge_goes_through_windows_for_a_named_pipe(from_windows, monkeypatch) -> None:
    sent = {}

    def exchange(address, request, timeout):
        sent.update(address=address, request=request)
        return b'{"status": "live"}\n'

    monkeypatch.setattr(windows_host, "exchange_over_pipe", exchange)
    monkeypatch.setenv(login_bridge.BRIDGE_VARIABLE, r"\\.\pipe\ctun-vscode-1")
    assert login_bridge.log_in("demo", 20, config="/c.yaml", timeout=5).status == "live"
    assert sent["address"] == r"\\.\pipe\ctun-vscode-1"


def test_a_missing_pipe_is_an_os_error(from_windows, tmp_path) -> None:
    with pytest.raises(OSError):
        windows_host.exchange_over_pipe(str(tmp_path / "gone"), b"{}\n", timeout=20)


def test_a_silent_pipe_times_out(from_windows, monkeypatch) -> None:
    monkeypatch.setattr(windows_host, "_PIPE_EXCHANGE", "import time; time.sleep(20)")
    with pytest.raises(TimeoutError):
        windows_host.exchange_over_pipe("pipe", b"{}\n", timeout=0.5)
