"""Version checks: the installed bridge, its newest GitHub release and the newest VCDS on Ross-Tech's page."""
from __future__ import annotations

import json
import re

from .session import TESTED_VCDS_VERSION


def bridge_version() -> str:
    """Installed package version. importlib.metadata costs ~170 ms to import, so it is read only when asked."""
    import importlib.metadata
    try:
        return importlib.metadata.version("vcds-bridge")
    except importlib.metadata.PackageNotFoundError:
        return "0.1.0"


RELEASES_URL = "https://api.github.com/repos/Oskarhn/vcds-bridge/releases/latest"


def _ver_tuple(v: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", v or "")
    return tuple(int(x) for x in nums) if nums else (0,)


VCDS_DOWNLOAD_PAGE = "https://www.ross-tech.com/vcds/download/current.php"
_VCDS_INSTALLER_RE = re.compile(r"VCDS-Release-(\d+(?:\.\d+)+)-Installer\.exe", re.I)


def _latest_vcds(detected: str | None, version: str) -> dict:
    """Newest VCDS release on Ross-Tech's download page. Only reports it: the user installs VCDS themselves
    (the installer needs Administrator rights and their acceptance of Ross-Tech's license)."""
    import urllib.request
    out: dict = {"vcds_download_page": VCDS_DOWNLOAD_PAGE}
    try:
        req = urllib.request.Request(VCDS_DOWNLOAD_PAGE, headers={"User-Agent": f"vcds-bridge/{version}"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            m = _VCDS_INSTALLER_RE.search(resp.read(400_000).decode("utf-8", "replace"))
    except (OSError, TimeoutError, ValueError) as e:
        return {**out, "vcds_latest_release": None, "vcds_note": f"Ross-Tech unreachable ({e})"}
    latest = m.group(1) if m else None
    return {**out, "vcds_latest_release": latest,
            "vcds_update_available": bool(latest and detected and _ver_tuple(latest) > _ver_tuple(detected))}


def check_update(detected: str | None) -> dict:
    """Check GitHub Releases for a newer bridge release; degrades cleanly when offline."""
    import urllib.error  # ~120 ms of http/email modules, needed only here
    import urllib.request
    version = bridge_version()
    base = {"current_version": version, "tested_vcds_version": TESTED_VCDS_VERSION,
            "detected_vcds_version": detected, "update_command": "git pull && uv tool install --editable ."}
    base.update(_latest_vcds(detected, version))
    req = urllib.request.Request(RELEASES_URL, headers={"Accept": "application/vnd.github+json",
                                                        "User-Agent": f"vcds-bridge/{version}"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            rel = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {**base, "online": True, "latest_release": None, "update_available": False,
                    "note": "No GitHub release published yet; pull main or adapt dynamically with inspect + act."}
        return {**base, "online": False, "update_available": False, "note": f"GitHub returned HTTP {e.code}"}
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return {**base, "online": False, "update_available": False,
                "note": f"Offline or unreachable ({e}); continuing with local bridge and dynamic screen fallback."}
    tag = str(rel.get("tag_name") or "").lstrip("v")
    return {**base, "online": True, "latest_release": rel.get("tag_name"),
            "update_available": bool(tag and _ver_tuple(tag) > _ver_tuple(version)),
            "release_url": rel.get("html_url"), "release_name": rel.get("name")}
