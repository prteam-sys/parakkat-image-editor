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
    """Returns None (never raises) for a file that doesn't match -- callers
    treat non-matching files as 'needs manual naming fix', they don't crash
    the batch over one bad filename."""
    name = Path(name).name
    m = _pattern_regex(cfg).match(name)
    if m:
        return ParsedName(**m.groupdict())
    m = _TEAM_RAW.match(name)
    if m:
        return ParsedName(sku=m["sku"].upper(), stage="raw", seq=m["seq"].zfill(2), ext=m["ext"])
    return None


def is_valid(name: str, cfg: dict) -> bool:
    return parse_filename(name, cfg) is not None


# --- Content for the in-app "Naming & Folders" guide tab -------------------
# Plain language, written for Sanal, not for a developer. The UI renders
# this HTML as-is so there is exactly one copy of the rules anywhere.

GUIDE_HTML = """
<h2>Naming &amp; Folders: how files move through the tool</h2>

<h3>The one rule that matters</h3>
<p>Every file name starts with the product's <b>SKU, exactly as it appears in
Shopify</b> (hyphens and dots included). Nothing else works without this.</p>
<pre>{SKU}__raw__{number}.jpg</pre>
<p>That is two underscores on each side of <code>raw</code>.</p>

<p><b>Example:</b> a bangle with SKU <code>PGB27-22-091</code></p>
<ul>
  <li><code>PGB27-22-091__raw__01.jpg</code>: what you drop in (Neuroviz output, before editing)</li>
  <li><code>PGB27-22-091__shopify__01.webp</code>: finished, Shopify size (1024 × 1024 .webp)</li>
  <li><code>PGB27-22-091__meta__01.jpg</code>: finished, Meta ad size</li>
  <li><code>PGB27-22-091__instagram__01.jpg</code>: finished, Instagram size</li>
</ul>
<p>If a product has more than one shot, number them <code>01</code>, <code>02</code>, <code>03</code>…</p>
<p>The team's usual raw names work too, no renaming needed:
<code>RAW PGB27-22-091_1.webp</code>, <code>RAW PGB27-22-091_2.webp</code>…</p>

<h3>Folders</h3>
<p>All inside the <b>ParakkatImageEditor</b> folder in your home folder.</p>
<table>
  <tr><th>Folder</th><th>What goes in it</th></tr>
  <tr><td><code>incoming</code></td><td>Drop raw Neuroviz output here, named as above, then press <i>Scan incoming folder</i> and <i>Run batch</i>.</td></tr>
  <tr><td><code>catalogue_masters</code></td><td>Your finished photo of the same shot, named the way you already name them: <code>PGB27-22-091_1.webp</code> for shot 1, <code>_2</code> for shot 2… (a photo named with just the SKU counts as shot 1). Used to catch mistakes. Without one, a photo is still processed but cannot be double-checked.</td></tr>
  <tr><td><code>output</code></td><td>Finished, ready-to-use images land here automatically, sorted into <code>shopify</code>, <code>meta</code> and <code>instagram</code>.</td></tr>
  <tr><td><code>exceptions</code></td><td>A copy of every photo the tool wasn't sure about. The <i>Exceptions</i> tab says why. These need your eyes and are not exported.</td></tr>
</table>

<h3>Why this matters</h3>
<p>Without the SKU in the file name, the tool can't tell which catalogue photo
to check against or how to name the finished files. A misnamed file is never
guessed at: it goes to Exceptions with a note saying what's wrong. Rename it
in <code>incoming</code> and scan again.</p>
"""
