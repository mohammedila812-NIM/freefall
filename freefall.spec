# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Freefall Windows desktop app (`Freefall.exe`)."""

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

datas = collect_data_files("freefall") + [
    ("packaging/windows/freefall.ico", "packaging/windows"),
    ("assets/freefall-logo-light.png", "assets"),
    ("assets/freefall-logo-dark.png", "assets"),
]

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
    ]
)

a = Analysis(
    ["src/freefall/gui/launcher.py"],
    pathex=["src"],
    binaries=[],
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
