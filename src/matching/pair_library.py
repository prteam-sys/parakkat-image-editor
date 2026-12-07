"""
One-time cleanup pass for Sanal's EXISTING library, where raw and finished
images aren't linked by filename or SKU.

Pixel/color hashing (pHash, SSIM on raw pixels) is deliberately NOT used
here -- retouching intentionally changes color and contrast, so the same
physical product can look quite different pixel-for-pixel between its raw
and finished versions. What survives retouching is the product's physical
GEOMETRY (shape, keypoint layout), so this uses the same ORB keypoint
matching as the live fidelity-check (image_engine/fidelity.py) -- one
matching approach, reused, not two things to maintain.

Output: a pairs.json manifest of {raw, final, confidence} plus an
`ambiguous` list that needs a human yes/no -- this never silently
guesses a low-confidence pair into the calibration library.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, asdict
from pathlib import Path

import cv2
import numpy as np

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}


@dataclass
class CandidatePair:
    raw: str
    final: str
    good_matches: int
    confidence: float


def _orb_descriptor(path: Path, orb: cv2.ORB):
    img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None, None
    # Downscale for speed -- geometry matching doesn't need full resolution.
    h, w = img.shape
    scale = 800 / max(h, w) if max(h, w) > 800 else 1.0
    if scale != 1.0:
        img = cv2.resize(img, (int(w * scale), int(h * scale)))
    kp, des = orb.detectAndCompute(img, None)
    return kp, des


def _match_score(des_a, des_b) -> int:
    if des_a is None or des_b is None:
        return 0
    bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    matches = bf.match(des_a, des_b)
    return sum(1 for m in matches if m.distance < 60)


def build_pairs(
    raw_dir: Path,
    final_dir: Path,
    *,
    high_confidence_threshold: int = 40,
    ambiguous_threshold: int = 15,
) -> dict:
    """For every raw image, finds the best-matching final image by keypoint
    overlap. O(n*m) -- fine for a library in the hundreds; for a much
    larger backlog this would need a coarse pre-filter (e.g. perceptual
    hash bucketing first), flagged here rather than built pre-emptively."""
    orb = cv2.ORB_create(nfeatures=1000)

    raw_files = sorted(p for p in raw_dir.iterdir() if p.suffix.lower() in IMAGE_EXTENSIONS)
    final_files = sorted(p for p in final_dir.iterdir() if p.suffix.lower() in IMAGE_EXTENSIONS)

    final_descriptors = {}
    for f in final_files:
        kp, des = _orb_descriptor(f, orb)
        final_descriptors[f] = des

    confirmed: list[CandidatePair] = []
    ambiguous: list[CandidatePair] = []
    unmatched: list[str] = []

    for r in raw_files:
        _, des_r = _orb_descriptor(r, orb)
        scores = []
        for f, des_f in final_descriptors.items():
            scores.append((f, _match_score(des_r, des_f)))
        scores.sort(key=lambda t: t[1], reverse=True)

        if not scores or scores[0][1] < ambiguous_threshold:
            unmatched.append(str(r))
            continue

        best_file, best_score = scores[0]
        second_score = scores[1][1] if len(scores) > 1 else 0
        # Confident if the top match clears the high bar AND clearly beats
        # the runner-up (otherwise two similar-looking products could be
        # confused with each other).
        is_confident = best_score >= high_confidence_threshold and best_score > second_score * 1.5
        confidence = min(1.0, best_score / 100.0)

        pair = CandidatePair(raw=str(r), final=str(best_file), good_matches=best_score, confidence=round(confidence, 3))
        (confirmed if is_confident else ambiguous).append(pair)

    return {
        "confirmed": [asdict(p) for p in confirmed],
        "ambiguous": [asdict(p) for p in ambiguous],
        "unmatched_raw": unmatched,
        "summary": {
            "raw_total": len(raw_files),
            "final_total": len(final_files),
            "confirmed": len(confirmed),
            "ambiguous": len(ambiguous),
            "unmatched": len(unmatched),
        },
    }


def write_manifest(result: dict, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2))


def apply_human_confirmations(manifest_path: Path, confirmations: dict[str, bool]) -> dict:
    """confirmations: {raw_path: True/False} for entries in `ambiguous`.
    Moves yes-confirmed pairs into `confirmed`, drops no's. This is what
    Sanal's quick yes/no pass (in the app UI) calls."""
    manifest = json.loads(manifest_path.read_text())
    still_ambiguous = []
    for pair in manifest["ambiguous"]:
        decision = confirmations.get(pair["raw"])
        if decision is True:
            manifest["confirmed"].append(pair)
        elif decision is False:
            manifest["unmatched_raw"].append(pair["raw"])
        else:
            still_ambiguous.append(pair)
    manifest["ambiguous"] = still_ambiguous
    manifest["summary"]["confirmed"] = len(manifest["confirmed"])
    manifest["summary"]["ambiguous"] = len(manifest["ambiguous"])
    write_manifest(manifest, manifest_path)
    return manifest
