# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

project_root = Path(SPECPATH)
icon_file = project_root / "assets" / "app_icon.ico"

datas = []
datas += collect_data_files("certifi")

hiddenimports = [
    "pynput.keyboard._win32",
    "pynput.mouse._win32",
    "httpx",
    "httpcore",
    "h11",
    "anyio",
    "anyio._backends._asyncio",
    "certifi",
]

excludes = [
    # Unrelated packages that may exist in global Python
    "PyQt5",
    "PyQt6",
    "tkinter",
    "PIL",
    "Pillow",
    "matplotlib",
    "scipy",
    "pandas",
    "IPython",
    "jupyter",
    "pytest",
    "unittest",
    "pydoc",
    "doctest",
    "setuptools",
    "pip",
    "wheel",
    "av",
    "moviepy",
    "imageio",
    "imageio_ffmpeg",
    "faster_whisper",
    "ctranslate2",
    "onnxruntime",
    "tokenizers",
    "huggingface_hub",
    "yt_dlp",
    "bs4",
    "soupsieve",
    "esprima",
    "pyautogui",
    "pyscreeze",
    "pytweening",
    "pymsgbox",
    "pyperclip",
    "mouseinfo",
    "pygetwindow",
    "requests",
    "urllib3",
    "rich",
    "typer",
    "click",
    "yaml",
    "markdown_it",
    # Unused PySide6 modules (keep QtCore, QtGui, QtWidgets)
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQuick3D",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DExtras",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtGraphs",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtSql",
    "PySide6.QtPrintSupport",
    "PySide6.QtTest",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtUiTools",
    "PySide6.QtPositioning",
    "PySide6.QtLocation",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtStateMachine",
    "PySide6.QtSpatialAudio",
    "PySide6.QtTextToSpeech",
    "PySide6.QtHttpServer",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtDBus",
    "PySide6.QtNetwork",
    "PySide6.QtNetworkAuth",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "PySide6.QtXml",
]

a = Analysis(
    [str(project_root / "main.py")],
    pathex=[str(project_root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=1,
)

# Strip unused heavy Qt/OpenCV binaries & translations (e.g. ffmpeg, QtPdf, QtQuick, unused locales)
_DROP_BINARY_SUBSTRINGS = (
    "opencv_videoio_ffmpeg",
    "qt6pdf",
    "qt6quick",
    "qt6qml",
    "qt6network",
    "qt6opengl",
    "qt6virtualkeyboard",
    "qt6multimedia",
    "qt6webengine",
    "d3dcompiler_47",
    "opengl32sw",
)

def _keep_binary(entry):
    name = entry[0].replace("\\", "/").lower()
    for bad in _DROP_BINARY_SUBSTRINGS:
        if bad in name:
            return False
    return True

def _keep_data(entry):
    name = entry[0].replace("\\", "/").lower()
    if "pyside6/translations/" in name and "zh_cn" not in name:
        return False
    return True

a.binaries = [b for b in a.binaries if _keep_binary(b)]
a.datas = [d for d in a.datas if _keep_data(d)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="RESG海克斯大乱斗助手",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(icon_file) if icon_file.exists() else None,
)
