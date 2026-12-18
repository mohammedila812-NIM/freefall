# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Freefall Windows desktop app (`Freefall.exe`)."""

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata

datas = collect_data_files("freefall") + [
    ("packaging/windows/freefall.ico", "packaging/windows"),
    ("assets/freefall-logo-light.png", "assets"),
    ("assets/freefall-logo-dark.png", "assets"),
]
binaries = []

hiddenimports = (
    collect_submodules("freefall")
    + [
        "keyring.backends.Windows",
        "win32ctypes",
        "win32ctypes.pywin32",
        "win32com",
        "win32com.client",
        "pythoncom",
        "pywintypes",
        "win32security",
        "win32api",
        "win32con",
        "ntsecuritycon",
        "uvicorn.logging",
        "uvicorn.loops.auto",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets.auto",
        "sounddevice",
    ]
)

for _pkg in ("onnx_asr", "onnxruntime"):
    try:
        _d, _b, _h = collect_all(_pkg)
        datas += _d
        binaries += _b
        hiddenimports += _h
    except Exception:
        pass

for _dist in ("onnx-asr", "onnxruntime", "numpy", "sounddevice"):
    try:
        datas += copy_metadata(_dist)
    except Exception:
        pass

try:
    datas += collect_data_files("_sounddevice_data")
    hiddenimports.append("_sounddevice_data")
except Exception:
    pass

a = Analysis(
    ["src/freefall/gui/launcher.py"],
    pathex=["src"],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtPdf", "tkinter"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Freefall",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon="packaging/windows/freefall.ico",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Freefall",
)
