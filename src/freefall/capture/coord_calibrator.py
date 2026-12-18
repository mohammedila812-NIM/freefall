"""Screen coordinate calibration & UIA target snapping on Windows.

Integrates optional landmarks from `screen-coord-tool` (`calibrated_coords.json`)
and Windows UI Automation center-snapping so clicks land accurately across DPI
scales and multi-monitor layouts.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from platformdirs import user_data_dir

from ..act.mapping import Mapping
from ..types import Frame

_SNAP_ROLES = frozenset(
    {
        "button",
        "menuitem",
        "tab",
        "checkbox",
        "radio",
        "link",
        "field",
        "combobox",
    }
)


def calibrated_coords_path() -> Path:
    if sys.platform == "win32":
        return Path(user_data_dir("Freefall", appauthor=False, roaming=True)) / "calibrated_coords.json"
    return Path.home() / ".config" / "freefall" / "calibrated_coords.json"


def find_screen_coord_tool() -> Path | None:
    """Locate an installed `screen-coord-tool/main.py` without hardcoding user names."""
    candidates: list[Path] = []
    env = os.environ.get("FREEFALL_SCREEN_COORD_TOOL", "").strip()
    if env:
        p = Path(env).expanduser()
        candidates.append(p / "main.py" if p.is_dir() else p)
    here = Path(__file__).resolve()
    for parent in list(here.parents[:6]) + [Path.cwd(), Path.cwd().parent]:
        candidates.append(parent / "screen-coord-tool" / "main.py")
    home = Path.home()
    candidates.extend(
        [
            home / "Desktop" / "alis" / "screen-coord-tool" / "main.py",
            home / "Desktop" / "screen-coord-tool" / "main.py",
        ]
    )
    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def launch_calibrator(save_path: Path | None = None, monitor: int = 1) -> tuple[bool, str]:
    """Launch `screen-coord-tool` interactively and save pinned coordinates."""
    tool = find_screen_coord_tool()
    if tool is None:
        return False, "screen-coord-tool was not found next to the workspace or on Desktop."
    target = save_path or calibrated_coords_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, f"Cannot create calibration folder: {exc}"

    py = "python" if getattr(sys, "frozen", False) else sys.executable
    cmd = [py, str(tool), "--monitor", str(monitor), "--output", "both", "--save", str(target)]
    try:
        subprocess.Popen(cmd, cwd=str(tool.parent))
        return True, f"Opened Screen Coord Calibrator; pinned points save to {target}."
    except Exception as exc:
        return False, f"Could not launch screen-coord-tool: {exc}"


def load_calibrated_points(path: Path | None = None) -> list[dict[str, Any]]:
    """Load saved calibrated landmarks (`screen_x`, `screen_y`, `label`) from disk."""
    p = path or calibrated_coords_path()
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []
    pts = raw.get("points") if isinstance(raw, dict) else raw
    if not isinstance(pts, list):
        return []
    out: list[dict[str, Any]] = []
    for i, item in enumerate(pts, 1):
        if not isinstance(item, dict):
            continue
        sx = item.get("screen_x", item.get("x"))
        sy = item.get("screen_y", item.get("y"))
        if isinstance(sx, (int, float)) and isinstance(sy, (int, float)):
            label = str(item.get("label") or f"Pin {i}").strip()
            out.append({"label": label[:60], "screen_x": int(round(sx)), "screen_y": int(round(sy))})
    return out[:24]


def calibration_prompt_hint(frame: Frame | None, path: Path | None = None) -> str:
    """Format pinned screen-coord-tool landmarks in the current screenshot coordinate space."""
    pts = load_calibrated_points(path)
    if not pts or frame is None:
        return ""
    mp = Mapping.for_frame(frame)
    mapped: list[str] = []
    for pt in pts:
        shot = mp.to_shot(float(pt["screen_x"]), float(pt["screen_y"]))
        if shot is not None:
            mapped.append(f"{pt['label']}=({shot[0]}, {shot[1]})")
    if not mapped:
        return ""
    return "Calibrated screen landmarks (exact screenshot X Y): " + "; ".join(mapped)


def snap_to_uia_center(
    gx: float,
    gy: float,
    *,
    max_w: float = 340.0,
    max_h: float = 120.0,
) -> tuple[float, float]:
    """Refine `(gx, gy)` to the center of the smallest containing UIA control if small & interactive."""
    if sys.platform != "win32":
        return gx, gy
    try:
        from ..act import ax
    except Exception:
        return gx, gy
    try:
        chain = ax.element_chain(gx, gy, depth=3)
    except Exception:
        return gx, gy
    for el in chain:
        role = (el.role or "").lower()
        if role not in _SNAP_ROLES:
            continue
        if el.w <= 4 or el.h <= 4 or el.w > max_w or el.h > max_h:
            continue
        if el.x <= gx <= el.x + el.w and el.y <= gy <= el.y + el.h:
            cx = el.x + el.w * 0.5
            cy = el.y + el.h * 0.5
            return round(cx, 1), round(cy, 1)
    return gx, gy
