"""Windows global hotkeys via RegisterHotKey + QAbstractNativeEventFilter."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, QTimer, Signal

WM_HOTKEY = 0x0312

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_MODS = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "shift": MOD_SHIFT,
    "alt": MOD_ALT,
    "option": MOD_ALT,
    "win": MOD_WIN,
    "super": MOD_WIN,
    "meta": MOD_WIN,
}

_VK_MAP = {
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    **{ch: ord(ch.upper()) for ch in "abcdefghijklmnopqrstuvwxyz0123456789"},
}


def parse_shortcut(spec: str) -> tuple[int, int] | None:
    """Parse `'Ctrl+Space'` -> `(win32_mod_flags, vk_code)` or None if invalid."""
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    if not parts:
        return None
    mods = 0
    key_name = parts[-1]
    for mod in parts[:-1]:
        flag = _MODS.get(mod)
        if flag is None:
            return None
        mods |= flag
    vk = _VK_MAP.get(key_name)
    if vk is None or mods == 0 and not key_name.startswith("f"):
        return None
    return mods, vk


class GlobalHotkeys(QObject, QAbstractNativeEventFilter):
    """Registers Windows global hotkeys and tracks hold-to-talk key release."""

    talk_pressed = Signal()
    talk_released = Signal()
    open_triggered = Signal()

    TALK_ID = 1
    OPEN_ID = 2

    def __init__(self, parent: QObject | None = None) -> None:
        QObject.__init__(self, parent)
        QAbstractNativeEventFilter.__init__(self)
        self._registered: dict[int, int] = {}  # id -> vk
        self._talk_down = False
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(30)
        self._poll_timer.timeout.connect(self._check_talk_release)
        self._user32 = ctypes.WinDLL("user32", use_last_error=True) if sys.platform == "win32" else None

    def register_shortcuts(
        self,
        talk: str,
        open_key: str,
        *,
        fallback_talk: str = "Ctrl+Shift+Space",
    ) -> tuple[str, str | None]:
        """Register talk and open shortcuts. Returns `(active_talk_shortcut, problem_or_none)`."""
        self.unregister_all()
        if self._user32 is None:
            return talk, None
        parsed = parse_shortcut(talk)
        if parsed is None:
            return talk, f"Invalid talk shortcut {talk!r}."
        mods, vk = parsed
        active_talk = talk
        problem: str | None = None
        if not self._user32.RegisterHotKey(None, self.TALK_ID, mods | MOD_NOREPEAT, vk):
            fb = parse_shortcut(fallback_talk) if talk.lower() != fallback_talk.lower() else None
            if fb and self._user32.RegisterHotKey(None, self.TALK_ID, fb[0] | MOD_NOREPEAT, fb[1]):
                active_talk = fallback_talk
                self._registered[self.TALK_ID] = fb[1]
                problem = f"{talk} was already taken by another app; switched to {fallback_talk}."
            else:
                problem = f"Could not register {talk} (already used by another app). Pick another in Settings > Shortcuts."
        else:
            self._registered[self.TALK_ID] = vk

        if open_parsed := parse_shortcut(open_key):
            omods, ovk = open_parsed
            if self._user32.RegisterHotKey(None, self.OPEN_ID, omods | MOD_NOREPEAT, ovk):
                self._registered[self.OPEN_ID] = ovk
        return active_talk, problem

    def unregister_all(self) -> None:
        self._poll_timer.stop()
        self._talk_down = False
        if self._user32 is not None:
            for hid in list(self._registered):
                try:
                    self._user32.UnregisterHotKey(None, hid)
                except Exception:
                    pass
        self._registered.clear()

    def nativeEventFilter(self, event_type, message) -> tuple[bool, int]:
        if sys.platform != "win32" or event_type not in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            return False, 0
        try:
            msg = ctypes.cast(int(message), ctypes.POINTER(wintypes.MSG)).contents
        except Exception:
            return False, 0
        if msg.message == WM_HOTKEY:
            hid = int(msg.wParam)
            if hid == self.TALK_ID and not self._talk_down:
                self._talk_down = True
                self._poll_timer.start()
                self.talk_pressed.emit()
                return True, 0
            if hid == self.OPEN_ID:
                self.open_triggered.emit()
                return True, 0
        return False, 0

    def _check_talk_release(self) -> None:
        if not self._talk_down or self._user32 is None:
            self._poll_timer.stop()
            return
        vk = self._registered.get(self.TALK_ID)
        if vk is None or not (self._user32.GetAsyncKeyState(vk) & 0x8000):
            self._talk_down = False
            self._poll_timer.stop()
            self.talk_released.emit()
