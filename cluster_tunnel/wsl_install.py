"""The ``ctun`` in WSL: which version is there, and installing one with uv."""

from __future__ import annotations

from typing import Optional

from cluster_tunnel import wsl
from cluster_tunnel.forward import RUN_CTUN

#: Seconds for downloading uv, a Python and ctun on a slow line.
INSTALL_TIMEOUT = 600

# `--force` also replaces a link to the Windows ctun, which cannot run in WSL.
_INSTALL = r"""
set -e
uv="$HOME/.local/bin/uv"
[ -x "$uv" ] || uv=$(command -v uv || true)
if [ -z "$uv" ]; then
  installer=$(curl -LsSf https://astral.sh/uv/install.sh)
  printf '%s\n' "$installer" | UV_INSTALL_DIR="$HOME/.local/bin" sh
  uv="$HOME/.local/bin/uv"
fi
"$uv" tool install --force "cluster-tunnel==$1"
"""


def installed_version(distro: Optional[str]) -> Optional[str]:
    """The version of the ctun in WSL; ``None`` if none runs there."""
    answer = wsl.run(["sh", "-c", RUN_CTUN, "ctun", "--version"], distro, timeout=wsl.QUICK_TIMEOUT)
    return answer.stdout.strip() if answer.returncode == 0 else None


def install(version: str, distro: Optional[str]) -> Optional[str]:
    """Install that ctun version in WSL, and uv if it is missing; returns the error, if any."""
    result = wsl.run(["sh", "-c", _INSTALL, "sh", version], distro, timeout=INSTALL_TIMEOUT)
    return None if result.returncode == 0 else result.stderr.strip()
