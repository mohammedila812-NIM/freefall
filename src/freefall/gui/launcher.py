"""Frozen Windows executable entrypoint supporting both GUI and `--brain-serve` modes."""

from __future__ import annotations

import multiprocessing
import sys

_CLI_SUBCOMMANDS = frozenset(
    {
        "run",
        "doctor",
        "models",
        "replay",
        "bench",
        "serve",
        "speech-model",
        "mcp",
        "update",
        "notes",
        "gui",
        "-h",
        "--help",
        "--version",
    }
)


def main(argv: list[str] | None = None) -> int:
    multiprocessing.freeze_support()
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["--brain-serve"]:
        from freefall.cli import main as cli_main

        return cli_main(["serve", *args[1:]])
    if args and args[0] in _CLI_SUBCOMMANDS:
        from freefall.cli import main as cli_main

        return cli_main(args)
    from freefall.gui.app import main as gui_main

    return gui_main(args)


if __name__ == "__main__":
    sys.exit(main())
