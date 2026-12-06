"""Dedicated tests for guided change flows, Security Access chaining, Basic Settings running guard, and audit records."""
import copy
import json
from pathlib import Path

from vcds_bridge.sim import DEFAULT_SCENARIO


def _prep_exec(b, kind, module, params, *, user_confirmed=True):
    p = b.handle("change", {"action": "prepare", "kind": kind, "module": module,
                            "params": params, "expected_effect": "test"})
    assert p["ok"], p
    return b.handle("change", {"action": "execute", "plan_id": p["plan"]["plan_id"],
                               "user_confirmed": user_confirmed})


def test_security_access_then_adaptation_keeps_controller_open(make_bridge):
    b = make_bridge()
    r1 = _prep_exec(b, "security_access", "53", {"code": "25194"})
    assert r1["ok"] and b.vcds.sa_granted.get("53") is True, r1
    opens_after_sa = list(b.vcds.controller_opens)
    # Next change on module 53 must reuse the open controller so Security Access stays active.
    r2 = _prep_exec(b, "adaptation", "53", {"channel": "Service mode", "new_value": "on"})
    assert r2["ok"], r2
    assert b.vcds.controller_opens == opens_after_sa  # did NOT close and reopen module 53


def test_security_access_rejected_code_raises_rejected_and_writes_record(make_bridge):
    b = make_bridge()
    r = _prep_exec(b, "security_access", "53", {"code": "00000"})
    assert not r["ok"] and r["error"] == "rejected", r
    rec = Path(b.session.run_dir) / f"change-{r['plan_id']}.json"
    assert rec.is_file()
    data = json.loads(rec.read_text())
    assert data["error"]["code"] == "rejected"


def test_basic_settings_still_running_blocks_go_main(make_bridge):
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["bs_never_finishes"] = True
    b = make_bridge(scenario=sc)
    r = _prep_exec(b, "basic_settings", "53", {"procedure": "Open for pad change", "observe_seconds": 0})
    assert r["ok"] and r["result"]["still_running"] is True, r
    # Navigating away while Stop is enabled must fail closed with modal_blocked.
    back = b.handle("back", {})
    assert not back["ok"] and back["error"] == "modal_blocked", back


def test_string_user_confirmed_and_disallowed_buttons_are_refused(make_bridge):
    b = make_bridge()
    r = _prep_exec(b, "coding", "53", {"new_coding": "0000173"}, user_confirmed="true")
    assert not r["ok"] and r["error"] == "approval_required", r
    r2 = _prep_exec(b, "adaptation", "53", {"channel": "Service mode", "new_value": "on",
                                            "commit_button": "Clear Codes - 05"})
    assert not r2["ok"] and r2["error"] == "bad_request", r2
