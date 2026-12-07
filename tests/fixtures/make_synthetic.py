"""
Generates synthetic "product photos" for testing, since Sanal's real library
isn't accessible from this cloud session. These are deliberately crude
(a rotated gold-colored blob with a dark "reflection" patch on a white
background) -- good enough to exercise every code path (alignment, deep-
black lifting, export sizes, fidelity matching) without needing real data.
Real calibration still has to happen against Sanal's actual library before
ship -- see calibration/README notes in the final report.
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


def make_product_image(
    *, size=(1600, 1200), rotation_deg=6.0, reflection_strength=0.85, seed=0, shape="chain", background=250,
    floor_reflection=0.0, floor_shift=0,
) -> np.ndarray:
    """`shape` gives each fake SKU a genuinely different silhouette, not just
    a different color/seed -- a matching script that can't tell two
    differently-shaped products apart on synthetic data would be even less
    trustworthy on Sanal's real (also differently-shaped) jewellery, so the
    fixtures need real geometric variety to be a meaningful test at all."""
    rng = np.random.default_rng(seed)
    h, w = size[1], size[0]
    canvas = np.full((h, w, 3), background, dtype=np.uint8)  # 250 = near-white; 0 = Parakkat's black

    cx, cy = w // 2, h // 2
    overlay = canvas.copy()
    gold = (40, 170, 210)  # BGR, gold-ish

    if shape == "chain":
        # A row of linked circles -- long and horizontal.
        for i in range(7):
            offset = int(np.sin(i * 1.3) * 40)
            cv2.circle(overlay, (cx - 240 + i * 80, cy + offset), 45, gold, -1)
    elif shape == "idol":
        # A tall, narrow pyramid-ish silhouette (temple-idol pendant).
        pts = np.array([
            [cx, cy - 260], [cx - 150, cy + 60], [cx - 190, cy + 260],
            [cx + 190, cy + 260], [cx + 150, cy + 60],
        ], dtype=np.int32)
        cv2.fillPoly(overlay, [pts], gold)
        cv2.circle(overlay, (cx, cy - 150), 55, gold, -1)
    elif shape == "pendant":
        # A diamond/rhombus silhouette with a small loop at the top.
        pts = np.array([
            [cx, cy - 220], [cx + 220, cy], [cx, cy + 220], [cx - 220, cy],
        ], dtype=np.int32)
        cv2.fillPoly(overlay, [pts], gold)
        cv2.circle(overlay, (cx, cy - 250), 40, gold, -1)
    elif shape == "earrings":
        # Two separate pieces side by side (a pair) -- the crop must keep both.
        # Filigree-like dots give keypoint matching real detail to grip, like
        # real gold has; smooth blobs gave ~6 matches and a check that passed
        # or failed by platform. Same seed -> same pattern on raw and master.
        tex = np.random.default_rng(seed + 100)
        for ex in (cx - 200, cx + 200):
            cv2.circle(overlay, (ex, cy - 150), 35, gold, -1)
            cv2.ellipse(overlay, (ex, cy + 40), (90, 150), 0, 0, 360, gold, -1)
            for _ in range(120):
                x, y = int(tex.integers(ex - 65, ex + 65)), int(tex.integers(cy - 90, cy + 170))
                cv2.circle(overlay, (x, y), int(tex.integers(3, 8)), (20, 90, 120), -1)
    else:
        raise ValueError(f"unknown synthetic shape: {shape}")
    canvas = overlay

    # Deep-black "camera reflection" patch within the subject.
    refl_center = (cx - 60, cy - 40)
    refl_color = (int(10 * (1 - reflection_strength)),) * 3
    cv2.ellipse(canvas, refl_center, (70, 30), 20, 0, 360, refl_color, -1)

    if floor_reflection:
        # Neuroviz's glossy floor: a dimmer upside-down copy of the product's
        # base below it, fading with distance. floor_shift moves the product
        # down so the reflection can run off the bottom edge.
        canvas = np.roll(canvas, floor_shift, axis=0)
        ys = np.nonzero((np.abs(canvas.astype(np.int16) - background).sum(2) > 60).any(1))[0]
        base = int(ys.max()) + 1
        reach = min(base - int(ys.min()), h - base)
        fade = floor_reflection * np.linspace(1, 0.3, reach)[:, None, None]
        mirrored = canvas[base - reach:base][::-1].astype(np.float32)
        canvas[base:base + reach] = np.clip(background + (mirrored - background) * fade, 0, 255).astype(np.uint8)

    # Slight noise so it's not perfectly flat (more realistic for the subject mask).
    noise = rng.normal(0, 3, canvas.shape).astype(np.int16)
    canvas = np.clip(canvas.astype(np.int16) + noise, 0, 255).astype(np.uint8)

    # Rotate the whole canvas slightly (simulates Sanal's "set the alignment" step being needed).
    M = cv2.getRotationMatrix2D((w / 2, h / 2), rotation_deg, 1.0)
    rotated = cv2.warpAffine(canvas, M, (w, h), borderMode=cv2.BORDER_CONSTANT, borderValue=(background,) * 3)
    return rotated


def write_fixture_set(out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    skus = [("PCH59", "chain"), ("PCH60", "pendant"), ("IDL12", "idol")]
    for i, (sku, shape) in enumerate(skus):
        raw = make_product_image(rotation_deg=4 + i * 3, reflection_strength=0.8 + i * 0.05, seed=i, shape=shape)
        cv2.imwrite(str(out_dir / f"{sku}__raw__01.jpg"), raw, [cv2.IMWRITE_JPEG_QUALITY, 95])

        # A "catalogue master" = same product, already finished (straight, no reflection, slight crop).
        master = make_product_image(rotation_deg=0, reflection_strength=0.0, seed=i, shape=shape)
        master = master[150:1050, 350:1250]  # pre-cropped, like a real catalogue shot
        cv2.imwrite(str(out_dir / f"{sku}_master.jpg"), master, [cv2.IMWRITE_JPEG_QUALITY, 95])


if __name__ == "__main__":
    write_fixture_set(Path(__file__).parent / "generated")
    print("Synthetic fixtures written to tests/fixtures/generated/")
