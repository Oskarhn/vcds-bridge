"""Composite operations built only from the session's guarded primitives.

Every flow checks the screen it expects after each step, stops on anything
unexpected, and reports where it stopped. Nothing here bypasses the guard:
writes pass approved=True only after ApprovalBook.request() succeeded.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import re
import time
from pathlib import Path

from .approval import CHANGE_KINDS, ApprovalBook, ChangePlan
from .config import pause
from .errors import BridgeError
from .parsers import parse_autoscan, parse_faults, parse_measure_csv, parse_port_test
from .screens import Screen, norm
from .session import Session

BACK_BUTTONS = ["Done, Go Back", "Close Controller, Go Back - 06", "Close Controller, Go Back", "Go Back",
                "Done, Close", "Close", "Cancel"]
NO_RESPONSE = re.compile(r"no response|not respond|can'?t (find|connect)|cannot be reached|unable to (connect|open)|"
                         r"controller not found|no communication", re.I)
NO_ADAPTER = re.compile(r"interface\s+not found|failure to communicate|no interface|port (status:)? *(error|not)|hex-?v2 not found", re.I)
END_RE = re.compile(r"^End-+", re.M)


def addr(a: str | int | None) -> str:
    if a is None or (isinstance(a, str) and not a.strip()):
        raise BridgeError("bad_request", "module address is required (hex, e.g. '53')")
    try:
        n = int(a.strip(), 16) if isinstance(a, str) else int(a)
    except ValueError:
        raise BridgeError("bad_request", f"invalid hex module address: {a!r}") from None
    if not 0 <= n <= 0xFFFF:
        raise BridgeError("bad_request", f"module address out of range: {a!r}")
    return f"{n:02X}"


def redact_vin(vin: str | None) -> str | None:
    return f"{vin[:3]}********{vin[-6:-3]}***" if vin and len(vin) == 17 else None


# ----------------------------------------------------------------- helpers

def _first_button(s: Screen, labels: list[str]):
    for want in labels:
        for c in s.controls:
            if c.visible and c.enabled and c.kind == "push" and c.label.lower() == want.lower():
                return c
    return None


def go_main(sess: Session, max_steps: int = 12, *, fresh: bool = False) -> dict:
    """Back out of every VCDS screen to the main screen without committing anything."""
    path = []
    if not fresh or not sess.screens:
        sess.snapshot()
    for _ in range(max_steps):
        act = sess.active()
        if act is None:
            raise BridgeError("no_session", "VCDS has no windows")
        if act.screen_id == "main":
            return {"ok": True, "path": path}
        if act.screen_id == "message":
            btn = _first_button(act, ["OK", "Close", "No", "Cancel"])
            if btn is None:
                raise BridgeError("modal_blocked", "dialog without a safe button", dialog=act.summary())
            sess.act("click", btn.ref, fresh=True)  # guard refuses OK/Yes on a confirmation that would commit
            path.append(f"{act.screen_id}:{btn.label}")
            continue
        btn = _first_button(act, BACK_BUTTONS)
        if btn:
            sess.act("click", btn.ref, settle=0.8, fresh=True)
            path.append(f"{act.screen_id}:{btn.label}")
        else:
            sess.act("close", f"c{act.hwnd}", fresh=True)
            path.append(f"{act.screen_id}:WM_CLOSE")
    raise BridgeError("timeout", "could not return to the main screen", path=path)


def _wait_screen(sess: Session, ids: set[str], timeout: float, what: str, *, check_current: bool = True) -> Screen:
    def pred(s: Session):
        act = s.active()
        return act if act and act.screen_id in ids else None
    return sess.wait_for(pred, timeout, what=what, check_current=check_current)


def _message_text(s: Screen) -> str:
    return s.message_text or "\n".join(c.text for c in s.controls if c.kind == "static")


def _dismiss(sess: Session, s: Screen, *, fresh: bool = False) -> None:
    btn = _first_button(s, ["OK", "Close", "Cancel", "No"])
    if btn:
        sess.act("click", btn.ref, fresh=fresh)


def _big_text(s: Screen) -> str:
    edits = [c for c in s.controls if c.kind == "edit" and c.visible]
    if not edits:
        return ""
    biggest = max(edits, key=lambda c: (c.rect[2] - c.rect[0]) * (c.rect[3] - c.rect[1]))
    return biggest.text


def _results_listbox(s: Screen):
    """Largest visible ListBox on a screen (Auto-Scan and Fault Codes in real VCDS 26.9.0)."""
    lbs = [c for c in s.controls if c.kind == "listbox" and c.visible]
    if not lbs:
        return None
    return max(lbs, key=lambda c: (c.rect[2] - c.rect[0]) * (c.rect[3] - c.rect[1]))


def _read_all_listbox(sess: Session, ref: str, total_hint: int = 0) -> str:
    rows, off = [], 0
    while True:
        page = sess.read_control(ref, off, 400)
        rows.extend(r[0] if isinstance(r, list) and r else str(r) for r in page["rows"])
        if page["next_offset"] is None:
            break
        off = page["next_offset"]
    return "\n".join(rows)


def _screen_text(sess: Session, s: Screen) -> str:
    """Read the main output area of a screen: ListBox (real VCDS) or biggest Edit (sim/older)."""
    lb = _results_listbox(s)
    if lb is not None and lb.extra.get("items", 0) > 0:
        return _read_all_listbox(sess, lb.ref, lb.extra.get("items", 0))
    return _big_text(s)


def _stable_text(sess: Session, screen_id: str, timeout: float, done=None, *, check_current: bool = True) -> str:
    """Wait until the main results area on the screen stops changing (or `done` matches)."""
    last, same, deadline = None, 0, time.time() + timeout
    first = check_current and bool(sess.screens)
    while time.time() < deadline:
        if not first:
            sess.snapshot()
        first = False
        s = sess.find(screen_id)
        if s is None:
            raise BridgeError("stale_view", f"{screen_id} screen closed while reading")
        txt = _screen_text(sess, s)
        if done and done(txt):
            return txt
        same = same + 1 if txt == last and txt else 0
        if same >= 3 and not done:
            return txt
        last = txt
        pause(0.7)
    raise BridgeError("incomplete_data", f"{screen_id} text did not settle in {timeout}s", partial=last)


# ---------------------------------------------------------------- port test

def port_test(sess: Session) -> dict:
    go_main(sess)
    sess.press("Options", screen="main", fresh=True)
    opts = _wait_screen(sess, {"options"}, 15, "Options screen")
    usb = next((c for c in opts.controls if c.kind == "radio" and c.label.upper() == "USB"), None)
    selected_port = next((c.label for c in opts.controls if c.kind == "radio" and c.checked == 1), None)
    sess.press("Test", screen="options", fresh=True)
    # No interface: a message box. Interface found: a "Port Test" window whose
    # text fills in while VCDS probes CAN/K, so read it until it stops changing.
    msg = sess.wait_for(lambda s: next((x for x in s.screens
                                        if x.screen_id in ("message", "port_test_result")), None), 45,
                        what="port test result", check_current=True)
    text, same, deadline = _message_text(msg), 0, time.time() + 20
    while msg.screen_id == "port_test_result" and same < 3 and time.time() < deadline:
        pause(0.5)
        sess.snapshot()
        msg = sess.find("port_test_result") or msg
        now = _message_text(msg)
        same, text = (same + 1 if now == text else 0), now
    shot = sess.capture(msg.hwnd, name="port-test")
    result = parse_port_test(text)
    _dismiss(sess, msg, fresh=True)
    opts = sess.find("options")
    if opts:
        btn = _first_button(opts, ["Cancel"])
        if btn:
            sess.act("click", btn.ref, fresh=True)
    go_main(sess, fresh=True)
    sess.adapter = {**result, "checked_at": time.time()}
    if result["obd_power"] is False:
        sess.vehicle = {"state": "no_vehicle", "reason": "adapter reports no OBD power (VBat)"}
    return {"ok": True, "raw_text": text, **result, "selected_port": selected_port,
            "usb_option_present": usb is not None, "usb_checked": bool(usb and usb.checked == 1),
            "screenshot": shot["path"],
            "interpretation": ("adapter found, car not powered/connected" if result["interface_found"] and
                               not result["obd_power"] else "adapter found and OBD power present"
                               if result["interface_found"] else "adapter not found")}


# ----------------------------------------------------------------- modules

def open_module(sess: Session, address: str) -> dict:
    a = addr(address)
    go_main(sess)
    sess.press("Select", screen="main", fresh=True)
    sm = _wait_screen(sess, {"select_module"}, 20, "Select Control Module")
    edits = [c for c in sm.controls if c.kind == "edit" and c.visible and c.enabled]
    if len(edits) != 1:
        raise BridgeError("ambiguous_control", f"expected one Direct Entry field, found {len(edits)}",
                          candidates=[{"ref": c.ref, "context": c.context, "text": c.text} for c in edits])
    sess.act("set_text", edits[0].ref, text=a, fresh=True)
    sess.press("Go!", screen="select_module", settle=1.0, fresh=True)

    def opened(s: Session):
        act = s.active()
        if act and act.screen_id in ("controller", "message"):
            return act
        return None
    res = sess.wait_for(opened, 60, what=f"controller {a}", check_current=True)
    if res.screen_id == "message":
        text = _message_text(res)
        shot = sess.capture(res.hwnd, name=f"open-{a}-message")
        _dismiss(sess, res, fresh=True)
        if NO_ADAPTER.search(text):
            raise BridgeError("no_adapter", text, screenshot=shot["path"])
        if NO_RESPONSE.search(text):
            sess.vehicle = {**sess.vehicle, "last_no_response": a}
            raise BridgeError("no_communication", text, address=a, screenshot=shot["path"])
        raise BridgeError("modal_blocked", text, address=a, screenshot=shot["path"])
    info = controller_info(res)
    sess.vehicle = {**sess.vehicle, "state": "connected", "last_module": a}
    sess.current_module = {"address": a, **info}
    return {"ok": True, "address": a, "screen": res.summary(), **info}


def controller_info(s: Screen) -> dict:
    texts = [norm(c.text) for c in s.controls if c.kind in ("static", "edit") and c.text.strip()]
    joined = "\n".join(texts)
    fields = {}
    for key in ("VAG Number", "Part No", "Component", "Soft. Coding", "Coding", "Shop #", "Extra", "VCID",
                "Protocol", "Comm Status", "ASAM Dataset", "ROD", "Serial"):
        m = re.search(re.escape(key) + r"\s*:?\s*([^\n]+)", joined, re.I)
        if m:
            fields[key] = m.group(1).strip()
    buttons = [c.label for c in s.controls if c.kind == "push" and c.visible]
    return {"controller_fields": fields, "controller_texts": texts[:80], "functions": buttons}


def close_module(sess: Session) -> dict:
    return go_main(sess)


def _read_faults_on_controller(sess: Session, address: str, freeze_frame: bool = True) -> tuple[str, Path, dict]:
    """From an already-open controller screen, open Fault Codes - 02 and read them."""
    sess.press("Fault Codes - 02", screen="controller", fresh=True)
    fc = _wait_screen(sess, {"fault_codes"}, 30, "Fault Codes screen")
    if freeze_frame:
        ff = next((c for c in fc.controls if c.kind == "checkbox" and "freeze frame" in c.label.lower()), None)
        if ff and ff.checked == 0 and ff.enabled:
            sess.act("click", ff.ref, settle=1.0, fresh=True)
    text = _stable_text(sess, "fault_codes", 60)
    raw = sess.run_dir / f"faults-{addr(address)}-{int(time.time())}.txt"
    raw.write_text(text)
    return text, raw, parse_faults(text)


def read_faults(sess: Session, address: str, freeze_frame: bool = True) -> dict:
    a = addr(address)
    mod = open_module(sess, a)
    _, raw, parsed = _read_faults_on_controller(sess, a, freeze_frame=freeze_frame)
    go_main(sess, fresh=True)
    return {"ok": True, "address": a, "module": mod.get("controller_fields"), "source": "control_text",
            "raw_file": str(raw), **parsed}


# ---------------------------------------------------------------- auto-scan

def _logs_dirs(sess: Session) -> list[Path]:
    d = sess.cfg.vcds_dir()
    return [p for p in ((d / "Logs"), (d / "Scans")) if d and p.exists()] if d else []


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


def autoscan(sess: Session, chassis: str | None = None, timeout: float = 900) -> dict:
    go_main(sess)
    sess.press("Auto-Scan", screen="main", kind="push", fresh=True)
    sc = _wait_screen(sess, {"autoscan"}, 20, "Auto-Scan screen")
    # 26.9.0 has a brand box and a chassis box; the chassis box is the long one.
    combos = sorted((c for c in sc.controls if c.kind == "combobox" and c.visible),
                    key=lambda c: c.extra.get("items", 0), reverse=True)
    chosen = None
    if combos:
        combo = combos[0]
        items = sess.read_control(combo.ref, 0, 400)["rows"]
        labels = [r[0] for r in items]
        want = (chassis or "auto-detect").lower().replace(" ", "-")
        idx = next((i for i, l in enumerate(labels) if want in l.lower().replace(" ", "-")), None)
        if idx is None and chassis:
            raise BridgeError("not_found", f"chassis {chassis!r} not in list", options=labels[:60])
        if idx is not None:
            sess.act("select", combo.ref, index=idx, fresh=True)
            chosen = labels[idx]
    started = time.time()
    sess.press("Start", screen="autoscan", settle=1.0, fresh=True)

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
    done = sess.wait_for(finished, timeout, interval=2.0, what="Auto-Scan to finish", check_current=True)
    if done.screen_id == "message":
        text = _message_text(done)
        shot = sess.capture(done.hwnd, name="autoscan-message")
        _dismiss(sess, done, fresh=True)
        code = "no_adapter" if NO_ADAPTER.search(text) else "no_vehicle"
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
            t = p.read_text(errors="replace")
            if END_RE.search(t):
                export, text = p, t
                break
        if export is not None:
            break
        pause(0.5)
    source = "export_file"
    if export is None:
        source = "control_text"
        text = control_text
    run_copy = sess.run_dir / f"autoscan-{int(started)}.txt"
    run_copy.write_text(text or "")
    parsed = parse_autoscan(text or "")
    shot = sess.capture(done.hwnd, name="autoscan")
    go_main(sess, fresh=True)
    if parsed["vin"]:
        sess.vehicle = {**sess.vehicle, "state": "connected", "vin": parsed["vin"], "chassis": parsed["chassis"]}
    reach = [m for m in parsed["status_list"] if m["status"] and "cannot be reached" in m["status"].lower()]
    return {"ok": True, "source": source, "export_file": str(export) if export else None, "raw_file": str(run_copy),
            "control_text_lines": len(control_text.splitlines()), "export_lines": len((text or "").splitlines()),
            "export_matches_screen": (text or "").strip()[-200:] == control_text.strip()[-200:] if export else None,
            "chassis_selected": chosen, "screenshot": shot["path"], "vin_redacted": redact_vin(parsed["vin"]),
            "chassis": parsed["chassis"], "complete": parsed["complete"], "end": parsed["end"],
            "module_count": parsed["module_count"], "fault_total": parsed["fault_total"],
            "unreachable": reach,
            "modules": {a: {"name": m["name"], "fault_count": m["faults"]["parsed_count"],
                            "faults": m["faults"]["faults"], "reachable": m["reachable"],
                            "identification": m["identification"]} for a, m in parsed["modules"].items()},
            "status_list": parsed["status_list"]}


# ---------------------------------------------------------- measuring values

def amv_open(sess: Session, address: str) -> Screen:
    open_module(sess, address)
    ctl = sess.find("controller")
    btn = next((c for c in ctl.controls if c.kind == "push" and re.match(r"adv\.? meas", c.label, re.I)), None)
    if btn is None:
        raise BridgeError("unsupported", "this controller has no Adv. Meas. Values button",
                          functions=[c.label for c in ctl.controls if c.kind == "push"])
    sess.act("click", btn.ref, settle=1.5, fresh=True)
    return _wait_screen(sess, {"amv"}, 30, "Advanced Measuring Values")


def amv_channels(sess: Session, address: str, search: str | None = None) -> dict:
    a = addr(address)
    scr = amv_open(sess, a)
    lists = [c for c in scr.controls if c.kind in ("listview", "listbox") and c.visible]
    if not lists:
        raise BridgeError("incomplete_data", "no channel list found on the AMV screen",
                          controls=[(c.kind, c.label) for c in scr.controls][:60])
    lst = max(lists, key=lambda c: c.extra.get("items", 0))
    rows, off = [], 0
    while True:
        page = sess.read_control(lst.ref, off, 200)
        rows.extend(page["rows"])
        if page["next_offset"] is None:
            break
        off = page["next_offset"]
    names = [" | ".join(r) for r in rows]
    counts = Counter(names)
    dupes = sorted(n for n, cnt in counts.items() if cnt > 1)
    hits = [n for n in names if not search or search.lower() in n.lower()]
    return {"ok": True, "address": a, "list_ref": lst.ref, "source": page["source"],
            "owner_data": page["owner_data"], "total": len(rows), "declared_total": page["total"],
            "complete": len(rows) == page["total"], "duplicates": dupes, "channels": hits[:500],
            "matches": len(hits), "order_check": "rows read in index order 0..n-1"}


def measure_log(sess: Session, seconds: float = 10.0) -> dict:
    """Log the currently selected AMV channels via Log -> Start/Stop; parse the CSV VCDS writes."""
    sess.snapshot()
    if sess.find("amv") is None:
        raise BridgeError("stale_view", "open Advanced Measuring Values and select channels first")
    dirs = _logs_dirs(sess)
    started = time.time()
    sess.press("Log", screen="amv", settle=1.5, fresh=True)
    _wait_screen(sess, {"log"}, 15, "Log dialog")
    sess.press("Start", screen="log", settle=0.5, fresh=True)
    pause(seconds)
    sess.press("Stop", screen="log", settle=1.0, fresh=True)
    sess.press("Done, Close", screen="log", settle=1.0, fresh=True)
    files = _new_files(dirs, started, ".csv")
    if not files:
        raise BridgeError("incomplete_data", "no new CSV log appeared in VCDS\\Logs")
    f = files[-1]
    size1 = f.stat().st_size
    pause(1.0)
    if f.stat().st_size != size1:
        raise BridgeError("incomplete_data", "log file still growing", file=str(f))
    text = f.read_text(errors="replace")
    copy = sess.run_dir / f.name
    copy.write_text(text)
    parsed = parse_measure_csv(text)
    return {"source": "log_csv", "export_file": str(f), "raw_file": str(copy), **parsed,
            "samples": parsed.get("samples", [])[:50], "samples_truncated": parsed.get("sample_count", 0) > 50}


def amv_snapshot(sess: Session) -> dict:
    """Read the values currently shown on the AMV screen (control text, no OCR)."""
    sess.snapshot()
    scr = sess.find("amv")
    if scr is None:
        raise BridgeError("stale_view", "AMV screen is not open")
    out = []
    for c in scr.controls:
        if c.kind == "listview" and c.visible:
            r = sess.read_control(c.ref, 0, 500)
            out.append({"ref": c.ref, "columns": r.get("columns"), "rows": r["rows"], "total": r["total"]})
    return {"ok": True, "tables": out, "read_at": time.time(), "source": "LVM_GETITEMTEXTW"}


# -------------------------------------------------------------- clear codes

CLEAR_DIALOG_BUTTONS = {"yes", "no", "ok", "cancel"}
CLEAR_DIALOG_TEXT = re.compile(r"clear|erase|delet|fault codes? (were|have been)", re.I)


def _is_clear_dialog(s: Screen, fault_codes_hwnd: int) -> bool:
    """Only the clear-codes prompt/result: a plain message box over the Fault Codes window."""
    visible = [c for c in s.controls if c.visible]
    buttons = {c.label.lower() for c in visible if c.kind == "push"}
    return (s.modal_over == fault_codes_hwnd and s.screen_id in ("message", "unknown")
            and all(c.kind in ("static", "push") for c in visible)
            and buttons and buttons <= CLEAR_DIALOG_BUTTONS
            and bool(CLEAR_DIALOG_TEXT.search(s.message_text or " ".join(c.text for c in visible if c.kind == "static"))))


def clear_codes(sess: Session, address: str, user_confirmed: bool) -> dict:
    a = addr(address)
    if not user_confirmed:
        raise BridgeError("user_confirmation_required",
                          f"Clearing fault codes in module {a} erases stored codes and freeze frames.")
    open_module(sess, a)
    _, _, before = _read_faults_on_controller(sess, a)
    fc_hwnd = sess.find("fault_codes").hwnd
    sess.press("Clear Codes - 05", screen="fault_codes", approved=True, settle=1.0, fresh=True)
    for _ in range(4):  # "Are you sure?" -> Yes, then result -> OK
        act = sess.active()
        if act and _is_clear_dialog(act, fc_hwnd):
            b = _first_button(act, ["Yes", "OK"])
            if b:
                sess.act("click", b.ref, approved=True, settle=1.5, fresh=True)
                continue
        elif act and act.modal_over:
            raise BridgeError("modal_blocked", "unexpected dialog while clearing codes; nothing was confirmed",
                              dialog=act.summary())
        break
    # Return to controller (keeping the ECU session open) and re-read faults fresh.
    fc = sess.find("fault_codes")
    if fc and (back := _first_button(fc, BACK_BUTTONS)):
        sess.act("click", back.ref, settle=0.8, fresh=True)
        _wait_screen(sess, {"controller"}, 20, "Open Controller")
    else:
        open_module(sess, a)
    _, _, after = _read_faults_on_controller(sess, a)
    go_main(sess, fresh=True)
    return {"ok": True, "address": a, "before": before["parsed_count"], "after": after["parsed_count"],
            "remaining": after["faults"], "note": "codes that return immediately are still active faults"}


# ------------------------------------------------------------ change plans

REQUIRED_PARAMS = {
    "coding": ("new_coding",),
    "adaptation": ("channel", "new_value"),
    "basic_settings": ("procedure",),
    "output_test": (),
    "raw_click": ("ref",),
}


def vehicle_identity(sess: Session) -> dict:
    v = sess.vehicle or {}
    fields = (getattr(sess, "current_module", {}) or {}).get("controller_fields", {})
    return {"session": sess.id, "vin_redacted": redact_vin(v.get("vin")),
            "vin_hash": hashlib.sha256(v["vin"].encode()).hexdigest()[:12] if v.get("vin") else None,
            "part_no": fields.get("VAG Number") or fields.get("Part No")}


def build_plan(sess: Session, kind: str, module: str | None, params: dict, expected_effect: str,
               preconditions: list[str]) -> ChangePlan:
    if kind not in CHANGE_KINDS:
        raise BridgeError("bad_request", f"kind must be one of {sorted(CHANGE_KINDS)}")
    if kind not in REQUIRED_PARAMS:
        raise BridgeError("unsupported", f"{kind} has no automated flow yet; inspect the screen and use raw_click with approval")
    missing = [k for k in REQUIRED_PARAMS[kind] if k not in params]
    if missing:
        raise BridgeError("bad_request", f"{kind} requires params: {', '.join(missing)}")
    if kind != "raw_click" and not module:
        raise BridgeError("bad_request", f"{kind} requires a module address")
    return ChangePlan(kind=kind, module=addr(module) if module else None, vcds_function=CHANGE_KINDS[kind],
                      params=params, expected_effect=expected_effect, preconditions=sorted(preconditions),
                      vehicle=vehicle_identity(sess))


def _check_raw_click(sess: Session, plan: ChangePlan) -> None:
    _, c = sess.revalidate(plan.params["ref"], None)
    if norm(plan.params.get("text", c.label)).lower() != c.label.lower():
        plan.state = "invalidated"
        raise BridgeError("approval_invalidated", "the button under that ref changed",
                          planned=plan.params.get("text"), now=c.label)


def execute_plan(sess: Session, book: ApprovalBook, plan: ChangePlan) -> dict:
    current = build_plan(sess, plan.kind, plan.module, plan.params, plan.expected_effect, plan.preconditions)
    current.plan_id = plan.plan_id
    if plan.kind == "raw_click":
        _check_raw_click(sess, plan)
    book.request(plan, current)
    if plan.kind == "raw_click":
        _check_raw_click(sess, plan)  # the screen may have moved while the approval dialog was open
    before = {}
    try:
        if plan.kind == "raw_click":
            r = sess.act("click", plan.params["ref"], approved=True, settle=1.0)
            result = {"click": r}
        else:
            result = _run_change(sess, plan, before)
        plan.state = "executed"
    except BridgeError as e:
        plan.state = "failed"
        e.details["plan_id"] = plan.plan_id
        e.details["before"] = before
        raise
    except Exception:
        plan.state = "failed"
        raise
    (sess.run_dir / f"change-{plan.plan_id}.json").write_text(json.dumps(
        {"plan": plan.public(), "before": before, "result": result}, indent=2, default=str))
    return {"ok": True, "plan_id": plan.plan_id, "state": plan.state, "before": before, "result": result}


def _set_field(sess: Session, screen_id: str, value: str, context_hint: str | None = None,
               *, fresh: bool = True) -> None:
    if not fresh or not sess.screens:
        sess.snapshot()
    scr = sess.find(screen_id)
    edits = [c for c in scr.controls if c.kind == "edit" and c.visible and c.enabled]
    if context_hint:
        edits = [c for c in edits if context_hint.lower() in (c.context + " " + c.label).lower()] or edits
    if len(edits) != 1:
        raise BridgeError("ambiguous_control", f"{len(edits)} editable fields on {screen_id}",
                          candidates=[{"ref": c.ref, "context": c.context, "text": c.text} for c in edits])
    sess.act("set_text", edits[0].ref, text=value, fresh=True)


def _select_item(sess: Session, screen_id: str, wanted: str, *, fresh: bool = True) -> str:
    if not fresh or not sess.screens:
        sess.snapshot()
    scr = sess.find(screen_id)
    for c in scr.controls:
        if c.kind in ("combobox", "listbox") and c.visible:
            rows = [r[0] for r in sess.read_control(c.ref, 0, 2000)["rows"]]
            idx = next((i for i, r in enumerate(rows) if wanted.lower() in r.lower()), None)
            if idx is not None:
                sess.act("select", c.ref, index=idx, settle=1.0, fresh=True)
                return rows[idx]
    raise BridgeError("not_found", f"no list item contains {wanted!r} on {screen_id}")


def _run_change(sess: Session, plan: ChangePlan, before: dict) -> dict:
    p = plan.params
    open_module(sess, plan.module)
    if plan.kind == "coding":
        before["controller"] = getattr(sess, "current_module", {})
        sess.press("Coding - 07", screen="controller", settle=1.5, fresh=True)
        scr = _wait_screen(sess, {"coding", "long_coding"}, 20, "Coding screen")
        before["coding_screen_text"] = [c.text for c in scr.controls if c.kind == "edit"]
        _set_field(sess, scr.screen_id, str(p["new_coding"]))
        sess.press("Do It!", screen=scr.screen_id, approved=True, settle=2.0, fresh=True)
        result = _after_commit(sess)
        go_main(sess, fresh=True)
        reopened = open_module(sess, plan.module)
        result["verify_controller_fields"] = reopened.get("controller_fields")
        go_main(sess, fresh=True)
        return result
    if plan.kind == "adaptation":
        sess.press("Adaptation - 10", screen="controller", settle=1.5, fresh=True)
        _wait_screen(sess, {"adaptation"}, 20, "Adaptation screen")
        before["channel"] = _select_item(sess, "adaptation", str(p["channel"]))
        adapt = sess.find("adaptation")
        before["values"] = [c.text for c in adapt.controls if c.kind in ("edit", "static")][:40] if adapt else []
        _set_field(sess, "adaptation", str(p["new_value"]), context_hint="new")
        sess.press(p.get("commit_button", "Do It!"), screen="adaptation", approved=True, settle=2.0, fresh=True)
        result = _after_commit(sess)
        adapt = sess.find("adaptation")
        result["after_values"] = [c.text for c in adapt.controls if c.kind in ("edit", "static")][:40] if adapt else None
        go_main(sess, fresh=True)
        return result
    if plan.kind == "basic_settings":
        sess.press("Basic Settings - 04", screen="controller", settle=1.5, fresh=True)
        _wait_screen(sess, {"basic_settings"}, 20, "Basic Settings screen")
        before["selected"] = _select_item(sess, "basic_settings", str(p["procedure"]))
        sess.press(p.get("start_button", "Go!"), screen="basic_settings", approved=True, settle=2.0, fresh=True)
        result = {"status_text": _stable_text(sess, "basic_settings", float(p.get("observe_seconds", 20)))}
        go_main(sess, fresh=True)
        return result
    if plan.kind == "output_test":
        sess.press("Output Tests - 03", screen="controller", settle=1.5, fresh=True)
        _wait_screen(sess, {"output_tests"}, 20, "Output Tests screen")
        if p.get("test"):
            before["selected"] = _select_item(sess, "output_tests", str(p["test"]))
        sess.press(p.get("start_button", "Start"), screen="output_tests", approved=True, settle=1.0, fresh=True)
        pause(float(p.get("run_seconds", 5)))
        sess.snapshot()
        ot = sess.find("output_tests")
        stop = _first_button(ot, ["Stop"]) if ot else None
        if stop:
            sess.act("click", stop.ref, approved=True, fresh=True)
            ot = sess.find("output_tests")
        result = {"screen_text": [c.text for c in ot.controls if c.text][:60] if ot else None}
        go_main(sess, fresh=True)
        return result
    raise BridgeError("unsupported", f"no flow for {plan.kind}")


def _after_commit(sess: Session) -> dict:
    """Read and acknowledge the dialog VCDS shows after a commit (approved already)."""
    out = {}
    for _ in range(3):
        act = sess.active()
        if act and act.screen_id == "message":
            out.setdefault("dialogs", []).append(_message_text(act))
            b = _first_button(act, ["OK", "Yes"])
            if b:
                sess.act("click", b.ref, approved=True, settle=1.0, fresh=True)
                continue
        break
    return out
