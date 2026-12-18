"""Phase 4 tests: requirements.txt markers, PyInstaller spec, .ico icon, launcher, and CI workflow."""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path
from unittest import mock

from PIL import Image

from freefall.gui import launcher

ROOT = Path(__file__).resolve().parent.parent
PIN_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9.+!-]+)$")


def test_requirements_txt_markers_and_pins():
    req_file = ROOT / "requirements.txt"
    assert req_file.is_file()
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    expected = set(pyproject["project"]["dependencies"]) | set(pyproject["project"]["optional-dependencies"]["gui"])

    seen: dict[str, tuple[str, str]] = {}
    for raw in req_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        spec, sep, marker = line.partition(";")
        m = PIN_RE.match(spec.replace(" ", ""))
        assert m, f"requirements.txt entry must be exact-pinned: {raw!r}"
        seen[m.group(1).lower()] = (m.group(2), marker.strip() if sep else "")

    # Key platform markers exist
    assert 'sys_platform == "darwin"' in seen["pyobjc-core"][1]
    assert 'sys_platform == "win32"' in seen["pywin32"][1]
    assert 'sys_platform == "win32"' in seen["pyside6-essentials"][1]
    assert 'sys_platform == "win32"' in seen["keyring"][1]

    # Every core + gui dependency from pyproject.toml appears cleanly in requirements.txt
    for req in expected:
        pkg = req.split(";", 1)[0].split("==", 1)[0].strip().lower()
        assert pkg in seen, f"{pkg} missing from requirements.txt"


def test_windows_icon_and_pyinstaller_spec_valid():
    ico = ROOT / "packaging" / "windows" / "freefall.ico"
    assert ico.is_file()
    with Image.open(ico) as im:
        assert im.format == "ICO"
        sizes = im.info.get("sizes") or {im.size}
        assert (256, 256) in sizes or im.size == (256, 256)

    spec = ROOT / "freefall.spec"
    text = spec.read_text(encoding="utf-8")
    ast.parse(text, filename=str(spec))
    for asset_rel in (
        "src/freefall/gui/launcher.py",
        "packaging/windows/freefall.ico",
        "assets/freefall-logo-light.png",
        "assets/freefall-logo-dark.png",
    ):
        assert asset_rel in text
        assert (ROOT / asset_rel).is_file()

    iss = ROOT / "packaging" / "windows" / "freefall.iss"
    assert iss.is_file()
    assert "Freefall.exe" in iss.read_text(encoding="utf-8")


def test_frozen_launcher_dispatch():
    with mock.patch("freefall.cli.main", return_value=0) as cli_main:
        assert launcher.main(["--brain-serve", "--host", "127.0.0.1", "--port", "8765"]) == 0
        cli_main.assert_called_once_with(["serve", "--host", "127.0.0.1", "--port", "8765"])

    with mock.patch("freefall.cli.main", return_value=0) as cli_main:
        assert launcher.main(["doctor", "--ping"]) == 0
        cli_main.assert_called_once_with(["doctor", "--ping"])

    with mock.patch("freefall.gui.app.main", return_value=0) as gui_main:
        assert launcher.main(["--show"]) == 0
        gui_main.assert_called_once_with(["--show"])


def test_windows_workflows_policy_and_secrets():
    import sys

    sys.path.insert(0, str(ROOT / "scripts" / "ci"))
    try:
        import gate
    finally:
        sys.path.pop(0)

    for rel in (".github/workflows/windows-ci.yml", ".github/workflows/windows-release.yml"):
        wf = ROOT / rel
        assert wf.is_file()
        assert gate.workflow_problems(wf) == []
        content = wf.read_text(encoding="utf-8")
        assert "secrets." not in content
