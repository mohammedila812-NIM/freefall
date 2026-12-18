"""Executor: runs validated commands as OS input (live) or prints them (dry-run)."""

from __future__ import annotations

import asyncio
import sys
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Callable

from ..clock import SessionClock
from ..commands import ELEMENT_VERBS, Command
from ..safety.killswitch import KillSwitch
from ..types import Frame
from .events import HeldState, OSEvent, plan_events, release_all
from .mapping import Mapping

INPUT_VERBS = {"move", "click", "double", "drag", "scroll", "type", "press", "hold", "release", "wait"}
_CLICK_HOLD_MAX_MS = 120
_APP_WAIT_MAX_MS = 10_000


def parse_app_waits(spec: str) -> dict[str, int]:
    """Parse `'chrome.exe=400, msedge.exe=500'` or newline entries into `{app_lower: ms}`."""
    out: dict[str, int] = {}
    if not spec:
        return out
    for raw_part in str(spec).replace("\n", ",").split(","):
        part = raw_part.strip()
        if not part or "=" not in part:
            continue
        name, _, val = part.partition("=")
        key = name.strip().lower()
        if not key:
            continue
        try:
            ms = int(float(val.strip()))
        except ValueError:
            continue
        out[key] = max(0, min(_APP_WAIT_MAX_MS, ms))
    return out


def match_app_wait_ms(app_name: str | None, waits: dict[str, int]) -> int:
    """Return configured wait ms for `app_name` (exact, stem, or case-insensitive match)."""
    if not app_name or not waits:
        return 0
    low = app_name.strip().lower()
    if low in waits:
        return waits[low]
    stem = low[:-4] if low.endswith(".exe") else low
    if stem in waits:
        return waits[stem]
    for k, ms in waits.items():
        k_stem = k[:-4] if k.endswith(".exe") else k
        if k_stem and (k_stem == stem or k_stem in low):
            return ms
    return 0


def type_refusal(n: int, limit: int) -> str | None:
    """Why a type line of `n` characters is refused where one line types at
    most `limit`, else None."""
    if n <= limit:
        return None
    return (
        f"type of {n} characters refused: this computer types at most {limit} characters in one "
        f"type line. Nothing was typed. Split the text into type lines of at most {limit} characters each."
    )


@dataclass
class ExecResult:
    command: Command
    events: list[OSEvent] = field(default_factory=list)
    posted_t: float | None = None  # session time the last OS event was posted
    # A remote client's own clock when it posted the input (its ack's `at`),
    # comparable with frames' `captured`; None for local input.
    posted_client_t: float | None = None
    injected: bool = False
    error: str | None = None
    opened_app: str | None = None


class Executor:
    def __init__(self, backend, clock: SessionClock, killswitch: KillSwitch | None = None, live: bool = False):
        self.backend = backend
        self.clock = clock
        self.killswitch = killswitch or KillSwitch()
        self.live = live
        self.user_event_count: Callable[[], int] | None = None
        self.click_hold_ms: int = 0
        self.post_click_wait_ms: int = 0
        self.app_waits_ms: dict[str, int] = {}
        self.front_app_fn: Callable[[], str | None] | None = None
        self.pointer_snap_fn: Callable[[float, float], tuple[float, float]] | None = None
        self.held = HeldState()
        # Where the last posted pointer event went, and where the held mouse
        # button went down: release_all lets go there.
        self.pointer: tuple[float, float] | None = None
        self.pressed_at: tuple[float, float] | None = None

    def effective_wait_ms(self, cmd: Command, *, app_hint: str | None = None) -> int:
        """Minimum post-action wait (ms) honoring global click wait and custom process/app waits."""
        if not self.live:
            return 0
        verb = cmd.verb
        if verb == "open":
            base = max(self.post_click_wait_ms, 250) if (self.post_click_wait_ms > 0 or self.app_waits_ms) else 0
            target = app_hint if app_hint is not None else cmd.args.get("text", "")
            custom = match_app_wait_ms(target, self.app_waits_ms)
            if not custom and self.front_app_fn is not None:
                try:
                    custom = match_app_wait_ms(self.front_app_fn(), self.app_waits_ms)
                except Exception:
                    custom = 0
            return max(base, custom)
        if verb in ("click", "double"):
            custom = 0
            if self.front_app_fn is not None and self.app_waits_ms:
                try:
                    custom = match_app_wait_ms(self.front_app_fn(), self.app_waits_ms)
                except Exception:
                    custom = 0
            return max(self.post_click_wait_ms, custom)
        if verb == "press":
            keys = set(cmd.args.get("keys") or ())
            if keys & {"return", "cmd", "tab"} and (self.post_click_wait_ms > 0 or self.app_waits_ms):
                custom = 0
                if self.front_app_fn is not None and self.app_waits_ms:
                    try:
                        custom = match_app_wait_ms(self.front_app_fn(), self.app_waits_ms)
                    except Exception:
                        custom = 0
                return max(min(self.post_click_wait_ms, 250), custom)
        return 0

    def _refine_click_events(self, cmd: Command, evs: list[OSEvent]) -> list[OSEvent]:
        if not self.live or cmd.verb not in ("click", "double"):
            return evs
        if self.pointer_snap_fn is not None:
            for ev in evs:
                if ev.kind in ("mouse_move", "mouse_down", "mouse_up") and ev.x is not None and ev.y is not None:
                    sx, sy = self.pointer_snap_fn(ev.x, ev.y)
                    ev.x, ev.y = sx, sy
                    break
            if len(evs) > 1 and evs[0].x is not None and evs[0].y is not None:
                for ev in evs[1:]:
                    if ev.kind in ("mouse_move", "mouse_down", "mouse_up"):
                        ev.x, ev.y = evs[0].x, evs[0].y
        hold_ms = max(0, min(_CLICK_HOLD_MAX_MS, int(self.click_hold_ms)))
        if hold_ms <= 0:
            return evs
        paced: list[OSEvent] = []
        for idx, ev in enumerate(evs):
            paced.append(ev)
            if ev.kind == "mouse_down" and idx + 1 < len(evs) and evs[idx + 1].kind == "mouse_up":
                paced.append(OSEvent("sleep", ms=hold_ms))
        return paced

    async def execute(self, cmd: Command, frame: Frame | None) -> ExecResult:
        res = ExecResult(cmd)
        if cmd.verb in ELEMENT_VERBS:
            # Only a client that sent the element table can act on its ids.
            res.error = "element commands need a client with an element table"
            return res
        if cmd.verb == "open" and self.live:
            if sys.platform == "win32":
                from .open_win import open_target

                target = cmd.args.get("text", "")
                res.error = open_target(target)
                res.posted_t = self.clock.now()
                res.injected = res.error is None
                if res.error is None:
                    wait_ms = self.effective_wait_ms(cmd, app_hint=target)
                    if wait_ms > 0 and not self.killswitch.stopped:
                        await asyncio.sleep(wait_ms / 1000.0)
                return res
            # Opening apps and folders is done by the Freefall app client.
            res.error = "open needs the Freefall app client"
            return res
        if cmd.verb == "copy" and self.live:
            if sys.platform == "win32":
                from .open_win import copy_region_to_clipboard

                res.error = copy_region_to_clipboard(frame, cmd.args)
                res.posted_t = self.clock.now()
                res.injected = res.error is None
                return res
            res.error = "copy needs the Freefall app client"
            return res
        if cmd.verb not in INPUT_VERBS:
            res.posted_t = self.clock.now()
            return res
        limit = getattr(self.backend, "max_type_chars", None)
        if cmd.verb == "type" and limit is not None:
            # A backend that types one character at a time (Windows, public
            # #1260) takes at most `limit` per line, as the Windows client.
            # The brain refuses such a line first (Brain.refuses) and goes on;
            # this is the backstop for any other caller.
            res.error = type_refusal(len(cmd.args.get("text", "")), limit)
            if res.error:
                return res
        try:
            mapping = Mapping.for_frame(frame) if frame is not None else None
            res.events = self._refine_click_events(cmd, plan_events(cmd, mapping, deepcopy(self.held)))
        except Exception as exc:
            res.error = str(exc)
            return res
        try:
            await self._post_events(res)
        except BaseException:
            self.release_all()
            raise
        if res.error:
            self.release_all()
        res.posted_t = self.clock.now()
        res.injected = self.live and res.error is None
        if res.injected:
            wait_ms = self.effective_wait_ms(cmd)
            if wait_ms > 0 and not self.killswitch.stopped:
                await asyncio.sleep(wait_ms / 1000.0)
        return res

    async def _post_events(self, res: ExecResult) -> None:
        prev: OSEvent | None = None
        count = self.user_event_count if self.live and res.command.verb == "type" else None
        before = count() if count is not None else 0
        posted = 0
        for index, ev in enumerate(res.events, 1):
            if self.killswitch.stopped:
                res.error = "stopped by kill switch"
                break
            if ev.kind == "sleep":
                await asyncio.sleep(ev.ms / 1000.0)
                continue
            if self.live and prev is not None and prev.kind == "mouse_move" and ev.kind == "mouse_down":
                await asyncio.sleep(0.015)  # let the target see hover before the press
            if self.killswitch.stopped:
                res.error = "stopped by kill switch"
                break
            self.backend.post(ev)
            posted = index
            if self.live and ev.kind == "unicode":
                # Backends pace each chunk synchronously. Let queued stops run
                # before the next chunk or a following command such as Enter.
                await asyncio.sleep(0)
                if self.killswitch.stopped:
                    res.error = "stopped by kill switch"
                    break
                if count is not None and count() != before:
                    res.error = "typing interrupted by user input"
                    break
            if ev.kind == "key_down" and ev.key not in self.held.keys:
                self.held.keys.append(ev.key)
            elif ev.kind == "key_up" and ev.key in self.held.keys:
                self.held.keys.remove(ev.key)
            elif ev.kind == "mouse_down":
                self.held.button = ev.button
                # `hold mouse` goes down where the last move left the pointer.
                self.pressed_at = (ev.x, ev.y) if ev.x is not None and ev.y is not None else self.pointer
            elif ev.kind == "mouse_up":
                self.held.button = None
                self.pressed_at = None
            if ev.x is not None and ev.y is not None:
                self.pointer = (ev.x, ev.y)
            prev = ev
        if self.live and res.error:
            # The CLI reports these events as posted. Omit the unsent tail.
            del res.events[posted:]

    def release_all(self) -> list[OSEvent]:
        """Let go of every held key and button: Esc twice, a stop, a failed
        line, a lost screen or the end of a run. A held mouse button is
        dragged back to where it went down and let go there, since a button
        fires where it is released. Posts even after the kill switch: it only
        lets go. A `release all` line from the planner is planned like any
        line and lets go where the pointer is."""
        back = self.pressed_at if self.held.button else None
        self.pressed_at = None
        evs = release_all(self.held)
        if back is not None:
            x, y = back
            evs = [OSEvent("mouse_drag", x, y, button=evs[0].button)] + [
                OSEvent("mouse_up", x, y, button=e.button) if e.kind == "mouse_up" else e for e in evs
            ]
            self.pointer = back
        for ev in evs:
            try:
                self.backend.post(ev)
            except Exception:
                pass
        return evs
