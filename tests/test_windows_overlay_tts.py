"""Phase 3 tests: floating companion overlay, screen ink drawings, and SAPI/OpenAI TTS."""

from __future__ import annotations

import sys
import threading
import time

import pytest

from freefall.act.mapping import Mapping
from freefall.commands import parse_line
from freefall.gui import buddy_model, speech
from freefall.gui.settings_store import GuiSettings, compute_recipients
from freefall.types import DisplayGeometry, Frame


class _FakeSapiBackend:
    def __init__(self, voice_id: str, sapi_rate: int) -> None:
        self.voice_id = voice_id
        self.sapi_rate = sapi_rate
        self.spoken: list[str] = []
        self.purged = 0
        self.closed = False
        self.done_ev = threading.Event()
        self._slices = 0

    def speak_async(self, text: str) -> None:
        self.spoken.append(text)
        self._slices = 0
        self.done_ev.set()

    def wait_slice(self, _ms: int) -> bool:
        self._slices += 1
        return self._slices >= 2

    def purge(self) -> None:
        self.purged += 1

    def close(self) -> None:
        self.closed = True


def test_rate_conversions_and_speech_factory():
    assert speech.rate_to_sapi(0.0) == -10
    assert speech.rate_to_sapi(0.5) == 0
    assert speech.rate_to_sapi(1.0) == 10
    assert speech.rate_to_speed(0.5) == 1.0
    assert speech.rate_to_speed(0.0) == 0.5
    assert speech.rate_to_speed(1.0) == 2.0

    assert speech.make_speech_engine(False, engine="system") is None
    eng_sys = speech.make_speech_engine(True, engine="openai", openai_key="")
    try:
        assert eng_sys is not None and eng_sys.name == "system"
    finally:
        if eng_sys:
            eng_sys.close()

    eng_oai = speech.make_speech_engine(True, engine="openai", voice="nova", openai_key="sk-test")
    try:
        assert eng_oai is not None and eng_oai.name == "openai"
    finally:
        if eng_oai:
            eng_oai.close()


def test_system_speech_queue_and_stop():
    backends: list[_FakeSapiBackend] = []

    def factory(vid: str, rate: int) -> _FakeSapiBackend:
        b = _FakeSapiBackend(vid, rate)
        backends.append(b)
        return b

    eng = speech.SystemSpeech(voice="voice-id-1", rate=0.75, backend_factory=factory)
    try:
        eng.speak("   ")
        eng.speak("First reply.")
        eng.speak("Second reply.")
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and (not backends or len(backends[0].spoken) < 2):
            time.sleep(0.02)
        assert backends and backends[0].spoken == ["First reply.", "Second reply."]
        assert backends[0].voice_id == "voice-id-1"
        assert backends[0].sapi_rate == 5
        eng.stop()
    finally:
        eng.close()
    assert backends[0].closed is True


def test_openai_speech_streaming_and_fallback():
    fb = speech.SystemSpeech(backend_factory=lambda v, r: _FakeSapiBackend(v, r))
    errors: list[str] = []
    played_chunks: list[bytes] = []

    def fake_fetch(_key: str, voice: str, speed: float, text: str):
        assert voice == "coral"
        assert speed == 1.0
        if "fail" in text:
            raise RuntimeError("HTTP 503")
        yield b"\x00\x01" * 20

    def fake_player(chunks, _is_cancelled):
        for c in chunks:
            played_chunks.append(c)
        return True

    eng = speech.OpenAISpeech(
        "sk-secret-value-never-leak",
        voice="coral",
        rate=0.5,
        fallback=fb,
        on_error=errors.append,
        fetch=fake_fetch,
        player=fake_player,
    )
    try:
        eng.speak("Hello world")
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not played_chunks:
            time.sleep(0.02)
        assert played_chunks == [b"\x00\x01" * 20]

        # Failure triggers error notification without leaking API key and falls back cleanly
        eng.speak("please fail now")
        deadline2 = time.monotonic() + 2.0
        while time.monotonic() < deadline2 and not errors:
            time.sleep(0.02)
        assert errors and "sk-secret-value" not in errors[0]
    finally:
        eng.close()


def test_compute_recipients_with_cloud_tts():
    s = GuiSettings(provider="Local", model="qwen3", voice_on=True, voice_engine="openai", voice_local=True)
    rec = compute_recipients(s, openai_key_saved=True)
    assert "OpenAI" in rec


def test_buddy_flight_physics_and_confirm_timing():
    now = [100.0]
    model = buddy_model.BuddyModel(clock=lambda: now[0])
    f = buddy_model.Flight.plan((100.0, 400.0), (500.0, 400.0), at=100.0, speed="fast")
    assert f.control[1] < 400.0  # arcs upward
    mid_pt, _tilt, mid_scale = f.pose(100.0 + f.duration / 2.0)
    assert mid_pt[1] < 400.0
    assert mid_scale > 1.0
    assert f.finished(100.0 + f.duration + 0.01)

    model.request_confirm("c1", "Send email", 3.0)
    # Anti-accidental click within APPROVE_SETTLE_S (0.5 s) ignores click approval
    assert model.answer_confirm(True, source="click") is False
    now[0] += 0.6
    model.hover_confirm(True)
    now[0] += 5.0  # Hovering pauses countdown!
    assert model.confirm is not None and model.confirm.remaining(now[0]) > 2.0
    model.hover_confirm(False)
    assert model.answer_confirm(True, source="click") is True
    assert model.confirm is None and model.state == "working"


def test_buddy_model_draw_commands_and_ink():
    now = [10.0]
    model = buddy_model.BuddyModel(clock=lambda: now[0])
    frame = Frame(
        jpeg=b"",
        width=1000,
        height=500,
        t=0.0,
        seq=1,
        display=DisplayGeometry(1, 0.0, 0.0, 2000.0, 1000.0, 1.0, True),
    )
    mp = Mapping.for_frame(frame)

    for line in (
        'circle 100 100 30 "Here" @c1 color=red',
        'arrow 10 10 200 200 "Look" @a1',
        'step 2 300 250 "Click"',
        'pen 50 50 20 0 0 20 speed=normal @p1',
        'answer "All done."',
    ):
        cmd = parse_line(line)
        ok, err = model.apply_draw_command(cmd, mp)
        assert ok and err is None

    assert len(model.ink) == 4
    assert model.answer_card is not None and model.answer_card.text == "All done."
    # Replacing @c1 keeps count constant
    model.apply_draw_command(parse_line("circle 120 120 25 @c1"), mp)
    assert len([i for i in model.ink if i.name == "c1"]) == 1

    # Erase by @id
    model.apply_draw_command(parse_line("erase @c1"), mp)
    assert not any(i.name == "c1" for i in model.ink)

    # Paused drawing refuses new drawings (except erase)
    model.drawings_paused = True
    ok_paused, err_paused = model.apply_draw_command(parse_line("box 10 10 50 50"), mp)
    assert not ok_paused and err_paused and "draw_paused" in err_paused

    model.apply_draw_command(parse_line("clear"), mp)
    assert model.ink == [] and model.answer_card is None


@pytest.fixture(scope="module")
def qapp():
    qtw = pytest.importorskip("PySide6.QtWidgets")
    app = qtw.QApplication.instance()
    if app is None:
        app = qtw.QApplication([])
    return app


def test_overlay_paint_and_click_through_hit_test(qapp):
    qtg = pytest.importorskip("PySide6.QtGui")
    from freefall.gui.overlay import OverlayController, OverlayScreenWindow

    model = buddy_model.BuddyModel()
    model.pose.tip = (200.0, 200.0)
    model.set_state("listening", "Listening")
    model.set_mic_level(0.7)
    model.say("Hello there")
    model.apply_draw_command(parse_line('box 100 100 80 40 "Btn" color=blue'), None)
    model.apply_draw_command(parse_line('arrow 50 50 150 150 "Go"'), None)
    model.apply_draw_command(parse_line("step 1 300 120"), None)
    model.apply_draw_command(parse_line('answer "Summary card"'), None)

    screen = qtg.QGuiApplication.primaryScreen()
    assert screen is not None
    win = OverlayScreenWindow(model, screen, (0.0, 0.0))
    win.resize(800, 600)

    # Render label pill state to image -> computes _pill_rect_dip and _stop_btn_rect
    img = qtg.QImage(800, 600, qtg.QImage.Format.Format_ARGB32_Premultiplied)
    win.render(img)
    assert win._pill_rect_dip is not None
    assert win._stop_btn_rect is not None

    # Pointer outside pill -> click-through ON; inside pill -> click-through OFF
    assert win.update_hit_test((5, 5)) is False
    assert win._click_through is True

    origin = win.geometry().topLeft()
    pill_cx = int(origin.x() + win._pill_rect_dip.center().x())
    pill_cy = int(origin.y() + win._pill_rect_dip.center().y())
    assert win.update_hit_test((pill_cx, pill_cy)) is True
    assert win._click_through is False

    # Render confirmation pill state too
    model.request_confirm("cid-9", "Click Submit", 5.0)
    win.render(img)
    assert win._cancel_btn_rect is not None and win._now_btn_rect is not None
    win.close()

    ctrl = OverlayController(model)
    ctrl.show()
    if ctrl.windows and qapp.platformName() != "offscreen" and sys.platform == "win32":
        import ctypes

        hwnd = int(ctrl.windows[0].winId())
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        get_style = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        get_style.restype = ctypes.c_ssize_t
        st = get_style(hwnd, -20)
        assert st & 0x00000020  # WS_EX_TRANSPARENT (click-through)
        assert st & 0x08000000  # WS_EX_NOACTIVATE
    ctrl.step()
    ctrl.close()
