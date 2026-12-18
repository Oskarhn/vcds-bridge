"""Parsers for VCDS text outputs. Raw text is always kept by the caller.

Each parser reports what it could not interpret ("unparsed") instead of
guessing, and never invents values.
"""
from __future__ import annotations

from typing import TypedDict

from collections import Counter
import csv
import io
import re
import time

# ------------------------------------------------------------------ port test

_PT_VBAT = re.compile(r"VBat:\s*([\d.,]+)\s*V", re.I)
_PT_VIGN = re.compile(r"Vign:\s*([\d.,]+)\s*V", re.I)
_PT_K1 = re.compile(r"K1:\s*([^,\n]+)", re.I)
_PT_K2 = re.compile(r"K2:\s*([^,\n]+)", re.I)
_PT_CAN = re.compile(r"CAN:\s*([^,\n]+)", re.I)
_PT_FOUND = re.compile(r"Interface:\s*(?:Found|Gefunden|Trouvé|Encontrado|Znaleziono|Gevonden)", re.I)
_PT_PORT = re.compile(r"(?:Port Status|Anschlussstatus|État du port|Estado del puerto):\s*([^\n]+)", re.I)
_PT_TYPE = re.compile(r"(?:Type|Typ|Tipo):\s*([^\n]+)", re.I)
_PT_CB = re.compile(r"CB:\s*([^\n]+)", re.I)
_PT_FW = re.compile(r"FW:\s*([^\n]+)", re.I)
_PT_STATUS = re.compile(r"Status:\s*(?!OK)([A-Za-zÀ-ÿ][^\n]*)", re.I)


_PT_INTERFACE = re.compile(r"\bInterface:", re.I)


def is_port_test_text(text: str) -> bool:
    """True for the port test's own answer (found or not found), False for an unrelated VCDS message box."""
    return bool(_PT_PORT.search(text) or _PT_INTERFACE.search(text) or _PT_VBAT.search(text))


LOW_BATTERY_V = 12.0       # engine off: a rested, healthy battery shows about 12.4-12.7 V
VERY_LOW_BATTERY_V = 11.5  # live Passat B7: ECUs answered slowly or not at all near 11.4 V
NO_POWER_V = 9.0


_VIGN_RE = re.compile(r"VIgn\s*:?\s*([\d.,]+)\s*V", re.I)


def _power_lost(start: float | None, end: float | None, end_line: str) -> dict:
    """The interface lost the car during the scan. Live 4F (2026-12-08): "VBatt start/end: 13.8V/0.0V. VIgn 0.0V"
    after the gateway stopped answering. Modules not reached after that say nothing about the car."""
    vign = _VIGN_RE.search(end_line)
    vign_v = _num(vign.group(1)) if vign else None
    if start is not None and start >= NO_POWER_V and end is not None and end < NO_POWER_V:
        cause = ("the interface lost the car (the HEX-V2 unplugged from the PC or the OBD port, or the car shut "
                 "down)")
    elif vign_v is not None and vign_v < NO_POWER_V and start is not None and start >= NO_POWER_V:
        cause = "the ignition was off by the end"
    else:
        return {}
    return {"power_lost": True, "power_note": (
        f"During the scan {cause}. Modules shown as not reached may only have missed the scan: fix the "
        "connection, switch the ignition on and scan again before calling any module faulty.")}


def battery_assessment(vbat: float | None) -> dict:
    """Plain-words battery state from VBat, so an agent warns before modules start timing out."""
    if vbat is None or vbat < NO_POWER_V:
        return {}
    if vbat < VERY_LOW_BATTERY_V:
        return {"battery": "very_low", "battery_note": (
            f"Battery {vbat:.1f} V. Control modules may not answer and writes are risky. "
            "Connect a charger that is actually charging (or start the engine) before going on.")}
    if vbat < LOW_BATTERY_V:
        return {"battery": "low", "battery_note": (
            f"Battery {vbat:.1f} V. Fine for short reads; for long sessions or any write, connect a charger.")}
    return {"battery": "ok"}


def parse_port_test(text: str) -> dict:
    def grab(pat: re.Pattern[str]):
        m = pat.search(text)
        return m.group(1).strip() if m else None

    vbat = grab(_PT_VBAT)
    vign = grab(_PT_VIGN)
    found = bool(_PT_FOUND.search(text))
    vb = _num(vbat) if vbat else None
    vi = _num(vign) if vign else None
    return {
        "port_status": grab(_PT_PORT),
        "interface_found": found,
        "interface_type": grab(_PT_TYPE),
        "cb_version": grab(_PT_CB),
        "fw_version": grab(_PT_FW),
        "status": grab(_PT_STATUS),
        "can": grab(_PT_CAN), "k1": grab(_PT_K1), "k2": grab(_PT_K2),
        "vbat_v": vb, "vign_v": vi,
        # Adapter found is not the same as the car answering: VBat comes from
        # OBD pin 16, Vign from the ignition line.
        "adapter": "found" if found else "not_found",
        "obd_power": None if vb is None else vb >= 9.0,
        "ignition_on": None if vi is None else vi >= 9.0,
        **battery_assessment(vb),
    }

# ------------------------------------------------------------------- faults

FAULT_HEAD = re.compile(
    r"^((?:[A-Z]?[0-9A-F]{4,7}|P[0-9A-F]{4}|U[0-9A-F]{4}|B[0-9A-F]{4}|C[0-9A-F]{4})(?:/[A-Z0-9]{3,7})*)\s+-\s+(.+?)\s*$"
)
COUNT_LINE = re.compile(
    r"^(?:(\d+)\s+(?:Faults?\s+Found|Fehler\s+gefunden|Codes?\s+défauts?\s+trouvés?|Averías?\s+detectadas?|"
    r"Fout(?:en)?\s+Gevonden|Guast[oi]\s+trovat[oi]|Fejl\s+fundet|Fel\s+funn?et|Nalezen[áaoy]\s+chyb[ay]?|"
    r"Falhas?\s+encontradas?)"
    r"|(?:Znaleziono|Nalezeno)\s+(\d+)\s+(?:bł[aąę]d\w*|chyb\w*)):?",
    re.I,
)
NO_FAULTS = re.compile(
    r"No fault code found|No Faults? Found|0 Faults? Found|"
    r"Kein(?:e)? Fehler(?:code)? gefunden|Aucun code défaut trouvé|No se encontraron averías|"
    r"Nie znaleziono błędów|Geen foutcode(?:s)? gevonden|Nessun codice guasto trovato|"
    r"Ingen fejlkoder fundet|Inga felkoder|Nenalezeny žádné chyby|Nenhuma falha encontrada",
    re.I,
)
FREEZE_FRAME_RE = re.compile(
    r"^(?:freeze frame|umgebungsbedingungen|capture|cuadro congelado|ramka zamrożona|"
    r"dati congelati|frysebillede|fryst bild)",
    re.I,
)
STATUS_WORDS = re.compile(
    r"Confirmed|Intermittent|Sporadic|Static|Not Confirmed|Tested Since|Not Tested|Warning|Malfunction|"
    r"Passive|Active|"
    r"Bestätigt|Sporadisch|Statisch|Warnleuchte|Geprüft|Passiv|Aktiv|"
    r"Confirmé|Témoin|Testé|Actif|Passif|"
    r"Confirmada|Intermitente|Activa|Potwierdzony|Sporadyczny|Aktywny|"
    r"Bevestigd|Intermitterend|Bekræftet|Bekräftad|Periodisk",
    re.I,
)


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
            declared = int(m.group(1) or m.group(2))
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
        if FREEZE_FRAME_RE.match(s):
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
    # True: VCDS gave a count and all of it came through, or said in words there are none. False: it counted
    # more than came through. None: it said neither, so nothing proves the list (empty or not) is all of them.
    complete = (declared == len(faults)) if declared is not None else (True if no_faults and not faults else None)
    return {"declared_count": declared, "faults": faults, "parsed_count": len(faults),
            "no_faults_reported": no_faults and not faults, "complete": complete}


class FaultFields(TypedDict):
    """A fault list as it travels from parser to scan, answer, report and car book."""
    faults: list[dict]
    fault_count: int  # how many came through
    declared_count: int | None  # how many VCDS said the module holds (None: it did not say)
    complete: bool | None  # True: count matches, or VCDS said none; False: cut short; None: VCDS said neither
    no_faults_reported: bool  # VCDS said in words that there are none


def fault_fields(parsed: dict) -> FaultFields:
    """The one shape a fault list keeps from parser to report: the faults, how many VCDS said it holds, how many
    came through, and whether that is all of them. A module that reads 3 of 5 must never pass as one with 3."""
    return {"faults": parsed["faults"], "fault_count": parsed["parsed_count"],
            "declared_count": parsed["declared_count"], "complete": parsed["complete"],
            "no_faults_reported": parsed["no_faults_reported"]}

# ---------------------------------------------------------------- auto-scan

ADDR_HEAD = re.compile(
    r"^(?:Address|Adresse|Dirección|Adres|Indirizzo|Adress|Adresa|Endereço)\s+([0-9A-F]{2,4}):\s*(.+?)"
    r"(?:\s{2,}(?:Labels?|Labeldatei|Fichier label|Archivo|Plik etykiet|Etikett)s?:\.?\s*(.*))?$",
    re.I,
)
STATUS_LINE = re.compile(
    r"^([0-9A-F]{2,4})-(.+?)\s+--\s+(?:Status|État|Estado|Stan|Stato):\s*(.+?)\s*([0-9A-F]{4})?\s*$",
    re.I,
)
END_LINE = re.compile(
    r"^(?:End|Ende|Fin|Koniec|Einde|Slut|Fine|Konec|Fim)-+\s*\(?"
    r"((?:Elapsed Time|Dauer|Temps écoulé|Tiempo|Czas|Duur|Tid):\s*[^,)]+)?"
    r"(?:,\s*(?:VBatt|UBatt|Batterie)[^:]*:\s*([\d.,]+)V/([\d.,]+)V)?",
    re.I,
)
_VIN_RE = re.compile(
    r"(?:VIN|Fahrzeug-Ident\.-Nr\.|No\.\s*de\s*châssis|Bastidor|Chassisnummer|Stelnummer|Chassinummer):\s*([A-HJ-NPR-Z0-9]{17})",
    re.I,
)
_MILEAGE_RE = re.compile(
    r"(?:Mileage|Kilometerstand|Kilométrage|Kilometraje|Przebieg|Chilometraggio|Körsträcka):\s*([^\s]+)",
    re.I,
)
_VCDS_VER_RE = re.compile(r"VCDS(?:\s+Version|\s+DRV|\s+FRM|\s+EST|\s+AKP)?:\s*(.+)", re.I)
_DATA_VER_RE = re.compile(r"(?:Data version|Datenstand|Version données|Versión de datos):\s*(.+)", re.I)
_CHASSIS_RE = re.compile(
    r"^\s*(?:Chassis Type|Fahrzeugtyp|Type ch[aâ]ssis|Tipo de chasis|Typ podwozia|Chassistype|Tipo telaio):\s*(.+)$",
    re.I,
)
_SCAN_RE = re.compile(r"^\s*Scan:\s*([0-9A-F ]+)$")
_SCAN_CONT_RE = re.compile(r"^\s{4,}([0-9A-F]{2,4}(?:\s+[0-9A-F]{2,4})*)\s*$")
_IDENT_RE = re.compile(
    r"^(?:Part No|Component|Coding|Shop #|Serial|ASAM Dataset|ROD|VCID|VINID|Long Coding|"
    r"Subsystem|Hardware|Software|Revision|Bootloader|Cannot be reached|"
    r"Readiness|Shop|Equipment|Device|Ret\.|"
    r"Teilenummer|Bauteil|Codierung|Betriebsnr|ASAM Datensatz|nicht erreichbar|"
    r"No\. pièce|Pièce|Codage|Atelier|Impossible à contacter|"
    r"Núm\. de pieza|Componente|Codificación|No se puede acceder|"
    r"Oznaczenie|Kodowanie|Nie można osiągnąć|Onderdeel|Codering|niet bereikbaar)",
    re.I,
)
_UNREACHABLE_RE = re.compile(
    r"cannot be reached|no response from controller|"
    r"nicht erreichbar|keine antwort|impossible à contacter|aucune réponse|"
    r"no se puede acceder|sin respuesta|nie można osiągnąć|brak odpowiedzi|"
    r"niet bereikbaar|geen antwoord|kan ikke nås|ej nåbar|non raggiungibile",
    re.I,
)
_MULTI_SPACE_RE = re.compile(r"\s{2,}")


def parse_autoscan(text: str) -> dict:
    lines = text.splitlines()
    out: dict = {"vin": None, "mileage": None, "chassis": None, "scan_list": [], "modules": {}, "status_list": [],
                 "complete": False, "end": None, "header": {}}
    sections: list[tuple[str, str, str | None, list[str]]] = []
    cur = None
    in_scan = False
    for idx, ln in enumerate(lines):
        if idx < 40:
            if not out["vin"] and (m := _VIN_RE.search(ln)):
                out["vin"] = m.group(1)
            if not out["mileage"] and (m := _MILEAGE_RE.search(ln)):
                out["mileage"] = m.group(1)
            if m := _VCDS_VER_RE.search(ln):
                out["header"]["vcds_version"] = m.group(1).strip()
            if m := _DATA_VER_RE.search(ln):
                out["header"]["data_version"] = m.group(1).strip()
        s = ln.strip()
        if in_scan:
            if m := _SCAN_CONT_RE.match(ln):
                out["scan_list"].extend(m.group(1).split())
                continue
            in_scan = False
        if not out["chassis"] and (m := _CHASSIS_RE.match(ln)):
            out["chassis"] = m.group(1).strip()
        elif not out["scan_list"] and (m := _SCAN_RE.match(ln)):
            out["scan_list"] = m.group(1).split()
            in_scan = True
        elif m := STATUS_LINE.match(s):
            out["status_list"].append({"address": m.group(1).upper(), "name": m.group(2).strip(),
                                       "status": m.group(3).strip(), "status_code": m.group(4)})
        if e := END_LINE.match(s):
            out["complete"] = True
            elapsed_raw = e.group(1) or ""
            elapsed = elapsed_raw.split(":", 1)[1].strip() if ":" in elapsed_raw else (elapsed_raw.strip() or None)
            out["end"] = {"elapsed": elapsed,
                          "vbatt_start": _num(e.group(2)) if e.group(2) else None,
                          "vbatt_end": _num(e.group(3)) if e.group(3) else None}
            seen = [v for v in (out["end"]["vbatt_start"], out["end"]["vbatt_end"]) if v and v >= NO_POWER_V]
            out["end"].update(battery_assessment(min(seen)) if seen else {})
            out["end"].update(_power_lost(out["end"]["vbatt_start"], out["end"]["vbatt_end"], s))
            cur = None
            continue
        if m := ADDR_HEAD.match(s):
            cur = (m.group(1).upper(), m.group(2).strip(), (m.group(3) or "").strip() or None, [])
            sections.append(cur)
            continue
        if cur is not None:
            if ln.startswith("----"):
                cur = None
            else:
                cur[3].append(ln)
    for addr, name, labels, body in sections:
        info: dict = {"address": addr, "name": name, "labels": labels}
        ident_lines = []
        rest = []
        for ln in body:
            s = ln.strip()
            if not rest and _IDENT_RE.match(s):
                ident_lines.append(s)
                continue
            rest.append(ln)
        ident = {}
        for s in ident_lines:
            for part in _MULTI_SPACE_RE.split(s):
                if ":" in part:
                    k, v = part.split(":", 1)
                    ident[k.strip()] = v.strip()
        info["identification"] = ident
        info["faults"] = parse_faults("\n".join(rest))
        info["reachable"] = not _UNREACHABLE_RE.search("\n".join(body))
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


_TIME_HEADERS = {"TIME", "STAMP", "ZEIT", "TEMPS", "TIEMPO", "CZAS", "TIJD", "TID", "TEMPO", "ČAS"}
_MARKER_HEADERS = {"MARKER", "MARKE", "MARQUEUR", "MARCADOR", "ZNACZNIK", "MARKERING"}


def parse_measure_csv(text: str) -> dict:
    """Parse a VCDS measuring-value log (.CSV). Pairs each value with its TIME column."""
    rows = list(csv.reader(io.StringIO(text)))
    header_idx = None
    for i, r in enumerate(rows[:30]):
        cells = [c.strip().upper() for c in r]
        if any(c in _TIME_HEADERS for c in cells) or (cells and cells[0] in _MARKER_HEADERS):
            header_idx = i
            break
    if header_idx is None:
        return {"ok": False, "error": "incomplete_data", "message": "no TIME/Marker header row found",
                "preamble": rows[:10]}
    header = [c.strip() for c in rows[header_idx]]
    units, labels = None, None
    data_start = header_idx + 1
    if data_start < len(rows) and any(c.strip().upper() == "STAMP" for c in rows[data_start]):
        stamp = [c.strip() for c in rows[data_start]]
        data_start += 1
        nxt = [c.strip() for c in rows[data_start]] if data_start < len(rows) else []
        stamp_cols = [i for i, c in enumerate(stamp) if c.upper() == "STAMP"]
        if nxt and any(nxt) and not any(i < len(nxt) and nxt[i] for i in stamp_cols):
            # Real ADVMB logs: STAMP row = channel names, next row = units (its time cells are empty).
            labels, units = stamp, nxt
            data_start += 1
        else:
            units = stamp
    # Group-name rows above the header (e.g. "Group A:","'001") are kept as context.
    preamble = [[c for c in r] for r in rows[:header_idx]]
    channels = []
    time_col = None
    for i, name in enumerate(header):
        up = name.upper()
        if up in _TIME_HEADERS or (units and i < len(units) and units[i].upper() in _TIME_HEADERS):
            time_col = i
            continue
        if i == 0 and (up in _MARKER_HEADERS or up == ""):
            continue
        if not name:
            continue
        label = labels[i] if labels and i < len(labels) and labels[i] else None
        channels.append({"column": i, "name": label or name, "unit": units[i] if units and i < len(units) else None,
                         "time_column": time_col, **({"field": name} if label else {})})
    names = [c["name"] for c in channels]
    counts = Counter(names)
    keys = []
    for ch in channels:
        if counts[ch["name"]] > 1:
            key = f"{ch['name']} ({ch['field']})" if ch.get("field") else f"{ch['name']} [col {ch['column']}]"
        else:
            key = ch["name"]
        keys.append(key)
    samples = []
    for r in rows[data_start:]:
        if not any(c.strip() for c in r):
            continue
        rec = {"marker": r[0].strip() if r else "", "values": {}}
        for ch, key in zip(channels, keys, strict=True):
            c = ch["column"]
            raw = r[c].strip() if c < len(r) else ""
            t = r[ch["time_column"]].strip() if ch["time_column"] is not None and ch["time_column"] < len(r) else None
            rec["values"][key] = {"raw": raw, "value": _num(raw), "t": _num(t) if t else None}
        samples.append(rec)
    return {"ok": True, "channels": channels, "channel_names": names, "duplicate_channel_names":
            sorted(n for n, cnt in counts.items() if cnt > 1), "sample_count": len(samples), "samples": samples,
            "preamble": preamble}

# ------------------------------------------------------------- live values


# 17 characters, no I/O/Q, at least one letter and one digit (ISO 3779 VIN shape; all-upper or all-lower, not mixed-case base64).
VIN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"(?=[A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z])(?=[A-HJ-NPR-Z0-9]*[0-9])[A-HJ-NPR-Z0-9]{17}"
    r"|(?=[a-hj-npr-z0-9]*[a-hj-npr-z])(?=[a-hj-npr-z0-9]*[0-9])[a-hj-npr-z0-9]{17}"
    r")(?![A-Za-z0-9])"
)


def redact_vin(vin: str | None) -> str | None:
    return f"{vin[:3]}********{vin[-6:-3]}***" if vin and len(vin) == 17 else None


# VCDS's About screen: the license serial and the owner's name and town.
LICENSE_RE = re.compile(r"(?<![\w-])[a-z0-9]{6,7}(?:-[a-z0-9]{4,6}){5}(?![\w-])|(?<=Registered to:)[^\n\"<>\\]*", re.I)  # stops at a JSON quote or an HTML tag


def redact_license(obj):
    """Always mask Ross-Tech license serials and owner PII, even when VIN display is enabled."""
    if isinstance(obj, str):
        return LICENSE_RE.sub(" [redacted]", obj)
    if isinstance(obj, dict):
        return {(redact_license(k) if isinstance(k, str) else k): redact_license(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_license(v) for v in obj]
    return obj


def redact_vins(obj):
    """Mask every VIN and the VCDS license holder in text bound for an agent (titles and log names carry VINs)."""
    if isinstance(obj, str):
        return LICENSE_RE.sub(" [redacted]", VIN_RE.sub(lambda m: redact_vin(m.group()), obj))
    if isinstance(obj, dict):
        return {(redact_vins(k) if isinstance(k, str) else k): redact_vins(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_vins(v) for v in obj]
    return obj


_SCAN_HEADER_RE = re.compile(r"^[A-Z][a-z]+day,(\d{2}),([A-Z][a-z]+),(\d{4}),(\d{2}):(\d{2}):(\d{2})", re.M)
_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"]


def last_scan(text: str) -> str:
    """VCDS appends each Auto-Scan of the same VIN+km to one file; keep only the newest scan."""
    heads = list(_SCAN_HEADER_RE.finditer(text))
    return (text[heads[-1].start():] if heads else text).strip("\n")


def scan_started_at(text: str) -> float | None:
    """Local start time from the scan's header line (VCDS writes English day/month names)."""
    m = _SCAN_HEADER_RE.search(text)
    if not m or m.group(2) not in _MONTHS:
        return None
    d, mon, y, hh, mm, ss = m.groups()
    return time.mktime((int(y), _MONTHS.index(mon) + 1, int(d), int(hh), int(mm), int(ss), 0, 0, -1))
