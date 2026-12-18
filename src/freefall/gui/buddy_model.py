"""State, Bezier flight physics, and screen drawing board for the Windows overlay."""

from __future__ import annotations

import math
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from ..act.mapping import Mapping
from ..commands import Command

CANOPY = "#FF6233"
CANOPY_HI = "#FF8F61"
CANOPY_DEEP = "#E34A1C"
SKY = "#5E9BFF"
HOLD = "#F2A600"
HOLD_DEEP = "#D48A00"
CUTAWAY = "#E3365A"
LANDED = "#1FA971"
INK_DARK = "#15171C"
INK_MUTED = "#5A606C"

BUDDY_SIZE = 28.0
TIP_OFFSET = (3.0, 3.0)
TIP_TO_CENTER = (13.0, 13.0)
REST_OFFSET = (24.0, 20.0)
BREATH_PERIOD = 3.6
PILL_GAP = 22.0
TRAIL_SAMPLES = 12
TRAIL_STEP = 0.022
MAX_TILT = 40.0
GUIDE_INK_SECONDS = 6.0
APPROVE_SETTLE_S = 0.5
MAX_INK_ITEMS = 24

SPEED_FACTORS = {"slow": 0.65, "normal": 1.0, "fast": 1.6}

NAMED_COLORS: dict[str, tuple[float, float, float, float]] = {
    "red": (0.89, 0.21, 0.35, 1.0),
    "orange": (1.00, 0.38, 0.20, 1.0),
    "yellow": (0.95, 0.65, 0.00, 1.0),
    "green": (0.12, 0.66, 0.44, 1.0),
    "mint": (0.18, 0.80, 0.66, 1.0),
    "teal": (0.12, 0.62, 0.72, 1.0),
    "cyan": (0.20, 0.74, 0.92, 1.0),
    "blue": (0.26, 0.52, 1.00, 1.0),
    "indigo": (0.35, 0.34, 0.84, 1.0),
    "purple": (0.62, 0.32, 0.88, 1.0),
    "pink": (0.96, 0.28, 0.55, 1.0),
    "brown": (0.58, 0.40, 0.26, 1.0),
    "gray": (0.55, 0.57, 0.61, 1.0),
    "white": (1.00, 1.00, 1.00, 1.0),
    "black": (0.08, 0.09, 0.11, 1.0),
}

STATE_WORDS: dict[str, str] = {
    "idle": "",
    "listening": "Listening",
    "thinking": "Thinking",
    "working": "Working",
    "waiting": "Waiting for you",
    "paused": "Paused",
    "error": "Error",
    "done": "Done",
}

STATE_DOT_COLORS: dict[str, str] = {
    "waiting": HOLD,
    "paused": HOLD,
    "error": CUTAWAY,
    "done": LANDED,
}


def parse_color(spec: str | None, default: str = "orange") -> tuple[float, float, float, float]:
    """Parse named color or `#RRGGBB` / `#RRGGBBAA` into normalized RGBA tuple."""
    if spec:
        low = spec.strip().lower()
        if low in NAMED_COLORS:
            return NAMED_COLORS[low]
        if low.startswith("#"):
            raw = low[1:]
            if len(raw) == 6:
                try:
                    return (
                        int(raw[0:2], 16) / 255.0,
                        int(raw[2:4], 16) / 255.0,
                        int(raw[4:6], 16) / 255.0,
                        1.0,
                    )
                except ValueError:
                    pass
            elif len(raw) == 8:
                try:
                    return (
                        int(raw[0:2], 16) / 255.0,
                        int(raw[2:4], 16) / 255.0,
                        int(raw[4:6], 16) / 255.0,
                        int(raw[6:8], 16) / 255.0,
                    )
                except ValueError:
                    pass
    return NAMED_COLORS.get(default, (1.0, 0.38, 0.20, 1.0))


def normalize_buddy_state(label: str) -> str:
    low = (label or "").strip().lower()
    if "listen" in low:
        return "listening"
    if "think" in low:
        return "thinking"
    if "work" in low:
        return "working"
    if "wait" in low:
        return "waiting"
    if "pause" in low:
        return "paused"
    if "err" in low:
        return "error"
    if "done" in low:
        return "done"
    return "idle"


def fit_notice(text: str, limit: int = 40) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[: limit - 1].rsplit(" ", 1)[0]
    return (cut if len(cut) >= limit // 2 else cleaned[: limit - 1]) + "…"


def polyline_point(points: list[tuple[float, float]], u: float) -> tuple[float, float] | None:
    if not points:
        return None
    if len(points) == 1 or u <= 0.0:
        return points[0]
    if u >= 1.0:
        return points[-1]
    segs = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:])]
    total = sum(segs)
    if total <= 1e-6:
        return points[-1]
    target = u * total
    acc = 0.0
    for (a, b), sl in zip(zip(points, points[1:]), segs):
        if acc + sl >= target and sl > 1e-6:
            frac = (target - acc) / sl
            return (a[0] + (b[0] - a[0]) * frac, a[1] + (b[1] - a[1]) * frac)
        acc += sl
    return points[-1]


@dataclass(frozen=True)
class Flight:
    """Quadratic Bezier flight arcing above the travel vector."""

    start: tuple[float, float]
    control: tuple[float, float]
    end: tuple[float, float]
    duration: float
    start_time: float

    @classmethod
    def plan(
        cls,
        start: tuple[float, float],
        end: tuple[float, float],
        at: float,
        *,
        speed: str = "normal",
    ) -> "Flight":
        dx = end[0] - start[0]
        dy = end[1] - start[1]
        dist = max(0.001, math.hypot(dx, dy))
        mid = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
        nx, ny = -dy / dist, dx / dist
        if ny > 0 or (ny == 0 and nx > 0):
            nx, ny = -nx, -ny
        lift = min(dist * 0.22, 110.0)
        ctrl = (mid[0] + nx * lift, mid[1] + ny * lift)
        factor = SPEED_FACTORS.get(speed, 1.0)
        dur = min(max(dist / 900.0, 0.55), 1.2) / max(0.1, factor)
        return cls(start=start, control=ctrl, end=end, duration=dur, start_time=at)

    @staticmethod
    def ease_in_out_cubic(u: float) -> float:
        return 4.0 * u * u * u if u < 0.5 else 1.0 - pow(-2.0 * u + 2.0, 3) / 2.0

    def progress(self, at: float) -> float:
        if self.duration <= 0:
            return 1.0
        return min(max((at - self.start_time) / self.duration, 0.0), 1.0)

    def finished(self, at: float) -> bool:
        return at >= self.start_time + self.duration

    def point(self, e: float) -> tuple[float, float]:
        a = (1.0 - e) * (1.0 - e)
        b = 2.0 * (1.0 - e) * e
        c = e * e
        return (
            a * self.start[0] + b * self.control[0] + c * self.end[0],
            a * self.start[1] + b * self.control[1] + c * self.end[1],
        )

    def tangent(self, e: float) -> tuple[float, float]:
        return (
            2.0 * (1.0 - e) * (self.control[0] - self.start[0]) + 2.0 * e * (self.end[0] - self.control[0]),
            2.0 * (1.0 - e) * (self.control[1] - self.start[1]) + 2.0 * e * (self.end[1] - self.control[1]),
        )

    def pose(self, at: float) -> tuple[tuple[float, float], float, float]:
        u = self.progress(at)
        e = self.ease_in_out_cubic(u)
        tx, ty = self.tangent(e)
        angle = math.atan2(ty, tx) * 180.0 / math.pi + 135.0
        while angle > 180.0:
            angle -= 360.0
        while angle < -180.0:
            angle += 360.0
        w = math.sin(math.pi * u)
        tilt = max(-MAX_TILT, min(MAX_TILT, angle * w))
        return self.point(e), tilt, 1.0 + 0.12 * w

    def trail(self, at: float) -> list[tuple[tuple[float, float], float, float]]:
        if self.finished(at):
            return []
        out: list[tuple[tuple[float, float], float, float]] = []
        for i in range(1, TRAIL_SAMPLES + 1):
            t = at - i * TRAIL_STEP
            if t <= self.start_time:
                break
            k = (i - 1) / (TRAIL_SAMPLES - 1)
            pt = self.point(self.ease_in_out_cubic(self.progress(t)))
            out.append((pt, 7.0 - 6.0 * k, 0.45 * (1.0 - k)))
        return out


@dataclass
class Bubble:
    text: str
    style: str  # "say" | "transcript"
    start: float

    def visible_chars(self, t: float) -> int:
        if self.style != "say":
            return len(self.text)
        per = min(0.022, 0.9 / max(1, len(self.text)))
        return min(len(self.text), max(0, int((t - self.start) / per)))

    def opacity(self, t: float) -> float:
        if self.style != "say":
            return 1.0
        typed = min(0.9, 0.022 * len(self.text))
        words = len(self.text.split())
        fade_start = self.start + typed + 3.0 + 0.04 * words
        if t < fade_start:
            return 1.0
        return max(0.0, 1.0 - (t - fade_start) / 0.40)

    def expired(self, t: float) -> bool:
        if self.style != "say":
            return False
        typed = min(0.9, 0.022 * len(self.text))
        words = len(self.text.split())
        return t > self.start + typed + 3.0 + 0.04 * words + 0.40


@dataclass
class ConfirmState:
    confirm_id: str
    summary: str
    total: float
    start: float
    paused_for: float = 0.0
    hover_start: float | None = None

    def remaining(self, t: float) -> float:
        paused = self.paused_for + ((t - self.hover_start) if self.hover_start is not None else 0.0)
        return max(0.0, self.total - (t - self.start - paused))


@dataclass
class InkItem:
    shape: str
    rect: tuple[float, float, float, float]  # x, y, w, h (global pts)
    color_rgba: tuple[float, float, float, float]
    start_t: float
    until: float | None  # None when kept
    uid: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    name: str | None = None
    text: str = ""
    points: list[tuple[float, float]] = field(default_factory=list)
    step_num: int = 1
    width: float = 2.5
    straight: bool = False
    pace_dur: float = 0.0
    fade_s: float = 0.8

    def opacity(self, t: float) -> float:
        if self.until is None:
            return 1.0
        if self.fade_s <= 0:
            return 1.0 if t < self.until else 0.0
        return max(0.0, min(1.0, (self.until - t) / self.fade_s))

    def reveal_fraction(self, t: float) -> float:
        if self.pace_dur <= 0.01:
            return 1.0
        return max(0.0, min(1.0, (t - self.start_t) / self.pace_dur))

    def touches(self, r: tuple[float, float, float, float]) -> bool:
        rx, ry, rw, rh = r
        ix, iy, iw, ih = self.rect
        if self.points and iw <= 1 and ih <= 1:
            xs = [p[0] for p in self.points]
            ys = [p[1] for p in self.points]
            ix, iy = min(xs), min(ys)
            iw, ih = max(xs) - ix, max(ys) - iy
        return not (ix + iw < rx or rx + rw < ix or iy + ih < ry or ry + rh < iy)


@dataclass
class BuddyPose:
    tip: tuple[float, float] = (120.0, 120.0)
    tilt: float = 0.0
    scale: float = 1.0
    breath: float = 0.0
    shake: float = 0.0
    trail: list[tuple[tuple[float, float], float, float]] = field(default_factory=list)
    time: float = 0.0


class BuddyModel:
    """Thread-safe / main-thread animated model for the floating Drop & ink overlay."""

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.monotonic
        now = self._clock()
        self.state: str = "idle"
        self.label_text: str = ""
        self.pose = BuddyPose(time=now)
        self.bubble: Bubble | None = None
        self.confirm: ConfirmState | None = None
        self.mic_level: float = 0.0
        self.raw_level: float = 0.0
        self.ink: list[InkItem] = []
        self.answer_card: InkItem | None = None
        self.visible: bool = True
        self.follow_pointer: bool = True
        self.speed: str = "normal"
        self.reduce_motion: bool = False
        self.drawings_paused: bool = False

        self.burst_start: float | None = None
        self.ripple: tuple[tuple[float, float], float] | None = None
        self.pill_rect: tuple[float, float, float, float] | None = None

        self.on_stop: Callable[[], None] | None = None
        self.on_confirm: Callable[[str, bool], None] | None = None

        self._flight: Flight | None = None
        self._trace: tuple[list[tuple[float, float]], float, float] | None = None
        self._landing: list[tuple[float, Callable[[], None]]] = []
        self._velocity: tuple[float, float] = (0.0, 0.0)
        self._last_advance: float = 0.0
        self._last_state_change: float = now
        self._error_start: float | None = None
        self._state_reset: float | None = None
        self._hold_until: float | None = None
        self._previewing: bool = False
        self._flight_ripples: bool = True

    def now(self) -> float:
        return self._clock()

    def set_label(self, label: str, detail: str | None = None) -> None:
        s = normalize_buddy_state(label)
        text = ((detail or label)[:28]) if s == "working" else ("" if s == "idle" else label)
        self.set_state(s, text)

    def set_state(self, state: str, text: str | None = None) -> None:
        t = self.now()
        changed = state != self.state
        self.state = state
        self.label_text = text if text is not None else STATE_WORDS.get(state, "")
        if changed:
            self._last_state_change = t
        self._error_start = t if state == "error" else None
        if state == "done":
            self.burst_start = t
        self._state_reset = (t + 4.0) if state in ("error", "done") else None
        if state != "waiting" and self.confirm is not None:
            c = self.confirm
            self.confirm = None
            self.cancel_preview()
            if self.on_confirm:
                self.on_confirm(c.confirm_id, False)

    def show_error(self, text: str) -> None:
        self.set_state("error", fit_notice(text))

    def say(self, text: str) -> None:
        if text.strip():
            self.bubble = Bubble(text=text.strip(), style="say", start=self.now())

    def transcript(self, text: str) -> None:
        if text.strip():
            self.bubble = Bubble(text=text.strip(), style="transcript", start=self.now())

    def request_confirm(self, confirm_id: str, summary: str, countdown: float) -> None:
        t = self.now()
        self.confirm = ConfirmState(
            confirm_id=confirm_id,
            summary=summary,
            total=max(1.0, float(countdown)),
            start=t,
        )
        self.set_state("waiting", "Waiting for you")

    def answer_confirm(self, approved: bool, *, source: str = "program") -> bool:
        c = self.confirm
        if c is None:
            return False
        t = self.now()
        if approved and source != "program" and (t - c.start) < APPROVE_SETTLE_S:
            return False
        self.confirm = None
        if not approved:
            self.cancel_preview()
        if self.on_confirm:
            self.on_confirm(c.confirm_id, approved)
        self.set_state("working" if approved else "idle")
        return True

    def hover_confirm(self, inside: bool) -> None:
        c = self.confirm
        if c is None:
            return
        t = self.now()
        if inside and c.hover_start is None:
            c.hover_start = t
        elif not inside and c.hover_start is not None:
            c.paused_for += t - c.hover_start
            c.hover_start = None

    def set_mic_level(self, level: float) -> None:
        self.raw_level = min(1.0, max(0.0, float(level)))

    def click_ripple(self, xy: tuple[float, float]) -> None:
        self.ripple = (xy, self.now())

    def fly(self, target: tuple[float, float], *, callback: Callable[[], None] | None = None) -> None:
        t = self.now()
        self._hold_until = None
        self._previewing = False
        self._flight_ripples = True
        if self.reduce_motion:
            self.pose.tip = target
            self._flight = None
            if callback is not None:
                self._landing.append((t + 0.15, callback))
            return
        self._flight = Flight.plan(self.pose.tip, target, t, speed=self.speed)
        if callback is not None:
            self._landing.append((self._flight.start_time + self._flight.duration + 0.05, callback))

    def preview(self, target: tuple[float, float]) -> None:
        self.fly(target)
        self._flight_ripples = False
        self._previewing = True

    def cancel_preview(self, pointer: tuple[float, float] | None = None) -> None:
        if not self._previewing:
            return
        self._previewing = False
        self._hold_until = None
        pt = pointer or self.pose.tip
        home = (pt[0] + REST_OFFSET[0], pt[1] + REST_OFFSET[1])
        self.pose.trail = []
        self.pose.tilt = 0.0
        self.pose.scale = 1.0
        if self.reduce_motion:
            self.pose.tip = home
            self._flight = None
        else:
            self._flight = Flight.plan(self.pose.tip, home, self.now(), speed=self.speed)
        self._flight_ripples = False

    def point(self, target: tuple[float, float], hold: float = GUIDE_INK_SECONDS) -> None:
        self.fly(target)
        dur = self._flight.duration if self._flight else 0.0
        self._hold_until = self.now() + hold + dur

    def trace(self, points: list[tuple[float, float]], duration: float) -> float:
        if not points or self.reduce_motion:
            return 0.0
        self.fly(points[0])
        t = self.now()
        begin = (self._flight.start_time + self._flight.duration if self._flight else t) + 0.05
        self._trace = (list(points), begin, duration)
        self._hold_until = begin + duration + 1.5
        return begin - t

    def add_ink(self, item: InkItem) -> None:
        if item.shape == "answer":
            self.answer_card = item
            return
        if item.name:
            self.ink = [x for x in self.ink if x.name != item.name]
        self.ink.append(item)
        if len(self.ink) > MAX_INK_ITEMS:
            self.ink = self.ink[-MAX_INK_ITEMS:]

    def erase_ink(self, *, name: str | None = None, rect: tuple[float, float, float, float] | None = None) -> int:
        before = len(self.ink)
        if name:
            self.ink = [x for x in self.ink if x.name != name]
            if self.answer_card and self.answer_card.name == name:
                self.answer_card = None
        elif rect is not None:
            self.ink = [x for x in self.ink if not x.touches(rect)]
        return before - len(self.ink)

    def clear_ink(self) -> None:
        self.ink.clear()
        self.answer_card = None
        self._hold_until = None
        self._trace = None

    def apply_ink_event(self, data: dict[str, Any], mapping: Mapping | None) -> None:
        """Handle a brain `ink.draw` notification (e.g. brief inspect rectangle)."""
        if self.drawings_paused:
            return
        shape = str(data.get("shape") or "rect")
        params = data.get("params") or {}
        color = parse_color(str(data.get("color") or "#4285ff"))
        ttl_s = max(0.3, float(data.get("ttl_ms") or 1200) / 1000.0)
        x = float(params.get("x", 0))
        y = float(params.get("y", 0))
        w = float(params.get("w", 0))
        h = float(params.get("h", 0))
        if mapping is not None:
            gx, gy = mapping.to_global(x, y)
            gw, gh = mapping.scale_delta(w, h)
        else:
            gx, gy, gw, gh = x, y, w, h
        t = self.now()
        self.add_ink(
            InkItem(
                shape="rect" if shape == "rect" else shape,
                rect=(gx, gy, gw, gh),
                color_rgba=color,
                start_t=t,
                until=t + ttl_s,
            )
        )

    def apply_draw_command(self, cmd: Command, mapping: Mapping | None) -> tuple[bool, str | None]:
        """Execute a `clear`, `point`, or `draw` command on the overlay."""
        t = self.now()
        if cmd.verb == "clear":
            self.clear_ink()
            return True, None
        if cmd.verb == "point":
            x, y = float(cmd.args.get("x", 0)), float(cmd.args.get("y", 0))
            gx, gy = mapping.to_global(x, y) if mapping else (x, y)
            self.point((gx, gy))
            label = str(cmd.args.get("label") or cmd.args.get("text") or "").strip()
            if label:
                self.add_ink(
                    InkItem(
                        shape="label",
                        rect=(gx, gy + 34.0, 0.0, 0.0),
                        color_rgba=NAMED_COLORS["orange"],
                        start_t=t,
                        until=t + GUIDE_INK_SECONDS,
                        text=label,
                    )
                )
            return True, None

        if self.drawings_paused and cmd.verb != "erase":
            return False, "draw_paused: the user turned drawing off"

        def pt(x: float, y: float) -> tuple[float, float]:
            return mapping.to_global(x, y) if mapping else (x, y)

        def delta(w: float, h: float) -> tuple[float, float]:
            return mapping.scale_delta(w, h) if mapping else (w, h)

        args = cmd.args
        verb = cmd.verb
        if verb == "erase":
            if name := args.get("id"):
                self.erase_ink(name=str(name))
            elif all(k in args for k in ("x", "y", "w", "h")):
                gx, gy = pt(float(args["x"]), float(args["y"]))
                gw, gh = delta(float(args["w"]), float(args["h"]))
                self.erase_ink(rect=(gx, gy, gw, gh))
            return True, None

        keep = bool(args.get("keep"))
        ttl = None if keep else (t + GUIDE_INK_SECONDS)
        color = parse_color(args.get("color"))
        name = str(args["id"]) if args.get("id") else None
        text = str(args.get("label") or args.get("text") or "")
        width = float(args.get("width") or (14.0 if verb == "marker" else 2.5))

        if verb in ("box", "highlight", "ellipse"):
            gx, gy = pt(float(args.get("x", 0)), float(args.get("y", 0)))
            gw, gh = delta(float(args.get("w", 40)), float(args.get("h", 40)))
            item = InkItem(shape=verb, rect=(gx, gy, gw, gh), color_rgba=color, start_t=t, until=ttl, name=name, text=text, width=width)
        elif verb == "circle":
            cx, cy = pt(float(args.get("x", 0)), float(args.get("y", 0)))
            rx, _ = delta(float(args.get("r", 20)), 0)
            r = max(4.0, abs(rx))
            item = InkItem(shape="circle", rect=(cx - r, cy - r, 2 * r, 2 * r), color_rgba=color, start_t=t, until=ttl, name=name, text=text, width=width)
        elif verb in ("line", "arrow"):
            x1, y1 = pt(float(args.get("x1", 0)), float(args.get("y1", 0)))
            x2, y2 = pt(float(args.get("x2", 0)), float(args.get("y2", 0)))
            item = InkItem(
                shape=verb,
                rect=(x1, y1, 0.0, 0.0),
                points=[(x1, y1), (x2, y2)],
                color_rgba=color,
                start_t=t,
                until=ttl,
                name=name,
                text=text,
                width=width,
                straight=bool(args.get("straight")),
            )
            self.point((x2, y2))
        elif verb in ("stroke", "pen", "marker"):
            raw_pts = args.get("points") or []
            if verb in ("pen", "marker") and "x" in args and "moves" in args:
                cx, cy = float(args["x"]), float(args["y"])
                raw_pts = [(cx, cy)]
                for dx, dy in args["moves"]:
                    cx += float(dx)
                    cy += float(dy)
                    raw_pts.append((cx, cy))
            gpts = [pt(float(px), float(py)) for px, py in raw_pts]
            if not gpts:
                return False, "no points for stroke"
            total_len = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(gpts, gpts[1:]))
            speed = float(args.get("speed") or 700.0)
            pace = max(0.15, total_len / max(50.0, speed)) if verb in ("pen", "marker") else 0.0
            if verb == "marker":
                color = (color[0], color[1], color[2], min(color[3], 0.35))
            start_at = t
            if pace > 0:
                delay = self.trace(gpts, pace)
                start_at = t + max(0.0, delay)
                if ttl is not None:
                    ttl = start_at + pace + GUIDE_INK_SECONDS
            item = InkItem(
                shape=verb,
                rect=(gpts[0][0], gpts[0][1], 0.0, 0.0),
                points=gpts,
                color_rgba=color,
                start_t=start_at,
                until=ttl,
                name=name,
                width=width,
                pace_dur=pace,
            )
        elif verb == "step":
            gx, gy = pt(float(args.get("x", 0)), float(args.get("y", 0)))
            k = int(args.get("k", 1))
            item = InkItem(
                shape="step",
                rect=(gx, gy, 24.0, 24.0),
                color_rgba=color,
                start_t=t,
                until=ttl,
                name=name,
                text=text,
                step_num=k,
            )
        elif verb in ("label", "card", "text"):
            gx, gy = pt(float(args.get("x", 0)), float(args.get("y", 0)))
            item = InkItem(shape=verb, rect=(gx, gy, 0.0, 0.0), color_rgba=color, start_t=t, until=ttl, name=name, text=text)
        elif verb == "answer":
            gx, gy = pt(float(args.get("x", 0)), float(args.get("y", 0))) if "x" in args else self.pose.tip
            item = InkItem(shape="answer", rect=(gx, gy, 360.0, 0.0), color_rgba=color, start_t=t, until=None, name=name, text=text)
        else:
            return False, f"unsupported draw verb: {verb}"

        self.add_ink(item)
        return True, None

    def advance(self, pointer: tuple[float, float], *, now: float | None = None) -> BuddyPose:
        t = self.now() if now is None else now
        dt = (1.0 / 60.0) if self._last_advance == 0 else min(0.05, max(0.001, t - self._last_advance))
        self._last_advance = t

        tau = 0.04 if self.raw_level > self.mic_level else 0.18
        lv = self.mic_level + (self.raw_level - self.mic_level) * (1.0 - math.exp(-dt / tau))
        if abs(lv - self.mic_level) > 0.002:
            self.mic_level = lv

        tip = self.pose.tip
        tilt = self.pose.tilt
        scale = self.pose.scale
        trail: list[tuple[tuple[float, float], float, float]] = []

        trace = self._trace
        if trace is not None and t >= trace[1] and (self._flight is None or self._flight.finished(t)):
            self._flight = None
            pts, start, dur = trace
            done = t >= start + dur
            tip = (pts[-1] if done else polyline_point(pts, (t - start) / max(0.01, dur))) or tip
            tilt = 0.0
            scale = 1.0
            if done:
                self._trace = None
        elif self._flight is not None:
            tip, tilt, scale = self._flight.pose(t)
            trail = self._flight.trail(t)
            if self._flight.finished(t):
                end = self._flight.end
                self._flight = None
                tilt = 0.0
                scale = 1.0
                if self._flight_ripples:
                    self.ripple = (end, t)
        elif (
            self.follow_pointer
            and self.state not in ("working", "waiting")
            and (self._hold_until is None or t >= self._hold_until)
        ):
            target = (pointer[0] + REST_OFFSET[0], pointer[1] + REST_OFFSET[1])
            k = 120.0
            damp = 2.0 * math.sqrt(k) * 0.72
            vx, vy = self._velocity
            ax = k * (target[0] - tip[0]) - damp * vx
            ay = k * (target[1] - tip[1]) - damp * vy
            vx += ax * dt
            vy += ay * dt
            self._velocity = (vx, vy)
            tip = (tip[0] + vx * dt, tip[1] + vy * dt)

        if self._landing:
            due = [fn for due_t, fn in self._landing if due_t <= t]
            self._landing = [(due_t, fn) for due_t, fn in self._landing if due_t > t]
            for fn in due:
                fn()

        breath = 0.0
        if not self.reduce_motion and self._flight is None and (t - self._last_state_change) > 2.0:
            breath = (1.0 - math.cos(2.0 * math.pi * (t - self._last_state_change - 2.0) / BREATH_PERIOD)) / 2.0

        shake = 0.0
        if not self.reduce_motion and self._error_start is not None and (t - self._error_start) < 0.4:
            p = (t - self._error_start) / 0.4
            shake = 6.0 * math.sin(p * 3.0 * 2.0 * math.pi) * (1.0 - p)

        if self._state_reset is not None and t > self._state_reset:
            self._state_reset = None
            self.set_state("idle", "")
        if self.bubble is not None and self.bubble.expired(t):
            self.bubble = None
        if self.confirm is not None and self.confirm.remaining(t) <= 0:
            self.answer_confirm(False, source="program")
        self.ink = [i for i in self.ink if i.until is None or i.until >= t]
        if self._hold_until is not None and t >= self._hold_until:
            self._hold_until = None
            self._velocity = (0.0, 0.0)
        if self.ripple is not None and (t - self.ripple[1]) > 0.6:
            self.ripple = None
        if self.burst_start is not None and (t - self.burst_start) > 0.7:
            self.burst_start = None

        self.pose = BuddyPose(
            tip=tip,
            tilt=tilt,
            scale=scale,
            breath=breath,
            shake=shake,
            trail=trail,
            time=t,
        )
        return self.pose
