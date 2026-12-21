"""The Windows side of a ctun in WSL that was started from Windows.

The forwarder (:mod:`cluster_tunnel.forward`) names its own Python in
``CTUN_WINDOWS_PYTHON``. Through it, ctun in WSL shows a window on the Windows
desktop and talks to a Windows named pipe, neither of which Linux can do itself.
"""

from __future__ import annotations

import os
import re
import subprocess
from typing import Optional

PYTHON_VARIABLE = "CTUN_WINDOWS_PYTHON"

PIPE_PREFIX = "\\\\.\\pipe\\"

_WINDOWS_PATH = re.compile(r"^[A-Za-z]:(/|$)|\\")

_PIPE_EXCHANGE = """
import sys
with open(sys.argv[1], "r+b", buffering=0) as pipe:
    pipe.write(sys.stdin.buffer.readline())
    sys.stdout.buffer.write(pipe.readline())
"""


def python() -> Optional[str]:
    """The Windows Python, as a path in WSL; ``None`` when ctun was not started from Windows."""
    return os.environ.get(PYTHON_VARIABLE) or None


def local_path(path: str) -> str:
    """``path`` as WSL names it, when ctun was started from Windows with a Windows path.

    A trailing separator is kept: rsync copies a directory's contents for ``dir/``,
    but the directory itself for ``dir``. Raises ``FileNotFoundError`` when WSL can't reach it.
    """
    if python() is None or not _WINDOWS_PATH.search(path):
        return path
    res = subprocess.run(["wslpath", "-u", path], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8")
    translated = res.stdout.strip()
    if res.returncode != 0 or not translated:
        raise FileNotFoundError(f"WSL cannot reach '{path}': {res.stderr.strip() or 'wslpath failed'}")
    if path.endswith(("/", "\\")) and not translated.endswith("/"):
        translated += "/"
    return translated


def exchange_over_pipe(address: str, request: bytes, timeout: float) -> bytes:
    """Send ``request`` to the Windows named pipe ``address`` and return its reply line.

    Raises ``OSError`` when it can't be reached and ``TimeoutError`` after ``timeout`` seconds.
    """
    interpreter = python()
    if interpreter is None:
        raise OSError("ctun was not started from Windows")
    try:
        res = subprocess.run(
            [interpreter, "-I", "-c", _PIPE_EXCHANGE, address], input=request, capture_output=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        raise TimeoutError from None
    if res.returncode != 0:
        raise OSError(res.stderr.decode("utf-8", "replace").strip())
    return res.stdout
