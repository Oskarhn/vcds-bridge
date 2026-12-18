"""Clearing fault codes and change plans (coding, adaptation, Basic Settings, Output Tests). Nothing here commits
without the user's consent (asked in chat, or full access), and every commit is read back where VCDS allows.
"""
from __future__ import annotations

import hashlib
import json
import re
import time

from . import cars, config
from .approval import CHANGE_KINDS, ApprovalBook, ChangePlan
from .config import pause
from .errors import BridgeError
from .parsers import VERY_LOW_BATTERY_V, redact_vin
from .unsettled import _mark_open, _module_settled, _safe_params
from .screens import Screen, link_error_code, norm
from .session import Session
from .nav import (
    BACK_BUTTONS,
    _dismiss,
    _field_hint_text,
    _first_button,
    _message_text,
    _press_function,
    _raise_for_message,
    _read_faults_on_controller,
    _screen_text,
    _set_field,
    _to_controller,
    _wait_screen,
    addr,
    controller_info,
    go_main,
    open_module,
    port_test,
)
from .measure import (
    _match_row,
    _is_uds_adaptation,
    wait_adaptation_values,
    _leave_adaptation,
    _read_all_rows,
)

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
    # Audit 2026-12-18: the same two gates a module write has. Both refuse before anything is opened or pressed.
    _module_settled(a, (sess.vehicle or {}).get("vin_hash"))  # the codes are the evidence of a half-done change
    vb = sess.battery()
    if vb is not None and vb < VERY_LOW_BATTERY_V:
        raise BridgeError("battery_low", f"the battery read {vb:.1f} V; clearing now can leave the module "
                          "half-done, so nothing was sent", vbat_v=vb, committed=False)
    _to_controller(sess, a)
    _, _, before = _read_faults_on_controller(sess, a)
    fc_hwnd = sess.find("fault_codes").hwnd
    sess.press("Clear Codes - 05", screen="fault_codes", approved=True, settle=0, fresh=True)
    # Review 2026-12-11: VCDS always asks first. Wait for that question, so a slow one is answered, not missed.
    try:
        sess.wait_for(lambda s: (x := s.active()) and x.hwnd != fc_hwnd and x.modal_over and x, 10,
                      what="VCDS's clear-codes question", check_current=True)
    except BridgeError as e:
        if e.code != "timeout":
            raise
        act = sess.snapshot().active()
        raise BridgeError("unknown_outcome", "Clear Codes was pressed, but VCDS asked nothing within 10 s; nothing "
                          "was confirmed: read the codes again", committed=False,
                          dialog=act.summary() if act else None) from None
    confirmed: list[str] = []  # the answers given; once Yes is pressed the module may have cleared its codes
    try:
        for _ in range(4):  # "Are you sure?" -> Yes, then result -> OK
            act = sess.active()
            if act and _is_clear_dialog(act, fc_hwnd):
                b = _first_button(act, ["Yes", "OK"])
                if b:
                    text = _message_text(act).strip()
                    if confirmed and link_error_code(text):  # "could not be cleared! No Response ..."
                        raise BridgeError("unknown_outcome", f"after the clear was confirmed, VCDS said: {text}",
                                          committed=True, dialogs=confirmed + [text])
                    if confirmed and REJECT_RE.search(text):  # "Fault codes could not be cleared!"
                        raise BridgeError("rejected", f"VCDS did not clear the codes: {text}", dialogs=confirmed + [text])
                    confirmed.append(text)  # before the click: VCDS may go away while it acts on it
                    sess.act("click", b.ref, approved=True, settle=1.5, fresh=True)
                    continue
            elif act and act.modal_over and act.hwnd != fc_hwnd:  # Fault Codes itself is owned by the controller
                text = _message_text(act).strip()
                if confirmed:
                    raise BridgeError("unknown_outcome", f"after the clear was confirmed, VCDS said: {text}",
                                      committed=True, dialogs=confirmed + [text])
                raise BridgeError(link_error_code(text) or "modal_blocked",
                                  f"unexpected dialog while clearing codes; nothing was confirmed: {text}",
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
    except Exception as e:
        # A refusal before the click (battery, read-only, approval) sent nothing: it is not an unknown outcome.
        refused = isinstance(e, BridgeError) and e.code in ("battery_low", "read_only", "approval_required",
                                                             "unsupported", "rejected")
        if not confirmed or refused or (isinstance(e, BridgeError) and e.code == "unknown_outcome"):
            raise
        # Live risk: the cable or VCDS can go between Yes and the read-back. The codes may be gone: never say
        # that nothing happened.
        code, msg = (e.code, e.message) if isinstance(e, BridgeError) else ("internal_error", f"{type(e).__name__}: {e}")
        raise BridgeError("unknown_outcome", f"the clear was confirmed, then a step failed ({code}: {msg}); "
                          "the codes may or may not be cleared: read them again", committed=True,
                          original_error=code, dialogs=confirmed) from None
    if not confirmed:
        raise BridgeError("unknown_outcome", "VCDS asked nothing the bridge could answer, so nothing was confirmed: "
                          "read the codes again", committed=False)
    out = {"ok": True, "address": a, "before": before["parsed_count"], "after": after["parsed_count"],
           "remaining": after["faults"], "after_complete": after["complete"],
           "after_declared": after["declared_count"], "note": "codes that return immediately are still active faults"}
    if after["complete"] is not True:  # 0 parsed is not 0 stored unless VCDS said so
        out["warning"] = ("the list after clearing was not read in full; read the codes again before telling the "
                          "user they are gone")
    return out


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


# Ross-Tech: some adaptation channels reset or relearn several values at once. Only the picked channel's value is
# kept for undoing, so the user must hear that before saying yes.
WIDE_EFFECT_RE = re.compile(r"reset|\ball\b|zur.cksetz|\balle\b|initiali[sz]|teach|anlern|relearn|delete|l.sch|clear|"
                            r"r.initiali|effacer|restablec|borrar", re.I)
WIDE_EFFECT_NOTE = ("This channel's name says it may reset or relearn several values at once; only this channel's "
                    "own value is kept for undoing, so the others cannot be put back by the bridge.")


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
    if kind == "security_access":  # a code sent as a number is still a code: text, so masking finds it on disk
        params = {**params, "code": str(params["code"]).strip()}
    if kind == "adaptation" and WIDE_EFFECT_RE.search(str(params.get("channel", ""))):
        preconditions = [*preconditions, WIDE_EFFECT_NOTE]  # shown to the user with the plan, and in its digest
    return ChangePlan(kind=kind, module=a, vcds_function=CHANGE_KINDS[kind],
                      params=params, expected_effect=expected_effect, preconditions=sorted(set(preconditions)),
                      vehicle=vehicle_identity(sess, a))


def prepare_plan(sess: Session, kind: str, module: str | None, params: dict, expected_effect: str,
                 preconditions: list[str]) -> ChangePlan:
    """A plan carries the module's part number, so execute can check it is still the same module. When that
    module is not open, it is opened (a read) to learn it."""
    plan = build_plan(sess, kind, module, params, expected_effect, preconditions)  # bad requests open nothing
    # A write needs a recent battery reading. Port Test runs from the main screen, so it is taken on the way in,
    # before the module (and any Security Access, which is planned the same way) is opened for this change.
    # Security Access too: once logged in, a reading would close the module, so it is taken before the login.
    needs_battery = plan.kind in (*WRITES_TO_MODULE, "security_access") and sess.battery() is None
    if needs_battery and plan.module in getattr(sess, "logged_in", {}) and _module_open(sess, plan.module):
        raise BridgeError("battery_unknown", "no battery reading in the last hour, and taking one now would close "
                          f"module {plan.module} and its Security Access login; nothing was opened or sent")
    if needs_battery or not _module_open(sess, plan.module):
        sess.raise_if_read_only()
        if needs_battery:
            try:
                port_test(sess)
            except BridgeError:
                if plan.kind != "security_access":  # a login needs no reading itself; a write is checked later
                    raise
        open_module(sess, plan.module)
        plan = build_plan(sess, kind, module, params, expected_effect, preconditions)
    return plan


def _module_open(sess: Session, module: str) -> bool:
    """Its controller screen is on show now. current_module alone is what was read last, which may be from
    before a Back, another module or another car."""
    sess.snapshot()
    return sess.find("controller") is not None and (sess.current_module or {}).get("address") == module


def execute_plan(sess: Session, book: ApprovalBook, plan: ChangePlan, consent: bool) -> dict:
    sess.raise_if_read_only()
    current = build_plan(sess, plan.kind, plan.module, plan.params, plan.expected_effect, plan.preconditions)
    current.plan_id = plan.plan_id
    if not _module_open(sess, plan.module):
        # The module is not open now, so its part number cannot be read here; it is checked once it is open
        # (_recheck_identity), together with the VIN.
        current.vehicle = {**current.vehicle, "part_no": (plan.vehicle or {}).get("part_no")}
    book.check(plan, current)
    if not consent:
        raise BridgeError("approval_required", "ask the user in chat before running this change",
                          plan_id=plan.plan_id, summary=plan.describe())
    _battery_ok_for(sess, plan)
    _module_settled(plan.module, (plan.vehicle or {}).get("vin_hash"))
    if plan.kind == "security_access" and str(plan.params.get("code", "")).strip():
        sess.secrets.add(str(plan.params["code"]).strip())
    # Write-ahead: the intent is on disk (flushed) before anything reaches the car, so a crash, a lost power or a
    # full disk later still leaves a record that this change may have happened. No record, no change.
    marker = _mark_open(sess, plan)
    if err := sess.journal({"stage": "intent", "plan": {**plan.public(), "params": _safe_params(plan)}}):
        marker.unlink(missing_ok=True)
        raise BridgeError("journal_failed", f"{err}; nothing was sent to the car", committed=False,
                          plan_id=plan.plan_id)
    plan.state = "approved"
    before, result, err_info, journal_error, failure = {}, None, None, None, None
    try:
        result = _run_change(sess, plan, before)
        plan.state = "executed"
        if plan.kind == "security_access":  # prepare must not close this module behind the user's back
            sess.logged_in = {**getattr(sess, "logged_in", {}), plan.module: time.time()}
    except BridgeError as e:
        plan.state = "failed"
        e.details["plan_id"] = plan.plan_id
        e.details["before"] = before
        err_info, failure = {"code": e.code, "message": e.message}, e
        raise
    except Exception as e:
        plan.state = "failed"
        err_info = {"code": "internal_error", "message": f"{type(e).__name__}: {e}"}
        raise
    finally:
        rec = {"plan": plan.public(), "before": before, "result": result}
        if err_info:
            rec["error"] = err_info
        journal_error = sess.journal({"stage": plan.state, "plan_id": plan.plan_id, "outcome": change_outcome(result),
                                      "error": err_info, "before": before, "result": result})
        settled = _settled(plan, None, failure) if failure is not None else (
            err_info is None and _settled(plan, result, None))
        if settled and not journal_error:  # the outcome is on record and the car's state is known
            try:
                marker.unlink(missing_ok=True)
            except OSError as e:  # a marker left over is only reported once more; never hide the outcome for it
                sess.log("open_change_unmark_failed", plan_id=plan.plan_id, error=str(e))
        try:  # a record that cannot be written must not hide what happened to the car
            (sess.run_dir / f"change-{plan.plan_id}.json").write_text(
                json.dumps(sess.scrub(rec), indent=2, default=str), encoding="utf-8")
        except OSError as e:
            sess.log("change_record_failed", plan_id=plan.plan_id, error=str(e))
    out = {"ok": True, "plan_id": plan.plan_id, "state": plan.state, "outcome": change_outcome(result),
           "before": before, "result": result}
    if (sess.run_dir / f"change-{plan.plan_id}.json").is_file():
        out["record_file"] = str(sess.run_dir / f"change-{plan.plan_id}.json")
    if journal_error:
        out["journal_error"] = journal_error
    if marker.is_file():
        out["unsettled"] = ("not read back: the change stays listed, and this module takes no other change, until "
                            "you read it and call vcds_change(action='resolve', plan_id=...)")
    if out["outcome"] == "unverified" and plan.kind != "output_test":  # a test's own note says what to do
        out["note"] = ("VCDS took the change, but the bridge could not read it back. Read the value yourself "
                       "before telling the user it worked.")
    return out


def _recheck_identity(sess: Session, plan: ChangePlan, live_fields: dict) -> None:
    """After the walk to the module, the car and the module must still be the ones the user said yes to. VCDS can
    show a VIN or a part number on the way that the plan did not have, or another one: the plan is then no longer
    what was approved, and a new one is needed."""
    planned = plan.vehicle or {}
    now = {"vin_hash": vehicle_identity(sess)["vin_hash"],
           "part_no": live_fields.get("VAG Number") or live_fields.get("Part No")}
    same = lambda a, b: (str(a or "").strip().lower() or None) == (str(b or "").strip().lower() or None)  # noqa: E731
    changed = {k: {"planned": planned.get(k), "now": now[k]} for k in now if not same(planned.get(k), now[k])}
    if not changed and not now["vin_hash"] and not now["part_no"]:
        raise BridgeError("identity_unknown", "VCDS shows neither the VIN nor the module's part number, so "
                          "nothing ties this change to the car the user said yes to; nothing was sent")
    if changed:
        first_vin = "vin_hash" in changed and not planned.get("vin_hash")
        raise BridgeError("approval_invalidated", "the car or the module is not the one in the plan; prepare a new "
                          "plan", changed=changed, **({"next_step": (
                              "VCDS showed the VIN only on the way to the module (it shows it from the second "
                              "time its module list opens). Prepare the plan again: it now carries the VIN. Show "
                              "the user the new plan.")} if first_vin else {}))


WRITES_TO_MODULE = ("coding", "adaptation", "basic_settings")


def _battery_ok_for(sess: Session, plan: ChangePlan) -> None:
    """A module written while the battery sags can be left half-written. A write to a module needs a recent
    battery reading of this car (prepare takes one when it has to open the module anyway), at a level where
    live modules still answered. Session.guard holds every other write press to the same level."""
    if plan.kind not in WRITES_TO_MODULE:
        return
    vb = sess.battery()
    if vb is None:
        raise BridgeError("battery_unknown", "no battery reading of this car in the last hour, so nothing was sent",
                          plan_id=plan.plan_id)
    if vb < VERY_LOW_BATTERY_V:
        raise BridgeError("battery_low", f"the battery read {vb:.1f} V; a write now can leave the module "
                          "half-written, so nothing was sent", vbat_v=vb, plan_id=plan.plan_id)


def _settled(plan: ChangePlan, result: dict | None, err: BridgeError | None) -> bool:
    """The car's state after the change is known: read back as asked, refused, or nothing was sent. A coding or
    adaptation that could not be read back, a read-back that differed, or a lost answer stays unsettled."""
    if err is not None:
        return err.code == "rejected" or err.details.get("committed") is False
    if result is None:  # cut off (a killed process, Ctrl+C): nothing says how it ended
        return False
    if plan.kind in ("coding", "adaptation"):
        return change_outcome(result) == "verified"
    if plan.kind == "output_test":  # a test VCDS does not show stopped may still be driving the part
        return result.get("test_state") == "stopped"
    if plan.kind == "basic_settings":  # only VCDS's own words say it ended (a closed screen or a timeout does not)
        return not result.get("still_running") and bool(BS_DONE_RE.search(result.get("status_text") or ""))
    return True  # Security Access: its result says how it ended


def _keep_original(sess: Session, plan: ChangePlan, before: dict) -> None:
    """The value the car had, on disk in two places before anything is sent: the session's change journal and
    the car's folder in the car book, which outlives the runs folder. Either failing stops the change."""
    entry = {"stage": "original", "plan_id": plan.plan_id, "kind": plan.kind, "module": plan.module,
             "params": _safe_params(plan), "before": {k: v for k, v in before.items() if k != "original_id"}}
    code, err = "journal_failed", None
    if not _original_value(plan, before):  # a record of nothing is no way back
        code, err = "original_unknown", "VCDS showed no value for it before the change, so there is no way back"
    if err is None:
        err = sess.journal(entry)
    if err is None:
        try:
            before["original_id"] = cars.record_original(sess.cfg, sess.vehicle or {}, entry)
        except Exception as e:  # noqa: BLE001 - any failure here means no record, so no change
            err = f"the car book could not keep the original value: {getattr(e, 'strerror', None) or e}"
    if err:
        try:  # the new value is typed in but not sent: leave the screen, so no later press can send it
            go_main(sess, fresh=True)
        except BridgeError:
            pass
        raise BridgeError(code, f"{err}; nothing was sent to the car", committed=False)


def _original_value(plan: ChangePlan, before: dict) -> str | None:
    """The value a change would be undone with, as VCDS showed it before: the coding in the controller fields
    or the Coding screen, the channel's stored value. Long Coding keeps it in the Coding screen's edits."""
    if plan.kind == "coding":
        fields = (before.get("controller") or {}).get("controller_fields") or {}
        shown = fields.get("Soft. Coding") or fields.get("Coding")
        if shown and shown.strip().lower() != "long coding":
            return shown.strip()
        return next((t.strip() for t in before.get("coding_screen_text") or [] if t and t.strip()), None)
    v = before.get("stored_value")
    return str(v).strip() or None if v is not None else None


def change_outcome(result: dict | None) -> str:
    """verified: read back and equal. unverified: sent and not refused, but nothing read back proves it.
    (A refusal raises `rejected`, a read-back that differs `incomplete_data`, a lost answer `unknown_outcome`.)"""
    r = result or {}
    return "verified" if r.get("verified") is True or r.get("read_back_matches") is True else "unverified"






def same_value(shown: str, wanted: str) -> bool:
    """VCDS may show a written 4 as "4.0" or "4 km": equal as text, or as the leading number."""
    if norm(shown).lower() == norm(wanted).lower():
        return True
    if any(re.fullmatch(r"\s*-?\d{1,3}[.,]\d{3}\s*[A-Za-z%°/]*\s*", x) for x in (shown, wanted)):
        return False  # "1,000" is 1 in one locale and a thousand in another: only identical text counts
    # Review: only a number with at most a unit word after it; "12 34", "2024-01-05" or "10:30" never match "12".
    a, b = (re.fullmatch(r"\s*(-?\d+(?:[.,]\d+)?)\s*([A-Za-z%°/]*)\s*", x) for x in (shown, wanted))
    return bool(a and b and float(a[1].replace(",", ".")) == float(b[1].replace(",", "."))
                and b[2].lower() in ("", a[2].lower()))


def _uds_read_back(sess: Session, module: str, channel: str, new_val: str, result: dict) -> None:
    """A fresh read, not what the screen kept: Adaptation is closed and opened again (the controller, and any
    Security Access, stays open), and the channel is picked anew, so VCDS asks the module for its value."""
    try:
        _leave_adaptation(sess)
        _press_function(sess, "Adaptation - 10", module, settle=1.0)
        _wait_screen(sess, {"adaptation"}, 20, "Adaptation screen")
        _select_item(sess, "adaptation", channel)
        rb = wait_adaptation_values(sess, True, what="adaptation read-back", name=channel)
    except BridgeError as e:
        if link_error_code(e.message):
            raise BridgeError("unknown_outcome", f"the adaptation was sent, but the module did not answer the "
                              f"read-back ({e.message[:80]}): read it again", committed=True,
                              state_change="permanent") from None
        result["read_back_error"] = f"{e.code}: {e.message}"
        return
    result["read_back"] = rb.get("stored_value")
    result["read_back_matches"] = same_value(str(rb.get("stored_value") or ""), new_val)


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
IDLE_WORDS = {"not running", "läuft nicht"}  # a procedure that has not started yet looks the same as one that has ended
IDLE_GRACE_S = 3.0
COMMIT_ALLOWED = {"save", "do it!", "speichern", "übernehmen", "sauver", "enregistrer", "guardar", "zapisz"}
START_ALLOWED = {"go!", "start", "on/off/next", "ein/aus/weiter", "démarrer", "iniciar"}
REJECT_RE = re.compile(
    r"\b(rejected|not accepted|out of range|invalid|failed|refused|not supported|error|incorrect|wrong|denied|"
    r"could not|cannot|can't|unable|conditions not|time delay|locked|"
    r"abgelehnt|nicht akzeptiert|ungültig|fehlgeschlagen|nicht unterstützt|fehler|falsch|verweigert|gesperrt|"
    r"nicht möglich|wartezeit|"
    r"rejeté|refusé|invalide|erreur|rechazado|inválido|odrzucony|błąd)\b", re.I)
SAVE_CONFIRM_RE = re.compile(r"save value:.*to channel:.*are you sure\?", re.I | re.S)


def _run_change(sess: Session, plan: ChangePlan, before: dict) -> dict:
    committed = [False]
    try:
        return _run_change_inner(sess, plan, before, committed)
    except BridgeError as e:
        if committed[0] == "tested" and e.code not in ("unknown_outcome",):
            raise BridgeError("unknown_outcome",
                              f"the new value was tried with Test, then a step failed ({e.code}: {e.message}); it "
                              "was not saved, but the module may use it until it is closed",
                              committed=False, state_change="temporary", original_error=e.code) from None
        if committed[0] and e.code not in ("rejected", "unknown_outcome", "incomplete_data"):
            keep = {k: e.details[k] for k in ("note",) if k in e.details}  # e.g. an actuator that may still run
            raise BridgeError("unknown_outcome",
                              f"commit was already sent, but a post-commit step failed ({e.code}: {e.message})",
                              committed=True, state_change=e.details.get("state_change", "permanent"),
                              original_error=e.code, **keep) from None
        raise
    except Exception as e:
        if committed[0] == "tested":
            raise BridgeError("unknown_outcome",
                              f"the new value was tried with Test, then a step crashed ({type(e).__name__}: {e}); "
                              "it was not saved, but the module may use it until it is closed",
                              committed=False, state_change="temporary") from None
        if committed[0]:
            raise BridgeError("unknown_outcome",
                              f"commit was already sent, but a post-commit step crashed ({type(e).__name__}: {e})",
                              committed=True, state_change="permanent") from None
        raise


def _run_change_inner(sess: Session, plan: ChangePlan, before: dict, committed: list[bool]) -> dict:
    p = plan.params
    # Stay on the open controller if it is already plan.module (preserves an active Security Access - 16 session).
    _to_controller(sess, plan.module)
    ctl = sess.find("controller")
    live_fields = controller_info(ctl)["controller_fields"] if ctl else {}
    _recheck_identity(sess, plan, live_fields)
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
        _keep_original(sess, plan, before)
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
        elif scr.screen_id == "long_coding":
            result["read_back_error"] = "Long Coding is not shown in the controller fields; open Coding to read it"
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
                before["channel"] = num
                numbered = True
            else:
                before["channel"] = _select_item(sess, "adaptation", ch)
            # Review 2026-12-11: VCDS fills the values in after the pick; read them only then, so the value the
            # agent keeps for reverting is the stored one, not "Please select a channel".
            before["stored_value"] = wait_adaptation_values(
                sess, uds, before["channel"] if numbered else None, name=before["channel"] if uds else None
            ).get("stored_value")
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
            _keep_original(sess, plan, before)
            if uds:
                committed[0] = True
                sess.press(commit_btn, screen="adaptation", approved=True, settle=2.0, fresh=True)
            else:
                # Classic 26.9.0 Adaptation uses Test then Save (Ross-Tech manual).
                committed[0] = "tested"  # Test makes the module use the new value now, until it is saved or closed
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
                    rb = wait_adaptation_values(sess, False, before["channel"], "adaptation read-back")
                    result["read_back"] = rb.get("stored_value")
                    if rb.get("stored_value") is None:
                        shown = sess.find("adaptation")
                        said = " ".join(c.text for c in shown.controls if c.kind == "static") if shown else ""
                        if link_error_code(said) or "error" in said.lower():  # odd-user U09: module gone after Save
                            raise BridgeError("unknown_outcome", "the adaptation was saved, but the module did not "
                                              f"answer the read-back ({said.strip()[:80]}): read it again",
                                              committed=True, state_change="permanent")
                    result["read_back_matches"] = same_value(str(rb.get("stored_value") or ""), new_val)
                except BridgeError as e:
                    if e.code == "unknown_outcome":
                        raise
                    result["read_back_error"] = f"{e.code}: {e.message}"
            elif adapt and uds:
                _uds_read_back(sess, plan.module, before["channel"], new_val, result)
            if result.get("read_back_matches") is False:  # as for coding: a change that did not hold is an error
                raise BridgeError("incomplete_data",
                                  f"adaptation read-back mismatch: expected {new_val!r}, got {result['read_back']!r}",
                                  read_back=result["read_back"], verified=False, committed=True)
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
        started = time.monotonic()
        deadline = started + observe * config.PACE
        status_text, still_running, seen_running = "", False, False
        while True:
            sess.snapshot()
            bs = sess.find("basic_settings")
            if bs is None:
                break
            status_text = _screen_text(sess, bs)
            _raise_if_link_lost(sess, status_text)
            stop_btn = _first_button(bs, ["Stop"])
            still_running = bool(stop_btn and stop_btn.enabled)
            seen_running = seen_running or still_running
            done = BS_DONE_RE.search(status_text) if status_text else None
            if done and done.group(0).lower() in IDLE_WORDS and not (seen_running or time.monotonic() - started >= IDLE_GRACE_S * config.PACE):
                done = None  # "Not Running" is also what VCDS shows just before the procedure starts
            if done and not still_running:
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
        try:  # the test may have stopped because the module is gone; say so, not "ended"
            _raise_if_link_lost(sess)
        except BridgeError as e:
            e.details.update(state_change="actuator_may_run", note=(
                "The link to the module was lost while the output test ran, so the bridge could not stop it. "
                "Tell the user to check the part now (and switch the ignition off if it still moves)."))
            raise
        ot = sess.find("output_tests")
        stop = _first_button(ot, ["Stop"]) if ot else None
        seen_running = bool(stop and stop.enabled)  # live 26.9.0: Start turns into an enabled Stop while it runs
        if seen_running:
            sess.act("click", stop.ref, approved=True, fresh=True)
        # Ross-Tech: leaving the Output Tests screen does not end a running test. Only a screen that shows it
        # stopped counts; otherwise stay here, so the user (or the agent) can still press Stop.
        try:
            ot = sess.wait_for(lambda s: (x := s.find("output_tests")) and _output_test_state(x) == "stopped" and x,
                               5, interval=0.3, what="the Output Test to stop", check_current=True)
        except BridgeError:
            ot = sess.find("output_tests")
        state = _output_test_state(ot)
        result = {"test_state": state, "screen_text": [c.text for c in ot.controls if c.text][:60] if ot else None,
                  # An output test leaves no value to read back; what can be proven is that VCDS shows it
                  # stopped (live 2026-12-08: a stopped test came back "unverified", telling the agent to read
                  # a value that does not exist).
                  "verified": state == "stopped" and seen_running}
        if state == "stopped":
            if not seen_running:
                result["note"] = ("VCDS showed no running test when the bridge came to stop it: it ended early (the "
                                  "user may have pressed Stop, or the test has a fixed length) or never started. "
                                  "Ask the user whether the part moved.")
            go_main(sess, fresh=True)
        elif state == "screen_gone":
            go_main(sess, fresh=True)
            result["note"] = ("The Output Tests window closed before VCDS showed the test as stopped, so the bridge "
                              "cannot tell whether it is still running. If the part is still active, turn the "
                              "ignition off.")
        else:
            result["note"] = ("VCDS does not show the test as stopped, and leaving the screen would not stop it. "
                              "Press Stop on the Output Tests screen, or turn the ignition off.")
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


TEST_STOPPED_RE = re.compile(r"\b(stopped|ended|finished|beendet|gestoppt|arrêté|terminé|detenido|zatrzymany)\b", re.I)


def _raise_if_link_lost(sess: Session, status_text: str = "") -> None:
    """VCDS says the interface or the module is gone (a dialog on top, or a procedure's status line): close the
    dialog and raise no_adapter / no_communication. After a commit, _run_change turns it into unknown_outcome."""
    act = sess.active()
    said = _message_text(act).strip() if act and act.screen_id == "message" else ""
    code = link_error_code(said) or link_error_code(status_text)
    if not code:
        return
    if said:
        _dismiss(sess, act, fresh=True)
    raise BridgeError(code, said or status_text.strip())


def _output_test_state(ot: Screen | None) -> str:
    """stopped: Start can be pressed again and no Stop is active. running: Stop is active.
    screen_gone: the Output Tests window closed, so VCDS no longer shows the test's state."""
    if ot is None:
        return "screen_gone"
    stop, start = _first_button(ot, ["Stop"]), _first_button(ot, sorted(START_ALLOWED))
    stop_on, start_on = bool(stop and stop.enabled and stop.visible), bool(start and start.enabled)
    if start_on and not stop_on:
        return "stopped"
    if start_on and TEST_STOPPED_RE.search(" ".join(c.text for c in ot.controls if c.kind == "static")):
        return "stopped"  # both buttons always on: only VCDS's own words say it stopped
    return "running"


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
