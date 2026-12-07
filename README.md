# Parakkat Image Editor

Automates the Photoshop-stage work Sanal currently does by hand on Parakkat
Jewels product photos: alignment, deep-black reflection smoothing,
platform-size export (Shopify/Meta/Instagram), and a catalogue fidelity
check — running as a double-click `.app` on Sanal's Mac, with OTA updates
and a feedback loop back to Vivek.

## Why it's built this way (read this before changing the architecture)

- **Classical computer vision, not a trained model.** Every step (align,
  retouch, fidelity-check, pairing) is deterministic OpenCV/scikit-image
  code with parameters in `config/settings.default.json` — no GPU, no
  per-call API cost, fully inspectable and hand-editable. "Learning" means
  *calibrating* these parameters against Sanal's real before/after library
  (see Calibration below), not training a black-box model.
- **Runs entirely locally on Sanal's Mac.** No live connection to any
  Claude session is needed for ordinary batch processing — Claude is only
  involved in reading feedback and proposing config changes, periodically,
  at effectively zero marginal cost (same seat/org as Vivek).
- **Config-driven.** If a number might need tuning later, it lives in
  `config/settings.default.json`, never hardcoded in `src/`.
- **Unsigned/unnotarized**, by deliberate choice (Apple's $99/year developer
  program conflicts with the zero-spend rule). Sanal approves each new
  version once via Gatekeeper (right-click → Open) the first time it runs.

## Layout

```
config/settings.default.json   single source of truth for every tunable value
src/image_engine/              align, retouch, export, fidelity-check, naming
src/pipeline/                  job-state DB, folder watcher, worker queue
src/matching/                  one-time raw<->final library pairing (ORB)
src/calibration/                parameter fitting + Claude review prompt
src/app/                       pywebview UI (Dashboard/Exceptions/Feedback/
                                Naming & Folders/Settings tabs) + feedback log
src/cli.py                     headless entry point (same engine, no GUI)
packaging/macos/               py2app config, Sparkle appcast template/setup
packaging/github_actions/      build-and-release workflow (copy into
                                .github/workflows/ once the repo exists)
tests/                         pytest suite + synthetic fixture generator
```

## Running the tests

```
pip install -r requirements.txt
python3 -m pytest tests/ -v
```

All 11 tests run against synthetic fixtures generated on the fly (see
`tests/fixtures/make_synthetic.py`) — there's no dependency on Sanal's real
photo library to verify the plumbing works. Real calibration is a separate
step (below).

## Running it headlessly (no GUI, e.g. for testing on this machine or any Linux box)

```
export PYTHONPATH=src
python3 src/cli.py --config config/settings.default.json --scan --run
```

## Running the actual app (on a Mac, once packaged)

See `packaging/macos/setup.py` and `SPARKLE_SETUP.md`. In short: the GitHub
Actions workflow in `packaging/github_actions/` builds the `.app` on a free
macOS runner whenever a `vX.Y.Z` tag is pushed, and publishes it as a
GitHub Release plus an updated Sparkle appcast feed.

## Calibration (do this before trusting it on real volume)

1. Get Sanal's existing raw+finished library into `library/raw/` and
   `library/final/` (paths from `config/folders`).
2. Run `src/matching/pair_library.py` to auto-pair them by product geometry
   (not filename — the existing library isn't consistently named). Confirm
   the `ambiguous` pairs in-app (a quick yes/no per pair).
3. Run the Claude review prompt in `src/calibration/claude_review_prompt.md`
   from Sanal's own Claude.ai session for the qualitative pass.
4. Run `src/calibration/calibrate.py` for the quantitative parameter fit —
   it writes a new `config/settings.local.json` with real values, scored
   against Sanal's actual finished images using the same similarity
   metrics as the live fidelity check.
5. Re-run the test suite's similarity assertions against a held-out slice
   of the library (not shown to calibration) before shipping the new config
   as an OTA update.

Recalibrate periodically as the library grows (`config.calibration`).

## Naming convention (also shown in-app under "Naming & Folders")

`{SKU}__{stage}__{seq}.{ext}` — e.g. `PCH59__raw__01.jpg` →
`PCH59__shopify__01.jpg`. See `src/image_engine/naming.py`'s
`GUIDE_MARKDOWN` for the full in-app text.

## Modifying this safely

- Tuning a threshold or size? Edit `config/settings.default.json` (or the
  machine-local `settings.local.json` the app actually reads) — never a
  number buried in `src/`.
- Changing engine behavior? Each module in `src/image_engine/` has a single
  responsibility and a docstring explaining its design rationale — read it
  before changing the logic, not just the numbers.
- Every change to production behavior ships as a new OTA version
  (`CHANGELOG.md` + a git tag) — Sanal's Claude can propose a diff to
  `settings.local.json` from feedback, but only Vivek tags a release.
