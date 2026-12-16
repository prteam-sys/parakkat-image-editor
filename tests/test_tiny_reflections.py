"""0.16.1: minute black reflections (a few pixels across) can be picked by a tap, a loop and paint, and are rebuilt well.
Before, a tap on anything under ~6 px said "that isn't a black reflection", a loop under ~5 px the same, and a painted
dot under ~0.4% of the piece was refused as too small."""

import json
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from image_engine import touchup  # noqa: E402

CFG = json.load(open(ROOT / "config" / "settings.default.json", encoding="utf-8"))
TCFG, LCFG = CFG["touchup"], CFG["retouch"]["reflection_lift"]
SIZE = 760


def _piece(diameters, black=0.93, h=900, w=900):
    """A shaded gold disc with round black reflections of the given diameters (px), soft-edged like the real ones."""
    gold = np.array([40, 170, 210], np.float32)
    yy, xx = np.mgrid[:h, :w]
    disc = (yy - h // 2) ** 2 + (xx - w // 2) ** 2 < (0.42 * h) ** 2
    img = np.zeros((h, w, 3), np.float32)
    img[disc] = (gold * (0.75 + 0.25 * (xx / w))[..., None])[disc]
    refl, spots = np.zeros((h, w), np.float32), []
    for i, d in enumerate(diameters):
        cx, cy = 180 + (i % 4) * 180, 240 + (i // 4) * 220
        m = np.zeros((h, w), np.float32)
        cv2.circle(m, (cx, cy), max(1, d // 2), 1, -1)
        refl = np.maximum(refl, cv2.GaussianBlur(m, (0, 0), max(0.6, d / 8)))
        spots.append((cx, cy, d))
    return (img * (1 - black * refl[..., None])).astype(np.uint8), disc.astype(np.uint8) * 255, spots


def _lab_L(img):
    return cv2.cvtColor(img.astype(np.float32) / 255, cv2.COLOR_BGR2LAB)[..., 0]


@pytest.mark.parametrize("d", [3, 4, 6, 8, 12])
def test_a_minute_black_can_be_picked_by_a_tap_a_loop_and_paint_and_is_rebuilt(d):
    img, product, spots = _piece([d])
    cx, cy, _ = spots[0]
    for dx, dy in ((0, 0), (2, 1)):  # a tap a little off the middle still finds it
        mask, why = touchup.select_reflection(img, product, SIZE, cx + dx, cy + dy, TCFG, LCFG)
        assert mask is not None, (d, "tap", why)
        assert mask[cy, cx] and mask.sum() < 40 * d * d, "its own outline, not the whole piece"
    loop = np.zeros(product.shape, np.uint8)
    cv2.circle(loop, (cx, cy), max(6, d), 1, -1)
    assert touchup.select_in_outline(img, product, SIZE, loop > 0, TCFG, LCFG)[0] is not None, (d, "loop")
    paint = np.zeros(product.shape, np.uint8)
    cv2.circle(paint, (cx, cy), max(1, d // 2 + 1), 1, -1)
    mask, why = touchup.select_in_outline(img, product, SIZE, paint > 0, TCFG, LCFG, exact=True)
    assert mask is not None and mask[cy, cx], (d, "paint", why)
    out = touchup.fill_reflection(img, mask, product, SIZE, TCFG, LCFG)
    L, Lo = _lab_L(img), _lab_L(out)
    ring = cv2.dilate(mask.astype(np.uint8), np.ones((15, 15), np.uint8)) > 0
    ring &= ~(cv2.dilate(mask.astype(np.uint8), np.ones((7, 7), np.uint8)) > 0)
    assert Lo[mask].mean() > 0.85 * L[ring].mean(), "rebuilt in the gold around it"


def test_ordinary_gold_and_faint_shading_are_not_taken_for_a_reflection_but_a_medium_dark_pinpoint_is_pickable():
    img, product, spots = _piece([])
    assert touchup.select_reflection(img, product, SIZE, 450, 450, TCFG, LCFG)[1] == "not_dark"
    faint, fprod, fspots = _piece([6], black=0.12)  # a shade only a little darker than the metal: not a black
    mask, why = touchup.select_reflection(faint, fprod, SIZE, fspots[0][0], fspots[0][1], TCFG, LCFG)
    assert mask is None and why == "not_dark", why
    mid, mprod, mspots = _piece([6], black=0.5)  # clearly darker than the gold around it, though not black: the automatic healing leaves it, he can pick it
    assert touchup.select_reflection(mid, mprod, SIZE, mspots[0][0], mspots[0][1], TCFG, LCFG)[0] is not None


def test_the_automatic_finder_keeps_to_what_it_was_tuned_on():
    img, product, spots = _piece([3, 4, 6, 8, 12, 16, 24, 40])
    found = touchup.find_reflections(img, product, SIZE, TCFG, LCFG)
    got = {d for cx, cy, d in spots if any(f["mask"][cy - 2:cy + 3, cx - 2:cx + 3].any() for f in found)}
    assert got == {16, 24, 40}, got  # specks under that are healed by the pipeline or picked by hand: never listed by themselves


@pytest.mark.parametrize("black", [0.55, 0.93])
@pytest.mark.parametrize("d", [4, 6, 8, 12])
def test_a_minute_black_leaves_no_faint_ring_behind(d, black):
    """The soft skirt of a pinpoint is as wide as the dot: it goes with it, or a dim ring is left in the gold."""
    img, product, spots = _piece([d], black=black)
    cx, cy, _ = spots[0]
    yy, xx = np.mgrid[:product.shape[0], :product.shape[1]]
    r2 = (xx - cx) ** 2 + (yy - cy) ** 2
    disc, ring = r2 <= max(8, 2 * d) ** 2, (r2 > (max(8, 2 * d) + 2) ** 2) & (r2 <= (max(8, 2 * d) + 8) ** 2)
    paint = np.zeros(product.shape, np.uint8)
    cv2.circle(paint, (cx, cy), max(1, d // 2 + 1), 1, -1)
    loop = np.zeros(product.shape, np.uint8)
    cv2.circle(loop, (cx, cy), max(6, d), 1, -1)
    masks = {"tap": touchup.select_reflection(img, product, SIZE, cx, cy, TCFG, LCFG)[0],
             "loop": touchup.select_in_outline(img, product, SIZE, loop > 0, TCFG, LCFG)[0],
             "paint": touchup.select_in_outline(img, product, SIZE, paint > 0, TCFG, LCFG, exact=True)[0]}
    L = _lab_L(img)
    for how, mask in masks.items():
        assert mask is not None, how
        Lo = _lab_L(touchup.fill_reflection(img, mask, product, SIZE, TCFG, LCFG))
        ref = np.median(Lo[ring])
        assert (ref - Lo[disc].min()) < 0.10 * (ref - L[disc].min()), (how, ref - Lo[disc].min(), ref - L[disc].min())


def test_a_pinpoint_tap_is_judged_against_the_metal_around_it_and_never_floods_a_shaded_area():
    """A tap on a broad dark shade (engraving, a shadow) must be refused, not outline half the piece; a speck inside
    such a shade is still outlined as itself, not as the whole shade."""
    img, product, spots = _piece([6], black=0.93)
    cx, cy, _ = spots[0]
    yy, xx = np.mgrid[:img.shape[0], :img.shape[1]]
    shade = np.exp(-(((xx - 600) ** 2 + (yy - 520) ** 2) / (2 * 45.0 ** 2))).astype(np.float32)
    shaded = (img.astype(np.float32) * (1 - 0.5 * shade[..., None])).astype(np.uint8)
    mask, why = touchup.select_reflection(shaded, product, SIZE, 600, 520, TCFG, LCFG)
    assert mask is None or mask.sum() < 40 * 40, "a broad shade is not a pinpoint"
    cv2.circle(shaded, (610, 520), 2, (10, 45, 55), -1)  # a real speck sitting in the shade
    mask, why = touchup.select_reflection(shaded, product, SIZE, 610, 520, TCFG, LCFG)
    assert mask is not None and mask[520, 610] and mask.sum() < 40 * 40, why
