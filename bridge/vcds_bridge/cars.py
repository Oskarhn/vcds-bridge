"""The car book: one folder per car, in the user's Documents, that a person can browse without knowing VCDS.

    Documents/VCDS Bridge/
        Audi A3 2016/
            index.html                         <- everything done to this car, newest first
            2026-12-08 14.03 Auto-Scan.html    <- reports, ready to print or give to a customer
            2026-12-08 14.10 Fault codes 53.html
            Technical details/                 <- VCDS's own text, CSV logs, screenshots, change records
            .vcds-car.json                     <- what the bridge knows about the car (hidden on purpose)

A car is found by the VIN fingerprint in .vcds-car.json, not by the folder's name, so the user can rename folders and
sort them into one level of subfolders (e.g. "Customers/Audi A3 2016"). Before an Auto-Scan has read the VIN, files go to "Car not identified yet".
Nothing here may fail a read: the caller catches and logs whatever goes wrong.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shutil
import time
from pathlib import Path

from .parsers import redact_vins

MARKER = ".vcds-car.json"
DETAILS = "Technical details"
UNKNOWN = "Car not identified yet"
MAX_ENTRIES = 2000

WMI_MAKE = {"WVW": "VW", "WVG": "VW", "WV1": "VW", "WV2": "VW", "WV3": "VW", "3VW": "VW", "9BW": "VW",
            "1VW": "VW", "LFV": "VW", "LSV": "VW", "WAU": "Audi", "WUA": "Audi", "TRU": "Audi", "WA1": "Audi",
            "TMB": "Skoda", "TMP": "Skoda", "VSS": "Seat", "VSE": "Seat", "WP0": "Porsche", "WP1": "Porsche",
            "SCB": "Bentley", "ZHW": "Lamborghini"}
# Two-character VAG chassis codes (VCDS: "Chassis Type: 8V (5Q0)"). Only codes that name one model line.
CHASSIS_MODEL = {
    "1K": "VW Golf 5", "5K": "VW Golf 6", "AU": "VW Golf 7", "5G": "VW Golf 7", "CD": "VW Golf 8",
    "3C": "VW Passat", "3G": "VW Passat", "6R": "VW Polo", "AW": "VW Polo", "5N": "VW Tiguan",
    "AD": "VW Tiguan", "BW": "VW Tiguan", "7P": "VW Touareg", "CR": "VW Touareg", "1T": "VW Touran",
    "5T": "VW Touran", "2K": "VW Caddy", "SK": "VW Caddy", "7H": "VW Transporter T5", "7E": "VW Transporter T5",
    "SG": "VW Transporter T6", "2H": "VW Amarok", "A1": "VW T-Roc", "C1": "VW T-Cross", "3H": "VW Arteon",
    "E1": "VW ID.3", "E2": "VW ID.4", "7N": "VW Sharan", "5C": "VW Beetle", "BJ": "VW Jetta",
    "8P": "Audi A3", "8V": "Audi A3", "8Y": "Audi A3", "8K": "Audi A4", "8W": "Audi A4", "8T": "Audi A5",
    "F5": "Audi A5", "4F": "Audi A6", "4G": "Audi A6", "4A": "Audi A6", "4H": "Audi A8", "4N": "Audi A8",
    "8U": "Audi Q3", "F3": "Audi Q3", "8R": "Audi Q5", "FY": "Audi Q5", "4L": "Audi Q7", "4M": "Audi Q7",
    "GA": "Audi Q2", "8X": "Audi A1", "GB": "Audi A1", "8J": "Audi TT", "FV": "Audi TT", "GE": "Audi e-tron",
    "1Z": "Skoda Octavia", "5E": "Skoda Octavia", "NX": "Skoda Octavia", "3T": "Skoda Superb",
    "3V": "Skoda Superb", "5J": "Skoda Fabia", "NJ": "Skoda Fabia", "5L": "Skoda Yeti", "NS": "Skoda Kodiaq",
    "NU": "Skoda Karoq", "NW": "Skoda Scala", "5A": "Skoda Enyaq",
    "1P": "Seat Leon", "5F": "Seat Leon", "KL": "Seat Leon", "6J": "Seat Ibiza", "KJ": "Seat Ibiza",
    "KH": "Seat Ateca", "KN": "Seat Tarraco", "5P": "Seat Altea",
}
_YEAR_CODES = "ABCDEFGHJKLMNPRSTVWXY123456789"  # VIN position 10, a 30-year cycle starting 1980 / 2010


def library_root(cfg) -> Path:
    """VCDS_BRIDGE_LIBRARY, else config library_dir, else <Documents>/VCDS Bridge."""
    chosen = os.environ.get("VCDS_BRIDGE_LIBRARY") or getattr(cfg, "library_dir", None)
    return Path(chosen) if chosen else _documents() / "VCDS Bridge"


def _documents() -> Path:
    if os.name == "nt":
        try:  # the real Documents folder, also when Windows moved it (OneDrive, another drive)
            import ctypes
            from ctypes import wintypes
            from uuid import UUID
            guid = (ctypes.c_byte * 16)(*UUID("FDD39AD0-238F-46AF-ADB4-6C85480369C7").bytes_le)
            out = wintypes.LPWSTR()
            if ctypes.windll.shell32.SHGetKnownFolderPath(guid, 0, None, ctypes.byref(out)) == 0:
                path = out.value
                ctypes.windll.ole32.CoTaskMemFree(out)
                if path:
                    return Path(path)
        except (OSError, AttributeError, ValueError):
            pass
    else:
        try:
            dirs = (Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "user-dirs.dirs").read_text()
            m = re.search(r'^XDG_DOCUMENTS_DIR="([^"]+)"', dirs, re.M)
            if m:
                return Path(m.group(1).replace("$HOME", str(Path.home())))
        except OSError:
            pass
    return Path.home() / "Documents"


def model_year(vin: str | None) -> int | None:
    if not vin or len(vin) != 17 or vin[9] not in _YEAR_CODES:
        return None
    year = 1980 + _YEAR_CODES.index(vin[9])
    while year + 30 <= time.localtime().tm_year + 1:
        year += 30
    return year


def car_name(vin: str | None, chassis: str | None) -> str:
    """'Audi A3 2016'; less when less is known ('VW 8V 2016', 'Car 8V')."""
    code = (chassis or "").split()[0].upper()[:2] if (chassis or "").split() else ""
    model = CHASSIS_MODEL.get(code)
    make = WMI_MAKE.get((vin or "")[:3].upper())
    if model and make and not model.startswith(make):
        model = None  # chassis table and VIN disagree: say only what the VIN says
    name = model or " ".join(x for x in (make or "Car", code) if x)
    year = model_year(vin)
    return _safe(f"{name} {year}" if year else name)


def _safe(name: str) -> str:
    """A folder or file name every OS and cloud drive accepts."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name).strip(" .")
    return re.sub(r"\s+", " ", name)[:120] or "Car"


def _fingerprint(vin: str) -> str:
    return hashlib.sha256(vin.strip().upper().encode()).hexdigest()[:16]


def _read_marker(folder: Path) -> dict:
    try:
        data = json.loads((folder / MARKER).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_marker(folder: Path, data: dict) -> None:
    tmp = folder / (MARKER + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, folder / MARKER)


def car_folder(root: Path, vehicle: dict) -> Path:
    """This car's folder: found by its VIN fingerprint wherever the user renamed it, else made."""
    vin = vehicle.get("vin")
    root.mkdir(parents=True, exist_ok=True)
    if not vin:
        folder = root / UNKNOWN
        folder.mkdir(exist_ok=True)
        return folder
    fp = _fingerprint(vin)
    for marker in _markers(root):
        if _read_marker(marker.parent).get("fingerprint") == fp:
            return marker.parent
    base = car_name(vin, vehicle.get("chassis"))
    folder, n = root / base, 1
    while folder.exists():  # a second car of the same model and year: tell them apart by the VIN's end
        n += 1
        folder = root / (f"{base} ({vin[-4:]})" if n == 2 else f"{base} ({vin[-4:]}-{n})")
    folder.mkdir()
    _write_marker(folder, {"fingerprint": fp, "name": folder.name, "vin": vin, "chassis": vehicle.get("chassis"),
                           "created": time.strftime("%Y-%m-%d %H:%M"), "entries": []})
    return folder


def _markers(root: Path) -> list[Path]:
    """Car folders at the top of the book or one folder down, where a user may have sorted them."""
    return sorted([*root.glob(f"*/{MARKER}"), *root.glob(f"*/*/{MARKER}")])


# ------------------------------------------------------------- filing
def _what(op: str, args: dict, res: dict) -> tuple[str, str] | None:
    """(title, one-line result) for an operation worth keeping in the car's book; None for the rest."""
    a = str(res.get("address") or args.get("address") or args.get("module") or "")
    first = (res.get("overview") or "").splitlines()[0] if res.get("overview") else ""
    verdict = re.sub(r"^\*\*[^*]*:\*\*\s*", "", first).replace("**", "")
    if res.get("ok") is False:
        return None
    if op == "autoscan" and not args.get("gateway_only"):
        return "Auto-Scan", verdict
    if op == "module" and args.get("action") == "faults":
        return f"Fault codes {a}", verdict
    if op == "module" and args.get("action") == "read" and args.get("function") == "readiness":
        return f"Readiness {a}", verdict
    if op == "measure" and args.get("action") == "log":
        return f"Live data log {a}".strip(), ""
    if op == "clear_codes":
        return f"Fault codes cleared {a}", ""
    if op == "change" and args.get("action") == "execute":
        return "Change", f"done, {res.get('outcome', 'unverified')}"
    if op == "screenshot":
        return "Screenshot", ""
    return None


def file_result(cfg, op: str, args: dict, res: dict, vehicle: dict, redact: bool) -> dict:
    """Put what this result produced into the car's folder and list it in index.html. Returns the keys to add to
    the result: report_file (now the copy in the car folder) and car_folder. {} when there is nothing to keep."""
    what = _what(op, args, res)
    if what is None:
        return {}
    title, verdict = what
    folder = car_folder(library_root(cfg), vehicle)
    stamp = time.strftime("%Y-%m-%d %H.%M")
    out: dict = {"car_folder": str(folder)}
    entry = {"t": time.strftime("%Y-%m-%d %H:%M"), "title": title, "result": verdict, "files": []}
    src = res.get("report_file")
    if isinstance(src, str) and Path(src).is_file():
        dest = _unique(folder / _safe(f"{stamp} {title}.html"))
        shutil.copyfile(src, dest)
        out["report_file"] = str(dest)
        entry["report"] = dest.name
    keys = ("raw_file", "screenshot", "record_file") + (("path",) if op == "screenshot" else ())
    for key in keys:
        p = res.get(key)
        if isinstance(p, str) and p and Path(p).is_file():
            (folder / DETAILS).mkdir(exist_ok=True)
            dest = _unique(folder / DETAILS / _safe(f"{stamp} {title} - {Path(p).name}"))
            if redact and dest.suffix.lower() in (".txt", ".json", ".csv"):
                # VCDS's own text carries the VIN in its header: a hidden VIN stays hidden in the copy too
                dest.write_text(redact_vins(Path(p).read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
            else:
                shutil.copyfile(p, dest)
            entry["files"].append(f"{DETAILS}/{dest.name}")
    _add_entry(folder, entry, vehicle, res, redact)
    return out


def _unique(path: Path) -> Path:
    n, p = 2, path
    while p.exists():
        p, n = path.with_name(f"{path.stem} ({n}){path.suffix}"), n + 1
    return p


def _add_entry(folder: Path, entry: dict, vehicle: dict, res: dict, redact: bool) -> None:
    data = _read_marker(folder) or {"name": folder.name, "entries": []}
    if vehicle.get("chassis"):
        data["chassis"] = vehicle["chassis"]
    if isinstance(res.get("mileage"), str):
        data["mileage"] = res["mileage"]
    data["entries"] = [*(data.get("entries") or []), entry][-MAX_ENTRIES:]
    _write_marker(folder, data)
    page = index_html(folder.name, data)
    (folder / "index.html").write_text(redact_vins(page) if redact else page, encoding="utf-8")


# ------------------------------------------------------------- the page
def _e(v) -> str:
    return html.escape(str(v), quote=True)


def _href(rel: str) -> str:
    from urllib.parse import quote
    return _e(quote(rel))


_CSS = """body{font:15px/1.5 system-ui,Segoe UI,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem;color:#1d1d1f}
h1{font-size:1.5rem;margin:0}.meta{color:#555;margin:.2rem 0 1.4rem}table{border-collapse:collapse;width:100%}
td,th{border-bottom:1px solid #eee;padding:.4rem .5rem;text-align:left;vertical-align:top}th{color:#555;font-weight:600}
a{color:#0a58ca}.small{font-size:13px;color:#666}"""


def index_html(name: str, data: dict) -> str:
    facts = " · ".join(_e(x) for x in (data.get("vin"), data.get("chassis") and f"chassis {data['chassis']}",
                                        _mileage(data.get("mileage"))) if x)
    rows = []
    for e in reversed(data.get("entries") or []):
        what = f"<a href='{_href(e['report'])}'>{_e(e['title'])}</a>" if e.get("report") else _e(e["title"])
        extra = " ".join(f"<a class=small href='{_href(f)}'>{_e(Path(f).suffix.lstrip('.') or 'file')}</a>"
                         for f in e.get("files") or [])
        rows.append(f"<tr><td>{_e(e['t'])}</td><td>{what}</td><td>{_e(e.get('result', ''))}</td><td>{extra}</td></tr>")
    table = ("<table><tr><th>When</th><th>What</th><th>Result</th><th>Technical details</th></tr>"
             + "".join(rows) + "</table>") if rows else "<p>Nothing recorded yet.</p>"
    return (f"<!doctype html><html><head><meta charset=utf-8><title>{_e(name)}</title><style>{_CSS}</style></head>"
            f"<body><h1>{_e(name)}</h1><div class=meta>{facts}</div>{table}"
            "<p class=small>Made by vcds-bridge. Rename this folder, or sort it into a folder inside VCDS Bridge, "
            "as you like; the car is still found.</p></body></html>")


def _mileage(m) -> str | None:
    return m.split("-")[0].replace("km", " km").strip() if isinstance(m, str) and m else None


def list_cars(cfg) -> list[dict]:
    root = library_root(cfg)
    cars = []
    for marker in _markers(root) if root.is_dir() else []:
        d = _read_marker(marker.parent)
        last = (d.get("entries") or [{}])[-1]
        cars.append({"name": marker.parent.name, "folder": str(marker.parent), "chassis": d.get("chassis"),
                     "entries": len(d.get("entries") or []), "last": last.get("t"), "last_what": last.get("title")})
    return cars
