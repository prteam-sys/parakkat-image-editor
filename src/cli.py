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
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # src/ importable without PYTHONPATH

from pipeline.state import JobStateDB  # noqa: E402
from pipeline.watcher import scan_once  # noqa: E402
from pipeline.queue import run_batch  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="Parakkat Image Editor (headless)")
    parser.add_argument("--config", required=True, help="Path to settings JSON")
    parser.add_argument("--scan", action="store_true", help="Scan incoming folder and enqueue new files")
    parser.add_argument("--run", action="store_true", help="Run the batch over whatever's queued")
    parser.add_argument("--calibrate", nargs=3, metavar=("RAW_DIR", "FINAL_DIR", "OUT_DIR"),
                        help="Fit settings to Sanal's before/after photos (see README > Calibration)")
    args = parser.parse_args()

    cfg = json.loads(Path(args.config).read_text())
    if args.calibrate:
        from calibration.calibrate import run_calibration
        raw, final, out = (Path(p) for p in args.calibrate)
        report = run_calibration(raw, final, cfg, out)
        print(json.dumps({k: report.get(k) for k in ("pairing", "pairs_used", "body_fill", "error_vs_finals_as_is", "error_vs_finals_with_fit", "enough_pairs")}, indent=1))
        print(f"Wrote {out / 'proposed_settings.local.json'} and calibration_report.json")
        return

    folders = {k: str(Path(v).expanduser()) for k, v in cfg["folders"].items()}
    for p in folders.values():
        if not p.endswith(".sqlite3"):
            Path(p).mkdir(parents=True, exist_ok=True)

    db_path = Path(folders["job_state_db"])
    db = JobStateDB(db_path)

    if args.scan:
        r = scan_once(Path(folders["incoming_raw"]), db, cfg, folders, settle_sec=0)
        print(f"Queued {r['new']} new photo(s); {r['already_finished']} already finished; {r['ignored']} finished photo(s) left alone.")

    if args.run:
        counts = run_batch(db_path, cfg, folders)
        print("Final counts:", counts)


if __name__ == "__main__":
    main()
