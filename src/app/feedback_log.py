"""
Structured feedback + exceptions log.

One append-only JSONL file. Two kinds of entries:
  - "exception": written automatically by the pipeline when something was
     routed to the exceptions queue (low confidence, fidelity-check fail,
     bad filename).
  - "feedback": written when Sanal uses the in-app feedback field to flag
     something in plain language.
  - "touchup" and "review": his reflection clicks and his photo reviews.

This file is exactly what Sanal's Claude session reads (claude_review_prompt
in calibration/, or an ad-hoc "what's in today's feedback log?") to propose
config changes. One format, one file, nothing hidden in a database only the
app can read.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Literal


def _log_path(logs_dir: Path) -> Path:
    logs_dir.mkdir(parents=True, exist_ok=True)
    return logs_dir / "feedback_log.jsonl"


def log_exception(logs_dir: Path, *, sku: str | None, reason: str, file_path: str) -> None:
    entry = {
        "type": "exception",
        "ts": time.time(),
        "sku": sku,
        "reason": reason,
        "file": file_path,
    }
    _append(logs_dir, entry)


def log_feedback(logs_dir: Path, *, message: str, related_sku: str | None = None, related_file: str | None = None) -> None:
    entry = {
        "type": "feedback",
        "ts": time.time(),
        "message": message,
        "sku": related_sku,
        "file": related_file,
    }
    _append(logs_dir, entry)


def log_touchup(logs_dir: Path, *, file_path: str, clicks: list, marks: list = (), saved: bool = True, actions: list = ()) -> None:
    """Each reflection fixed by hand: where (as shares of the photo) and
    whether the tool took it, and each area the tool outlined as a likely
    reflection, with its measurements and whether it was fixed. Labelled
    examples for a future automatic fix. `actions` (0.17.0): every hand tool he used (magic, grow, shrink, eraser, keep,
    heal, clone, colour, remove, undo) with where and how big; recorded from day one, used only once a replay proves it
    (colour never: `learn` False)."""
    _append(logs_dir, {"type": "touchup", "ts": time.time(), "file": file_path, "clicks": clicks, "marks": list(marks),
                       "saved": saved, "actions": list(actions)})


def log_error(logs_dir: Path, *, where: str, error: str, trace: str = "") -> None:
    """A call from the page that failed (the page was told; this is for whoever fixes it)."""
    _append(logs_dir, {"type": "error", "ts": time.time(), "where": where, "error": error[:400], "trace": trace[-1500:]})


def log_review(logs_dir: Path, *, file_path: str, verdict: str, tags: list, note: str, version: bool) -> None:
    """Sanal's review of a finished photo (the full record, photos included,
    is in the reviews folder)."""
    _append(logs_dir, {"type": "review", "ts": time.time(), "file": file_path, "verdict": verdict,
                       "tags": tags, "note": note, "his_version": version})


_append_lock = threading.Lock()  # batch worker threads all append to the same file


def _append(logs_dir: Path, entry: dict) -> None:
    path = _log_path(logs_dir)
    with _append_lock, path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def read_recent(logs_dir: Path, limit: int = 200) -> list[dict]:
    path = _log_path(logs_dir)
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines()[-limit:]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # a line cut short by a crash must not break the Exceptions tab
    return out


def share_bundle(logs_dir: Path, dest_zip: Path) -> Path:
    """'Share logs' button target: zips the feedback log + any plain-text
    log files in logs_dir so Sanal can hand the whole thing to Vivek in one
    file. Never includes images -- just logs, to keep it small and to keep
    product photos off anyone's email by accident."""
    import zipfile

    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in logs_dir.glob("*.jsonl"):
            zf.write(p, arcname=p.name)
        for p in logs_dir.glob("*.log"):
            zf.write(p, arcname=p.name)
    return dest_zip
