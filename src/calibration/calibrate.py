"""
Calibration: turns paired Neuroviz raws + Sanal's finished edits into
config values, instead of guessed defaults.

Two passes, deliberately kept separate:

1. QUALITATIVE (Claude, one-time/periodic -- see claude_review_prompt.md):
   look at pairs and say in plain words what Sanal does. That is how the
   first pass (2026-12-07, 13 pairs) found that his visible edit is the
   floor reflection, not the deep-black patches this module used to tune.

2. QUANTITATIVE (this module, classical, zero-cost, local): register each
   raw onto its final pixel-for-pixel (ORB keypoints + RANSAC homography;
   aligning both sides independently left them a few pixels apart, which
   swamped the signal), then read his edit straight off the pixel pairs:
     - framing: how big and where his finished product body sits;
     - reflection: brightness he keeps below the floor, by distance
       (reported for a human to compare with config.retouch.reflection_fade).
   His colour changes (~14% less saturation, a tone curve) are no longer
   measured or copied: the owner ruled (2026-12-07) that the product's
   colour must stay as shot.

Nothing here is a trained model; every number lands in a plain JSON file a
person can read and hand-edit.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

from image_engine import align
from matching.pair_library import build_pairs, write_manifest

def register(raw: np.ndarray, final: np.ndarray, min_inliers: int = 100) -> np.ndarray | None:
    """Homography taking raw pixels onto the final's, or None if unsure."""
    orb = cv2.ORB_create(4000)
    gray = lambda im: cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
    k1, d1 = orb.detectAndCompute(gray(raw), None)
    k2, d2 = orb.detectAndCompute(gray(final), None)
    if d1 is None or d2 is None:
        return None
    m = [x for x in cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(d1, d2) if x.distance < 60]
    if len(m) < min_inliers:
        return None
    H, inl = cv2.findHomography(np.float32([k1[x.queryIdx].pt for x in m]),
                                np.float32([k2[x.trainIdx].pt for x in m]), cv2.RANSAC, 3.0)
    return H if H is not None and int(inl.sum()) >= min_inliers else None


def measure_pair(raw: np.ndarray, final: np.ndarray, cfg: dict) -> dict | None:
    """Everything one pair says about Sanal's edit, in the final's frame."""
    H = register(raw, final)
    if H is None:
        return None
    h, w = final.shape[:2]
    warped = cv2.warpPerspective(raw, H, (w, h), flags=cv2.INTER_AREA)
    lab_r = cv2.cvtColor(warped, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab_f = cv2.cvtColor(final, cv2.COLOR_BGR2LAB).astype(np.float32)
    mask = align.subject_mask(final, cfg)
    ys, xs = np.nonzero(mask)
    if len(ys) == 0:
        return None
    floor = align.find_floor_line(final, mask) or int(ys.max()) + 1
    body = mask > 0
    body[floor:] = False
    bys, bxs = np.nonzero(body)
    body_h = floor - int(bys.min())

    # Reflection: share of the raw's brightness above the backdrop he keeps.
    bg = float(np.median(lab_f[:12, :, 0]))
    raw_refl = align.subject_mask(warped, cfg) > 0
    kept = []
    for i in range(16):
        r0, r1 = floor + int(i * 0.025 * body_h), floor + int((i + 1) * 0.025 * body_h)
        sel = raw_refl[r0:r1] & (lab_r[r0:r1, :, 0] > bg + 20)
        num, den = (lab_f[r0:r1, :, 0][sel] - bg).sum(), (lab_r[r0:r1, :, 0][sel] - bg).sum()
        kept.append((float(num), float(den)))

    return {
        "fill": max(bxs.max() - bxs.min(), body_h) / min(h, w),
        "centre": ((bxs.max() + bxs.min()) / 2 / w, (floor + bys.min()) / 2 / h),
        "reflection": kept,
    }


def run_calibration(raw_dir: Path, final_dir: Path, base_cfg: dict, out_dir: Path) -> dict:
    """The whole quantitative pass from two folders (any file names).
    Writes pairs.json, calibration_report.json and proposed_settings.local.json
    (only the changed values -- review, then copy into
    ~/ParakkatImageEditor/settings.local.json or the shipped defaults)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    pairs = build_pairs(raw_dir, final_dir)
    write_manifest(pairs, out_dir / "pairs.json")

    samples, skipped = [], []
    for p in pairs["confirmed"]:
        raw, final = cv2.imread(p["raw"]), cv2.imread(p["final"])
        s = None if raw is None or final is None else measure_pair(raw, final, base_cfg)
        (samples.append(s) if s else skipped.append(Path(p["final"]).name))

    now = datetime.now(timezone.utc).isoformat()
    report = {"pairing": pairs["summary"], "ambiguous_pairs_need_a_yes_or_no": pairs["ambiguous"],
              "pairs_used": len(samples), "pairs_not_registered": skipped,
              "enough_pairs": len(samples) >= base_cfg["calibration"]["min_pairs_recommended"]}
    proposed = {"calibration": {"last_calibrated": now, "calibrated_against_library_count": len(samples)}}
    if samples:
        fills = [s["fill"] for s in samples]
        num = np.sum([[k[0] for k in s["reflection"]] for s in samples], 0)
        den = np.sum([[k[1] for k in s["reflection"]] for s in samples], 0)
        proposed["alignment"] = {"target_fill_ratio": round(float(np.median(fills)), 3)}
        report.update({
            "body_fill": {"median": proposed["alignment"]["target_fill_ratio"],
                          "min": round(min(fills), 3), "max": round(max(fills), 3)},
            "body_centre_median": [round(float(v), 3) for v in np.median([s["centre"] for s in samples], 0)],
            "reflection_brightness_kept_by_distance": {
                f"{i * 0.025:.3f}": round(float(n / d), 2) for i, (n, d) in enumerate(zip(num, den)) if d > 0},
        })
    (out_dir / "calibration_report.json").write_text(json.dumps(report, indent=2))
    (out_dir / "proposed_settings.local.json").write_text(json.dumps(proposed, indent=2))
    return report
