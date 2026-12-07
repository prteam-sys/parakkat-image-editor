"""
Catalogue fidelity check.

Confirms the product in a newly-processed image still matches its
catalogue master -- same approach the team already uses for AI-generated
imagery (ORB keypoint geometry, since retouching/lighting changes pixel
values but not the product's physical shape). A pure pixel hash (pHash/SSIM
on raw pixels) is deliberately NOT used as the primary signal, because
legitimate retouching changes color/contrast enough to produce false
mismatches -- geometry is the more stable signal here.

A failed check never blocks silently and never ships silently -- it always
routes to the exceptions queue (config.fidelity_check.action_on_fail).
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
from skimage.metrics import structural_similarity as ssim


@dataclass
class FidelityResult:
    passed: bool
    good_matches: int
    ssim_on_matched_region: float
    notes: str = ""


def _orb_match(a_gray: np.ndarray, b_gray: np.ndarray):
    orb = cv2.ORB_create(nfeatures=1500)
    kp1, des1 = orb.detectAndCompute(a_gray, None)
    kp2, des2 = orb.detectAndCompute(b_gray, None)
    if des1 is None or des2 is None:
        return [], kp1, kp2
    bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    matches = bf.match(des1, des2)
    matches = sorted(matches, key=lambda m: m.distance)
    good = [m for m in matches if m.distance < 60]
    return good, kp1, kp2


def check_against_master(candidate_bgr: np.ndarray, master_bgr: np.ndarray, cfg: dict) -> FidelityResult:
    fcfg = cfg["fidelity_check"]

    a_gray = cv2.cvtColor(candidate_bgr, cv2.COLOR_BGR2GRAY)
    b_gray = cv2.cvtColor(master_bgr, cv2.COLOR_BGR2GRAY)

    good, kp1, kp2 = _orb_match(a_gray, b_gray)
    n_good = len(good)

    region_ssim = 0.0
    if n_good >= 4:
        src_pts = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
        dst_pts = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
        H, mask_h = cv2.findHomography(src_pts, dst_pts, cv2.RANSAC, 5.0)
        if H is not None:
            h, w = b_gray.shape
            warped = cv2.warpPerspective(a_gray, H, (w, h))
            valid = warped > 0
            if np.count_nonzero(valid) > (0.1 * w * h):
                region_ssim = float(ssim(warped[valid], b_gray[valid]))

    passed = (n_good >= fcfg["orb_min_good_matches"]) and (region_ssim >= fcfg["ssim_min_on_matched_region"])

    notes = ""
    if not passed:
        if n_good < fcfg["orb_min_good_matches"]:
            notes = f"too_few_keypoint_matches ({n_good} < {fcfg['orb_min_good_matches']})"
        else:
            notes = f"low_structural_similarity ({region_ssim:.2f} < {fcfg['ssim_min_on_matched_region']})"

    return FidelityResult(
        passed=passed,
        good_matches=n_good,
        ssim_on_matched_region=round(region_ssim, 3),
        notes=notes,
    )
