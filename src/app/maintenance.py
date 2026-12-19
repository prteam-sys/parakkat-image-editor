"""Settings tools: what is stored and how big, clearing the work data (never what the tool has learned),
finding and removing older copies of the tool, and checking that everything the tool needs is there.

What is what (0.17.0):
  learned (kept by every clear): reviews/, databank/, library/, settings.local.json, and the touchup / review /
  feedback entries of the log (his reflection clicks, reviews and notes).
  work (cleared): .vault (kept copies), .held (photos waiting for a check), "Needs your eyes" (copies of stopped
  photos), the job list, and the exception / error entries of the log.
  His own folders (Photos to edit, Finished, Catalogue photos) are never touched.
"""

from __future__ import annotations

import importlib
import importlib.metadata as md
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

LEARNED_LOG_TYPES = {"touchup", "review", "feedback"}  # his clicks, reviews and notes: knowledge
_NAME = re.compile(r"parakkat[\s_-]*image[\s_-]*editor", re.I)
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", "Library", "AppData", "site-packages"}


# ---------------------------------------------------------------- storage and clearing
def _size(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    total = 0
    for root, _dirs, files in os.walk(p):
        for f in files:
            try:
                total += (Path(root) / f).stat().st_size
            except OSError:
                pass
    return total


def _log_file(folders: dict) -> Path:
    return Path(folders["logs"]) / "feedback_log.jsonl"


def _log_split(folders: dict) -> tuple[list[str], list[str]]:
    """(lines to keep, lines that are work) of the log: his learning stays, exceptions and errors go."""
    f = _log_file(folders)
    keep, work = [], []
    if f.exists():
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                t = json.loads(line).get("type")
            except ValueError:
                t = None
            (keep if t in LEARNED_LOG_TYPES else work).append(line)
    return keep, work


def storage_info(folders: dict, db, local_config: Path) -> dict:
    """Sizes of what a clear would remove, and of what it keeps. Every number is measured, none guessed."""
    work_dirs = [("vault", "Kept copies of originals and finished photos"), ("held", "Photos waiting for a check"),
                 ("exceptions", "Copies of photos the tool stopped on")]
    work = [{"id": k, "label": label, "bytes": _size(Path(folders[k])) if Path(folders[k]).exists() else 0} for k, label in work_dirs]
    keep_log, work_log = _log_split(folders)
    work.append({"id": "log", "label": "Error and stop messages", "bytes": sum(len(x) + 1 for x in work_log)})
    counts = db.counts()
    learned = [
        {"id": "reviews", "label": "Your reviews, marks and versions", "bytes": _size(Path(folders["reviews"]))},
        {"id": "databank", "label": "Photo bank studies", "bytes": _size(Path(folders["databank"]))},
        {"id": "library", "label": "Pairs of raw and final photos", "bytes": sum(_size(Path(folders[k])) for k in ("library_raw", "library_final") if Path(folders[k]).exists())},
        {"id": "edits", "label": "Your reflection fixes and notes", "bytes": sum(len(x) + 1 for x in keep_log)},
        {"id": "values", "label": "Learned values and your settings", "bytes": local_config.stat().st_size if local_config.exists() else 0},
    ]
    return {"work": work, "learned": learned, "work_bytes": sum(w["bytes"] for w in work),
            "jobs": {"waiting": counts.get("pending", 0) + counts.get("processing", 0) + counts.get("review", 0),
                     "stopped": counts.get("exception", 0) + counts.get("failed", 0), "finished": counts.get("done", 0) + counts.get("handled", 0)}}


def _empty(d: Path) -> int:
    n = 0
    if d.exists():
        for child in list(d.iterdir()):
            n += _size(child)
            shutil.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink(missing_ok=True)
    return n


def clear_work(folders: dict, db, app_support: Path) -> dict:
    """Empties the work data. Only inside the app's own folder (a folder moved elsewhere by hand is left, and reported)."""
    freed, skipped = 0, []
    for k in ("vault", "held", "exceptions"):
        d = Path(folders[k])
        if not d.resolve().is_relative_to(app_support.resolve()):
            skipped.append(k)
            continue
        freed += _empty(d)
    keep, work = _log_split(folders)
    f = _log_file(folders)
    if f.exists() and work:
        freed += sum(len(x) + 1 for x in work)
        tmp = f.with_suffix(".tmp")
        tmp.write_text("".join(x + "\n" for x in keep), encoding="utf-8")
        tmp.replace(f)
    jobs = db.wipe()
    return {"freed": freed, "jobs": jobs, "skipped": skipped}


# ---------------------------------------------------------------- older copies of the tool
def _version_of(p: Path) -> tuple | None:
    """The version of a copy: from the app's Info.plist, else from a version in its name."""
    try:
        if p.suffix == ".app":
            plist = p / "Contents" / "Info.plist"
            if plist.exists():
                v = plistlib.loads(plist.read_bytes()).get("CFBundleShortVersionString", "")
                m = _VERSION.search(v)
                if m:
                    return tuple(int(x) for x in m.groups())
    except Exception:  # noqa: BLE001 -- a damaged plist: fall back to the name
        pass
    m = _VERSION.search(p.name)
    return tuple(int(x) for x in m.groups()) if m else None


def default_roots() -> list[Path]:
    home = Path.home()
    roots = [Path("/Applications"), home / "Applications", home / "Downloads", home / "Desktop", home / "Documents"]
    return [r for r in roots if r.exists()]


def running_copy() -> Path | None:
    """The copy being run: the .app bundle in the built app (never None there), the source folder otherwise."""
    if getattr(sys, "frozen", False):
        for p in Path(sys.executable).resolve().parents:
            if p.suffix == ".app":
                return p
    return None


def find_old_copies(current: str, roots: list[Path] | None = None, app_support: Path | None = None, max_depth: int = 3) -> list[dict]:
    """Copies of the tool outside the running one: `.app` bundles, release `.zip` files and unzipped release folders (a folder that holds such a
    bundle). Never the running app, never the tool's own data folder, and never a source checkout (not an .app, a .zip or a release folder)."""
    cur = tuple(int(x) for x in _VERSION.search(current).groups())
    me, support = running_copy(), (app_support or Path.home() / "ParakkatImageEditor").resolve()
    found: dict[Path, dict] = {}

    def add(p: Path, kind: str, ver):
        rp = p.resolve()
        if rp == support or support in rp.parents or (me and (rp == me or me in rp.parents)):
            return
        if any(f in rp.parents for f in found):  # inside a release folder already listed
            return
        found[rp] = {"path": str(rp), "kind": kind, "version": ".".join(map(str, ver)) if ver else None, "bytes": _size(rp),
                     "modified": rp.stat().st_mtime, "older": bool(ver and ver < cur), "newer": bool(ver and ver > cur),
                     "same": bool(ver and ver == cur)}

    def walk(d: Path, depth: int):
        try:
            entries = sorted(d.iterdir())
        except OSError:
            return
        for p in entries:
            if p.name.startswith(".") or p.name in _SKIP_DIRS:
                continue
            if p.suffix == ".app" and _NAME.search(p.name):
                add(p, "app", _version_of(p))
            elif p.is_file() and p.suffix.lower() == ".zip" and _NAME.search(p.name):
                add(p, "zip", _version_of(p))
            elif p.is_dir() and p.suffix != ".app":
                try:
                    inner = [c for c in p.iterdir() if c.suffix == ".app" and _NAME.search(c.name)]
                except OSError:  # a folder he may not open
                    continue
                if inner and _NAME.search(p.name):
                    add(p, "folder", _version_of(inner[0]) or _version_of(p))
                elif depth < max_depth:
                    walk(p, depth + 1)

    for r in roots if roots is not None else default_roots():
        walk(r, 1)
    return sorted(found.values(), key=lambda c: (c["version"] is None, c["version"] or "", c["path"]))


def to_trash(path: str) -> tuple[bool, str]:
    """Moves one file or folder to the Trash / Recycle Bin (never a permanent delete)."""
    p = Path(path)
    if not p.exists():
        return False, "It is already gone."
    try:
        if sys.platform == "darwin":
            r = subprocess.run(["osascript", "-e", f'tell application "Finder" to delete POSIX file "{p}"'], capture_output=True, text=True, timeout=60)
        elif os.name == "nt":
            call = "DeleteDirectory" if p.is_dir() else "DeleteFile"
            ps = (f"Add-Type -AssemblyName Microsoft.VisualBasic; [Microsoft.VisualBasic.FileIO.FileSystem]::{call}"
                  f"('{str(p).replace(chr(39), chr(39) * 2)}', 'OnlyErrorDialogs', 'SendToRecycleBin')")
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True, timeout=120)
        else:
            r = subprocess.run(["gio", "trash", str(p)], capture_output=True, text=True, timeout=60)
    except Exception as e:  # noqa: BLE001
        return False, f"Could not move it to the Trash ({e.__class__.__name__})."
    return (r.returncode == 0 and not p.exists()), (r.stderr.strip()[:160] or "") if r.returncode else ""


def trash_copies(paths: list[str], current: str, **scan) -> dict:
    """Moves the chosen copies to the Trash. Only copies a fresh scan finds are touched, whatever the page sends."""
    allowed = {c["path"] for c in find_old_copies(current, **scan)}
    done, failed = [], []
    for p in paths:
        rp = str(Path(p).resolve())
        if rp not in allowed:
            failed.append({"path": p, "why": "That is not an older copy of the tool."})
            continue
        ok, why = to_trash(rp)
        (done if ok else failed).append(rp if ok else {"path": rp, "why": why or "Could not move it."})
    return {"done": done, "failed": failed}


# ---------------------------------------------------------------- system and dependencies
PACKAGES = [("OpenCV", "cv2", "opencv-python-headless"), ("NumPy", "numpy", "numpy"), ("scikit-image", "skimage", "scikit-image"),
            ("rawpy (camera RAW)", "rawpy", "rawpy"), ("pywebview (the window)", "webview", "pywebview")]


def _installed(module: str, dist: str) -> str | None:
    try:
        return md.version(dist)
    except md.PackageNotFoundError:
        pass
    try:  # the built app has no package metadata: ask the module
        return str(getattr(importlib.import_module(module), "__version__", "") or "installed")
    except Exception:  # noqa: BLE001
        return None


def pypi_latest(dist: str, timeout: float = 4.0) -> str | None:
    try:
        req = urllib.request.Request(f"https://pypi.org/pypi/{dist}/json", headers={"User-Agent": "parakkat-image-editor"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())["info"]["version"]
    except Exception:  # noqa: BLE001 -- offline is a normal answer
        return None


def _vt(v: str | None) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3])


def system_check(folders: dict, online: bool = True) -> dict:
    """Everything the tool needs, measured on this computer. Rows: {id, label, status ok|warn|fail|info, detail}."""
    frozen = bool(getattr(sys, "frozen", False))
    rows: list[dict] = []

    def row(id_, label, status, detail):
        rows.append({"id": id_, "label": label, "status": status, "detail": detail})

    if online:  # the newest versions, asked all at once so an offline computer does not wait five times
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(len(PACKAGES)) as ex:
            newest = dict(zip((d for _l, _m, d in PACKAGES), ex.map(lambda d: pypi_latest(d[2]), PACKAGES)))
    else:
        newest = {}
    row("python", "Python", "ok", f"{platform.python_version()}" + (" (inside the app: it changes only with a new version of the app)" if frozen else ""))
    for label, module, dist in PACKAGES:
        have = _installed(module, dist)
        if have is None:
            row(module, label, "warn" if module == "rawpy" else "fail",
                "Not installed: camera RAW files are left alone." if module == "rawpy" else "Not installed: the tool cannot run without it.")
            continue
        latest = newest.get(dist)
        if latest and _vt(latest) > _vt(have):
            row(module, label, "info", f"{have}. A newer one exists ({latest}); the tool is tested with {have}, so it changes only with a new version of the app.")
        else:
            row(module, label, "ok", have + (" (the newest)" if latest and _vt(latest) == _vt(have) else "" if latest else (" (could not check for newer: offline)" if online else "")))
    arch = platform.machine()
    row("system", "This computer", "ok", f"{platform.system()} {platform.release()} on {arch}")
    if sys.platform == "darwin" and arch in ("x86_64", "i386") and _installed("rawpy", "rawpy") is None:
        row("intel", "Camera RAW on an Intel Mac", "warn", "Camera RAW needs an Apple Silicon Mac. Other photos work as usual.")
    probe = Path(tempfile.gettempdir())
    for key, label in (("incoming_raw", "Photos folder"), ("output_root", "Finished photos folder"), ("vault", "Kept copies folder")):
        d = Path(folders.get(key, ""))
        try:
            d.mkdir(parents=True, exist_ok=True)
            t = d / f".write-test-{os.getpid()}"
            t.write_text("x")
            t.unlink()
            row(key, label, "ok", f"Can be written to: {d}")
        except OSError:
            row(key, label, "fail", f"Cannot be written to: {d}. On a Mac, allow the app in System Settings > Privacy & Security > Files and Folders.")
    free = shutil.disk_usage(Path(folders["output_root"]) if Path(folders["output_root"]).exists() else probe).free / 1e9
    row("disk", "Free space", "ok" if free >= 5 else "warn", f"{free:.0f} GB free" + ("" if free >= 5 else ": low for a big batch (each photo makes several sizes)."))
    return {"rows": rows, "frozen": frozen, "checked": time.time(), "worst": "fail" if any(r["status"] == "fail" for r in rows) else "warn" if any(r["status"] == "warn" for r in rows) else "ok"}
