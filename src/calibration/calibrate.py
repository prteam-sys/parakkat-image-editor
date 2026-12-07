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
     - tone curve: raw lightness -> his lightness, median per level;
     - saturation: ratio of his colour strength to the raw's;
     - reflection: brightness he keeps below the floor, by distance
       (reported for a human to compare with config.retouch.reflection_fade).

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

KNOTS = [0, 32, 64, 96, 128, 160, 192, 224, 255]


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


def _chroma(lab: np.ndarray) -> np.ndarray:
    return np.hypot(lab[:, 1] - 128, lab[:, 2] - 128)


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
    # Inner body only: registration is good to a pixel or two, edges aren't.
    inner = cv2.erode(body.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0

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
        "raw": lab_r[inner], "final": lab_f[inner], "reflection": kept,
    }


def fit_retouch(samples: list[dict]) -> tuple[list[int], float]:
    """Tone curve knots (median of his lightness per raw level) and chroma scale."""
    x = np.concatenate([s["raw"][:, 0] for s in samples])
    y = np.concatenate([s["final"][:, 0] for s in samples])
    out = []
    for k in KNOTS:
        sel = np.abs(x - k) < 12
        out.append(int(round(float(np.median(y[sel])))) if sel.sum() > 300 else k)
    out = np.maximum.accumulate(out).tolist()  # a curve must never run backwards
    cr = np.concatenate([_chroma(s["raw"]) for s in samples])
    cf = np.concatenate([_chroma(s["final"]) for s in samples])
    return out, round(float(np.median(cf) / max(1e-3, np.median(cr))), 3)


def _error(samples: list[dict], knots: list[int] | None, chroma: float) -> dict:
    """Mean distance from his finals on product pixels (lightness, colour)."""
    eL = eC = n = 0.0
    for s in samples:
        r = s["raw"].copy()
        if knots is not None:
            r[:, 0] = np.interp(r[:, 0], KNOTS, knots)
            r[:, 1:] = 128 + (r[:, 1:] - 128) * chroma
        eL += np.abs(r[:, 0] - s["final"][:, 0]).sum()
        eC += np.abs(r[:, 1:] - s["final"][:, 1:]).sum() / 2
        n += len(r)
    return {"lightness": round(float(eL / n), 2), "colour": round(float(eC / n), 2)}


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
        knots, chroma = fit_retouch(samples)
        num = np.sum([[k[0] for k in s["reflection"]] for s in samples], 0)
        den = np.sum([[k[1] for k in s["reflection"]] for s in samples], 0)
        proposed["alignment"] = {"target_fill_ratio": round(float(np.median(fills)), 3)}
        proposed["retouch"] = {"tone_curve": {"input": KNOTS, "output": knots}, "chroma_scale": chroma}
        report.update({
            "body_fill": {"median": proposed["alignment"]["target_fill_ratio"],
                          "min": round(min(fills), 3), "max": round(max(fills), 3)},
            "body_centre_median": [round(float(v), 3) for v in np.median([s["centre"] for s in samples], 0)],
            "tone_curve": proposed["retouch"]["tone_curve"], "chroma_scale": chroma,
            "error_vs_finals_as_is": _error(samples, None, 1.0),
            "error_vs_finals_with_fit": _error(samples, knots, chroma),
            "reflection_brightness_kept_by_distance": {
                f"{i * 0.025:.3f}": round(float(n / d), 2) for i, (n, d) in enumerate(zip(num, den)) if d > 0},
            "note": "error_with_fit is measured on the same pairs it was fitted on; "
                    "check a held-out product before shipping.",
        })
    (out_dir / "calibration_report.json").write_text(json.dumps(report, indent=2))
    (out_dir / "proposed_settings.local.json").write_text(json.dumps(proposed, indent=2))
    return report
