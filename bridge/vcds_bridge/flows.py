"""Composite operations built only from the session's guarded primitives.

Every flow checks the screen it expects after each step, stops on anything
unexpected, and reports where it stopped. Nothing here bypasses the guard:
writes pass approved=True only once the user consented (asked in chat, or full access).
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import re
import time
from pathlib import Path

from . import config
from .approval import CHANGE_KINDS, ApprovalBook, ChangePlan
from .config import pause
from .errors import NEXT_STEPS, BridgeError
from .parsers import (is_port_test_text, last_scan, parse_autoscan, parse_faults, parse_measure_csv, parse_port_test,
                      redact_vin, redact_vins, scan_started_at)
from .screens import BUTTON_IDS, Screen, norm
from .session import Session

BACK_BUTTONS = [
    "Done, Go Back", "Close Controller, Go Back - 06", "Close Controller, Go Back", "Go Back",
    "Done, Close", "Close", "Cancel",
    "Fertig, Zurück", "Zurück", "Schließen", "Abbrechen",
    "Fermer", "Retour", "Annuler", "Volver", "Cerrar", "Cancelar", "Powrót", "Zamknij", "Sluiten",
]
FUNCTION_NA = re.compile(
    r"function not available|funktion nicht verfügbar|fonction non disponible|función no disponible|funkcja niedostępna",
    re.I,
)
NO_RESPONSE = re.compile(
    r"no response|not respond|can'?t (find|connect)|cannot be reached|unable to (connect|open)|"
    r"controller not found|no communication|too many communications? errors|session unreliable|"
    r"keine antwort|nicht erreichbar|steuergerät antwortet nicht|"
    r"aucune réponse|impossible à contacter|pas de réponse|"
    r"sin respuesta|no se puede acceder|brak odpowiedzi|nie można osiągnąć|geen antwoord|niet bereikbaar",
    re.I,
)
NO_ADAPTER = re.compile(
    r"interface\s+not found|failure to communicate|no interface|port (status:)? *(error|not)|hex-?v2 not found|"
    r"interface\s+nicht gefunden|kein interface|interface\s+introuvable|interface\s+no encontrado|nie znaleziono interfejsu",
    re.I,
)
END_RE = re.compile(r"^(?:End|Ende|Fin|Koniec|Einde|Slut|Fine|Konec|Fim)-+", re.M)


ADDRESS_HINT = "Use the hex address from vcds_autoscan's modules list, like '01' or '53'; never a name or a guess."


def addr(a: str | int | None) -> str:
    if a is None or isinstance(a, bool) or (isinstance(a, str) and not a.strip()):
        raise BridgeError("bad_request", "module address is required (hex, e.g. '53')", next_step=ADDRESS_HINT)
    s = str(a).strip()
    raw = s[2:] if s.lower().startswith("0x") else s
    if not raw or len(raw) not in (1, 2, 4):
        raise BridgeError("bad_request", f"module address must be 2 or 4 hex digits: {a!r}", next_step=ADDRESS_HINT)
    try:
        n = int(raw, 16)
    except ValueError:
        raise BridgeError("bad_request", f"invalid hex module address: {a!r}", next_step=ADDRESS_HINT) from None
    if not 0 <= n <= 0xFFFF:
        raise BridgeError("bad_request", f"module address out of range: {a!r}")
    return f"{n:04X}" if len(raw) == 4 else f"{n:02X}"


# ----------------------------------------------------------------- helpers

def _first_button(s: Screen, labels: list[str]):
    for want in labels:
        wl = want.lower()
        for c in s.controls:
            if c.visible and c.enabled and c.kind == "push" and c.label.lower() == wl:
                return c
        cid = BUTTON_IDS.get((s.screen_id, wl))
        if cid:
            for c in s.controls:
                if c.visible and c.enabled and c.kind == "push" and c.id == cid:
                    return c
    return None


def go_main(sess: Session, max_steps: int = 12, *, fresh: bool = False, abort: bool = False) -> dict:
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
        if act.screen_id == "busy":
            # VCDS is talking to the car and its window does not answer yet: wait for it here, so the agent
            # is not handed a vcds_busy it can only retry. wait_for stretches the time from the busy budget.
            sess.wait_for(lambda s: (a := s.active()) and a.screen_id != "busy" and a, 30, what="VCDS to answer")
            path.append("busy:waited")
            continue
        if act.screen_id == "basic_settings" and not abort and _first_button(act, ["Stop"]):
            raise BridgeError("modal_blocked",
                              "Basic Settings procedure is still running; press Stop first before navigating away",
                              dialog=act.summary())
        if act.screen_id in ("message", "session_log_close"):  # never confirm a choice when going back
            btn = _first_button(act, ["Cancel", "No", "Close", "OK"])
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
    return sess.wait_for(pred, timeout, interval=0.25, what=what, check_current=check_current)


def _message_text(s: Screen) -> str:
    return s.message_text or "\n".join(c.text for c in s.controls if c.kind == "static")


def _dismiss(sess: Session, s: Screen, *, fresh: bool = False) -> None:
    btn = _first_button(s, ["Cancel", "No", "Close", "OK"])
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


def _read_all_listbox(sess: Session, ref: str) -> str:
    rows, off = [], 0
    while True:
        page = sess.read_control(ref, off, 400)
        rows.extend(r[0] if isinstance(r, list) and r else str(r) for r in page["rows"])
        if page["next_offset"] is None:
            break
        off = page["next_offset"]
    return "\n".join(rows)


def _screen_text(sess: Session, s: Screen) -> str:
    """Read the main output area of a screen: ListBox (real VCDS), biggest Edit, or status Statics."""
    lb = _results_listbox(s)
    if lb is not None and lb.extra.get("items", 0) > 0:
        return _read_all_listbox(sess, lb.ref)
    big = _big_text(s)
    if big.strip():
        return big
    skip = {"vcds", "basic settings", "label file:", "sample rate:", "0.0"}
    lines = [c.text.strip() for c in sorted(s.controls, key=lambda c: (c.rect[1], c.rect[0]))
             if c.kind == "static" and c.visible and c.text.strip() and c.text.strip().lower() not in skip]
    return "\n".join(lines)


POLL = 0.2  # s between reads while VCDS fills a screen


def _quiet_text(read, timeout: float, what: str, *, complete=None, quiet: float = 2.0, sure: float = 0.4,
                partial_ok: bool = False) -> str:
    """Read until the text has held still for `quiet` s, or for `sure` s once complete(text) says it is whole.

    VCDS fills these screens while it talks to the car, so the car sets the pace; the bridge only adds
    the short confirmation that nothing more is coming."""
    last, since, deadline = None, time.time(), time.time() + timeout
    while True:
        txt, now = read(), time.time()
        if txt != last or not txt:
            last, since = txt, now
        elif now - since >= (sure if complete and complete(txt) else quiet) * config.PACE:
            return txt
        if now >= deadline:
            if partial_ok and last:
                return last
            raise BridgeError("incomplete_data", f"{what} did not settle in {timeout}s", partial=last)
        pause(POLL)


def _stable_text(sess: Session, screen_id: str, timeout: float, complete=None) -> str:
    """Wait until the main results area on the screen stops changing."""
    first = [bool(sess.screens)]

    def read() -> str:
        if not first[0]:
            sess.snapshot()
        first[0] = False
        s = sess.find(screen_id)
        if s is None:
            if any(x.screen_id == "busy" for x in sess.screens):
                return ""  # VCDS UI thread is busy talking to the car; keep polling until it responds
            raise BridgeError("stale_view", f"{screen_id} screen closed while reading")
        return _screen_text(sess, s)
    return _quiet_text(read, timeout, f"{screen_id} text", complete=complete)


def _faults_whole(text: str) -> bool:
    """VCDS's "N Faults Found" matches the faults listed, each with its status line, or no faults at all."""
    p = parse_faults(text)
    return p["no_faults_reported"] or (p["declared_count"] is not None and p["complete"]
                                       and all(f["status"] for f in p["faults"]))


def _advanced_id_whole(text: str) -> bool:
    """Live 26.9.0: VCDS ends the read with its own "VCDS Info:" block, whose last line names the labels."""
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    return "VCDS Info:" in lines and lines[-1].startswith("Labels:")


def _port_test_whole(text: str) -> bool:
    r = parse_port_test(text)
    return r["vbat_v"] is not None and bool(r["can"]) and "testing" not in r["can"].lower()


# ---------------------------------------------------------------- port test

def _no_adapter_hint() -> dict:
    from .usbprobe import adapter_on_usb
    seen = adapter_on_usb()
    if seen is False:
        cause = "Windows sees no Ross-Tech interface on any USB port: cable, port or the adapter itself."
    elif seen:
        cause = ("Windows sees the HEX-V2 but VCDS does not: close other programs that use it (VCIConfig, "
                 "another VCDS), then run Options > Test > Save in VCDS once; reinstall VCDS if that fails.")
    else:
        cause = None
    return {"usb_seen_by_windows": seen, "next_step": NEXT_STEPS["no_adapter"],
            **({"likely_cause": cause} if cause else {})}


def port_test(sess: Session) -> dict:
    go_main(sess)
    sess.press("Options", screen="main", fresh=True)
    opts = _wait_screen(sess, {"options"}, 15, "Options screen")
    usb = next((c for c in opts.controls if c.kind == "radio" and c.label.upper() == "USB"), None)
    selected_port = next((c.label for c in opts.controls if c.kind == "radio" and c.checked == 1), None)
    sess.press("Test", screen="options", fresh=True)
    # No interface: a message box. Interface found: a "Port Test" window whose
    # text fills in while VCDS probes CAN/K, so read it until it stops changing.
    # Live 26.9.0 on Windows also shows a short-lived untitled box while it probes the HEX-V2.
    # Clicking its OK upset the test (a second Port Test window appeared behind our back), so
    # other boxes are only noted, never clicked: they close by themselves.
    other_messages: list[str] = []

    def result(s: Session):
        boxes = [x for x in s.screens if x.screen_id in ("message", "port_test_result")]
        for x in boxes:
            if x.screen_id == "port_test_result" or is_port_test_text(_message_text(x)):
                return x
        for x in boxes:
            t = redact_vins(_message_text(x)).strip()
            if t and t not in other_messages:
                other_messages.append(t)
        return None
    msg = sess.wait_for(result, 45, what="port test result", check_current=True)
    text = _message_text(msg)
    if msg.screen_id == "port_test_result":
        def read() -> str:
            nonlocal msg
            sess.snapshot()
            msg = sess.find("port_test_result") or msg
            return _message_text(msg)
        # Without a car, CAN stays "Testing": then the text holding still is the end.
        text = _quiet_text(read, 20, "port test", complete=_port_test_whole, quiet=1.5, partial_ok=True)
    shot = sess.capture(msg.hwnd, name="port-test")
    result = parse_port_test(text)
    _dismiss(sess, msg, fresh=True)
    # Live 26.9.0: the first test after VCDS starts opens two Port Test windows; close every one.
    for _ in range(3):
        sess.snapshot()
        extra = sess.find("port_test_result")
        if not extra:
            break
        _dismiss(sess, extra, fresh=True)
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
            **({"other_messages": other_messages} if other_messages else {}),
            **({} if result["interface_found"] else _no_adapter_hint()),
            "interpretation": ("adapter found, car not powered/connected" if result["interface_found"] and
                               not result["obd_power"] else "adapter found and OBD power present"
                               if result["interface_found"] else "adapter not found")}


# ----------------------------------------------------------------- modules

INIT_STATUS = re.compile(r"\binit\.\.\.\s*$", re.I)  # controller comm status while connecting
MODULE_COOLDOWN_S = 5.0  # pause per module address after no_communication/timeout to avoid CAN gateway congestion


def open_module(sess: Session, address: str) -> dict:
    a = addr(address)
    now = time.monotonic()
    until = sess._module_cooldowns.get(a, 0.0)
    if now < until:
        raise BridgeError("cooldown",
                          f"module {a} recently failed to respond; wait before retrying",
                          address=a, retry_after=round(until - now, 2))
    go_main(sess)
    sess.press("Select", screen="main", fresh=True)
    sm = _wait_screen(sess, {"select_module"}, 35, "Select Control Module")
    edits = [c for c in sm.controls if c.kind == "edit" and c.visible and c.enabled]
    if len(edits) != 1:
        raise BridgeError("ambiguous_control", f"expected one Direct Entry field, found {len(edits)}",
                          candidates=[{"ref": c.ref, "context": c.context, "text": c.text} for c in edits])
    sess.act("set_text", edits[0].ref, text=a, fresh=True)
    sess.press("Go!", screen="select_module", settle=0, fresh=True)  # the wait below is the real condition

    def opened(s: Session):
        act = s.active()
        if act and act.screen_id == "message":
            return act
        # VCDS shows the controller screen first ("CAN init..."), populates Controller Info and enables
        # functions once the ECU has answered, and may still give up with "No Response" while initialising.
        if act and act.screen_id == "controller" and not any(
                c.kind == "static" and INIT_STATUS.search(c.text) for c in act.controls) and any(
                c.kind == "push" and c.enabled and not c.label.lower().startswith("close") for c in act.controls) and (
                controller_info(act)["controller_fields"]):
            return act
        return None
    try:
        res = sess.wait_for(opened, 60, what=f"controller {a}", check_current=True)
        if res.screen_id == "message":
            _raise_for_message(sess, res, a)
    except BridgeError as e:
        if e.code in ("no_communication", "timeout", "vcds_unresponsive") and config.PACE > 0:
            sess._module_cooldowns[a] = time.monotonic() + MODULE_COOLDOWN_S * config.PACE
        raise
    sess._module_cooldowns.pop(a, None)
    info = controller_info(res)
    sess.vehicle = {**sess.vehicle, "state": "connected", "last_module": a}
    sess.current_module = {"address": a, **info}
    return {"ok": True, "address": a, "screen": res.summary(), **info}


def _raise_for_message(sess: Session, msg: Screen, a: str) -> None:
    """VCDS answered opening a module with a message: dismiss it and say what it means."""
    text = _message_text(msg)
    shot = sess.capture(msg.hwnd, name=f"open-{a}-message")
    _dismiss(sess, msg, fresh=True)
    if NO_ADAPTER.search(text):
        raise BridgeError("no_adapter", text, screenshot=shot["path"])
    if NO_RESPONSE.search(text):
        sess.vehicle = {**sess.vehicle, "last_no_response": a}
        raise BridgeError("no_communication", text, address=a, screenshot=shot["path"])
    if FUNCTION_NA.search(text):
        raise BridgeError("unsupported", text, address=a, screenshot=shot["path"])
    raise BridgeError("modal_blocked", text, address=a, screenshot=shot["path"])


def _press_function(sess: Session, label: str, a: str, settle: float = 0.4) -> None:
    """Press a controller function once VCDS has enabled it; fail fast if ECU init is done and it stays disabled."""
    def ready(s: Session):
        act = s.active()
        if act and act.screen_id == "message":
            return act
        ctl = s.find("controller")
        if not (ctl and ctl.enabled):
            return None
        want_id = BUTTON_IDS.get(("controller", label.lower()))
        # The label wins: on a UDS controller the KWP button id can belong to another, enabled button
        # (live 26.9.0, engine 01), which made a greyed-out Meas. Blocks look ready.
        pushes = [c for c in ctl.controls if c.kind == "push"]
        btn = (next((c for c in pushes if c.label == label), None)
               or next((c for c in pushes if want_id and c.id == want_id), None))
        if btn and btn.enabled:
            return ctl
        # If Fault Codes - 02 is enabled and Controller Info is populated, VCDS finished init and this button is greyed out.
        fc_ready = any(c.kind == "push" and c.enabled and (c.label.lower().startswith("fault codes") or c.id == 1095)
                       for c in ctl.controls)
        if btn and not btn.enabled and fc_ready and controller_info(ctl)["controller_fields"]:
            return "disabled"
        return None
    res = sess.wait_for(ready, 30, what=f"'{label}' on controller {a}", check_current=True)
    if res == "disabled":
        hint = " (on UDS controllers, use Adv. Meas. Values instead)" if "meas. blocks" in label.lower() else ""
        raise BridgeError("unsupported", f"'{label}' is disabled on controller {a}{hint}")
    if res.screen_id == "message":
        _raise_for_message(sess, res, a)
    sess.press(label, screen="controller", settle=settle, fresh=True)


def controller_info(s: Screen) -> dict:
    vis = [c for c in s.controls if c.kind in ("static", "edit") and c.visible and c.text.strip()]
    texts = [norm(c.text) for c in vis]
    joined = "\n".join(texts)
    fields = {}
    keys = ("VAG Number", "Part No", "Component", "Soft. Coding", "Coding", "Shop #", "Extra", "VCID",
            "Protocol", "Comm Status", "ASAM Dataset", "ROD", "Serial")
    # Real VCDS puts each label Static to the left of its value Static/Edit on the same row.
    for key in keys:
        kl = key.lower()
        for lab in vis:
            if lab.kind != "static" or lab.rect[2] <= lab.rect[0]:
                continue
            if norm(lab.text).rstrip(":").strip().lower() != kl:
                continue
            lcy = (lab.rect[1] + lab.rect[3]) / 2
            right = [c for c in vis if c is not lab and c.rect[2] > c.rect[0]
                     and abs((c.rect[1] + c.rect[3]) / 2 - lcy) <= 10 and c.rect[0] >= lab.rect[2] - 4]
            if right:
                val = norm(min(right, key=lambda c: c.rect[0]).text)
                if val and not val.endswith(":"):
                    fields[key] = val
                    break
        if key not in fields:
            m = re.search(re.escape(key) + r"[ \t]*:?[ \t]*([^:\s][^\n]*)", joined, re.I)  # value on the same line only
            if m:
                fields[key] = m.group(1).strip()
    buttons = [c.label for c in s.controls if c.kind == "push" and c.visible]
    return {"controller_fields": fields, "controller_texts": texts[:80], "functions": buttons}


def close_module(sess: Session) -> dict:
    return go_main(sess)


def _read_faults_on_controller(sess: Session, address: str, freeze_frame: bool = True) -> tuple[str, Path, dict]:
    """From an already-open controller screen, open Fault Codes - 02 and read them."""
    _press_function(sess, "Fault Codes - 02", address)
    fc = _wait_screen(sess, {"fault_codes"}, 30, "Fault Codes screen")
    if freeze_frame:
        ff = next((c for c in fc.controls if c.kind == "checkbox" and "freeze frame" in c.label.lower()), None)
        if ff and ff.checked == 0 and ff.enabled:
            sess.act("click", ff.ref, settle=0, fresh=True)
    text = _stable_text(sess, "fault_codes", 60, complete=_faults_whole)
    raw = sess.run_dir / f"faults-{addr(address)}-{int(time.time())}.txt"
    raw.write_text(text, encoding="utf-8")
    return text, raw, parse_faults(text)


def read_faults(sess: Session, address: str, freeze_frame: bool = True) -> dict:
    a = addr(address)
    _to_controller(sess, a)  # the module stays open: the next read on it needs no reconnect
    _, raw, parsed = _read_faults_on_controller(sess, a, freeze_frame=freeze_frame)
    return {"ok": True, "address": a, "module": sess.current_module.get("controller_fields"),
            "source": "control_text", "raw_file": str(raw), **parsed}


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


def gateway_list(sess: Session) -> dict:
    """2-second CAN Gateway Installation List: every installed module and OK / Malfunction status."""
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
    go_main(sess, fresh=True)
    if not status:
        msg = " ".join(ln.strip() for ln in text.splitlines() if ln.strip())[:300]
        if "not supported" in msg.lower():
            raise BridgeError("unsupported", msg or "Gateway Installation List not supported by the gateway")
        raise BridgeError("no_communication", msg or "no modules returned by Gateway Installation List")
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
            raise BridgeError("not_found", f"chassis {chassis!r} not in list; pass one of 'closest' exactly",
                              closest=_closest_labels(chassis, labels), option_count=len(labels))
        if idx is not None:
            sess.act("select", combo.ref, index=idx, fresh=True)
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
    done = sess.wait_for(finished, timeout, interval=1.0, what="Auto-Scan to finish", check_current=True)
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
    run_copy = sess.run_dir / f"autoscan-{int(started)}.txt"
    run_copy.write_text(text or "", encoding="utf-8")
    (sess.run_dir / f"autoscan-{int(started)}-screen.txt").write_text(control_text, encoding="utf-8")
    shown = [ln.strip() for ln in control_text.splitlines() if ln.strip()]
    saved = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    # The export starts with a file header (date, version, VIN) that the result list does not show.
    head = next((i for i in range(min(12, len(saved))) if shown and saved[i] == shown[0]), 0)
    body = saved[head:]
    diff_at = next((i for i, (a, b) in enumerate(zip(shown, body, strict=False)) if a != b), None)
    if diff_at is None and len(shown) != len(body):
        diff_at = min(len(shown), len(body))
    parsed = parse_autoscan(text or "")
    shot = sess.capture(done.hwnd, name="autoscan")
    go_main(sess, fresh=True)
    if parsed["vin"]:
        sess.vehicle = {**sess.vehicle, "state": "connected", "vin": parsed["vin"], "chassis": parsed["chassis"]}
    if not parsed["module_count"]:
        # The scan ran but no module answered: say what VCDS said instead of reporting an empty car.
        said = [ln for ln in body if not ln.startswith(("VIN:", "Scan:", "-"))]
        raise BridgeError("no_vehicle", " ".join(said[:3]) or "no control module answered the Auto-Scan",
                          raw_file=str(run_copy), end=parsed["end"], screenshot=shot["path"])
    reach = [m for m in parsed["status_list"] if m["status"] and "cannot be reached" in m["status"].lower()]
    return {"ok": True, "source": source, "export_file": str(export) if export else None, "raw_file": str(run_copy),
            "export_matches_screen": diff_at is None if export else None,
            "first_difference_line": diff_at, "screen_lines": len(shown), "export_scan_lines": len(saved),
            "export_header_lines": head,
            "chassis_selected": chosen, "screenshot": shot["path"], "vin": parsed["vin"],
            "vin_redacted": redact_vin(parsed["vin"]),
            "chassis": parsed["chassis"], "complete": parsed["complete"], "end": parsed["end"],
            "module_count": parsed["module_count"], "fault_total": parsed["fault_total"],
            "unreachable": reach,
            "modules": {a: {"name": m["name"], "fault_count": m["faults"]["parsed_count"],
                            "faults": m["faults"]["faults"], "reachable": m["reachable"],
                            "identification": m["identification"]} for a, m in parsed["modules"].items()},
            "status_list": parsed["status_list"]}


# ---------------------------------------------------------- measuring values

def amv_open(sess: Session, address: str) -> Screen:
    a = addr(address)
    sess.snapshot()
    if sess.current_module.get("address") == a and sess.find("amv") and sess.find("amv_selector"):
        return sess.find("amv")  # already open on this module: keep its channel selection
    _to_controller(sess, a)
    ctl = sess.find("controller")
    btn = next((c for c in ctl.controls if c.kind == "push" and re.match(r"adv\.? meas", c.label, re.I)), None)
    if btn is None:
        raise BridgeError("unsupported", "this controller has no Adv. Meas. Values button",
                          functions=[c.label for c in ctl.controls if c.kind == "push"])
    _press_function(sess, btn.label, addr(address), settle=1.5)
    # The channel selector opens on top of the AMV window, so wait for both to exist, not to be active.
    return sess.wait_for(lambda s: s.find("amv") if s.find("amv_selector") else None, 30,
                         what="Advanced Measuring Values and its channel selector")


def _selector_list(sess: Session):
    sel = sess.find("amv_selector")
    lst = sel and next((c for c in sel.controls if c.kind == "listview" and c.visible), None)
    if lst is None:
        raise BridgeError("bad_request", "AMV is not open: give address= (the module) and the bridge opens it")
    return lst


def _read_channels(sess: Session) -> tuple[str, list[dict], dict]:
    """Every row of the selector, in index order, with its checkbox state (ListView data, not pixels)."""
    lst = _selector_list(sess)
    rows, checked, off = [], [], 0
    while True:
        page = sess.read_control(lst.ref, off, 200)
        rows.extend(page["rows"])
        checked.extend(page.get("checked") or [0] * len(page["rows"]))
        if page["next_offset"] is None:
            break
        off = page["next_offset"]
    chans = [{"index": i, "name": " ".join(x for x in r[:-1] if x).strip(), "loc": r[-1], "checked": bool(k)}
             for i, (r, k) in enumerate(zip(rows, checked, strict=True))]
    return lst.ref, chans, page


def amv_channels(sess: Session, address: str, search: str | None = None) -> dict:
    a = addr(address)
    amv_open(sess, a)
    ref, chans, page = _read_channels(sess)
    counts = Counter((c["name"], c["loc"]) for c in chans)
    dupes = sorted(f"{n} {loc}" for (n, loc), cnt in counts.items() if cnt > 1)
    hits = [c for c in chans if not search or search.lower() in f"{c['name']} {c['loc']}".lower()]
    cap = 500 if search else 100
    truncated = len(hits) > cap
    out = {"ok": True, "address": a, "list_ref": ref, "source": page["source"],
           "owner_data": page["owner_data"], "total": len(chans), "declared_total": page["total"],
           "complete": len(chans) == page["total"], "duplicates": dupes[:5], "channels": hits[:cap],
           "matches": len(hits), "selected": [c["loc"] for c in chans if c["checked"]],
           "next_step": (f"Showing {cap} of {len(hits)} channels; pass search='...' to filter." if truncated
                         else "Pick up to 12 by loc or name with vcds_measure(action='select', channels=[..]).")}
    if len(dupes) > 5:
        out["duplicate_count"] = len(dupes)
    if truncated:
        out["truncated"] = True
    return out


def _to_controller(sess: Session, a: str) -> None:
    """Back out to module a's controller screen if it is the one open; else open it (saves a reconnect)."""
    sess.snapshot()
    if sess.current_module.get("address") == a and sess.find("controller"):
        for _ in range(4):
            act = sess.active()
            if act and act.screen_id == "controller":
                return
            btn = act and act.screen_id != "message" and _first_button(act, ["Done, Go Back", "Go Back"])
            if not btn:
                break
            sess.act("click", btn.ref, settle=0.8, fresh=True)
    open_module(sess, a)


# Read-only controller functions: (button, screen id). Each screen's other buttons are gated as usual.
READ_FUNCTIONS = {"advanced_id": ("Advanced ID - 1A", "advanced_id"),
                  "readiness": ("Readiness - 15", "readiness"),
                  "supported_codes": ("Supp. Codes - 18", "supported_codes")}


def _label_values(scr: Screen) -> dict:
    """Pair each label with its value static on Readiness screens (both UDS diesel and classic layouts)."""
    vis = [c for c in scr.controls if c.kind == "static" and c.visible and c.text.strip()]
    by_id = {c.id: c.text.strip() for c in vis if c.id > 0}
    # Live 26.9.0 UDS diesel Readiness: labels 1346..1360 pair with values 1236..1250 (-110 offset),
    # and Readiness Status (1511) sits next to 4 binary byte boxes (1244..1247).
    uds_pairs = {by_id[i]: by_id[i - 110] for i in range(1346, 1361) if i in by_id and (i - 110) in by_id}
    if uds_pairs:
        bits = [by_id[i] for i in range(1244, 1248) if i in by_id]
        if bits:
            uds_pairs["Readiness Status"] = " ".join(bits)
        return uds_pairs
    st = sorted(vis, key=lambda c: (c.rect[1], c.rect[0]))
    out, used = {}, set()
    for lab in st:
        if lab.hwnd in used:
            continue
        under = [v for v in st if v is not lab and v.hwnd not in used and 0 <= v.rect[1] - lab.rect[3] <= 12
                 and v.rect[0] < lab.rect[2] and lab.rect[0] < v.rect[2]]
        if under:
            val = min(under, key=lambda v: v.rect[1])
            used |= {lab.hwnd, val.hwnd}
            out[lab.text.strip()] = val.text.strip()
    return out


ADAPT_PLACEHOLDER = re.compile(r"^documented adaptation channels", re.I)


def _is_uds_adaptation(scr: Screen) -> bool:
    return "uds adaptation" in scr.title.lower() or any(
        c.kind == "push" and c.label.lower() == "do it!" for c in scr.controls)


def _adaptation_values(scr: Screen) -> dict:
    """What the Adaptation window shows for the current channel (both classic and UDS 26.9.0 layouts)."""
    if _is_uds_adaptation(scr):
        combo = next((c for c in scr.controls if c.kind == "combobox" and c.visible
                      and c.context.lower().startswith("channel")), None)
        stored = next((c.text.strip() for c in scr.controls
                       if c.kind == "static" and c.visible and c.context.lower() == "stored value"), "")
        return {"channel": combo.text.strip() if combo else None, "available": True,
                "stored_value": stored if stored and stored.lower() != "please select a channel" else None,
                "uds": True}
    by_ctx = {c.context: c.text.strip() for c in scr.controls if c.kind in ("static", "edit") and c.context}
    texts = [c.text.strip() for c in sorted(scr.controls, key=lambda c: (c.rect[1], c.rect[0]))
             if c.kind == "static" and c.visible and not c.context and c.text.strip()]
    if texts and texts[0].upper().startswith("ERROR"):
        return {"channel": by_ctx.get("Channel"), "available": False, "message": " ".join(texts)}
    out = {"channel": by_ctx.get("Channel"), "available": True, "stored_value": by_ctx.get("Stored value"),
           "min": None, "max": None}
    rest, i = [], 0
    while i < len(texts):
        key = {"min. value": "min", "max. value": "max"}.get(texts[i].lower())
        if key and i + 1 < len(texts):
            out[key], i = texts[i + 1], i + 2
        else:
            rest.append(texts[i])
            i += 1
    out["unit"] = rest[0] if rest and len(set(rest)) == 1 else None  # VCDS repeats the unit per value box
    if len(set(rest)) > 1:
        out["other_text"] = rest
    return out


def _read_all_rows(sess: Session, ref: str, page: int = 2000) -> list[str]:
    """Read every row from a ComboBox/ListBox/ListView, paginating past the 2000-row helper cap."""
    rows: list[str] = []
    offset = 0
    while True:
        r = sess.read_control(ref, offset, page)
        chunk = [row[0] for row in r.get("rows", [])]
        rows.extend(chunk)
        total = int(r.get("total") or 0)
        offset += len(chunk)
        if not chunk or offset >= total:
            break
    return rows


def adaptation_read(sess: Session, address: str, channel: str | None = None) -> dict:
    """List the documented adaptation channels, or read one (by name or number) without writing."""
    a = addr(address)
    number = None
    if channel is not None and len(channel) > 200:
        raise BridgeError("bad_request", "channel is too long; pass its number or a few words of its name")
    if channel is not None and channel.strip().isdigit():
        if not 0 <= int(channel) <= 255:
            raise BridgeError("bad_request", "adaptation channel numbers are 0..255")
        number = f"{int(channel):02d}"
    _to_controller(sess, a)
    _press_function(sess, "Adaptation - 10", a, settle=0)
    scr = _wait_screen(sess, {"adaptation", "message"}, 30, "Adaptation screen")
    if scr.screen_id == "message":
        _raise_for_message(sess, scr, a)
    try:
        uds = _is_uds_adaptation(scr)
        combo = next((c for c in scr.controls if c.kind == "combobox" and c.visible
                      and (not uds or c.context.lower().startswith("channel"))), None)
        if combo is None:
            combo = next(c for c in scr.controls if c.kind == "combobox" and c.visible)
        rows = _read_all_rows(sess, combo.ref)
        names = [r for r in rows if not ADAPT_PLACEHOLDER.match(r)]
        if channel is None:
            return {"ok": True, "address": a, "uds": uds, "channels": names, "source": "control_text"}
        name = None
        if number is not None:
            if uds:
                raise BridgeError("bad_request", "UDS Adaptation uses named channels, not 0..255 numbers",
                                  channels=names[:50])
            _set_field(sess, "adaptation", number, context_hint="channel", settle=0)
            sess.press("Read", screen="adaptation", settle=0, fresh=True)
        else:
            q = channel.strip().lower()
            name = (next((n for n in names if n.lower() == q), None)
                    or next((n for n in names if q in n.lower()), None))
            if name is None:
                raise BridgeError("not_found", f"no documented adaptation channel named {channel!r}",
                                  channels=names[:60])
            sess.act("select", combo.ref, index=rows.index(name), settle=0, fresh=True)
        last = [None]

        def shown(s: Session):
            v = _adaptation_values(s.find("adaptation"))
            if uds:
                ready = bool(v.get("stored_value"))
            else:
                ok = v["channel"] not in (None, "", "00") or number == "00"
                ready = ok and (v.get("message") or v.get("stored_value") or v.get("min")) is not None
            same, last[0] = ready and v == last[0], v
            return v if same else None
        values = sess.wait_for(shown, 20, what="the adaptation channel's values")
        return {"ok": True, "address": a, "name": name, **values, "source": "control_text",
                "note": "values and Min./Max. Value exactly as VCDS shows them; their meaning comes from the channel name"}
    finally:
        _leave_adaptation(sess)


def _leave_adaptation(sess: Session) -> None:
    """Close the channel description window(s) and go back to the open controller; never commits."""
    sess.snapshot()
    for x in [x for x in sess.screens if x.screen_id == "channel_help"]:
        sess.act("close", f"c{x.hwnd}", fresh=True)
    adapt = sess.find("adaptation")
    btn = adapt and _first_button(adapt, ["Done, Go Back", "Go Back"])
    if btn:
        sess.act("click", btn.ref, settle=0.8, fresh=True)
        _wait_screen(sess, {"controller"}, 20, "Open Controller")


def module_read(sess: Session, address: str, function: str) -> dict:
    """Open one read-only controller function and return what it shows (control text, no OCR)."""
    if function not in READ_FUNCTIONS:
        raise BridgeError("bad_request", f"function must be one of {', '.join(READ_FUNCTIONS)}")
    label, sid = READ_FUNCTIONS[function]
    a = addr(address)
    _to_controller(sess, a)
    _press_function(sess, label, a, settle=0)
    scr = _wait_screen(sess, {sid, "message"}, 30, label)
    if scr.screen_id == "message":
        _raise_for_message(sess, scr, a)
    values = None
    if function == "readiness":  # label/value statics, no text area: wait until two snapshots agree
        last = [None]

        def settled(s: Session):
            v = _label_values(s.find(sid)) if s.find(sid) else None
            hit, last[0] = (v if v and v == last[0] else None), v
            return hit
        values = sess.wait_for(settled, 30, what="readiness values", check_current=False)
        text = "\n".join(f"{k} {v}" for k, v in values.items())
    else:
        text = _stable_text(sess, sid, 30, complete=_advanced_id_whole if function == "advanced_id" else None)
    raw = sess.run_dir / f"{function}-{a}-{int(time.time())}.txt"
    raw.write_text(text, encoding="utf-8")
    lines = text.splitlines()
    return {"ok": True, "address": a, "function": function, "source": "control_text", "raw_file": str(raw),
            "total": len(lines), "lines": lines[:300], **({"values": values} if values else {})}


MB_ROWS = 3  # group rows in the Measuring Blocks window


def _mb_rows(scr: Screen) -> list[tuple]:
    """(group field, its Go! button) per row, top to bottom."""
    rows = []
    for e in sorted((c for c in scr.controls if c.kind == "edit" and c.visible), key=lambda c: c.rect[1]):
        cy = (e.rect[1] + e.rect[3]) / 2
        go = next((c for c in scr.controls if c.kind == "push" and c.label == "Go!" and c.rect[1] <= cy <= c.rect[3]),
                  None)
        if go:
            rows.append((e, go))
    return rows


def _mb_read(scr: Screen, groups: list[str]) -> list[dict]:
    """Pair each value box with the label lines under it and the group title above it, by position."""
    def cy(c):
        return (c.rect[1] + c.rect[3]) / 2
    rows = _mb_rows(scr)
    statics = [c for c in scr.controls if c.kind == "static" and c.visible]
    out = []
    for i, ((edit, go), g) in enumerate(zip(rows, groups, strict=False)):
        top, bot, left = edit.rect[1], edit.rect[3], go.rect[2]
        below = min(rows[i + 1][0].rect[1] - 20 if i + 1 < len(rows) else bot + 60, bot + 60)
        mine = [c for c in statics if c.rect[0] >= left]
        boxes = sorted((c for c in mine if top - 4 <= cy(c) <= bot + 4), key=lambda c: c.rect[0])
        title = " ".join(c.text.strip() for c in mine if top - 22 <= cy(c) < top - 4 and c.text.strip())
        fields = []
        for n, box in enumerate(boxes, 1):
            lines = sorted((c for c in mine if bot + 4 < cy(c) < below and
                            box.rect[0] <= (c.rect[0] + c.rect[2]) / 2 <= box.rect[2]), key=cy)
            fields.append({"field": n, "label": " ".join(c.text.strip() for c in lines if c.text.strip()),
                           "value": box.text.strip()})
        out.append({"group": g, "title": title, "fields": fields})
    return out


def measuring_blocks(sess: Session, address: str, groups: list) -> dict:
    """Read 1-3 measuring-block groups as VCDS shows them (control text, no OCR).

    Live 26.9.0: Measuring Blocks and Basic Settings share one window, and only its 'Switch To Basic
    Settings' button proves read mode, so nothing is pressed without it. Each row's Go! works once per
    window and a newly typed group does not enable it again, so the window is opened fresh per call."""
    try:
        gs = [f"{int(str(g).strip()):03d}" for g in groups or []]
    except ValueError:
        raise BridgeError("bad_request", "groups are numbers 0..255") from None
    if not 1 <= len(gs) <= MB_ROWS or any(int(g) > 255 or int(g) < 0 for g in gs):
        raise BridgeError("bad_request", f"give 1..{MB_ROWS} groups, each 0..255")
    a = addr(address)
    _to_controller(sess, a)
    _press_function(sess, "Meas. Blocks - 08", a, settle=1.5)
    scr = _wait_screen(sess, {"measuring_blocks", "basic_settings", "message"}, 30, "Measuring Blocks")
    if scr.screen_id == "message":
        _raise_for_message(sess, scr, a)
    if scr.screen_id != "measuring_blocks":
        raise BridgeError("unsupported", "the shared window did not prove Measuring Blocks mode; nothing pressed",
                          screen=scr.summary())
    rows = _mb_rows(scr)
    if len(rows) < len(gs) or not all(go.enabled for _, go in rows[:len(gs)]):
        raise BridgeError("incomplete_data", "expected fresh group rows with enabled Go! buttons",
                          rows=[(e.text, go.enabled) for e, go in rows])
    for idx, ((edit, go), g) in enumerate(zip(rows, gs, strict=False)):
        sess.act("set_text", edit.ref, text=g, settle=0, fresh=True)
        sess.act("click", go.ref, settle=0, fresh=True)
        if sess.wait_for(lambda s, ref=go.ref, i=idx, grp=g: _go_used(s, ref, i, grp), 20,
                         what=f"VCDS to take group {g}").screen_id == "message":
            _raise_for_message(sess, sess.active(), a)

    def shown(s: Session):
        act = s.active()
        if act and act.screen_id == "message":
            return act
        m = s.find("measuring_blocks")
        if m is None:
            return None
        rs = _mb_rows(m)[:len(gs)]
        # On available groups Go! turns grey; on "ERROR: Group N Not Available" VCDS keeps Go! enabled.
        read = _mb_read(m, gs)
        ok = len(rs) == len(gs) and all(e.text.strip() == g for (e, _), g in zip(rs, gs, strict=True))
        return m if ok and all(any(f["value"] for f in r["fields"]) for r in read) else None
    res = sess.wait_for(shown, 20, what="measuring block values")
    if res.screen_id == "message":
        _raise_for_message(sess, res, a)
    return {"ok": True, "address": a, "source": "control_text", "mode_proof": "Switch To Basic Settings",
            "groups": _mb_read(res, gs)}


def _go_used(s: Session, ref: str, row_idx: int = 0, group: str = ""):
    """A row is taken once Go! turns grey OR VCDS fills its boxes (e.g. 'ERROR: Group N Not Available')."""
    act = s.active()
    if act and act.screen_id == "message":
        return act
    m = s.find("measuring_blocks")
    go = m and next((c for c in m.controls if c.ref == ref), None)
    if go and not go.enabled:
        return m
    if m:
        rows = _mb_read(m, [group] * (row_idx + 1))
        if row_idx < len(rows) and any(f["value"] for f in rows[row_idx]["fields"]):
            return m
    return None


AMV_MAX_CHANNELS = 12  # Ross-Tech: up to 12 values can be shown at once


def amv_select(sess: Session, channels: list[str]) -> dict:
    """Make exactly these channels (by loc like '003-1' or by name) the checked ones; read back the state."""
    if not channels or len(channels) > AMV_MAX_CHANNELS:
        raise BridgeError("bad_request", f"give 1..{AMV_MAX_CHANNELS} channels")
    sess.snapshot()
    ref, chans, _ = _read_channels(sess)
    want = set()
    for key in channels:
        k = key.strip().lower()
        hit = next((c for c in chans if c["loc"].lower() == k), None) or \
            next((c for c in chans if c["name"].lower() == k), None)
        if hit is None:
            raise BridgeError("not_found", f"no channel {key!r}", options=[f"{c['loc']} {c['name']}" for c in chans][:60])
        want.add(hit["index"])
    for c in chans:  # untick first, so the 12-value limit is never hit midway
        if c["checked"] and c["index"] not in want:
            sess.act("check", ref, index=c["index"], checked=False, settle=0, fresh=True)
    for c in chans:
        if not c["checked"] and c["index"] in want:
            sess.act("check", ref, index=c["index"], checked=True, settle=0, fresh=True)
    _, after, _ = _read_channels(sess)
    selected = [c["loc"] for c in after if c["checked"]]
    if sorted(c["index"] for c in after if c["checked"]) != sorted(want):
        raise BridgeError("incomplete_data", "VCDS did not keep the requested selection", selected=selected)
    # Wait briefly for VCDS's AMV ListView to finish swapping rows and clearing "Please Wait..."
    # so the immediate next snapshot never reads a stale value shifted from the previous channel set.
    scr = sess.find("amv")
    lv = scr and next((c for c in scr.controls if c.kind == "listview" and c.visible), None)
    values_pending = False
    if lv is not None and config.PACE > 0:
        deadline = time.monotonic() + 2.0
        settled = False
        while time.monotonic() < deadline:
            rows = sess.read_control(lv.ref, 0, 50).get("rows", [])
            if len(rows) == len(selected) and not any("please wait" in cell.lower() for r in rows for cell in r):
                settled = True
                break
            pause(0.08)
        values_pending = not settled
    out = {"ok": True, "selected": selected,
           "next_step": "Read values with action='snapshot' or record them with action='log'."}
    if values_pending:
        out["values_pending"] = True
    return out


def measure_log(sess: Session, seconds: float = 10.0) -> dict:
    """Log the currently selected AMV channels via Log -> Start/Stop; parse the CSV VCDS writes."""
    if not 0.05 <= float(seconds) <= 600.0:
        raise BridgeError("bad_request", "seconds must be between 0.05 and 600")
    sess.snapshot()
    if sess.find("amv") is None:
        raise BridgeError("bad_request", "AMV is not open: give address= (the module) and the bridge opens it")
    dirs = _logs_dirs(sess)
    started = time.time()
    sess.press("Log", screen="amv", settle=0, fresh=True)
    dlg = _wait_screen(sess, {"log"}, 15, "Log dialog")
    # VCDS reuses the default file name and appends to it: remember where this run's data begins.
    named = next((c.text.strip() for c in dlg.controls if c.kind == "edit" and c.text.strip()), "")
    vdir = sess.cfg.vcds_dir()
    target = None
    if named and vdir:
        cand = (vdir / named.replace("\\", "/")).resolve()
        logs_root = (vdir / "Logs").resolve()
        if cand.is_relative_to(logs_root):
            target = cand
    offset = target.stat().st_size if target and target.is_file() else 0
    sess.press("Start", screen="log", settle=0, fresh=True)
    pause(seconds)
    # Clicks are posted, so Stop is handled before Done, Close; the file is ours once its size holds still.
    sess.press("Stop", screen="log", settle=0, fresh=True)
    sess.press("Done, Close", screen="log", settle=0, fresh=True)
    after_log = _wait_screen(sess, {"amv", "message"}, 15, "AMV after closing the log")
    if after_log.screen_id == "message":
        _raise_for_message(sess, after_log, (getattr(sess, "current_module", {}) or {}).get("address", "??"))

    def written() -> str:
        files = [target] if target and target.is_file() and target.stat().st_size > offset else \
            _new_files(dirs, started, ".csv")
        return f"{files[-1]}\0{files[-1].stat().st_size}" if files else ""
    f = Path(_quiet_text(written, 10, "the CSV log in VCDS\\Logs", quiet=0.5).split("\0")[0])
    if f != target:
        offset = 0
    whole = f.read_bytes()
    text = whole[offset:].decode("cp1252", errors="replace")  # VCDS writes ANSI
    copy = sess.run_dir / f.name
    copy.write_text(text, encoding="utf-8")
    parsed = parse_measure_csv(text)
    if not parsed.get("ok", True) and offset:
        # Appended rows without their own header: use the file's header, keep only the new rows.
        before = parse_measure_csv(whole[:offset].decode("cp1252", errors="replace"))
        full = parse_measure_csv(whole.decode("cp1252", errors="replace"))
        n0 = before.get("sample_count", 0)
        parsed = {**full, "samples": full.get("samples", [])[n0:],
                  "sample_count": full.get("sample_count", 0) - n0}
    return {"source": "log_csv", "export_file": str(f), "raw_file": str(copy), "file_offset": offset, **parsed,
            "samples": parsed.get("samples", [])[:50], "samples_truncated": parsed.get("sample_count", 0) > 50}


def amv_snapshot(sess: Session) -> dict:
    """Read the values currently shown on the AMV screen (control text, no OCR)."""
    sess.snapshot()
    scr = sess.find("amv")
    if scr is None:
        raise BridgeError("bad_request", "AMV is not open: give address= (the module) and the bridge opens it")
    out = []
    for c in scr.controls:
        if c.kind == "listview" and c.visible:
            r = sess.read_control(c.ref, 0, 500)
            out.append({"ref": c.ref, "columns": r.get("columns"), "rows": r["rows"], "total": r["total"]})
    r = {"ok": True, "tables": out, "read_at": time.time(), "source": "LVM_GETITEMTEXTW"}
    pending = sum(1 for t in out for row in t["rows"] if any("please wait" in cell.lower() for cell in row))
    if pending:
        r["pending_channels"] = pending
    if not any(t["total"] for t in out):
        r["note"] = "no channels are shown: VCDS opens AMV with none selected; use action=select first"
    return r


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


def clear_codes(sess: Session, address: str, consent: bool) -> dict:
    a = addr(address)
    if not consent:
        raise BridgeError("approval_required",
                          f"Clearing fault codes in module {a} erases stored codes and freeze frames.")
    _to_controller(sess, a)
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
        elif act and act.modal_over and act.hwnd != fc_hwnd:  # Fault Codes itself is owned by the controller
            raise BridgeError("modal_blocked", "unexpected dialog while clearing codes; nothing was confirmed",
                              dialog=act.summary())
        break
    # Return to controller (keeping the ECU session open) and re-read faults fresh.
    fc = sess.find("fault_codes")
    if fc and (back := _first_button(fc, BACK_BUTTONS)):
        sess.act("click", back.ref, settle=0.8, fresh=True)
        _wait_screen(sess, {"controller"}, 20, "Open Controller")
    else:
        _to_controller(sess, a)
    _, _, after = _read_faults_on_controller(sess, a)
    go_main(sess, fresh=True)
    return {"ok": True, "address": a, "before": before["parsed_count"], "after": after["parsed_count"],
            "remaining": after["faults"], "note": "codes that return immediately are still active faults"}


# ------------------------------------------------------------ change plans

REQUIRED_PARAMS = {
    "coding": ("new_coding",),
    "adaptation": ("channel", "new_value"),
    "basic_settings": ("procedure",),
    "output_test": ("test",),
    "security_access": ("code",),
}


def vehicle_identity(sess: Session, module: str | None = None) -> dict:
    v = sess.vehicle or {}
    cur = getattr(sess, "current_module", {}) or {}
    fields = cur.get("controller_fields", {}) if (not module or cur.get("address") == module) else {}
    return {"session": sess.id, "vin": v.get("vin"), "vin_redacted": redact_vin(v.get("vin")),
            "vin_hash": hashlib.sha256(v["vin"].encode()).hexdigest()[:12] if v.get("vin") else None,
            "part_no": fields.get("VAG Number") or fields.get("Part No")}


def build_plan(sess: Session, kind: str, module: str | None, params: dict, expected_effect: str,
               preconditions: list[str]) -> ChangePlan:
    if kind not in CHANGE_KINDS:
        raise BridgeError("bad_request", f"kind must be one of {sorted(CHANGE_KINDS)}")
    missing = [k for k in REQUIRED_PARAMS[kind] if params.get(k) is None or not str(params.get(k)).strip()]
    if missing:
        raise BridgeError("bad_request", f"{kind} requires non-empty params: {', '.join(missing)}")
    if not module:
        raise BridgeError("bad_request", f"{kind} requires a module address")
    a = addr(module)
    return ChangePlan(kind=kind, module=a, vcds_function=CHANGE_KINDS[kind],
                      params=params, expected_effect=expected_effect, preconditions=sorted(preconditions),
                      vehicle=vehicle_identity(sess, a))


def execute_plan(sess: Session, book: ApprovalBook, plan: ChangePlan, consent: bool) -> dict:
    current = build_plan(sess, plan.kind, plan.module, plan.params, plan.expected_effect, plan.preconditions)
    current.plan_id = plan.plan_id
    book.check(plan, current)
    if not consent:
        raise BridgeError("approval_required", "ask the user in chat before running this change",
                          plan_id=plan.plan_id, summary=plan.describe())
    plan.state = "approved"
    before, result, err_info = {}, None, None
    try:
        result = _run_change(sess, plan, before)
        plan.state = "executed"
    except BridgeError as e:
        plan.state = "failed"
        e.details["plan_id"] = plan.plan_id
        e.details["before"] = before
        err_info = {"code": e.code, "message": e.message}
        raise
    except Exception as e:
        plan.state = "failed"
        err_info = {"code": "internal_error", "message": f"{type(e).__name__}: {e}"}
        raise
    finally:
        rec = {"plan": plan.public(), "before": before, "result": result}
        if err_info:
            rec["error"] = err_info
        (sess.run_dir / f"change-{plan.plan_id}.json").write_text(
            json.dumps(rec, indent=2, default=str), encoding="utf-8")
    return {"ok": True, "plan_id": plan.plan_id, "state": plan.state, "before": before, "result": result}


def _field_hint_text(scr: Screen, edit) -> str:
    """Groupbox/label text plus any Static sitting directly left of or above an Edit."""
    parts = [edit.context, edit.label]
    if edit.rect[2] > edit.rect[0]:
        ecy = (edit.rect[1] + edit.rect[3]) / 2
        for s in scr.controls:
            if s.kind != "static" or not s.visible or not s.text.strip() or s.rect[2] <= s.rect[0]:
                continue
            scy = (s.rect[1] + s.rect[3]) / 2
            left = abs(scy - ecy) <= 12 and s.rect[2] <= edit.rect[0] + 6 and edit.rect[0] - s.rect[2] <= 120
            above = 0 <= edit.rect[1] - s.rect[3] <= 28 and s.rect[0] <= edit.rect[2] and s.rect[2] >= edit.rect[0]
            if left or above:
                parts.append(s.text)
    return " ".join(parts).lower()


def _set_field(sess: Session, screen_id: str, value: str, context_hint: str | None = None,
               *, fresh: bool = True, settle: float = 0.4) -> None:
    if not fresh or not sess.screens:
        sess.snapshot()
    scr = sess.find(screen_id)
    edits = [c for c in scr.controls if c.kind == "edit" and c.visible and c.enabled]
    if context_hint:
        hint = context_hint.lower()
        matched = [c for c in edits if hint in _field_hint_text(scr, c)]
        if not matched:
            raise BridgeError("not_found", f"no editable field matching {context_hint!r} on {screen_id}",
                              candidates=[{"ref": c.ref, "context": c.context, "text": c.text} for c in edits])
        edits = matched
    if len(edits) != 1:
        raise BridgeError("ambiguous_control", f"{len(edits)} editable fields on {screen_id}",
                          candidates=[{"ref": c.ref, "context": c.context, "text": c.text} for c in edits])
    r = sess.act("set_text", edits[0].ref, text=value, settle=settle, fresh=True)
    if "readback" in r and r["readback"] != value:
        raise BridgeError("incomplete_data",
                          f"field readback {r['readback']!r} did not match requested value {value!r} (possible truncation)",
                          readback=r["readback"])


def _match_row(rows: list[str], wanted: str, what: str) -> int:
    """Exact case-insensitive match first; else require a unique substring match (never guess on ambiguity)."""
    q = wanted.strip().lower()
    exact = [i for i, r in enumerate(rows) if r.strip().lower() == q]
    if len(exact) == 1:
        return exact[0]
    subs = [i for i, r in enumerate(rows) if q in r.lower()]
    if len(subs) == 1:
        return subs[0]
    if len(subs) > 1:
        raise BridgeError("ambiguous_control", f"multiple items match {wanted!r} in {what}; give an exact name",
                          candidates=[rows[i] for i in subs[:20]])
    raise BridgeError("not_found", f"no item matches {wanted!r} in {what}", options=rows[:40])


def _select_item(sess: Session, screen_id: str, wanted: str, *, fresh: bool = True) -> str:
    if not fresh or not sess.screens:
        sess.snapshot()
    scr = sess.find(screen_id)
    for c in scr.controls:
        if c.kind in ("combobox", "listbox") and c.visible:
            rows = _read_all_rows(sess, c.ref)
            idx = _match_row(rows, wanted, screen_id)
            sess.act("select", c.ref, index=idx, settle=1.0, fresh=True)
            return rows[idx]
    raise BridgeError("not_found", f"no list control on {screen_id}")


BS_DONE_RE = re.compile(
    r"\b(finished|completed|correctly|aborted|not running|"
    r"beendet|abgeschlossen|korrekt|abgebrochen|läuft nicht|"
    r"terminé|achevé|interrompu|finalizado|completado|zakończono)\b", re.I)
COMMIT_ALLOWED = {"save", "do it!", "speichern", "übernehmen", "sauver", "enregistrer", "guardar", "zapisz"}
START_ALLOWED = {"go!", "start", "on/off/next", "ein/aus/weiter", "démarrer", "iniciar"}
REJECT_RE = re.compile(
    r"\b(rejected|not accepted|out of range|invalid|failed|refused|not supported|error|"
    r"abgelehnt|nicht akzeptiert|ungültig|fehlgeschlagen|nicht unterstützt|fehler|"
    r"rejeté|refusé|invalide|erreur|rechazado|inválido|odrzucony|błąd)\b", re.I)
SAVE_CONFIRM_RE = re.compile(r"save value:.*to channel:.*are you sure\?", re.I | re.S)


def _run_change(sess: Session, plan: ChangePlan, before: dict) -> dict:
    committed = [False]
    try:
        return _run_change_inner(sess, plan, before, committed)
    except BridgeError as e:
        if committed[0] and e.code not in ("rejected", "unknown_outcome", "incomplete_data"):
            raise BridgeError("unknown_outcome",
                              f"commit was already sent, but a post-commit step failed ({e.code}: {e.message})",
                              committed=True, original_error=e.code) from None
        raise
    except Exception as e:
        if committed[0]:
            raise BridgeError("unknown_outcome",
                              f"commit was already sent, but a post-commit step crashed ({type(e).__name__}: {e})",
                              committed=True) from None
        raise


def _run_change_inner(sess: Session, plan: ChangePlan, before: dict, committed: list[bool]) -> dict:
    p = plan.params
    # Stay on the open controller if it is already plan.module (preserves an active Security Access - 16 session).
    _to_controller(sess, plan.module)
    ctl = sess.find("controller")
    live_fields = controller_info(ctl)["controller_fields"] if ctl else {}
    expected_pn = (plan.vehicle or {}).get("part_no")
    actual_pn = live_fields.get("VAG Number") or live_fields.get("Part No")
    if expected_pn and (not actual_pn or actual_pn.strip().lower() != expected_pn.strip().lower()):
        raise BridgeError("approval_invalidated",
                          f"controller part number changed ({expected_pn!r} -> {actual_pn!r}); prepare a new plan")
    if plan.kind == "coding":
        before["controller"] = getattr(sess, "current_module", {})
        _press_function(sess, "Coding - 07", plan.module, settle=0)
        scr = _wait_screen(sess, {"coding", "long_coding"}, 20, "Coding screen")
        before["coding_screen_text"] = [c.text for c in scr.controls if c.kind == "edit"]
        # Long Coding shows both "Current coding:" and "New coding:" edits; Short Coding shows "Software Coding".
        edits = [c for c in scr.controls if c.kind == "edit" and c.visible and c.enabled]
        hint = ("new coding" if any("new coding" in _field_hint_text(scr, e) for e in edits)
                else ("coding" if len(edits) > 1 else None))
        _set_field(sess, scr.screen_id, str(p["new_coding"]), context_hint=hint)
        committed[0] = True
        sess.press("Do It!", screen=scr.screen_id, approved=True, settle=2.0, fresh=True)
        result = _after_commit(sess)
        go_main(sess, fresh=True)
        reopened = open_module(sess, plan.module)
        fields = reopened.get("controller_fields") or {}
        result["verify_controller_fields"] = fields
        actual = fields.get("Soft. Coding") or fields.get("Coding")
        if actual and actual.lower() != "long coding":
            result["verified"] = actual.strip().lower() == str(p["new_coding"]).strip().lower()
            if not result["verified"]:
                go_main(sess, fresh=True)
                raise BridgeError("incomplete_data",
                                  f"coding read-back mismatch: expected {p['new_coding']!r}, got {actual!r}",
                                  verify_controller_fields=fields, verified=False, committed=True)
        go_main(sess, fresh=True)
        return result
    if plan.kind == "adaptation":
        _press_function(sess, "Adaptation - 10", plan.module, settle=1.5)
        scr = _wait_screen(sess, {"adaptation"}, 20, "Adaptation screen")
        uds = _is_uds_adaptation(scr)
        try:
            ch = str(p["channel"]).strip()
            numbered = False
            if not uds and re.fullmatch(r"\d{1,3}", ch) and 0 <= int(ch) <= 255:
                num = f"{int(ch):02d}"
                _set_field(sess, "adaptation", num, context_hint="channel", settle=0)
                sess.press("Read", screen="adaptation", settle=0, fresh=True)
                last = [None]

                def _read_ready(s: Session):
                    v = _adaptation_values(s.find("adaptation"))
                    ok = v["channel"] not in (None, "", "00") or num == "00"
                    ready = ok and (v.get("message") or v.get("stored_value") or v.get("min")) is not None
                    same, last[0] = ready and v == last[0], v
                    return v if same else None
                sess.wait_for(_read_ready, 20, what="adaptation channel values")
                before["channel"] = num
                numbered = True
            else:
                before["channel"] = _select_item(sess, "adaptation", ch)
            adapt = sess.find("adaptation")
            before["values"] = [c.text for c in adapt.controls if c.kind in ("edit", "static")][:40] if adapt else []
            new_val = str(p["new_value"])
            new_combo = adapt and next((c for c in adapt.controls if c.kind == "combobox" and c.visible
                                        and c.context.lower() == "new value"), None)
            if new_combo:
                rows = [r[0] for r in sess.read_control(new_combo.ref, 0, 500)["rows"]]
                idx = _match_row(rows, new_val, "New value")
                sess.act("select", new_combo.ref, index=idx, settle=0.4, fresh=True)
            else:
                _set_field(sess, "adaptation", new_val, context_hint="new")
            commit_btn = str(p.get("commit_button", "Do It!" if uds else "Save"))
            if commit_btn.lower() not in COMMIT_ALLOWED:
                raise BridgeError("bad_request", f"commit_button must be one of {sorted(COMMIT_ALLOWED)}")
            if uds:
                committed[0] = True
                sess.press(commit_btn, screen="adaptation", approved=True, settle=2.0, fresh=True)
            else:
                # Classic 26.9.0 Adaptation uses Test then Save (Ross-Tech manual).
                sess.press("Test", screen="adaptation", approved=True, settle=1.5, fresh=True)
                committed[0] = True
                sess.press(commit_btn, screen="adaptation", approved=True, settle=2.0, fresh=True)
            result = _after_commit(sess)
            adapt = sess.find("adaptation")
            result["after_values"] = [c.text for c in adapt.controls if c.kind in ("edit", "static")][:40] if adapt else None
            if adapt and numbered:
                # Live 26.9.0: after Save, classic Adaptation blanks every field, so the screen proves nothing.
                # Read the channel again on the same screen (the controller, and any Security Access, stays open).
                try:
                    _set_field(sess, "adaptation", before["channel"], context_hint="channel", settle=0)
                    sess.press("Read", screen="adaptation", settle=0, fresh=True)
                    last[0] = None
                    rb = sess.wait_for(_read_ready, 20, what="adaptation read-back")
                    result["read_back"] = rb.get("stored_value")
                    result["read_back_matches"] = norm(str(rb.get("stored_value") or "")) == norm(new_val)
                except BridgeError as e:
                    result["read_back_error"] = f"{e.code}: {e.message}"
            return result
        finally:
            if sess.find("adaptation"):
                _leave_adaptation(sess)
            go_main(sess, fresh=True)
    if plan.kind == "basic_settings":
        observe = float(p.get("observe_seconds", 20))
        if not 0.0 <= observe <= 300.0:
            raise BridgeError("bad_request", "observe_seconds must be between 0 and 300")
        start_btn = str(p.get("start_button", "Go!"))
        if start_btn.lower() not in START_ALLOWED:
            raise BridgeError("bad_request", f"start_button must be one of {sorted(START_ALLOWED)}")
        _press_function(sess, "Basic Settings - 04", plan.module, settle=1.5)
        warnings = []
        scr = _wait_screen(sess, {"basic_settings", "message"}, 20, "Basic Settings screen")
        if scr.screen_id == "message":
            ok_btn = _first_button(scr, ["OK"])
            other_btns = [c for c in scr.controls if c.kind == "push" and c.visible and c.label.lower() != "ok"]
            if not ok_btn or other_btns:
                _raise_for_message(sess, scr, plan.module)
            warnings.append(_message_text(scr))
            sess.act("click", ok_btn.ref, approved=True, settle=1.0, fresh=True)
            _wait_screen(sess, {"basic_settings"}, 20, "Basic Settings screen")
        before["selected"] = _select_item(sess, "basic_settings", str(p["procedure"]))
        committed[0] = True
        sess.press(start_btn, screen="basic_settings", approved=True, settle=2.0, fresh=True)
        # Wait for explicit completion text (never quit early just because a long procedure holds steady text).
        deadline = time.monotonic() + observe * config.PACE
        status_text, still_running = "", False
        while True:
            sess.snapshot()
            bs = sess.find("basic_settings")
            if bs is None:
                break
            status_text = _screen_text(sess, bs)
            stop_btn = _first_button(bs, ["Stop"])
            still_running = bool(stop_btn and stop_btn.enabled)
            if status_text and BS_DONE_RE.search(status_text) and not still_running:
                break
            if time.monotonic() >= deadline:
                break
            pause(0.5)
        result = {"status_text": status_text, "still_running": still_running}
        if warnings:
            result["warnings"] = warnings
        if not still_running:
            go_main(sess, fresh=True)
        return result
    if plan.kind == "output_test":
        run_sec = float(p.get("run_seconds", 5))
        if not 0.0 <= run_sec <= 120.0:
            raise BridgeError("bad_request", "run_seconds must be between 0 and 120")
        start_btn = str(p.get("start_button", "Start"))
        if start_btn.lower() not in START_ALLOWED:
            raise BridgeError("bad_request", f"start_button must be one of {sorted(START_ALLOWED)}")
        _press_function(sess, "Output Tests - 03", plan.module, settle=1.5)
        _wait_screen(sess, {"output_tests"}, 20, "Output Tests screen")
        before["selected"] = _select_item(sess, "output_tests", str(p["test"]))
        committed[0] = True
        sess.press(start_btn, screen="output_tests", approved=True, settle=1.0, fresh=True)
        pause(run_sec)
        sess.snapshot()
        ot = sess.find("output_tests")
        stop = _first_button(ot, ["Stop"]) if ot else None
        if stop:
            sess.act("click", stop.ref, approved=True, fresh=True)
            ot = sess.find("output_tests")
        result = {"screen_text": [c.text for c in ot.controls if c.text][:60] if ot else None}
        go_main(sess, fresh=True)
        return result
    if plan.kind == "security_access":
        _press_function(sess, "Security Access - 16", plan.module, settle=1.5)
        _wait_screen(sess, {"security_access"}, 20, "Security Access screen")
        _set_field(sess, "security_access", str(p["code"]), context_hint="security access key")
        committed[0] = True
        sess.press("Do it!", screen="security_access", approved=True, settle=1.5, fresh=True)
        result = _after_commit(sess)
        # Keep the controller open: closing the controller drops the ECU security access session.
        return result
    raise BridgeError("unsupported", f"no flow for {plan.kind}")


def _is_commit_dialog(s: Screen) -> bool:
    """A plain modal dialog after a commit: 'message' or any modal OK/Yes/No prompt (e.g. 'Security access sucessful')."""
    if s.screen_id == "message":
        return True
    if not s.modal_over:
        return False
    visible = [c for c in s.controls if c.visible]
    btns = {c.label.lower() for c in visible if c.kind == "push"}
    return bool(btns) and btns <= {"ok", "yes", "no", "cancel"} and all(c.kind in ("static", "push") for c in visible)


def _after_commit(sess: Session) -> dict:
    """Read and acknowledge expected commit dialogs; refuse unexpected 2-choice warnings and raise on rejections."""
    dialogs, confirmed_once = [], False
    for _ in range(3):
        act = sess.active()
        if not (act and _is_commit_dialog(act)):
            break
        text = _message_text(act)
        dialogs.append(text)
        btns = [c for c in act.controls if c.kind == "push" and c.visible]
        if REJECT_RE.search(text):
            ok_btn = _first_button(act, ["OK", "Close", "Cancel"])
            if ok_btn:
                sess.act("click", ok_btn.ref, approved=True, settle=0.8, fresh=True)
            raise BridgeError("rejected", text.strip(), dialogs=dialogs)
        if len(btns) == 1 and btns[0].label.lower() in ("ok", "close"):
            sess.act("click", btns[0].ref, approved=True, settle=1.0, fresh=True)
            continue
        if not confirmed_once and SAVE_CONFIRM_RE.search(text):
            yes_btn = _first_button(act, ["Yes", "OK"])
            if yes_btn:
                confirmed_once = True
                sess.act("click", yes_btn.ref, approved=True, settle=1.0, fresh=True)
                continue
        raise BridgeError("modal_blocked", f"unexpected dialog after commit: {text.strip()}", dialogs=dialogs)
    act = sess.active()
    if act and _is_commit_dialog(act):
        raise BridgeError("modal_blocked", f"dialog still open after commit: {_message_text(act).strip()}",
                          dialogs=dialogs)
    return {"dialogs": dialogs} if dialogs else {}
