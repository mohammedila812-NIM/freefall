"""Windows UI Automation (ax.py) and WinFrontApp (focus.py) tests."""

from __future__ import annotations

import os
import sys

import pytest

from freefall.act import ax, focus


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only")
def test_win_front_app_reads_foreground_and_self_exe():
    front = focus.make_front_app()
    assert isinstance(front, focus.WinFrontApp)
    pid = os.getpid()
    name = front.bundle_id(pid)
    assert name is not None and name.lower().endswith(".exe")
    # front_pid may be None in headless sessions; if present it must be an int.
    fg = front.front_pid()
    assert fg is None or isinstance(fg, int)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only")
def test_windows_uia_element_chain_is_fail_soft():
    assert isinstance(ax.is_trusted(), bool)
    # Querying a valid coordinate returns a list (possibly empty on headless desktop), never raises.
    chain = ax.element_chain(0, 0)
    assert isinstance(chain, list)
    assert ax.press(ax.AXElement()) is False


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only")
def test_windows_running_apps_returns_pairs():
    from freefall.cli import _running_apps

    apps = _running_apps()
    assert isinstance(apps, list)
    assert all(isinstance(pair, tuple) and len(pair) == 2 for pair in apps)
