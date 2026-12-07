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

import json
import os
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
if not getattr(sys, "frozen", False):
    # Running from source: make src/ importable (the .app bundle has its own copies).
    sys.path.insert(0, str(HERE.parent))

from app import __version__, feedback_log  # noqa: E402
from app.update_checker import check_for_update  # noqa: E402
from image_engine.naming import GUIDE_HTML  # noqa: E402
from pipeline.queue import run_batch  # noqa: E402
from pipeline.state import JobStateDB  # noqa: E402
from pipeline.watcher import scan_once  # noqa: E402

APP_SUPPORT = Path.home() / "ParakkatImageEditor"
CONFIG_LOCAL = APP_SUPPORT / "settings.local.json"
# In the .app, py2app puts settings.default.json next to this script
# (Contents/Resources); from source it's in the repo's config/ folder.
CONFIG_DEFAULT = next(p for p in (HERE / "settings.default.json",
                                  HERE.parents[1] / "config" / "settings.default.json") if p.exists())
UI_INDEX = HERE / "ui" / "index.html"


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


def resolve_folders(cfg: dict) -> dict:
    folders = {k: str(Path(v).expanduser()) for k, v in cfg["folders"].items()}
    for k, p in folders.items():
        Path(p).parent.mkdir(parents=True, exist_ok=True) if k == "job_state_db" else Path(p).mkdir(parents=True, exist_ok=True)
    return folders


def _reveal(path: str) -> None:
    if sys.platform == "darwin":
        subprocess.run(["open", path], check=False)
    elif os.name == "nt":
        os.startfile(path)  # noqa: S606 -- local folder path from our own config
    else:
        subprocess.run(["xdg-open", path], check=False)


class Api:
    """Exposed to the page's JS as `pywebview.api.<method>`."""

    def __init__(self):
        self.cfg = load_config()
        self.folders = resolve_folders(self.cfg)
        self.db = JobStateDB(Path(self.folders["job_state_db"]))
        self._batch: threading.Thread | None = None
        self._update_url: str | None = None

    def _running(self) -> bool:
        return self._batch is not None and self._batch.is_alive()

    # --- Dashboard tab ---
    def scan_and_queue(self):
        n = scan_once(Path(self.folders["incoming_raw"]), self.db)
        return {"queued_new": n, **self.get_status()}

    def run_batch_now(self):
        if self._running():
            return {"started": False, "reason": "A batch is already running."}
        self._batch = threading.Thread(
            target=run_batch, args=(Path(self.folders["job_state_db"]), self.cfg, self.folders), daemon=True
        )
        self._batch.start()
        return {"started": True}

    def get_status(self):
        return {"counts": self.db.counts(), "running": self._running(), "version": __version__}

    def open_folder(self, name: str):
        if name not in ("incoming_raw", "output_root", "exceptions", "catalogue_masters"):
            return {"ok": False}
        _reveal(self.folders[name])
        return {"ok": True}

    # --- Exceptions tab ---
    def list_exceptions(self, limit: int = 200):
        return [r for r in feedback_log.read_recent(Path(self.folders["logs"]), limit) if r.get("type") == "exception"]

    # --- Feedback tab ---
    def submit_feedback(self, message: str, sku: str = None):
        feedback_log.log_feedback(Path(self.folders["logs"]), message=message, related_sku=sku)
        return {"ok": True}

    def share_logs(self):
        dest = Path(self.folders["logs"]) / "shared_bundle.zip"
        feedback_log.share_bundle(Path(self.folders["logs"]), dest)
        _reveal(str(dest.parent))
        return {"path": str(dest)}

    # --- Naming & Folders tab ---
    def get_naming_guide(self):
        return GUIDE_HTML

    # --- Settings / Update tab ---
    def check_update(self):
        r = check_for_update(self.cfg["update_feed"]["github_repo"], __version__)
        self._update_url = r.get("url")
        return r

    def open_update_page(self):
        if self._update_url:
            webbrowser.open(self._update_url)
        return {"ok": bool(self._update_url)}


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
    sku = "SELF-1.5"
    cv2.imencode(".jpg", img)[1].tofile(str(Path(folders["incoming_raw"]) / f"{sku}__raw__01.jpg"))
    cv2.imencode(".jpg", img)[1].tofile(str(Path(folders["catalogue_masters"]) / f"{sku}.jpg"))

    db_path = Path(folders["job_state_db"])
    scan_once(Path(folders["incoming_raw"]), JobStateDB(db_path))
    counts = run_batch(db_path, cfg, folders)
    exports = sorted(p.name for p in Path(folders["output_root"]).rglob("*.jpg"))
    ok = counts == {"done": 1} and len(exports) == len(cfg["export_sizes"]) and UI_INDEX.exists()
    print(f"SELFTEST {'OK' if ok else 'FAILED'} v{__version__} counts={counts} exports={exports} "
          f"ui={UI_INDEX.exists()} config={CONFIG_DEFAULT}")
    if not ok:
        print(json.dumps(feedback_log.read_recent(Path(folders["logs"])), indent=1))
    return 0 if ok else 1


def main():
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    import webview

    api = Api()
    webview.create_window(
        f"Parakkat Image Editor {__version__}",
        url=str(UI_INDEX),
        js_api=api,
        width=1000,
        height=700,
    )
    webview.start()


if __name__ == "__main__":
    main()
