"""
Sparkle handles the actual update UI/download natively on macOS (see
packaging/macos/). This module is a thin, optional manual "Check now"
button for the Settings tab -- it just reads the appcast and reports the
latest version, it doesn't install anything itself (Sparkle owns that).
"""

from __future__ import annotations

import urllib.request
import xml.etree.ElementTree as ET


def check_for_update(appcast_url: str, timeout_sec: int = 6) -> dict:
    try:
        with urllib.request.urlopen(appcast_url, timeout=timeout_sec) as resp:
            xml_bytes = resp.read()
    except Exception as e:  # noqa: BLE001 -- offline / feed down shouldn't crash the UI
        return {"ok": False, "error": str(e)}

    try:
        ns = {"sparkle": "http://www.andymatuschak.org/xml-namespaces/sparkle"}
        root = ET.fromstring(xml_bytes)
        item = root.find(".//item")
        if item is None:
            return {"ok": False, "error": "no_items_in_feed"}
        version = item.findtext("sparkle:version", default="unknown", namespaces=ns)
        notes = item.findtext("description", default="")
        return {"ok": True, "latest_version": version, "notes": notes}
    except ET.ParseError as e:
        return {"ok": False, "error": f"bad_feed_xml: {e}"}
