"""
py2app build config. Run ONLY on macOS (py2app builds a real .app bundle;
it can't cross-compile) -- .github/workflows/build-macos.yml runs this on a
GitHub Actions macOS runner so nobody needs a local Mac to produce a build.

Usage (on macOS, or in CI):
    cd packaging/macos
    python3 setup.py py2app
"""

import sys
from pathlib import Path

from setuptools import setup

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
# main.py imports app/, pipeline/, image_engine/ from src/. py2app only finds
# modules on sys.path at build time, so without this they were left out of
# the bundle and the app crashed on launch.
sys.path.insert(0, str(SRC))
from app import __version__  # noqa: E402

APP = [str(SRC / "app" / "main.py")]
DATA_FILES = [
    ("ui", [str(SRC / "app" / "ui" / "index.html")]),
    ("", [str(ROOT / "config" / "settings.default.json")]),
]
OPTIONS = {
    "argv_emulation": False,
    "packages": ["cv2", "numpy", "skimage", "rawpy", "webview", "app", "pipeline", "image_engine", "matching", "calibration"],
    "iconfile": None,  # add an .icns here once Kiran/Karthik produce one
    "plist": {
        "CFBundleName": "Parakkat Image Editor",
        "CFBundleDisplayName": "Parakkat Image Editor",
        "CFBundleIdentifier": "com.parakkatjewels.imageeditor",
        "CFBundleShortVersionString": __version__,
        "CFBundleVersion": __version__,
        "NSHumanReadableCopyright": "Parakkat Jewels",
        # Unsigned/unnotarized per the zero-spend decision -- no special
        # entitlements needed, but folder-access prompts still require
        # these usage-description keys or macOS silently denies access.
        "NSDesktopFolderUsageDescription": "Needed to read raw product photos and write finished exports.",
        "NSDocumentsFolderUsageDescription": "Needed to read raw product photos and write finished exports.",
        "NSDownloadsFolderUsageDescription": "Needed to read raw product photos and write finished exports.",
    },
}

setup(
    app=APP,
    name="Parakkat Image Editor",
    data_files=DATA_FILES,
    options={"py2app": OPTIONS},
)
