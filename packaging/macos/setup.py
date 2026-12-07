"""
py2app build config. Run ONLY on macOS (py2app builds a real .app bundle;
it can't cross-compile from Linux) -- see packaging/github_actions, which
runs this on a macos-latest GitHub Actions runner so nobody needs a local
Mac just to produce a release build. Free tier GitHub Actions minutes cover
this comfortably at this project's scale (occasional releases, not CI on
every commit).

Usage (on macOS, or in CI):
    cd packaging/macos
    python3 setup.py py2app
"""

from setuptools import setup

APP = ["../../src/app/main.py"]
DATA_FILES = [
    ("ui", ["../../src/app/ui/index.html"]),
    ("", ["../../config/settings.default.json"]),
]
OPTIONS = {
    "argv_emulation": False,
    "packages": ["cv2", "numpy", "skimage", "webview"],
    "iconfile": None,  # add an .icns here once Kiran/Karthik produce one
    "plist": {
        "CFBundleName": "Parakkat Image Editor",
        "CFBundleIdentifier": "com.parakkatjewels.imageeditor",
        "CFBundleShortVersionString": "0.1.0",
        "NSHumanReadableCopyright": "Parakkat Jewels",
        # Unsigned/unnotarized per the zero-spend decision -- no special
        # entitlements needed, but folder-access prompts still require
        # these usage-description keys or macOS silently denies access.
        "NSDesktopFolderUsageDescription": "Needed to read raw product photos and write finished exports.",
        "NSDocumentsFolderUsageDescription": "Needed to read raw product photos and write finished exports.",
    },
}

setup(
    app=APP,
    data_files=DATA_FILES,
    options={"py2app": OPTIONS},
    setup_requires=["py2app"],
)
