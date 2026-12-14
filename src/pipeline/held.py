"""
A photo waiting for Sanal's check of its black reflections keeps what the
worker already worked out: the retouched picture, the product mask and the
outlines found. The pop-up then opens at once instead of redoing the whole
edit (about 2 s a photo). Temporary: forgotten when the photo is finished.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import cv2
import numpy as np

MAX_OUTLINES = 8  # one bit each in the packed mask picture


def _stem(folder: Path, raw: Path) -> Path:
    return folder / hashlib.sha1(str(raw).encode()).hexdigest()[:16]


def _png(path: Path, img: np.ndarray) -> None:
    ok, data = cv2.imencode(".png", img, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    if not ok:
        raise OSError(f"could not encode {path.name}")
    path.write_bytes(data.tobytes())


def save(folder: Path, raw: Path, canvas: np.ndarray, product: np.ndarray, size: float, found: list[dict]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    s = _stem(folder, raw)
    found = found[:MAX_OUTLINES]
    bits = np.zeros(product.shape, np.uint8)
    for i, f in enumerate(found):
        bits |= f["mask"].astype(np.uint8) << i
    _png(s.with_suffix(".png"), canvas)
    _png(s.with_suffix(".mask.png"), np.dstack([product, bits, np.zeros_like(bits)]))
    s.with_suffix(".json").write_text(json.dumps({"size": size, "found": [
        {"x": f["x"], "y": f["y"], "features": f["features"]} for f in found]}), encoding="utf-8")


def load(folder: Path, raw: Path):
    """(canvas, product, size, found) saved for this raw, or None."""
    s = _stem(folder, raw)
    try:
        canvas = cv2.imdecode(np.fromfile(str(s.with_suffix(".png")), np.uint8), cv2.IMREAD_COLOR)
        mask = cv2.imdecode(np.fromfile(str(s.with_suffix(".mask.png")), np.uint8), cv2.IMREAD_COLOR)
        meta = json.loads(s.with_suffix(".json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if canvas is None or mask is None:
        return None
    product, bits = np.ascontiguousarray(mask[..., 0]), mask[..., 1]
    found = [{"mask": (bits >> i) & 1 > 0, **m} for i, m in enumerate(meta["found"])]
    return canvas, product, float(meta["size"]), found


def forget(folder: Path, raw: Path) -> None:
    s = _stem(folder, raw)
    for suffix in (".png", ".mask.png", ".json"):
        s.with_suffix(suffix).unlink(missing_ok=True)


def clear(folder: Path) -> None:
    shutil.rmtree(folder, ignore_errors=True)
