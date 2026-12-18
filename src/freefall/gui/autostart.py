"""Windows launch-at-login via HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "Freefall"


def launch_command() -> str:
    """Command registered in HKCU Run for launching Freefall at Windows sign-in."""
    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return f'"{exe}"'
    # Prefer pythonw.exe next to python.exe when available so no console flashes.
    if exe.name.lower() == "python.exe":
        pythonw = exe.with_name("pythonw.exe")
        if pythonw.is_file():
            exe = pythonw
    return f'"{exe}" -m freefall.cli gui'


def is_enabled() -> bool:
    """True when Freefall is configured to launch at Windows sign-in."""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, VALUE_NAME)
            return isinstance(val, str) and bool(val.strip())
    except OSError:
        return False


def set_enabled(enabled: bool, command: str | None = None) -> tuple[bool, str | None]:
    """Enable or disable launch-at-login in HKCU Run. Returns `(ok, error)`."""
    if sys.platform != "win32":
        return False, "Launch at login is only supported on Windows."
    import winreg

    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command or launch_command())
            else:
                try:
                    winreg.DeleteValue(key, VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True, None
    except OSError as exc:
        return False, f"Could not update Windows startup entry: {exc.strerror or exc}"


def startup_command_value() -> str | None:
    """Return the raw registered Run value if present, else None."""
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, VALUE_NAME)
            return val if isinstance(val, str) else None
    except OSError:
        return None
