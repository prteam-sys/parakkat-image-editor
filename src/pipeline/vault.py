"""
A copy of every original the tool reads, and of each finished photo's Shopify size, kept inside the app's own folder.

Sanal keeps his own folders and the tool edits the files where they are; he then moves, renames or deletes them.
Everything that comes back to a photo later (feedback marks, reviews, Fix reflections, the Before / After view,
his own version) used to need the file at its first path, and failed when it was gone, after he had done the work
of marking it. With the vault they work from the kept copy; the job is still keyed by the original's path.

Nothing here ever raises: a full disk or a locked file must never stop an edit or a save.
"""

from __future__ import annotations

import hashlib
import shutil
import time
from pathlib import Path

_KINDS = ("originals", "results")


def _name(key: Path | str, suffix: str) -> str:
    return hashlib.sha1(str(key).encode("utf-8")).hexdigest()[:16] + suffix.lower()


def _dest(folder: Path | str, kind: str, key: Path | str, suffix: str) -> Path:
    return Path(folder) / kind / _name(key, suffix)


def _keep(folder, kind: str, key: Path, src: Path) -> Path | None:
    if not folder:
        return None
    try:
        src = Path(src)
        dest = _dest(folder, kind, key, src.suffix)
        # Current = same size and copied after the source was last changed (a same-size replacement is recopied).
        if dest.exists() and dest.stat().st_size == src.stat().st_size and dest.stat().st_mtime_ns >= src.stat().st_mtime_ns:
            return dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        shutil.copyfile(src, tmp)
        tmp.replace(dest)
        # A different extension kept earlier for the same key (the photo was replaced by another type) is stale.
        for old in dest.parent.glob(dest.stem + ".*"):
            if old != dest and old.suffix != ".part":
                old.unlink(missing_ok=True)
        return dest
    except OSError:
        return None


def _find(folder, kind: str, key: Path) -> Path | None:
    if not folder:
        return None
    stem = _name(key, "")
    try:
        return next((p for p in (Path(folder) / kind).glob(stem + ".*") if p.suffix != ".part" and p.is_file()), None)
    except OSError:
        return None


def keep_original(folder, key: Path, src: Path | None = None) -> Path | None:
    """Copy the original at `key` (or the file picked in its place) into the vault. Once; again if its size changed."""
    return _keep(folder, "originals", Path(key), Path(src or key))


def keep_result(folder, key: Path, finished: Path) -> Path | None:
    """Copy a finished photo (its Shopify size) into the vault, under the original's key."""
    return _keep(folder, "results", Path(key), Path(finished))


def find_spare(folder, key: Path, exceptions: Path | str | None = None) -> Path | None:
    """A copy of the original that is not the file itself: the vault's, else the one the tool put in Needs your eyes."""
    key = Path(key)
    kept = _find(folder, "originals", key)
    if kept is not None:
        return kept
    if exceptions:
        try:
            copy = Path(exceptions) / key.name
            if copy.is_file():
                return copy
        except OSError:
            pass
    return None


def find_original(folder, key: Path, exceptions: Path | str | None = None, readable=None) -> Path | None:
    """The original now: where it was, else a copy (find_spare). If `readable(file)` is given and the file in place
    is not the size of the kept copy, an unreadable one (empty, cut off) is passed over for the kept copy."""
    key = Path(key)
    try:
        if key.is_file():
            kept = _find(folder, "originals", key)
            if (kept is None or readable is None or key.stat().st_size == kept.stat().st_size
                    or (key.stat().st_size > 0 and readable(key))):
                return key
            return kept
    except OSError:
        pass
    return find_spare(folder, key, exceptions)


def find_result(folder, key: Path, recorded: Path | None = None) -> Path | None:
    """The finished photo now: the file the tool wrote if it is still there, else the vault's copy."""
    try:
        if recorded is not None and Path(recorded).is_file():
            return Path(recorded)
    except OSError:
        pass
    return _find(folder, "results", Path(key))


def usage(folder) -> dict:
    """{"files": n, "bytes": b} of everything kept."""
    n = b = 0
    if folder:
        for kind in _KINDS:
            for p in (Path(folder) / kind).glob("*"):
                try:
                    if p.is_file() and p.suffix != ".part":
                        n += 1
                        b += p.stat().st_size
                except OSError:
                    continue
    return {"files": n, "bytes": b}


def clear(folder, protect: set[str] = frozenset()) -> int:
    """Remove the copies, except the ones whose key hash is in `protect` (photos still waiting or stopped)."""
    removed = 0
    if not folder:
        return 0
    for kind in _KINDS:
        for p in (Path(folder) / kind).glob("*"):
            if p.stem in protect:
                continue
            try:
                p.unlink()
                removed += 1
            except OSError:
                continue
    return removed


def protected(paths) -> set[str]:
    """The vault names (without extension) of these photo paths."""
    return {_name(p, "") for p in paths}


def prune(folder, jobs: list[dict], days: float) -> int:
    """Remove the copies of photos finished more than `days` days ago, and copies of nothing the database knows
    that are that old. `jobs` = rows with path, status and finished_at. Waiting and stopped photos keep theirs."""
    if not folder or days <= 0:
        return 0
    cutoff = time.time() - days * 86400
    live = {_name(j["path"], ""): j for j in jobs}
    removed = 0
    for kind in _KINDS:
        for p in (Path(folder) / kind).glob("*"):
            try:
                j = live.get(p.stem)
                if j is None:
                    old = p.stat().st_mtime < cutoff
                else:
                    old = j["status"] in ("done", "handled") and (j.get("finished_at") or time.time()) < cutoff
                if old:
                    p.unlink()
                    removed += 1
            except OSError:
                continue
    return removed
