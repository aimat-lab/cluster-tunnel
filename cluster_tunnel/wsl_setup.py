"""``ctun wsl-setup``: install ctun in WSL, and move an older ctun's files there.

Until 0.10, ctun kept its config and session state on Windows. Live tunnels survive the
move: their control sockets were in WSL already.
"""

from __future__ import annotations

import io
import sys
import tarfile
import time
from pathlib import Path
from typing import Optional, Sequence

import yaml

from cluster_tunnel import paths, wsl, wsl_install
from cluster_tunnel.constants import get_version
from cluster_tunnel.forward import SETUP_COMMAND
from cluster_tunnel.wsl import DISTRO_VARIABLE

# Reads the archive on stdin. What is replaced goes to $1 beside it first.
_UNPACK = r"""
set -e
umask 077
config="${XDG_CONFIG_HOME:-$HOME/.config}/cluster-tunnel"
cache="${XDG_CACHE_HOME:-$HOME/.cache}/cluster-tunnel"
new=$(mktemp -d)
trap 'rm -rf "$new"' EXIT
tar -xf - -C "$new"
replace() {  # replace <dir> <name>
  [ -e "$new/$2" ] || return 0
  mkdir -p "$1"
  if [ -e "$1/$2" ]; then mkdir -p "$1/$backup"; mv "$1/$2" "$1/$backup/"; fi
  mv "$new/$2" "$1/$2"
}
backup=$1
replace "$config" config.yaml
replace "$config" budget
replace "$cache" sessions
replace "$cache" cmdlog
"""

_CLUSTERS_IN_WSL = r"""
cat "${XDG_CONFIG_HOME:-$HOME/.config}/cluster-tunnel/config.yaml" 2>/dev/null || true
"""


def main(args: Sequence[str]) -> int:
    if any(arg not in ("-y", "--yes") for arg in args):
        print(
            f"Usage: ctun {SETUP_COMMAND} [-y]\n\n"
            "Installs this ctun version in WSL, and uv if it is missing. Then moves the config,\n"
            "budget scripts and sessions of ctun 0.10 or older from Windows into WSL.\n"
            "  -y, --yes  Don't ask.",
            file=sys.stderr,
        )
        return 2

    config_path = paths.local_config_dir() / "config.yaml"
    has_config = config_path.exists()
    config = config_path.read_text(encoding="utf-8") if has_config else ""

    configured_distro = (_yaml(config).get("defaults") or {}).get("wsl_distro")
    distro = wsl.distro_name() or configured_distro
    ready = wsl.preflight(distro)
    if not ready.ok:
        print("\n".join(ready.problems), file=sys.stderr)
        return 1

    version, version_in_wsl = get_version(), wsl_install.installed_version(distro)
    needs_install = version_in_wsl != version
    if not needs_install and not has_config:
        print(f"Nothing to do: ctun {version} is in WSL (distro {ready.distro}), and no config is left on Windows.")
        return 0

    backup = f"replaced-{time.strftime('%Y%m%d-%H%M%S')}"
    if needs_install:
        replaced = f", replacing {version_in_wsl}" if version_in_wsl else ""
        print(f"Install ctun {version} in WSL (distro {ready.distro}){replaced}, and uv if it is missing.")
    if has_config:
        _print_move(config_path, config, ready.distro, distro, backup)
    if "-y" not in args and "--yes" not in args and not _confirmed():
        print("Nothing changed.")
        return 1

    if needs_install:
        print("Installing; this can take a few minutes...", flush=True)
        error = wsl_install.install(version, distro)
        if error is not None:
            print(f"Could not install ctun in WSL: {error}", file=sys.stderr)
            return 1
        print(f"Installed ctun {version} in WSL.")
    if has_config and not _move(config_path, distro, backup):
        return 1
    if configured_distro and not wsl.distro_name():
        print(f"`wsl_distro` no longer works in the config. Set it once with: setx {DISTRO_VARIABLE} {configured_distro}")
    return 0


def _print_move(config_path: Path, config: str, distro_label: str, distro: Optional[str], backup: str) -> None:
    existing = wsl.run(["sh", "-c", _CLUSTERS_IN_WSL], distro, timeout=wsl.QUICK_TIMEOUT).stdout
    print(f"Move ctun's config into WSL (distro {distro_label}).")
    print(f"  from Windows:  {config_path}\n                 clusters: {_cluster_names(config)}")
    if existing:
        print(f"  replaces:      the config in WSL; clusters: {_cluster_names(existing)}")
        print(f"                 kept in its folder, under {backup}/")


def _move(config_path: Path, distro: Optional[str], backup: str) -> bool:
    """Copy the config and state into WSL and rename the Windows config; False if the copy failed."""
    unpacked = wsl.run(["sh", "-c", _UNPACK, "sh", backup], distro, stdin=_archive(), timeout=wsl.QUICK_TIMEOUT)
    if unpacked.returncode != 0:
        print(f"Could not write the config in WSL: {unpacked.stderr.strip()}", file=sys.stderr)
        return False
    moved = config_path.rename(config_path.with_name(f"{config_path.name}.moved-to-wsl-{time.strftime('%Y%m%d-%H%M%S')}"))
    print(f"Moved the config. The old one stays on Windows as {moved.name}.")
    return True


def _yaml(text: str) -> dict:
    loaded = yaml.safe_load(text)
    return loaded if isinstance(loaded, dict) else {}


def _cluster_names(config: str) -> str:
    return ", ".join(_yaml(config).get("clusters") or {}) or "none"


def _confirmed() -> bool:
    try:
        return input("Continue? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:  # nobody is there to answer
        print(f"\nRun it in a terminal, or with `ctun {SETUP_COMMAND} --yes`.", file=sys.stderr)
        return False


def _archive() -> bytes:
    """A tar of the config, budget scripts, sessions and command logs, with Unix line ends."""
    config, cache = paths.local_config_dir(), paths.local_cache_dir()
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w") as tar:
        _add(tar, config / "config.yaml", "config.yaml")
        for folder in (config / "budget", cache / "sessions", cache / "cmdlog"):
            for file in sorted(folder.glob("*")):
                if file.is_file():
                    _add(tar, file, f"{folder.name}/{file.name}")
    return packed.getvalue()


def _add(tar: tarfile.TarFile, file: Path, name: str) -> None:
    content = file.read_bytes().replace(b"\r\n", b"\n")
    entry = tarfile.TarInfo(name)
    entry.size = len(content)
    entry.mtime = int(file.stat().st_mtime)
    entry.mode = 0o700 if file.suffix == ".sh" else 0o600
    tar.addfile(entry, io.BytesIO(content))
