"""
Headless CLI -- same engine the app uses, no GUI. Useful for:
  - testing on any machine (this is how the test suite drives it)
  - Sanal running a batch from Terminal if he ever wants to, without
    waiting on the app window
Nothing here duplicates logic from app/main.py; both call the same
pipeline modules.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from pipeline.state import JobStateDB
from pipeline.watcher import scan_once
from pipeline.queue import run_batch


def main():
    parser = argparse.ArgumentParser(description="Parakkat Image Editor (headless)")
    parser.add_argument("--config", required=True, help="Path to settings JSON")
    parser.add_argument("--scan", action="store_true", help="Scan incoming folder and enqueue new files")
    parser.add_argument("--run", action="store_true", help="Run the batch over whatever's queued")
    args = parser.parse_args()

    cfg = json.loads(Path(args.config).read_text())
    folders = {k: str(Path(v).expanduser()) for k, v in cfg["folders"].items()}
    for p in folders.values():
        if not p.endswith(".sqlite3"):
            Path(p).mkdir(parents=True, exist_ok=True)

    db_path = Path(folders["job_state_db"])
    db = JobStateDB(db_path)

    if args.scan:
        n = scan_once(Path(folders["incoming_raw"]), db)
        print(f"Queued {n} new file(s).")

    if args.run:
        counts = run_batch(db_path, cfg, folders)
        print("Final counts:", counts)


if __name__ == "__main__":
    main()
