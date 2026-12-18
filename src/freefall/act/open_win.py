"""Windows live-mode handlers for `open` and `copy` in Executor."""

from __future__ import annotations

import os
import shutil
import time
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image

from ..open_links import SCHEME, instant_link, link_error

_KNOWN_FOLDERS = {
    "downloads": "Downloads",
    "documents": "Documents",
    "desktop": "Desktop",
    "pictures": "Pictures",
    "music": "Music",
    "videos": "Videos",
}

_SHELL_TARGETS = {
    "recycle bin": "shell:RecycleBinFolder",
    "trash": "shell:RecycleBinFolder",
    "this pc": "shell:MyComputerFolder",
    "my computer": "shell:MyComputerFolder",
    "computer": "shell:MyComputerFolder",
    "control panel": "shell:ControlPanelFolder",
    "settings": "ms-settings:",
    "windows settings": "ms-settings:",
    "file explorer": "explorer.exe",
    "explorer": "explorer.exe",
    "task manager": "taskmgr.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "notepad": "notepad.exe",
    "paint": "mspaint.exe",
    "mspaint": "mspaint.exe",
    "command prompt": "cmd.exe",
    "cmd": "cmd.exe",
    "powershell": "powershell.exe",
}


def crop_frame_image(frame: Any, args: dict[str, Any]) -> Image.Image | None:
    """Crop rectangle `args` (x, y, w, h) from `frame.jpeg`, clipped to frame bounds."""
    if frame is None or not getattr(frame, "jpeg", None):
        return None
    try:
        img = Image.open(BytesIO(frame.jpeg))
        box = (
            max(0, int(args["x"])),
            max(0, int(args["y"])),
            min(img.width, int(args["x"]) + int(args["w"])),
            min(img.height, int(args["y"]) + int(args["h"])),
        )
        if box[2] - box[0] < 2 or box[3] - box[1] < 2:
            return None
        return img.crop(box).convert("RGB")
    except Exception:
        return None


def _app_paths_lookup(name: str) -> str | None:
    import winreg

    candidates = [name] if name.lower().endswith(".exe") else [f"{name}.exe", name]
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for cand in candidates:
            subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{cand}"
            try:
                with winreg.OpenKey(root, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, "")
                    if isinstance(val, str) and val.strip():
                        p = Path(val.strip().strip('"'))
                        if p.exists():
                            return str(p)
            except OSError:
                continue
    return None


def _start_menu_dirs() -> list[Path]:
    dirs: list[Path] = []
    if pd := os.environ.get("ProgramData"):
        dirs.append(Path(pd) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    if appdata := os.environ.get("APPDATA"):
        dirs.append(Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    return dirs


def _find_app_or_shortcut(name: str, start_menu_dirs: list[Path] | None = None) -> str | None:
    if hit := _app_paths_lookup(name):
        return hit
    for cand in (name, f"{name}.exe") if not name.lower().endswith(".exe") else (name,):
        if found := shutil.which(cand):
            return found
    needle = name.removesuffix(".exe").lower()
    for root in start_menu_dirs if start_menu_dirs is not None else _start_menu_dirs():
        if not root.is_dir():
            continue
        for lnk in root.rglob("*.lnk"):
            if lnk.stem.lower() == needle:
                return str(lnk)
    if start_menu_dirs is None:
        home = Path.home()
        for desktop in (home / "Desktop", home / "OneDrive" / "Desktop", Path(os.environ.get("PUBLIC", "")) / "Desktop"):
            if desktop.is_dir():
                for lnk in desktop.glob("*.lnk"):
                    if lnk.stem.lower() == needle:
                        return str(lnk)
    return None


def resolve_open_target(
    target: str,
    *,
    home: Path | None = None,
    start_menu_dirs: list[Path] | None = None,
) -> tuple[str | None, str | None]:
    """Resolve an `open` target on Windows. Returns `(launch_target, error)`."""
    raw = target.strip()
    if not raw:
        return None, "open_not_found: empty target"
    if err := link_error(raw):
        return None, err
    if SCHEME.match(raw):
        return raw, None

    home = home or Path.home()
    clean = raw.rstrip(".")
    lower = clean.lower()
    if folder_name := _KNOWN_FOLDERS.get(lower):
        folder = home / folder_name
        if folder.is_dir():
            return str(folder), None

    if shell_target := _SHELL_TARGETS.get(lower):
        if shell_target.endswith(".exe"):
            resolved = shutil.which(shell_target) or shell_target
            return resolved, None
        return shell_target, None

    explicit = Path(raw).expanduser()
    if explicit.exists():
        return str(explicit), None

    if app := _find_app_or_shortcut(clean, start_menu_dirs=start_menu_dirs):
        return app, None

    if url := instant_link(raw):
        return url, None

    return None, f"open_not_found: no app, folder or link named {raw!r}"


def open_target(target: str, *, launcher=None) -> str | None:
    """Open an app, folder, or validated link on Windows via os.startfile. Returns error or None."""
    launch, err = resolve_open_target(target)
    if err is not None or launch is None:
        return err or "open_not_found"
    try:
        (launcher or os.startfile)(launch)
        return None
    except OSError as exc:
        return f"open_failed: {exc.strerror or exc}"


def copy_region_to_clipboard(frame: Any, args: dict[str, Any]) -> str | None:
    """Crop `args` from `frame` and copy to the Windows clipboard as CF_DIB."""
    crop = crop_frame_image(frame, args)
    if crop is None:
        return "bad_command: nothing to copy in that region"
    buf = BytesIO()
    crop.save(buf, "BMP")
    dib = buf.getvalue()[14:]  # strip 14-byte BITMAPFILEHEADER for CF_DIB

    import win32clipboard

    last_exc: Exception | None = None
    for _ in range(5):
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32clipboard.CF_DIB, dib)
            finally:
                win32clipboard.CloseClipboard()
            return None
        except Exception as exc:
            last_exc = exc
            time.sleep(0.02)
    return f"clipboard_failed: {last_exc}"
