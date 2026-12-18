"""System tray icon, context menu, and Windows toast notifications via QSystemTrayIcon."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import QMenu, QSystemTrayIcon, QWidget

from .theme import make_tray_icon

_MODES = (
    ("dry-run", "Dry-run"),
    ("background", "Background"),
    ("drive", "Drive"),
    ("guide", "Guide"),
)


class FreefallTray(QSystemTrayIcon):
    """Windows system tray controller using Qt's native QSystemTrayIcon."""

    toggle_popover_requested = Signal()
    mode_selected = Signal(str)
    turbo_toggled = Signal(bool)
    stop_requested = Signal()
    clear_drawings_requested = Signal()
    settings_requested = Signal()
    history_requested = Signal()
    onboarding_requested = Signal()
    quit_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(make_tray_icon("offline"), parent)
        self.setToolTip("Freefall — Not connected")
        self._icons = {
            name: make_tray_icon(name)
            for name in ("ready", "working", "listening", "connecting", "error", "offline")
        }

        menu = QMenu()
        open_act = menu.addAction("Open Freefall")
        open_act.triggered.connect(self.toggle_popover_requested)

        self._stop_act = menu.addAction("Stop Current Task")
        self._stop_act.setEnabled(False)
        self._stop_act.triggered.connect(self.stop_requested)

        mode_menu = menu.addMenu("Mode")
        self._mode_group = QActionGroup(mode_menu)
        self._mode_group.setExclusive(True)
        self._mode_actions: dict[str, QAction] = {}
        for key, label in _MODES:
            act = QAction(label, mode_menu, checkable=True)
            act.triggered.connect(lambda _chk=False, m=key: self.mode_selected.emit(m))
            self._mode_group.addAction(act)
            mode_menu.addAction(act)
            self._mode_actions[key] = act

        self._turbo_act = QAction("Turbo Mode", menu, checkable=True)
        self._turbo_act.toggled.connect(self.turbo_toggled)
        menu.addAction(self._turbo_act)

        menu.addSeparator()
        clear_act = menu.addAction("Clear Screen Drawings")
        clear_act.triggered.connect(self.clear_drawings_requested)
        hist_act = menu.addAction("History…")
        hist_act.triggered.connect(self.history_requested)
        set_act = menu.addAction("Settings…")
        set_act.triggered.connect(self.settings_requested)
        onb_act = menu.addAction("Setup / Onboarding…")
        onb_act.triggered.connect(self.onboarding_requested)

        menu.addSeparator()
        quit_act = menu.addAction("Quit Freefall")
        quit_act.triggered.connect(self.quit_requested)

        self.setContextMenu(menu)
        self.activated.connect(self._on_activated)

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.toggle_popover_requested.emit()

    def set_status(self, state: str, tooltip: str) -> None:
        self.setIcon(self._icons.get(state, self._icons["offline"]))
        self.setToolTip(f"Freefall — {tooltip}")
        self._stop_act.setEnabled(state in ("working", "listening"))

    def set_mode(self, mode: str) -> None:
        if act := self._mode_actions.get(mode):
            act.setChecked(True)

    def set_turbo(self, enabled: bool) -> None:
        self._turbo_act.blockSignals(True)
        self._turbo_act.setChecked(bool(enabled))
        self._turbo_act.blockSignals(False)

    def notify(self, title: str, message: str, *, error: bool = False, duration_ms: int = 4000) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon = QSystemTrayIcon.MessageIcon.Warning if error else QSystemTrayIcon.MessageIcon.Information
        self.showMessage(title, message, icon, duration_ms)
