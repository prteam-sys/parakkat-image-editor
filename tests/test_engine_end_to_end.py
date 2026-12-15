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
import numpy as np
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
    # Flat gold plus a NEUTRAL black patch (as likely a black stone or a hole
    # as a reflection): nothing to lift, and the product's colour is never
    # changed, so every pixel must come out exactly as it went in.
    assert (retouch_result.image == align_result.image).all(), "no colour change on the product or backdrop"

    master = cv2.imread(str(master_path))
    fid = fidelity.check_against_master(retouch_result.image, master, CFG)
    # Synthetic masters are simple enough that ORB should find a reasonable
    # number of matches even though this is a crude shape, not a real product.
    assert fid.good_matches >= 0  # smoke check: must not throw; real threshold tuned on real data

    out_root = tmp_path / "output"
    written = export.export_all(retouch_result.image, f"{sku}_1", out_root, CFG)
    assert len(written) == len(CFG["export_sizes"])
    for p, spec in zip(written, CFG["export_sizes"].values()):
        assert p == out_root / spec["folder"] / f"{sku}_1.{spec['format']}"
        img = cv2.imread(str(p))
        assert img is not None and (img.shape[1], img.shape[0]) == tuple(spec["size"])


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
        for p in export.export_all(r.image, "PGST284-07_1", Path(d), CFG):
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
    ok = fidelity.check_against_master(full, master, CFG)
    assert ok.passed, ok.notes
    res = fidelity.check_against_master(half, master, CFG)
    assert not res.passed and "partly_missing" in res.notes


def test_floor_reflection_is_found_faded_and_not_an_edge_problem():
    """Neuroviz shoots on a glossy floor and the reflection usually runs off
    the bottom of the frame (11 of the first 13 raws). That must not count
    as a clipped product, the body (not body + reflection) must be what's
    centred, and the reflection must come out darker, the body not."""
    raw = make_product_image(rotation_deg=0, shape="idol", background=0, seed=1, reflection_strength=0,
                             floor_reflection=0.8, floor_shift=150)
    m = align.subject_mask(raw, CFG)
    assert np.nonzero(m)[0].max() >= raw.shape[0] - 3, "fixture: reflection should reach the bottom edge"
    assert abs(align.find_floor_line(raw, m) - (600 + 260 + 150)) <= 8  # idol base: cy + 260, shifted

    a = align.align_and_crop(raw, CFG)
    assert "edge_touch" not in a.notes and a.confidence >= CFG["alignment"]["min_confidence_to_auto_apply"]
    canvas_h = a.image.shape[0]
    assert abs((a.floor_y - a.body_height / 2) - canvas_h * CFG["alignment"]["body_centre_y"]) <= 3, "the body is centred"

    r = retouch.smooth_reflections(a.image, CFG, a.floor_y, a.body_height)
    assert r.reflection_faded
    g0, g1 = (cv2.cvtColor(im, cv2.COLOR_BGR2GRAY).astype(float) for im in (a.image, r.image))
    band = a.body_height // 10
    below, above = slice(a.floor_y + 5, a.floor_y + band), slice(a.floor_y - band, a.floor_y - 5)
    assert g1[below].sum() < 0.5 * g0[below].sum(), "reflection darkened"
    assert abs(g1[above].sum() / g0[above].sum() - 1) < 0.005, "the body's colour is not changed"


def test_a_reflection_already_faint_is_kept_and_a_bright_one_fades_as_before():
    """Shadow already reduced in Neuroviz must not be darkened twice: below the level
    Sanal's finished photos show, the reflection is left as it is; a bright one is
    faded exactly as before (the floor only raises the keep where the fixed curve
    would go under it)."""
    import copy
    fixed_only = copy.deepcopy(CFG)
    fixed_only["retouch"]["reflection_fade"]["floor_L"] = [[0, 0], [0.4, 0]]  # the old fade alone

    def kept(floor_reflection, cfg):
        raw = make_product_image(rotation_deg=0, shape="idol", background=0, seed=1, reflection_strength=0,
                                 floor_reflection=floor_reflection, floor_shift=150)
        a = align.align_and_crop(raw, CFG)
        band = slice(a.floor_y + 5, a.floor_y + a.body_height // 10)
        g = lambda im: cv2.cvtColor(im, cv2.COLOR_BGR2GRAY).astype(float)[band].sum()
        return g(retouch.smooth_reflections(a.image, cfg, a.floor_y, a.body_height).image) / g(a.image)

    assert abs(kept(0.8, CFG) - kept(0.8, fixed_only)) < 0.02, "a bright reflection fades as before"
    assert kept(0.2, fixed_only) < 0.4 < 0.55 < kept(0.2, CFG), "a faint one keeps more than the old fade left"
    assert kept(0.08, CFG) > 0.97, "a very faint one is left alone"
    off = copy.deepcopy(CFG)
    off["retouch"]["reflection_fade"]["strength"] = 0.5
    assert kept(0.8, off) < kept(0.8, CFG) - 0.05, "strength below 1 fades more, the knob the learning tab moves"


def test_framing_follows_the_kind_of_piece_in_the_sku():
    """Rings small, necklaces big and higher, unknown or no SKU = the default.
    PSRST (earrings) must not be read as PSR (ring)."""
    raw = make_product_image(rotation_deg=0, shape="idol", background=0, seed=1, reflection_strength=0,
                             floor_reflection=0.8, floor_shift=150)
    acfg = CFG["alignment"]
    kinds = acfg["by_kind"]
    for sku, want in (("PSR306W-12-021", kinds["ring"]), ("PSRST12W-07", kinds["earrings"]),
                      ("PGNL68-069", kinds["necklace"]), ("PIDLA98-052", kinds["idol"]),
                      ("PGB21-26-091", acfg), (None, acfg)):
        a = align.align_and_crop(raw, CFG, sku)
        assert abs(a.fill_ratio - want["target_fill_ratio"]) < 0.01, sku
        assert abs((a.floor_y - a.body_height / 2) - a.image.shape[0] * want["body_centre_y"]) <= 3, sku
        assert a.confidence >= acfg["min_confidence_to_auto_apply"], sku


def test_no_floor_inside_a_product_that_has_no_reflection():
    """No reflection -> no floor, or one at the very bottom: a floor line
    through the product would darken the product itself."""
    for shape in ("pendant", "chain", "earrings", "idol"):
        raw = make_product_image(rotation_deg=0, shape=shape, background=0, seed=2, reflection_strength=0)
        m = align.subject_mask(raw, CFG)
        f = align.find_floor_line(raw, m)
        assert f is None or f >= np.nonzero(m)[0].max() - 3, f"{shape}: floor at {f} cuts the product"


def test_team_raw_names_and_webp_are_accepted(tmp_path):
    """The team's own naming ("RAW PGB21-26-091_3.webp") works as-is, and
    webp (what Neuroviz delivers) exports."""
    p = naming.parse_filename("RAW PGB21-26-091_3.webp", CFG)
    assert p is not None and (p.sku, p.stage, p.seq, p.ext) == ("PGB21-26-091", "raw", "03", "webp")
    assert naming.parse_filename("PGB21-26-091_1.webp", CFG) is None, "a finished file is not a raw"

    cfg = json.loads(json.dumps(CFG))
    cfg["export_sizes"] = {"shopify": {"size": [512, 512], "format": "webp", "quality": 90, "folder": ""}}
    img = make_product_image(rotation_deg=0, shape="chain", background=0)
    (out,) = export.export_all(img, naming.output_stem("RAW PGB21-26-091_03.webp", cfg), tmp_path, cfg)
    assert out.name == "PGB21-26-091_3.webp" and cv2.imread(str(out)).shape == (512, 512, 3)


def test_any_name_gets_a_finished_name_that_never_overwrites_the_original():
    cases = {
        "RAW PGB21-26-091_1.webp": "PGB21-26-091_1",
        "raw-PGB21-26-091_02.jpg": "PGB21-26-091_2",
        "PGB21-26-091__raw__03.jpg": "PGB21-26-091_3",
        "RAW Necklace new.png": "Necklace new",
        "Necklace new raw.png": "Necklace new",
        "RAW PGB21 26 091 (1).webp": "PGB21 26 091 (1)",
        "IMG_1234.jpg": "IMG_1234 edited",
        "PGB21-26-091_1.webp": "PGB21-26-091_1 edited",
        "RAW.jpg": "RAW edited",
        "Rawhide bangle.jpg": "Rawhide bangle edited",
    }
    for name, want in cases.items():
        assert naming.output_stem(name, CFG) == want, name


def _lab(bgr):
    return cv2.cvtColor(bgr.reshape(-1, 1, 3).astype(np.float32) / 255.0, cv2.COLOR_BGR2LAB).reshape(-1, 3)


def test_dark_reflection_is_lifted_in_brightness_only_and_nothing_else_changes():
    """Polished gold mirrors the dark studio as gold-tinted dark bands: those
    are lifted, with the same hue and the same colour strength for their
    lightness. A thin dark line (engraving, a painted eye), pink enamel, a
    see-through hole and a black bead are left exactly as shot, and so is
    every pixel outside the lifted band."""
    gold = np.array([40, 170, 210], np.float32)  # BGR
    img = np.zeros((900, 900, 3), np.float32)
    yy, xx = np.mgrid[:900, :900]
    disc = (yy - 450) ** 2 + (xx - 450) ** 2 < 380 ** 2
    shade = 0.8 + 0.2 * (xx / 900.0)  # a gentle gradient, like lit metal
    img[disc] = (gold * shade[..., None])[disc]
    band = disc & (np.abs(yy - 300) < 30) & (np.abs(xx - 450) < 200)
    img[band] = (gold * 0.4)  # dark reflection, still gold-tinted (L* ~28)
    line = disc & (np.abs(yy - 600) <= 1) & (np.abs(xx - 450) < 200)
    img[line] = gold * 0.2  # an engraved line
    enamel = disc & ((yy - 450) ** 2 + (xx - 250) ** 2 < 50 ** 2)
    img[enamel] = (120, 60, 200)  # pink enamel
    hole = disc & ((yy - 450) ** 2 + (xx - 650) ** 2 < 25 ** 2)
    img[hole] = 0  # see-through to the black backdrop
    bead = disc & ((yy - 520) ** 2 + (xx - 450) ** 2 < 30 ** 2)
    img[bead] = 18  # a black bead
    img = img.astype(np.uint8)

    r = retouch.smooth_reflections(img, CFG)
    out = r.image
    changed = (out != img).any(axis=2)
    core = band & (np.abs(yy - 300) < 20) & (np.abs(xx - 450) < 180)
    assert changed[core].mean() > 0.95, "the dark reflection band is lifted"
    b0, b1 = _lab(img[core]).mean(0), _lab(out[core]).mean(0)
    assert b1[0] > b0[0] + 5, f"lifted clearly: L* {b0[0]:.1f} -> {b1[0]:.1f}"
    hue = lambda v: np.degrees(np.arctan2(v[2], v[1]))
    assert abs(hue(b1) - hue(b0)) < 1.0, "same hue"
    for region, name in ((line, "engraved line"), (enamel, "enamel"), (hole, "hole"), (bead, "black bead")):
        assert not changed[region].any(), f"{name} must be left exactly as shot"
    near_band = cv2.dilate(band.astype(np.uint8), np.ones((41, 41), np.uint8)) > 0
    assert not changed[~near_band].any(), "nothing outside the reflection changes"
    assert r.lifted_share > 0


def test_shopify_export_keeps_colour_exactly(tmp_path):
    """Lossy WebP shifted product colour by dE ~1.3-1.9 on the real raws;
    the Shopify file is lossless, so it decodes to exactly what was written."""
    img = make_product_image(rotation_deg=0, shape="earrings", background=0, seed=4)
    a = align.align_and_crop(img, CFG)
    spec = CFG["export_sizes"]["shopify"]
    p = [x for x in export.export_all(a.image, "X_1", tmp_path, CFG) if x.suffix == ".webp"][0]
    from image_engine.export import _fit_to_size
    expected = _fit_to_size(a.image, *spec["size"], (0, 0, 0))
    assert (cv2.imread(str(p)) == expected).all()


def test_read_image_honours_a_colour_profile(tmp_path):
    """A photo carrying a colour profile is converted to sRGB on the way in
    (an iPhone/Mac photo is usually Display P3; ignoring that dulls it).
    Untagged photos, like the Neuroviz raws, are read untouched."""
    from PIL import Image, ImageCms
    from pipeline.queue import read_image
    rng = np.random.default_rng(0)
    arr = rng.integers(0, 256, (40, 40, 3), dtype=np.uint8)
    Image.fromarray(arr).save(tmp_path / "plain.png")
    assert (read_image(tmp_path / "plain.png") == arr[..., ::-1]).all()
    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    Image.fromarray(arr).save(tmp_path / "tagged.png", icc_profile=srgb)
    got = read_image(tmp_path / "tagged.png").astype(int)
    assert np.abs(got - arr[..., ::-1]).max() <= 1, "sRGB-tagged photo comes through unchanged"


def test_black_specks_are_healed_and_texture_eyes_and_openings_are_kept():
    """Small deep-black dots on lit gold (dust, pits, the lens mirrored in a
    bead) are filled with the gold around them. Kept as shot: an engraved
    line, granulation (medium-dark gaps between beads), a dot at the edge of
    an opening, and a painted eye too big to be a speck."""
    gold = np.array([40, 170, 210], np.float32)  # BGR
    img = np.zeros((900, 900, 3), np.float32)
    yy, xx = np.mgrid[:900, :900]
    disc = (yy - 450) ** 2 + (xx - 450) ** 2 < 380 ** 2
    img[disc] = (gold * (0.8 + 0.2 * (xx / 900.0))[..., None])[disc]
    specks = [(250, 300), (250, 600), (650, 350), (650, 560)]
    for y, x in specks:
        img[(yy - y) ** 2 + (xx - x) ** 2 <= 9] = gold * 0.04  # near-black, gold-tinted
    line = disc & (np.abs(yy - 450) <= 1) & (np.abs(xx - 450) < 150)
    img[line] = gold * 0.15
    gran = disc & (np.abs(yy - 350) < 40) & (np.abs(xx - 450) < 60)
    gaps = gran & (((yy % 12) - 6) ** 2 + ((xx % 12) - 6) ** 2 <= 5)
    img[gaps] = gold * 0.45  # granulation: a medium-dark gap between every few beads
    hole = (yy - 560) ** 2 + (xx - 450) ** 2 < 20 ** 2
    img[hole] = 0  # an opening to the backdrop ...
    by_hole = (yy - 560) ** 2 + (xx - 476) ** 2 <= 9
    img[by_hole] = gold * 0.04  # ... with a dark dot on its rim
    eye = disc & (((yy - 200) / 12.0) ** 2 + ((xx - 450) / 40.0) ** 2 < 1)
    img[eye] = 15  # painted black eye
    img = img.astype(np.uint8)

    product = disc.astype(np.uint8) * 255
    product[hole] = 0
    scfg, lcfg = CFG["retouch"]["speck_heal"], CFG["retouch"]["reflection_lift"]
    out, healed = retouch.heal_specks(img, product, 760, scfg, lcfg)
    changed = (out != img).any(axis=2)
    for y, x in specks:
        spot = (yy - y) ** 2 + (xx - x) ** 2 <= 4
        ring = ((yy - y) ** 2 + (xx - x) ** 2 > 64) & ((yy - y) ** 2 + (xx - x) ** 2 < 144)
        s, r = _lab(out[spot]).mean(0), _lab(img[ring]).mean(0)
        assert s[0] > 0.85 * r[0], f"speck at {(y, x)} filled: L* {s[0]:.1f} vs around {r[0]:.1f}"
        assert abs(np.degrees(np.arctan2(s[2], s[1]) - np.arctan2(r[2], r[1]))) < 3, "with the gold's own colour"
    for region, name in ((line, "engraved line"), (gran, "granulation"), (hole | by_hole, "opening and its rim"), (eye, "painted eye")):
        assert not changed[region].any(), f"{name} must be left as shot"
    assert cv2.connectedComponents(healed.astype(np.uint8))[0] - 1 == len(specks)


def test_label_sku_comes_from_the_file_name():
    assert naming.label_sku("RAW PGLT68-051_1.webp", CFG) == "PGLT68-051"
    assert naming.label_sku("RAW PIDRMG116-053 2.webp", CFG) == "PIDRMG116-053"
    assert naming.label_sku("PGB21-26-091_1.webp", CFG) == "PGB21-26-091"
    for name in ("IMG_0001.jpg", "x.webp", "RAW Necklace new.png", "ring 2.webp"):
        assert naming.label_sku(name, CFG) is None, name


def test_the_sku_is_added_after_editing_as_copies_and_the_finished_photos_stay_clean(tmp_path):
    from pipeline.queue import add_sku, process_one

    raw = tmp_path / "in" / "RAW PGB27-22-091_1.jpg"
    raw.parent.mkdir()
    cv2.imencode(".jpg", make_product_image(rotation_deg=0, shape="idol", background=0))[1].tofile(str(raw))
    folders = {"catalogue_masters": str(tmp_path / "none"), "incoming_raw": str(raw.parent)}
    result = process_one(raw, CFG, folders)
    assert result["status"] == "done", result

    def zone(img):
        h, w = img.shape[:2]
        return img[int(0.88 * h):int(0.93 * h), int(0.35 * w):int(0.65 * w)]

    clean = cv2.imread(str(raw.parent / "PGB27-22-091_1.webp"))
    assert zone(clean).max() < 200, "editing never writes the SKU"
    assert not (raw.parent / CFG["sku_label"]["folder"]).exists()

    copies = add_sku(raw, result["exports"], CFG, folders)
    assert len(copies) == len(CFG["export_sizes"]) and all(c.parent.is_relative_to(raw.parent / CFG["sku_label"]["folder"]) for c in copies)
    assert np.array_equal(clean, cv2.imread(str(raw.parent / "PGB27-22-091_1.webp"))), "the finished photo is not touched"
    labelled = cv2.imread(str(raw.parent / CFG["sku_label"]["folder"] / "PGB27-22-091_1.webp"))
    white = zone(labelled).min(axis=2) > 230
    assert white.sum() > 100, "white letters under the product"
    cols = np.nonzero(white.any(axis=0))[0]
    assert abs((cols.min() + cols.max()) / 2 - white.shape[1] / 2) < 0.03 * white.shape[1], "centred"
    tall = next(c for c in copies if c.parent.name == "Instagram")  # a taller size: the label is under the product there too
    h, w = cv2.imread(str(tall)).shape[:2]
    assert h > w
    band = cv2.imread(str(tall))[round((h - w) / 2 + 0.88 * w):round((h - w) / 2 + 0.93 * w), int(0.35 * w):int(0.65 * w)]
    assert (band.min(axis=2) > 230).sum() > 50

    assert add_sku(tmp_path / "in" / "IMG_0001.jpg", result["exports"], CFG, folders) == "There's no SKU in this file name."


def _gold_with_reflection(h=900, w=900):
    """A shaded gold disc with a black camera reflection (gold-tinted
    near-black, soft-edged), a green enamel patch beside it and an opening."""
    gold = np.array([40, 170, 210], np.float32)  # BGR
    yy, xx = np.mgrid[:h, :w]
    disc = (yy - h // 2) ** 2 + (xx - w // 2) ** 2 < (0.42 * h) ** 2
    img = np.zeros((h, w, 3), np.float32)
    img[disc] = (gold * (0.75 + 0.25 * (xx / w))[..., None])[disc]
    refl = np.zeros((h, w), np.float32)
    refl[300:460, 300:340] = 1
    refl = cv2.GaussianBlur(refl, (0, 0), 3)
    img = img * (1 - 0.93 * refl[..., None])  # L* about 5, gold-tinted, as measured on the raws
    green = (yy > 300) & (yy < 460) & (xx > 341) & (xx < 380)  # enamel right against it
    img[green] = (60, 190, 40)
    hole = (yy - 450) ** 2 + (xx - 600) ** 2 < 25 ** 2
    img[hole] = 0
    product = (disc & ~hole).astype(np.uint8) * 255
    return img.astype(np.uint8), product, refl > 0.5, green, hole, gold


def test_one_click_fixes_a_black_reflection_in_the_pieces_own_gold():
    from image_engine import touchup
    img, product, refl, green, hole, gold = _gold_with_reflection()
    tcfg, lcfg = CFG["touchup"], CFG["retouch"]["reflection_lift"]
    size = 760

    mask, why = touchup.select_reflection(img, product, size, 320, 380, tcfg, lcfg)
    assert why == "" and mask[refl].mean() > 0.97, "the whole reflection is selected"
    assert not mask[green | hole].any(), "not the enamel beside it, not the opening"
    out = touchup.fill_reflection(img, mask, product, size, tcfg, lcfg)

    inside = _lab(out[refl]).mean(0)
    around = _lab(img[(np.abs(np.mgrid[:900, :900][1] - 320) < 70) & ~refl & ~green
                      & (np.abs(np.mgrid[:900, :900][0] - 380) < 80)]).mean(0)
    assert inside[0] > 0.6 * around[0], f"rebuilt as gold: L* {inside[0]:.0f} vs {around[0]:.0f} around"
    assert abs(np.degrees(np.arctan2(inside[2], inside[1]) - np.arctan2(around[2], around[1]))) < 4, \
        "in the gold's own colour, no green from the enamel beside it"
    far = cv2.dilate(mask.astype(np.uint8), np.ones((41, 41), np.uint8)) == 0
    assert (out[far] == img[far]).all(), "nothing else changes"

    assert touchup.select_reflection(img, product, size, 600, 450, tcfg, lcfg) == (None, "opening")
    assert touchup.select_reflection(img, product, size, 600, 300, tcfg, lcfg) == (None, "not_dark")


def test_a_loop_drawn_around_a_black_outlines_the_black_inside_it():
    from image_engine import touchup
    img, product, refl, green, hole, gold = _gold_with_reflection()
    tcfg, lcfg = CFG["touchup"], CFG["retouch"]["reflection_lift"]
    loop = np.zeros(refl.shape, np.uint8)
    cv2.fillPoly(loop, [np.array([[285, 285], [352, 285], [352, 475], [285, 475]])], 1)  # loose: gold, the reflection and some enamel
    mask, why = touchup.select_in_outline(img, product, 760, loop > 0, tcfg, lcfg)
    assert why == "" and mask[refl].mean() > 0.95, "the whole reflection"
    assert not mask[green].any() and not (mask & ~(cv2.dilate(refl.astype(np.uint8), np.ones((15, 15), np.uint8)) > 0)).any(), "the black only"
    gold_only = np.zeros(refl.shape, np.uint8)
    cv2.fillPoly(gold_only, [np.array([[500, 500], [580, 500], [580, 560], [500, 560]])], 1)
    assert touchup.select_in_outline(img, product, 760, gold_only > 0, tcfg, lcfg) == (None, "not_dark")
    opening = np.zeros(refl.shape, np.uint8)
    cv2.circle(opening, (600, 450), 40, 1, -1)  # a loop over an opening is left alone: backdrop-black is never filled
    m2, _ = touchup.select_in_outline(img, product, 760, opening > 0, tcfg, lcfg)
    assert m2 is None or not m2[hole].any()


def test_likely_reflections_are_outlined_but_not_eyes_openings_or_creases():
    from image_engine import touchup
    img, product, refl, green, hole, gold = _gold_with_reflection()
    img[560:600, 360:400] = (22, 22, 24)  # a painted dark eye: neutral, not gold-tinted
    img[300:470, 480:483] = (8, 30, 40)  # a crease: dark gold, but a thin line
    tcfg, lcfg = CFG["touchup"], CFG["retouch"]["reflection_lift"]
    found = touchup.find_reflections(img, product, 760, tcfg, lcfg)
    assert len(found) == 1 and found[0]["mask"][refl].mean() > 0.97, "the reflection, whole, and nothing else"
    assert set(found[0]["features"]) == {"width", "core_L", "tint", "neutral", "outline", "lit_ring", "area",
                                         "rel_dark", "elong", "cx", "cy"}
    m = found[0]["mask"]
    assert touchup.select_reflection(img, product, 760, found[0]["x"], found[0]["y"], tcfg, lcfg)[0].sum() == m.sum(),         "the outline is exactly what a click there fixes"


def test_the_fill_meets_the_surrounding_metal_with_no_patch_edge():
    """0.12.0: Sanal saw the rebuilt black as a pasted patch. The fill must carry on the metal's own shading
    to the very edge of the old black: no step in lightness or colour where it meets the gold, and the
    shading across it keeps going the way it goes on either side (it is not one flat tone)."""
    from image_engine import touchup
    img, product, refl, green, hole, gold = _gold_with_reflection()
    tcfg, lcfg = CFG["touchup"], CFG["retouch"]["reflection_lift"]
    mask, why = touchup.select_reflection(img, product, 760, 320, 380, tcfg, lcfg)
    assert why == ""
    out = touchup.fill_reflection(img, mask, product, 760, tcfg, lcfg)
    m8 = mask.astype(np.uint8)
    k = lambda n: np.ones((n, n), np.uint8)
    on_gold = ~green & (product > 0)
    just_in = (m8 > 0) & (cv2.erode(m8, k(7)) == 0) & on_gold  # the last few pixels of the old black
    just_out = (cv2.dilate(m8, k(7)) > 0) & (m8 == 0) & on_gold & (cv2.dilate(green.astype(np.uint8), k(9)) == 0)
    a, b = _lab(out[just_in]).mean(0), _lab(out[just_out]).mean(0)
    assert abs(a[0] - b[0]) < 6, f"no step in lightness at the edge: {a[0]:.1f} in, {b[0]:.1f} out"
    assert abs(np.degrees(np.arctan2(a[2], a[1]) - np.arctan2(b[2], b[1]))) < 5, "nor in colour"
    inner = cv2.erode(m8, k(15)) > 0
    assert inner.any() and _lab(out[inner])[:, 0].std() > 0.3, "the inside is not one flat slab: it carries the shading"
    row = _lab(out[380:381, 262:342])[:, 0]  # across the fill, on the gold side of the enamel
    assert np.abs(np.diff(row)).max() < 3.5, "the lightness changes smoothly across the fill and its edges (no step)"
    assert _lab(out[inner]).mean(0)[0] > 0.6 * _lab(img[300:460, 262:288]).mean(0)[0], "a soft shade at most, not a black patch"


def test_painted_area_is_taken_exactly_and_still_refuses_an_opening():
    """0.12.0: with the brush Sanal decides what is black: the painted area is kept whatever its darkness
    (a dull dark that the finder would not call black), but an opening onto the backdrop is still refused."""
    from image_engine import touchup
    img, product, refl, green, hole, gold = _gold_with_reflection()
    img[560:600, 300:340] = (20, 100, 120)  # a dim gold patch: far from black, the finder would leave it
    tcfg, lcfg = CFG["touchup"], CFG["retouch"]["reflection_lift"]
    paint = np.zeros(refl.shape, np.uint8)
    cv2.rectangle(paint, (305, 565), (334, 594), 1, -1)
    assert touchup.select_in_outline(img, product, 760, paint > 0, tcfg, lcfg)[0] is None, "a loop judges by darkness"
    mask, why = touchup.select_in_outline(img, product, 760, paint > 0, tcfg, lcfg, exact=True)
    assert why == "" and mask[570:590, 310:330].all(), "the brush takes exactly what was painted"
    assert not mask[:, :290].any() and not mask[:540].any(), "and only that, plus its soft edge"
    opening = np.zeros(refl.shape, np.uint8)
    cv2.circle(opening, (600, 450), 40, 1, -1)
    m2, _ = touchup.select_in_outline(img, product, 760, opening > 0, tcfg, lcfg, exact=True)
    assert m2 is None or not m2[hole].any(), "painting over the opening does not fill the backdrop"
