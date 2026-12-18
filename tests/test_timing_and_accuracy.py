"""Tests for click delays, custom process waits, visual decider wiring, and coordinate calibration."""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

from freefall.act.events import OSEvent
from freefall.act.executor import Executor, match_app_wait_ms, parse_app_waits
from freefall.capture import coord_calibrator
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.gui.settings_store import GuiSettings, compute_recipients
from freefall.types import DisplayGeometry, Frame


class _RecordingBackend:
    def __init__(self) -> None:
        self.events: list[OSEvent] = []

    def post(self, e: OSEvent) -> None:
        self.events.append(e)


def test_parse_and_match_app_waits():
    waits = parse_app_waits("chrome.exe=450, msedge.exe=500\ncode=350, bad=xyz, big=99999")
    assert waits["chrome.exe"] == 450
    assert waits["msedge.exe"] == 500
    assert waits["code"] == 350
    assert waits["big"] == 10_000
    assert "bad" not in waits

    assert match_app_wait_ms("Google Chrome", waits) == 450
    assert match_app_wait_ms("chrome.exe", waits) == 450
    assert match_app_wait_ms("code.exe", waits) == 350
    assert match_app_wait_ms("notepad.exe", waits) == 0


def test_executor_click_hold_and_custom_wait_only_when_live():
    backend = _RecordingBackend()
    clock = SessionClock()
    frame = Frame(
        jpeg=b"x",
        width=1280,
        height=720,
        t=0.0,
        seq=1,
        display=DisplayGeometry(1, 0.0, 0.0, 1920.0, 1080.0, 1.0),
    )

    ex = Executor(backend, clock, live=False)
    ex.click_hold_ms = 20
    ex.post_click_wait_ms = 250
    ex.app_waits_ms = {"chrome.exe": 500}
    ex.front_app_fn = lambda: "chrome.exe"

    # Dry-run stays instant and adds no hold sleep
    res_dry = asyncio.run(ex.execute(parse_line("click 100 100"), frame))
    assert res_dry.error is None
    assert not any(ev.kind == "sleep" for ev in res_dry.events)

    # Live applies pointer snap, click hold, and max(min_wait, custom_app_wait)
    ex.live = True
    ex.post_click_wait_ms = 40
    ex.app_waits_ms = {"chrome.exe": 90}
    ex.pointer_snap_fn = lambda gx, gy: (gx + 5.0, gy + 5.0)
    t0 = time.monotonic()
    res_live = asyncio.run(ex.execute(parse_line("click 100 100"), frame))
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    assert res_live.error is None
    assert any(ev.kind == "sleep" and ev.ms == 20 for ev in res_live.events)
    assert elapsed_ms >= 95.0  # 15ms hover + 20ms click hold + 90ms custom wait


def test_gui_settings_timing_visual_decider_and_recipients(tmp_path):
    s = GuiSettings(provider="Gemini", model="gemini-3.1-flash-lite")
    assert s.min_click_wait_ms == 150
    assert s.capture_max_edge == 1920
    assert s.visual_checks is True
    assert s.uia_click_snap is True

    args = s.serve_arguments()
    assert args[:2] == ["--decider", "structured:gemini:gemini-3.1-flash-lite"]

    rec = compute_recipients(s, brain_specs=["structured:gemini:gemini-3.1-flash-lite"])
    assert rec == ["Google"]

    p = tmp_path / "s.json"
    GuiSettings(min_click_wait_ms=300, capture_max_edge=1280, visual_checks=False).save(p)
    loaded = GuiSettings.load(p)
    assert loaded.min_click_wait_ms == 300
    assert loaded.capture_max_edge == 1280
    assert loaded.serve_arguments() == []


def test_coord_calibrator_landmarks_and_uia_snap(tmp_path, monkeypatch):
    cal_file = tmp_path / "calibrated_coords.json"
    cal_file.write_text(
        json.dumps(
            {
                "type": "summary",
                "points": [
                    {"label": "Save Button", "screen_x": 960, "screen_y": 540},
                    {"label": "Offscreen", "screen_x": 3000, "screen_y": 500},
                ],
            }
        ),
        encoding="utf-8",
    )
    frame = Frame(
        jpeg=b"x",
        width=1280,
        height=720,
        t=0.0,
        seq=1,
        display=DisplayGeometry(1, 0.0, 0.0, 1920.0, 1080.0, 1.0),
    )
    hint = coord_calibrator.calibration_prompt_hint(frame, path=cal_file)
    assert "Save Button=(640, 360)" in hint
    assert "Offscreen" not in hint

    # UIA snap test with mocked ax.element_chain
    monkeypatch.setattr(coord_calibrator.sys, "platform", "win32")
    from freefall.act import ax

    monkeypatch.setattr(
        ax,
        "element_chain",
        lambda gx, gy, depth=3: [
            SimpleNamespace(role="button", title="OK", x=100.0, y=200.0, w=80.0, h=30.0),
            SimpleNamespace(role="window", title="App", x=0.0, y=0.0, w=1000.0, h=800.0),
        ],
    )
    assert coord_calibrator.snap_to_uia_center(110.0, 205.0) == (140.0, 215.0)
    # Does not snap if point is outside small button and only inside window
    monkeypatch.setattr(
        ax,
        "element_chain",
        lambda gx, gy, depth=3: [SimpleNamespace(role="window", title="App", x=0.0, y=0.0, w=1000.0, h=800.0)],
    )
    assert coord_calibrator.snap_to_uia_center(500.0, 400.0) == (500.0, 400.0)
