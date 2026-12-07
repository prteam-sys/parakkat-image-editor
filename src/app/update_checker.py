"""
"Check for update" button. Asks GitHub for the repo's latest Release and
compares its tag (v0.3.0) with this app's version. If newer, the app shows
a button that opens the release page, where Sanal downloads the new .zip.

Replaces the earlier Sparkle/appcast plan, which was never wired up (its
build steps were placeholders and its feed URL pointed at a GitHub account
that doesn't host this repo). No signing keys, no feed to publish: a
GitHub Release is the whole update channel.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request


def _as_tuple(version: str) -> tuple:
    return tuple(int(p) for p in version.lstrip("vV").split(".") if p.isdigit())


def check_for_update(github_repo: str, current_version: str, timeout_sec: int = 8) -> dict:
    url = f"https://api.github.com/repos/{github_repo}/releases/latest"
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "parakkat-image-editor"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            release = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"ok": False, "error": "No published release found (or the update repo isn't public yet)."}
        return {"ok": False, "error": f"GitHub answered {e.code}"}
    except Exception as e:  # noqa: BLE001 -- offline / GitHub down shouldn't crash the UI
        return {"ok": False, "error": f"Couldn't reach GitHub ({e.__class__.__name__})"}

    latest = release.get("tag_name", "")
    return {
        "ok": True,
        "current_version": current_version,
        "latest_version": latest.lstrip("vV"),
        "update_available": _as_tuple(latest) > _as_tuple(current_version),
        "url": release.get("html_url"),
        "notes": release.get("body", ""),
    }
