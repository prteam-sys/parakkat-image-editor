"""
Platform-size export. Takes the aligned+retouched master and produces every
size listed in config.export_sizes, named and filed per naming.py -- no
export is ever written with an ad-hoc name.
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from . import naming


def export_all(bgr: np.ndarray, sku: str, seq: str, output_root: Path, cfg: dict) -> list[Path]:
    written: list[Path] = []
    for stage, spec in cfg["export_sizes"].items():
        w, h = spec["size"]
        bg = spec.get("background", "white")
        fmt = spec["format"]
        quality = spec.get("quality", 90)

        canvas = _fit_to_size(bgr, w, h, bg)
        filename = naming.build_filename(sku, stage, seq, fmt)
        out_dir = output_root / stage
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / filename

        if fmt.lower() in ("jpg", "jpeg"):
            cv2.imwrite(str(out_path), canvas, [cv2.IMWRITE_JPEG_QUALITY, quality])
        elif fmt.lower() == "png":
            cv2.imwrite(str(out_path), canvas)
        else:
            raise ValueError(f"Unsupported export format in config: {fmt}")

        written.append(out_path)
    return written


def _fit_to_size(bgr: np.ndarray, target_w: int, target_h: int, background: str) -> np.ndarray:
    h, w = bgr.shape[:2]
    scale = min(target_w / w, target_h / h)
    new_w, new_h = int(w * scale), int(h * scale)
    resized = cv2.resize(bgr, (new_w, new_h), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)

    fill = (255, 255, 255) if background == "white" else (0, 0, 0)
    canvas = np.full((target_h, target_w, 3), fill, dtype=np.uint8)
    ox, oy = (target_w - new_w) // 2, (target_h - new_h) // 2
    canvas[oy:oy + new_h, ox:ox + new_w] = resized
    return canvas
