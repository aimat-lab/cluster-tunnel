"""``ctun wsl-setup``: installing ctun in WSL, and the move of config and state there."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from cluster_tunnel import paths, wsl, wsl_install, wsl_setup
from cluster_tunnel.constants import get_version

CONFIG = "clusters:\r\n  demo:\r\n    host: demo\r\n"


@pytest.fixture(autouse=True)
def installed(monkeypatch) -> list:
    """This version is in WSL already; holds the versions that get installed."""
    versions: list = []
    monkeypatch.setattr(wsl_install, "installed_version", lambda distro: get_version())
    monkeypatch.setattr(wsl_install, "install", lambda version, distro: versions.append(version))
    return versions


@pytest.fixture
def no_config(tmp_path: Path, monkeypatch) -> None:
    """A Windows without a ctun config, and a WSL that can carry ctun."""
    monkeypatch.setattr(paths, "local_config_dir", lambda: tmp_path)
    monkeypatch.setattr(wsl, "preflight", lambda distro=None: wsl.Preflight("Ubuntu"))


@pytest.fixture
def windows(tmp_path: Path, monkeypatch) -> Path:
    """The folders of a ctun on Windows, filled."""
    config, cache = tmp_path / "win-config", tmp_path / "win-cache"
    monkeypatch.setattr(paths, "local_config_dir", lambda: config)
    monkeypatch.setattr(paths, "local_cache_dir", lambda: cache)
    files = {
        config / "config.yaml": CONFIG,
        config / "budget" / "demo.sh": "#!/bin/sh\r\necho 1\r\n",
        cache / "sessions" / "demo.json": "{}",
        cache / "cmdlog" / "demo.jsonl": "{}\r\n",
    }
    for file, content in files.items():
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content.encode())
    return config


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    """A WSL home folder; ``wsl.run`` runs its programs here."""
    home = tmp_path / "home"
    home.mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(home)}

    def run(argv, distro=None, *, stdin=b"", timeout=None):
        res = subprocess.run(argv, input=stdin, capture_output=True, env=env)
        return subprocess.CompletedProcess(argv, res.returncode, res.stdout.decode(), res.stderr.decode())

    monkeypatch.setattr(wsl, "run", run)
    monkeypatch.setattr(wsl, "preflight", lambda distro=None: wsl.Preflight(distro or "Ubuntu"))
    return home


posix_only = pytest.mark.skipif(sys.platform == "win32", reason="runs the WSL side locally")


@posix_only
def test_moves_everything_with_unix_line_ends(windows: Path, home: Path) -> None:
    assert wsl_setup.main(["--yes"]) == 0
    config, cache = home / ".config/cluster-tunnel", home / ".cache/cluster-tunnel"
    assert (config / "config.yaml").read_bytes() == CONFIG.replace("\r\n", "\n").encode()
    assert (config / "budget/demo.sh").read_bytes() == b"#!/bin/sh\necho 1\n"
    assert (cache / "sessions/demo.json").exists() and (cache / "cmdlog/demo.jsonl").exists()
    assert (config / "config.yaml").stat().st_mode & 0o777 == 0o600
    assert not (windows / "config.yaml").exists()
    assert list(windows.glob("config.yaml.moved-to-wsl-*")) and not (windows / "config.yaml").exists()


@posix_only
def test_keeps_what_it_replaces_and_the_live_sockets(windows: Path, home: Path, capsys) -> None:
    config, cache = home / ".config/cluster-tunnel", home / ".cache/cluster-tunnel"
    (config / "budget").mkdir(parents=True)
    (cache / "sockets").mkdir(parents=True)
    (config / "config.yaml").write_text("clusters:\n  old: {host: o}\n", encoding="utf-8")
    (cache / "sockets/demo").write_text("", encoding="utf-8")
    assert wsl_setup.main(["-y"]) == 0
    assert "clusters: old" in capsys.readouterr().out
    [kept] = config.glob("replaced-*/config.yaml")
    assert "old" in kept.read_text(encoding="utf-8")
    assert (cache / "sockets/demo").exists()


def test_without_a_yes_nothing_changes(windows: Path, monkeypatch) -> None:
    ran = []
    monkeypatch.setattr(wsl, "preflight", lambda distro=None: wsl.Preflight("Ubuntu"))
    monkeypatch.setattr(wsl, "run", lambda argv, *a, **k: ran.append(argv) or subprocess.CompletedProcess(argv, 0, "", ""))
    monkeypatch.setattr(wsl_setup, "_confirmed", lambda: False)
    assert wsl_setup.main([]) == 1
    assert len(ran) == 1  # only read the config in WSL
    assert (windows / "config.yaml").exists()


def test_no_terminal_counts_as_a_no(windows: Path, monkeypatch, capsys) -> None:
    def no_input(prompt: str) -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", no_input)
    monkeypatch.setattr(wsl, "preflight", lambda distro=None: wsl.Preflight("Ubuntu"))
    monkeypatch.setattr(wsl, "run", lambda argv, *a, **k: subprocess.CompletedProcess(argv, 0, "", ""))
    assert wsl_setup.main([]) == 1
    assert "--yes" in capsys.readouterr().err
    assert (windows / "config.yaml").exists()


def test_a_failed_copy_leaves_the_windows_config(windows: Path, monkeypatch) -> None:
    monkeypatch.setattr(wsl, "preflight", lambda distro=None: wsl.Preflight("Ubuntu"))
    monkeypatch.setattr(wsl, "run", lambda argv, *a, **k: subprocess.CompletedProcess(argv, 1, "", "disk full"))
    assert wsl_setup.main(["-y"]) == 1
    assert (windows / "config.yaml").exists()


def test_the_configured_distro_is_used_and_moves_to_the_variable(windows: Path, monkeypatch, capsys) -> None:
    (windows / "config.yaml").write_text("defaults:\n  wsl_distro: Debian\n", encoding="utf-8")
    monkeypatch.delenv("CTUN_WSL_DISTRO", raising=False)
    used = []
    monkeypatch.setattr(wsl, "preflight", lambda distro=None: used.append(distro) or wsl.Preflight(distro))
    monkeypatch.setattr(wsl, "run", lambda argv, *a, **k: subprocess.CompletedProcess(argv, 0, "", ""))
    assert wsl_setup.main(["-y"]) == 0
    assert used == ["Debian"]
    assert "setx CTUN_WSL_DISTRO Debian" in capsys.readouterr().out


def test_nothing_to_do(no_config, installed: list, capsys) -> None:
    assert wsl_setup.main([]) == 0
    assert "Nothing to do" in capsys.readouterr().out
    assert installed == []


@pytest.mark.parametrize("version_in_wsl", [None, "0.0.1"])
def test_installs_this_version_without_a_config(no_config, installed: list, monkeypatch, version_in_wsl) -> None:
    monkeypatch.setattr(wsl_install, "installed_version", lambda distro: version_in_wsl)
    assert wsl_setup.main(["-y"]) == 0
    assert installed == [get_version()]


def test_without_a_yes_nothing_is_installed(no_config, installed: list, monkeypatch) -> None:
    monkeypatch.setattr(wsl_install, "installed_version", lambda distro: None)
    monkeypatch.setattr(wsl_setup, "_confirmed", lambda: False)
    assert wsl_setup.main([]) == 1
    assert installed == []


def test_a_failed_install_leaves_the_windows_config(windows: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(wsl, "preflight", lambda distro=None: wsl.Preflight("Ubuntu"))
    monkeypatch.setattr(wsl, "run", lambda argv, *a, **k: subprocess.CompletedProcess(argv, 0, "", ""))
    monkeypatch.setattr(wsl_install, "installed_version", lambda distro: None)
    monkeypatch.setattr(wsl_install, "install", lambda version, distro: "no network")
    assert wsl_setup.main(["-y"]) == 1
    assert "no network" in capsys.readouterr().err
    assert (windows / "config.yaml").exists()
