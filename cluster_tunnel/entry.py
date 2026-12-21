"""The ``ctun`` console script: the CLI itself, or on Windows the way to the one in WSL."""

from __future__ import annotations

import sys


def main() -> None:
    # Imported per platform: forwarding must not wait for the CLI's imports.
    if sys.platform == "win32":
        from cluster_tunnel import forward

        sys.exit(forward.main(sys.argv[1:]))

    from cluster_tunnel import cli

    cli.main()
