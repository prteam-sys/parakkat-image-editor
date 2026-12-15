"""
Catalogue fidelity check.

Confirms the product in a newly-processed image still matches its
catalogue master -- same approach the team already uses for AI-generated
imagery (ORB keypoint geometry, since retouching/lighting changes pixel
values but not the product's physical shape). A pure pixel hash (pHash/SSIM
on raw pixels) is deliberately NOT used as the primary signal, because
legitimate retouching changes color/contrast enough to produce false
mismatches -- geometry is the more stable signal here.

Three signals, all computed in the master's frame after a RANSAC homography:
  - geometric matches: keypoint matches that agree with ONE homography
    (raw descriptor matches alone scored 300+ on completely wrong crops);
  - structural similarity, averaged over the master's product area only
    (a black backdrop is identical everywhere and inflated a whole-frame
    score);
  - coverage: share of the master's product silhouette the candidate
    covers. This is what catches a dropped piece -- one earring of a pair
    passed both other checks in the 2026-12-07 real-photo test. Measured on
    the product body only: how much floor reflection a final keeps varies
    (Sanal kept a flat ring's diamond reflections at full strength), and
    the reflection is not the product.

A failed check never blocks silently and never ships silently -- it always
routes to the exceptions queue (config.fidelity_check.action_on_fail).
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
from skimage.metrics import structural_similarity as ssim

from .align import floor_below_all_pieces, product_pieces, subject_mask


@dataclass
class FidelityResult:
    passed: bool
    good_matches: int
    ssim_on_matched_region: float
    coverage: float = 0.0
    notes: str = ""


def _orb_match(a_gray: np.ndarray, b_gray: np.ndarray):
    orb = cv2.ORB_create(nfeatures=1500)
    kp1, des1 = orb.detectAndCompute(a_gray, None)
    kp2, des2 = orb.detectAndCompute(b_gray, None)
    if des1 is None or des2 is None:
        return [], kp1, kp2
    bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    matches = bf.match(des1, des2)
    good = [m for m in matches if m.distance < 60]
    return good, kp1, kp2


def _body_mask(bgr: np.ndarray, cfg: dict) -> np.ndarray:
    """Product silhouette with any floor reflection cut off."""
    mask = subject_mask(bgr, cfg)
    floor = floor_below_all_pieces(bgr, product_pieces(mask, cfg))
    if floor is not None:
        mask[floor:] = 0
    return mask


def _to_master_scale(candidate: np.ndarray, master: np.ndarray) -> np.ndarray:
    """ORB is only partly scale-invariant; bring the candidate to roughly the
    master's resolution first (the engine's 2000px canvas vs a 1024px
    catalogue photo otherwise loses most matches)."""
    s = max(master.shape[:2]) / max(candidate.shape[:2])
    return cv2.resize(candidate, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else candidate


def check_against_master(candidate_bgr: np.ndarray, master_bgr: np.ndarray, cfg: dict,
                         subject: np.ndarray | None = None) -> FidelityResult:
    """`subject`: the candidate's piece as Sanal outlined it (else it is found here)."""
    fcfg = cfg["fidelity_check"]
    candidate_bgr = _to_master_scale(candidate_bgr, master_bgr)
    if subject is not None:
        subject = cv2.resize(subject, (candidate_bgr.shape[1], candidate_bgr.shape[0]), interpolation=cv2.INTER_NEAREST)

    a_gray = cv2.cvtColor(candidate_bgr, cv2.COLOR_BGR2GRAY)
    b_gray = cv2.cvtColor(master_bgr, cv2.COLOR_BGR2GRAY)
    h, w = b_gray.shape

    good, kp1, kp2 = _orb_match(a_gray, b_gray)
    n_geo, region_ssim, coverage = 0, 0.0, 0.0
    if len(good) >= 4:
        src_pts = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
        dst_pts = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
        H, inliers = cv2.findHomography(src_pts, dst_pts, cv2.RANSAC, 5.0)
        if H is not None:
            n_geo = int(inliers.sum())
            warped = cv2.warpPerspective(a_gray, H, (w, h))
            in_view = cv2.warpPerspective(np.full_like(a_gray, 255), H, (w, h)) > 0
            master_mask = _body_mask(master_bgr, cfg) > 0
            cand_mask = cv2.warpPerspective(_body_mask(candidate_bgr, cfg) if subject is None else subject, H, (w, h)) > 0
            region = master_mask & in_view
            if region.sum() > 0:
                _, smap = ssim(warped, b_gray, full=True, data_range=255)
                region_ssim = float(smap[region].mean())
                coverage = float((cand_mask & master_mask).sum() / master_mask.sum())

    fails = []
    if n_geo < fcfg["orb_min_good_matches"]:
        fails.append(f"too_few_keypoint_matches ({n_geo} < {fcfg['orb_min_good_matches']})")
    if region_ssim < fcfg["ssim_min_on_matched_region"]:
        fails.append(f"low_structural_similarity ({region_ssim:.2f} < {fcfg['ssim_min_on_matched_region']})")
    if coverage < fcfg["min_coverage_of_master"]:
        fails.append(f"product_partly_missing (covers {coverage:.0%} of catalogue photo, needs {fcfg['min_coverage_of_master']:.0%})")

    return FidelityResult(
        passed=not fails,
        good_matches=n_geo,
        ssim_on_matched_region=round(region_ssim, 3),
        coverage=round(coverage, 3),
        notes="; ".join(fails),
    )
