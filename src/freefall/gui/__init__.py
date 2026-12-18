"""Windows desktop GUI shell for Freefall (PySide6)."""

from __future__ import annotations


def run_gui(argv: list[str] | None = None) -> int:
    """Launch the PySide6 Windows tray & popover application."""
    from .app import main

    return main(argv)
