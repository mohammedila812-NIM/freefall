"""Tray popover window: ask input, mode switcher, live confirmation, tasks & answers."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .settings_store import GuiSettings, TaskRecord, disclosure_summary
from .theme import BORDER, CANOPY, INK_MUTED, STATUS_COLORS, SURFACE, SURFACE_SUBTLE

_MODES = (
    ("dry-run", "Dry-run"),
    ("background", "Background"),
    ("drive", "Drive"),
    ("guide", "Guide"),
)


class PopoverWindow(QWidget):
    """Compact floating popover anchored above the Windows notification area."""

    ask_submitted = Signal(str)
    stop_requested = Signal()
    mode_changed = Signal(str)
    turbo_toggled = Signal(bool)
    retry_requested = Signal()
    confirm_replied = Signal(str, bool)
    open_settings_requested = Signal()
    open_history_requested = Signal()
    open_onboarding_requested = Signal()
    quit_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Freefall")
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setFixedWidth(368)
        self.setMaximumHeight(580)
        self.setStyleSheet(f"PopoverWindow {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 10px; }}")

        self._confirm_id: str | None = None
        self._confirm_remaining = 0
        self._confirm_timer = QTimer(self)
        self._confirm_timer.setInterval(1000)
        self._confirm_timer.timeout.connect(self._tick_confirm)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 10)
        root.setSpacing(8)

        # Header
        hdr = QHBoxLayout()
        title = QLabel("<b>Freefall</b>")
        title.setStyleSheet("font-size: 14px;")
        self._status_dot = QLabel("●")
        self._status_label = QLabel("Not connected")
        self._status_label.setStyleSheet(f"color: {INK_MUTED}; font-size: 12px;")
        btn_hist = QPushButton("History")
        btn_hist.clicked.connect(self.open_history_requested)
        btn_set = QPushButton("Settings")
        btn_set.clicked.connect(self.open_settings_requested)
        hdr.addWidget(title)
        hdr.addWidget(self._status_dot)
        hdr.addWidget(self._status_label)
        hdr.addStretch(1)
        hdr.addWidget(btn_hist)
        hdr.addWidget(btn_set)
        root.addLayout(hdr)

        # Brain problem / note
        self._note_box = QFrame()
        self._note_box.setStyleSheet(f"background: {SURFACE_SUBTLE}; border: 1px solid {BORDER}; border-radius: 6px;")
        note_row = QHBoxLayout(self._note_box)
        note_row.setContentsMargins(8, 6, 8, 6)
        self._note_label = QLabel("")
        self._note_label.setWordWrap(True)
        self._note_label.setStyleSheet(f"color: {INK_MUTED}; font-size: 12px;")
        self._retry_btn = QPushButton("Retry")
        self._retry_btn.clicked.connect(self.retry_requested)
        note_row.addWidget(self._note_label, 1)
        note_row.addWidget(self._retry_btn)
        self._note_box.hide()
        root.addWidget(self._note_box)

        # Sending banner
        self._sending_label = QLabel("")
        self._sending_label.setWordWrap(True)
        self._sending_label.setStyleSheet(f"color: {INK_MUTED}; font-size: 11px;")
        root.addWidget(self._sending_label)

        # Ask input
        ask_row = QHBoxLayout()
        self._ask_edit = QLineEdit()
        self._ask_edit.setPlaceholderText("Ask Freefall to do something…")
        self._ask_edit.returnPressed.connect(self._submit)
        self._send_btn = QPushButton("Send")
        self._send_btn.setProperty("primary", True)
        self._send_btn.clicked.connect(self._submit)
        self._stop_btn = QPushButton("Stop")
        self._stop_btn.setProperty("danger", True)
        self._stop_btn.clicked.connect(self.stop_requested)
        self._stop_btn.hide()
        ask_row.addWidget(self._ask_edit, 1)
        ask_row.addWidget(self._send_btn)
        ask_row.addWidget(self._stop_btn)
        root.addLayout(ask_row)

        self._talk_hint = QLabel("Hold Ctrl+Space to talk · Esc twice stops everything")
        self._talk_hint.setStyleSheet(f"color: {INK_MUTED}; font-size: 11px;")
        root.addWidget(self._talk_hint)

        # Mode switcher
        mode_row = QHBoxLayout()
        mode_row.setSpacing(4)
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_buttons: dict[str, QPushButton] = {}
        for key, label in _MODES:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setStyleSheet(
                f"QPushButton {{ padding: 4px 8px; font-size: 12px; }}"
                f"QPushButton:checked {{ background: {CANOPY}; color: white; border-color: {CANOPY}; }}"
            )
            btn.clicked.connect(lambda _chk=False, m=key: self.mode_changed.emit(m))
            self._mode_group.addButton(btn)
            self._mode_buttons[key] = btn
            mode_row.addWidget(btn, 1)
        self._turbo_btn = QPushButton("Turbo")
        self._turbo_btn.setCheckable(True)
        self._turbo_btn.setToolTip(
            "Turbo mode: decides autonomously with minimal restrictions (still asks before deleting, paying, or entering passwords)"
        )
        self._turbo_btn.setStyleSheet(
            "QPushButton { padding: 4px 10px; font-size: 12px; font-weight: 600; }"
            "QPushButton:checked { background: #D97706; color: white; border-color: #D97706; }"
        )
        self._turbo_btn.toggled.connect(self.turbo_toggled)
        mode_row.addWidget(self._turbo_btn)
        root.addLayout(mode_row)

        # Confirmation banner
        self._confirm_box = QFrame()
        self._confirm_box.setStyleSheet("background: #FEF3C7; border: 1px solid #F59E0B; border-radius: 6px;")
        c_lay = QVBoxLayout(self._confirm_box)
        c_lay.setContentsMargins(8, 8, 8, 8)
        self._confirm_label = QLabel("")
        self._confirm_label.setWordWrap(True)
        c_btns = QHBoxLayout()
        self._confirm_cancel = QPushButton("Cancel")
        self._confirm_cancel.clicked.connect(lambda: self._answer_confirm(False))
        self._confirm_now = QPushButton("Allow Now")
        self._confirm_now.setProperty("primary", True)
        self._confirm_now.clicked.connect(lambda: self._answer_confirm(True))
        c_btns.addStretch(1)
        c_btns.addWidget(self._confirm_cancel)
        c_btns.addWidget(self._confirm_now)
        c_lay.addWidget(self._confirm_label)
        c_lay.addLayout(c_btns)
        self._confirm_box.hide()
        root.addWidget(self._confirm_box)

        # Scrollable activity area (answer, current task, recent)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setMaximumHeight(240)
        scroll.setStyleSheet(f"QScrollArea {{ background: {SURFACE}; border: none; }}")
        body = QWidget()
        body.setStyleSheet(f"background: {SURFACE};")
        self._body_lay = QVBoxLayout(body)
        self._body_lay.setContentsMargins(0, 4, 0, 4)
        self._body_lay.setSpacing(6)

        self._answer_box = QFrame()
        self._answer_box.setStyleSheet(f"background: {SURFACE_SUBTLE}; border: 1px solid {BORDER}; border-radius: 6px;")
        ans_lay = QVBoxLayout(self._answer_box)
        ans_lay.setContentsMargins(8, 6, 8, 6)
        ans_hdr = QHBoxLayout()
        ans_hdr.addWidget(QLabel("<b>Answer</b>"))
        ans_hdr.addStretch(1)
        copy_btn = QPushButton("Copy")
        copy_btn.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        copy_btn.clicked.connect(self._copy_answer)
        ans_hdr.addWidget(copy_btn)
        self._answer_label = QLabel("")
        self._answer_label.setWordWrap(True)
        self._answer_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        ans_lay.addLayout(ans_hdr)
        ans_lay.addWidget(self._answer_label)
        self._answer_box.hide()
        self._body_lay.addWidget(self._answer_box)

        self._current_label = QLabel("")
        self._current_label.setWordWrap(True)
        self._current_label.hide()
        self._body_lay.addWidget(self._current_label)

        self._recent_label = QLabel("No tasks yet.")
        self._recent_label.setWordWrap(True)
        self._recent_label.setStyleSheet(f"color: {INK_MUTED}; font-size: 12px;")
        self._body_lay.addWidget(self._recent_label)
        self._body_lay.addStretch(1)

        scroll.setWidget(body)
        root.addWidget(scroll)

        # Footer
        ftr = QHBoxLayout()
        btn_setup = QPushButton("Setup…")
        btn_setup.clicked.connect(self.open_onboarding_requested)
        btn_quit = QPushButton("Quit")
        btn_quit.clicked.connect(self.quit_requested)
        ftr.addWidget(btn_setup)
        ftr.addStretch(1)
        ftr.addWidget(btn_quit)
        root.addLayout(ftr)

    def _submit(self) -> None:
        text = self._ask_edit.text().strip()
        if not text:
            return
        self._ask_edit.clear()
        self.ask_submitted.emit(text)

    def _copy_answer(self) -> None:
        QApplication.clipboard().setText(self._answer_label.text())

    def set_status(self, state: str, text: str) -> None:
        color = STATUS_COLORS.get(state, STATUS_COLORS["offline"])
        self._status_dot.setStyleSheet(f"color: {color}; font-size: 12px;")
        self._status_label.setText(text)
        busy = state in ("working", "listening")
        self._stop_btn.setVisible(busy)

    def set_note(self, note: str | None, *, retryable: bool = False) -> None:
        if note:
            self._note_label.setText(note)
            self._retry_btn.setVisible(retryable)
            self._note_box.show()
        else:
            self._note_box.hide()

    def sync_settings(self, settings: GuiSettings, recipients: list[str]) -> None:
        if btn := self._mode_buttons.get(settings.mode):
            btn.setChecked(True)
        self._turbo_btn.blockSignals(True)
        self._turbo_btn.setChecked(bool(settings.turbo))
        self._turbo_btn.blockSignals(False)
        drive_btn = self._mode_buttons.get("drive")
        if drive_btn:
            drive_btn.setToolTip(
                "Drive uses your mouse & keyboard"
                if settings.drive_consent
                else "Enable 'Allow Drive mode' in Settings > Safety first"
            )
        self._talk_hint.setText(f"Hold {settings.talk_shortcut} to talk · Esc twice stops everything")
        self._sending_label.setText(
            disclosure_summary(
                recipients,
                capture_mode=settings.capture_mode,
                target_app=settings.private_app,
            )
        )

    def show_answer(self, text: str) -> None:
        if text.strip():
            self._answer_label.setText(text.strip())
            self._answer_box.show()

    def update_tasks(self, tasks: list[TaskRecord]) -> None:
        active = next((t for t in tasks if t.state == "active"), None)
        if active:
            steps = "\n".join(f"  • {s.line}" for s in active.steps[-5:])
            self._current_label.setText(f"<b>Now:</b> {active.title}\n{steps}" if steps else f"<b>Now:</b> {active.title}")
            self._current_label.show()
        else:
            self._current_label.hide()

        recent = [t for t in tasks if t.state != "active"][:3]
        if recent:
            lines = [f"• {t.title} ({t.state})" for t in recent]
            self._recent_label.setText("Recent:\n" + "\n".join(lines))
        else:
            self._recent_label.setText("No recent tasks yet.")

    def show_confirmation(self, confirm_id: str, description: str, seconds: int) -> None:
        self._confirm_id = confirm_id
        self._confirm_remaining = max(1, seconds)
        self._confirm_base_text = description
        self._confirm_label.setText(f"{description} ({self._confirm_remaining} s)")
        self._confirm_box.show()
        self._confirm_timer.start()
        self.popup_near_tray()

    def _tick_confirm(self) -> None:
        self._confirm_remaining -= 1
        if self._confirm_remaining <= 0:
            self._answer_confirm(False)
            return
        self._confirm_label.setText(f"{self._confirm_base_text} ({self._confirm_remaining} s)")

    def _answer_confirm(self, approved: bool) -> None:
        self._confirm_timer.stop()
        cid, self._confirm_id = self._confirm_id, None
        self._confirm_box.hide()
        if cid:
            self.confirm_replied.emit(cid, approved)

    def popup_near_tray(self, tray_rect=None) -> None:
        self.adjustSize()
        screen = QGuiApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else None
        if avail is not None:
            if tray_rect is not None and tray_rect.isValid():
                x = min(max(avail.left() + 8, tray_rect.center().x() - self.width() // 2), avail.right() - self.width() - 8)
                y = avail.bottom() - self.height() - 8
            else:
                x = avail.right() - self.width() - 12
                y = avail.bottom() - self.height() - 12
            self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self._ask_edit.setFocus()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            return
        super().keyPressEvent(event)
