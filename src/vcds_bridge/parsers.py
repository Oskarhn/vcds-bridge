"""Parsers for VCDS text outputs. Raw text is always kept by the caller.

Each parser reports what it could not interpret ("unparsed") instead of
guessing, and never invents values.
"""
from __future__ import annotations

import csv
import io
import re

# ------------------------------------------------------------------ port test

def parse_port_test(text: str) -> dict:
    def grab(pat):
        m = re.search(pat, text, re.I)
        return m.group(1).strip() if m else None

    vbat = grab(r"VBat:\s*([\d.]+)\s*V")
    vign = grab(r"Vign:\s*([\d.]+)\s*V")
    k1 = grab(r"K1:\s*([^,\n]+)")
    can = grab(r"CAN:\s*([^,\n]+)")
    found = bool(re.search(r"Interface:\s*Found", text, re.I))
    vb = float(vbat) if vbat else None
    vi = float(vign) if vign else None
    return {
        "port_status": grab(r"Port Status:\s*([^\n]+)"),
        "interface_found": found,
        "interface_type": grab(r"Type:\s*([^\n]+)"),
        "cb_version": grab(r"CB:\s*([^\n]+)"),
        "fw_version": grab(r"FW:\s*([^\n]+)"),
        "status": grab(r"Status:\s*(?!OK)([A-Za-z][^\n]*)") ,
        "can": can, "k1": k1, "k2": grab(r"K2:\s*([^,\n]+)"),
        "vbat_v": vb, "vign_v": vi,
        # Adapter found is not the same as the car answering: VBat comes from
        # OBD pin 16, Vign from the ignition line.
        "adapter": "found" if found else "not_found",
        "obd_power": None if vb is None else vb >= 9.0,
        "ignition_on": None if vi is None else vi >= 9.0,
    }

# ------------------------------------------------------------------- faults

FAULT_HEAD = re.compile(r"^([A-Z]?[0-9A-F]{4,7}|P[0-9A-F]{4}|U[0-9A-F]{4}|B[0-9A-F]{4}|C[0-9A-F]{4})\s+-\s+(.+?)\s*$")
COUNT_LINE = re.compile(r"^(\d+)\s+Faults?\s+Found:?", re.I)
NO_FAULTS = re.compile(r"No fault code found|No Faults? Found|0 Faults? Found", re.I)
STATUS_WORDS = re.compile(
    r"Confirmed|Intermittent|Sporadic|Static|Not Confirmed|Tested Since|Not Tested|Warning|Malfunction|"
    r"Passive|Active", re.I)


def parse_faults(text: str) -> dict:
    """Parse a fault code block (Fault Codes screen or one Auto-Scan address)."""
    lines = text.splitlines()
    faults: list[dict] = []
    declared = None
    cur: dict | None = None
    in_ff = False
    no_faults = bool(NO_FAULTS.search(text))
    for ln in lines:
        m = COUNT_LINE.match(ln.strip())
        if m:
            declared = int(m.group(1))
            continue
        if not ln.strip():
            continue  # UDS freeze frames have a blank line before the environment data
        indent = len(ln) - len(ln.lstrip())
        head = FAULT_HEAD.match(ln.strip()) if indent <= 1 else None
        if head:
            cur = {"code": head.group(1), "description": head.group(2), "details": [], "status": [],
                   "freeze_frame": {}}
            faults.append(cur)
            in_ff = False
            continue
        if cur is None:
            continue
        s = ln.strip()
        if s.lower().startswith("freeze frame"):
            in_ff = True
            continue
        if in_ff and ":" in s:
            k, v = s.split(":", 1)
            cur["freeze_frame"][k.strip()] = v.strip()
            continue
        if "symptom" not in cur and " - " in s and not STATUS_WORDS.fullmatch(s):
            code, _, desc = s.partition(" - ")
            cur["symptom"] = {"code": code.strip(), "description": desc.strip()}
            # KWP style keeps status on the same line ("07-10 - Signal too Low - Intermittent")
            tail = desc.rsplit(" - ", 1)
            if len(tail) == 2 and STATUS_WORDS.search(tail[1]):
                cur["status"].append(tail[1].strip())
            continue
        if STATUS_WORDS.search(s):
            cur["status"].extend(p.strip() for p in s.split(" - ") if p.strip())
            continue
        cur["details"].append(s)
    complete = declared is None or declared == len(faults)
    return {"declared_count": declared, "faults": faults, "parsed_count": len(faults),
            "no_faults_reported": no_faults and not faults, "complete": complete}

# ---------------------------------------------------------------- auto-scan

ADDR_HEAD = re.compile(r"^Address\s+([0-9A-F]{2}):\s*(.+?)(?:\s{2,}Labels?:\s*(.*))?$", re.I)
STATUS_LINE = re.compile(r"^([0-9A-F]{2})-(.+?)\s+--\s+Status:\s*(.+?)\s*([0-9A-F]{4})?\s*$", re.I)
END_LINE = re.compile(r"^End-+\s*\(?(Elapsed Time:\s*[^,)]+)?(?:,\s*VBatt start/end:\s*([\d.]+)V/([\d.]+)V)?", re.I)


def parse_autoscan(text: str) -> dict:
    lines = text.splitlines()
    out: dict = {"vin": None, "mileage": None, "chassis": None, "scan_list": [], "modules": {}, "status_list": [],
                 "complete": False, "end": None, "header": {}}
    for ln in lines[:40]:
        m = re.search(r"VIN:\s*([A-HJ-NPR-Z0-9]{17})", ln)
        if m and not out["vin"]:
            out["vin"] = m.group(1)
        m = re.search(r"Mileage:\s*([^\s]+)", ln)
        if m and not out["mileage"]:
            out["mileage"] = m.group(1)
        m = re.search(r"VCDS Version:\s*(.+)", ln)
        if m:
            out["header"]["vcds_version"] = m.group(1).strip()
        m = re.search(r"Data version:\s*(.+)", ln)
        if m:
            out["header"]["data_version"] = m.group(1).strip()
    for ln in lines:
        m = re.match(r"^\s*Chassis Type:\s*(.+)$", ln)
        if m and not out["chassis"]:
            out["chassis"] = m.group(1).strip()
        m = re.match(r"^\s*Scan:\s*([0-9A-F ]+)$", ln)
        if m and not out["scan_list"]:
            out["scan_list"] = m.group(1).split()
        m = STATUS_LINE.match(ln.strip())
        if m:
            out["status_list"].append({"address": m.group(1).upper(), "name": m.group(2).strip(),
                                       "status": m.group(3).strip(), "status_code": m.group(4)})
        e = END_LINE.match(ln.strip())
        if e:
            out["complete"] = True
            out["end"] = {"elapsed": (e.group(1) or "").replace("Elapsed Time:", "").strip() or None,
                          "vbatt_start": float(e.group(2)) if e.group(2) else None,
                          "vbatt_end": float(e.group(3)) if e.group(3) else None}
    # address sections
    sections: list[tuple[str, str, str | None, list[str]]] = []
    cur = None
    for ln in lines:
        m = ADDR_HEAD.match(ln.strip())
        if m:
            cur = (m.group(1).upper(), m.group(2).strip(), (m.group(3) or "").strip() or None, [])
            sections.append(cur)
            continue
        if cur is not None:
            if ln.startswith("----") or END_LINE.match(ln.strip()):
                cur = None
                continue
            cur[3].append(ln)
    for addr, name, labels, body in sections:
        info: dict = {"address": addr, "name": name, "labels": labels}
        ident_lines = []
        rest = []
        for ln in body:
            s = ln.strip()
            if not rest and re.match(r"^(Part No|Component|Coding|Shop #|Serial|ASAM Dataset|ROD|VCID|Long Coding|"
                                     r"Subsystem|Hardware|Software|Revision|Bootloader|Cannot be reached|"
                                     r"Readiness|Shop|Equipment|Device|Ret\.)", s, re.I):
                ident_lines.append(s)
                continue
            rest.append(ln)
        ident = {}
        for s in ident_lines:
            for part in re.split(r"\s{2,}", s):
                if ":" in part:
                    k, v = part.split(":", 1)
                    ident[k.strip()] = v.strip()
        info["identification"] = ident
        block = "\n".join(rest)
        info["faults"] = parse_faults(block)
        info["reachable"] = not re.search(r"cannot be reached|no response from controller", "\n".join(body), re.I)
        out["modules"][addr] = info
    if not out["status_list"]:
        out["status_list"] = [{"address": a, "name": i["name"], "status": None, "status_code": None}
                              for a, i in out["modules"].items()]
    out["module_count"] = len(out["modules"])
    out["fault_total"] = sum(m["faults"]["parsed_count"] for m in out["modules"].values())
    return out

# ----------------------------------------------------- measuring value logs

def _num(v: str):
    v2 = v.strip().replace(",", ".") if v.count(",") == 1 and "." not in v else v.strip()
    try:
        return float(v2)
    except ValueError:
        return None


def parse_measure_csv(text: str) -> dict:
    """Parse a VCDS measuring-value log (.CSV). Pairs each value with its TIME column."""
    rows = list(csv.reader(io.StringIO(text)))
    header_idx = None
    for i, r in enumerate(rows[:30]):
        cells = [c.strip().upper() for c in r]
        if "TIME" in cells or "STAMP" in cells or (cells and cells[0] == "MARKER"):
            header_idx = i
            break
    if header_idx is None:
        return {"ok": False, "error": "incomplete_data", "message": "no TIME/Marker header row found",
                "preamble": rows[:10]}
    header = [c.strip() for c in rows[header_idx]]
    units = None
    data_start = header_idx + 1
    if data_start < len(rows) and any(c.strip().upper() == "STAMP" for c in rows[data_start]):
        units = [c.strip() for c in rows[data_start]]
        data_start += 1
    # Group-name rows above the header (e.g. "Group A:","'001") are kept as context.
    preamble = [[c for c in r] for r in rows[:header_idx]]
    channels = []
    time_col = None
    for i, name in enumerate(header):
        up = name.upper()
        if up == "TIME" or (units and i < len(units) and units[i].upper() == "STAMP"):
            time_col = i
            continue
        if i == 0 and up in ("MARKER", ""):
            continue
        if not name:
            continue
        channels.append({"column": i, "name": name, "unit": units[i] if units and i < len(units) else None,
                         "time_column": time_col})
    samples = []
    for r in rows[data_start:]:
        if not any(c.strip() for c in r):
            continue
        rec = {"marker": r[0].strip() if r else "", "values": {}}
        for ch in channels:
            c = ch["column"]
            raw = r[c].strip() if c < len(r) else ""
            t = r[ch["time_column"]].strip() if ch["time_column"] is not None and ch["time_column"] < len(r) else None
            rec["values"][ch["name"]] = {"raw": raw, "value": _num(raw), "t": _num(t) if t else None}
        samples.append(rec)
    names = [c["name"] for c in channels]
    return {"ok": True, "channels": channels, "channel_names": names, "duplicate_channel_names":
            sorted({n for n in names if names.count(n) > 1}), "sample_count": len(samples), "samples": samples,
            "preamble": preamble}

# ------------------------------------------------------------- live values

def parse_value_text(text: str) -> dict:
    """Split '12.4 V' style display text into value and unit, without guessing."""
    m = re.match(r"^\s*(-?[\d.,]+)\s*(.*)$", text or "")
    if not m:
        return {"raw": text, "value": None, "unit": None}
    return {"raw": text, "value": _num(m.group(1)), "unit": m.group(2).strip() or None}
