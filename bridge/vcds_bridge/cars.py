"""The car book: one folder per car, in the user's Documents, that a person can browse without knowing VCDS.

    Documents/VCDS Bridge/
        Audi A3 2016 - WAUZZZ8V0GA000000/   <- model to find it by eye, VIN to tell two alike apart
            index.html                         <- everything done to this car, newest first
            2026-12-08 14.03 Auto-Scan.html    <- reports, ready to print or give to a customer
            2026-12-08 14.10 Fault codes 53.html
            Technical details/                 <- VCDS's own text, CSV logs, screenshots, change records
            .vcds-car.json                     <- what the bridge knows about the car (hidden on purpose)

A car is found by the VIN fingerprint in .vcds-car.json, not by the folder's name, so the user can rename folders and
sort them into one level of subfolders (e.g. "Customers/<folder>"). The VIN comes from an Auto-Scan or from VCDS's
module list title; before either, files go to "Car not identified yet". The book is the user's own record and keeps
the VIN in full in folder names, index.html and reports; agents see it masked (MCP masks every reply).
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
import uuid
from contextlib import contextmanager
from pathlib import Path


MARKER = ".vcds-car.json"
DETAILS = "Technical details"
UNKNOWN = "Car not identified yet"
NL = "\n"
LOCK_WAIT_S = 10.0   # another bridge filing into the same book (a second PC on a synced folder, a second install)
LOCK_STALE_S = 60.0  # filing takes well under a second: an older lock is left by a crash


@contextmanager
def book_lock(root: Path):
    """One writer at a time for the whole book: reading, changing and writing a car's list back is not safe
    against another bridge doing the same in between, however atomic each file write is. The lock holds a token,
    so a bridge only ever removes its own; a lock left by a crash is taken over by renaming it (one winner)."""
    root.mkdir(parents=True, exist_ok=True)
    lock, token = root / ".vcds-book.lock", uuid.uuid4().hex
    deadline = time.monotonic() + LOCK_WAIT_S
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w") as f:
                f.write(token)
            break
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > LOCK_STALE_S:
                    grabbed = lock.with_name(f".vcds-book.lock.{token}")
                    lock.rename(grabbed)  # only one waiter's rename succeeds
                    grabbed.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() > deadline:
                raise OSError(f"the car book is in use by another bridge: {lock}") from None
            time.sleep(0.05)
    try:
        yield
    finally:
        try:
            if lock.read_text(encoding="utf-8") == token:
                lock.unlink()
        except OSError:
            pass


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
    if not chosen and getattr(cfg, "backend", "") == "sim":  # a simulated car never goes in the user's real book
        return Path(cfg.runs_dir) / "simulated car book"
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


_RESERVED = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", re.I)  # Windows device names, with any extension


def _safe(name: str) -> str:
    """A folder or file name every OS and cloud drive accepts: no trailing dot or space, no device names, and a
    long title is cut before its extension, never through it."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name)
    stem, dot, ext = name.rpartition(".")
    if not dot or not 1 <= len(ext) <= 5 or " " in ext:
        stem, ext = name, ""
    ext = f".{ext}" if ext else ""
    stem = re.sub(r"\s+", " ", stem).strip(" .")[:120 - len(ext)].strip(" .")
    stem = f"_{stem}" if _RESERVED.fullmatch(stem + ext) else stem
    return (stem + ext) if stem else "Car"


def _fingerprint(vin: str) -> str:
    return hashlib.sha256(vin.strip().upper().encode()).hexdigest()[:16]


def _read_marker_strict(folder: Path) -> dict:
    """The marker, or {} when the folder has none yet. A marker that exists but cannot be read (locked by a sync
    tool, half written) raises: writing a fresh one over it would lose the car's id, fingerprint and history."""
    if not (folder / MARKER).exists():
        return {}
    try:
        data = json.loads((folder / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise OSError(f"{folder / MARKER} exists but cannot be read ({e}); left as it is") from e
    if not isinstance(data, dict):
        raise OSError(f"{folder / MARKER} is not a car marker; left as it is")
    return data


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


def _id_of(data: dict) -> str | None:
    i = str(data.get("id") or "")
    return i if re.fullmatch(r"[0-9a-f]{10}", i) else None


def car_id(folder: Path) -> str:
    """A short random id for a car folder, kept in its marker, that an agent can name the folder by without
    seeing the VIN. Not a hash of the VIN: a VIN's serial is short enough to find again by trying them all.
    Called only while a result is filed (one op at a time). A marker that exists but cannot be read (locked by a
    sync tool, half written) is never written over: that would lose the car's fingerprint and its list."""
    data = _read_marker(folder)
    if (i := _id_of(data)) is not None:
        return i
    if not data and (folder / MARKER).exists():
        raise OSError(f"{folder / MARKER} cannot be read right now")
    data = {**data, "id": uuid.uuid4().hex[:10]}
    _write_marker(folder, data)
    return data["id"]


def inside(folder: Path, rel) -> Path | None:
    """folder/rel when rel is a plain relative path that stays in folder, else None. Paths read from a marker
    or sent by an agent are never trusted to stay put on their own ("../", an absolute path, a link)."""
    if not isinstance(rel, str) or not rel.strip() or chr(0) in rel or Path(rel).is_absolute() \
            or ".." in Path(rel).parts:
        return None
    try:
        p = (folder / rel).resolve()
    except (OSError, ValueError):
        return None
    return p if p.is_relative_to(folder.resolve()) else None


DOC_RE = re.compile(r"book:([0-9a-f]{10})/(.+)")


def doc_path(cfg, doc: str) -> Path | None:
    """The local file behind a car-book document id ("book:<car id>/<file in that folder>"); None when the id
    is not one. Raises not_found for an id that names no file."""
    from .errors import BridgeError
    m = DOC_RE.fullmatch(doc.strip())
    if not m:
        return None
    if any(part.startswith(".") for part in re.split(r"[\\/]", m.group(2))):  # the marker holds the VIN fingerprint
        raise BridgeError("not_found", f"no car-book document {doc!r}")
    root = library_root(cfg)
    folder = next((mk.parent for mk in (_markers(root) if root.is_dir() else [])
                   if _read_marker(mk.parent).get("id") == m.group(1)), None)
    p = inside(folder, m.group(2)) if folder else None
    if p is None or not p.is_file():
        raise BridgeError("not_found", f"no car-book document {doc!r}")
    return p


def _read_in_full(m: dict) -> bool:
    """Faults that are known for sure: a list read whole, or VCDS saying in words (or with a count of 0) that
    there are none. An empty list for any other reason (a Malfunction status whose list did not parse, a scan
    that ended early) is not "no faults", and comparing it would report repairs that never happened."""
    return m.get("reachable") is not False and m.get("complete") is True  # parsers.parse_faults decides


def fault_codes(op: str, res: dict) -> dict[str, list[str]] | None:
    """{address: sorted fault codes} that a result read in full, for comparing with the next read of this car.
    A module whose list was cut short or not read is left out: its absence would look like a repair."""
    if op == "autoscan":
        return {a: sorted(f.get("code", "") for f in m.get("faults") or [])
                for a, m in (res.get("modules") or {}).items() if isinstance(m, dict) and _read_in_full(m)}
    if op == "module" and isinstance(res.get("faults"), list) and res.get("address") and _read_in_full(res):
        return {str(res["address"]): sorted(f.get("code", "") for f in res["faults"])}
    return None


def since_last(data: dict, now: dict[str, list[str]]) -> dict | None:
    """What changed since the last read of each module in this car's book: codes that are new, codes that are
    gone. Each module is compared with its own latest read (a one-module read after an Auto-Scan must not hide
    the others). None when no earlier read covers any of these modules."""
    last: dict[str, tuple[str | None, list[str]]] = {}
    for e in reversed(data.get("entries") or []):
        before = e.get("faults")
        if isinstance(before, dict):
            for a in now:
                if a not in last and isinstance(before.get(a), list):
                    last[a] = (e.get("t"), before[a])
    if not last:
        return None
    new = {a: c for a, (_, b) in last.items() if (c := sorted(set(now[a]) - set(b)))}
    gone = {a: c for a, (_, b) in last.items() if (c := sorted(set(b) - set(now[a])))}
    return {"since": max((t for t, _ in last.values() if t), default=None), "earliest": min(
        (t for t, _ in last.values() if t), default=None), "new": new, "gone": gone, "modules_compared": len(last)}


def since_last_line(d: dict) -> str:
    when = d["since"] if d.get("earliest") in (None, d["since"]) else f"{d['earliest']} to {d['since']}"
    head = f"Since the last read ({when})"
    if not d["new"] and not d["gone"]:
        return f"{head}: no change in the fault codes."
    part = lambda x: "; ".join(f"{a}: {', '.join(c)}" for a, c in x.items())  # noqa: E731
    bits = ([f"new {part(d['new'])}"] if d["new"] else []) + ([f"gone {part(d['gone'])}"] if d["gone"] else [])
    return f"{head}: " + " | ".join(bits) + "."


def record_original(cfg, vehicle: dict, entry: dict) -> str:
    """Keep a value the car had before a change, in the car's own folder: the runs folder is a work area, the
    car book is the user's record. Flushed to disk before the change goes out. Returns its document id."""
    with book_lock(library_root(cfg)):
        return _record_original(cfg, vehicle, entry)


def _record_original(cfg, vehicle: dict, entry: dict) -> str:
    folder = car_folder(library_root(cfg), vehicle)
    (folder / DETAILS).mkdir(exist_ok=True)
    line = json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), **entry}, ensure_ascii=False, default=str)
    with open(folder / DETAILS / "original values.jsonl", "a", encoding="utf-8") as f:
        f.write(line + NL)
        f.flush()
        os.fsync(f.fileno())
    return f"book:{car_id(folder)}/{DETAILS}/original values.jsonl"


def folder_name(vin: str, chassis: str | None) -> str:
    """'VW Passat 2012 - <VIN>': the model to find it by eye, the VIN to tell two of the same model apart."""
    return _safe(f"{car_name(vin, chassis)} - {vin.strip().upper()}")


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
        data = _read_marker(marker.parent)
        if data.get("fingerprint") == fp:
            return _bring_name_up_to_date(marker.parent, data, vin, vehicle)
    base = folder_name(vin, vehicle.get("chassis"))
    folder, n = root / base, 1
    while folder.exists():  # a folder of that name that is not this car's: never mix two cars
        n += 1
        folder = root / f"{base} ({n})"
    folder.mkdir()
    _write_marker(folder, {"fingerprint": fp, "name": folder.name, "vin": vin, "chassis": vehicle.get("chassis"),
                           "created": time.strftime("%Y-%m-%d %H:%M"), "entries": []})
    return folder


def _bring_name_up_to_date(folder: Path, data: dict, vin: str, vehicle: dict) -> Path:
    """A folder still named as the bridge named it (not renamed by the user) takes today's naming, with the VIN.
    One the user renamed is theirs and is left alone; so is one Windows will not rename (open in Explorer)."""
    want = folder_name(vin, data.get("chassis") or vehicle.get("chassis"))
    if folder.name != data.get("name") or folder.name == want or (folder.parent / want).exists():
        return folder
    try:
        moved = folder.rename(folder.parent / want)
    except OSError:
        return folder
    _write_marker(moved, {**data, "name": moved.name})
    return moved


def _markers(root: Path) -> list[Path]:
    """Car folders at the top of the book or one folder down, where a user may have sorted them."""
    return sorted([*root.glob(f"*/{MARKER}"), *root.glob(f"*/*/{MARKER}")])


# ------------------------------------------------------------- filing
def _what(op: str, args: dict, res: dict) -> tuple[str, str] | None:
    """(title, one-line result) for an operation worth keeping in the car's book; None for the rest."""
    a = str(res.get("address") or args.get("address") or args.get("module") or "")
    first = (res.get("overview") or "").splitlines()[0] if res.get("overview") else ""
    verdict = re.sub(r"^\*\*[^*]*:\*\*\s*", "", first).replace("**", "")
    if res.get("ok") is False:  # of failures, only writes are kept: what was tried on the car, and how it ended
        if op not in ("change", "clear_codes") or (op == "change" and args.get("action") != "execute"):
            return None
        how = ("the module refused it" if res.get("error_code") == "rejected" else "nothing was sent"
               if res.get("committed") is False else "may have reached the car, not confirmed")
        title = f"Change {a}".strip() if op == "change" else f"Fault codes not cleared {a}"
        return title, f"{res.get('error_code', 'error')}: {how}"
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


def file_result(cfg, op: str, args: dict, res: dict, vehicle: dict, meta: dict | None = None) -> dict:
    if _what(op, args, res) is None:  # most calls (inspect, measuring) file nothing: never wait on the lock for them
        return {}
    with book_lock(library_root(cfg)):
        return _file_result(cfg, op, args, res, vehicle, meta)


def _file_result(cfg, op: str, args: dict, res: dict, vehicle: dict, meta: dict | None = None) -> dict:
    """Put what this result produced into the car's folder and list it in index.html. Returns the keys to add to
    the result: report_file (the page in the car folder) and car_folder. {} when there is nothing to keep.
    The book is the user's own record on their PC, so it keeps the VIN in full; masking is for what an agent
    sees, and the MCP server masks these paths like everything else it sends."""
    what = _what(op, args, res)
    if what is None:
        return {}
    title, verdict = what
    root = library_root(cfg)
    folder = car_folder(root, vehicle)
    stamp = time.strftime("%Y-%m-%d %H.%M")
    cid = car_id(folder)
    out: dict = {"car_folder": str(folder), "car_id": cid}
    entry = {"t": time.strftime("%Y-%m-%d %H:%M"), "title": title, "result": verdict, "files": [],
             **({"session": meta["session"]} if meta and meta.get("session") else {})}
    if folder.name != UNKNOWN and entry.get("session"):
        try:
            _adopt(root, folder, entry["session"])
        except OSError as e:  # what could not move stays where it was; this result is still filed below
            out["car_book_notice"] = (f"Earlier files of this session could not all move from {UNKNOWN!r} into "
                                      f"the car's folder ({type(e).__name__}); they are still there.")
    codes = fault_codes(op, res)
    if codes is not None and folder.name != UNKNOWN:  # an unidentified folder mixes cars: nothing to compare
        entry["faults"] = codes
        if (d := since_last(_read_marker(folder), codes)) is not None:
            res["since_last"] = out["since_last"] = d
            if res.get("overview"):
                res["overview"] = out["overview"] = res["overview"] + NL + NL + since_last_line(d)
    src = res.get("report_file")
    if isinstance(src, str) and Path(src).is_file():
        from . import report  # the page again, with the VIN, as the run folder's copy may be masked
        dest = _unique(folder / _safe(f"{stamp} {title}.html"))
        dest.write_text(report.html_report(op, args, res, dict(meta or {})), encoding="utf-8")
        out["report_file"] = str(dest)
        out["report_id"] = f"book:{cid}/{dest.name}"
        entry["report"] = dest.name
    keys = ("raw_file", "screenshot", "record_file") + (("path",) if op == "screenshot" else ())
    for key in keys:
        p = res.get(key)
        if isinstance(p, str) and p and Path(p).is_file():
            (folder / DETAILS).mkdir(exist_ok=True)
            dest = _unique(folder / DETAILS / _safe(f"{stamp} {title} - {Path(p).name}"))
            shutil.copyfile(p, dest)
            entry["files"].append(f"{DETAILS}/{dest.name}")
    _add_entry(folder, entry, vehicle, res)
    return out


def _adopt(root: Path, folder: Path, session: str) -> None:
    """Move what this session filed under "Car not identified yet" into the car's folder, now that the VIN is
    known: a freshly started VCDS shows the VIN only after it has talked to a module once."""
    unknown = root / UNKNOWN
    src = _read_marker(unknown)
    mine = [e for e in src.get("entries") or [] if e.get("session") == session]
    if not mine:
        return
    moved, stuck = [], []
    for e in mine:
        here, left = _move_entry(unknown, folder, e)
        if here:
            moved.append(here)
        if left:
            stuck.append(left)  # a file in use (open in a viewer) stays, and so does its line in that index
    data = _read_marker_strict(folder) or {"name": folder.name, "entries": []}
    data["entries"] = sorted([*(data.get("entries") or []), *moved], key=lambda e: e.get("t", ""))
    _write_marker(folder, data)
    (folder / "index.html").write_text(index_html(folder.name, data), encoding="utf-8")
    src["entries"] = sorted([*(e for e in src.get("entries") or [] if e.get("session") != session), *stuck],
                            key=lambda e: e.get("t", ""))
    _write_marker(unknown, src)
    (unknown / "index.html").write_text(index_html(unknown.name, src), encoding="utf-8")


def _move_entry(unknown: Path, folder: Path, e: dict) -> tuple[dict | None, dict | None]:
    """Move one entry's files; returns (what is now in the car's folder, what had to stay behind)."""
    here = {**e, "files": []}
    left = {**e, "files": []}
    here.pop("report", None)
    left.pop("report", None)
    names = ([("report", e["report"])] if e.get("report") else []) + [("file", f) for f in e.get("files") or []]
    for kind, rel in names:
        src = inside(unknown, rel)  # the marker is a file on disk: a "../" in it must not move other files
        if src is None or not src.is_file():
            continue
        linked = (unknown / rel).is_symlink()  # inside() resolves a link away, so look at the path as written
        dest = _unique(folder / Path(rel).name) if kind == "report" else _unique(folder / DETAILS / Path(rel).name)
        if linked or src.is_symlink() or inside(folder, str(dest.relative_to(folder))) is None:
            if kind == "report":  # a link, or a name that would land outside the car's folder: left where it is
                left["report"] = rel
            else:
                left["files"].append(rel)
            continue
        try:
            dest.parent.mkdir(exist_ok=True)
            src.replace(dest)
        except OSError:
            if kind == "report":
                left["report"] = rel
            else:
                left["files"].append(rel)
            continue
        if kind == "report":
            here["report"] = dest.name
        else:
            here["files"].append(f"{DETAILS}/{dest.name}")
    has = lambda x: x.get("report") or x["files"]  # noqa: E731
    return (here if has(here) or not has(left) else None), (left if has(left) else None)


def _unique(path: Path) -> Path:
    n, p = 2, path
    while p.exists():
        p, n = path.with_name(f"{path.stem} ({n}){path.suffix}"), n + 1
    return p


def _add_entry(folder: Path, entry: dict, vehicle: dict, res: dict) -> None:
    data = _read_marker_strict(folder) or {"name": folder.name, "entries": []}
    if vehicle.get("chassis"):
        data["chassis"] = vehicle["chassis"]
    if isinstance(res.get("mileage"), str):
        data["mileage"] = res["mileage"]
    data["entries"] = [*(data.get("entries") or []), entry]
    _write_marker(folder, data)
    page = index_html(folder.name, data)
    (folder / "index.html").write_text(page, encoding="utf-8")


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
        cars.append({"name": marker.parent.name, "id": _id_of(d), "folder": str(marker.parent),
                     "chassis": d.get("chassis"),
                     "entries": len(d.get("entries") or []), "last": last.get("t"), "last_what": last.get("title")})
    return cars
