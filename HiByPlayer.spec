# -*- mode: python ; coding: utf-8 -*-
# Сборка только под Windows: один dist\HiByPlayer.exe без консоли.
datas = [("index.html", "."), ("web/dist", "web/dist"), ("assets", "assets")]
hiddenimports = ["server", "webview.platforms.winforms"]

excludes = [
    "webview.platforms.qt", "webview.platforms.gtk", "webview.platforms.cef",
    "webview.platforms.android", "webview.platforms.mshtml",
    "tkinter", "PyQt5", "PyQt6", "PySide2", "PySide6",
]

a = Analysis(
    ["app.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name="HiByPlayer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon="assets/icon.ico",
)
