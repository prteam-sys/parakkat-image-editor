"""
Naming convention: single source of truth.

Pattern (from config): {sku}__{stage}__{seq}.{ext}
Example:  PCH59__raw__01.jpg  ->  PCH59__shopify__01.jpg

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
    sku_re = cfg["naming_convention"]["sku_regex"]
    stages = "|".join(re.escape(s) for s in cfg["naming_convention"]["stage_values"])
    # {sku}__{stage}__{seq}.{ext}
    return re.compile(
        rf"^(?P<sku>{sku_re[1:-1]})__(?P<stage>{stages})__(?P<seq>[0-9]{{1,4}})\.(?P<ext>[A-Za-z0-9]+)$"
    )


def build_filename(sku: str, stage: str, seq: str | int, ext: str) -> str:
    sku = sku.strip().upper()
    if not re.match(r"^[A-Za-z0-9]{3,20}$", sku):
        raise NamingError(
            f"SKU '{sku}' doesn't look like a product code (3-20 letters/numbers, "
            f"no spaces or symbols). Example of a valid SKU: PCH59."
        )
    seq_str = str(seq).zfill(2)
    ext = ext.lower().lstrip(".")
    return f"{sku}__{stage}__{seq_str}.{ext}"


def parse_filename(name: str, cfg: dict) -> Optional[ParsedName]:
    """Returns None (never raises) for a file that doesn't match -- callers
    treat non-matching files as 'needs manual naming fix', they don't crash
    the batch over one bad filename."""
    m = _pattern_regex(cfg).match(Path(name).name)
    if not m:
        return None
    return ParsedName(**m.groupdict())


def is_valid(name: str, cfg: dict) -> bool:
    return parse_filename(name, cfg) is not None


# --- Content for the in-app "Naming & Folders" guide tab -------------------
# Plain language, written for Sanal, not for a developer. The UI renders
# this verbatim so there is exactly one copy of the rules anywhere.

GUIDE_MARKDOWN = """
# Naming & Folders — how files move through the tool

## The one rule that matters

Every file name starts with the **product code (SKU)** — the same code you'd
see on the product tag or in Shopify. Nothing else works without this.

```
{SKU}__{stage}__{number}.{filetype}
```

**Example:** a chain with product code `PCH59` —

- `PCH59__raw__01.jpg`       (straight out of Neuroviz, before editing)
- `PCH59__retouched__01.jpg` (after this tool's alignment + retouch pass)
- `PCH59__shopify__01.jpg`   (final export, Shopify size)
- `PCH59__meta__01.jpg`      (final export, Meta ad size)
- `PCH59__instagram__01.jpg` (final export, Instagram size)

If a product has more than one shot, number them `01`, `02`, `03`...

## Folders

| Folder | What goes in it |
|---|---|
| `incoming/` | Drop raw Neuroviz output here. The tool watches this folder. |
| `catalogue_masters/` | One reference photo per SKU — what the real product looks like on Shopify. Used to catch mistakes. |
| `output/` | Finished, ready-to-use exports land here automatically, already sorted and named. |
| `exceptions/` | Anything the tool wasn't confident about. Needs your eyes before it ships. |

## Why this matters

Without the SKU in the filename, the tool has no way to know which
catalogue photo to check a product against, or which finished folder a file
belongs in. A misnamed file doesn't get silently guessed at — it gets
stopped and shown to you in Exceptions with a note saying what's wrong.

## What the tool does on its own

Every file the tool produces is named and filed this same way, automatically —
you'll never need to manually sort or rename an output.
"""
