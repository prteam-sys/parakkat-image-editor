"""
App entry point. A real native window (pywebview, using macOS's built-in
WebKit -- no bundled Chromium, keeps the .app small) wrapping a local HTML
UI. All business logic lives in image_engine/pipeline/matching/calibration;
this file is glue only, by design, so the UI can be rebuilt or replaced
without touching anything that actually processes images.

`main.py --selftest` runs one synthetic photo through the whole pipeline
without opening a window and exits 0/1 -- the release build runs it on the
built .app so a bundle with a missing module or file never ships.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
if not getattr(sys, "frozen", False):
    # Running from source: make src/ importable (the .app bundle has its own copies).
    sys.path.insert(0, str(HERE.parent))

from app import __version__, feedback_log  # noqa: E402
from app.update_checker import check_for_update  # noqa: E402
from image_engine import rawdevelop  # noqa: E402
from image_engine.naming import CAMERA_RAW_EXTENSIONS, GUIDE_HTML  # noqa: E402
from pipeline import held, vault
from pipeline.queue import (add_sku, destination, folder_gone, process_one, read_image, run_batch, save_finished,  # noqa: E402
                            why_unreadable)
from pipeline.state import JobStateDB  # noqa: E402
from pipeline.watcher import scan_once  # noqa: E402

APP_SUPPORT = Path.home() / "ParakkatImageEditor"
CONFIG_LOCAL = APP_SUPPORT / "settings.local.json"
# In the .app, py2app puts settings.default.json next to this script
# (Contents/Resources); from source it's in the repo's config/ folder.
CONFIG_DEFAULT = next(p for p in (HERE / "settings.default.json",
                                  HERE.parents[1] / "config" / "settings.default.json") if p.exists())
UI_INDEX = HERE / "ui" / "index.html"
WATCH_EVERY_SEC = 8
CHOOSABLE_FOLDERS = ("incoming_raw", "output_root", "catalogue_masters")


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in override.items():
        out[k] = _deep_merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def load_config() -> dict:
    """Shipped defaults, with settings.local.json (if present) layered on top.
    The local file holds only the values tuned on this Mac, so a new version
    that adds a setting or changes a default still reaches Sanal -- the old
    full-copy approach pinned every value at first launch and would have
    crashed on any setting added later."""
    cfg = json.loads(CONFIG_DEFAULT.read_text(encoding="utf-8"))
    if CONFIG_LOCAL.exists():
        cfg = _deep_merge(cfg, json.loads(CONFIG_LOCAL.read_text(encoding="utf-8")))
    rawdevelop.configure(cfg)  # the camera RAW settings are read wherever a photo is opened
    return cfg


def save_local(update: dict) -> None:
    """Layer `update` into settings.local.json (Sanal's choices on this Mac)."""
    current = json.loads(CONFIG_LOCAL.read_text(encoding="utf-8")) if CONFIG_LOCAL.exists() else {}
    CONFIG_LOCAL.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_LOCAL.with_suffix(".tmp")
    tmp.write_text(json.dumps(_deep_merge(current, update), indent=2), encoding="utf-8")
    tmp.replace(CONFIG_LOCAL)


def _local_swap(path: list, value=None, delete: bool = False) -> tuple[bool, object]:
    """Set (or delete) one nested value in settings.local.json; returns
    whether it was there before and its old value (for undo)."""
    current = json.loads(CONFIG_LOCAL.read_text(encoding="utf-8")) if CONFIG_LOCAL.exists() else {}
    node = current
    for k in path[:-1]:
        node = node.setdefault(k, {})
    had, old = path[-1] in node, node.get(path[-1])
    if delete:
        node.pop(path[-1], None)
    else:
        node[path[-1]] = value
    CONFIG_LOCAL.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_LOCAL.with_suffix(".tmp")
    tmp.write_text(json.dumps(current, indent=2), encoding="utf-8")
    tmp.replace(CONFIG_LOCAL)
    return had, old


def resolve_folders(cfg: dict) -> dict:
    folders = {k: str(Path(v).expanduser()) for k, v in cfg["folders"].items()}
    for k, p in folders.items():
        Path(p).parent.mkdir(parents=True, exist_ok=True) if k == "job_state_db" else Path(p).mkdir(parents=True, exist_ok=True)
    return folders


def _reveal(path: str) -> None:
    """Open a folder in Finder, or a photo in its default app."""
    if sys.platform == "darwin":
        subprocess.run(["open", path], check=False)
    elif os.name == "nt":
        os.startfile(path)  # noqa: S606 -- a path from our own config or job list
    else:
        subprocess.run(["xdg-open", path], check=False)


def _select_in_finder(path: str) -> None:
    if sys.platform == "darwin":
        subprocess.run(["open", "-R", path], check=False)
    elif os.name == "nt":
        subprocess.run(["explorer", "/select,", path], check=False)
    else:
        _reveal(str(Path(path).parent))


def _data_url(path: Path, size: int) -> str | None:
    img = read_image(path)
    return None if img is None else _jpeg_url(img, size)


def _jpeg_url(img, size: int) -> str | None:
    import cv2
    s = size / max(img.shape[:2])
    if s < 1:
        img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode() if ok else None


def _crop_view(img, x0: float, y0: float, x1: float, y1: float, px: int) -> dict:
    """The part of a square picture between these shares, as a JPEG at up to `px` wide, with the box it covers."""
    a, b = sorted((min(1.0, max(0.0, float(x0))), min(1.0, max(0.0, float(x1)))))
    c, d = sorted((min(1.0, max(0.0, float(y0))), min(1.0, max(0.0, float(y1)))))
    if b - a < 0.02 or d - c < 0.02:
        return {"ok": False}
    H, W = img.shape[:2]
    part = img[round(c * H):round(d * H), round(a * W):round(b * W)]
    return {"ok": True, "image": _jpeg_url(part, min(2400, max(300, int(px)))), "box": [a, c, b, d]}


def _plain(v):
    """What pywebview can send to the page. It runs a bare json.dumps on every result, so one numpy number,
    a set or a NaN anywhere in an answer made the whole call fail and the page show nothing."""
    import math

    import numpy as np
    if isinstance(v, dict):
        return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set, frozenset)):
        return [_plain(x) for x in v]
    if isinstance(v, np.ndarray):
        return _plain(v.tolist())
    if isinstance(v, np.generic):
        v = v.item()
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, Path):
        return str(v)
    return v


def _plain_error(e: Exception) -> str:
    """A failure in the words Sanal can act on. The unusual ones keep their type and text, and point at the log."""
    import errno
    import sqlite3
    if isinstance(e, FileNotFoundError):
        name = Path(e.filename).name if getattr(e, "filename", None) else "a file"
        return (f"A file the tool needs isn't there ({name}): it was moved, renamed or deleted. "
                "Put it back where it was, or press Find the original on the photo.")
    if isinstance(e, PermissionError):
        return ("The Mac isn't letting this app use that file or folder. Open System Settings, Privacy & Security, "
                "Files and Folders (or Full Disk Access), allow Parakkat Image Editor, then try again.")
    if isinstance(e, OSError) and e.errno == errno.ENOSPC:
        return "The disk is full, so nothing could be saved. Free some space and try again."
    if isinstance(e, sqlite3.OperationalError) and "locked" in str(e).lower():
        return "The app's list was busy for a moment. Try again."
    if isinstance(e, MemoryError):
        return "The Mac ran out of memory on this photo. Close other apps and try again."
    return (f"Something went wrong ({type(e).__name__}: {e}). It is saved in the log: "
            "press Send log (top bar or Edit tab) and send the file to Vivek.")


def _guard(fn):
    """Every call from the page: the answer made safe to send, and a failure turned into a message the
    page shows (and a line in the log), never a call that quietly returns nothing."""
    import functools
    import traceback

    @functools.wraps(fn)
    def run(self, *args, **kwargs):
        try:
            return _plain(fn(self, *args, **kwargs))
        except Exception as e:  # noqa: BLE001 -- the page must always get an answer
            try:
                feedback_log.log_error(Path(self.folders["logs"]), where=fn.__name__, error=repr(e),
                                       trace="".join(traceback.format_exc().splitlines(True)[-6:]),
                                       file=args[0] if args and isinstance(args[0], str) and Path(args[0]).suffix else None)
            except Exception:  # noqa: BLE001
                pass
            return {"ok": False, "why": _plain_error(e)}
    return run


def _hidden(obj):
    """pywebview walks every public attribute of the api object looking for functions to give the page. It must not
    walk the window (the browser's whole native object graph: seconds of work on Windows, and on a Mac the Cocoa
    objects) or the job database: they are marked so it skips them."""
    try:
        obj._serializable = False
    except AttributeError:
        pass
    return obj


def _stopped_reason(reason: str | None) -> tuple[str | None, str | None]:
    """(what the card says, what kind of stop it was) for a photo the tool stopped on. Rows written before 0.15.0 can hold a
    whole traceback: that goes to the log, never onto a card."""
    if not reason:
        return reason, None
    if reason.startswith(("Couldn't open this photo", "Couldn't open the image file")):
        return (reason if reason.startswith("Couldn't open this photo") else
                "Couldn't open this photo. The file may be empty, damaged, or not copied over completely. Try it again."), "unreadable"
    if reason.startswith(("Traceback", "interrupted twice", "The tool crashed")):
        return ("The tool hit an error on this photo. Try again; if it comes back, press Send log (top bar or Edit tab) "
                "and send it."), "crashed"
    if reason.startswith("The tool hit an error"):
        return reason, "crashed"
    if "catalogue photo" in reason:
        return reason, "catalogue"
    return reason, "unsure"


class Api:
    """Exposed to the page's JS as `pywebview.api.<method>`. Paths coming
    back from the page are only ever looked up in the job database, never
    opened as given."""

    _bank_view_cache: tuple | None = None  # (key, report, proposals) of the photo bank, until something changes
    _bank_gen: int = 0  # counts the changes, so a summary worked out before a change is never kept after it

    def __init__(self):
        self.window = None  # set by main() once the window exists
        self._lock = threading.Lock()
        self._batch: threading.Thread | None = None
        self._stop = threading.Event()
        self._paused = False
        self._batch_started = 0.0
        self._selfcheck: dict = {}
        self._last_scan = {"new": 0, "already_finished": 0, "ignored": 0, "camera_raw": 0, "at": 0.0}
        self._update: dict | None = None
        self._thumbs: dict = {}
        self._touch: dict | None = None  # the photo open in Fix reflections
        self._eyes: dict | None = None  # the photo open for marking (Needs your eyes)
        self._finish_now = False  # "Finish them as they are": the batch holds no photo for a check
        self._bank_thread: threading.Thread | None = None  # the photo bank's scan / study / pack, one at a time
        self._bank_stop = threading.Event()
        self._bank_state = {"running": False, "phase": "", "done": 0, "total": 0, "error": ""}
        self._sku = {"running": False, "done": 0, "total": 0, "made": 0, "left_out": 0}  # Add SKU for all finished photos
        self._reload()
        threading.Thread(target=self._watch_loop, daemon=True).start()
        threading.Thread(target=self._check_update_quietly, daemon=True).start()
        threading.Thread(target=self._housekeeping, daemon=True).start()

    def _err(self, where: str, e: Exception | None = None, error: str = "", file: str | None = None) -> None:
        """A real failure that is handled in words for the page: also in the log (and a report zip), so Vivek sees it."""
        import traceback
        try:
            feedback_log.log_error(Path(self.folders["logs"]), where=where, error=repr(e) if e is not None else error,
                                   trace="".join(traceback.format_exc().splitlines(True)[-6:]) if e is not None else "", file=file)
        except Exception:  # noqa: BLE001 -- reporting is never a failure of its own
            pass

    def _housekeeping(self):
        """Once at start: kept copies of photos finished long ago are removed (the setting vault.keep_days)."""
        try:
            vault.prune(self._vault_dir(), self.db.jobs(("pending", "processing", "review", "done", "exception", "failed", "handled"), 10**7),
                        float(self.cfg.get("vault", {}).get("keep_days", 120)))
        except Exception as e:  # noqa: BLE001 -- tidying up never stops the app, but a permanent failure is reported
            self._err("vault clean-up", e)

    def _reload(self):
        self.cfg = load_config()
        self.folders = resolve_folders(self.cfg)
        self.db = _hidden(JobStateDB(Path(self.folders["job_state_db"])))

    def _running(self) -> bool:
        return self._batch is not None and self._batch.is_alive()

    # --- the queue ---
    def _scan(self) -> dict:
        r = scan_once(Path(self.folders["incoming_raw"]), self.db, self.cfg, self.folders)
        self._last_scan = {**r, "at": time.time()}
        return r

    def _hold(self) -> bool:
        """Whether a photo waits for Sanal's check of its black reflections before it is exported."""
        return bool(self.cfg["finish_review"]["enabled"]) and not self._finish_now

    def _start_batch(self, finish_now: bool = False) -> bool:
        with self._lock:
            if self._running() or not self.db.counts().get("pending"):
                return False
            self._finish_now = finish_now
            self._stop = threading.Event()
            self._batch_started = time.time()
            self._batch = threading.Thread(
                target=run_batch, daemon=True,
                args=(Path(self.folders["job_state_db"]), self.cfg, self.folders),
                kwargs={"stop": self._stop, "hold": self._hold})
            self._batch.start()
            return True

    def _watch_loop(self):
        """Pick up new raws by themselves while 'Start new photos
        automatically' is on (and Sanal hasn't pressed Pause)."""
        while True:
            try:
                if self.cfg["watch_folder"]:
                    self._scan()
                    if not self._paused:
                        self._start_batch()
            except Exception as e:  # noqa: BLE001 -- a missing/unplugged folder must not kill the loop; a new kind of failure is reported once
                if repr(e) != getattr(self, "_watch_err", None):
                    self._watch_err = repr(e)
                    self._err("watch folder", e)
            time.sleep(WATCH_EVERY_SEC)

    def start(self):
        self._paused = False
        self._scan()
        return {"started": self._start_batch(), **self.get_state()}

    def pause(self):
        self._paused = True
        self._stop.set()
        return self.get_state()

    def check_now(self):
        self._scan()
        return self.get_state()

    def get_state(self):
        counts = self.db.counts()
        running = self._running()
        left = counts.get("pending", 0) + counts.get("processing", 0)
        progress = None
        if running:
            done = self.db.finished_since(self._batch_started)
            elapsed = time.time() - self._batch_started
            progress = {"done": done, "total": done + left,
                        "eta_sec": round(left * elapsed / done) if done else None,
                        "current": [Path(j["path"]).name for j in self.db.jobs(("processing",), 8)]}
        return {
            "version": __version__, "counts": counts, "running": running,
            "pausing": running and self._stop.is_set(), "paused": self._paused,
            "progress": progress, "last_scan": self._last_scan,
            "folders": {k: self.folders[k] for k in CHOOSABLE_FOLDERS},
            "output_location": self.cfg["output_location"], "watch_folder": self.cfg["watch_folder"],
            "sku": self._sku, "finish_review": self.cfg["finish_review"]["enabled"],
            "update": self._update, "automation": self._automation(),
            "problems": self._problems(),
        }

    def _problems(self) -> dict:
        try:
            return feedback_log.unsent_errors(Path(self.folders["logs"]))
        except Exception:  # noqa: BLE001 -- the chip is information: never worth a failure of the state
            return {"n": 0, "latest": "", "zip": ""}

    def _automation(self) -> dict:
        """What the tool does with the black reflections now: its earned mode, and the bar it must clear (from the settings)."""
        from calibration import reflection_model
        rc = self.cfg["learning"]["reflections"]
        try:
            mode = reflection_model.current(Path(self.folders["logs"]), self.cfg)["mode"]
        except Exception:  # noqa: BLE001 -- the chip is information: never worth a failure
            mode = "suggest"
        return {"mode": mode, "wanted": rc["mode"], "auto_p": rc["auto_p"], "min_n": rc["gate_auto"]["min_n"], "precision": rc["gate_auto"]["precision"]}

    def list_jobs(self):
        """Up next (queue order), recently finished, and needs-your-eyes."""
        src = Path(self.folders["incoming_raw"])

        def view(j):
            p = Path(j["path"])
            reason, kind = _stopped_reason(j["reason"])
            folder = str(p.parent.relative_to(src)) if p.is_relative_to(src) else str(p.parent)
            result = json.loads(j["result_json"]) if j["result_json"] else {}
            exports = result.get("exports", [])
            return {"path": j["path"], "name": p.name, "folder": "" if folder == "." else folder,
                    "status": j["status"], "reason": reason, "kind": kind, "finished_at": j["finished_at"],
                    "finished_name": Path(exports[0]).name if exports else None,
                    "to_check": result.get("reflections_to_check", 0), "auto_removed": result.get("reflections_removed_auto", 0),
                    "align_conf": result.get("align_confidence"), "retouch_conf": result.get("retouch_confidence")}

        from calibration import learn

        def reviewed(j):
            r = learn.load(Path(self.folders["reviews"]), Path(j["path"]))
            return {**view(j), "review": r and r.get("verdict"), "marks": len((r or {}).get("regions") or []),
                    "mine": bool((r or {}).get("sanal"))}

        since = float(self.cfg.get("board", {}).get("since", 0))
        every = self.db.jobs(("done",), 10**6, newest_first=True)
        done, older = [j for j in every if (j["finished_at"] or 0) > since], [j for j in every if (j["finished_at"] or 0) <= since]
        return {
            "queue": [view(j) for j in self.db.jobs(("processing", "pending"), 200)],
            "waiting": [view(j) for j in self.db.jobs(("review",), 200)],  # retouched, waiting for the reflection check
            "recent": [reviewed(j) for j in done[:120]],  # the results board: what finished since the last Clear queue
            "history": len(older),
            "needs_eyes": [reviewed(j) for j in self.db.jobs(("exception", "failed"), 300, newest_first=True)],
        }

    def history(self, limit: int = 80):
        """The finished photos cleared from the board (Clear queue), newest first: the drawer on the Import tab."""
        since = float(self.cfg.get("board", {}).get("since", 0))
        older = [j for j in self.db.jobs(("done",), 10**6, newest_first=True) if (j["finished_at"] or 0) <= since]
        out = []
        for j in older[:max(1, min(int(limit), 300))]:
            p = Path(j["path"])
            exports = (json.loads(j["result_json"]) if j["result_json"] else {}).get("exports", [])
            out.append({"path": j["path"], "name": p.name, "finished_name": Path(exports[0]).name if exports else None, "finished_at": j["finished_at"]})
        return {"ok": True, "total": len(older), "items": out}

    def _vault_dir(self) -> Path | None:
        return Path(self.folders["vault"]) if self.folders.get("vault") else None

    def _original(self, path: str) -> Path | None:
        """The photo's original now: where it was, else the kept copy, else its copy in Needs your eyes."""
        return vault.find_original(self._vault_dir(), Path(path), self.folders.get("exceptions"),
                                   readable=lambda f: read_image(f) is not None)

    def _file(self, path: str, which: str) -> Path | None:
        """The photo's original ("raw") or its finished photo, wherever it is now (None if nowhere).
        The job is keyed by its raw path, however the file has moved since."""
        job = self.db.get(path)
        if job is None:
            return None
        if which == "raw":
            return self._original(path)
        exports = json.loads(job["result_json"])["exports"] if job["result_json"] else []
        return vault.find_result(self._vault_dir(), Path(path), Path(exports[0]) if exports else None)

    def thumb(self, path: str, which: str = "finished", size: int = 220):
        f = self._file(path, which)
        if f is None:
            return None
        key = (str(f), size, f.stat().st_mtime)
        if key not in self._thumbs:
            if len(self._thumbs) > 400:
                self._thumbs.clear()
            self._thumbs[key] = _data_url(f, size)
        return self._thumbs[key]

    def compare(self, path: str):
        job = self.db.get(path)
        result = json.loads(job["result_json"]) if job and job["result_json"] else {}
        before, after = self.thumb(path, "raw", 900), self.thumb(path, "finished", 900)
        return {"before": before, "after": after,
                "before_why": None if before else "The original isn't where it was and no copy was kept (it was made before this version kept copies).",
                "after_why": None if after else "The finished photo isn't where it was saved: it was moved, renamed or deleted.",
                "name": Path(path).name, "finished_name": self._finished_name(job, path),
                "fidelity": result.get("fidelity"), "to_check": result.get("reflections_to_check", 0)}

    def _finished_name(self, job, path: str) -> str:
        """The finished photo's own file name (never the kept copy's hash name)."""
        result = json.loads(job["result_json"]) if job and job["result_json"] else {}
        exports = result.get("exports") or []
        return Path(exports[0]).name if exports else (self._file(path, "finished") or Path("")).name

    def _where_it_was(self, path: str, which: str) -> tuple[Path | None, str]:
        """The file where Sanal would look for it (never the app's own kept copy, which is hidden away), or why not."""
        job = self.db.get(path)
        if job is None:
            return None, "That photo isn't in the list any more."
        if which == "raw":
            f = Path(path) if Path(path).is_file() else None
            if f is None and self.folders.get("exceptions") and (Path(self.folders["exceptions"]) / Path(path).name).is_file():
                f = Path(self.folders["exceptions"]) / Path(path).name
            return f, "" if f else "The original isn't where it was: it was moved, renamed or deleted."
        exports = json.loads(job["result_json"])["exports"] if job["result_json"] else []
        f = Path(exports[0]) if exports and Path(exports[0]).is_file() else None
        return f, "" if f else "The finished photo isn't where it was saved: it was moved, renamed or deleted."

    def open_photo(self, path: str, which: str = "finished"):
        f, why = self._where_it_was(path, which)
        if f is not None:
            _reveal(str(f))
        return {"ok": f is not None, "why": why}

    def show_in_finder(self, path: str, which: str = "finished"):
        f, why = self._where_it_was(path, which)
        if f is not None:
            _select_in_finder(str(f))
        return {"ok": f is not None, "why": why}

    def retry(self, path: str):
        from calibration import learn
        ok = self.db.retry(path)
        if ok:
            root = Path(self.folders["reviews"])
            if learn.has_feedback(root, Path(path), self.cfg):
                r = learn.load(root, Path(path)) or {}
                feedback_log._append(Path(self.folders["logs"]), {"type": "reedit", "ts": time.time(), "file": path,
                                                                  "tags": r.get("tags", []), "note": r.get("note", "")})
        if ok and not self._paused:
            self._start_batch()
        return {"ok": ok}

    def mark_handled(self, path: str):
        return {"ok": self.db.mark_handled(path)}

    # --- the original, when it has moved ---
    def relink_original(self, path: str):
        """Sanal points at where this photo's original is now (it was moved, renamed or edited before copies were kept)."""
        if self.db.get(path) is None:
            return {"ok": False, "why": "That photo isn't in the list any more."}
        types = "*.jpg;*.jpeg;*.png;*.webp;*.tif;*.tiff"
        if Path(path).suffix.lower() in CAMERA_RAW_EXTENSIONS or rawdevelop.enabled(self.cfg):  # a camera RAW's original is a RAW: it must be pickable
            types += "".join(";*" + e for e in sorted(CAMERA_RAW_EXTENSIONS))
        picked, why = self._dialog("OPEN", file_types=(f"Photos ({types})",))
        if why:
            return {"ok": False, "why": why}
        return self._relink(path, Path(picked[0])) if picked else {"ok": False, "why": None}

    def _relink(self, path: str, new: Path):
        """Checks the picked file is a readable photo, and the same shot as the finished one when there is one; keeps a copy."""
        from calibration import learn
        from image_engine import naming
        img = read_image(new)
        if img is None:
            return {"ok": False, "why": "Couldn't open that file. " + why_unreadable(new)}
        job = self.db.get(path) or {}
        fin = self._file(path, "finished") if job.get("status") == "done" else None
        ref = read_image(fin) if fin is not None else None
        if ref is None and job.get("status") == "review" and self._held_dir():  # waiting for its check: the retouched photo
            kept = held.load(self._held_dir(), Path(path))
            ref = kept[0] if kept else None
        if ref is not None:
            if not learn.same_photo(img, ref):
                return {"ok": False, "why": "That doesn't look like the same shot as this photo's finished version. Pick the original of this one."}
        else:  # nothing to compare the picture with: at least the SKU in the names must not disagree
            a, b = naming.label_sku(Path(path).name, self.cfg), naming.label_sku(new.name, self.cfg)
            if a and b and a != b:
                return {"ok": False, "why": f"That file's name says {b}, but this photo is {a}. Pick the original of this one."}
        if vault.keep_original(self._vault_dir(), Path(path), new) is None:
            return {"ok": False, "why": "Couldn't keep a copy of that photo (is the disk full?)."}
        self._thumbs.clear()
        return {"ok": True, "unchecked": ref is None}

    def vault_info(self):
        """What the app keeps of Sanal's originals and finished photos (for Settings)."""
        u = vault.usage(self._vault_dir())
        return {"files": u["files"], "mb": round(u["bytes"] / 1e6, 1), "keep": bool(self.cfg.get("vault", {}).get("keep", True)),
                "days": self.cfg.get("vault", {}).get("keep_days", 120), "path": str(self._vault_dir() or "")}

    def vault_set(self, keep: bool):
        save_local({"vault": {"keep": bool(keep)}})
        self._reload()
        return self.vault_info()

    def vault_clear(self):
        """Removes the kept copies, except those of photos still waiting for a check or stopped (their marks need them)."""
        live = self.db.jobs(("pending", "processing", "review", "exception", "failed"), 10**7)
        n = vault.clear(self._vault_dir(), vault.protected(j["path"] for j in live))
        return {**self.vault_info(), "removed": n}

    # --- the results board and the Settings tools (0.17.0) ---
    def clear_queue(self):
        """Clears the results board for the next batch. Only the board: no photo, kept copy, review or learning is touched
        (the finished photos stay in the history); photos that still need the user stay in Edit until handled."""
        left = self.db.counts()
        save_local({"board": {"since": time.time()}})
        self._reload()
        return {"ok": True, "needs": left.get("review", 0) + left.get("exception", 0) + left.get("failed", 0)}

    def storage_get(self):
        from app import maintenance
        return {"ok": True, **maintenance.storage_info(self.folders, self.db, CONFIG_LOCAL)}

    def work_clear(self):
        """Empties the work data (queue, kept copies, waiting and stopped copies, error log). Never what the tool has learned,
        never his own photo folders."""
        from app import maintenance
        if self._running():
            return {"ok": False, "why": "Editing is running. Pause it first, or wait until it is done."}
        r = maintenance.clear_work(self.folders, self.db, APP_SUPPORT)
        save_local({"board": {"since": 0}})
        self._reload()
        return {"ok": True, **r}

    def old_copies_scan(self):
        from app import maintenance
        return {"ok": True, "copies": maintenance.find_old_copies(__version__), "current": __version__}

    def old_copies_trash(self, paths: list):
        from app import maintenance
        return {"ok": True, **maintenance.trash_copies([str(p) for p in paths], __version__)}

    def system_check(self):
        from app import maintenance
        return {"ok": True, **maintenance.system_check(self.folders)}

    def self_check_start(self):
        """The built-in self-test (one synthetic product through the real engine in a throwaway folder), in the background."""
        import contextlib
        import io
        import threading
        if self._selfcheck.get("running"):
            return {"ok": True, **self._selfcheck}
        if self._running():
            return {"ok": False, "why": "Editing is running: run the self-check when it is done."}
        self._selfcheck = {"running": True, "pass": None, "line": "", "started": time.time()}

        def go():
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    code = selftest()
                ok = code == 0
            except SystemExit as e:
                ok = not e.code
            except Exception as e:  # noqa: BLE001
                ok = False
                buf.write(repr(e))
            last = [x for x in buf.getvalue().splitlines() if x.strip()]
            if not ok:
                self._err("self-check", error=(last[-1] if last else "failed")[:300] + " | " + buf.getvalue()[-800:])
            self._selfcheck = {"running": False, "pass": ok, "line": (last[-1] if last else "")[:300], "secs": round(time.time() - self._selfcheck["started"])}
        threading.Thread(target=go, daemon=True).start()
        return {"ok": True, **self._selfcheck}

    def self_check_state(self):
        return {"ok": True, **self._selfcheck}

    # --- one-click reflection fix ---
    _TOUCH_WHY = {
        "not_dark": "That spot isn't a black reflection. Click right inside the black shape, or drag a loop around it.",
        "too_big": "A tap can't tell where that dark area ends (it runs on, or joins other dark areas). Drag a loop around the black instead.",
        "too_small": "That loop is too small, or has no black inside it. Draw it a little wider around the black.",
        "opening": "That's an opening: the backdrop shows through. Left as it is.",
        "outside": "That's outside the product.",
        "no_metal": "There's no gold around that spot to rebuild it from.",
    }

    def touchup_open(self, path: str, _cfg: dict | None = None):
        """The photo for touch-up: a photo waiting for its check opens from what the worker kept
        (at once); otherwise it is re-rendered (the finished photo, before its label)."""
        import cv2
        from image_engine import align, naming, retouch, touchup
        job = self.db.get(path)
        if job is None or job["status"] not in ("done", "review"):
            return {"ok": False, "why": "This photo isn't finished yet."}
        cfg = _cfg or self.cfg  # `_cfg`: the same photo framed or floored differently (touchup_reframe): redone from the original
        try:
            kept = held.load(self._held_dir(), Path(path)) if _cfg is None and job["status"] == "review" and self._held_dir() else None
        except Exception:  # noqa: BLE001 -- a damaged kept copy: the photo is simply redone below
            kept = None
        if kept:
            canvas, product, size, found = kept
        else:
            raw = self._original(path)
            img = read_image(raw) if raw is not None else None
            if img is None:
                return {"ok": False, "can_relink": raw is None, "why": self._original_why(path, raw)}
            from pipeline.queue import outline_of
            a = align.align_and_crop(img, cfg, naming.label_sku(Path(path).name, self.cfg),
                                     hint=outline_of(Path(path), img, self.cfg, self.folders))  # on his outline if he drew one
            r = retouch.smooth_reflections(a.image, cfg, a.floor_y, a.body_height, subject=a.subject)
            canvas = r.image
            product, size = touchup.product_and_size(canvas, cfg, a.floor_y, a.body_height, subject=a.subject)
            found = touchup.find_reflections(canvas, product, size, self.cfg["touchup"], self.cfg["retouch"]["reflection_lift"])
        x, y, w, h = cv2.boundingRect(product)
        # Shown cropped square around the piece, so small reflections are easy to hit.
        H, W = product.shape
        if w < 20 or h < 20:  # no piece found on the canvas: show the whole photo rather than nothing
            x, y, w, h = 0, 0, W, H
        side = min(W, H, round(max(w, h) * 1.1))
        x0 = min(max(0, x + w // 2 - side // 2), W - side)
        y0 = min(max(0, y + h // 2 - side // 2), H - side)
        from calibration import reflection_model
        try:  # what the tool has learned from Sanal about patches like these; never a reason not to open the photo
            state = reflection_model.current(Path(self.folders["logs"]), self.cfg)
            for f, sc in zip(found, reflection_model.score(found, path, state, self.cfg)):
                f.update(sc)  # p, why, likely, pre
        except Exception as e:  # noqa: BLE001
            import traceback
            feedback_log.log_error(Path(self.folders["logs"]), where="reflection_model", error=repr(e),
                                   trace="".join(traceback.format_exc().splitlines(True)[-6:]))
            state = {"mode": "suggest"}
        self._touch = {"path": path, "stack": [canvas], "product": product, "crop": (x0, y0, side),
                       "size": size, "clicks": [], "found": found, "marks": [set(range(len(found)))], "batch": [],
                       "changed": [], "keeps": [None], "actions": [], "fixed": [set()], "undos": []}
        cands = self._touch_cands()
        return {"ok": True, "image": self._touch_view(), "fixes": 0, "marks": self._touch_marks(), "cands": cands, "keeps": [], "steps": 0,
                "pre": [c["id"] for c in cands if c.get("pre")], "mode": state["mode"],
                "held": job["status"] == "review", "name": Path(path).name,
                "left": self.db.counts().get("review", 0)}

    def touchup_give_up(self, path: str):
        """A photo waiting for its check that can't be opened (its kept copy and its original are both gone): it goes to
        Needs your eyes with the reason, so the check can go on to the next photo."""
        job = self.db.get(path)
        if job is None or job["status"] != "review":
            return {"ok": False}
        self.db.mark_exception(path, job["sku"], "Couldn't open it for the check. " + self._original_why(path, self._original(path)))
        if self._held_dir():
            held.forget(self._held_dir(), Path(path))
        return {"ok": True}

    def _held_dir(self) -> Path | None:
        return Path(self.folders["held"]) if self.folders.get("held") else None

    def _touch_view(self) -> str | None:
        x0, y0, side = self._touch["crop"]
        return _jpeg_url(self._touch["stack"][-1][y0:y0 + side, x0:x0 + side], 1000)

    def _touch_cands(self) -> list:
        """The outlined blacks not removed yet: an id, the outline(s) as shares of the view, and whether
        the tool found it (`auto`) or Sanal tapped it."""
        import cv2
        import numpy as np
        t = self._touch
        x0, y0, side = t["crop"]
        out = []
        for i in sorted(t["marks"][-1]):
            f = t["found"][i]
            m = f["mask"][y0:y0 + side, x0:x0 + side].astype(np.uint8)
            cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            polys = [[[round(float(px) / side, 4), round(float(py) / side, 4)]
                      for px, py in cv2.approxPolyDP(c, 1.5, True)[:, 0]] for c in cs if len(c) > 2]
            if polys:
                out.append({"id": i, "polys": polys, "auto": not f.get("manual"), "likely": bool(f.get("likely")),
                            "pre": bool(f.get("pre")), "why": f.get("why", "")})
        return out

    def _touch_marks(self) -> list:
        """Outlines of the likely reflections not fixed yet, as shares of the view."""
        return [p for c in self._touch_cands() for p in c["polys"]]

    def touchup_click(self, fx: float, fy: float):
        from image_engine import touchup
        t = self._touch
        if t is None:
            return {"ok": False, "why": "Open a photo first."}
        img = t["stack"][-1]
        x0, y0, side = t["crop"]
        x = min(img.shape[1] - 1, max(0, x0 + round(fx * side)))
        y = min(img.shape[0] - 1, max(0, y0 + round(fy * side)))
        lcfg, tcfg = self.cfg["retouch"]["reflection_lift"], self.cfg["touchup"]
        mask, why = touchup.select_reflection(img, t["product"], t["size"], x, y, tcfg, lcfg)
        hit = [i for i in t["marks"][-1] if mask is not None and (t["found"][i]["mask"] & mask).sum() > 0.3 * t["found"][i]["mask"].sum()]
        t["clicks"].append({"x": round(fx, 4), "y": round(fy, 4), "result": why or "fixed", "marked": bool(hit)})
        if mask is None:
            return {"ok": False, "why": self._TOUCH_WHY.get(why, why), "fixes": self._fixes(), "marks": self._touch_marks()}
        self._step(touchup.fill_reflection(img, mask, t["product"], t["size"], tcfg, lcfg, seed=len(t["stack"]),
                                           ignore=self._pending(set(hit))), t["marks"][-1] - set(hit), 1,
                   fixed=t["fixed"][-1] | set(hit))
        return self._touch_reply()

    def _pending(self, taking: set):
        """The outlined blacks still not removed, except those being taken now: while one is rebuilt,
        the others (dark too) must not pull its gold down."""
        t = self._touch
        left = [t["found"][i]["mask"] for i in t["marks"][-1] if i not in taking]
        if not left:
            return None
        out = left[0].copy()
        for m in left[1:]:
            out |= m
        return out

    def touchup_undo(self):
        t = self._touch
        if t is None or len(t["stack"]) < 2:
            return {"ok": False, "fixes": 0}
        t["stack"].pop()
        t["marks"].pop()
        t["changed"].pop()
        t["keeps"].pop()
        t["fixed"].pop()
        for i, old in (t["undos"].pop() or {}).items():  # outlines edited by that step go back as they were
            t["found"][i].update(old)
        t["clicks"] += [{"result": "undo"}] * (t["batch"].pop() if t["batch"] else 1)  # one per black taken back
        t["actions"].append({"tool": "undo"})
        return self._touch_reply()

    def touchup_probe(self, fx: float, fy: float):
        """Sanal taps a black the tool didn't outline: outline what a fix there would remove (nothing is changed)."""
        from image_engine import touchup
        t = self._touch
        if t is None:
            return {"ok": False, "why": "Open a photo first."}
        img = t["stack"][-1]
        x0, y0, side = t["crop"]
        x = min(img.shape[1] - 1, max(0, x0 + round(fx * side)))
        y = min(img.shape[0] - 1, max(0, y0 + round(fy * side)))
        mask, why = touchup.select_reflection(img, t["product"], t["size"], x, y, self.cfg["touchup"],
                                              self.cfg["retouch"]["reflection_lift"])
        return self._add_manual(mask, why, x, y)

    def touchup_outline(self, points: list):
        """Sanal drags a loop around a black the tool missed (and a tap could not get): outline the black inside it."""
        import cv2
        import numpy as np
        from image_engine import touchup
        t = self._touch
        if t is None:
            return {"ok": False, "why": "Open a photo first."}
        img = t["stack"][-1]
        x0, y0, side = t["crop"]
        pts = np.array([[x0 + min(1, max(0, float(px))) * side, y0 + min(1, max(0, float(py))) * side]
                        for px, py in points[:2000]], np.int32).reshape(-1, 1, 2)
        loop = np.zeros(img.shape[:2], np.uint8)
        if len(pts) >= 3:
            cv2.fillPoly(loop, [pts], 1)
        mask, why = touchup.select_in_outline(img, t["product"], t["size"], loop > 0, self.cfg["touchup"],
                                              self.cfg["retouch"]["reflection_lift"])
        x, y = (int(v) for v in pts.reshape(-1, 2).mean(axis=0)) if len(pts) else (0, 0)
        return self._add_manual(mask, why, x, y)

    def _features(self, mask) -> dict:
        """The measurements of a black Sanal pointed at, taken on the photo as it was before any fix
        (the tool's own outlines were measured that way): what the tool learns from his choices."""
        from image_engine import touchup
        t = self._touch
        if "scene" not in t:
            t["scene"] = touchup.scene_of(t["stack"][0], t["product"], self.cfg["retouch"]["reflection_lift"])
        return touchup.outline_features(mask, t["scene"], t["product"], t["size"])

    def _add_manual(self, mask, why: str, x: int, y: int, merge: bool = False):
        """A black Sanal pointed at (by a tap, a loop or paint): outlined and ready to pick, or why not.
        Painted strokes that touch one he already pointed at join it."""
        t = self._touch
        if mask is None:
            return {"ok": False, "why": self._TOUCH_WHY.get(why, why), "cands": self._touch_cands()}
        keep = t["keeps"][-1]
        if keep is not None and (mask & keep).sum() > 0.25 * mask.sum():
            return {"ok": False, "why": "That area is marked to leave alone. Undo the keep brush to pick it.", "cands": self._touch_cands()}
        for i in t["marks"][-1]:  # already outlined: that one
            f = t["found"][i]
            m = f["mask"]
            if (m & mask).sum() > 0.3 * min(m.sum(), mask.sum()):
                if merge and f.get("manual"):
                    f["mask"] = m | mask
                    f["features"] = self._features(f["mask"])
                return {"ok": True, "id": i, "cands": self._touch_cands()}
        t["found"].append({"mask": mask, "x": x, "y": y, "features": self._features(mask), "manual": True})
        t["marks"][-1] = t["marks"][-1] | {len(t["found"]) - 1}
        return {"ok": True, "id": len(t["found"]) - 1, "cands": self._touch_cands()}

    def touchup_paint(self, points: list, radius: float):
        """Sanal paints a black exactly (zoomed in, with a brush `radius` wide as a share of the view):
        the painted area, plus its soft edge, is outlined ready to pick. Nothing is judged by darkness: he decided."""
        import numpy as np
        t = self._touch
        if t is None:
            return {"ok": False, "why": "Open a photo first."}
        x0, y0, side = t["crop"]
        r = max(1, round(min(max(float(radius), 0.0005), 0.2) * side))
        pts = np.array([[x0 + min(1, max(0, float(px))) * side, y0 + min(1, max(0, float(py))) * side]
                        for px, py in points[:4000]], np.int32).reshape(-1, 2)
        return self._paint_pixels(pts, r)

    def _paint_pixels(self, pts, r: int):
        """A black painted exactly: a brush `r` pixels wide along `pts` (canvas pixels), outlined ready to pick."""
        import cv2
        import numpy as np
        from image_engine import touchup
        t = self._touch
        img = t["stack"][-1]
        paint = np.zeros(img.shape[:2], np.uint8)
        for k, (px, py) in enumerate(pts):
            cv2.circle(paint, (int(px), int(py)), r, 1, -1)
            if k:
                cv2.line(paint, (int(pts[k - 1][0]), int(pts[k - 1][1])), (int(px), int(py)), 1, 2 * r)
        mask, why = touchup.select_in_outline(img, t["product"], t["size"], paint > 0, self.cfg["touchup"],
                                              self.cfg["retouch"]["reflection_lift"], exact=True)
        x, y = (int(v) for v in pts.mean(axis=0)) if len(pts) else (0, 0)
        return self._add_manual(mask, why, x, y, merge=True)

    # --- hand tools (0.17.0): magic picker, grow / shrink, eraser, keep, heal, clone stamp, colour ---
    def _step(self, img, marks, blacks: int = 0, changed: bool = True, keep="same", fixed=None, undo=None):
        """One undoable step: the picture, which outlines are still open, how many blacks it took, whether the picture
        changed, the 'leave alone' area (carried over unless given), the outlines really repaired so far (what the learning
        log calls fixed: an outline merely dropped, kept or erased is not one) and `undo`: what to put back in the outlines
        (`found`) when this step is undone."""
        t = self._touch
        t["stack"].append(img)
        t["marks"].append(marks)
        t["batch"].append(blacks)
        t["changed"].append(changed)
        t["keeps"].append(t["keeps"][-1] if isinstance(keep, str) else keep)
        t["fixed"].append(t["fixed"][-1] if fixed is None else fixed)
        t["undos"].append(undo)

    def _inside(self):
        """The piece with its holes filled: a black reflection is part of the piece (cached for the session)."""
        from image_engine import touchup
        t = self._touch
        if "inside" not in t:
            t["inside"] = touchup.inside_silhouette(t["product"])
        return t["inside"]

    def _fixes(self) -> int:
        """Steps that changed the picture (a pick or a grow is not one)."""
        return sum(1 for c in self._touch["changed"] if c) + (1 if self._touch.get("nudge") else 0)

    def _touch_reply(self, image: bool = True, **extra):
        """What the page needs after a step: the picture (unless it did not change), how many steps changed it (`fixes`) and
        how many there are to undo (`steps`), and the outlines and 'leave alone' areas."""
        return {"ok": True, **({"image": self._touch_view()} if image else {}), "fixes": self._fixes(),
                "steps": len(self._touch["stack"]) - 1, "marks": self._touch_marks(),
                "cands": self._touch_cands(), "keeps": self._touch_keeps(), **extra}

    def _touch_keeps(self) -> list:
        """The 'leave alone' areas as outlines (shares of the view)."""
        import cv2
        import numpy as np
        t = self._touch
        keep = t["keeps"][-1]
        if keep is None:
            return []
        x0, y0, side = t["crop"]
        cs, _ = cv2.findContours(keep[y0:y0 + side, x0:x0 + side].astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        return [[[round(float(px) / side, 4), round(float(py) / side, 4)] for px, py in cv2.approxPolyDP(c, 1.5, True)[:, 0]]
                for c in cs if len(c) > 2]

    def _px(self, points, n: int = 4000):
        """Points given as shares of the view -> canvas pixels."""
        import numpy as np
        x0, y0, side = self._touch["crop"]
        return np.array([[x0 + min(1, max(0, float(px))) * side, y0 + min(1, max(0, float(py))) * side]
                         for px, py in points[:n]], np.int32).reshape(-1, 2)

    def _radius(self, radius) -> int:
        return max(1, round(min(max(float(radius), 0.0005), 0.2) * self._touch["crop"][2]))

    def _act(self, tool: str, pts=None, r=None, **extra):
        """Every hand action, for the learning log: the tool, where (shares of the view) and the brush size.
        `learn=False` marks what is never learned (colour)."""
        t = self._touch
        a = {"tool": tool, **extra}
        if pts is not None and len(pts):
            x0, y0, side = t["crop"]
            a["x"] = round(float((pts[:, 0].mean() - x0) / side), 4)
            a["y"] = round(float((pts[:, 1].mean() - y0) / side), 4)
        if r is not None:
            a["r"] = round(float(r) / t["crop"][2], 4)
        t["actions"].append(a)

    def touchup_similar(self, fx: float, fy: float, tol: float = 0.5):
        """Magic picker: he taps one black; the blacks on the piece that look like it are outlined and picked too."""
        import numpy as np
        from image_engine import edittools, touchup
        t = self._touch
        if t is None:
            return {"ok": False, "why": "Open a photo first."}
        img = t["stack"][-1]
        x, y = (int(v) for v in self._px([[fx, fy]])[0])
        lcfg, tcfg = self.cfg["retouch"]["reflection_lift"], self.cfg["touchup"]
        mask, why = touchup.select_reflection(img, t["product"], t["size"], x, y, tcfg, lcfg)
        before = set(t["marks"][-1])
        first = self._add_manual(mask, why, x, y)
        if not first.get("ok"):
            return first
        ids = [first["id"]]
        for f in edittools.similar(img, t["product"], t["size"], t["found"][first["id"]]["features"], tcfg, lcfg, tol):
            got = self._add_manual(f["mask"], "", f["x"], f["y"])
            if got.get("ok") and got["id"] not in ids:
                ids.append(got["id"])
        after = set(t["marks"][-1])
        t["marks"][-1] = before  # the outlines he asked for are one step of their own: Undo takes them back
        self._step(img, after, 0, False)
        self._act("magic", np.array([[x, y]]), None, tol=round(float(tol), 2), picked=len(ids))
        return self._touch_reply(image=False, ids=ids, similar=len(ids) - 1)

    def touchup_adjust(self, ids: list, op: str, steps: int = 1):
        """Grow or shrink the outlines he picked (the outline only: the picture is not touched)."""
        import numpy as np
        from image_engine import edittools
        t = self._touch
        if t is None:
            return {"ok": False, "why": "Open a photo first."}
        px = max(1, round(0.002 * t["size"])) * max(1, min(int(steps), 8)) * (1 if op == "grow" else -1)
        inside, keep = self._inside(), t["keeps"][-1]
        done, marks, undo = 0, set(t["marks"][-1]), {}
        for i in [i for i in dict.fromkeys(ids) if i in marks]:
            f = t["found"][i]
            m = edittools.resize_mask(f["mask"], px)
            m = None if m is None else m & inside
            if m is not None and keep is not None:
                m = m & ~keep
            undo[i] = {k: f[k] for k in ("mask", "x", "y")}
            if m is None or not m.any():
                marks.discard(i)
                continue
            ys, xs = np.nonzero(m)
            f.update(mask=m, x=int(xs.mean()), y=int(ys.mean()))  # still the tool's or his outline, only edited
            done += 1
        if undo:
            self._step(t["stack"][-1], marks, 0, False, undo=undo)
        self._act(op, None, None, n=done, px=px)
        return self._touch_reply(image=False)

    def touchup_erase(self, points: list, radius: float):
        """Eraser: what he paints is taken out of the outlines (an outline with nothing left goes)."""
        import numpy as np
        from image_engine import edittools
        t = self._touch
        if t is None:
            return {"ok": False, "why": "Open a photo first."}
        pts, r = self._px(points), self._radius(radius)
        stroke = edittools.stroke_mask(t["product"].shape, pts, r)
        hit, marks, undo = 0, set(t["marks"][-1]), {}
        for i in list(marks):
            f = t["found"][i]
            cut = f["mask"] & ~stroke
            if (cut == f["mask"]).all():
                continue
            hit += 1
            undo[i] = {k: f[k] for k in ("mask", "x", "y")}
            if cut.sum() < 8:
                marks.discard(i)
                continue
            ys, xs = np.nonzero(cut)
            f.update(mask=cut, x=int(xs.mean()), y=int(ys.mean()))
        if undo:
            self._step(t["stack"][-1], marks, 0, False, undo=undo)
        self._act("eraser", pts, r, hit=hit)
        return self._touch_reply(image=False)

    def touchup_keep(self, points: list, radius: float):
        """Keep brush: an area to leave alone. Outlines mostly inside it are dropped and nothing can be picked there."""
        from image_engine import edittools
        t = self._touch
        if t is None:
            return {"ok": False, "why": "Open a photo first."}
        pts, r = self._px(points), self._radius(radius)
        stroke = edittools.stroke_mask(t["product"].shape, pts, r)
        marks = set(t["marks"][-1])
        dropped = [i for i in marks if (t["found"][i]["mask"] & stroke).sum() > 0.25 * t["found"][i]["mask"].sum()]
        keep = stroke if t["keeps"][-1] is None else (t["keeps"][-1] | stroke)
        self._step(t["stack"][-1], marks - set(dropped), 0, False, keep)
        self._act("keep", pts, r, dropped=len(dropped))
        return self._touch_reply(image=False, dropped=len(dropped))

    def _brush_edit(self, tool: str, points: list, radius: float, make, repairs: bool = False, **extra):
        """The picture-changing brushes: `make(stroke_mask, weights, r)` gives the new picture. Only on the piece, never in a
        'leave alone' area; outlines mostly covered by it count as repaired."""
        import numpy as np
        from image_engine import edittools
        t = self._touch
        if t is None:
            return {"ok": False, "why": "Open a photo first."}
        pts, r = self._px(points), self._radius(radius)
        if not len(pts):
            return {"ok": False, "why": "Paint on the photo."}
        on = self._inside()
        if t["keeps"][-1] is not None:
            on = on & ~t["keeps"][-1]
        stroke = edittools.stroke_mask(t["product"].shape, pts, r) & on
        if not stroke.any():
            return {"ok": False, "why": "That's outside the piece, or in an area you marked to leave alone.", "cands": self._touch_cands()}
        weights = edittools.soft(stroke, r) * on
        prev = t["stack"][-1]
        try:
            out = make(stroke, weights, r)
        except Exception as e:  # noqa: BLE001 -- e.g. nothing left to rebuild it from: said in words, nothing is changed, and logged
            self._err("touch-up " + tool, e, file=t["path"])
            return {"ok": False, "why": "That area could not be rebuilt. Paint a smaller area, closer to the gold.", "cands": self._touch_cands()}
        if isinstance(out, dict):  # the tool said why not
            return out
        out = np.where(on[..., None], out, prev)  # nothing outside the piece or inside a keep area is touched, whatever the blend did
        marks, fixed = set(t["marks"][-1]), t["fixed"][-1]
        if repairs:  # only a rebuild repairs an outline; clone and colour leave the black as it is
            gone = {i for i in marks if (t["found"][i]["mask"] & (weights > 0.5)).sum() >= 0.5 * t["found"][i]["mask"].sum()}
            marks, fixed = marks - gone, fixed | gone
        self._step(out, marks, 0, True, fixed=fixed)
        self._act(tool, pts, r, **extra)
        return self._touch_reply()

    def touchup_heal(self, points: list, radius: float):
        """Heal brush: whatever he paints on the piece is rebuilt from the gold around it (no judging of darkness: he decided)."""
        from image_engine import touchup
        t = self._touch
        lcfg, tcfg = self.cfg["retouch"]["reflection_lift"], self.cfg["touchup"]
        return self._brush_edit("heal", points, radius, lambda stroke, w, r: touchup.fill_reflection(
            t["stack"][-1], stroke, t["product"], t["size"], tcfg, lcfg, seed=len(t["stack"]), ignore=self._pending(set())),
            repairs=True)

    def touchup_soften(self, points: list, radius: float, strength: float = 0.5):
        """Soften brush: lightens a black part-way toward the gold instead of removing it (strength 1 = Heal)."""
        from image_engine import edittools, touchup
        t = self._touch
        s = min(1.0, max(0.05, float(strength)))
        lcfg, tcfg = self.cfg["retouch"]["reflection_lift"], self.cfg["touchup"]

        def make(stroke, w, r):
            prev = t["stack"][-1]
            healed = touchup.fill_reflection(prev, stroke, t["product"], t["size"], tcfg, lcfg, seed=len(t["stack"]),
                                             ignore=self._pending(set()))
            return edittools.soften(prev, healed, w, s)
        return self._brush_edit("soften", points, radius, make, strength=round(s, 2), learn=False)

    def touchup_blend(self, points: list, radius: float, strength: float = 0.7):
        """Blend brush: evens out the area under the brush with the piece around it."""
        from image_engine import edittools
        t = self._touch
        if t is None:
            return {"ok": False, "why": "Open a photo first."}
        s = min(1.0, max(0.05, float(strength)))
        on = self._inside() if t["keeps"][-1] is None else self._inside() & ~t["keeps"][-1]
        return self._brush_edit("blend", points, radius,
                                lambda stroke, w, r: edittools.blend(t["stack"][-1], w, on, s, max(2.0, r * 0.4)),
                                strength=round(s, 2), learn=False)

    def touchup_smudge(self, points: list, radius: float, strength: float = 0.6):
        """Smudge brush: drags the picture along the stroke."""
        from image_engine import edittools
        t = self._touch
        if t is None:
            return {"ok": False, "why": "Open a photo first."}
        s = min(1.0, max(0.05, float(strength)))
        pts = self._px(points)
        if len(pts) < 2:
            return {"ok": False, "why": "Drag along the photo to smudge."}
        return self._brush_edit("smudge", points, radius, lambda stroke, w, r: edittools.smudge(t["stack"][-1], pts, r, s),
                                strength=round(s, 2), learn=False)

    def touchup_reframe(self, dy: float = 0.0, scale: float = 0.0, floor: float = 1.0):
        """Frame and floor nudges: the photo is redone from its original with the piece moved up or down (`dy`, a share of the
        height), made bigger or smaller (`scale`, a share of its size) and the floor reflection stronger or weaker (`floor`,
        1 = as the tool does it). Only before other fixes (they would be lost); the original must still be there."""
        import copy
        from image_engine import align, naming
        t = self._touch
        if t is None:
            return {"ok": False, "why": "Open a photo first."}
        if self._fixes() - (1 if t.get("nudge") else 0) > 0:
            return {"ok": False, "why": "Frame the photo first, before the fixes: it is rebuilt from the original, so they would be lost. "
                                        "Undo them, or save, then reopen."}
        dy, scale, floor = (min(hi, max(lo, float(v))) for v, lo, hi in ((dy, -0.12, 0.12), (scale, -0.25, 0.25), (floor, 0.0, 1.5)))
        path, actions = t["path"], list(t["actions"])
        cfg2 = copy.deepcopy(self.cfg)
        kind = align.kind_of(cfg2, naming.label_sku(Path(path).name, self.cfg))
        acfg = cfg2["alignment"]["by_kind"][kind] if kind else cfg2["alignment"]
        acfg["target_fill_ratio"] = acfg["target_fill_ratio"] * (1 + scale)
        acfg["body_centre_y"] = acfg["body_centre_y"] + dy
        cfg2["retouch"]["reflection_fade"]["strength"] = cfg2["retouch"]["reflection_fade"]["strength"] * floor
        try:
            opened = self.touchup_open(path, _cfg=cfg2)
        except Exception as e:  # noqa: BLE001 -- a stop in the middle leaves the photo as it was
            self._err("touch-up frame and floor", e, file=path)
            return {"ok": False, "why": "Couldn't frame it that way. Try a smaller change."}
        if not opened.get("ok"):
            return opened
        t = self._touch
        t["actions"] = actions
        if abs(dy) > 1e-6 or abs(scale) > 1e-6 or abs(floor - 1.0) > 1e-6:
            t["nudge"] = {"dy": round(dy, 3), "scale": round(scale, 3), "floor": round(floor, 3)}
            t["actions"].append({"tool": "frame", **t["nudge"], "kind": kind, "learn": False})
        else:
            t["actions"].append({"tool": "frame", "dy": 0, "scale": 0, "floor": 1.0, "kind": kind, "reset": True, "learn": False})
        return self._touch_reply()

    def _measure_final(self):
        """For the learning log: how the finished photo is framed (fill, centre, floor brightness), measured the way the
        tool frames, next to what he did by hand. Recorded only; nothing automatic reads it."""
        from calibration import learn
        t = self._touch
        try:
            d = learn.framing_detail(t["stack"][-1], self.cfg)
        except Exception as e:  # noqa: BLE001
            d = None
            self._err("measure final framing", e, file=t["path"])
        t["actions"].append({"tool": "final", **(d or {"none": True}), "nudged": bool(t.get("nudge")), "learn": False})

    def touchup_clone(self, src: list, points: list, radius: float):
        """Clone stamp: paints with the picture from `src` (a point he picked, as shares of the view), moved along with the brush."""
        t = self._touch
        if t is None:
            return {"ok": False, "why": "Open a photo first."}
        from image_engine import edittools
        sx, sy = (float(v) for v in self._px([src])[0])
        first = self._px(points[:1])
        if not len(first):
            return {"ok": False, "why": "Paint on the photo."}
        dx, dy = sx - float(first[0][0]), sy - float(first[0][1])
        if abs(dx) + abs(dy) < 3:
            return {"ok": False, "why": "Pick a source a little away from where you paint."}
        side = t["crop"][2]
        return self._brush_edit("clone", points, radius, lambda stroke, w, r: edittools.clone(t["stack"][-1], w, dx, dy),
                                dx=round(dx / side, 4), dy=round(dy / side, 4))

    def touchup_colour(self, points: list, radius: float, hue: float = 0.0, sat: float = 0.0, light: float = 0.0):
        """Colour tool (manual only: never learned into the automatic colour): turns the hue, the colourfulness and the lightness
        under the brush. The tool keeps gold exactly as shot unless he paints this."""
        from image_engine import edittools
        t = self._touch
        hue, sat, light = (max(-lim, min(lim, float(v))) for v, lim in ((hue, 45), (sat, 80), (light, 30)))
        if not (hue or sat or light):
            return {"ok": False, "why": "Move a slider first: hue, colourfulness or lightness."}
        return self._brush_edit("colour", points, radius, lambda stroke, w, r: edittools.recolour(t["stack"][-1], w, hue, sat, light),
                                learn=False, hue=hue, sat=sat, light=light)

    _MARKED_MAX = 40  # strokes acted on when a finished photo's marks are turned into outlines

    def touchup_open_marked(self, path: str):
        """Fix reflections, opened with the blacks Sanal painted as "A black reflection" on the finished photo (in the marking
        window) already outlined and picked, so his feedback is acted on at once: he checks them and presses Remove."""
        import numpy as np
        from calibration import learn
        opened = self.touchup_open(path)
        if not opened.get("ok"):
            return opened
        r = learn.load(Path(self.folders["reviews"]), Path(path)) or {}
        strokes = [g for g in r.get("regions", []) if g["label"] == "reflection"] if r.get("regions_on", "raw") == "finished" else []
        skipped = max(0, len(strokes) - self._MARKED_MAX)  # each stroke costs ~0.3 s (a full-canvas distance transform): a bounded wait
        strokes = strokes[:self._MARKED_MAX]
        t = self._touch
        canvas_h, canvas_w = t["product"].shape
        fw, fh = self.cfg["export_sizes"]["shopify"]["size"]  # the finished photo he marked is the Shopify size, fitted
        s = min(fw / canvas_w, fh / canvas_h)
        ox, oy = (fw - int(canvas_w * s)) / 2, (fh - int(canvas_h * s)) / 2
        ids, missed = [], 0
        for g in strokes:
            pts = np.array([[(min(1, max(0, x)) * fw - ox) / s, (min(1, max(0, y)) * fh - oy) / s] for x, y in g["pts"][:4000]])
            pts = np.clip(pts, [0, 0], [canvas_w - 1, canvas_h - 1]).astype(np.int32).reshape(-1, 2)
            got = self._paint_pixels(pts, max(1, round(float(g["r"]) * fw / s))) if len(pts) else {"ok": False}
            if got.get("ok"):
                ids.append(got["id"])
            else:
                missed += 1
        ids = list(dict.fromkeys(ids))
        cands = self._touch_cands()
        pre = list(dict.fromkeys([*(opened.get("pre") or []), *ids]))  # what the tool learned to pick, as well as what he marked
        return {**opened, "marks": self._touch_marks(), "cands": cands, "pre": pre,
                "from_marks": {"asked": len(strokes) + skipped, "found": len(ids), "missed": missed, "skipped": skipped}}

    def touchup_region(self, x0: float, y0: float, x1: float, y1: float, px: int = 1600):
        """A closer look: the part of the view between these shares, at full detail (the view itself is
        a 1000-pixel picture; zoomed in, the page asks for the part on screen)."""
        t = self._touch
        if t is None:
            return {"ok": False}
        cx, cy, side = t["crop"]
        return _crop_view(t["stack"][-1][cy:cy + side, cx:cx + side], x0, y0, x1, y1, px)

    def touchup_remove(self, ids: list):
        """Removes the outlined blacks Sanal picked (each rebuilt in the piece's own gold), as one step for Undo."""
        from image_engine import touchup
        t = self._touch
        if t is None:
            return {"ok": False, "why": "Open a photo first."}
        ids = [i for i in dict.fromkeys(ids) if i in t["marks"][-1]]
        if not ids:
            return {"ok": False, "why": "Nothing picked.", "cands": self._touch_cands()}
        lcfg, tcfg = self.cfg["retouch"]["reflection_lift"], self.cfg["touchup"]
        x0, y0, side = t["crop"]
        img = t["stack"][-1]
        for k, i in enumerate(ids):
            f = t["found"][i]
            mask = f["mask"] if t["keeps"][-1] is None else f["mask"] & ~t["keeps"][-1]  # never into an area to leave alone
            if not mask.any():
                continue
            img = touchup.fill_reflection(img, mask, t["product"], t["size"], tcfg, lcfg, seed=len(t["stack"]) + k,
                                          ignore=self._pending(set(ids[:k + 1])))
            t["clicks"].append({"x": round((f["x"] - x0) / side, 4), "y": round((f["y"] - y0) / side, 4),
                                "result": "fixed", "marked": not f.get("manual")})
        self._step(img, t["marks"][-1] - set(ids), len(ids), fixed=t["fixed"][-1] | set(ids))
        self._act("remove", None, None, n=len(ids))
        return self._touch_reply(removed=sum(t["batch"]))

    def touchup_save(self):
        """Rewrites every size of the finished photo with the fixes."""
        t = self._touch
        if t is None or not self._fixes():
            return {"ok": False, "why": "Nothing fixed yet."}
        if gone := folder_gone(Path(t["path"]), self.cfg, self.folders):
            return {"ok": False, "why": gone}
        written = save_finished(t["stack"][-1], Path(t["path"]), self.cfg, self.folders)
        self.db.update_result(t["path"], exports=[str(p) for p in written])  # where they are now, for the photo's view
        self._measure_final()
        self._log_touch()
        self._thumbs.clear()
        t["logged"] = True
        edits = self._fixes()
        self.touchup_close()
        return {"ok": True, "fixes": sum(t["batch"]), "edits": edits, "where": str(written[0].parent) if written else ""}

    def _log_touch(self, saved: bool = True):
        """What the tool outlined and what Sanal did with it, for the learning tab."""
        t = self._touch
        x0, y0, side = t["crop"]
        marks = [{"x": round((f["x"] - x0) / side, 4), "y": round((f["y"] - y0) / side, 4),
                  "fixed": i in t["fixed"][-1], "manual": bool(f.get("manual")), "p": f.get("p"),
                  "pre": bool(f.get("pre")), **f["features"]} for i, f in enumerate(t["found"])]
        feedback_log.log_touchup(Path(self.folders["logs"]), file_path=t["path"], clicks=t["clicks"], marks=marks, saved=saved,
                                 actions=t["actions"])

    def touchup_finish(self):
        """The photo waiting for its check is finished: every size is written with what Sanal removed (nothing is fine)."""
        t = self._touch
        if t is None:
            return {"ok": False, "why": "Open a photo first."}
        job = self.db.get(t["path"])
        if job is None or job["status"] != "review":
            return self.touchup_save()
        if gone := folder_gone(Path(t["path"]), self.cfg, self.folders):
            return {"ok": False, "why": gone}
        written = save_finished(t["stack"][-1], Path(t["path"]), self.cfg, self.folders)
        self._measure_final()
        self._log_touch()
        removed = sum(t["batch"])
        result = json.loads(job["result_json"] or "{}")
        result.update(status="done", exports=[str(p) for p in written], reflections_to_check=0,
                      reflections_removed=removed)
        self.db.mark_done(t["path"], job["sku"], json.dumps(result))
        if self._held_dir():
            held.forget(self._held_dir(), Path(t["path"]))
        self._thumbs.clear()
        self._touch = None
        return {"ok": True, "removed": removed, "left": self.db.counts().get("review", 0)}

    def finish_waiting(self):
        """Finish every photo waiting for its check just as retouched (no black removed)."""
        n = self.db.requeue_review()
        if self._held_dir():
            held.clear(self._held_dir())
        if self._running():
            self._finish_now = True
        else:
            self._start_batch(finish_now=True)
        return {"ok": True, "n": n, **self.get_state()}

    def touchup_close(self):
        """Closing the fix view counts as checked: the photo's flag goes. Closed
        without saving, its outlines were looked at and left: logged as such."""
        t = self._touch
        job = self.db.get(t["path"]) if t is not None else None
        if job is not None and job["status"] == "review":  # not decided yet: it stays waiting; only what he did by hand is logged
            if t["actions"]:
                feedback_log.log_touchup(Path(self.folders["logs"]), file_path=t["path"], clicks=[], marks=[], saved=False,
                                         actions=t["actions"])
            self._touch = None
            return {"ok": True}
        if t is not None:
            self.db.update_result(t["path"], reflections_to_check=0)
            if not t.get("logged") and (any(not f.get("manual") for f in t["found"]) or t["actions"]):
                x0, y0, side = t["crop"]
                marks = [{"x": round((f["x"] - x0) / side, 4), "y": round((f["y"] - y0) / side, 4), "fixed": False,
                          **f["features"]} for f in t["found"] if not f.get("manual")]
                feedback_log.log_touchup(Path(self.folders["logs"]), file_path=t["path"], clicks=t["clicks"],
                                         marks=marks, saved=False, actions=t["actions"])
        self._touch = None
        return {"ok": True}

    # --- reviews and learning ---
    def _original_why(self, path: str, found: Path | None) -> str:
        """Why the original of this photo can't be used, and what to do (the kept copy is looked for first)."""
        name = Path(path).name
        if found is None:
            return (f"The original ({name}) isn't where it was, and no copy of it was kept (it was edited before this version "
                    "kept copies). Press Find the original and pick the file, or put it back where it was.")
        return why_unreadable(found)

    def _review_pair(self, path: str) -> tuple[Path, Path | None] | None:
        """(the photo's key, the tool's finished photo if it can still be found) for a photo that is finished, or one
        the tool stopped on. The key is always the original's path, wherever the file is now: reviews are filed under it."""
        job = self.db.get(path)
        if job is None:
            return None
        if job["status"] == "done":
            return self._finished_pair(path)
        if job["status"] in ("exception", "failed"):
            return Path(path), None
        return None

    def _finished_pair(self, path: str) -> tuple[Path, Path | None] | None:
        job = self.db.get(path)
        if job is None or job["status"] != "done":
            return None
        return Path(path), self._file(path, "finished")

    def _version_thumb(self, path: str) -> str | None:
        from calibration import learn
        f = next(learn.review_dir(Path(self.folders["reviews"]), Path(path)).glob("sanal.*"), None)
        return _data_url(f, 900) if f else None

    # --- pointing at parts of a photo: Needs your eyes (the raw) or a finished photo (the result) ---
    def eyes_open(self, path: str, which: str = "raw"):
        """The photo to paint marks on, padded to a square so the window's zoom and brush work as on the reflections.
        A finished photo that has been moved away is marked on its original instead (and the page is told)."""
        import cv2
        from calibration import learn
        job = self.db.get(path)
        if job is None:
            return {"ok": False, "why": "That photo isn't in the list any more."}
        which = "finished" if which == "finished" and job["status"] == "done" else "raw"
        f, switched = self._file(path, which), ""
        img = read_image(f) if f is not None else None
        if img is None and which == "finished":
            which, switched = "raw", "The finished photo isn't where it was saved, so you are marking the original."
            f = self._file(path, "raw")
            img = read_image(f) if f is not None else None
        if img is None:
            return {"ok": False, "can_relink": f is None, "why": self._original_why(path, f)}
        if max(img.shape[:2]) > 3200:
            k = 3200 / max(img.shape[:2])
            img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
        h, w = img.shape[:2]
        side = max(h, w)
        top, left = (side - h) // 2, (side - w) // 2
        sq = cv2.copyMakeBorder(img, top, side - h - top, left, side - w - left, cv2.BORDER_CONSTANT, value=(30, 30, 30))
        box = [left / side, top / side, (left + w) / side, (top + h) / side]
        self._eyes = {"path": path, "which": which, "sq": sq, "box": box, "wh": (w, h)}
        r = learn.load(Path(self.folders["reviews"]), Path(path)) or {}
        k = w / side  # a mark is stored as shares of the photo; the window works in shares of the square
        strokes = [{"label": g["label"], "r": g["r"] * k, "pts": [[box[0] + x * k, box[1] + y * h / side] for x, y in g["pts"]]}
                   for g in (r.get("regions", []) if r.get("regions_on", "raw") == which else r.get("piece_regions", []) if which == "raw" else [])]
        return {"ok": True, "image": _jpeg_url(sq, 1000), "box": box, "which": which, "name": Path(path).name,
                "reason": _stopped_reason(job["reason"])[0] if job["status"] != "done" else None, "switched": switched,
                "strokes": strokes, "tags": learn.TAGS, "labels": learn.REGION_LABELS, "nudge_tags": {k: list(v) for k, v in learn._STEPS.items()},
                "tags_on": r.get("tags", []), "note": r.get("note", ""),
                "version": self._version_thumb(path) if r.get("sanal") else None}

    def eyes_region(self, x0: float, y0: float, x1: float, y1: float, px: int = 1600):
        e = getattr(self, "_eyes", None)
        if not e:
            return {"ok": False}
        return _crop_view(e["sq"], x0, y0, x1, y1, px)

    def eyes_save(self, strokes: list, tags: list | None = None, note: str = ""):
        """Saves the marks, what is wrong and the note with this photo's review (kept for the next update to learn from)."""
        from calibration import learn
        e = getattr(self, "_eyes", None)
        if not e:
            return {"ok": False, "why": "Open a photo first."}
        pair = self._review_pair(e["path"])
        if pair is None:
            return {"ok": False, "why": "This photo isn't in the list any more."}
        bx0, by0, bx1, by1 = e["box"]
        sw, sh = bx1 - bx0, by1 - by0
        regions, dropped = [], 0
        for g in strokes or []:
            try:
                regions.append({"label": g["label"], "r": float(g["r"]) / sw,
                                "pts": [[(float(x) - bx0) / sw, (float(y) - by0) / sh] for x, y in g["pts"]]})
            except (KeyError, TypeError, ValueError):
                dropped += 1
                continue
        if dropped:
            self._err("tell the tool: marks dropped", error=f"{dropped} of {len(strokes or [])} marks could not be read", file=e["path"])
        job = self.db.get(e["path"])
        try:
            r = learn.save_feedback(Path(self.folders["reviews"]), *pair, self.cfg, tags=tags or [], note=note or "",
                                    regions=regions, on=e["which"], reason=_stopped_reason((job or {}).get("reason"))[0] or "",
                                    app_version=__version__, source=self._original(e["path"]))
        except ValueError as err:
            feedback_log.log_error(Path(self.folders["logs"]), where="tell the tool: save", error=repr(err), file=e["path"])
            return {"ok": False, "why": str(err)}
        self._logged(e["path"], r)
        from collections import Counter
        root = Path(self.folders["reviews"])
        _, said = learn.photo_cfg(root, Path(e["path"]), self.cfg)
        return {"ok": True, "marks": dict(Counter(g["label"] for g in r["regions"])), "piece": any(g["label"] == "piece" for g in r["regions"]),
                "reedit": learn.has_feedback(root, Path(e["path"]), self.cfg), "will_use": said}

    def review_get(self, path: str):
        from calibration import learn
        r = learn.load(Path(self.folders["reviews"]), Path(path))
        return {"tags": learn.TAGS, "review": r, "version": self._version_thumb(path) if r and r.get("sanal") else None}

    def _logged(self, path: str, r: dict) -> dict:
        feedback_log.log_review(Path(self.folders["logs"]), file_path=path, verdict=r["verdict"], tags=r["tags"],
                                note=r["note"], version=bool(r.get("sanal")))
        return r

    def review_save(self, path: str, verdict: str, tags: list | None = None, note: str = ""):
        from calibration import learn
        pair = self._finished_pair(path)
        if pair is None:
            return {"ok": False, "why": "This photo isn't finished yet."}
        try:
            r = learn.save_review(Path(self.folders["reviews"]), *pair, self.cfg, verdict=verdict, tags=tags or [],
                                  note=note or "", app_version=__version__, source=self._original(path))
        except ValueError as e:
            self._err("review: save", e, file=path)
            return {"ok": False, "why": str(e)}
        return {"ok": True, "review": self._logged(path, r)}

    def review_add_version(self, path: str):
        """Sanal picks his own retouch of this photo."""
        if self.window is None:
            return {"ok": False, "why": None}
        import webview
        picked = self.window.create_file_dialog(
            webview.FileDialog.OPEN, file_types=("Photos (*.webp;*.jpg;*.jpeg;*.png;*.tif;*.tiff)",))
        return self._attach_version(path, Path(picked[0])) if picked else {"ok": False, "why": None}

    def _attach_version(self, path: str, version: Path):
        from calibration import learn
        pair = self._review_pair(path)
        if pair is None:
            return {"ok": False, "why": "This photo isn't finished yet, and the tool hasn't stopped on it."}
        lib = tuple(Path(self.folders[k]) for k in ("library_raw", "library_final") if self.folders.get(k))
        try:
            r = learn.attach_version(Path(self.folders["reviews"]), *pair, version, self.cfg, __version__,
                                     library=lib if len(lib) == 2 else None, source=self._original(path))
        except ValueError as e:
            # a refused version (a different shot) is an expected answer, not a fault: not logged
            return {"ok": False, "why": str(e)}
        return {"ok": True, "review": self._logged(path, r), "version": self._version_thumb(path)}

    def _history(self) -> tuple[list, Path]:
        f = Path(self.folders["logs"]) / "learning_history.jsonl"
        rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()] if f.exists() else []
        return rows, f

    def _last_applied(self, rows: list) -> dict | None:
        undone = {r["of"] for r in rows if r["type"] == "undo"}
        return next((r for r in reversed(rows) if r["type"] == "apply" and r["ts"] not in undone), None)

    def _touchups(self) -> list[dict]:
        return [e for e in feedback_log.read_recent(Path(self.folders["logs"]), 5000) if e.get("type") == "touchup"]

    def learning_summary(self):
        from calibration import learn
        s = learn.summary(learn.all_reviews(Path(self.folders["reviews"])), self.cfg, self._touchups())
        rows, _ = self._history()
        undone = {r["of"] for r in rows if r["type"] == "undo"}
        s["changes"] = [{"what": r["what"], "ts": r["ts"], "undone": r["ts"] in undone}
                        for r in reversed(rows) if r["type"] == "apply"][:10]
        s["can_undo"] = self._last_applied(rows) is not None
        s["proposals"] = s["proposals"] + self._bank_view()[1]
        return s

    def learning_apply(self, proposal_id: str):
        """Uses one proposed change (settings.local.json, on this Mac)."""
        from calibration import learn
        props = self.learning_summary()["proposals"]
        p = next((p for p in props if p["id"] == proposal_id), None)
        if p is None:
            return {"ok": False, "why": "That change isn't suggested any more."}
        had, old = _local_swap(p["path"], p["value"])
        rows, f = self._history()
        f.parent.mkdir(parents=True, exist_ok=True)
        with f.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "apply", "ts": time.time(), "id": p["id"], "what": p["what"], "path": p["path"],
                                 "value": p["value"], "had": had, "before": old}) + "\n")
        self.cfg = load_config()
        self._bank_invalidate()
        return {"ok": True, "summary": self.learning_summary()}

    def learning_undo(self):
        rows, f = self._history()
        last = self._last_applied(rows)
        if last is None:
            return {"ok": False, "why": "Nothing to undo."}
        _local_swap(last["path"], last["before"], delete=not last["had"])
        with f.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "undo", "ts": time.time(), "of": last["ts"]}) + "\n")
        self.cfg = load_config()
        self._bank_invalidate()
        return {"ok": True, "undone": last["what"], "summary": self.learning_summary()}

    def share_reviews(self):
        """Every review with its photos, the learning history and this Mac's
        settings, in one zip for the next update to learn from."""
        from calibration import learn
        logs = Path(self.folders["logs"])
        dest = logs / "reviews_bundle.zip"
        learn.share_bundle(Path(self.folders["reviews"]),
                           [CONFIG_LOCAL, logs / "learning_history.jsonl", logs / "feedback_log.jsonl"], dest)
        _select_in_finder(str(dest))
        return {"path": str(dest), "mb": round(dest.stat().st_size / 1e6, 1)}

    # --- the photo bank: Sanal's RAW, Neuroviz and final photos, read where they are, studied to teach the tool ---
    def _bank(self) -> Path:
        return Path(self.folders["databank"])

    def _bank_db(self) -> Path:
        return self._bank() / "bank.sqlite3"

    def _input_set(self) -> str:
        from calibration import databank
        got = self.cfg["databank"].get("input_set", "raw")
        return got if got in databank.SETS and got != "final" else "raw"

    def _bank_view(self) -> tuple:
        """(report, proposals) from what is studied, remembered until a scan, a study, a trial or a change of settings."""
        from calibration import databank
        if not self.folders.get("databank") or not self._bank_db().exists():
            return None, []
        key = (self._input_set(), databank._stamp(self.cfg))
        if self._bank_view_cache is None or self._bank_view_cache[0] != key:
            gen = self._bank_gen
            got = (key, databank.report(self._bank_db(), self.cfg, key[0]), databank.propose(self._bank_db(), self.cfg, key[0]))
            if gen != self._bank_gen:  # a scan or a study finished while this was worked out: it is already out of date
                return got[1], got[2]
            self._bank_view_cache = got
        return self._bank_view_cache[1], self._bank_view_cache[2]

    def _bank_invalidate(self):
        self._bank_gen += 1
        self._bank_view_cache = None

    def _bank_run(self, phase: str, work) -> bool:
        """One background job at a time; `work(progress)` reports (done, total); a failure is shown, logged, never lost."""
        import traceback
        with self._lock:
            if self._bank_state["running"]:  # the flag, not the thread: the thread is still alive a moment after it reports done
                return False
            self._bank_stop = threading.Event()
            self._bank_state = {"running": True, "phase": phase, "done": 0, "total": 0, "error": ""}

        def progress(done, total):
            self._bank_state.update(done=done, total=total)

        def run():
            try:
                work(progress)
            except Exception as e:  # noqa: BLE001 -- shown on the page and logged
                self._bank_state["error"] = f"{type(e).__name__}: {e}"
                feedback_log.log_error(Path(self.folders["logs"]), where="photo bank: " + phase, error=repr(e),
                                       trace="".join(traceback.format_exc().splitlines(True)[-6:]))
            finally:
                self._bank_invalidate()
                self._bank_state["running"] = False
        self._bank_thread = threading.Thread(target=run, daemon=True)
        self._bank_thread.start()
        return True

    def bank_state(self):
        """Light: for the page to poll while a job runs."""
        return dict(self._bank_state)

    def bank_get(self):
        from calibration import databank
        src = databank.load_sources(self._bank())
        rep, _ = self._bank_view()
        scanned = (rep or {}).get("scan") or {}
        if rep is None and self._bank_db().exists():
            from calibration.databank import _connect, _meta
            con = _connect(self._bank_db())
            scanned = _meta(con, "scan") or {}
            con.close()
        pack = self._bank() / "pack"
        return {"sets": [{"id": k, "label": v, "files": (scanned.get("files") or {}).get(k, 0),
                          "sources": [{"path": p, "exists": Path(p).exists(), "folder": Path(p).is_dir()} for p in src[k]]}
                         for k, v in databank.SETS.items()],
                "input_set": self._input_set(), "scan": scanned, "report": rep, "state": dict(self._bank_state),
                "pack": {"dir": str(pack), "sheets": len(list(pack.glob("cases_*.jpg"))) if pack.is_dir() else 0,
                         "notes": databank.load_notes(self._bank())},
                "sample": self.cfg["databank"]["sample_per_run"]}

    def bank_add(self, which: str, kind: str):
        """Pick folders (several at once) or photos (several at once) for one set; the files are only read."""
        from calibration import databank
        from image_engine.naming import IMAGE_EXTENSIONS
        if which not in databank.SETS:
            return self.bank_get()
        if kind == "folder":
            picked, why = self._dialog("FOLDER", allow_multiple=True)
        else:
            picked, why = self._dialog("OPEN", allow_multiple=True, file_types=("Photos (*.jpg;*.jpeg;*.png;*.webp;*.tif;*.tiff)",))
        if why:
            return {**self.bank_get(), "error": why}
        picked = [p for p in picked if Path(p).is_dir() or Path(p).suffix.lower() in IMAGE_EXTENSIONS]
        if picked:
            databank.add_sources(self._bank(), which, picked)
            self._bank_run("Counting photos", lambda progress: databank.scan(self._bank_db(), databank.load_sources(self._bank()), self.cfg))
        return self.bank_get()

    def bank_remove(self, which: str, path: str):
        from calibration import databank
        databank.remove_source(self._bank(), which, path)
        self._bank_run("Counting photos", lambda progress: databank.scan(self._bank_db(), databank.load_sources(self._bank()), self.cfg))
        return self.bank_get()

    def bank_input(self, which: str):
        """Which set the tool edits when it is compared with his finals."""
        if which in ("raw", "neuroviz"):
            save_local({"databank": {"input_set": which}})
            self._reload()
            self._bank_invalidate()
        return self.bank_get()

    def bank_study(self):
        """Count the photos, measure the next sample (about `sample_per_run`) against his finals, then try the floor
        reflection on the held-back ones. Press again for the next sample: what is measured is remembered."""
        from calibration import databank

        def work(progress):
            db, which = self._bank_db(), self._input_set()
            self._bank_state["phase"] = "Counting photos"
            databank.scan(db, databank.load_sources(self._bank()), self.cfg)
            self._bank_state["phase"] = "Studying photos"
            databank.study(db, self.cfg, which, stop=self._bank_stop, progress=progress)
            if not self._bank_stop.is_set():
                self._bank_state.update(phase="Trying the floor reflection on held-back photos", done=0, total=0)
                databank.trial_shadow(db, self.cfg, which, stop=self._bank_stop, progress=progress)
        self._bank_run("Counting photos", work)
        return self.bank_get()

    def bank_stop(self):
        self._bank_stop.set()
        return {"ok": True}

    def bank_pack(self):
        """The pack for Sanal's Claude: contact sheets of cases, the numbers, and the prompt."""
        from calibration import databank

        def work(progress):
            databank.make_pack(self._bank_db(), self.cfg, self._bank() / "pack", self._input_set(), progress=progress)
            _reveal(str(self._bank() / "pack"))
        self._bank_run("Making the pack for Claude", work)
        return self.bank_get()

    def bank_open(self):
        d = self._bank() / "pack"
        if d.is_dir():
            _reveal(str(d))
        return {"ok": d.is_dir()}

    def bank_copy_prompt(self):
        """The instruction for Claude onto the clipboard (so he can paste it into his Claude)."""
        f = self._bank() / "pack" / "PROMPT.md"
        if not f.exists():
            return {"ok": False, "why": "Make the pack first."}
        text = f.read_text(encoding="utf-8")
        cmd = ["pbcopy"] if sys.platform == "darwin" else ["clip"] if os.name == "nt" else ["xclip", "-selection", "clipboard"]
        subprocess.run(cmd, input=text.encode("utf-16" if os.name == "nt" else "utf-8"), check=False)
        return {"ok": True}

    def bank_notes(self, text: str):
        """Claude's answer, pasted by Sanal: saved with the pack."""
        from calibration import databank
        if not text.strip():
            return {"ok": False, "why": "Paste Claude's answer first."}
        databank.save_notes(self._bank(), text)
        return {"ok": True}

    def bank_send(self):
        """The pack (sheets, numbers, prompt, Claude's notes) in one zip to send to Vivek."""
        from calibration import databank
        z = databank.zip_pack(self._bank())
        if z is None:
            return {"ok": False, "why": "Make the pack first."}
        _select_in_finder(str(z))
        return {"ok": True, "path": str(z), "mb": round(z.stat().st_size / 1e6, 1)}

    # --- folders and options ---
    def _dialog(self, kind, **kw):
        """The native picker; (paths, "") or ([], why) so a Mac that refuses it says so instead of doing nothing."""
        if self.window is None:
            return [], "The window isn't ready yet."
        try:
            import webview
            return list(self.window.create_file_dialog(getattr(webview.FileDialog, kind), **kw) or []), ""
        except Exception as e:  # noqa: BLE001 -- a picker that can't open must be reported, not swallowed
            self._err("file picker", e)
            return [], f"The folder picker couldn't open ({type(e).__name__}: {e})."

    def choose_folder(self, kind: str):
        """Pick a folder. For the photos folder this is the normal way to work: point at where the
        photos already are (no copying into a set folder), and editing starts right away."""
        if kind not in CHOOSABLE_FOLDERS:
            return self.get_state()
        picked, why = self._dialog("FOLDER", directory=self.folders[kind])
        if why:
            return {**self.get_state(), "error": why}
        if picked:
            save_local({"folders": {kind: picked[0]}})
            self._reload()
            if kind == "incoming_raw":
                self.db.drop_pending_outside(Path(self.folders["incoming_raw"]))
                self._paused = False
                self._scan()
                self._start_batch()
        return self.get_state()

    def choose_photos(self):
        """Pick photos from anywhere (no copying them into the photos folder). They are edited in
        place: finished photos are saved beside each one, or in the separate folder if that is on."""
        from image_engine.naming import CAMERA_RAW_EXTENSIONS, IMAGE_EXTENSIONS
        from pipeline.queue import finished_photo
        raw_on = rawdevelop.enabled(self.cfg)
        types = "*.jpg;*.jpeg;*.png;*.webp;*.tif;*.tiff" + ("".join(";*" + e for e in sorted(CAMERA_RAW_EXTENSIONS)) if raw_on else "")
        picked, why = self._dialog("OPEN", directory=self.folders["incoming_raw"], allow_multiple=True,
                                   file_types=(f"Photos ({types})",))
        if why:
            return {**self.get_state(), "error": why}
        new = skipped = 0
        for p in map(Path, picked):
            if not (p.suffix.lower() in IMAGE_EXTENSIONS or (raw_on and p.suffix.lower() in CAMERA_RAW_EXTENSIONS)) \
                    or not p.is_file() or finished_photo(p, self.cfg, self.folders):
                skipped += 1
                continue
            job = self.db.get(str(p))
            new += self.db.enqueue_if_new(str(p)) if job is None else (self.db.retry(str(p)) if job["status"] == "done" else 0)
        if new:
            self._paused = False
            self._start_batch()
        return {**self.get_state(), "added": new, "skipped": skipped}

    def open_folder(self, kind: str):
        if kind in CHOOSABLE_FOLDERS:
            _reveal(self.folders[kind])
        return {"ok": kind in CHOOSABLE_FOLDERS}

    def set_output_location(self, where: str):
        if where in ("next_to_originals", "separate_folder"):
            save_local({"output_location": where})
            self._reload()
            self._scan()
        return self.get_state()

    def set_watch(self, on: bool):
        save_local({"watch_folder": bool(on)})
        self._reload()
        return self.get_state()

    # --- camera RAW ---
    def camera_raw_get(self):
        """The camera RAW settings, and whether this copy of the app can decode camera RAW at all."""
        s = {**rawdevelop.DEFAULTS, **(self.cfg.get("camera_raw") or {})}
        return {"enabled": bool(s["enabled"]), "white_balance": s["white_balance"], "exposure_ev": float(s["exposure_ev"]),
                "available": rawdevelop.available(), "ev_range": list(rawdevelop.EV_RANGE)}

    def camera_raw_set(self, enabled: bool, white_balance: str = "camera", exposure_ev: float = 0.0):
        """Edit camera RAW files (or leave them alone), how they are developed first. Switching on looks at the folder at once."""
        try:
            ev = min(max(float(exposure_ev), rawdevelop.EV_RANGE[0]), rawdevelop.EV_RANGE[1])
        except (TypeError, ValueError):
            ev = 0.0
        wb = white_balance if white_balance in ("camera", "auto") else "camera"
        if enabled and not rawdevelop.available():
            return {**self.camera_raw_get(), "ok": False, "why": "Camera RAW isn't supported in this copy of the app."}
        save_local({"camera_raw": {"enabled": bool(enabled), "white_balance": wb, "exposure_ev": round(ev, 2)}})
        self._reload()
        self._thumbs.clear()
        added = 0
        if enabled:
            added = self._scan()["new"]
            if added and not self._paused:
                self._start_batch()
        return {**self.camera_raw_get(), "ok": True, "added": added}

    def set_finish_review(self, on: bool):
        save_local({"finish_review": {"enabled": bool(on)}})
        self._reload()
        return self.get_state()

    # --- the SKU, added after the editing is finished ---
    def _exports(self, job: dict) -> list[str]:
        return json.loads(job["result_json"]).get("exports", []) if job and job["result_json"] else []

    def add_sku(self, path: str):
        """Copies of one finished photo with the SKU under the product (the finished photo itself is not touched)."""
        job = self.db.get(path)
        if job is None or job["status"] != "done":
            return {"ok": False, "why": "This photo isn't finished yet."}
        r = add_sku(Path(path), self._exports(job), self.cfg, self.folders)
        if isinstance(r, str):
            return {"ok": False, "why": r}
        return {"ok": True, "n": len(r), "folder": str(r[0].parent)}

    def _sku_todo(self) -> list[dict]:
        """Finished photos with no SKU copy yet and a SKU in their name."""
        from image_engine import naming
        todo = []
        for j in self.db.jobs(("done",), 100000):
            ex = self._exports(j)
            if not ex or not naming.label_sku(Path(j["path"]).name, self.cfg):
                continue
            try:
                d = destination(Path(j["path"]), self.cfg, self.folders)
                copy = d / self.cfg["sku_label"]["folder"] / Path(ex[0]).relative_to(d)
            except ValueError:  # finished somewhere else (the output location was changed since)
                continue
            if not copy.exists():
                todo.append(j)
        return todo

    def add_sku_all(self):
        """SKU copies for every finished photo that has none yet, in the background."""
        with self._lock:
            if self._sku["running"]:
                return self.get_state()
            todo = self._sku_todo()
            self._sku = {"running": bool(todo), "done": 0, "total": len(todo), "made": 0, "left_out": 0}
            if todo:
                threading.Thread(target=self._sku_run, args=(todo,), daemon=True).start()
        return self.get_state()

    def _sku_run(self, todo: list[dict]):
        for j in todo:
            try:
                r = add_sku(Path(j["path"]), self._exports(j), self.cfg, self.folders)
            except Exception as e:  # noqa: BLE001 -- one bad file must not stop the rest
                self._err("SKU label (background)", e, file=j["path"])
                r = "failed"
            self._sku["made" if isinstance(r, list) else "left_out"] += 1
            self._sku["done"] += 1
        self._sku["running"] = False

    # --- feedback, help, updates ---
    def submit_feedback(self, message: str, sku: str = None):
        feedback_log.log_feedback(Path(self.folders["logs"]), message=message, related_sku=sku)
        return {"ok": True}

    def share_logs(self):
        return self.send_report()

    def send_report(self, note: str = "", path: str | None = None):
        """Send log: one zip for Vivek with the recent log, the latest errors, what is open (the photo's small preview, his review
        and marks, what he did by hand), this Mac's settings and his note. Shown in Finder; nothing leaves the Mac by itself."""
        from calibration import learn
        logs = Path(self.folders["logs"])
        t = self._touch
        path = path or (t["path"] if t else None)  # the page passes the marking window's photo; the Edit tab's own photo is known here
        ctx, extra, files = {}, {}, []
        if path:
            files.append(str(self._original(path) or path))
            job = self.db.get(path)
            ctx["photo"], ctx["photo status"] = Path(path).name, (job or {}).get("status")
            if job and job.get("last_error"):
                ctx["photo said"] = job["last_error"]
            r = learn.load(Path(self.folders["reviews"]), Path(path))
            if r:
                extra["review.json"] = {k: v for k, v in r.items() if k != "image"}
            fin = self._file(path, "finished") if job and job["status"] == "done" else None
            if fin:
                files.append(str(fin))
        if t:
            ctx["Edit tab: what he did by hand"] = t["actions"]
            ctx["Edit tab: steps / fixes"] = [len(t["stack"]), self._fixes()]
        if CONFIG_LOCAL.exists():
            extra["settings.local.json"] = CONFIG_LOCAL.read_text(encoding="utf-8")
        try:
            dest = feedback_log.report_bundle(logs, version=__version__, note=(note or "").strip(), files=tuple(files), context=ctx, extra=extra)
        except Exception as e:  # noqa: BLE001 -- said in words, and logged (the zip itself is what failed)
            feedback_log.log_error(logs, where="send log", error=repr(e))
            return {"ok": False, "why": "Couldn't make the log file: " + _plain_error(e)}
        feedback_log.mark_sent(logs)
        _select_in_finder(str(dest))
        return {"ok": True, "path": str(dest), "mb": round(dest.stat().st_size / 1e6, 2)}

    def report_error(self, where: str, message: str, stack: str = ""):
        """An error in the page itself (not in a call to the app): logged, so it is in the report."""
        feedback_log.log_error(Path(self.folders["logs"]), where="page: " + str(where)[:80], error=str(message)[:400], trace=str(stack)[-1500:])
        return {"ok": True}

    def dismiss_problems(self):
        feedback_log.mark_sent(Path(self.folders["logs"]))
        return {"ok": True}

    def get_naming_guide(self):
        return GUIDE_HTML

    def _check_update_quietly(self):
        try:
            self.check_update()
        except Exception:  # noqa: BLE001 -- offline is fine
            pass

    def check_update(self):
        self._update = check_for_update(self.cfg["update_feed"]["github_repo"], __version__)
        return self._update

    def open_update_page(self):
        url = (self._update or {}).get("url")
        if url:
            webbrowser.open(url)
        return {"ok": bool(url)}


def selftest() -> int:
    """One synthetic two-piece gold product on black through the real
    pipeline, in a throwaway folder. Proves the bundle has every module and
    data file it needs."""
    import tempfile

    import cv2
    import numpy as np
    import webview  # noqa: F401 -- must be importable in the bundle

    cfg = load_config()
    home = Path(tempfile.mkdtemp(prefix="pie-selftest-"))
    cfg["folders"] = {k: str(home / k) for k in cfg["folders"]}
    cfg["folders"]["job_state_db"] = str(home / "state" / "jobs.sqlite3")
    folders = resolve_folders(cfg)

    rng = np.random.default_rng(1)
    img = np.zeros((1200, 1600, 3), np.uint8)
    for cx in (600, 1000):  # an "earring pair": two separate pieces
        cv2.ellipse(img, (cx, 600), (150, 260), 0, 0, 360, (40, 170, 215), -1)
        for _ in range(250):  # filigree-like texture so keypoint matching has something to grip
            x, y = int(rng.integers(cx - 110, cx + 110)), int(rng.integers(390, 810))
            cv2.circle(img, (x, y), int(rng.integers(3, 9)), (20, 90, 120), -1)
    # Sanal's way: photos inside his own subfolder, finished photos saved
    # beside them; a second scan must see both as already finished. The
    # second one has no RAW/SKU name: names must never stop a photo.
    shoot = Path(folders["incoming_raw"]) / "Shoot 1"
    shoot.mkdir(parents=True)
    raws = [shoot / "RAW SELF-1.5_1.jpg", shoot / "IMG_0001.jpg"]
    for raw in raws:
        cv2.imencode(".jpg", img)[1].tofile(str(raw))
    cv2.imencode(".jpg", img)[1].tofile(str(Path(folders["catalogue_masters"]) / "SELF-1.5_1.jpg"))

    db_path = Path(folders["job_state_db"])
    db = JobStateDB(db_path)
    first = scan_once(Path(folders["incoming_raw"]), db, cfg, folders, settle_sec=0)
    counts = run_batch(db_path, cfg, folders)
    exports = sorted(str(p.relative_to(shoot)) for p in shoot.rglob("*.*") if p not in raws)
    # The SKU is added afterwards, as copies in their own folder (proves the label's font loads in the
    # bundle); the second scan must not take those copies for new photos.
    lab = add_sku(raws[0], [str(p) for p in shoot.rglob("SELF-1.5_1.*") if p not in raws], cfg, folders)
    labelled = isinstance(lab, list) and len(lab) == len(cfg["export_sizes"]) and all(p.exists() for p in lab)
    again = scan_once(Path(folders["incoming_raw"]), db, cfg, folders, settle_sec=0)
    # Fix reflections: a black reflection on a gold disc is rebuilt in gold.
    from image_engine import touchup
    disc = np.zeros((400, 400, 3), np.uint8)
    cv2.circle(disc, (200, 200), 170, (40, 170, 215), -1)
    disc[150:250, 185:215] = (2, 13, 18)  # near-black, gold-tinted (C/L 1.3, as on the raws)
    prod = (disc.max(axis=2) > 0).astype(np.uint8) * 255
    tc, lc = cfg["touchup"], cfg["retouch"]["reflection_lift"]
    m, _ = touchup.select_reflection(disc, prod, 340, 200, 200, tc, lc)
    fixed = (m is not None and touchup.fill_reflection(disc, m, prod, 340, tc, lc)[200, 200].mean() > 60
             and len(touchup.find_reflections(disc, prod, 340, tc, lc)) == 1)
    # 0.12.0: a painted area is taken exactly, and the tool starts out knowing Sanal's hand edits.
    from calibration import reflection_model
    brush = np.zeros(disc.shape[:2], np.uint8)
    cv2.circle(brush, (120, 200), 15, 1, -1)
    painted, _ = touchup.select_in_outline(disc, prod, 340, brush > 0, tc, lc, exact=True)
    learned = (painted is not None and painted[200, 120] and reflection_model.evidence([], cfg)["mode_now"] == "suggest"
               and reflection_model.fit(reflection_model.prior_examples(), cfg) is not None)
    # Reviews: a review and "his version" (the finished photo itself) are kept and measured.
    from calibration import learn
    root, finished = Path(folders["reviews"]), shoot / "SELF-1.5_1.webp"
    learn.save_review(root, raws[0], finished, cfg, verdict="needs_work", tags=["too_big"], note="", app_version=__version__)
    rv = learn.attach_version(root, raws[0], finished, finished, cfg, __version__)
    reviewed = bool(rv["sanal"]["fill"]) and learn.summary(learn.all_reviews(root), cfg)["reviews"] == 1
    # 0.13.0: marks painted on a photo are kept, the piece he outlined is used, and every answer is plain JSON.
    from image_engine import align
    strokes = [{"label": "piece", "r": 0.03, "pts": [[0.375, 0.5], [0.625, 0.5]]}]
    learn.save_feedback(root, raws[1], None, cfg, tags=["piece_missed"], note="", regions=strokes, on="raw", reason="", app_version=__version__)
    hint = learn.piece_hint(root, raws[1], img, cfg)
    marked = (hint is not None and bool(hint.any()) and align.align_and_crop(img, cfg, hint=hint).subject is not None
              and bool(json.dumps(_plain({"a": np.float32(1), "b": float("nan"), "c": {1}}), allow_nan=False)))
    held = process_one(raws[0], cfg, folders, hold=True)["status"] == "review"  # waits for the reflection check
    # 0.14.0: the photo bank counts his photos in place, links them by name, and measures one against its final.
    from calibration import databank
    bank = Path(folders["databank"])
    databank.add_sources(bank, "raw", [str(shoot)])
    databank.add_sources(bank, "final", [str(Path(folders["catalogue_masters"]))])
    cov = databank.scan(bank / "bank.sqlite3", databank.load_sources(bank), cfg)
    banked = (cov["all_three"] == 0 and cov["with_final"] == 1 and databank.study(bank / "bank.sqlite3", cfg, "raw", 1)["measured"] == 1
              and databank.report(bank / "bank.sqlite3", cfg, "raw")["tool"]["n"] == 1)
    # 0.15.0: a copy of the original is kept in the app's own folder, so marks and reviews survive the file being moved.
    kept = vault._find(Path(folders["vault"]), "originals", raws[0])  # the copy itself: find_original would return the file where it is
    vaulted = kept is not None and kept.stat().st_size == raws[0].stat().st_size and vault.usage(Path(folders["vault"]))["files"] >= 2
    # 0.16.0: LibRaw (inside the built app too) decodes a camera RAW file, and the marked reflections come up picked.
    rawdevelop.write_test_dng(home / "selftest.dng", img[:600, :800])
    dev = rawdevelop.develop(home / "selftest.dng")
    camera = rawdevelop.available() and dev is not None and dev.shape == (600, 800, 3) and bool(dev.any())
    ok = (fixed and learned and reviewed and marked and held and banked and vaulted and camera and labelled and first["new"] == 2 and counts == {"done": 2} and len(exports) == 2 * len(cfg["export_sizes"])
          and "IMG_0001 edited.webp" in exports and "SELF-1.5_1.webp" in exports
          and again == {"new": 0, "already_finished": 0, "ignored": 2, "camera_raw": 0} and UI_INDEX.exists())
    print(f"SELFTEST {'OK' if ok else 'FAILED'} v{__version__} counts={counts} exports={exports} "
          f"rescan={again} ui={UI_INDEX.exists()} touchup={fixed} learned={bool(learned)} reviews={reviewed} marks={marked} held={held} bank={banked} vault={vaulted} camera_raw={camera} sku={labelled} config={CONFIG_DEFAULT}")
    if not ok:
        print(json.dumps(feedback_log.read_recent(Path(folders["logs"])), indent=1))
    return 0 if ok else 1


for _name in [n for n, f in vars(Api).items() if callable(f) and not n.startswith("_")]:
    setattr(Api, _name, _guard(vars(Api)[_name]))


def main():
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    import webview

    api = None

    def _crash(where, e, tb):
        import traceback
        try:
            logs = Path(api.folders["logs"]) if api is not None else Path(resolve_folders(load_config())["logs"])
            feedback_log.log_error(logs, where=where, error=repr(e),
                                   trace="".join(traceback.format_exception(type(e), e, tb)[-6:]))
        except Exception:  # noqa: BLE001
            pass
    sys.excepthook = lambda t, e, tb: (_crash("app", e, tb), sys.__excepthook__(t, e, tb))
    threading.excepthook = lambda a: _crash(f"background task ({a.thread.name if a.thread else '?'})", a.exc_value, a.exc_traceback)
    api = Api()
    api.window = _hidden(webview.create_window(
        "Parakkat Image Editor", url=str(UI_INDEX), js_api=api,
        width=1180, height=820, min_size=(940, 640), background_color="#0f0e0c",
    ))
    webview.start()


if __name__ == "__main__":
    main()
