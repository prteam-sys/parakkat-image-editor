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
import uuid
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


def log_error(logs_dir: Path, *, where: str, error: str, trace: str = "", file: str | None = None) -> None:
    """A call from the page that failed (the page was told; this is for whoever fixes it). Every error also gets a report
    zip made at once (see `auto_report`), so there is always a file ready to send."""
    _append(logs_dir, {"type": "error", "ts": time.time(), "where": where, "error": error[:400], "trace": trace[-1500:],
                       "file": file})
    auto_report(logs_dir, file)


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


# ---------- reports: what Vivek needs to fix a problem, in one zip ----------
_REPORT_KEEP = 10  # reports kept in logs/reports
_report_lock = threading.Lock()
_last_auto = 0.0


def reports_dir(logs_dir: Path) -> Path:
    d = Path(logs_dir) / "reports"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _sent_file(logs_dir: Path) -> Path:
    return reports_dir(logs_dir) / "last_sent.txt"


def unsent_errors(logs_dir: Path) -> dict:
    """Errors logged since a report was last sent (press Send log): how many, the latest one's words, the newest report zip."""
    try:
        since = float(_sent_file(logs_dir).read_text() or 0)
    except (OSError, ValueError):
        since = 0.0
    errs = [e for e in read_errors(logs_dir) if e.get("ts", 0) > since]
    zips = sorted(reports_dir(logs_dir).glob("report_*.zip"))
    return {"n": len(errs), "latest": errs[-1]["where"] if errs else "", "zip": str(zips[-1]) if zips else ""}


def read_errors(logs_dir: Path) -> list[dict]:
    """Every error line in the whole log (not only the latest lines: touch-up and review lines are written all day)."""
    path = _log_path(logs_dir)
    out = []
    if path.exists():
        with path.open(encoding="utf-8") as f:
            for line in f:
                if '"type": "error"' in line:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
    return out


def mark_sent(logs_dir: Path) -> None:
    _sent_file(logs_dir).write_text(str(time.time()))


def preview_bytes(path, px: int = 800) -> bytes | None:
    """A small JPEG of a photo, so a report shows what went wrong without sending the whole file. None if it can't be read."""
    try:
        import cv2

        from pipeline.queue import read_image
        img = read_image(Path(path))
        if img is None:
            return None
        k = px / max(img.shape[:2])
        if k < 1:
            img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
        return buf.tobytes() if ok else None
    except Exception:  # noqa: BLE001 -- a report is never worth a second failure
        return None


def report_bundle(logs_dir: Path, *, version: str, note: str = "", files: tuple = (), context: dict | None = None,
                  extra: dict | None = None) -> Path:
    """One zip to send: a readable summary (version, system, what he was doing, his note), the recent log, the latest
    errors, small previews of the photos involved, his review of each (marks as numbers) and the machine's own settings.
    Never the full photos."""
    import platform
    import sys
    import zipfile
    logs_dir = Path(logs_dir)
    dest = reports_dir(logs_dir) / f"report_{time.strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:4]}.zip"
    rows = read_recent(logs_dir, 300)
    errs = read_errors(logs_dir)[-15:]
    head = [f"Parakkat Image Editor {version}", time.strftime("%Y-%m-%d %H:%M:%S"),
            f"{platform.platform()}  Python {sys.version.split()[0]}", ""]
    if note:
        head += ["NOTE FROM THE USER:", note, ""]
    for k, v in (context or {}).items():
        head.append(f"{k}: {json.dumps(v, default=str)[:1500]}")
    head += ["", f"LATEST ERRORS ({len(errs)}):"]
    for e in errs:
        head += [f"- {time.strftime('%m-%d %H:%M:%S', time.localtime(e['ts']))}  {e.get('where')}: {e.get('error')}", (e.get("trace") or "").rstrip()]
    tmp = dest.with_suffix(".tmp")  # complete or not there at all: a half-written zip is never offered
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("report.txt", "\n".join(head))
        zf.writestr("recent_log.jsonl", "\n".join(json.dumps(r, default=str) for r in rows))
        for i, f in enumerate(f for f in files if f):
            b = preview_bytes(f)
            if b:
                zf.writestr(f"preview_{i + 1}_{Path(f).stem}.jpg", b)
        for name, data in (extra or {}).items():
            zf.writestr(name, data if isinstance(data, (str, bytes)) else json.dumps(data, default=str, indent=1))
    tmp.replace(dest)
    for old in sorted(dest.parent.glob("report_*.zip"))[:-_REPORT_KEEP]:
        try:
            old.unlink()
        except OSError:
            pass
    return dest


def auto_report(logs_dir: Path, file: str | None = None) -> None:
    """Makes a report zip the moment an error is logged (at most one a minute), in the background, so one is always ready to send."""
    global _last_auto
    now = time.time()
    with _report_lock:
        if now - _last_auto < 60:
            return
        _last_auto = now

    def go():
        try:
            from app import __version__
            report_bundle(logs_dir, version=__version__, files=(file,) if file else (), context={"made": "automatically after an error"})
        except Exception:  # noqa: BLE001 -- never a failure of its own
            pass
    threading.Thread(target=go, daemon=True).start()
