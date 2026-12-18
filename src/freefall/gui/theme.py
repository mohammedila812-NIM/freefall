"""Shared colors, stylesheet, and QPainter tray icons for the Windows GUI."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

CANOPY = "#2D6A4F"
CANOPY_HOVER = "#245740"
HOLD = "#D97706"
ERROR = "#DC2626"
LISTENING = "#2563EB"
INK = "#111827"
INK_MUTED = "#6B7280"
SURFACE = "#FFFFFF"
SURFACE_SUBTLE = "#F6F7F5"
BORDER = "#E5E7EB"

APP_STYLESHEET = f"""
QWidget {{
    font-family: "Segoe UI", sans-serif;
    font-size: 13px;
    color: {INK};
}}
QDialog, QMainWindow {{
    background: {SURFACE};
}}
QScrollArea, QScrollArea > QWidget, QScrollArea > QWidget > QWidget {{
    background: {SURFACE};
    border: none;
}}
QLineEdit, QComboBox, QSpinBox, QTextEdit, QPlainTextEdit {{
    background: {SURFACE};
    border: 1px solid {BORDER};
    border-radius: 6px;
    padding: 6px 8px;
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{
    border-color: {CANOPY};
}}
QPushButton {{
    background: {SURFACE_SUBTLE};
    border: 1px solid {BORDER};
    border-radius: 6px;
    padding: 6px 12px;
}}
QPushButton:hover {{
    background: #ECEEEB;
}}
QPushButton[primary="true"] {{
    background: {CANOPY};
    color: #FFFFFF;
    border-color: {CANOPY};
    font-weight: 600;
}}
QPushButton[primary="true"]:hover {{
    background: {CANOPY_HOVER};
}}
QPushButton[primary="true"]:disabled {{
    background: #9CA3AF;
    border-color: #9CA3AF;
}}
QPushButton[danger="true"] {{
    background: #FEE2E2;
    color: #991B1B;
    border-color: #FCA5A5;
}}
QListWidget {{
    background: {SURFACE_SUBTLE};
    border: 1px solid {BORDER};
    border-radius: 6px;
    outline: 0;
}}
QListWidget::item {{
    padding: 6px 10px;
    border-radius: 4px;
}}
QListWidget::item:selected {{
    background: {CANOPY};
    color: #FFFFFF;
}}
QGroupBox {{
    font-weight: 600;
    border: 1px solid {BORDER};
    border-radius: 8px;
    margin-top: 10px;
    padding-top: 14px;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
}}
"""

STATUS_COLORS = {
    "ready": "#16A34A",
    "working": CANOPY,
    "listening": LISTENING,
    "connecting": HOLD,
    "error": ERROR,
    "offline": "#9CA3AF",
}


def make_tray_icon(state: str = "ready") -> QIcon:
    """Render a crisp 32x32 tray icon with a colored status badge."""
    pix = QPixmap(32, 32)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    # Stylised Freefall drop silhouette.
    drop = QPainterPath()
    drop.moveTo(16, 3)
    drop.cubicTo(24, 13, 26, 19, 24, 24)
    drop.cubicTo(21, 29, 11, 29, 8, 24)
    drop.cubicTo(6, 19, 8, 13, 16, 3)
    p.setBrush(QBrush(QColor(CANOPY)))
    p.setPen(QPen(QColor("#1B4332"), 1.2))
    p.drawPath(drop)

    # Inner highlight.
    p.setBrush(QBrush(QColor(255, 255, 255, 70)))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(11, 14, 5, 7)

    # Bottom-right status dot.
    dot_color = QColor(STATUS_COLORS.get(state, STATUS_COLORS["offline"]))
    p.setBrush(QBrush(dot_color))
    p.setPen(QPen(QColor("#FFFFFF"), 1.5))
    p.drawEllipse(20, 20, 10, 10)
    p.end()
    return QIcon(pix)
