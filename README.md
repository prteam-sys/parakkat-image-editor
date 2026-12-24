# Parakkat Image Editor

Automates the Photoshop-stage work Sanal currently does by hand on Parakkat
Jewels product photos: alignment, deep-black reflection smoothing,
platform-size export (Shopify/Meta/Instagram), and a catalogue fidelity
check — running as a double-click `.app` on Sanal's Mac, with an in-app
update check and a feedback loop back to Vivek.

Works on any plain backdrop: the backdrop colour is measured from each
photo's border, so Parakkat's gold-on-black house style stays black end to
end. Multi-piece products (earring pairs, necklace sets) are kept whole.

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
  program conflicts with the zero-spend rule). The build is ad-hoc signed
  (free), and Sanal approves each new version once (see "Installing on
  Sanal's Mac").

## Layout

```
config/settings.default.json   single source of truth for every tunable value
src/image_engine/              align, retouch, export, fidelity-check, naming
src/pipeline/                  job-state DB, folder watcher, worker queue
src/matching/                  one-time raw<->final library pairing (ORB)
src/calibration/                parameter fitting + Claude review prompt
src/app/                       pywebview UI (Import/Edit/Reviews & learning/
                                Photo bank/Help/Feedback/Settings tabs) + feedback log;
                                app version lives in src/app/__init__.py
src/cli.py                     headless entry point (same engine, no GUI)
packaging/macos/setup.py       py2app config
.github/workflows/             macOS build (+ self-test), and releases on tags
tests/                         pytest suite + synthetic fixture generator
```

## Running the tests

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest tests/ -v
```

(Windows: `python -m venv .venv`, then `.venv\Scripts\python`.) Use a venv:
a global install fought another tool's locked OpenCV on Vivek's PC.

All tests run against synthetic fixtures generated on the fly (see
`tests/fixtures/make_synthetic.py`), including black-backdrop and
earring-pair cases — no dependency on Sanal's real photo library. Real
calibration is a separate step (below).

## Running it headlessly (no GUI, e.g. for testing on this machine or any Linux box)

```
python3 src/cli.py --config config/settings.default.json --scan --run
```

## Running the app from source (any OS)

```
python3 src/app/main.py              # opens the window
python3 src/app/main.py --selftest   # one synthetic photo through the pipeline, no window
```

## Building and releasing the Mac app

`.github/workflows/build-macos.yml` runs on GitHub's macOS runner:

- **Any push that touches code**: tests, py2app build, ad-hoc signing, then
  the built `.app` runs `--selftest`. The zip is kept as a workflow artifact
  (Actions tab → the run → Artifacts). Nothing is published.
- **A release**: bump `__version__` in `src/app/__init__.py`, add a
  CHANGELOG entry, then `git tag v0.3.0 && git push origin v0.3.0`. Same
  build, plus a GitHub Release with the zip attached (the tag must match
  `__version__` or the build stops).

The build needs an **Apple Silicon Mac (M1 or later) on macOS 14 Sonoma or
newer**: the bundled NumPy/SciPy are built for macOS 14+, OpenCV for 13+.
An Intel Mac, or an older macOS, would need a different build.

**Updates:** the Settings tab's "Check for update" reads the repo's latest
GitHub Release and offers a download button. Sanal's app can only see
releases if they're readable without logging in: make this repo public, or
publish releases to a separate public repo and point
`update_feed.github_repo` at it. Until then the check says no release was
found.

## Installing on Sanal's Mac

1. Download the zip from the GitHub Release, double-click it, and drag
   **Parakkat Image Editor** into Applications.
2. Double-click it. macOS says it can't verify the developer: click **Done**
   (or Cancel).
3. Open **System Settings → Privacy & Security**, scroll down, click
   **Open Anyway** next to Parakkat Image Editor, and confirm.

Needed once per new version (the app is unsigned by choice). On macOS 14
and older, right-click the app → **Open** also works.

Sanal points the app at the folder he already keeps the Neuroviz photos in
(Import → Choose folder, which also starts the editing; *Choose photos*
takes single files from anywhere, so nothing is copied into a set folder).
It edits every photo in it, subfolders included, in folder-then-name order, and saves the finished photos beside
the originals (or in one separate folder that copies his subfolders). It
keeps its own state in `~/ParakkatImageEditor/` (job database, logs, a copy
of each photo the tool stopped on). Settings tuned on that Mac go
in `~/ParakkatImageEditor/settings.local.json`, which holds only the values
that differ from the shipped defaults, so new versions still deliver new
defaults.

## Calibration (do this before trusting it on real volume)

1. Put the Neuroviz raws in one folder and Sanal's finished edits in
   another (any file names; they're paired by product geometry).
2. Run the qualitative pass: `src/calibration/claude_review_prompt.md`.
3. Run the quantitative pass:
   ```
   python3 src/cli.py --config config/settings.default.json --calibrate RAW_DIR FINAL_DIR OUT_DIR
   ```
   It pairs the photos (`pairs.json`; ambiguous pairs are listed for a
   yes/no and left out), lays each raw exactly over its final, and reads
   Sanal's edit off the pixels: how big he frames the product and how much
   of the floor reflection he keeps. (His colour changes are deliberately
   not copied: the product's colour stays as shot.) Output:
   `calibration_report.json` and `proposed_settings.local.json` (only the
   changed values). How the retouch itself works, and the research behind
   it: `docs/retouching-research.md`.
4. Review the proposal, check it on a held-out slice of photos, then ship
   it in the defaults with a new version.

Recalibrate periodically as the library grows (`config.calibration`).

## The photo bank (0.14.0)

`calibration/databank.py`, the *Learn from the photo bank* card in *Reviews & learning*.
Sanal's RAW photos, Neuroviz output and finals live in many folders on his Mac; he adds
folders and photos per set (`Api.bank_add`, the native picker allows several). Rules:

- **Read-only.** His photos are never moved, copied or written to. The tool's edit of a
  photo is made in memory (`queue.edit_photo`) and measured.
- **Joined by name, not by image.** `databank.key_of` reads the SKU and shot number
  (`RAW X_3`, `X_3`, `neuroviz-ai_X_3` are one shot). Names it cannot read are counted and
  shown. No image matching at this scale (the ORB pairing in `matching/pair_library.py` is
  O(n·m) and stays for the small one-time library pass).
- **Each photo is measured alone** (`learn.framing_detail`: size, position, floor-reflection
  brightness), so there is no registration step to fail. Rows are cached in
  `~/ParakkatImageEditor/databank/bank.sqlite3`, per photo (size + mtime) and per settings
  (`databank._stamp`: alignment + retouch + version), and studied a sample at a time
  (`databank.sample_per_run`) in a fixed shuffled order.
- **Held back.** One product in `check_every` (5), chosen by SKU hash, is never used to
  propose. `databank.propose`: size/position per kind from his finals, offered only if the
  held-back products come closer too (`better_by`). `databank.trial_shadow`: floor
  reflection strength is tried on held-back photos (±`learning.step.shadow`) and changed only
  if clearly closer. Proposals use the same *Use this* / *Undo* path as the review ones.
- **Claude.** `make_pack` writes contact sheets, `REPORT.md`, `cases.json`, `PROMPT.md`;
  Sanal gives them to his own Claude and pastes the answer back (`save_notes`); `zip_pack`
  sends it all to Vivek. The app makes no Claude call, so the zero-spend and local rules
  above hold. What Claude suggests that is not one of the three knobs above is for Vivek to
  build and test against the held-back photos before a release.
- **Not measured from the bank (on purpose):** colour/tone (the owner's rule: colour stays
  as shot) and the dark-reflection lift (his tone differs more than the lift moves it).

## Reviews and learning (the everyday loop)

Sanal reviews finished photos in the app (the photo view: *Good as it is*,
or marks like *Too big* / *Gold too dark* / *Black specks left*, a note, and
*Add my version* for his own retouch). Each review is kept in
`~/ParakkatImageEditor/reviews/<photo> <id>/` with the raw, the tool's
photo, his version and `review.json`.

`src/calibration/learn.py` turns them into proposals (*Reviews & learning*
tab): framing per kind of piece (his versions measured directly; marks move
the value one step) and the lift of dark reflections (marks only). A change
is proposed once `config.learning.min_reviews` agree; *Use this* writes it
to `settings.local.json` on that Mac, *Undo the last change* takes it back.

To fold Sanal's learning into the shipped defaults: he presses *Send
reviews* (a zip with the photos); unzip it and run
`python src/calibration/learn.py <unzipped>/reviews` from the repo, look at
the proposals and his `settings.local.json`, and ship the agreed values in
`config/settings.default.json` with a new version. The other marks (specks,
floor reflection...) and his versions are the material for the next
engine change: compare his versions with the tool's photo pixel by pixel
(see `calibration/calibrate.py register`).

## File names (also shown in-app under "Help")

A name never stops a photo from being edited. It only decides:

- **The finished photo's name** (`naming.output_stem`): `RAW PGB27-22-091_1.webp`
  (or the older `PGB27-22-091__raw__01.jpg`) → `PGB27-22-091_1.webp`, as Sanal
  names his; any other name with a `RAW` prefix or suffix → the name without
  it; anything else → `<name> edited.webp`. Never the original's own name.
- **Which photos are already finished** (`pipeline/watcher.py`): a photo is
  a finished one when another photo in the same folder would be saved under
  its name, or it ends in ` edited`. Its original is then skipped too.
- **The double-check**: only names carrying a SKU and shot number can be
  compared with a catalogue photo; others are edited without it.

Catalogue photos are Sanal's finished
photo of the same shot, named as he already names them
(`PGB27-22-091_1.webp`, `_2`…); one named with the SKU alone
(`PGB27-22-091.jpg`, or the design code `PGB27.jpg`) counts as shot 1. See
`src/image_engine/naming.py`'s `GUIDE_HTML` for the full in-app text.

## The SKU label (separate step since 0.11.0)

Finished photos never carry the SKU. *Add SKU* (on a photo's compare view)
or *Add SKU to finished photos* writes a copy of each size with the SKU under
the product into a `With SKU` folder beside the finished photos
(`pipeline.queue.add_sku`, `export.add_sku_to_exports`, settings `sku_label`);
the scanner skips that folder, and the finished photos are not touched.

## Black reflections (0.9.0, pop-up in 0.10.0, finder and loop in 0.11.0, blend, zoom and learning in 0.12.0)

Big black camera reflections on polished gold are found, not fixed, by the
tool (`touchup.find_reflections`, settings `touchup.find`). Since 0.10.0 a
retouched photo is held (status `review`, nothing exported) until Sanal has
seen it in a pop-up: the likely ones are outlined, he taps the ones to remove
(or taps a black the tool missed, which is outlined for him), and only then
every size is written (`finish_review.enabled`; *Finish them as they are*
skips the check). *Open in Edit* on a finished photo (since 0.17.0; *Fix reflections* before)
opens the same workbench for that photo. Since 0.11.0 the finder tries every dark low point the way a
tap would (it used to take one point per dark patch and lost reflections that
touch other dark areas), ranks the outlines by how much lit gold rings them
and shows the top six; a black it still misses can be tapped, or outlined by
dragging a loop round it (`touchup.select_in_outline`). A photo waiting for
its check keeps its retouched picture and outlines (`pipeline/held.py`), so
the pop-up opens at once. On Sanal's own edits, 2 in 5 outlines were areas he painted
out and the rest were designed darks (cut-outs, crevices), so a person
decides. His fixes and the outlines he leaves are logged, and *Reviews &
learning* tunes how much the tool outlines (`touchup.find.dark_below`).

Since 0.16.1 a tap, a loop and *Paint* also reach pinpoint blacks (3 px and up on a
760 px piece). Before, the tap smoothing (about 2 px) washed a few-pixel black out so it
looked like plain metal ("That spot isn't a black reflection"), a loop under ~5 px and a
painted dot under ~0.4% of the piece were refused as too small. Now a tap that finds
nothing at that scale looks again at fine scale (`touchup.fine_*`): the spot must be
truly black (at most `fine_max_seed_vs_lit` of the lit metal) or clearly darker than the
metal right around it (`fine_ring_ratio`, `fine_max_vs_lit`); it is judged against that
local metal, not the whole piece, is at most `fine_max_extent` across (a wider dark is
shading or engraving, refused), and its soft skirt goes with it (`fine_fringe_level`) so
no faint ring is left after the fill. A painted area is taken as drawn. **The automatic
finder is deliberately unchanged** (`select_reflection(..., fine=False)`): real photos
carry 50-250 tiny dark specks each, the pipeline already heals the deep ones
(`retouch.heal_specks`), and listing the rest would bury the real reflections. Known
limits: a near-black speck sitting in a broad dark shade is still outlined as the whole
shade by a tap (paint it or draw a loop); a 3 px speck only slightly darker than the
gold is not tap-pickable (paint it).

Since 0.12.0 the rebuilt gold blends in (a thin-plate surface matched to the metal
at the edge, the dark band tapered to nothing, a wide soft blend; settings
`touchup.solver`, `edge_decay`, `taper`, `feather_frac`), the window zooms (wheel or
pinch; *Pick*, *Paint*, *Move*), and the tool learns from what he removes and leaves
(`calibration/reflection_model.py`, `learning.reflections`): outlines that look like
ones he removed are amber; picking them for him, and finishing a photo without his
check, are offered in *Reviews & learning* only once replaying his own decisions shows
the tool would have been right 85% / 95% of the time.

## Marks, feedback and his own version on a photo (0.13.0)

Photos the tool stopped on and finished photos (*Tell the tool…* in the Edit tab, since 0.17.0)
open the marking view (`eyes_open` / `eyes_save`): the photo
on a square, the same zoom and brush as the reflection window, four meanings
(`learn.REGION_LABELS`: the whole piece, something is wrong, a black reflection, fine as
it is), tags (`learn.TAGS`, including *piece missed*, *wrong crop*, *dark piece*) and a
note. Strokes are kept as shares of the photo in `review.json` (`regions`, `regions_on`)
with a tinted `highlights.jpg`. What is used automatically: *The whole piece* strokes
become the piece mask for that photo (`learn.piece_hint` → `align_and_crop(hint=…)`;
`AlignResult.subject` carries it through the retouch, reflection finder and catalogue
check; *Save and try again* re-queues it), and his own version (`attach_version`, also
for a photo the tool stopped on, with no tool photo to compare) sets the target size
and place of that kind of piece and is copied with the raw into the raw/final library
the calibration reads. Other marks are stored, counted in *Reviews & learning*
(`pointed_counts`) and sent in *Send reviews*; they are not applied by themselves.

Every call from the page now goes through `_guard`/`_plain` (`app/main.py`): pywebview
runs a bare `json.dumps` on each answer, so one numpy number or NaN used to make the
whole call fail and the page show nothing; now the answer is made plain, and a failure
becomes a message plus a line in the log. `touchup_open` says when the original photo
is gone instead of opening blank. The window and the job database are marked
`_serializable = False` (`_hidden`): pywebview otherwise walks every public attribute
of the api object for functions, and walked the window's whole native object graph.

## Kept copies, finding the original, plain errors (0.15.0)

The page used to need each original at its first path; Sanal moves and renames files, so
marks, reviews, Fix reflections and Before / After failed *after* the work was done.
`pipeline/vault.py` keeps a byte copy of every original `process_one` reads and of each
finished photo's Shopify size (`~/ParakkatImageEditor/.vault/{originals,results}/<sha1 of the
job path>.<ext>`; settings `vault.keep` / `vault.keep_days`, pruned at start, waiting and stopped
photos never). The job stays keyed by the original's path; `Api._original` resolves where it was,
then the vault, then the copy kept for stopped photos. `learn.save_review / save_feedback /
attach_version` take a `source` (the copy to read) and file everything under the job path, and
never fail for a missing picture. `Api.relink_original` lets him point at the file for photos
edited before the vault (checked: readable, and `learn.same_photo` as the finished photo).
`queue.read_image` never raises; `why_unreadable` gives the reason; `main._guard` returns plain
sentences. Camera RAW is counted by the scanner and left alone unless `camera_raw.enabled` is on (0.16.0):
then `image_engine/rawdevelop.py` develops it in memory (rawpy / LibRaw: camera white balance, sRGB,
8-bit, `exposure_ev` −2…+3) and `queue.read_image` hands the result to the unchanged engine; see
`docs/camera-raw-plan.md`. `Api.touchup_open_marked` opens the Fix window with the painted
*black reflection* marks of a finished photo already outlined and picked.
Tests: `tests/test_vault_and_errors.py`, `tests/test_camera_raw.py`, `tests/test_marked_reflections.py`.

## Import / Edit tabs and the new Settings (0.17.0)

Spec and build order: `docs/ui-redesign-plan.md` (step 1 of 3 is in; the manual tools come next).
The page is still one file, `src/app/ui/index.html`. *Import* shows the board as pairs (original
left, edited photo right); `Api.list_jobs` returns the queue, the photos waiting for the check
(`review` status), the finished ones since `board.since` (set by `Api.clear_queue`), a `history`
count and per-photo `auto_removed` / `align_conf` / `retouch_conf`; `Api.history` lists earlier
ones. *Edit* is the old reflection window turned into a tab: the inbox plus one workbench (`#rvp`,
the same `rv` state machine, modes suggest / single / eyes), so every fix, mark and review is
learned exactly as before. `Api._automation` reports what the tool does alone (needs every
outline at `learning.reflections.auto_p` .95 *and* the replay precision `gate_auto` .95 over at
least 30 decisions). `src/app/maintenance.py` backs Settings: `storage_info` / `clear_work` (only
inside the app's own folder; the learned logs `touchup`, `review`, `feedback` are kept),
`find_old_copies` / `trash_copies` (Trash or Recycle Bin, only paths from the fresh scan) and
`system_check` (versions, writable folders, free disk, newer versions as information only; the
sealed Mac app cannot update parts one by one). Tests: `tests/test_maintenance.py`.

## Hand tools in the Edit tab (0.18.0)

Step 2 of `docs/ui-redesign-plan.md`. `image_engine/edittools.py` holds the pixel work (look-alike search on top of
`touchup.find_reflections`, grow / shrink, clone, recolour, soft brush weights); the session lives in `Api._touch` (a stack of
canvases with parallel lists `marks`, `batch`, `changed`, `keeps`, so one Undo takes any step back) and the calls are
`touchup_similar / adjust / erase / keep / heal / clone / colour`. Brush tools only act on the piece with its holes filled
(`touchup.inside_silhouette`) and never inside a keep area. Every action goes into `t["actions"]` and the `touchup` log entry
(`actions`); colour carries `learn: false` and is never used by any learning code. Tests: `tests/test_edit_tools.py`.

## Soften, blend, smudge, frame (0.19.0)

Step 3. `edittools.soften / blend / smudge` are plain pixel functions; `Api.touchup_soften / blend / smudge` go through
`_brush_edit(..., learn=False)`. `touchup_reframe(dy, scale, floor)` clamps its inputs, deep-copies the config, edits the kind's
`target_fill_ratio` / `body_centre_y` and the floor strength, and reopens the photo from the original (`touchup_open(path, _cfg)`);
it counts as a change and is refused after other fixes. `_measure_final()` logs the final framing; `learn.compare_summary` is
information only. Tests: `tests/test_edit_tools.py`.

## Error reports, Send log, re-edit (0.20.0)

`feedback_log.log_error` -> `auto_report` builds `logs/reports/report_<time>_<uuid>.zip` (tmp then replace; newest 10 kept;
`last_sent.txt` + `unsent_errors` drive the header chip). `Api._guard` logs every raised exception; `Api._err` is for caught
ones; `report_error` takes the page's errors; `main()` installs `sys.excepthook` / `threading.excepthook`. `send_report` adds
previews and settings and reveals the zip. `learn.photo_cfg` turns a photo's feedback tags into one-step nudges (opposites
cancel); `queue.process_one` applies them and records `feedback_used`. Tests: `tests/test_reports.py`.

## Modifying this safely

- Tuning a threshold or size? Edit `config/settings.default.json` (or put
  just that value in the machine-local `settings.local.json`, which is
  layered on top) — never a number buried in `src/`.
- Changing engine behavior? Each module in `src/image_engine/` has a single
  responsibility and a docstring explaining its design rationale — read it
  before changing the logic, not just the numbers.
- Every change to production behavior ships as a new version
  (`CHANGELOG.md` + `__version__` + a git tag) — Sanal's Claude can propose a
  diff to `settings.local.json` from feedback, but only Vivek tags a release.
