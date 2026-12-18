"""Transparent, always-on-top, click-through Windows companion & ink overlay."""

from __future__ import annotations

import ctypes
import math
import sys
from ctypes import wintypes

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QScreen,
)
from PySide6.QtWidgets import QWidget

from ..capture.displays import cursor_position, list_displays
from .buddy_model import (
    BUDDY_SIZE,
    CANOPY,
    CANOPY_DEEP,
    CANOPY_HI,
    CUTAWAY,
    HOLD,
    HOLD_DEEP,
    INK_DARK,
    INK_MUTED,
    LANDED,
    PILL_GAP,
    SKY,
    STATE_DOT_COLORS,
    TIP_OFFSET,
    TIP_TO_CENTER,
    BuddyModel,
    InkItem,
)

_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_LAYERED = 0x00080000
_WS_EX_NOACTIVATE = 0x08000000
_WDA_NONE = 0x00000000
_WDA_EXCLUDEFROMCAPTURE = 0x00000011

if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _GetWindowLongPtr = getattr(_user32, "GetWindowLongPtrW", _user32.GetWindowLongW)
    _SetWindowLongPtr = getattr(_user32, "SetWindowLongPtrW", _user32.SetWindowLongW)
    _GetWindowLongPtr.restype = ctypes.c_ssize_t
    _GetWindowLongPtr.argtypes = [wintypes.HWND, ctypes.c_int]
    _SetWindowLongPtr.restype = ctypes.c_ssize_t
    _SetWindowLongPtr.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    _SetWindowDisplayAffinity = _user32.SetWindowDisplayAffinity
    _SetWindowDisplayAffinity.restype = wintypes.BOOL
    _SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
else:
    _user32 = None


def set_click_through(hwnd: int, click_through: bool) -> None:
    """Toggle Win32 WS_EX_TRANSPARENT + WS_EX_NOACTIVATE on a native overlay HWND."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        style = _GetWindowLongPtr(hwnd, _GWL_EXSTYLE)
        base = style | _WS_EX_LAYERED | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE
        new_style = (base | _WS_EX_TRANSPARENT) if click_through else (base & ~_WS_EX_TRANSPARENT)
        if new_style != style:
            _SetWindowLongPtr(hwnd, _GWL_EXSTYLE, new_style)
    except Exception:
        pass


def set_capture_excluded(hwnd: int, exclude: bool) -> None:
    """Hide or expose an overlay HWND from screen capture (Windows 10 2004+ / Windows 11)."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        _SetWindowDisplayAffinity(wintypes.HWND(hwnd), _WDA_EXCLUDEFROMCAPTURE if exclude else _WDA_NONE)
    except Exception:
        pass


def _qcolor(rgba: tuple[float, float, float, float], opacity: float = 1.0) -> QColor:
    return QColor.fromRgbF(rgba[0], rgba[1], rgba[2], max(0.0, min(1.0, rgba[3] * opacity)))


def _drop_path() -> QPainterPath:
    """28x28 Drop silhouette with tip at (3, 3) and body circle centered at (16, 16) r=9."""
    p = QPainterPath()
    p.moveTo(3.0, 3.0)
    p.lineTo(18.43, 7.34)
    # Tangent circle center (16, 16), radius 9 -> rect (7, 7, 18, 18)
    # Angles in Qt arcTo are counter-clockwise in degrees from 3 o'clock.
    a0_deg = -math.degrees(math.atan2(7.34 - 16.0, 18.43 - 16.0))
    a1_deg = -math.degrees(math.atan2(18.43 - 16.0, 7.34 - 16.0))
    sweep = a1_deg - a0_deg
    if sweep > 0:
        sweep -= 360.0
    p.arcTo(QRectF(7.0, 7.0, 18.0, 18.0), a0_deg, sweep)
    p.closeSubpath()
    return p


class OverlayScreenWindow(QWidget):
    """Transparent per-monitor overlay window drawing buddy, pills, bubbles, and ink."""

    def __init__(
        self,
        model: BuddyModel,
        screen: QScreen,
        phys_origin: tuple[float, float],
        *,
        exclude_from_capture: bool = True,
    ) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.model = model
        self._screen = screen
        self._phys_origin = phys_origin
        self._dpr = max(1.0, float(screen.devicePixelRatio()))
        self._click_through = True
        self._exclude_from_capture = exclude_from_capture

        self._pill_rect_dip: QRectF | None = None
        self._stop_btn_rect: QRectF | None = None
        self._cancel_btn_rect: QRectF | None = None
        self._now_btn_rect: QRectF | None = None
        self._answer_close_rect: QRectF | None = None

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setMouseTracking(True)
        self.setGeometry(screen.geometry())

    def sync_screen_geometry(self, phys_origin: tuple[float, float]) -> None:
        self._phys_origin = phys_origin
        self._dpr = max(1.0, float(self._screen.devicePixelRatio()))
        geo = self._screen.geometry()
        if self.geometry() != geo:
            self.setGeometry(geo)

    def apply_native_flags(self) -> None:
        try:
            hwnd = int(self.winId())
        except Exception:
            return
        set_click_through(hwnd, self._click_through)
        set_capture_excluded(hwnd, self._exclude_from_capture)

    def set_visible_to_capture(self, visible: bool) -> None:
        self._exclude_from_capture = not visible
        try:
            hwnd = int(self.winId())
        except Exception:
            return
        set_capture_excluded(hwnd, self._exclude_from_capture)

    def update_hit_test(self, global_cursor_dip: tuple[int, int]) -> bool:
        """Enable mouse clicks ONLY while cursor hovers an interactive pill/card button."""
        origin = self.geometry().topLeft()
        lx = float(global_cursor_dip[0] - origin.x())
        ly = float(global_cursor_dip[1] - origin.y())
        over_pill = self._pill_rect_dip is not None and self._pill_rect_dip.adjusted(-3, -3, 3, 3).contains(lx, ly)
        over_close = (
            self._answer_close_rect is not None
            and self._answer_close_rect.adjusted(-4, -4, 4, 4).contains(lx, ly)
        )
        interactive = over_pill or over_close
        if over_pill and self.model.confirm is not None:
            self.model.hover_confirm(True)
        elif self.model.confirm is not None:
            self.model.hover_confirm(False)

        want_through = not interactive
        if want_through != self._click_through:
            self._click_through = want_through
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, want_through)
            try:
                set_click_through(int(self.winId()), want_through)
            except Exception:
                pass
        return interactive

    def _to_dip(self, gx: float, gy: float) -> QPointF:
        return QPointF((gx - self._phys_origin[0]) / self._dpr, (gy - self._phys_origin[1]) / self._dpr)

    def _rect_dip(self, r: tuple[float, float, float, float]) -> QRectF:
        tl = self._to_dip(r[0], r[1])
        return QRectF(tl.x(), tl.y(), r[2] / self._dpr, r[3] / self._dpr)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            if self._stop_btn_rect and self._stop_btn_rect.adjusted(-4, -4, 4, 4).contains(pos):
                if self.model.on_stop:
                    self.model.on_stop()
                event.accept()
                return
            if self._cancel_btn_rect and self._cancel_btn_rect.adjusted(-2, -2, 2, 2).contains(pos):
                self.model.answer_confirm(False, source="click")
                event.accept()
                return
            if self._now_btn_rect and self._now_btn_rect.adjusted(-2, -2, 2, 2).contains(pos):
                self.model.answer_confirm(True, source="click")
                event.accept()
                return
            if self._answer_close_rect and self._answer_close_rect.adjusted(-4, -4, 4, 4).contains(pos):
                self.model.answer_card = None
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        self._pill_rect_dip = None
        self._stop_btn_rect = None
        self._cancel_btn_rect = None
        self._now_btn_rect = None
        self._answer_close_rect = None

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        pose = self.model.pose
        t = pose.time
        w = float(self.width())
        h = float(self.height())

        # 1. Ink drawings
        for item in self.model.ink:
            self._paint_ink(p, item, t, w, h)

        if self.model.answer_card is not None:
            self._paint_answer_card(p, self.model.answer_card, w, h)

        # 2. Flight trail
        if pose.trail and not self.model.reduce_motion:
            for pt_xy, diam, alpha in pose.trail:
                dp = self._to_dip(pt_xy[0], pt_xy[1])
                if QRectF(-40, -40, w + 80, h + 80).contains(dp):
                    c = QColor(CANOPY)
                    c.setAlphaF(max(0.0, min(1.0, alpha)))
                    p.setBrush(c)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.drawEllipse(dp, diam / 2.0, diam / 2.0)

        # 3. Click ripple
        if self.model.ripple is not None:
            r_pt, r_t = self.model.ripple
            k = max(0.0, (t - r_t) / 0.6)
            if k < 1.0:
                dp = self._to_dip(r_pt[0], r_pt[1])
                c = QColor(CANOPY)
                c.setAlphaF(max(0.0, 0.7 * (1.0 - k)))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(c, 2.0))
                rad = 13.0 * (0.4 + 1.2 * k)
                p.drawEllipse(dp, rad, rad)

        # 4. Drop buddy, bubble, and pill
        tip = self._to_dip(pose.tip[0], pose.tip[1])
        if self.model.visible and QRectF(-60, -60, w + 120, h + 120).contains(tip):
            center = QPointF(tip.x() + TIP_TO_CENTER[0], tip.y() + TIP_TO_CENTER[1])
            self._paint_buddy(p, tip, t)

            if self.model.bubble is not None:
                self._paint_bubble(p, center, t, w)

            if self.model.confirm is not None:
                self._paint_confirm_pill(p, center, t, w, h)
            elif self.model.state != "idle" and self.model.label_text:
                self._paint_label_pill(p, center, t, w, h)

    def _paint_ink(self, p: QPainter, item: InkItem, t: float, win_w: float, win_h: float) -> None:
        op = item.opacity(t)
        if op <= 0.01:
            return
        col = _qcolor(item.color_rgba, op)
        rect = self._rect_dip(item.rect)

        p.save()
        if item.shape == "circle":
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(col, 3.0))
            p.drawEllipse(rect)
        elif item.shape == "ellipse":
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(col, max(2.0, item.width)))
            p.drawEllipse(rect)
        elif item.shape in ("box", "highlight"):
            r = rect.adjusted(-3, -3, 3, 3)
            fill = QColor(col)
            fill.setAlphaF(col.alphaF() * 0.14)
            p.setBrush(fill)
            p.setPen(QPen(col, max(2.0, item.width)))
            p.drawRoundedRect(r, 6.0, 6.0)
        elif item.shape == "rect":
            pen = QPen(col, 2.0, Qt.PenStyle.CustomDashLine)
            pen.setDashPattern([6.0, 4.0])
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(pen)
            p.drawRoundedRect(rect, 6.0, 6.0)
        elif item.shape in ("line", "arrow") and len(item.points) >= 2:
            a = self._to_dip(*item.points[0])
            b = self._to_dip(*item.points[-1])
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(col, max(2.0, item.width), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            if item.shape == "line":
                p.drawLine(a, b)
            else:
                ang = math.atan2(b.y() - a.y(), b.x() - a.x())
                head = 14.0
                shaft_end = QPointF(b.x() - math.cos(ang) * head * 0.6, b.y() - math.sin(ang) * head * 0.6)
                p.drawLine(a, shaft_end)
                tip_poly = QPainterPath()
                tip_poly.moveTo(b)
                tip_poly.lineTo(
                    b.x() - math.cos(ang - math.pi / 7.0) * head,
                    b.y() - math.sin(ang - math.pi / 7.0) * head,
                )
                tip_poly.lineTo(
                    b.x() - math.cos(ang + math.pi / 7.0) * head,
                    b.y() - math.sin(ang + math.pi / 7.0) * head,
                )
                tip_poly.closeSubpath()
                p.setBrush(col)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawPath(tip_poly)
                if item.text:
                    self._paint_ink_label(p, item.text, QRectF(b.x(), b.y(), 0, 0), win_w, win_h, col)
        elif item.shape in ("stroke", "pen", "marker") and len(item.points) >= 2:
            frac = item.reveal_fraction(t)
            pts = [self._to_dip(px, py) for px, py in item.points]
            count = max(2, int(round(len(pts) * frac)))
            path = QPainterPath()
            path.moveTo(pts[0])
            for pt_d in pts[1:count]:
                path.lineTo(pt_d)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(col, item.width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawPath(path)
        elif item.shape == "step":
            pos = rect.topLeft()
            badge = QRectF(pos.x() - 12.0, pos.y() - 12.0, 24.0, 24.0)
            p.setBrush(col)
            p.setPen(QPen(QColor(255, 255, 255, int(230 * op)), 1.5))
            p.drawEllipse(badge)
            font = QFont("Segoe UI", 10, QFont.Weight.Bold)
            p.setFont(font)
            p.setPen(QColor(255, 255, 255, int(255 * op)))
            p.drawText(badge, Qt.AlignmentFlag.AlignCenter, str(item.step_num))
            if item.text:
                self._paint_ink_label(p, item.text, badge, win_w, win_h, col)
        elif item.shape == "label":
            self._paint_ink_label(p, item.text, rect, win_w, win_h, col)
        elif item.shape == "card":
            self._paint_ink_card(p, item.text, rect.topLeft(), win_w, win_h, op)
        elif item.shape == "text":
            pos = rect.topLeft()
            font = QFont("Segoe UI", 11, QFont.Weight.DemiBold)
            p.setFont(font)
            p.setPen(QColor(255, 255, 255, int(220 * op)))
            p.drawText(QPointF(pos.x() + 1, pos.y() + 1), item.text)
            p.setPen(col)
            p.drawText(pos, item.text)

        if item.shape in ("circle", "ellipse", "box", "highlight") and item.text:
            self._paint_ink_label(p, item.text, rect, win_w, win_h, col)
        p.restore()

    def _paint_ink_label(self, p: QPainter, text: str, r: QRectF, win_w: float, win_h: float, col: QColor) -> None:
        if not text:
            return
        font = QFont("Segoe UI", 10, QFont.Weight.DemiBold)
        p.setFont(font)
        fm = QFontMetrics(font)
        br = fm.boundingRect(0, 0, 280, 60, Qt.TextFlag.TextWordWrap, text)
        bw = br.width() + 20.0
        bh = br.height() + 10.0
        below = r.bottom() + 10.0 + bh < win_h
        x = min(max(8.0, r.center().x() - bw / 2.0), max(8.0, win_w - bw - 8.0))
        y = (r.bottom() + 10.0) if below else max(8.0, r.top() - 10.0 - bh)
        box = QRectF(x, y, bw, bh)
        p.setBrush(col)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(box, bh / 2.0, bh / 2.0)
        p.setPen(QColor(255, 255, 255, int(255 * col.alphaF())))
        p.drawText(box.adjusted(10, 5, -10, -5), Qt.TextFlag.TextWordWrap, text)

    def _paint_ink_card(self, p: QPainter, text: str, pos: QPointF, win_w: float, win_h: float, op: float) -> None:
        font = QFont("Segoe UI", 10)
        p.setFont(font)
        fm = QFontMetrics(font)
        br = fm.boundingRect(0, 0, 300, 240, Qt.TextFlag.TextWordWrap, text)
        cw = min(320.0, br.width() + 24.0)
        ch = min(260.0, br.height() + 18.0)
        x = min(max(10.0, pos.x()), max(10.0, win_w - cw - 10.0))
        y = min(max(10.0, pos.y()), max(10.0, win_h - ch - 10.0))
        box = QRectF(x, y, cw, ch)
        p.setBrush(QColor(255, 255, 255, int(235 * op)))
        p.setPen(QPen(QColor(21, 23, 28, int(45 * op)), 1.0))
        p.drawRoundedRect(box, 10.0, 10.0)
        p.setPen(QColor(21, 23, 28, int(255 * op)))
        p.drawText(box.adjusted(12, 9, -12, -9), Qt.TextFlag.TextWordWrap, text)

    def _paint_answer_card(self, p: QPainter, card: InkItem, win_w: float, win_h: float) -> None:
        font = QFont("Segoe UI", 10)
        p.setFont(font)
        fm = QFontMetrics(font)
        br = fm.boundingRect(0, 0, 340, 420, Qt.TextFlag.TextWordWrap, card.text)
        cw = 368.0
        ch = min(win_h - 48.0, max(72.0, br.height() + 44.0))
        x = max(16.0, win_w - cw - 20.0)
        y = 24.0
        box = QRectF(x, y, cw, ch)
        p.setBrush(QColor(255, 255, 255, 242))
        p.setPen(QPen(QColor(21, 23, 28, 45), 1.0))
        p.drawRoundedRect(box, 12.0, 12.0)

        p.setPen(QColor(INK_MUTED))
        hdr_font = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
        p.setFont(hdr_font)
        p.drawText(QRectF(x + 14, y + 10, 140, 18), Qt.AlignmentFlag.AlignVCenter, "FREEFALL ANSWER")

        close_r = QRectF(box.right() - 26, y + 8, 18, 18)
        self._answer_close_rect = close_r
        p.setBrush(QColor(21, 23, 28, 22))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(close_r)
        p.setPen(QPen(QColor(INK_DARK), 1.4))
        p.drawLine(QPointF(close_r.left() + 5, close_r.top() + 5), QPointF(close_r.right() - 5, close_r.bottom() - 5))
        p.drawLine(QPointF(close_r.right() - 5, close_r.top() + 5), QPointF(close_r.left() + 5, close_r.bottom() - 5))

        p.setFont(font)
        p.setPen(QColor(INK_DARK))
        p.drawText(box.adjusted(14, 30, -14, -12), Qt.TextFlag.TextWordWrap, card.text)

    def _paint_buddy(self, p: QPainter, tip: QPointF, t: float) -> None:
        pose = self.model.pose
        state = self.model.state
        bx = tip.x() - TIP_OFFSET[0] + pose.shake
        by = tip.y() - TIP_OFFSET[1] - 1.5 * pose.breath

        p.save()
        # Pivot at center (16, 16) in 28x28 box
        p.translate(bx + 16.0, by + 16.0)
        p.rotate(pose.tilt)
        sc = pose.scale * (1.0 + 0.035 * pose.breath)
        p.scale(sc, sc)
        p.translate(-16.0, -16.0)

        # Listening mic halo rings
        if state == "listening":
            lv = self.model.mic_level
            ring1 = QColor(CANOPY)
            ring1.setAlphaF(0.55)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(ring1, 1.6))
            rad1 = 11.0 * (1.0 + lv * 0.9)
            p.drawEllipse(QPointF(16.0, 16.0), rad1, rad1)
            if not self.model.reduce_motion:
                ring2 = QColor(CANOPY)
                ring2.setAlphaF(0.22)
                p.setPen(QPen(ring2, 1.2))
                rad2 = 11.0 * (1.3 + lv * 1.3)
                p.drawEllipse(QPointF(16.0, 16.0), rad2, rad2)

        # Done celebration burst ring
        if self.model.burst_start is not None:
            b = t - self.model.burst_start
            if 0.0 <= b < 0.6:
                c = QColor(LANDED)
                c.setAlphaF(0.5 * (1.0 - b / 0.6))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(c, 2.0))
                rad = 11.0 * (0.6 + 1.6 * (b / 0.6))
                p.drawEllipse(QPointF(16.0, 16.0), rad, rad)

        drop = _drop_path()
        grad = QLinearGradient(0, 0, BUDDY_SIZE, BUDDY_SIZE)
        if state in ("waiting", "paused"):
            grad.setColorAt(0.0, QColor(HOLD))
            grad.setColorAt(1.0, QColor(HOLD_DEEP))
        elif state == "error":
            grad.setColorAt(0.0, QColor(CUTAWAY))
            grad.setColorAt(1.0, QColor(CUTAWAY))
        else:
            grad.setColorAt(0.0, QColor(CANOPY_HI))
            grad.setColorAt(0.5, QColor(CANOPY))
            grad.setColorAt(1.0, QColor(CANOPY_DEEP))

        p.setBrush(grad)
        p.setPen(QPen(QColor(255, 255, 255, 242), 1.6))
        p.drawPath(drop)

        # Thinking shimmer clipped inside the Drop
        if state == "thinking" and not self.model.reduce_motion:
            p.save()
            p.setClipPath(drop)
            phase = (t % 1.1) / 1.1
            sx = -12.0 + 44.0 * phase
            shimmer = QLinearGradient(sx - 7, 0, sx + 7, 0)
            shimmer.setColorAt(0.0, QColor(255, 255, 255, 0))
            shimmer.setColorAt(0.5, QColor(255, 255, 255, 190))
            shimmer.setColorAt(0.7, QColor(SKY))
            shimmer.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.setBrush(shimmer)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRect(QRectF(sx - 7, 0, 14, 28))
            p.restore()

        # Glossy highlight
        p.save()
        p.translate(12.5, 12.5)
        p.rotate(-45.0)
        p.setBrush(QColor(255, 255, 255, 90))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(-4.5, -3.0, 9.0, 6.0))
        p.restore()

        # Inner glyph
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255))
        if state in ("paused", "waiting"):
            p.drawRoundedRect(QRectF(12.7, 12.5, 2.2, 7.0), 0.8, 0.8)
            p.drawRoundedRect(QRectF(17.1, 12.5, 2.2, 7.0), 0.8, 0.8)
        elif state == "error":
            p.setFont(QFont("Segoe UI", 8, QFont.Weight.Black))
            p.setPen(QColor(255, 255, 255))
            p.drawText(QRectF(10, 10, 12, 12), Qt.AlignmentFlag.AlignCenter, "!")
        elif state == "done":
            p.setPen(QPen(QColor(255, 255, 255), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawLine(QPointF(12.5, 16.2), QPointF(15.0, 18.6))
            p.drawLine(QPointF(15.0, 18.6), QPointF(19.6, 13.4))

        p.restore()

    def _paint_bubble(self, p: QPainter, center: QPointF, t: float, win_w: float) -> None:
        b = self.model.bubble
        if b is None:
            return
        op = b.opacity(t)
        if op <= 0.01:
            return
        vis = b.visible_chars(t)
        shown = b.text[:vis]
        if not shown:
            return
        font = QFont("Segoe UI", 10, QFont.Weight.Medium)
        p.setFont(font)
        fm = QFontMetrics(font)
        br = fm.boundingRect(0, 0, 224, 120, Qt.TextFlag.TextWordWrap, shown)
        bw = max(84.0, br.width() + 24.0)
        bh = max(32.0, br.height() + 18.0)

        flip = (center.x() + 24.0 + bw) > (win_w - 8.0)
        bx = (center.x() - 20.0 - bw) if flip else (center.x() + 20.0)
        bx = max(8.0, min(bx, win_w - bw - 8.0))
        by = max(8.0, center.y() - bh / 2.0)
        box = QRectF(bx, by, bw, bh)

        p.save()
        p.setBrush(QColor(255, 255, 255, int(238 * op)))
        p.setPen(QPen(QColor(21, 23, 28, int(40 * op)), 1.0))
        p.drawRoundedRect(box, 12.0, 12.0)
        p.setPen(QColor(21, 23, 28, int(255 * op)))
        p.drawText(box.adjusted(12, 9, -12, -9), Qt.TextFlag.TextWordWrap, shown)
        p.restore()

    def _paint_label_pill(self, p: QPainter, center: QPointF, t: float, win_w: float, win_h: float) -> None:
        text = self.model.label_text
        font = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
        p.setFont(font)
        fm = QFontMetrics(font)
        tw = fm.horizontalAdvance(text)
        pw = max(64.0, tw + 44.0)
        ph = 26.0
        px = min(max(8.0, center.x() - pw / 2.0), max(8.0, win_w - pw - 8.0))
        py = min(max(8.0, center.y() + PILL_GAP), max(8.0, win_h - ph - 8.0))
        pill = QRectF(px, py, pw, ph)
        self._pill_rect_dip = pill

        p.save()
        p.setBrush(QColor(255, 255, 255, 232))
        p.setPen(QPen(QColor(21, 23, 28, 38), 1.0))
        p.drawRoundedRect(pill, ph / 2.0, ph / 2.0)

        dot_hex = STATE_DOT_COLORS.get(self.model.state, CANOPY)
        dot_c = QColor(dot_hex)
        if self.model.state == "listening":
            dot_c.setAlphaF(0.55 + 0.45 * math.cos(2.0 * math.pi * t / 1.2))
        p.setBrush(dot_c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(px + 13.0, py + ph / 2.0), 3.0, 3.0)

        p.setPen(QColor(INK_DARK))
        p.drawText(QRectF(px + 21.0, py, tw + 6.0, ph), Qt.AlignmentFlag.AlignVCenter, text)

        stop_r = QRectF(pill.right() - 22.0, py + 4.0, 18.0, 18.0)
        self._stop_btn_rect = stop_r
        p.setBrush(QColor(21, 23, 28, 25))
        p.drawEllipse(stop_r)
        p.setBrush(QColor(INK_DARK))
        p.drawRoundedRect(QRectF(stop_r.center().x() - 3.5, stop_r.center().y() - 3.5, 7.0, 7.0), 1.5, 1.5)
        p.restore()

    def _paint_confirm_pill(self, p: QPainter, center: QPointF, t: float, win_w: float, win_h: float) -> None:
        c = self.model.confirm
        if c is None:
            return
        rem = c.remaining(t)
        secs = max(0, int(math.ceil(rem)))
        summary = c.summary[:38] + ("…" if len(c.summary) > 38 else "")

        font = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
        sub_font = QFont("Segoe UI", 9)
        p.setFont(font)
        fm = QFontMetrics(font)
        sw = fm.horizontalAdvance(summary)
        time_txt = f"in {secs} s"
        tw = QFontMetrics(sub_font).horizontalAdvance(time_txt)

        pw = sw + tw + 156.0
        ph = 34.0
        px = min(max(8.0, center.x() - pw / 2.0), max(8.0, win_w - pw - 8.0))
        py = min(max(8.0, center.y() + PILL_GAP), max(8.0, win_h - ph - 8.0))
        pill = QRectF(px, py, pw, ph)
        self._pill_rect_dip = pill

        p.save()
        p.setBrush(QColor(255, 255, 255, 240))
        p.setPen(QPen(QColor(21, 23, 28, 45), 1.0))
        p.drawRoundedRect(pill, ph / 2.0, ph / 2.0)

        # Countdown ring
        ring_r = QRectF(px + 8.0, py + 6.0, 22.0, 22.0)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(21, 23, 28, 30), 2.2))
        p.drawEllipse(ring_r)
        frac = max(0.0, min(1.0, rem / max(1.0, c.total)))
        p.setPen(QPen(QColor(HOLD), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(ring_r, 90 * 16, -int(round(frac * 360 * 16)))
        p.setFont(QFont("Consolas", 8, QFont.Weight.Bold))
        p.setPen(QColor(INK_DARK))
        p.drawText(ring_r, Qt.AlignmentFlag.AlignCenter, str(secs))

        # Summary + countdown text
        tx = ring_r.right() + 8.0
        p.setFont(font)
        p.drawText(QRectF(tx, py, sw + 4, ph), Qt.AlignmentFlag.AlignVCenter, summary)
        tx += sw + 8.0
        p.setFont(sub_font)
        p.setPen(QColor(INK_MUTED))
        p.drawText(QRectF(tx, py, tw + 4, ph), Qt.AlignmentFlag.AlignVCenter, time_txt)

        # Cancel & Now buttons
        cancel_r = QRectF(pill.right() - 102.0, py + 5.0, 52.0, 24.0)
        now_r = QRectF(pill.right() - 46.0, py + 5.0, 40.0, 24.0)
        self._cancel_btn_rect = cancel_r
        self._now_btn_rect = now_r

        p.setBrush(QColor(INK_DARK))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(cancel_r, 12.0, 12.0)
        p.setFont(font)
        p.setPen(QColor(255, 255, 255))
        p.drawText(cancel_r, Qt.AlignmentFlag.AlignCenter, "Cancel")

        p.setBrush(QColor(CANOPY))
        p.setPen(Qt.PenStyle.NoPen)
        p.setOpacity(0.14)
        p.drawRoundedRect(now_r, 12.0, 12.0)
        p.setOpacity(1.0)
        p.setPen(QColor(CANOPY))
        p.drawText(now_r, Qt.AlignmentFlag.AlignCenter, "Now")
        p.restore()


class OverlayController:
    """Manages one transparent overlay per monitor and drives 60 Hz animation."""

    def __init__(self, model: BuddyModel | None = None) -> None:
        self.model = model or BuddyModel()
        self.windows: list[OverlayScreenWindow] = []
        self._visible_to_capture = False
        self._active = False
        self._timer = QTimer()
        self._timer.setInterval(16)  # ~60 Hz
        self._timer.timeout.connect(self.step)
        self._screens_connected = False

    def show(self) -> None:
        self._active = True
        self.rebuild()
        if not self._timer.isActive():
            self._timer.start()
        if not self._screens_connected:
            app = QGuiApplication.instance()
            if app is not None:
                app.screenAdded.connect(self._on_screens_changed)
                app.screenRemoved.connect(self._on_screens_changed)
                self._screens_connected = True

    def hide(self) -> None:
        self._active = False
        self._timer.stop()
        for win in self.windows:
            win.hide()

    def close(self) -> None:
        self.hide()
        for win in self.windows:
            win.close()
            win.deleteLater()
        self.windows.clear()

    def set_visible_to_capture(self, visible: bool) -> None:
        self._visible_to_capture = bool(visible)
        for win in self.windows:
            win.set_visible_to_capture(self._visible_to_capture)

    def _on_screens_changed(self, *_args) -> None:
        if self._active:
            self.rebuild()

    def _pair_screens_with_origins(self) -> list[tuple[QScreen, tuple[float, float]]]:
        qscreens = QGuiApplication.screens()
        if not qscreens:
            return []
        try:
            phys = list_displays()
        except Exception:
            phys = []
        out: list[tuple[QScreen, tuple[float, float]]] = []
        for idx, qs in enumerate(qscreens):
            dpr = max(1.0, float(qs.devicePixelRatio()))
            geo: QRect = qs.geometry()
            origin = (float(geo.x()) * dpr, float(geo.y()) * dpr)
            if idx < len(phys):
                origin = (float(phys[idx].x), float(phys[idx].y))
            else:
                for d in phys:
                    if abs(d.width_pt - geo.width() * dpr) < 4 and abs(d.height_pt - geo.height() * dpr) < 4:
                        origin = (float(d.x), float(d.y))
                        break
            out.append((qs, origin))
        return out

    def rebuild(self) -> None:
        for win in self.windows:
            win.hide()
            win.close()
            win.deleteLater()
        self.windows.clear()

        for screen, phys_origin in self._pair_screens_with_origins():
            win = OverlayScreenWindow(
                self.model,
                screen,
                phys_origin,
                exclude_from_capture=not self._visible_to_capture,
            )
            if self._active:
                win.show()
                win.apply_native_flags()
            self.windows.append(win)

    def step(self) -> None:
        try:
            ptr = cursor_position()
        except Exception:
            pos = QCursor.pos()
            ptr = (float(pos.x()), float(pos.y()))
        self.model.advance(ptr)
        qpos = QCursor.pos()
        qxy = (qpos.x(), qpos.y())
        for win in self.windows:
            win.update_hit_test(qxy)
            if win.isVisible():
                win.update()
