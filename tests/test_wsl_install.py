"""Installing ctun in WSL: the shell code, run here with stand-ins for uv and curl."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from cluster_tunnel import wsl, wsl_install

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="runs the WSL side locally")

FAKE_UV = '#!/bin/sh\necho "$@" > "$HOME/uv-arguments"\n'


def _program(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    """A WSL home folder; ``wsl.run`` runs its programs here, with only ``tools`` before the system's."""
    env = {"PATH": f"{tmp_path / 'tools'}:/usr/bin:/bin", "HOME": str(tmp_path)}

    def run(argv, distro=None, *, stdin=b"", timeout=None):
        return subprocess.run(argv, input="", capture_output=True, env=env, text=True, encoding="utf-8")

    monkeypatch.setattr(wsl, "run", run)
    return tmp_path


def test_uses_the_uv_that_is_there(home: Path) -> None:
    _program(home / ".local/bin/uv", FAKE_UV)
    _program(home / "tools/curl", "#!/bin/sh\nexit 1\n")
    assert wsl_install.install("1.2.3", None) is None
    assert (home / "uv-arguments").read_text(encoding="utf-8") == "tool install --force cluster-tunnel==1.2.3\n"


def test_installs_a_missing_uv_first(home: Path) -> None:
    _program(home / "uv-download", FAKE_UV)
    installer = 'mkdir -p "$UV_INSTALL_DIR" && cp "$HOME/uv-download" "$UV_INSTALL_DIR/uv"'
    _program(home / "tools/curl", f"#!/bin/sh\ncat <<'END'\n{installer}\nEND\n")
    assert wsl_install.install("1.2.3", None) is None
    assert (home / "uv-arguments").exists()


def test_a_failed_download_is_reported(home: Path) -> None:
    _program(home / "tools/curl", "#!/bin/sh\necho 'could not resolve host' >&2\nexit 6\n")
    assert wsl_install.install("1.2.3", None) == "could not resolve host"


def test_reads_the_installed_version(home: Path) -> None:
    assert wsl_install.installed_version(None) is None
    _program(home / ".local/bin/ctun", "#!/bin/sh\necho 1.2.3\n")
    assert wsl_install.installed_version(None) == "1.2.3"
