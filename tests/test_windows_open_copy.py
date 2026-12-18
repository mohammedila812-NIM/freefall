"""Windows live `open` and `copy` handlers in Executor / open_win."""

from __future__ import annotations

import asyncio
import sys
from io import BytesIO

import pytest
from PIL import Image

from freefall.act import open_win
from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.types import Frame


def _frame(w: int = 40, h: int = 30) -> Frame:
    img = Image.new("RGB", (w, h), (10, 120, 220))
    buf = BytesIO()
    img.save(buf, "JPEG")
    return Frame(buf.getvalue(), w, h, 0.0)


def test_resolve_open_target_handles_links_folders_and_shortcuts(tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    assert open_win.resolve_open_target("Downloads", home=tmp_path, start_menu_dirs=[]) == (str(downloads), None)
    assert open_win.resolve_open_target("https://example.com", home=tmp_path, start_menu_dirs=[]) == (
        "https://example.com",
        None,
    )
    assert open_win.resolve_open_target("example.com", home=tmp_path, start_menu_dirs=[]) == (
        "https://example.com",
        None,
    )
    launch, err = open_win.resolve_open_target("file:///C:/Windows", home=tmp_path, start_menu_dirs=[])
    assert launch is None and err is not None and "refused" in err
    assert open_win.resolve_open_target("recycle bin", home=tmp_path, start_menu_dirs=[]) == (
        "shell:RecycleBinFolder",
        None,
    )
    assert open_win.resolve_open_target("settings", home=tmp_path, start_menu_dirs=[]) == ("ms-settings:", None)

    menu = tmp_path / "Programs"
    menu.mkdir()
    lnk = menu / "My App.lnk"
    lnk.write_bytes(b"shortcut")
    assert open_win.resolve_open_target("my app", home=tmp_path, start_menu_dirs=[menu]) == (str(lnk), None)

    missing, err = open_win.resolve_open_target("DefinitelyNotInstalledApp123", home=tmp_path, start_menu_dirs=[menu])
    assert missing is None and err is not None and "open_not_found" in err


@pytest.mark.skipif(sys.platform != "win32", reason="Windows clipboard")
def test_copy_region_writes_dib_to_windows_clipboard():
    import win32clipboard

    frame = _frame(40, 30)
    err = open_win.copy_region_to_clipboard(frame, {"x": 4, "y": 5, "w": 16, "h": 12})
    assert err is None
    win32clipboard.OpenClipboard()
    try:
        assert win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_DIB)
        dib = win32clipboard.GetClipboardData(win32clipboard.CF_DIB)
        assert isinstance(dib, bytes) and len(dib) > 40
    finally:
        win32clipboard.CloseClipboard()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows executor live open/copy")
def test_executor_live_open_and_copy_on_windows(monkeypatch):
    opened = []
    monkeypatch.setattr(open_win, "open_target", lambda text: opened.append(text) or None)
    ex = Executor(DryRunBackend(), SessionClock(), live=True)
    res_open = asyncio.run(ex.execute(parse_line('open "https://example.com"'), None))
    assert res_open.error is None and res_open.injected and opened == ["https://example.com"]

    copied = []
    monkeypatch.setattr(open_win, "copy_region_to_clipboard", lambda frame, args: copied.append(args) or None)
    res_copy = asyncio.run(ex.execute(parse_line("copy 0 0 10 10"), _frame()))
    assert res_copy.error is None and res_copy.injected and copied == [{"x": 0, "y": 0, "w": 10, "h": 10}]
