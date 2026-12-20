"""``ctun`` on Windows: hand every command to the ctun installed in WSL.

ssh can only serve the tunnel inside WSL, so ctun runs there as a whole, with its
config and its session state. This module starts it and passes the terminal,
arguments and exit code through.

It imports none of the CLI, so a command starts fast.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from typing import Optional, Sequence

from cluster_tunnel import paths, wsl
from cluster_tunnel.constants import ERROR_MARKERS, ExitCode
from cluster_tunnel.windows_host import PYTHON_VARIABLE

#: Picks a WSL distro other than the default one.
DISTRO_VARIABLE = "CTUN_WSL_DISTRO"

#: Moves the config of an older ctun from Windows into WSL (:mod:`cluster_tunnel.wsl_setup`).
SETUP_COMMAND = "wsl-setup"

_SETUP_NEEDED_LINE = f"ctun-error: {ERROR_MARKERS[ExitCode.WSL_SETUP_NEEDED]}"

#: Options of the root command that take a value.
_ROOT_OPTIONS_WITH_VALUE = ("-t", "--target", "-c", "--config", "--init-completion")

#: What the ctun in WSL may see of this process's environment; ``/p`` translates a path.
_PASSED_VARIABLES = (
    "CTUN_CONFIG",
    "CTUN_LOGIN_BRIDGE",
    f"{PYTHON_VARIABLE}/p",
    "_CTUN_COMPLETE",
    "COMP_WORDS",
    "COMP_CWORD",
)

# `wsl.exe -e` starts no login shell, so ~/.local/bin is not on PATH. A Windows program
# (it starts with "MZ"), such as a link to this very ctun, would forward in a circle.
_RUN_CTUN = rf"""
for ctun in "$HOME/.local/bin/ctun" "$(command -v ctun)"; do
  [ -x "$ctun" ] && [ "$(head -c 2 "$ctun" | tr -d '\0')" != MZ ] && exec "$ctun" "$@"
done
echo "ctun is not installed in WSL (distro ${{WSL_DISTRO_NAME:-?}}). Open WSL and run:" >&2
[ -L "$HOME/.local/bin/ctun" ] && echo "  rm ~/.local/bin/ctun    # a link to the Windows ctun" >&2
echo "  uv tool install cluster-tunnel" >&2
echo "{_SETUP_NEEDED_LINE}" >&2
exit {ExitCode.WSL_SETUP_NEEDED:d}
"""


def main(args: Sequence[str]) -> int:
    """Run ``ctun ARGS`` in WSL and return its exit code."""
    command = _subcommand(args)
    if command == SETUP_COMMAND:
        from cluster_tunnel import wsl_setup

        return wsl_setup.main(args[list(args).index(SETUP_COMMAND) + 1:])

    windows_config = paths.config_dir() / "config.yaml"
    if command is not None and windows_config.exists():
        print(
            f"ctun now runs in WSL, but its config is still on Windows: {windows_config}\n"
            f"Move it once with: ctun {SETUP_COMMAND}\n{_SETUP_NEEDED_LINE}",
            file=sys.stderr,
        )
        return ExitCode.WSL_SETUP_NEEDED

    # Ctrl+C reaches the ctun in WSL too; it decides how to end.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        return subprocess.run(
            wsl.wrap(["sh", "-c", _RUN_CTUN, "ctun", *args], os.environ.get(DISTRO_VARIABLE)),
            # wsl.exe reads all of its input even when ctun doesn't, e.g. the rest of a
            # `while read` loop around it.
            stdin=None if _reads_stdin(command, args) else subprocess.DEVNULL,
            env=_environment(),
        ).returncode
    except FileNotFoundError:
        print(
            "ctun needs WSL 2. Install it with `wsl --install` in an administrator PowerShell.\n" + _SETUP_NEEDED_LINE,
            file=sys.stderr,
        )
        return ExitCode.WSL_SETUP_NEEDED


def _subcommand(args: Sequence[str]) -> Optional[str]:
    """The command in ``args``, past the root options; ``None`` for e.g. ``--version``."""
    remaining = iter(args)
    for arg in remaining:
        if arg in _ROOT_OPTIONS_WITH_VALUE:
            next(remaining, None)
        elif not arg.startswith("-"):
            return arg
    return None


def _reads_stdin(command: Optional[str], args: Sequence[str]) -> bool:
    return sys.stdin.isatty() or command == "run" or "--credentials-stdin" in args


def _environment() -> dict[str, str]:
    """This environment, with ``WSLENV`` naming what crosses into WSL."""
    shared = [entry for entry in os.environ.get("WSLENV", "").split(":") if entry]
    return {
        **os.environ,
        PYTHON_VARIABLE: sys.executable,
        "WSLENV": ":".join([*shared, *_PASSED_VARIABLES]),
        # wsl.exe writes its own messages as UTF-16 unless asked for UTF-8.
        "WSL_UTF8": "1",
    }
