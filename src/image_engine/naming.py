"""
Naming convention: single source of truth.

Pattern (from config): {sku}__{stage}__{seq}.{ext}
Example:  PGB27-22-091__raw__01.jpg  ->  PGB27-22-091__shopify__01.webp

SKU = the product's real Shopify SKU. Those contain hyphens and dots
(PGB27-22-091, PGGBR4-20.5-094); an earlier letters-and-digits-only rule
rejected every real SKU. Underscores stay forbidden so "__" can only ever
be the separator.

Every module that writes a file calls `build_filename()` here instead of
formatting strings itself, so the convention can never drift between
modules. Every module that needs to know a file's SKU calls `parse_filename()`
here instead of re-implementing a regex.

This is also what the in-app "Naming & Folders" tab renders documentation
from (see src/app/ui/naming_guide.html) -- the docstrings and constants
below are the actual content, not just comments, so the UI and the code
can never fall out of sync.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


# Every image type the tool reads (incoming raws, catalogue photos, library).
# Neuroviz delivers .webp; a list without it silently skipped every raw.
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"}

# Camera RAW files: counted and left alone unless Settings -> Camera RAW is switched on (then developed in memory, see image_engine/rawdevelop.py).
CAMERA_RAW_EXTENSIONS = {".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".dng", ".orf", ".rw2",
                         ".raf", ".pef", ".srw", ".3fr", ".erf", ".kdc", ".mrw", ".x3f", ".iiq", ".rwl"}

SKU_REGEX = r"[A-Za-z0-9][A-Za-z0-9.\-]{1,39}"


class NamingError(ValueError):
    pass


@dataclass(frozen=True)
class ParsedName:
    sku: str
    stage: str
    seq: str
    ext: str

    @property
    def filename(self) -> str:
        return build_filename(self.sku, self.stage, self.seq, self.ext)


def _pattern_regex(cfg: dict) -> re.Pattern:
    stages = "|".join(re.escape(s) for s in cfg["naming_convention"]["stage_values"])
    # {sku}__{stage}__{seq}.{ext}
    return re.compile(
        rf"^(?P<sku>{SKU_REGEX})__(?P<stage>{stages})__(?P<seq>[0-9]{{1,4}})\.(?P<ext>[A-Za-z0-9]+)$"
    )


def build_filename(sku: str, stage: str, seq: str | int, ext: str) -> str:
    sku = sku.strip().upper()
    if not re.fullmatch(SKU_REGEX, sku):
        raise NamingError(
            f"SKU '{sku}' doesn't look like a product code (letters, numbers, "
            f"hyphens and dots only). Example of a valid SKU: PGB27-22-091."
        )
    seq_str = str(seq).zfill(2)
    ext = ext.lower().lstrip(".")
    return f"{sku}__{stage}__{seq_str}.{ext}"


# The team's existing raw naming, "RAW PGB21-26-091_1.webp" / "Raw ..._2",
# accepted as-is so nobody has to rename Neuroviz output by hand.
_TEAM_RAW = re.compile(
    rf"^raw[ _-]+(?P<sku>{SKU_REGEX})_(?P<seq>[0-9]{{1,4}})\.(?P<ext>[A-Za-z0-9]+)$", re.IGNORECASE
)


def parse_filename(name: str, cfg: dict) -> Optional[ParsedName]:
    """Returns None (never raises) for a file that doesn't match. A
    non-matching photo is still edited; it just has no SKU to double-check."""
    name = Path(name).name
    m = _pattern_regex(cfg).match(name)
    if m:
        return ParsedName(**m.groupdict())
    m = _TEAM_RAW.match(name)
    if m:
        return ParsedName(sku=m["sku"].upper(), stage="raw", seq=m["seq"].zfill(2), ext=m["ext"])
    return None


def finished_stem(parsed: ParsedName) -> str:
    """Name of the finished photo, the way Sanal already names his:
    RAW PGB21-26-091_3.webp (or PGB21-26-091__raw__03.jpg) -> PGB21-26-091_3."""
    return f"{parsed.sku}_{int(parsed.seq)}"


# Names never stop a photo from being edited; they only pick the finished
# photo's name. That name is never the raw's own, so an original is never
# overwritten, and the scanner can tell the pair apart.
EDITED_SUFFIX = " edited"
_RAW_TOKEN = re.compile(r"^raw[ _.\-]+|[ _.\-]+raw$", re.IGNORECASE)


def output_stem(name: str, cfg: dict) -> str:
    """RAW PGB21-26-091_01.webp -> PGB21-26-091_1 (Sanal's style);
    RAW Necklace new.webp -> Necklace new; IMG_1234.jpg -> IMG_1234 edited."""
    parsed = parse_filename(name, cfg)
    if parsed and parsed.stage == "raw":
        return finished_stem(parsed)
    stem = Path(name).stem
    bare = _RAW_TOKEN.sub("", stem).strip()
    return bare if bare and bare != stem else stem + EDITED_SUFFIX


_SHOT_SUFFIX = re.compile(r"[ _]\d{1,3}$")


def label_sku(name: str, cfg: dict) -> Optional[str]:
    """The SKU to print under the product, or None. From the parsed name,
    or from a name like "RAW PIDRMG116-053 2.webp" (shot number after a
    space) that the strict parser leaves alone. Only text that looks like
    a Parakkat SKU counts: letters and digits with a hyphen."""
    parsed = parse_filename(name, cfg)
    if parsed:
        return parsed.sku
    stem = _SHOT_SUFFIX.sub("", output_stem(name, cfg).removesuffix(EDITED_SUFFIX))
    if re.fullmatch(SKU_REGEX, stem) and "-" in stem and re.search(r"\d", stem):
        return stem.upper()
    return None


def is_valid(name: str, cfg: dict) -> bool:
    return parse_filename(name, cfg) is not None


# --- Content for the in-app "Naming & Folders" guide tab -------------------
# Plain language, written for Sanal, not for a developer. The UI renders
# this HTML as-is so there is exactly one copy of the rules anywhere.

GUIDE_HTML = """
<h2>How the tool works</h2>
<ol>
  <li><b>Pick your folder.</b> On <i>Import</i>, press <i>Choose folder</i> and
  pick the folder the photos are already in: nothing needs to be copied anywhere,
  and editing starts at once. Subfolders are included, so keep your folders exactly
  as you like them. A few photos from different places? Press <i>Choose photos</i>.</li>
  <li><b>It edits every photo</b>, folder by folder, in name order, whatever the
  photos are called. A photo whose finished version is already there is left
  alone.</li>
  <li><b>Finished photos land next to the original</b> (1024 &times; 1024 webp, for
  Shopify), plus a <code>Meta</code> and an <code>Instagram</code> size in
  subfolders. Prefer them all in one place? Choose <i>One separate folder</i>:
  it copies your subfolders there.</li>
  <li><b>New photos start by themselves</b> while <i>Start new photos
  automatically</i> is on: drop photos into the folder and they get done.</li>
  <li><b>The results</b> appear on <i>Import</i> as pairs: your original on the left, the
  edited photo on the right. Click a pair to look closer and review it. When a batch is done,
  press <i>Clear queue</i> to empty the board for the next batch: nothing is deleted, the photos
  stay where they were saved, and the earlier ones can be looked at again under <i>earlier photos</i>.</li>
  <li><b>The Edit tab</b> is where you are needed. It lists the photos waiting for your check
  of the black reflections and the photos the tool stopped on (with the reason; nothing is saved
  for those). For a stopped photo, fix it by hand and press <i>Done, I fixed it</i>, press <i>Try
  again</i>, or press <i>Tell the tool&hellip;</i> (paint where the piece is or what is wrong, and say
  why) or <i>Add my version&hellip;</i> (your own retouched photo of the same shot). To work on a
  photo that is already finished, press <i>Open in Edit</i> on its pair. In the Edit tab, paint <i>A black reflection</i>
  over a reflection you see and press <i>Fix the reflections I marked</i>: the photo opens with that
  black already outlined and picked, ready for <i>Remove</i>. Everything you do in the Edit tab teaches the tool.</li>
  <li><b>Tiny black reflections</b> (a few pixels across) are not listed by the tool: a
  photo has dozens of tiny dark specks and listing them all would bury the real ones
  (the darkest are filled in automatically). In the Edit tab, <b>zoom in</b> (mouse
  wheel) and <b>tap</b> the speck, drag a <b>loop</b> round it, or <b>paint</b> it:
  all three reach a speck of 3 pixels. Paint always works; a tap or loop is refused
  only when the spot is hardly darker than the gold around it.</li>
</ol>

<h3>What the tool changes</h3>
<ul>
  <li><b>Colour: never.</b> Yellow, rose, antique, two-tone, enamel and stones keep
  exactly the shade they were shot in.</li>
  <li><b>Small black specks on the gold</b> (dust, pits, the camera lens mirrored in
  a bead) are filled with the gold around them. Granulation, openings and eyes
  are kept.</li>
  <li><b>Dark reflections on the gold</b> (the studio and camera mirrored in polished
  metal) are softened into a richer gold. Fine lines, engraving, painted eyes,
  the dark outline and deep areas like the inside of a bangle are kept.</li>
  <li><b>The floor reflection</b> under the product is darkened, and the product is
  straightened, centred and sized the same way every time. The size follows the
  kind of piece in the SKU, as on your store photos: rings and earrings smaller,
  idols a little smaller, necklaces bigger and higher.</li>
</ul>
<p><b>Teach the tool</b>: open any finished photo and review it under the pictures.
Press <i>Good as it is</i>, or mark what's wrong (too big, gold too dark, specks left...)
and press <i>Save review</i>. If you retouch a photo yourself, press <i>Add my version</i>
and pick your file. In <i>Reviews &amp; learning</i> the tool suggests changes once enough
reviews agree; press <i>Use this</i> to make new photos come out that way, or
<i>Undo the last change</i>. <i>Send reviews</i> packs them up for the next update.</p>
<p><b>Learn from your photo bank</b>: in <i>Reviews &amp; learning</i>, under <i>Learn from the photo bank</i>,
add the folders (or single photos) where your RAW photos, Neuroviz output and Final retouched photos are
&mdash; as many as you like for each. They are only read, never moved or changed. Press <i>Study the photos</i>:
the tool edits your RAW photos in memory and measures how far it is from your finals. Press it again to carry
on (what is measured is remembered). When your finals agree and photos held back for checking confirm it, a change
appears under <i>What the tool can change now</i>. <i>Make the pack</i> prepares pictures and numbers for your
Claude: attach them, press <i>Copy the instruction</i>, paste it, then paste Claude's answer back and
<i>Send to Vivek&hellip;</i>.</p>
<p><b>Tell the tool</b> (marks and feedback): on a photo in the <i>Edit</i> tab (a stopped photo, or
<i>Tell the tool</i> on any photo you open there) pick what a mark means &mdash; <i>The whole piece</i>, <i>Something is
wrong here</i>, <i>A black reflection</i> or <i>Fine as it is</i> &mdash; and paint it on the photo (zoom
with the wheel, <i>Move</i> drags). Tick what is wrong, add a note and press <i>Save feedback</i>:
it is saved with the photo and travels in <i>Send reviews</i>. Paint <i>The whole piece</i> over a photo
the tool couldn't find the piece on and press <i>Save and try again</i>: the photo is edited again
using your outline. With marks or ticked problems on a photo, <i>Save and re-edit</i> edits it again with them: it moves the size, place, gold or floor one step the way you said. If that fails, it is logged. <i>Add my version&hellip;</i> keeps your own retouch beside it; the tool learns
the size and place from it.</p>
<p><b>Send log</b> (top bar or Edit tab): when something goes wrong the tool writes it to its log by itself and builds a small report (the text, a small preview of the photo, and your settings). Press <i>Send log</i>: the folder opens with the newest report zip; send that file to Vivek. A <i>Problem (N)</i> chip in the top bar shows when errors happened since the last send.</p>
<p><b>Big black camera reflections</b> (the camera or the photographer mirrored as a
black shape on polished gold): after the tool retouches a photo, it waits in the Edit tab; open it and you see
the photo and the black patches it thinks are reflections outlined in
<b>pink</b>. <b>Tap an outline to pick it</b> (it turns red); each picked one is rebuilt
in the piece's own gold, keeping a soft shadow so it still looks polished. If you see
a black patch it didn't outline, tap it and it is outlined for you; if a tap can't
get it, <b>hold and drag a loop all the way round it</b> and let go: the black inside
the loop is outlined for you. To choose the exact area yourself, <b>zoom in</b> (mouse wheel, or pinch on the trackpad), press <b>Paint</b> and paint over the black; painting again adds to it. <b>Move</b> (or hold the space bar) drags the photo; <b>Fit</b> shows all of it again. Then press the
big button: the photo is finished and every size is saved. <i>Show without them</i>
previews the removal first and <i>Undo</i> takes it back. <i>Show original</i> puts the original beside the photo.
<i>Skip for now</i> leaves a photo waiting and goes on to the next; <i>Back to the list</i> returns to the
Edit list, where the photos wait for you (<i>Check the reflections</i>, or
<i>Finish them all as they are</i> to save them untouched). An outline can be wrong (an
opening, a crease, an eye): pick only real reflections. <b>The tool learns from what
you pick, what you leave and what you paint</b>: outlines that look like ones you removed before are <b>amber</b>. When it has proved itself on your own choices, <i>Reviews &amp; learning</i> offers to pick them for you (you can still untick), and later to finish photos without waiting for you. Openings, the outline and shading are left alone even
if tapped. To skip the check, switch off <i>Check the black reflections before a photo is finished</i> in
<i>Settings &rarr; Automation</i>; you can still fix a finished photo with <i>Open in Edit</i>.</p>
<p><b>Automation.</b> The tool finishes a photo by itself only when it is at least 95% sure of every black
reflection on it, <i>and</i> replaying your own past decisions shows it would have been right 95% of the time
over at least 30 of them. Until both are true, everything it is unsure about waits for you in <i>Edit</i>. The
chip at the top of <i>Import</i> says what it does now; <i>Reviews &amp; learning</i> shows the evidence.</p>
<p><b>The tools in <i>Edit</i>.</b> <i>Pick</i> (P): tap a black or drag a loop round it. <i>Magic</i> (M): tap one black and
the ones like it are picked too; the slider says how alike. <i>Paint</i> (B): the exact area. <i>Eraser</i> (E): takes a part out
of an outline. <i>Heal</i> (J): paint any spot and it is rebuilt from the gold around it. <i>Keep</i> (K): paint what must be left
alone. <i>Clone</i> (S): click the part to copy from, then paint where it should go (Alt-click picks another source). <i>Colour</i>
(C): changes the colour under the brush by hand; the tool never learns this, it keeps gold exactly as shot. <i>Soften</i> (F)
lightens a black only part-way (the strength slider); <i>Blend</i> (L) evens out the area under the brush; <i>Smudge</i> (G) drags
the picture along your stroke. <i>Frame and floor</i> nudges the piece up or down, bigger or smaller, and the floor reflection
stronger or weaker; do it first, before any fixes. <i>Pick all / none /
invert</i>, <i>Grow</i> and <i>Shrink</i> change the picked outlines. <i>Undo</i> takes the last step back. What you do here teaches the
tool, except colour, soften, blend, smudge and frame.</p>
<p><b>SKU under the product (when you need it).</b> The finished photos never have
it, so they are ready as they are. When you want it, press <i>Add SKU</i> on a
photo (open it from the <i>Results</i>), or <i>Add SKU labels</i>
for all of them. A copy of each size, with the SKU in small white letters below the
piece as on the catalogue photos, goes into a <code>With SKU</code> folder next to
the finished photos; the finished photos themselves are not changed. The SKU is read
from the file name (<code>RAW PGB21-26-091_1.webp</code> &rarr; PGB21-26-091); a photo
whose name has no SKU gets no copy.</p>
<p>Antique or oxidised pieces, where dark recesses are part of the finish: check
the first few results, and tell us in <i>Feedback</i> if a finish was lightened.</p>

<h3>Settings tools</h3>
<ul>
  <li><b>Clear all work data</b> (<i>Settings &rarr; Storage &amp; clean-up</i>) empties the lists and the tool's work copies. It
  asks first and says how much it will clear. It never touches your photos, the finished photos, or anything the tool
  has learned (reviews, marks, the photo bank, your fixes, your settings). Photos still in your folder that have no
  finished photo yet are picked up again on the next check.</li>
  <li><b>Older copies of this tool</b> looks in the usual places (Applications, Downloads, Desktop, Documents) for
  older downloads of the app and lists them with their version, size and date. You tick the ones to remove; they go to the
  Trash (Recycle Bin on Windows), not away for good. The copy you are running and the tool's own data folder are never listed.</li>
  <li><b>Check this computer</b> lists the parts the tool needs and their versions (Python, OpenCV, NumPy and the rest), whether the
  folders can be written to, and how much disk space is free. <i>Run the self-check</i> edits one made-up product through the real
  engine to prove everything works. The parts are packed inside the app and tested together, so they move forward only with a new
  version of the app: a newer one listed is information, not something to install.</li>
</ul>

<h3>File names</h3>
<p>Any name works; the original is never changed or overwritten. The finished
photo is named from it:</p>
<ul>
  <li><code>RAW PGB21-26-091_1.webp</code> &rarr; <code>PGB21-26-091_1.webp</code></li>
  <li><code>RAW Necklace new.png</code> &rarr; <code>Necklace new.webp</code></li>
  <li><code>IMG_1234.jpg</code> &rarr; <code>IMG_1234 edited.webp</code></li>
</ul>
<p>Names like <code>RAW PGB21-26-091_1</code> (the SKU exactly as in Shopify,
then the shot number) also let the tool double-check the result against the
catalogue photo of the same shot.</p>
<p>A finished photo is recognised by sitting next to its original. One on its
own (its original renamed or moved away) is edited like any other photo and
saved with <code>edited</code> added; delete that copy if you don't need it.</p>

<h3>If you move or rename an original</h3>
<p>The tool keeps a private copy of every original it edits, and of each finished photo, inside its
own folder (<i>Settings &rarr; Storage &amp; clean-up</i>, kept 120 days, removable there). So marking
areas, feedback, <i>Fix reflections</i> and the Before / After view keep working after you move,
rename or delete the original. A photo edited before this was added has no copy: if the tool
says it can't find the original, press <i>Find the original&hellip;</i> and pick the file. The
tool checks it is the same shot when it has the finished (or retouched) photo to compare with;
otherwise it only checks that the file name doesn't name another product, and tells you it
could not compare.</p>
<p>A photo the tool says it <b>couldn't open</b> is usually empty (still copying, or an
iCloud / OneDrive file not downloaded yet), damaged, or not a photo; the message says which.
Camera RAW files (CR2, NEF, ARW, DNG &hellip;) are counted and left alone until you switch on
<i>Settings &rarr; Camera RAW &rarr; Edit camera RAW files</i>. Then the tool develops each one in memory
(white balance as the camera set it; the RAW file itself is never changed) and edits it like any other
photo. <b>This is new and not yet checked against photos from your camera:</b> look at the first results
and, if they come out too dark or too light, move <i>Brightness</i> in <i>Settings &rarr; Camera RAW</i>.
If another file has the same name beside a RAW (the camera's JPEG, a converted DNG, a TIFF), the RAW is the one edited, once. A RAW the tool cannot
decode is explained in the card, and you can still export it as JPEG, PNG, TIFF or WebP.</p>

<h3>To have a photo redone</h3>
<p>Delete its finished photo (e.g. <code>PGB21-26-091_1.webp</code>). The tool
sees the raw has no finished photo and does it again.</p>

<h3>Double-checking (optional)</h3>
<p>In <i>Settings</i>, point "Double-check against" at a folder of finished
catalogue photos named like <code>PGB21-26-091_1.webp</code>. Each result is
then compared with the same shot there, to catch a wrong product or a missing
piece.</p>
"""
