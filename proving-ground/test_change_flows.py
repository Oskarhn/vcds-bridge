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


def _adapt(b, value="on"):
    prep = b.handle("change", {"action": "prepare", "kind": "adaptation", "module": "53",
                               "params": {"channel": "1", "new_value": value}, "expected_effect": "test"})
    return b.handle("change", {"action": "execute", "plan_id": prep["plan"]["plan_id"], "user_confirmed": True})


def test_an_adaptation_read_back_equal_is_verified(make_bridge):
    r = _adapt(make_bridge())
    assert r["ok"] and r["outcome"] == "verified" and r["result"]["read_back_matches"] is True


def test_an_adaptation_that_did_not_hold_is_an_error_not_ok(make_bridge):
    # The module said "saved" and kept the old value: before, this came back ok with read_back_matches false.
    b = make_bridge()
    b.vcds.sc["adaptation_ignores_save"] = True
    r = _adapt(b)
    assert not r["ok"] and r["error"] == "incomplete_data" and r["verified"] is False and r["committed"] is True


def test_a_change_with_nothing_read_back_says_unverified():
    from vcds_bridge.flows import change_outcome
    assert change_outcome({"read_back_error": "timeout: x"}) == "unverified"
    assert change_outcome({}) == "unverified" and change_outcome({"verified": True}) == "verified"


def _code(b, value="0000173"):
    prep = b.handle("change", {"action": "prepare", "kind": "coding", "module": "53",
                               "params": {"new_coding": value}, "expected_effect": "test"})
    return b.handle("change", {"action": "execute", "plan_id": prep["plan"]["plan_id"], "user_confirmed": True})


def test_coding_read_back_equal_is_verified(make_bridge):
    r = _code(make_bridge())
    assert r["ok"] and r["outcome"] == "verified"


def test_coding_that_did_not_hold_is_an_error_not_ok(make_bridge):
    b = make_bridge()
    b.vcds.sc["coding_ignores_save"] = True
    r = _code(b)
    assert not r["ok"] and r["error"] == "incomplete_data" and r["verified"] is False and r["committed"] is True


def test_the_change_is_journaled_before_it_reaches_the_car(make_bridge):
    import json
    b = make_bridge()
    seen = []

    class Watch(list):
        def append(self, x):  # the moment VCDS commits: what is on disk already?
            seen.append((b.session.run_dir / "changes.jsonl").read_text(encoding="utf-8"))
            super().append(x)
    b.vcds.commits = Watch()
    r = _code(b)
    # Review 2026-12-11: the intent, the original value and the press itself are all on disk before VCDS commits.
    assert r["ok"] and all(f'"stage": "{st}"' in seen[0] for st in ("intent", "original", "press"))
    lines = [json.loads(x) for x in (b.session.run_dir / "changes.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [x["stage"] for x in lines] == ["intent", "original", "press", "executed"]
    assert lines[1]["before"]["coding_screen_text"] and lines[-1]["outcome"] == "verified"
    assert r["before"]["original_id"].startswith("book:")
    kept = b.handle("artifact", {"path": r["before"]["original_id"]})  # the car book keeps it, by id
    assert '"stage": "original"' in kept["lines"][0]


def _output_test(b):
    prep = b.handle("change", {"action": "prepare", "kind": "output_test", "module": "53",
                               "params": {"test": "Parking brake motor left", "run_seconds": 0}, "expected_effect": "t"})
    return b.handle("change", {"action": "execute", "plan_id": prep["plan"]["plan_id"], "user_confirmed": True})


def test_an_output_test_is_stopped_only_when_vcds_shows_it(make_bridge):
    b = make_bridge()
    r = _output_test(b)
    assert r["ok"] and r["result"]["test_state"] == "stopped" and b.session.active().screen_id == "main"
    assert r["outcome"] == "verified"  # VCDS shows it stopped; there is no value to read back


def test_an_output_test_never_seen_running_is_not_called_verified(make_bridge):
    # Review 2026-12-10: a test VCDS refused, or one the user stopped first, also shows Start enabled again.
    b = make_bridge()
    b.vcds.sc["output_test_ends_at_once"] = True
    r = _output_test(b)
    assert r["ok"] and r["result"]["test_state"] == "stopped" and r["outcome"] == "unverified", r
    assert "Ask the user whether the part moved" in r["result"]["note"]


def test_an_output_test_that_keeps_running_is_left_on_screen_with_a_warning(make_bridge):
    # Ross-Tech: going back does not end a running Output Test. The bridge stays so Stop can still be pressed.
    b = make_bridge()
    b.vcds.sc["output_test_sticks"] = True
    r = _output_test(b)
    assert r["ok"] and r["result"]["test_state"] == "running" and "ignition off" in r["result"]["note"]
    assert r["outcome"] == "unverified" and "note" not in r  # no "read the value back": there is none
    assert b.session.active().screen_id == "output_tests"


def test_a_failure_after_adaptation_test_says_the_change_is_temporary(make_bridge, monkeypatch):
    # Classic Adaptation: Test makes the module use the new value at once, before Save makes it stay.
    from vcds_bridge.errors import BridgeError
    b = make_bridge()
    orig_press = b.session.press

    def press(text, *a, **k):
        r = orig_press(text, *a, **k)
        if text == "Test" and k.get("screen") == "adaptation":  # not the Port Test's Test
            raise BridgeError("timeout", "VCDS stopped answering after Test")
        return r
    monkeypatch.setattr(b.session, "press", press)
    r = _adapt(b)
    assert r["error"] == "unknown_outcome" and r["state_change"] == "temporary" and r["committed"] is False
    assert b.vcds.commits == []  # nothing was saved


def test_basic_settings_waits_through_a_not_running_status_that_shows_before_the_procedure_starts(make_bridge, monkeypatch):
    # Audit F17: "Not Running" is also the idle text before Go! took effect; accepting it ended the watch at once.
    import time
    from vcds_bridge import config
    monkeypatch.setattr(config, "PACE", 1.0)  # the suite runs at pace 0, where every wait is skipped
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["bs_idle_only"] = True
    b = make_bridge(scenario=sc)
    t = time.monotonic()
    r = _prep_exec(b, "basic_settings", "53", {"procedure": "Open for pad change", "observe_seconds": 1})
    assert r["ok"], r
    assert time.monotonic() - t >= 1.0, "it stopped watching at the first idle status"
