"""Auto-Scan and the gateway installation list.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from .config import pause
from .errors import BridgeError
from .parsers import (NO_POWER_V, fault_fields, last_scan, parse_autoscan, redact_vin, scan_started_at)
from .screens import link_error_code
from .session import Session
from .nav import (
    END_RE,
    POLL,
    note_bus,
    refuse_while_quiet,
    _big_text,
    _dismiss,
    _message_text,
    NO_POWER_MSG,
    _no_adapter_hint,
    _raise_for_message,
    _results_listbox,
    _screen_text,
    _stable_text,
    _wait_screen,
    cloud_retry,
    go_main,
    link_state,
)

# ---------------------------------------------------------------- auto-scan

def _logs_dirs(sess: Session) -> list[Path]:
    d = sess.cfg.vcds_dir()
    return [p for p in ((d / "Logs"), (d / "Scans")) if d and p.exists()] if d else []


def _read_ansi(p: Path) -> str:
    """VCDS writes its logs and CSVs in the Windows ANSI code page (cp1252), e.g. '°C', 'ä'."""
    return p.read_text(encoding="cp1252", errors="replace")


def _new_files(dirs: list[Path], since: float, suffix: str) -> list[Path]:
    want = suffix.lower()
    seen: set[Path] = set()
    out: list[tuple[float, Path]] = []
    for d in dirs:
        for p in d.iterdir():
            if p.suffix.lower() != want or p in seen or not p.is_file():
                continue
            mtime = p.stat().st_mtime
            if mtime >= since - 1:
                seen.add(p)
                out.append((mtime, p))
    out.sort(key=lambda item: item[0])
    return [p for _, p in out]


def _gateway_list_failure(msg: str, why: str | None = None) -> BridgeError:
    """Live 2026-12-08: the same gateway that listed 24 modules earlier said "Function not supported by the
    gateway." once the car's bus had gone quiet (ignition still on, 12.05 V). That is a gateway not answering,
    as in an Auto-Scan, so it is no_vehicle, not a car that cannot do this. Live 2026-12-10: VCDS says the same
    with no HEX-V2 on USB at all. When VCDS's own port test then finds no interface, that is the answer."""
    if why == "no_adapter":
        return BridgeError("no_adapter", msg or "no interface", **_no_adapter_hint())
    if why == "no_vehicle":
        return BridgeError("no_vehicle", f"{msg or 'the gateway does not answer'} ({NO_POWER_MSG})")
    if "not supported" in msg.lower():
        return BridgeError("no_vehicle", msg, note="VCDS says this when the gateway does not answer (car asleep, "
                           "ignition just switched); only on cars without a CAN gateway does it mean what it says")
    return BridgeError("no_communication", msg or "no modules returned by Gateway Installation List")


@cloud_retry
def gateway_list(sess: Session) -> dict:
    """2-second CAN Gateway Installation List: every installed module and OK / Malfunction status."""
    refuse_while_quiet(sess)
    go_main(sess)
    sess.press("Applications", screen="main", settle=0.8, fresh=True)
    _wait_screen(sess, {"applications"}, 15, "Applications screen")
    sess.press("Gateway Installation List", screen="applications", settle=1.0, fresh=True)
    scr = _wait_screen(sess, {"autoscan", "installation_list", "message"}, 30, "Gateway Installation List")
    if scr.screen_id == "message":
        _raise_for_message(sess, scr, "19")
    text = _stable_text(sess, scr.screen_id, 60)
    status = []
    for ln in text.splitlines():
        m = re.match(r"^\s*([0-9A-Fa-f]{2})-([^\-]+?)--\s*Status:\s*(.+?)\s*$", ln)
        if m:
            st = m.group(3).strip()
            status.append({"address": m.group(1).upper(), "name": m.group(2).strip(), "status": st,
                           "ok": st.upper().startswith("OK")})
    go_main(sess, fresh=True, abort=True)  # our own list: never refused as a scan the bridge did not start
    if not status:
        # no pause here: "not supported" is also what a car without a CAN gateway says; an Auto-Scan with no module does set it
        raise _gateway_list_failure(" ".join(ln.strip() for ln in text.splitlines() if ln.strip())[:300],
                                    link_state(sess))
    note_bus(sess, False)
    malfunctions = [m for m in status if not m["ok"]]
    return {"ok": True, "source": "control_text", "module_count": len(status),
            "malfunction_count": len(malfunctions), "malfunctions": malfunctions, "status_list": status}


def _closest_labels(wanted: str, labels: list[str], limit: int = 15) -> list[str]:
    """Chassis entries that share a word or code with what the agent asked for, best first.
    The full list has hundreds of entries in alphabetical order: its first 60 rarely held the right car."""
    tokens = {t for t in re.split(r"[^0-9a-z]+", wanted.lower()) if len(t) >= 2}

    def score(label: str) -> int:
        words = set(re.split(r"[^0-9a-z]+", label.lower()))
        return sum(2 if t in words else 1 for t in tokens if t in label.lower())
    ranked = sorted((lb for lb in labels if score(lb) > 0), key=lambda lb: -score(lb))
    return ranked[:limit] or labels[:limit]


def autoscan(sess: Session, chassis: str | None = None, timeout: float = 900, gateway_only: bool = False) -> dict:
    if gateway_only:
        return gateway_list(sess)
    refuse_while_quiet(sess)
    go_main(sess)
    sess.press("Auto-Scan", screen="main", kind="push", fresh=True)
    sc = _wait_screen(sess, {"autoscan"}, 20, "Auto-Scan screen")
    # 26.9.0 has a brand box and a chassis box; the chassis box is the long one.
    combos = sorted((c for c in sc.controls if c.kind == "combobox" and c.visible),
                    key=lambda c: c.extra.get("items", 0), reverse=True)
    chosen = None
    if combos and not chassis and "auto-detect" in combos[0].text.lower():
        chosen = combos[0].text  # already set: no need to read hundreds of rows and pick it again
    elif combos:
        combo = combos[0]
        items = sess.read_control(combo.ref, 0, 400)["rows"]
        labels = [r[0] for r in items]
        want = (chassis or "auto-detect").lower().replace(" ", "-")
        hits = [i for i, l in enumerate(labels) if want in l.lower().replace(" ", "-")]
        exact = [i for i in hits if labels[i].split(" - ")[0].strip().lower() == want]
        if chassis and len(hits) > 1 and len(exact) != 1:  # review: "A4" picked the first A4 in the list
            raise BridgeError("ambiguous_control", f"{len(hits)} chassis entries match {chassis!r}; pass one "
                              "of 'candidates' exactly", candidates=[labels[i] for i in hits][:15])
        idx = (exact or hits or [None])[0]
        if idx is None and chassis:
            raise BridgeError("not_found", f"chassis {chassis!r} not in list; pass one of 'closest' exactly",
                              closest=_closest_labels(chassis, labels), option_count=len(labels))
        if idx is not None:
            sess.act("select", combo.ref, index=idx, settle=0, fresh=True)  # opens no window
            chosen = labels[idx]
    started = time.time()
    sess.press("Start", screen="autoscan", settle=0, fresh=True)

    def finished(s: Session):
        scr = s.find("autoscan")
        if scr is None:
            return None
        msg = next((x for x in s.screens if x.screen_id == "message"), None)
        if msg is not None:
            return msg
        # Real VCDS 26.9.0 writes results into a ListBox, disables Start & Stop, and enables Save.
        lb = _results_listbox(scr)
        if lb is not None:
            n = lb.extra.get("items", 0)
            s.set_progress(f"Auto-Scan running: {n} lines in the result list so far")
            stop_btn = next((c for c in scr.controls if c.kind == "push" and c.label == "Stop"), None)
            save_btn = next((c for c in scr.controls if c.kind == "push" and c.label == "Save"), None)
            if n > 0 and (stop_btn is None or not stop_btn.enabled) and (save_btn is None or save_btn.enabled):
                tail = s.read_control(lb.ref, max(0, n - 10), 10)["rows"]
                tail_text = "\n".join(r[0] if isinstance(r, list) and r else str(r) for r in tail)
                if END_RE.search(tail_text):
                    return scr
            return None
        txt = _big_text(scr)
        start_btn = next((c for c in scr.controls if c.kind == "push" and c.label == "Start"), None)
        if END_RE.search(txt) and start_btn and start_btn.enabled:
            return scr
        return None
    try:
        done = sess.wait_for(finished, timeout, interval=1.0, what="Auto-Scan to finish", check_current=True)
    except BridgeError as e:
        if e.code != "timeout":
            raise
        # Review 2026-12-11: left running, the scan made every later call answer scan_running.
        try:
            sess.press("Stop", screen="autoscan", fresh=True)
            e.details["stopped"] = True
        except BridgeError as why:
            e.details["stop_failed"] = why.code
        raise
    if done.screen_id == "message":
        text = _message_text(done)
        shot = sess.capture(done.hwnd, name="autoscan-message")
        _dismiss(sess, done, fresh=True)
        code = "no_adapter" if link_error_code(text) == "no_adapter" else "no_vehicle"
        raise BridgeError(code, text, screenshot=shot["path"])
    control_text = _screen_text(sess, done)
    # Save to VCDS\Logs and verify the export belongs to this run and is complete.
    dirs = _logs_dirs(sess)
    sess.press("Save", screen="autoscan", settle=1.5, fresh=True)
    for _ in range(3):  # e.g. "Enter Vehicle Data" save dialog or follow-up message
        act = sess.active()
        if act and act.screen_id in ("save_dialog", "message"):
            _dismiss(sess, act, fresh=True)
        else:
            break
    export, text = None, None
    deadline = time.time() + 30
    while time.time() < deadline and export is None:
        for p in reversed(_new_files(dirs, started, ".txt")):
            t = last_scan(_read_ansi(p))  # the file may hold older scans of this car
            begun = scan_started_at(t)
            if END_RE.search(t) and begun is not None and begun >= started - 120:
                export, text = p, t
                break
        if export is not None:
            break
        pause(POLL)
    source = "export_file"
    if export is None:
        source = "control_text"
        text = control_text
    shown = [ln.strip() for ln in control_text.splitlines() if ln.strip()]
    saved = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    # The export starts with a file header (date, version, VIN) that the result list does not show.
    head = next((i for i in range(min(12, len(saved))) if shown and saved[i] == shown[0]), 0)
    body = saved[head:]
    diff_at = next((i for i, (a, b) in enumerate(zip(shown, body, strict=False)) if a != b), None)
    if diff_at is None and len(shown) != len(body):
        diff_at = min(len(shown), len(body))
    if export is not None and diff_at is not None:
        # The file is not what this scan showed (an older scan, another car, cut short): the screen is the
        # authority, so nothing from the file reaches the result or the car's identity.
        source, text, body = "control_text", control_text, shown
    run_copy = sess.run_dir / f"autoscan-{int(started)}.txt"
    run_copy.write_text(text or "", encoding="utf-8")
    (sess.run_dir / f"autoscan-{int(started)}-screen.txt").write_text(control_text, encoding="utf-8")
    parsed = parse_autoscan(text or "")
    shot = sess.capture(done.hwnd, name="autoscan")
    go_main(sess, fresh=True, abort=True)  # our own finished scan
    # A finished scan says which car this is. One that shows no VIN must not keep the last car's: its results
    # would be filed (and changes checked) under another car.
    seen = [v for v in (parsed["end"].get("vbatt_start"), parsed["end"].get("vbatt_end")) if v and v >= NO_POWER_V]
    keep = {k: v for k, v in sess.vehicle.items() if k not in ("vbat_v", "vbat_at")}  # maybe another car's
    sess.vehicle = {**keep, "state": "connected", "vin": parsed["vin"] or None,
                    "chassis": parsed["chassis"] if parsed["vin"] else None}
    sess.note_battery(min(seen) if seen else None)
    if not parsed["module_count"]:
        # The scan ran but no module answered: say what VCDS said instead of reporting an empty car.
        said = [ln for ln in body if not ln.startswith(("VIN:", "Scan:", "-"))]
        note_bus(sess, True)
        raise BridgeError("no_vehicle", " ".join(said[:3]) or "no control module answered the Auto-Scan",
                          raw_file=str(run_copy), end=parsed["end"], screenshot=shot["path"])
    note_bus(sess, False)
    reach = [m for m in parsed["status_list"] if m["status"] and "cannot be reached" in m["status"].lower()]
    lost = {"warning": parsed["end"]["power_note"]} if parsed["end"].get("power_lost") else {}
    return {"ok": True, **lost, "source": source, "export_file": str(export) if export else None, "raw_file": str(run_copy),
            "export_matches_screen": diff_at is None if export else None,
            "first_difference_line": diff_at, "screen_lines": len(shown), "export_scan_lines": len(saved),
            "export_header_lines": head,
            "chassis_selected": chosen, "screenshot": shot["path"], "vin": parsed["vin"],
            "vin_redacted": redact_vin(parsed["vin"]),
            "chassis": parsed["chassis"], "complete": parsed["complete"], "end": parsed["end"],
            "module_count": parsed["module_count"], "fault_total": parsed["fault_total"],
            "unreachable": reach,
            "modules": {a: {"name": m["name"], **fault_fields(m["faults"]), "reachable": m["reachable"],
                            "identification": m["identification"]} for a, m in parsed["modules"].items()},
            "status_list": parsed["status_list"]}
