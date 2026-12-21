# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir-сборка Twitch TTS.

Модели TTS (models/) намеренно не упаковываются в exe: они лежат рядом
с exe в папке models/ и копируются скриптом build.ps1.
"""

from PyInstaller.utils.hooks import collect_all, collect_submodules

datas = [
    ("tts_app/web_dist", "tts_app/web_dist"),
    ("overlay", "overlay"),
    ("tts_app/assets", "tts_app/assets"),
]
binaries = []
hiddenimports = collect_submodules("uvicorn")

for package in ("piper_tts", "webview", "pystray", "edge_tts", "soundfile"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

hiddenimports += [
    "webview.platforms.edgechromium",
    "pystray._win32",
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
]

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "torch", "torchaudio", "matplotlib", "pytest"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TwitchTTS",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="tts_app/assets/icon.ico",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="TwitchTTS",
)
