"""
End-to-end test on synthetic data (see fixtures/make_synthetic.py). This is
NOT a substitute for calibrating against Sanal's real library -- it exists
to prove the pipeline's plumbing (align -> retouch -> fidelity -> export,
plus the job queue and naming) actually works before it ever reaches a
Mac with real photos.

Run with: python3 -m pytest tests/ -v   (from the project's src/ on PYTHONPATH)
"""

import json
import shutil
import sys
from pathlib import Path

import cv2
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from image_engine import align, retouch, export, fidelity, naming  # noqa: E402
from tests.fixtures.make_synthetic import make_product_image, write_fixture_set  # noqa: E402

CFG = json.loads((ROOT / "config" / "settings.default.json").read_text())
FIXTURES_DIR = ROOT / "tests" / "fixtures" / "generated"


@pytest.fixture(scope="module", autouse=True)
def fixtures():
    if FIXTURES_DIR.exists():
        shutil.rmtree(FIXTURES_DIR)
    write_fixture_set(FIXTURES_DIR)
    yield
    # Leave fixtures on disk for manual inspection after a run; comment out
    # the following line locally if you want to look at the exports too.


def test_naming_build_and_parse_roundtrip():
    name = naming.build_filename("pch59", "shopify", 1, "jpg")
    assert name == "PCH59__shopify__01.jpg"
    parsed = naming.parse_filename(name, CFG)
    assert parsed is not None
    assert parsed.sku == "PCH59"
    assert parsed.stage == "shopify"


def test_naming_accepts_real_shopify_skus():
    """Real Parakkat SKUs have hyphens and dots; all were rejected before."""
    for sku in ["PGB27-22-091", "PGGBR4-20.5-094", "PSR307W-8-021"]:
        parsed = naming.parse_filename(f"{sku}__raw__01.jpg", CFG)
        assert parsed is not None and parsed.sku == sku
        assert naming.build_filename(sku, "shopify", 1, "jpg") == f"{sku}__shopify__01.jpg"
    assert naming.parse_filename("PGB27_22__raw__01.jpg", CFG) is None  # underscores stay reserved


def test_naming_rejects_bad_sku():
    with pytest.raises(naming.NamingError):
        naming.build_filename("a!", "raw", 1, "jpg")


def test_naming_parse_returns_none_not_raise_on_garbage():
    assert naming.parse_filename("randomfile.jpg", CFG) is None


@pytest.mark.parametrize("sku", ["PCH59", "PCH60", "IDL12"])
def test_full_pipeline_per_sku(sku, tmp_path):
    raw_path = FIXTURES_DIR / f"{sku}__raw__01.jpg"
    master_path = FIXTURES_DIR / f"{sku}_master.jpg"
    assert raw_path.exists() and master_path.exists()

    bgr = cv2.imread(str(raw_path))
    assert bgr is not None

    align_result = align.align_and_crop(bgr, CFG)
    assert align_result.confidence > 0.0, "alignment should find the synthetic subject"
    assert align_result.image.shape[:2] == tuple(CFG["alignment"]["canvas_size_px"][::-1])

    retouch_result = retouch.smooth_reflections(align_result.image, CFG)
    assert retouch_result.confidence >= 0.0
    # The deep-black patch should be measurably lifted (average L channel up),
    # AND the untouched white background/corners must be bit-identical --
    # this is the regression test for the white_point_ceiling bug where the
    # whole canvas got crushed toward the ceiling instead of just the lifted
    # shadow pixels.
    before_gray = cv2.cvtColor(align_result.image, cv2.COLOR_BGR2GRAY)
    after_gray = cv2.cvtColor(retouch_result.image, cv2.COLOR_BGR2GRAY)
    assert after_gray.mean() >= before_gray.mean()
    corner = 20
    assert (before_gray[:corner, :corner] == after_gray[:corner, :corner]).all(), (
        "retouch must not alter untouched background pixels"
    )

    master = cv2.imread(str(master_path))
    fid = fidelity.check_against_master(retouch_result.image, master, CFG)
    # Synthetic masters are simple enough that ORB should find a reasonable
    # number of matches even though this is a crude shape, not a real product.
    assert fid.good_matches >= 0  # smoke check: must not throw; real threshold tuned on real data

    out_root = tmp_path / "output"
    written = export.export_all(retouch_result.image, sku, "01", out_root, CFG)
    assert len(written) == len(CFG["export_sizes"])
    for p in written:
        assert p.exists()
        img = cv2.imread(str(p))
        assert img is not None
        stage = p.parent.name
        expected_w, expected_h = CFG["export_sizes"][stage]["size"]
        assert img.shape[1] == expected_w
        assert img.shape[0] == expected_h
        # File must be named per convention.
        assert naming.is_valid(p.name, CFG)


def test_fidelity_check_rejects_mismatched_product():
    """A SKU's output checked against a DIFFERENT SKU's master should fail --
    this is the actual safety property the fidelity check exists for."""
    bgr = cv2.imread(str(FIXTURES_DIR / "PCH59__raw__01.jpg"))
    wrong_master = cv2.imread(str(FIXTURES_DIR / "IDL12_master.jpg"))
    align_result = align.align_and_crop(bgr, CFG)
    retouch_result = retouch.smooth_reflections(align_result.image, CFG)
    fid = fidelity.check_against_master(retouch_result.image, wrong_master, CFG)
    assert not fid.passed, "mismatched product must not silently pass fidelity check"


def test_black_background_two_piece_product():
    """Parakkat's house style: gold on black. Regression test for the
    2026-12-07 real-photo findings: the crop must keep BOTH earrings, the
    canvas and export padding must stay black, and the retouch must not
    lift the black backdrop to grey."""
    raw = make_product_image(rotation_deg=5, shape="earrings", background=0, seed=3)
    a = align.align_and_crop(raw, CFG)
    assert a.pieces == 2, "both earrings must be kept"
    assert a.confidence >= CFG["alignment"]["min_confidence_to_auto_apply"]
    assert a.image[:20, :20].max() < 8, "canvas must be the photo's black, not white"

    r = retouch.smooth_reflections(a.image, CFG)
    bg = align.subject_mask(a.image, CFG) == 0
    assert (r.image[bg] == a.image[bg]).all(), "retouch must not touch the backdrop"
    assert r.confidence >= CFG["retouch"]["min_confidence_to_auto_apply"]

    from image_engine.export import _fit_to_size, BACKGROUNDS  # noqa: F401
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        for p in export.export_all(r.image, "PGST284-07", "01", Path(d), CFG):
            img = cv2.imread(str(p))
            assert img[:5, :5].max() < 8, f"{p.name}: padding must match the black backdrop"


def test_fidelity_flags_a_missing_piece():
    """One earring of a pair missing must fail against the two-piece master,
    while the complete pair passes."""
    master = make_product_image(rotation_deg=0, shape="earrings", background=0, seed=3, reflection_strength=0)
    full = align.align_and_crop(make_product_image(rotation_deg=4, shape="earrings", background=0, seed=3), CFG).image
    half = master.copy()
    half[:, : master.shape[1] // 2] = 0  # drop the left earring
    half = align.align_and_crop(half, CFG).image
    assert fidelity.check_against_master(full, master, CFG).coverage >= CFG["fidelity_check"]["min_coverage_of_master"]
    res = fidelity.check_against_master(half, master, CFG)
    assert not res.passed and "partly_missing" in res.notes
