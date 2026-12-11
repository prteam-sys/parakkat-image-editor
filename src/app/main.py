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
from image_engine.naming import GUIDE_HTML  # noqa: E402
from pipeline.queue import read_image, run_batch, save_finished  # noqa: E402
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


class Api:
    """Exposed to the page's JS as `pywebview.api.<method>`. Paths coming
    back from the page are only ever looked up in the job database, never
    opened as given."""

    def __init__(self):
        self.window = None  # set by main() once the window exists
        self._lock = threading.Lock()
        self._batch: threading.Thread | None = None
        self._stop = threading.Event()
        self._paused = False
        self._batch_started = 0.0
        self._last_scan = {"new": 0, "already_finished": 0, "ignored": 0, "at": 0.0}
        self._update: dict | None = None
        self._thumbs: dict = {}
        self._touch: dict | None = None  # the photo open in Fix reflections
        self._reload()
        threading.Thread(target=self._watch_loop, daemon=True).start()
        threading.Thread(target=self._check_update_quietly, daemon=True).start()

    def _reload(self):
        self.cfg = load_config()
        self.folders = resolve_folders(self.cfg)
        self.db = JobStateDB(Path(self.folders["job_state_db"]))

    def _running(self) -> bool:
        return self._batch is not None and self._batch.is_alive()

    # --- the queue ---
    def _scan(self) -> dict:
        r = scan_once(Path(self.folders["incoming_raw"]), self.db, self.cfg, self.folders)
        self._last_scan = {**r, "at": time.time()}
        return r

    def _start_batch(self) -> bool:
        with self._lock:
            if self._running() or not self.db.counts().get("pending"):
                return False
            self._stop = threading.Event()
            self._batch_started = time.time()
            self._batch = threading.Thread(
                target=run_batch, daemon=True,
                args=(Path(self.folders["job_state_db"]), self.cfg, self.folders), kwargs={"stop": self._stop})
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
            except Exception:  # noqa: BLE001 -- a missing/unplugged folder must not kill the loop
                pass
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
            "sku_label": self.cfg["sku_label"]["enabled"],
            "update": self._update,
        }

    def list_jobs(self):
        """Up next (queue order), recently finished, and needs-your-eyes."""
        src = Path(self.folders["incoming_raw"])

        def view(j):
            p = Path(j["path"])
            folder = str(p.parent.relative_to(src)) if p.is_relative_to(src) else str(p.parent)
            result = json.loads(j["result_json"]) if j["result_json"] else {}
            exports = result.get("exports", [])
            return {"path": j["path"], "name": p.name, "folder": "" if folder == "." else folder,
                    "status": j["status"], "reason": j["reason"], "finished_at": j["finished_at"],
                    "finished_name": Path(exports[0]).name if exports else None,
                    "to_check": result.get("reflections_to_check", 0)}

        from calibration import learn

        def reviewed(j):
            r = learn.load(Path(self.folders["reviews"]), Path(j["path"]))
            return {**view(j), "review": r and r.get("verdict")}

        return {
            "queue": [view(j) for j in self.db.jobs(("processing", "pending"), 200)],
            "recent": [reviewed(j) for j in self.db.jobs(("done",), 48, newest_first=True)],
            "needs_eyes": [view(j) for j in self.db.jobs(("exception", "failed"), 300, newest_first=True)],
        }

    def _file(self, path: str, which: str) -> Path | None:
        job = self.db.get(path)
        if job is None:
            return None
        if which == "raw":
            return Path(job["path"])
        exports = json.loads(job["result_json"])["exports"] if job["result_json"] else []
        return Path(exports[0]) if exports else None

    def thumb(self, path: str, which: str = "finished", size: int = 220):
        f = self._file(path, which)
        if f is None or not f.exists():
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
        return {"before": self.thumb(path, "raw", 900), "after": self.thumb(path, "finished", 900),
                "name": Path(path).name, "finished_name": (self._file(path, "finished") or Path("")).name,
                "fidelity": result.get("fidelity"), "to_check": result.get("reflections_to_check", 0)}

    def open_photo(self, path: str, which: str = "finished"):
        f = self._file(path, which)
        if f is not None and f.exists():
            _reveal(str(f))
        return {"ok": f is not None}

    def show_in_finder(self, path: str, which: str = "finished"):
        f = self._file(path, which)
        if f is not None and f.exists():
            _select_in_finder(str(f))
        return {"ok": f is not None}

    def retry(self, path: str):
        ok = self.db.retry(path)
        if ok and not self._paused:
            self._start_batch()
        return {"ok": ok}

    def mark_handled(self, path: str):
        return {"ok": self.db.mark_handled(path)}

    # --- one-click reflection fix ---
    _TOUCH_WHY = {
        "not_dark": "That spot isn't a black reflection. Click right inside the black shape.",
        "too_big": "That dark area runs on too far to be a reflection (shading or the edge). Left as it is.",
        "opening": "That's an opening: the backdrop shows through. Left as it is.",
        "outside": "That's outside the product.",
        "no_metal": "There's no gold around that spot to rebuild it from.",
    }

    def touchup_open(self, path: str):
        """Re-renders the finished photo (before its label) for touch-up."""
        import cv2
        from image_engine import align, naming, retouch, touchup
        job = self.db.get(path)
        img = read_image(Path(path)) if job is not None and job["status"] == "done" else None
        if img is None:
            return {"ok": False, "why": "This photo isn't finished yet."}
        a = align.align_and_crop(img, self.cfg, naming.label_sku(Path(path).name, self.cfg))
        r = retouch.smooth_reflections(a.image, self.cfg, a.floor_y, a.body_height)
        product, size = touchup.product_and_size(r.image, self.cfg, a.floor_y, a.body_height)
        found = touchup.find_reflections(r.image, product, size, self.cfg["touchup"], self.cfg["retouch"]["reflection_lift"])
        x, y, w, h = cv2.boundingRect(product)
        # Shown cropped square around the piece, so small reflections are easy to hit.
        H, W = product.shape
        side = min(W, H, round(max(w, h) * 1.1))
        x0 = min(max(0, x + w // 2 - side // 2), W - side)
        y0 = min(max(0, y + h // 2 - side // 2), H - side)
        self._touch = {"path": path, "stack": [r.image], "product": product, "crop": (x0, y0, side),
                       "size": size, "clicks": [], "found": found, "marks": [set(range(len(found)))]}
        return {"ok": True, "image": self._touch_view(), "fixes": 0, "marks": self._touch_marks()}

    def _touch_view(self) -> str | None:
        x0, y0, side = self._touch["crop"]
        return _jpeg_url(self._touch["stack"][-1][y0:y0 + side, x0:x0 + side], 1000)

    def _touch_marks(self) -> list:
        """Outlines of the likely reflections not fixed yet, as shares of the view."""
        import cv2
        import numpy as np
        t = self._touch
        x0, y0, side = t["crop"]
        out = []
        for i in sorted(t["marks"][-1]):
            m = t["found"][i]["mask"][y0:y0 + side, x0:x0 + side].astype(np.uint8)
            cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            out += [[[round(float(px) / side, 4), round(float(py) / side, 4)]
                     for px, py in cv2.approxPolyDP(c, 1.5, True)[:, 0]] for c in cs if len(c) > 2]
        return out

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
            return {"ok": False, "why": self._TOUCH_WHY.get(why, why), "fixes": len(t["stack"]) - 1, "marks": self._touch_marks()}
        t["stack"].append(touchup.fill_reflection(img, mask, t["product"], t["size"], tcfg, lcfg, seed=len(t["stack"])))
        t["marks"].append(t["marks"][-1] - set(hit))
        return {"ok": True, "image": self._touch_view(), "fixes": len(t["stack"]) - 1, "marks": self._touch_marks()}

    def touchup_undo(self):
        t = self._touch
        if t is None or len(t["stack"]) < 2:
            return {"ok": False, "fixes": 0}
        t["stack"].pop()
        t["marks"].pop()
        t["clicks"].append({"result": "undo"})
        return {"ok": True, "image": self._touch_view(), "fixes": len(t["stack"]) - 1, "marks": self._touch_marks()}

    def touchup_save(self):
        """Rewrites every size of the finished photo with the fixes."""
        t = self._touch
        if t is None or len(t["stack"]) < 2:
            return {"ok": False, "why": "Nothing fixed yet."}
        save_finished(t["stack"][-1], Path(t["path"]), self.cfg, self.folders)
        x0, y0, side = t["crop"]
        marks = [{"x": round((f["x"] - x0) / side, 4), "y": round((f["y"] - y0) / side, 4),
                  "fixed": i not in t["marks"][-1], **f["features"]} for i, f in enumerate(t["found"])]
        feedback_log.log_touchup(Path(self.folders["logs"]), file_path=t["path"], clicks=t["clicks"], marks=marks)
        self._thumbs.clear()
        t["logged"] = True
        self.touchup_close()
        return {"ok": True, "fixes": len(t["stack"]) - 1}

    def touchup_close(self):
        """Closing the fix view counts as checked: the photo's flag goes. Closed
        without saving, its outlines were looked at and left: logged as such."""
        t = self._touch
        if t is not None:
            self.db.update_result(t["path"], reflections_to_check=0)
            if not t.get("logged") and t["found"]:
                x0, y0, side = t["crop"]
                marks = [{"x": round((f["x"] - x0) / side, 4), "y": round((f["y"] - y0) / side, 4), "fixed": False,
                          **f["features"]} for f in t["found"]]
                feedback_log.log_touchup(Path(self.folders["logs"]), file_path=t["path"], clicks=t["clicks"],
                                         marks=marks, saved=False)
        self._touch = None
        return {"ok": True}

    # --- reviews and learning ---
    def _finished_pair(self, path: str) -> tuple[Path, Path] | None:
        job = self.db.get(path)
        fin = self._file(path, "finished") if job is not None and job["status"] == "done" else None
        return (Path(path), fin) if fin is not None and fin.exists() else None

    def _version_thumb(self, path: str) -> str | None:
        from calibration import learn
        f = next(learn.review_dir(Path(self.folders["reviews"]), Path(path)).glob("sanal.*"), None)
        return _data_url(f, 900) if f else None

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
                                  note=note or "", app_version=__version__)
        except ValueError as e:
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
        pair = self._finished_pair(path)
        if pair is None:
            return {"ok": False, "why": "This photo isn't finished yet."}
        try:
            r = learn.attach_version(Path(self.folders["reviews"]), *pair, version, self.cfg, __version__)
        except ValueError as e:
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
        return s

    def learning_apply(self, proposal_id: str):
        """Uses one proposed change (settings.local.json, on this Mac)."""
        from calibration import learn
        props = learn.summary(learn.all_reviews(Path(self.folders["reviews"])), self.cfg, self._touchups())["proposals"]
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

    # --- folders and options ---
    def choose_folder(self, kind: str):
        if kind not in CHOOSABLE_FOLDERS or self.window is None:
            return self.get_state()
        import webview
        picked = self.window.create_file_dialog(webview.FileDialog.FOLDER, directory=self.folders[kind])
        if picked:
            save_local({"folders": {kind: picked[0]}})
            self._reload()
            if kind == "incoming_raw":
                self.db.drop_pending_outside(Path(self.folders["incoming_raw"]))
                self._scan()
        return self.get_state()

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

    def set_sku_label(self, on: bool):
        save_local({"sku_label": {"enabled": bool(on)}})
        self._reload()
        return self.get_state()

    # --- feedback, help, updates ---
    def submit_feedback(self, message: str, sku: str = None):
        feedback_log.log_feedback(Path(self.folders["logs"]), message=message, related_sku=sku)
        return {"ok": True}

    def share_logs(self):
        dest = Path(self.folders["logs"]) / "shared_bundle.zip"
        feedback_log.share_bundle(Path(self.folders["logs"]), dest)
        _select_in_finder(str(dest))
        return {"path": str(dest)}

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
    cfg["sku_label"]["enabled"] = True  # proves the label's font loads inside the bundle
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
    # Reviews: a review and "his version" (the finished photo itself) are kept and measured.
    from calibration import learn
    root, finished = Path(folders["reviews"]), shoot / "SELF-1.5_1.webp"
    learn.save_review(root, raws[0], finished, cfg, verdict="needs_work", tags=["too_big"], note="", app_version=__version__)
    rv = learn.attach_version(root, raws[0], finished, finished, cfg, __version__)
    reviewed = bool(rv["sanal"]["fill"]) and learn.summary(learn.all_reviews(root), cfg)["reviews"] == 1
    ok = (fixed and reviewed and first["new"] == 2 and counts == {"done": 2} and len(exports) == 2 * len(cfg["export_sizes"])
          and "IMG_0001 edited.webp" in exports and "SELF-1.5_1.webp" in exports
          and again == {"new": 0, "already_finished": 2, "ignored": 2} and UI_INDEX.exists())
    print(f"SELFTEST {'OK' if ok else 'FAILED'} v{__version__} counts={counts} exports={exports} "
          f"rescan={again} ui={UI_INDEX.exists()} touchup={fixed} reviews={reviewed} config={CONFIG_DEFAULT}")
    if not ok:
        print(json.dumps(feedback_log.read_recent(Path(folders["logs"])), indent=1))
    return 0 if ok else 1


def main():
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    import webview

    api = Api()
    api.window = webview.create_window(
        "Parakkat Image Editor", url=str(UI_INDEX), js_api=api,
        width=1180, height=820, min_size=(940, 640), background_color="#0f0e0c",
    )
    webview.start()


if __name__ == "__main__":
    main()
