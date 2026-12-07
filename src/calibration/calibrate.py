"""
Calibration: turns the paired raw/final library into real config values,
instead of guessed defaults.

Two passes, deliberately kept separate:

1. QUALITATIVE (Claude, one-time/periodic, Sanal's own seat -- see
   claude_review_prompt.md): looks at a sample of pairs and writes out in
   plain language what it sees Sanal doing differently by product category
   (chains vs. idols vs. bridal pieces often reflect very differently).
   This narrows the search space for pass 2 and catches things a pure
   metric would miss (e.g. "idols get almost no shadow lift, chains get a
   lot").

2. QUANTITATIVE (this module, classical, zero-cost, runs locally): grid
   search over candidate parameter values, scored by how close the engine's
   output lands to Sanal's ACTUAL finished image for each pair in the
   library -- not a guess, a direct comparison. Picks the best-scoring
   parameter set.

Both feed the same config file. Nothing here is a trained model; every
resulting number is a plain value in settings.local.json that a human (or
Sanal's Claude, proposing a diff) can read and hand-edit afterward.
"""

from __future__ import annotations

import itertools
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
from skimage.metrics import structural_similarity as ssim

from image_engine import align, retouch
from matching.pair_library import build_pairs, write_manifest


@dataclass
class CalibrationResult:
    best_params: dict
    best_score: float
    n_pairs_used: int
    per_candidate_scores: list[dict]


def _score_params(pairs: list[tuple[np.ndarray, np.ndarray]], shadow_params: dict, base_cfg: dict) -> float:
    """Runs the retouch step with candidate params on each raw image,
    compares to the corresponding real finished image via SSIM. Higher is
    better. Images are expected pre-aligned to the same canvas size already
    (the pairing step should align both sides before calibration runs)."""
    cfg = json.loads(json.dumps(base_cfg))  # cheap deep copy
    cfg["retouch"]["shadow_recovery"].update(shadow_params)

    scores = []
    for raw_bgr, final_bgr in pairs:
        result = retouch.smooth_reflections(raw_bgr, cfg)
        a = cv2.cvtColor(result.image, cv2.COLOR_BGR2GRAY)
        b = cv2.cvtColor(final_bgr, cv2.COLOR_BGR2GRAY)
        if a.shape != b.shape:
            b = cv2.resize(b, (a.shape[1], a.shape[0]))
        scores.append(ssim(a, b))
    return float(np.mean(scores)) if scores else 0.0


def calibrate_retouch(
    pairs: list[tuple[np.ndarray, np.ndarray]],
    base_cfg: dict,
    *,
    black_point_candidates=(10, 14, 18, 22, 26),
    lift_strength_candidates=(0.2, 0.3, 0.4, 0.5, 0.6),
) -> CalibrationResult:
    """Grid search -- deliberately simple over a clever optimizer. ~25
    combinations on a library of tens-to-low-hundreds of pairs runs in
    seconds on a laptop CPU; readability and auditability matter more here
    than search efficiency, and someone should be able to read this
    function in five minutes a year from now."""
    scored = []
    for bp, strength in itertools.product(black_point_candidates, lift_strength_candidates):
        params = {"black_point_target": bp, "lift_strength": strength}
        score = _score_params(pairs, params, base_cfg)
        scored.append({"params": params, "score": round(score, 4)})

    scored.sort(key=lambda r: r["score"], reverse=True)
    best = scored[0]

    return CalibrationResult(
        best_params=best["params"],
        best_score=best["score"],
        n_pairs_used=len(pairs),
        per_candidate_scores=scored,
    )


def write_calibrated_config(base_cfg_path: Path, result: CalibrationResult, out_path: Path) -> None:
    cfg = json.loads(base_cfg_path.read_text())
    cfg["retouch"]["shadow_recovery"].update(result.best_params)
    cfg["calibration"]["last_calibrated"] = datetime.now(timezone.utc).isoformat()
    cfg["calibration"]["calibrated_against_library_count"] = result.n_pairs_used
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(cfg, indent=2))


def _fill_ratio(bgr: np.ndarray, cfg: dict) -> float | None:
    """How much of the frame the product's longer side fills in a finished photo."""
    pieces = align.product_pieces(align.subject_mask(bgr, cfg), cfg)
    if not pieces:
        return None
    _, _, w, h = cv2.boundingRect(np.vstack(pieces))
    return max(w / bgr.shape[1], h / bgr.shape[0])


def run_calibration(raw_dir: Path, final_dir: Path, base_cfg: dict, out_dir: Path) -> dict:
    """The whole quantitative pass in one call, from two folders of photos
    (Neuroviz raws, Sanal's finished edits; any names):
      1. pair raw<->final by product geometry -> pairs.json (ambiguous pairs
         are listed for a human yes/no and NOT used);
      2. measure Sanal's framing from his finals -> target_fill_ratio;
      3. align both sides of every confirmed pair onto the same canvas, then
         grid-search the retouch parameters against his finals.
    Writes pairs.json, calibration_report.json and proposed_settings.local.json
    (only the changed values -- review it, then copy it to
    ~/ParakkatImageEditor/settings.local.json or into the shipped defaults)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    pairs = build_pairs(raw_dir, final_dir)
    write_manifest(pairs, out_dir / "pairs.json")

    fills = [f for f in (_fill_ratio(cv2.imread(p["final"]), base_cfg) for p in pairs["confirmed"]) if f]
    cfg = json.loads(json.dumps(base_cfg))
    if fills:
        cfg["alignment"]["target_fill_ratio"] = round(float(np.median(fills)), 3)

    aligned = []
    for p in pairs["confirmed"]:
        raw, final = cv2.imread(p["raw"]), cv2.imread(p["final"])
        if raw is None or final is None:
            continue
        a_raw, a_final = align.align_and_crop(raw, cfg), align.align_and_crop(final, cfg)
        if a_raw.confidence > 0 and a_final.confidence > 0:
            # ponytail: grid search at 1000px for ~4x speed; mask_feather_px then acts
            # about 2x wider than at full size. Search at full size if feather gets tuned.
            small = lambda im: cv2.resize(im, (1000, 1000), interpolation=cv2.INTER_AREA)
            aligned.append((small(a_raw.image), small(a_final.image)))

    result = calibrate_retouch(aligned, cfg) if aligned else None
    proposed = {
        "alignment": {"target_fill_ratio": cfg["alignment"]["target_fill_ratio"]},
        "calibration": {"last_calibrated": datetime.now(timezone.utc).isoformat(),
                        "calibrated_against_library_count": len(aligned)},
    }
    if result:
        proposed["retouch"] = {"shadow_recovery": result.best_params}
    report = {
        "pairing": pairs["summary"],
        "ambiguous_pairs_need_a_yes_or_no": pairs["ambiguous"],
        "finished_photo_fill_ratios": {"n": len(fills), "median": proposed["alignment"]["target_fill_ratio"],
                                        "min": min(fills, default=None), "max": max(fills, default=None)},
        "retouch_grid": None if result is None else {"best": result.best_params, "best_ssim": result.best_score,
                                                     "all": result.per_candidate_scores},
        "enough_pairs": len(aligned) >= base_cfg["calibration"]["min_pairs_recommended"],
    }
    (out_dir / "calibration_report.json").write_text(json.dumps(report, indent=2))
    (out_dir / "proposed_settings.local.json").write_text(json.dumps(proposed, indent=2))
    return report
