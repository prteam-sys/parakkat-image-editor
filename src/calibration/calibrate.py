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
from pathlib import Path

import cv2
import numpy as np
from skimage.metrics import structural_similarity as ssim

from image_engine import retouch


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
    cfg["calibration"]["last_calibrated"] = __import__("datetime").datetime.utcnow().isoformat() + "Z"
    cfg["calibration"]["calibrated_against_library_count"] = result.n_pairs_used
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(cfg, indent=2))
