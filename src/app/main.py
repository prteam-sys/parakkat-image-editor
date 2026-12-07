"""
App entry point. A real native window (pywebview, using macOS's built-in
WebKit -- no bundled Chromium, keeps the .app small) wrapping a local HTML
UI. All business logic lives in image_engine/pipeline/matching/calibration;
this file is glue only, by design, so the UI can be rebuilt or replaced
without touching anything that actually processes images.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import webview

from pipeline.state import JobStateDB
from pipeline.watcher import scan_once
from pipeline.queue import run_batch
from app import feedback_log
from app.update_checker import check_for_update
from image_engine.naming import GUIDE_MARKDOWN

APP_SUPPORT = Path.home() / "ParakkatImageEditor"
CONFIG_LOCAL = APP_SUPPORT / "settings.local.json"
CONFIG_DEFAULT = Path(__file__).resolve().parents[2] / "config" / "settings.default.json"


def load_config() -> dict:
    if CONFIG_LOCAL.exists():
        return json.loads(CONFIG_LOCAL.read_text())
    cfg = json.loads(CONFIG_DEFAULT.read_text())
    CONFIG_LOCAL.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_LOCAL.write_text(json.dumps(cfg, indent=2))
    return cfg


class Api:
    """Exposed to the page's JS as `pywebview.api.<method>`."""

    def __init__(self):
        self.cfg = load_config()
        folders = self.cfg["folders"]
        self.folders = {k: str(Path(v).expanduser()) for k, v in folders.items()}
        for p in self.folders.values():
            if not p.endswith(".sqlite3"):
                Path(p).mkdir(parents=True, exist_ok=True)
        self.db = JobStateDB(Path(self.folders["job_state_db"]))

    # --- Dashboard tab ---
    def scan_and_queue(self):
        n = scan_once(Path(self.folders["incoming_raw"]), self.db)
        return {"queued_new": n, "counts": self.db.counts()}

    def run_batch_now(self):
        def _run():
            run_batch(Path(self.folders["job_state_db"]), self.cfg, self.folders)
        threading.Thread(target=_run, daemon=True).start()
        return {"started": True}

    def get_status(self):
        return self.db.counts()

    # --- Exceptions tab ---
    def list_exceptions(self, limit: int = 50):
        return feedback_log.read_recent(Path(self.folders["logs"]), limit)

    # --- Feedback tab ---
    def submit_feedback(self, message: str, sku: str = None):
        feedback_log.log_feedback(Path(self.folders["logs"]), message=message, related_sku=sku)
        return {"ok": True}

    def share_logs(self):
        dest = Path(self.folders["logs"]) / "shared_bundle.zip"
        feedback_log.share_bundle(Path(self.folders["logs"]), dest)
        return {"path": str(dest)}

    # --- Naming & Folders tab ---
    def get_naming_guide(self):
        return GUIDE_MARKDOWN

    # --- Settings / Update tab ---
    def check_update(self):
        return check_for_update(self.cfg["update_feed"]["appcast_url"])


def main():
    api = Api()
    ui_path = Path(__file__).parent / "ui" / "index.html"
    webview.create_window(
        "Parakkat Image Editor",
        url=str(ui_path),
        js_api=api,
        width=1000,
        height=700,
    )
    webview.start()


if __name__ == "__main__":
    main()
