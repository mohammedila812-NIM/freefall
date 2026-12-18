"""Qt-to-asyncio WebSocket session bridge matching FreefallClient/ClientSession.swift."""

from __future__ import annotations

import asyncio
import json
import math
import secrets
import struct
import sys
import threading
import time
import uuid
from array import array
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image
from PySide6.QtCore import QObject, QThread, Signal

from .. import draw as draw_mod
from ..act.backend import make_input_backend
from ..act.executor import Executor
from ..act.interrupt import UserInputMonitor
from ..act.mapping import Mapping
from ..capture.backends import MSSBackend
from ..capture.coord_calibrator import snap_to_uia_center
from ..capture.displays import cursor_position, list_displays
from ..capture.gate import ChangeGate, encode_jpeg
from ..clock import SessionClock
from ..commands import ELEMENT_VERBS, parse_line
from ..config import ws_proxy
from ..safety.killswitch import KillSwitch
from ..types import Frame
from .keystore import OWNER_APP_ROLE, OWNER_BRAIN_ROLE, owner_proof, proofs_match
from .settings_store import GuiSettings, effective_mode

MEDIA_HEADER = struct.Struct(">BdI")
KIND_JPEG = 1
KIND_PCM16 = 2
_CLOSED_REASON = "Session closed."
_ERR_OWNER_UNVERIFIED = "owner_unverified"
_ERR_CAPTURE_FAILED = "capture_failed"


@dataclass(frozen=True)
class SessionParams:
    brain_url: str
    mode: str
    drive_consent: bool
    confirm_risky: bool
    capture_mode: str
    private_app: str
    owner_token: str | None = None
    blank_frames: bool = False
    fps: float = 4.0
    max_edge: int = 1920
    jpeg_quality: int = 70
    pointer_tolerance: str = "standard"
    drawing_on: bool = True
    drawings_visible: bool = True
    turbo: bool = False
    min_click_wait_ms: int = 150
    custom_app_waits: dict[str, int] = field(default_factory=dict)
    visual_checks: bool = True
    uia_click_snap: bool = True

    @classmethod
    def from_settings(
        cls,
        settings: GuiSettings,
        *,
        brain_url: str,
        owner_token: str | None,
        forced_mode: str | None = None,
        blank_frames: bool = False,
    ) -> "SessionParams":
        requested = forced_mode or settings.mode
        mode = effective_mode(requested, settings.provider, settings.drive_consent)
        return cls(
            brain_url=brain_url,
            mode=mode,
            drive_consent=settings.drive_consent,
            confirm_risky=settings.confirm_risky,
            capture_mode=settings.capture_mode,
            private_app=settings.private_app,
            owner_token=owner_token,
            blank_frames=blank_frames,
            max_edge=settings.capture_max_edge,
            pointer_tolerance=settings.pointer_tolerance,
            drawing_on=settings.drawing_on,
            drawings_visible=settings.drawings_visible,
            turbo=settings.turbo,
            min_click_wait_ms=settings.min_click_wait_ms,
            custom_app_waits=settings.parsed_app_waits(),
            visual_checks=settings.visual_checks,
            uia_click_snap=settings.uia_click_snap,
        )


def _envelope(kind: str, data: dict[str, Any], session_id: str | None = None) -> str:
    return json.dumps(
        {
            "type": kind,
            "id": "evt_" + uuid.uuid4().hex[:20],
            "session": session_id,
            "ts": time.time(),
            "data": data,
        },
        separators=(",", ":"),
    )


def _blank_gray_frame(seq: int, ts: float) -> Frame:
    img = Image.new("RGB", (320, 200), (48, 52, 56))
    buf = BytesIO()
    img.save(buf, "JPEG", quality=60)
    return Frame(jpeg=buf.getvalue(), width=320, height=200, t=ts, seq=seq)


def _target_window_rect(target_app: str) -> tuple[int, int, int, int] | None:
    """Return physical (left, top, right, bottom) of `target_app`'s topmost visible window on Windows."""
    if sys.platform != "win32" or not target_app.strip():
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    needle = target_app.strip().lower().removesuffix(".exe")
    found: list[tuple[int, int, int, int]] = []
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd) or user32.GetWindow(hwnd, 4):
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return True
        exe_stem = ""
        handle = kernel32.OpenProcess(0x1000, False, pid.value)
        if handle:
            try:
                size = wintypes.DWORD(512)
                buf = ctypes.create_unicode_buffer(size.value)
                if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    exe_stem = Path(buf.value).stem.lower()
            finally:
                kernel32.CloseHandle(handle)
        n = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if n > 0:
            tbuf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, tbuf, n + 1)
            title = tbuf.value.strip().lower()
        if exe_stem == needle or (title and needle in title):
            rect = wintypes.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(rect)) and rect.right > rect.left and rect.bottom > rect.top:
                found.append((rect.left, rect.top, rect.right, rect.bottom))
                return False
        return True

    user32.EnumWindows(enum_proc(cb), 0)
    return found[0] if found else None


class _SessionWorker(QObject):
    """Runs the WebSocket session, frame capture, and command execution in a QThread."""

    connected = Signal(dict)
    disconnected = Signal(str)
    label_updated = Signal(str)
    label_detail = Signal(str, str)
    task_updated = Signal(dict)
    say_received = Signal(str)
    confirm_requested = Signal(dict)
    clock_reported = Signal(dict)
    error_received = Signal(str, str)
    capture_status = Signal(bool)
    safety_started = Signal(dict, object)
    safety_finished = Signal(dict)
    ink_received = Signal(dict, object)
    draw_command = Signal(object, object)
    action_preview_point = Signal(float, float, str)
    mic_level_updated = Signal(float)

    def __init__(self, params: SessionParams) -> None:
        super().__init__()
        self.params = params
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._capture_now_event: asyncio.Event | None = None
        self._force_capture = False
        self._front_app_name: str | None = None
        self._ws = None
        self._session_id: str | None = None
        self._verified = False
        self._expected_brain_proof: str | None = None
        self._seq = 0
        self._audio_seq = 0
        self._latest_frame: Frame | None = None
        self._frame_mappings: dict[int, Mapping] = {}
        self._dry_exec: Executor | None = None
        self._live_exec: Executor | None = None
        self._killswitch = KillSwitch()
        self._monitor: UserInputMonitor | None = None
        self._agent_busy = False
        self._confirm_pending = False
        self._takeover_sent = False
        self._submit_grace_until = 0.0
        self._busy_anchor: tuple[float, float] | None = None
        self._mic_stream = None
        self._mic_lock = threading.Lock()
        self._ready = threading.Event()

    def run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._stop_event = asyncio.Event()
        self._capture_now_event = asyncio.Event()
        self._ready.set()
        try:
            loop.run_until_complete(self._main())
        except Exception as exc:
            self.disconnected.emit(str(exc))
        finally:
            self._stop_mic()
            if self._monitor is not None:
                try:
                    self._monitor.stop()
                except Exception:
                    pass
                self._monitor = None
            loop.close()

    def request_stop(self) -> None:
        self._ready.wait(timeout=1.0)
        loop = self._loop
        if loop and self._stop_event and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._stop_event.set)
            except RuntimeError:
                pass

    def send_text(self, text: str, replay: bool = False) -> None:
        loop = self._loop
        if not loop or loop.is_closed():
            return
        self._submit_grace_until = time.monotonic() + 0.8
        self._takeover_sent = False
        self._confirm_pending = False
        pt = None
        try:
            x, y = cursor_position()
            pt = {"x": x, "y": y}
            self._busy_anchor = (float(x), float(y))
        except Exception:
            pass
        payload = {"text": text, "replay": replay}
        if pt:
            payload["pointer"] = pt
        try:
            loop.call_soon_threadsafe(
                lambda: asyncio.create_task(self._send_json("input.text.append", payload))
            )
        except RuntimeError:
            pass

    def send_user_stop(self, *, scope: str | None = None) -> None:
        loop = self._loop
        if not loop or loop.is_closed():
            return

        def _do() -> None:
            self._agent_busy = False
            self._confirm_pending = False
            self._takeover_sent = True
            self._killswitch.trigger("stopped by user")
            if self._live_exec:
                self._live_exec.release_all()
            payload = {"reason": "user_stop"}
            if scope:
                payload["scope"] = scope
            asyncio.create_task(self._send_json("computer.input.nack", payload))

        try:
            loop.call_soon_threadsafe(_do)
        except RuntimeError:
            pass

    def reply_confirm(self, confirm_id: str, approved: bool) -> None:
        loop = self._loop
        if not loop or loop.is_closed():
            return
        self._confirm_pending = False
        if approved:
            self._submit_grace_until = time.monotonic() + 0.6
            self._takeover_sent = False
            try:
                x, y = cursor_position()
                self._busy_anchor = (float(x), float(y))
            except Exception:
                pass
        try:
            loop.call_soon_threadsafe(
                lambda: asyncio.create_task(
                    self._send_json("confirm.reply", {"confirm_id": confirm_id, "approved": bool(approved)})
                )
            )
        except RuntimeError:
            pass

    def start_audio(self) -> tuple[bool, str | None]:
        """Start streaming microphone PCM16 chunks at 16 kHz mono. Returns `(ok, error)`."""
        try:
            import sounddevice as sd
        except ImportError:
            return False, "Microphone requires freefall[voice] (sounddevice). Type your request instead."
        if not self._loop or not self._verified:
            return False, "Not connected to the brain yet."

        with self._mic_lock:
            if self._mic_stream is not None:
                return True, None
            loop = self._loop

            def cb(indata, frames, _t, _status) -> None:
                pcm = bytes(indata)
                if len(pcm) >= 2:
                    samples = array("h")
                    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
                    if samples:
                        rms = math.sqrt(sum(s * s for s in samples) / len(samples)) / 32768.0
                        level = min(1.0, rms * 5.0)
                        loop.call_soon_threadsafe(lambda lv=level: self.mic_level_updated.emit(lv))
                loop.call_soon_threadsafe(lambda data=pcm: asyncio.create_task(self._send_media(KIND_PCM16, data)))

            try:
                stream = sd.RawInputStream(samplerate=16000, channels=1, dtype="int16", blocksize=480, callback=cb)
                stream.start()
                self._mic_stream = stream
                return True, None
            except Exception as exc:
                return False, f"Microphone error: {exc}"

    def stop_audio(self) -> None:
        self._stop_mic()
        if not self._loop:
            return
        pt = None
        try:
            x, y = cursor_position()
            pt = {"x": x, "y": y}
        except Exception:
            pass
        payload = {"pointer": pt} if pt else {}
        self._loop.call_soon_threadsafe(lambda: asyncio.create_task(self._send_json("input.audio.end", payload)))

    def _stop_mic(self) -> None:
        with self._mic_lock:
            stream, self._mic_stream = self._mic_stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    async def _send_json(self, kind: str, data: dict[str, Any]) -> None:
        if self._ws is None:
            return
        try:
            await self._ws.send(_envelope(kind, data, self._session_id))
        except Exception:
            pass

    async def _send_media(self, kind: int, payload: bytes) -> None:
        if self._ws is None or not self._verified:
            return
        if kind == KIND_JPEG:
            self._seq += 1
            seq = self._seq
        else:
            self._audio_seq += 1
            seq = self._audio_seq
        pkt = MEDIA_HEADER.pack(kind, time.monotonic(), seq) + payload
        try:
            await self._ws.send(pkt)
        except Exception:
            pass

    async def _main(self) -> None:
        from websockets.asyncio.client import connect

        clock = SessionClock()
        self._dry_exec = Executor(make_input_backend(False), clock, self._killswitch, live=False)
        self._live_exec = Executor(make_input_backend(True), clock, self._killswitch, live=True)
        self._live_exec.click_hold_ms = 25
        self._live_exec.post_click_wait_ms = max(0, int(self.params.min_click_wait_ms))
        self._live_exec.app_waits_ms = dict(self.params.custom_app_waits)
        self._live_exec.front_app_fn = lambda: self._front_app_name
        if self.params.uia_click_snap:
            self._live_exec.pointer_snap_fn = snap_to_uia_center

        if not self.params.blank_frames:
            loop = asyncio.get_running_loop()
            move_threshold = (
                80.0 if (self.params.turbo or self.params.pointer_tolerance == "assistive") else 24.0
            )

            def on_input(kind: str, _keycode: int | None, at: float) -> None:
                # Only interrupt on real takeover in Drive mode; Dry-run should not
                # cancel itself when the user clicks or nudges their mouse.
                if self.params.mode != "drive":
                    return
                if not self._agent_busy or self._confirm_pending or self._takeover_sent:
                    return
                if at < self._submit_grace_until:
                    return
                if kind == "mouse_move":
                    try:
                        cx, cy = cursor_position()
                        if self._busy_anchor is None:
                            self._busy_anchor = (float(cx), float(cy))
                            return
                        if math.hypot(cx - self._busy_anchor[0], cy - self._busy_anchor[1]) < move_threshold:
                            return
                    except Exception:
                        return
                self._takeover_sent = True
                self._agent_busy = False
                loop.call_soon_threadsafe(
                    lambda k=kind: asyncio.create_task(
                        self._send_json("computer.input.nack", {"scope": "user_input", "reason": f"user_{k}"})
                    )
                )

            def on_kill() -> None:
                loop.call_soon_threadsafe(lambda: self.send_user_stop(scope="escape"))

            self._monitor = UserInputMonitor(self._killswitch, on_user_input=on_input, on_kill=on_kill).start()

        try:
            async with connect(
                self.params.brain_url,
                proxy=ws_proxy(self.params.brain_url),
                max_size=16 << 20,
            ) as ws:
                self._ws = ws
                displays = []
                try:
                    for d in list_displays():
                        displays.append(
                            {
                                "id": int(d.display_id),
                                "width_pt": float(d.width_pt),
                                "height_pt": float(d.height_pt),
                                "scale": float(d.scale),
                                "origin": [float(d.x), float(d.y)],
                            }
                        )
                except Exception:
                    pass
                if not displays:
                    displays = [{"id": 1, "width_pt": 1280.0, "height_pt": 720.0, "scale": 1.0, "origin": [0.0, 0.0]}]

                mode = self.params.mode
                modes = ["dry-run"] if mode == "dry-run" else ["dry-run", mode]
                caps = ["ax.query"]
                if self.params.drawing_on:
                    caps.append("draw")
                    if self.params.drawings_visible and self.params.capture_mode == "screen":
                        caps.append("draw.visible")
                if self.params.turbo:
                    caps.append("turbo")
                create_payload: dict[str, Any] = {
                    "client": "freefall-windows-gui/0.3.0",
                    "platform": "windows",
                    "displays": displays,
                    "modes": modes,
                    "mode": mode,
                    "input_backend": "windows",
                    "capture": self.params.capture_mode,
                    "target_app": (self.params.private_app or None) if self.params.capture_mode == "app" else None,
                    "drive_consent": bool(self.params.drive_consent),
                    "confirmations": bool(self.params.confirm_risky),
                    "capabilities": caps,
                }
                if self.params.owner_token:
                    nonce = secrets.token_hex(32)
                    create_payload["owner_nonce"] = nonce
                    create_payload["owner_proof"] = owner_proof(self.params.owner_token, OWNER_APP_ROLE, nonce)
                    self._expected_brain_proof = owner_proof(self.params.owner_token, OWNER_BRAIN_ROLE, nonce)
                    self._verified = False
                else:
                    self._expected_brain_proof = None
                    self._verified = True

                await ws.send(_envelope("session.create", create_payload))

                capture_task: asyncio.Task | None = None
                state_task: asyncio.Task | None = None
                recv_task = asyncio.create_task(self._recv_loop(ws))
                stop_task = asyncio.create_task(self._stop_event.wait())
                try:
                    # Start capture once verified (handled in _recv_loop on session.created).
                    capture_task = asyncio.create_task(self._capture_loop())
                    state_task = asyncio.create_task(self._client_state_loop())
                    done, pending = await asyncio.wait(
                        {recv_task, stop_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for task in pending:
                        task.cancel()
                    for bg in (capture_task, state_task):
                        if bg:
                            bg.cancel()
                    extra = [t for t in (capture_task, state_task) if t]
                    await asyncio.gather(*pending, *extra, return_exceptions=True)
                    for task in done:
                        if not task.cancelled():
                            exc = task.exception()
                            if exc is not None:
                                raise exc
                finally:
                    self._ws = None
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self.disconnected.emit(str(exc))
            return
        self.disconnected.emit(_CLOSED_REASON)

    async def _recv_loop(self, ws) -> None:
        async for raw in ws:
            if isinstance(raw, bytes):
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            kind = msg.get("type")
            data = msg.get("data") or {}
            if kind == "session.created":
                if self._expected_brain_proof is not None:
                    got = data.get("owner_proof")
                    if not isinstance(got, str) or not proofs_match(got, self._expected_brain_proof):
                        self.error_received.emit(_ERR_OWNER_UNVERIFIED, "Brain failed owner verification.")
                        await ws.close()
                        return
                self._verified = True
                self._session_id = data.get("session")
                self.connected.emit(data)
                continue
            if not self._verified:
                continue
            if kind == "computer.label.updated":
                lbl = str(data.get("label", "Idle"))
                detail = str(data.get("detail") or "")
                low_lbl = lbl.lower()
                if low_lbl in ("working", "thinking"):
                    if not self._agent_busy:
                        try:
                            cx, cy = cursor_position()
                            self._busy_anchor = (float(cx), float(cy))
                        except Exception:
                            self._busy_anchor = None
                    self._agent_busy = True
                    self._confirm_pending = False
                elif low_lbl == "waiting for you":
                    self._agent_busy = False
                    self._confirm_pending = True
                else:
                    self._agent_busy = False
                    self._confirm_pending = False
                    self._takeover_sent = False
                self.label_updated.emit(lbl)
                self.label_detail.emit(lbl, detail)
            elif kind == "task.updated":
                if str(data.get("state") or "") in ("done", "stopped", "failed"):
                    self._agent_busy = False
                    self._confirm_pending = False
                    self._takeover_sent = False
                self.task_updated.emit(data)
            elif kind == "say":
                self.say_received.emit(str(data.get("text", "")))
            elif kind == "confirm.request":
                self._confirm_pending = True
                self._agent_busy = False
                self.confirm_requested.emit(data)
            elif kind == "clock.report":
                self.clock_reported.emit(data)
            elif kind == "computer.safety.started":
                fseq = data.get("frame_seq")
                mp = self._frame_mappings.get(fseq) if isinstance(fseq, int) else None
                if mp is None and self._latest_frame is not None:
                    mp = Mapping.for_frame(self._latest_frame)
                self.safety_started.emit(data, mp)
            elif kind == "computer.safety.finished":
                self.safety_finished.emit(data)
            elif kind == "ink.draw":
                mp = Mapping.for_frame(self._latest_frame) if self._latest_frame is not None else None
                self.ink_received.emit(data, mp)
            elif kind == "error":
                self.error_received.emit(str(data.get("code", "error")), str(data.get("message", "")))
            elif kind == "ax.query":
                await self._handle_ax_query(data)
            elif kind == "computer.commands":
                await self._handle_commands(data.get("cmds") or [])

    async def _handle_ax_query(self, data: dict[str, Any]) -> None:
        qid = str(data.get("query_id") or "")
        if not qid:
            return

        def _probe() -> tuple[str | None, list[dict[str, Any]]]:
            app_name: str | None = None
            els: list[dict[str, Any]] = []
            try:
                from ..act import ax, focus

                front = focus.make_front_app()
                cur = front.current()
                if cur is not None:
                    app_name = cur.name
                cx, cy = cursor_position()
                chain = ax.element_chain(cx, cy, depth=3)
                for e in chain:
                    els.append(
                        {
                            "role": e.role or "element",
                            "title": e.title or e.description or "",
                            "x": float(e.x),
                            "y": float(e.y),
                            "w": float(e.w),
                            "h": float(e.h),
                        }
                    )
            except Exception:
                pass
            return app_name, els

        app_name, elements = await asyncio.to_thread(_probe)
        await self._send_json(
            "ax.result",
            {"query_id": qid, "app": app_name, "elements": elements, "windows": []},
        )

    async def _client_state_loop(self) -> None:
        while not self._verified:
            await asyncio.sleep(0.05)
        last_sent: tuple[str | None, tuple[float, float]] | None = None
        while True:
            try:
                x, y = cursor_position()
                pt = (round(float(x), 1), round(float(y), 1))
            except Exception:
                pt = (0.0, 0.0)
            front_name: str | None = None
            if not self.params.blank_frames and self.params.capture_mode == "screen":
                try:
                    from ..act import focus

                    cur = await asyncio.to_thread(lambda: focus.make_front_app().current())
                    front_name = cur.name if cur else None
                    self._front_app_name = front_name
                except Exception:
                    front_name = None
            sig = (front_name, pt)
            if sig != last_sent:
                last_sent = sig
                await self._send_json(
                    "client.state",
                    {
                        "held": [],
                        "frontmost_app": front_name,
                        "pointer": {"x": pt[0], "y": pt[1]},
                        "drive_consent": bool(self.params.drive_consent),
                    },
                )
            await asyncio.sleep(0.5)

    def _record_frame(self, frame: Frame) -> None:
        self._seq = max(self._seq, frame.seq)
        self._latest_frame = frame
        self._frame_mappings[frame.seq] = Mapping.for_frame(frame)
        if len(self._frame_mappings) > 16:
            oldest = sorted(self._frame_mappings)[: len(self._frame_mappings) - 16]
            for k in oldest:
                self._frame_mappings.pop(k, None)

    async def _handle_commands(self, cmds: list[dict[str, Any]]) -> None:
        results = []
        for item in cmds:
            cmd_id = item.get("cmd_id")
            line = str(item.get("line", ""))
            mode = str(item.get("mode", self.params.mode))
            parsed = parse_line(line)
            ok = True
            err: str | None = None
            if parsed is None or not hasattr(parsed, "verb"):
                ok = False
                err = getattr(parsed, "reason", "unrecognized command")
            elif parsed.verb in ("clear", "point") or parsed.verb in draw_mod.ALL_DRAW_VERBS:
                fseq = item.get("frame_seq")
                mp = self._frame_mappings.get(fseq) if isinstance(fseq, int) else None
                if mp is None and self._latest_frame is not None:
                    mp = Mapping.for_frame(self._latest_frame)
                if parsed.verb in draw_mod.ALL_DRAW_VERBS and parsed.verb != "erase" and not self.params.drawing_on:
                    ok = False
                    err = "draw_paused: the user turned drawing off"
                else:
                    self.draw_command.emit(parsed, mp)
            else:
                if (
                    parsed.verb not in ELEMENT_VERBS
                    and "x" in parsed.args
                    and "y" in parsed.args
                    and self._latest_frame is not None
                ):
                    try:
                        mp = Mapping.for_frame(self._latest_frame)
                        gx, gy = mp.to_global(float(parsed.args["x"]), float(parsed.args["y"]))
                        self.action_preview_point.emit(gx, gy, parsed.verb)
                    except Exception:
                        pass
                use_live = mode in ("drive", "background") and self.params.mode != "guide"
                ex = self._live_exec if use_live else self._dry_exec
                if ex is None:
                    ok = False
                    err = "executor unavailable"
                else:
                    ex.live = use_live
                    res = await ex.execute(parsed, self._latest_frame)
                    ok = res.error is None
                    err = res.error
                    if use_live and ok and self._capture_now_event is not None:
                        self._force_capture = True
                        self._capture_now_event.set()
            out: dict[str, Any] = {"cmd_id": cmd_id, "at": time.monotonic(), "ok": ok}
            if err:
                out["error"] = err
            results.append(out)
        await self._send_json("computer.command.results", {"results": results})

    async def _capture_loop(self) -> None:
        while not self._verified:
            await asyncio.sleep(0.05)

        if self.params.blank_frames:
            seq = 0
            while True:
                seq += 1
                frame = _blank_gray_frame(seq, time.monotonic())
                self._record_frame(frame)
                self.capture_status.emit(True)
                await self._send_media(KIND_JPEG, frame.jpeg)
                await asyncio.sleep(0.5)

        try:
            displays = list_displays()
            display = displays[0] if displays else None
            backend = MSSBackend()
        except Exception as exc:
            self.capture_status.emit(False)
            self.error_received.emit(_ERR_CAPTURE_FAILED, f"Screen capture unavailable: {exc}")
            return

        if display is None:
            self.capture_status.emit(False)
            self.error_received.emit(_ERR_CAPTURE_FAILED, "No active display found.")
            return

        gate = ChangeGate(threshold=1.5, heartbeat_s=2.0)
        period = 1.0 / max(0.5, self.params.fps)
        while True:
            t0 = time.monotonic()
            try:
                if self.params.capture_mode == "app" and self.params.private_app:
                    rect = _target_window_rect(self.params.private_app)
                    if rect is None:
                        await asyncio.sleep(0.5)
                        continue
                    img = await asyncio.to_thread(backend.grab, display, self.params.max_edge)
                    # Mask outside target window when in Private mode.
                    l, t, r, b = rect
                    scale_x = img.width / max(1.0, display.width_pt)
                    scale_y = img.height / max(1.0, display.height_pt)
                    bx0 = max(0, int((l - display.x) * scale_x))
                    by0 = max(0, int((t - display.y) * scale_y))
                    bx1 = min(img.width, int((r - display.x) * scale_x))
                    by1 = min(img.height, int((b - display.y) * scale_y))
                    masked = Image.new("RGB", img.size, (0, 0, 0))
                    if bx1 > bx0 and by1 > by0:
                        masked.paste(img.crop((bx0, by0, bx1, by1)), (bx0, by0))
                    img = masked
                else:
                    img = await asyncio.to_thread(backend.grab, display, self.params.max_edge)
                keep, _changed, _score = gate.check(img, t0)
                force_send = self._force_capture
                self._force_capture = False
                self.capture_status.emit(True)
                if keep or force_send:
                    jpeg = encode_jpeg(img, self.params.jpeg_quality)
                    frame = Frame(
                        jpeg=jpeg,
                        width=img.width,
                        height=img.height,
                        t=t0,
                        seq=self._seq + 1,
                        display=display,
                    )
                    self._record_frame(frame)
                    await self._send_media(KIND_JPEG, jpeg)
            except Exception as exc:
                self.capture_status.emit(False)
                self.error_received.emit(_ERR_CAPTURE_FAILED, f"Screen capture error: {exc}")
                await asyncio.sleep(1.0)
            elapsed = time.monotonic() - t0
            sleep_for = max(0.05, period - elapsed)
            if self._capture_now_event is not None:
                self._capture_now_event.clear()
                try:
                    await asyncio.wait_for(self._capture_now_event.wait(), timeout=sleep_for)
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(sleep_for)


class BrainSessionBridge(QObject):
    """Main-thread Qt facade managing a `_SessionWorker` inside a `QThread`."""

    connected = Signal(dict)
    disconnected = Signal(str)
    label_updated = Signal(str)
    label_detail = Signal(str, str)
    task_updated = Signal(dict)
    say_received = Signal(str)
    confirm_requested = Signal(dict)
    clock_reported = Signal(dict)
    error_received = Signal(str, str)
    capture_status = Signal(bool)
    safety_started = Signal(dict, object)
    safety_finished = Signal(dict)
    ink_received = Signal(dict, object)
    draw_command = Signal(object, object)
    action_preview_point = Signal(float, float, str)
    mic_level_updated = Signal(float)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._thread: QThread | None = None
        self._worker: _SessionWorker | None = None

    def start(self, params: SessionParams) -> None:
        self.stop()
        thread = QThread(self)
        worker = _SessionWorker(params)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.connected.connect(self.connected)
        worker.disconnected.connect(self.disconnected)
        worker.label_updated.connect(self.label_updated)
        worker.label_detail.connect(self.label_detail)
        worker.task_updated.connect(self.task_updated)
        worker.say_received.connect(self.say_received)
        worker.confirm_requested.connect(self.confirm_requested)
        worker.clock_reported.connect(self.clock_reported)
        worker.error_received.connect(self.error_received)
        worker.capture_status.connect(self.capture_status)
        worker.safety_started.connect(self.safety_started)
        worker.safety_finished.connect(self.safety_finished)
        worker.ink_received.connect(self.ink_received)
        worker.draw_command.connect(self.draw_command)
        worker.action_preview_point.connect(self.action_preview_point)
        worker.mic_level_updated.connect(self.mic_level_updated)
        self._thread = thread
        self._worker = worker
        thread.start()

    def stop(self) -> None:
        worker, self._worker = self._worker, None
        thread, self._thread = self._thread, None
        if worker is not None:
            worker.request_stop()
        if thread is not None:
            thread.quit()
            thread.wait(3000)

    def send_text(self, text: str, replay: bool = False) -> None:
        if self._worker:
            self._worker.send_text(text, replay=replay)

    def send_user_stop(self) -> None:
        if self._worker:
            self._worker.send_user_stop()

    def reply_confirm(self, confirm_id: str, approved: bool) -> None:
        if self._worker:
            self._worker.reply_confirm(confirm_id, approved)

    def start_audio(self) -> tuple[bool, str | None]:
        if not self._worker:
            return False, "Not connected."
        return self._worker.start_audio()

    def stop_audio(self) -> None:
        if self._worker:
            self._worker.stop_audio()
