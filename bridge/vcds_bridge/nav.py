"""Shared steps for every flow: addresses, going back, waiting for screens, reading text, the port test and
opening a controller. Built only from the session's guarded primitives.
"""
from __future__ import annotations

import functools
import re
import time
from pathlib import Path

from . import config
from .config import pause
from .errors import NEXT_STEPS, BridgeError
from .parsers import (is_port_test_text, parse_faults, parse_port_test,
                      redact_vins)
from .screens import BUTTON_IDS, CLOUD_BUSY, Screen, link_error_code, norm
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


SCAN_STEP_SCREENS = ("controller", "fault_codes", "busy")


def _autoscan_running(sess: Session) -> bool:
    """An Auto-Scan this call did not start is still going (left by a killed daemon, or started by the user).
    Live 26.9.0, 2026-12-08: while it runs, the Auto-Scan window has Stop enabled, or it is disabled under the
    module being scanned (Open Controller with "ESC = Stop Auto-Run", then its Fault Codes). Backing out of any
    of these, as go_main would, cuts the scan short: VCDS then offers Close and the bridge clicked it."""
    for s in sess.screens:
        if any(c.visible and c.kind == "push" and "stop auto-run" in c.label.lower() for c in s.controls):
            return True
    scan = sess.find("autoscan")
    if scan is None:
        return False
    if any(c.visible and c.enabled and c.kind == "push" and c.label == "Stop" for c in scan.controls):
        return True
    return not scan.enabled and any(s.screen_id in SCAN_STEP_SCREENS for s in sess.screens)


def go_main(sess: Session, max_steps: int = 12, *, fresh: bool = False, abort: bool = False) -> dict:
    """Back out of every VCDS screen to the main screen without committing anything."""
    path = []
    if not fresh or not sess.screens:
        sess.snapshot()
    for _ in range(max_steps):
        act = sess.active()
        if act is None:
            sess.raise_if_closing()  # live (garage/pc-chaos.py): VCDS was closing or had just been killed
            raise BridgeError("no_session", "VCDS has no windows")
        if act.screen_id == "main":
            return {"ok": True, "path": path}
        if act.screen_id == "busy":
            # VCDS is talking to the car and its window does not answer yet: wait for it here, so the agent
            # is not handed a vcds_busy it can only retry. wait_for stretches the time from the busy budget.
            sess.wait_for(lambda s: (a := s.active()) and a.screen_id != "busy" and a, 30, what="VCDS to answer")
            path.append("busy:waited")
            continue
        pushes = [c for c in act.controls if c.kind == "push" and c.visible] if act.screen_id == "message" else []
        if len(pushes) == 1 and norm(pushes[0].label).upper() == "OK":
            # Live pc-chaos P0850: a box with only OK ("busy talking to VCDS-Cloud", "Failure to communicate")
            # over an Auto-Scan held the scan still for good. OK alone answers no question: press it, even
            # while a scan runs; a box that asks (Yes/No/Cancel) is still left to the user below.
            sess.act("click", pushes[0].ref, fresh=True)
            if CLOUD_BUSY.search(_message_text(act)):
                sess.close_vciconfig()
            path.append("message:OK")
            continue
        if not abort and _autoscan_running(sess):
            raise BridgeError("scan_running", "An Auto-Scan is still running in VCDS", dialog=act.summary())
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
        asks = {c.label.lower() for c in act.controls if c.kind == "push" and c.visible} & {"yes", "no", "ok", "cancel"}
        if not btn and act.modal_over and act.screen_id == "unknown" and len(asks) >= 2:
            # A question the bridge does not know (Yes/No on an unknown box): neither answer is safe to assume,
            # and closing it may count as one. The user left it open; they answer it.
            raise BridgeError("modal_blocked", f"VCDS is asking a question: {_message_text(act).strip()}",
                              dialog=act.summary(),
                              next_step="Ask the user to answer it in VCDS (vcds_session action='show' brings "
                                        "VCDS up), then call back again. Do not answer it for them.")
        if btn:
            sess.act("click", btn.ref, settle=0.8, fresh=True)
            path.append(f"{act.screen_id}:{btn.label}")
        else:
            sess.act("close", f"c{act.hwnd}", fresh=True)
            path.append(f"{act.screen_id}:WM_CLOSE")
    raise BridgeError("timeout", "could not return to the main screen", path=path)


def _closed_under_us(what: str) -> BridgeError:
    return BridgeError("stale_view", f"{what} closed before VCDS finished (a key or another program closed it); "
                       "VCDS is back on an earlier screen: try again")


def _wait_screen(sess: Session, ids: set[str], timeout: float, what: str, *, check_current: bool = True) -> Screen:
    # Live (garage/pc-chaos.py): the screen opened and was closed at once; this waited out its timeout. A screen
    # that showed (a message box does not count: short ones come and go) and then left VCDS on main for a while
    # was closed under the bridge.
    seen, main_since = False, None

    def pred(s: Session):
        nonlocal seen, main_since
        act = s.active()
        if act and act.screen_id in ids:
            return act
        if any(x.screen_id in ids and x.screen_id != "message" for x in s.screens):
            seen, main_since = True, None
        elif seen and act and act.screen_id == "main":
            main_since = main_since or time.monotonic()
            if time.monotonic() - main_since >= CLOSED_UNDER_US_S * config.PACE:
                raise _closed_under_us(what)
        else:
            main_since = None
        return None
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
CLOSED_UNDER_US_S = 1.5  # VCDS back on main this long after the awaited screen left: someone closed it


def _quiet_text(read, timeout: float, what: str, *, complete=None, quiet: float = 2.0, sure: float = 0.4,
                partial_ok: bool = False) -> str:
    """Read until the text has held still for `quiet` s, or for `sure` s once complete(text) says it is whole.

    VCDS fills these screens while it talks to the car, so the car sets the pace; the bridge only adds
    the short confirmation that nothing more is coming."""
    last, since, deadline = None, time.monotonic(), time.monotonic() + timeout
    while True:
        txt, now = read(), time.monotonic()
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


CLOUD_RETRY_S = 3.0  # VCDS: "Please try again in a few seconds"
CLOUD_BUDGET_S = 20.0  # live: longer budgets did not help; each answered box can open Interface Config again
VCICONFIG_WAIT_S = 15.0  # Interface Config checks for an update in a few seconds


def cloud_retry(fn):
    """Run fn again while the HEX-V2 is busy talking to VCDS-Cloud (adapter_busy), for up to CLOUD_BUDGET_S, and
    close the idle Interface Config windows VCDS opened meanwhile: the agent gets the answer, not the wait."""
    @functools.wraps(fn)
    def run(sess: Session, *a, **k):
        end, busy = time.monotonic() + CLOUD_BUDGET_S * config.PACE, False
        sess.close_vciconfig()  # one that came up after the last call gave up
        while True:
            try:
                r = fn(sess, *a, **k)
                if busy and r.get("interface_found") is False:
                    # live: a port test just after the busy box found no adapter for a few seconds more
                    raise BridgeError("adapter_busy", "the adapter is not found while it is busy")
                return r
            except BridgeError as e:
                busy = busy or e.code == "adapter_busy"
                if e.code != "adapter_busy" or time.monotonic() >= end:
                    if e.code == "adapter_busy" and sess.close_vciconfig(VCICONFIG_WAIT_S):
                        e.details["vciconfig_open"] = True
                    raise
            sess.log("adapter_busy_retry", op=fn.__name__)
            sess.close_vciconfig(VCICONFIG_WAIT_S)  # live: a port test right after it found no adapter
            pause(CLOUD_RETRY_S)
    return run


@cloud_retry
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
    gone_since = None  # neither Options nor a result, VCDS on main: someone closed the test (live, pc-chaos)

    def result(s: Session):
        nonlocal gone_since
        boxes = [x for x in s.screens if x.screen_id in ("message", "port_test_result")]
        act = s.active()
        if not boxes and act and act.screen_id == "main" and not s.find("options"):
            gone_since = gone_since or time.monotonic()
            if time.monotonic() - gone_since >= CLOSED_UNDER_US_S * config.PACE:
                raise _closed_under_us("the port test")
        else:
            gone_since = None
        for x in boxes:
            if x.screen_id == "port_test_result" or is_port_test_text(t := _message_text(x)) or CLOUD_BUSY.search(t):
                return x
        for x in boxes:
            t = redact_vins(_message_text(x)).strip()
            if t and t not in other_messages:
                other_messages.append(t)
        return None
    try:
        msg = sess.wait_for(result, 45, what="port test result", check_current=True)
    except BridgeError as e:
        if other_messages:
            e.details["other_messages"] = other_messages
        raise
    text = _message_text(msg)
    if CLOUD_BUSY.search(text):  # its OK opens VCDS Interface Config; cloud_retry closes that once idle
        _dismiss(sess, msg, fresh=True)
        go_main(sess)
        raise BridgeError("adapter_busy", text.strip())
    if msg.screen_id == "port_test_result":
        def read() -> str:
            nonlocal msg
            sess.snapshot()
            msg = sess.find("port_test_result") or msg
            return _message_text(msg)
        # Without a car, CAN stays "Testing": then the text holding still is the end.
        text = _quiet_text(read, 20, "port test", complete=_port_test_whole, quiet=1.5, partial_ok=True)
    result = parse_port_test(text)
    sess.note_battery(result["vbat_v"])  # writes are checked against it (Session.guard, changes.py)
    # A picture only when something is wrong: the text says it all otherwise, and a capture costs time.
    shot = sess.capture(msg.hwnd, name="port-test") if not (result["interface_found"] and result["obd_power"]) else {}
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
    sess.adapter = {**result, "checked_at": time.time(), "checked_mono": time.monotonic()}
    if result["obd_power"] is False:
        sess.vehicle = {"state": "no_vehicle", "reason": "adapter reports no OBD power (VBat)"}
    return {"ok": True, "raw_text": text, **result, "selected_port": selected_port,
            "usb_option_present": usb is not None, "usb_checked": bool(usb and usb.checked == 1),
            **({"screenshot": shot["path"]} if shot else {}),
            **({"other_messages": other_messages} if other_messages else {}),
            **({} if result["interface_found"] else _no_adapter_hint()),
            "interpretation": ("adapter found, car not powered/connected" if result["interface_found"] and
                               not result["obd_power"] else "adapter found and OBD power present"
                               if result["interface_found"] else "adapter not found")}


LINK_FRESH_S = 60.0  # a port test this recent still says what the adapter sees


def link_state(sess: Session) -> str | None:
    """Why nothing answered, when the adapter can say: "no_adapter" (VCDS finds no interface) or "no_vehicle"
    (the interface is there, but the OBD port gives it no power: not in the car, or the car is off). None when
    the adapter sees a powered car, or nothing can be known. Live 2026-12-10: HEX-V2 on USB, not in a car; a
    module read and the gateway list said no_communication ("the bus may be asleep") although VBat was 0.01 V.
    Uses a port test from the last minute, or runs one (about 3 s)."""
    if sess.cfg.backend == "sim":  # the simulator's adapter is part of its scenario; the PC's USB is not
        return None
    a = sess.adapter
    if not (a and time.monotonic() - a.get("checked_mono", float("-inf")) < LINK_FRESH_S):
        try:
            a = port_test(sess)
        except BridgeError as e:
            if e.code == "adapter_busy":
                raise
            return None
    if a.get("interface_found") is False:
        return "no_adapter"
    if a.get("interface_found") and a.get("obd_power") is False:
        return "no_vehicle"
    return None


UNPOWERED_FRESH_S = 15.0  # review: a car plugged in after an older port test must not be called no_vehicle


def _known_unpowered(sess: Session) -> bool:
    """A port test from the last few seconds found the adapter without OBD power: no car will answer."""
    a = sess.adapter
    return bool(a and time.monotonic() - a.get("checked_mono", float("-inf")) < UNPOWERED_FRESH_S and a.get("interface_found")
                and a.get("obd_power") is False)


NO_POWER_MSG = "the adapter is found, but the OBD port gives it no power: it is not in a car, or the car is off"


# ----------------------------------------------------------------- modules

INIT_STATUS = re.compile(r"\binit\.\.\.\s*$", re.I)  # controller comm status while connecting
MODULE_COOLDOWN_S = 5.0  # pause per module address after no_communication/timeout to avoid CAN gateway congestion


# Live 2026-12-08: with the car's bus asleep (ignition still on, port test fine) the module list took 33 s, as
# VCDS waits for the gateway; with the car awake it takes ~1.5 s. Slow list + silent module = quiet bus.
QUIET_BUS_SELECT_S = 20.0
QUIET_BUS_NOTE = ("The module list also took long to appear, so the gateway hardly answered either: the whole bus "
                  "is quiet, not only this module. The port test can still say ignition on. Ask the user to unplug the "
                  "HEX-V2 and plug it in again, then switch the ignition off and on; if that does not help, lock the "
                  "car, wait 2-3 minutes, unlock and switch the ignition on. Then retry.")
BUS_QUIET_BACKOFF_S = 60.0  # live 2026-12-17: retries into a quiet bus cost 33-155 s each and made nothing better
# Live 2026-12-18 (Passat B7 diesel, 34-62 km/h): 03 and 53 answered "No Response" 4 times out of 4 while the car
# moved, with the bus fine (01 answered in 1 s) and both modules read in an Auto-Scan.
STANDSTILL_MODULES = {"03", "53"}
MOVING_NOTE = ("ABS/ESP (03) and the parking brake (53) often refuse a diagnostic session while the car is moving. "
               "If the car is moving, ask the user to stop and try again; an Auto-Scan still lists their faults.")
SELECT_RETRY_S = 10.0  # VCDS shows the module list within ~1.5 s with a car (gateway read), ~0.5 s without


def refuse_while_quiet(sess: Session, **why) -> None:
    """After a quiet-bus answer nothing is tried for a minute: each retry cost 33-370 s and made nothing better."""
    left = sess._bus_quiet_until - time.monotonic()
    if left > 0:
        raise BridgeError("bus_quiet", "the bus did not answer a moment ago; nothing is tried until it has had a pause",
                          retry_after=round(left, 1), committed=False, **why)


def note_bus(sess: Session, quiet: bool) -> None:
    sess._bus_quiet_until = time.monotonic() + BUS_QUIET_BACKOFF_S * config.PACE if quiet else 0.0


@cloud_retry
def open_module(sess: Session, address: str) -> dict:
    a = addr(address)
    now = time.monotonic()
    until = sess._module_cooldowns.get(a, 0.0)
    if now < until:
        raise BridgeError("cooldown",
                          f"module {a} recently failed to respond; wait before retrying",
                          address=a, retry_after=round(until - now, 2))
    refuse_while_quiet(sess, address=a)
    go_main(sess)
    select_at = time.monotonic()
    sess.press("Select", screen="main", fresh=True)
    try:
        sm = _wait_screen(sess, {"select_module"}, SELECT_RETRY_S, "Select Control Module")
    except BridgeError as e:
        act = sess.active()
        if e.code == "timeout" and act and act.screen_id == "message":
            _raise_for_message(sess, act, a)  # live: a second VCDS-Cloud box came up after Select
        if (e.code != "timeout" or act is None or act.screen_id != "main" or not act.enabled
                or not _first_button(act, ["Select"])):
            raise  # a main screen that is disabled or busy is working on the first click: do not queue another
        # Live 2026-12-08: the first Select on a VCDS just started on the user's screen was lost; the main
        # screen stayed as it was. Select only opens the list, so clicking it once more is safe.
        sess.log("select_retry", after_s=SELECT_RETRY_S)
        select_at = time.monotonic()  # the quiet-bus measure is about the click that worked
        sess.press("Select", screen="main", fresh=True)
        sm = _wait_screen(sess, {"select_module"}, 35 - SELECT_RETRY_S, "Select Control Module")
    select_s = time.monotonic() - select_at
    edits = [c for c in sm.controls if c.kind == "edit" and c.visible and c.enabled]
    if len(edits) != 1:
        raise BridgeError("ambiguous_control", f"expected one Direct Entry field, found {len(edits)}",
                          candidates=[{"ref": c.ref, "context": c.context, "text": c.text} for c in edits])
    sess.act("set_text", edits[0].ref, text=a, settle=0, fresh=True)  # opens no window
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
        if e.code in ("no_communication", "vcds_unresponsive") and select_s >= QUIET_BUS_SELECT_S:
            e.details.update(bus_quiet=True, select_s=round(select_s, 1), note=QUIET_BUS_NOTE)
            note_bus(sess, True)
        raise
    sess._module_cooldowns.pop(a, None)
    note_bus(sess, False)
    info = controller_info(res)
    sess.vehicle = {**sess.vehicle, "state": "connected", "last_module": a}
    sess.current_module = {"address": a, **info}
    return {"ok": True, "address": a, "screen": res.summary(), **info}


def _raise_for_message(sess: Session, msg: Screen, a: str) -> None:
    """VCDS answered opening a module with a message: dismiss it and say what it means."""
    text = _message_text(msg)
    if CLOUD_BUSY.search(text):  # cloud_retry tries again; no screenshot for a box that only says "wait"
        _dismiss(sess, msg, fresh=True)
        if _known_unpowered(sess):  # live: on the bench this box came on every module read, never in the car
            raise BridgeError("no_vehicle", f"No answer: {NO_POWER_MSG}", address=a)
        raise BridgeError("adapter_busy", text.strip(), address=a)
    shot = sess.capture(msg.hwnd, name=f"open-{a}-message")
    _dismiss(sess, msg, fresh=True)
    code = link_error_code(text)
    if code == "no_adapter":
        raise BridgeError("no_adapter", text, screenshot=shot["path"])
    if code == "no_communication":
        sess.vehicle = {**sess.vehicle, "last_no_response": a}
        why = link_state(sess)
        if why == "no_vehicle":
            raise BridgeError("no_vehicle", f"{text.strip()} ({NO_POWER_MSG})", address=a, screenshot=shot["path"])
        if why == "no_adapter":
            raise BridgeError("no_adapter", text, address=a, screenshot=shot["path"], **_no_adapter_hint())
        hint = {"note": MOVING_NOTE} if a in STANDSTILL_MODULES else {}
        raise BridgeError("no_communication", text, address=a, screenshot=shot["path"], **hint)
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
    # Tokens: the raw texts only when no field could be read from them (an unknown layout or language).
    return {"controller_fields": fields, **({} if fields else {"controller_texts": texts[:80]}), "functions": buttons}


def close_module(sess: Session) -> dict:
    return go_main(sess)


FF_REFILL_S = 3.0  # most VCDS needs to start rewriting the list with freeze frames after the tick (not timed live)


def _read_faults_on_controller(sess: Session, address: str, freeze_frame: bool = True) -> tuple[str, Path, dict]:
    """From an already-open controller screen, open Fault Codes - 02 and read them."""
    _press_function(sess, "Fault Codes - 02", address)
    fc = _wait_screen(sess, {"fault_codes"}, 30, "Fault Codes screen")
    if freeze_frame:
        ff = next((c for c in fc.controls if c.kind == "checkbox" and "freeze frame" in c.label.lower()), None)
        if ff and ff.checked == 0 and ff.enabled:
            shown = _big_text(fc)
            sess.act("click", ff.ref, settle=0, fresh=True)
            if parse_faults(shown).get("parsed_count"):  # review: do not take the list from before the tick
                try:
                    sess.wait_for(lambda s: (f := s.find("fault_codes")) and _big_text(f) != shown and f,
                                  FF_REFILL_S, what="the freeze frames")
                except BridgeError as e:
                    if e.code != "timeout":
                        raise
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
