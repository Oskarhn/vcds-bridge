"""Live values and stored settings, read only: Advanced Measuring Values, Measuring Blocks, Adaptation reads.
"""
from __future__ import annotations

from collections import Counter
import re
import time
from pathlib import Path

from . import config
from .config import pause
from .errors import BridgeError
from .parsers import (parse_measure_csv)
from .screens import Screen
from .session import Session
from .nav import (
    _advanced_id_whole,
    _first_button,
    _press_function,
    _quiet_text,
    _raise_for_message,
    _set_field,
    _stable_text,
    _to_controller,
    _wait_screen,
    addr,
)
from .scan import (
    _logs_dirs,
    _new_files,
)

# ---------------------------------------------------------- measuring values

BUSY_WAIT_S = 10.0


def _snapshot_when_answering(sess: Session) -> None:
    """A snapshot in which every VCDS window answered. Live 2026-12-08: VCDS did not answer for 1.5 s during live
    data; its AMV window then read as "busy", and the bridge said AMV was not open and reopened the module (25 s)."""
    sess.snapshot()
    if any(x.screen_id == "busy" for x in sess.screens):
        sess.wait_for(lambda s: not any(x.screen_id == "busy" for x in s.screens) and s, BUSY_WAIT_S,
                      interval=0.2, what="VCDS to answer")


def amv_open(sess: Session, address: str) -> Screen:
    a = addr(address)
    _snapshot_when_answering(sess)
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


CHANNELS_LOAD_S = 10.0  # live 2026-12-18: right after a log the selector was open but its list still empty


def _loaded_channels(sess: Session) -> tuple[str, list[dict], dict]:
    """_read_channels, once VCDS has filled the list: an empty list is VCDS still reading, not a module with none."""
    deadline = time.monotonic() + CHANNELS_LOAD_S * config.PACE
    while True:
        got = _read_channels(sess)
        if got[1] or time.monotonic() >= deadline:
            return got
        sess.snapshot()
        pause(0.5)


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
            try:
                name = names[_match_row(names, channel, "the adaptation channels")]  # never a guess
            except BridgeError as e:
                if e.code != "not_found":
                    raise
                raise BridgeError("not_found", f"no documented adaptation channel named {channel!r}",
                                  channels=names[:60]) from None
            sess.act("select", combo.ref, index=rows.index(name), settle=0, fresh=True)
        values = wait_adaptation_values(sess, uds, number, name=name)
        return {"ok": True, "address": a, "name": name, **values, "source": "control_text",
                "note": "values and Min./Max. Value exactly as VCDS shows them; their meaning comes from the channel name"}
    finally:
        _leave_adaptation(sess)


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


def wait_adaptation_values(sess: Session, uds: bool, number: str | None = None,
                           what: str = "the adaptation channel's values", *, name: str | None = None) -> dict:
    """The values VCDS shows for the picked channel, once filled in and holding still: VCDS fills them in a moment
    after the pick (UDS) or after Read (classic, channel `number`)."""
    last = [None]

    def shown(s: Session):
        v = _adaptation_values(s.find("adaptation"))
        # Only the channel asked for counts: values still showing for another one (a slow refresh, or the user
        # picking another channel meanwhile) must never be read, kept as the original or taken as a read-back.
        if uds:
            ready = bool(v.get("stored_value")) and (name is None or (v.get("channel") or "").strip() == name.strip())
        elif number is not None:
            ok = (v["channel"] or "").strip().isdigit() and int(v["channel"]) == int(number)
            ready = ok and (v.get("message") or v.get("stored_value") or v.get("min")) is not None
        else:
            ok = v["channel"] not in (None, "", "00")
            ready = ok and (v.get("message") or v.get("stored_value") or v.get("min")) is not None
        same, last[0] = ready and v == last[0], v
        return v if same else None
    return sess.wait_for(shown, 20, what=what)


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
    # Review 2026-12-11: "ERROR: Group N Not Available" fills a value box like a reading would.
    groups = [{**g, "available": False} if any(MB_NOT_AVAILABLE.search(f["value"]) for f in g["fields"]) else g
              for g in _mb_read(res, gs)]
    if groups and all(g.get("available") is False for g in groups):
        raise BridgeError("unsupported", f"VCDS says group(s) {', '.join(gs)} are not available on module {a}",
                          address=a)
    return {"ok": True, "address": a, "source": "control_text", "mode_proof": "Switch To Basic Settings",
            "groups": groups}


MB_NOT_AVAILABLE = re.compile(r"not available|nicht verfügbar", re.I)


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
    _snapshot_when_answering(sess)
    ref, chans, _ = _loaded_channels(sess)
    want = set()
    for key in channels:
        k = key.strip().lower()
        hit = next((c for c in chans if c["loc"].lower() == k), None)
        if hit is None:
            named = [c for c in chans if c["name"].lower() == k]
            if len(named) > 1:  # two channels with one name: picking the first would measure the wrong one
                raise BridgeError("ambiguous_control", f"{len(named)} channels are named {key!r}; give the loc",
                                  options=[f"{c['loc']} {c['name']}" for c in named])
            hit = named[0] if named else None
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


def check_log_seconds(seconds: float) -> None:
    if not 0.05 <= float(seconds) <= 600.0:
        raise BridgeError("bad_request", "seconds must be between 0.05 and 600")


def measure_log(sess: Session, seconds: float = 10.0) -> dict:
    """Log the currently selected AMV channels via Log -> Start/Stop; parse the CSV VCDS writes."""
    check_log_seconds(seconds)
    _snapshot_when_answering(sess)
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
    copy, n = sess.run_dir / f.name, 2
    while copy.exists():  # VCDS reuses a log's name when it appends: keep each read of it, not the last one only
        copy, n = sess.run_dir / f"{f.stem}-{n}{f.suffix}", n + 1
    copy.write_text(text, encoding="utf-8")
    parsed = parse_measure_csv(text)
    if not parsed.get("ok", True) and offset:
        # Appended rows without their own header: use the file's header, keep only the new rows.
        before = parse_measure_csv(whole[:offset].decode("cp1252", errors="replace"))
        full = parse_measure_csv(whole.decode("cp1252", errors="replace"))
        n0 = before.get("sample_count", 0)
        parsed = {**full, "samples": full.get("samples", [])[n0:],
                  "sample_count": full.get("sample_count", 0) - n0}
    if not parsed.get("sample_count"):
        # Live 2026-12-08: after a restart AMV opens with no channels, and VCDS logs an empty file. That is not a
        # log of the car; say what to do instead of an ok with nothing in it.
        raise BridgeError("incomplete_data", f"VCDS wrote a log without values ({seconds:g} s)",
                          raw_file=str(copy), next_step="Usually no channels were selected: pick them with "
                                                        "action=select (or pass channels=) and log again; a log "
                                                        "shorter than about a second can also come back empty.")
    return {"source": "log_csv", "export_file": str(f), "raw_file": str(copy), "file_offset": offset, **parsed,
            "samples": parsed.get("samples", [])[:50], "samples_truncated": parsed.get("sample_count", 0) > 50}


def amv_snapshot(sess: Session) -> dict:
    """Read the values currently shown on the AMV screen (control text, no OCR)."""
    _snapshot_when_answering(sess)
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
