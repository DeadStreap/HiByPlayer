# -*- mode: python ; coding: utf-8 -*-
import sys

datas = [("index.html", "."), ("assets", "assets")]
hiddenimports = ["server"]

if sys.platform == "darwin":
    hiddenimports += ["webview.platforms.cocoa"]
    icon = "assets/icon.icns"
else:
    hiddenimports += ["webview.platforms.winforms"]
    icon = "assets/icon.ico"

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

if sys.platform == "darwin":
    exe = EXE(
        pyz, a.scripts, [],
        exclude_binaries=True,
        name="HiByPlayer",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
        icon=icon,
    )
    coll = COLLECT(
        exe, a.binaries, a.datas,
        strip=False,
        upx=False,
        name="HiByPlayer",
    )
    app = BUNDLE(
        coll,
        name="HiByPlayer.app",
        icon=icon,
        bundle_identifier="com.deadstreap.hibyplayer",
        info_plist={
            "CFBundleDisplayName": "HiBy Пульт",
            "CFBundleName": "HiByPlayer",
            "NSHighResolutionCapable": True,
        },
    )
else:
    exe = EXE(
        pyz, a.scripts, a.binaries, a.datas, [],
        name="HiByPlayer",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
        icon=icon,
    )
