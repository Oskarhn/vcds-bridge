"""Consent for writes: ask in chat by default, or full access after one yes on the desktop (simulated VCDS)."""
import pytest

from vcds_bridge.approval import ApprovalBook, GuiApprover, ScriptedApprover
from vcds_bridge.errors import BridgeError

CASES = {
    "coding": ({"new_coding": "0000173"}, {"op": "coding", "address": "53", "value": "0000173"}),
    "adaptation": ({"channel": "Service mode", "new_value": "on"},
                   {"op": "adaptation", "address": "53", "channel": "Service mode", "value": "on"}),
    "basic_settings": ({"procedure": "Open for pad change", "observe_seconds": 1},
                       {"op": "basic_settings", "address": "53", "procedure": "Open for pad change"}),
    "output_test": ({"test": "Parking brake motor left", "run_seconds": 0},
                    {"op": "output_test", "address": "53", "test": "Parking brake motor left"}),
}


def prepare(b, kind, params):
    r = b.handle("change", {"action": "prepare", "kind": kind, "module": "53", "params": params,
                            "expected_effect": "test", "preconditions": ["ignition on", "engine off"]})
    assert r["ok"], r
    return r["plan"]


def execute(b, plan, **kw):
    return b.handle("change", {"action": "execute", "plan_id": plan["plan_id"], **kw})


@pytest.mark.parametrize("kind", CASES)
def test_a_change_without_the_users_yes_does_nothing(make_bridge, kind):
    b = make_bridge()
    plan = prepare(b, kind, CASES[kind][0])
    r = execute(b, plan)
    assert r["error"] == "approval_required" and r["plan_id"] == plan["plan_id"]
    assert b.vcds.commits == [] and b.book.approver.asked == []  # asked in chat, never a desktop dialog


@pytest.mark.parametrize("kind", CASES)
def test_missing_consent_blocks_direct_commit(make_bridge, kind):
    b = make_bridge()
    b.handle("module", {"action": "open", "address": "53"})
    label = {"coding": "Coding - 07", "adaptation": "Adaptation - 10", "basic_settings": "Basic Settings - 04",
             "output_test": "Output Tests - 03"}[kind]
    assert b.handle("act", {"action": "click", "selector": {"text": label}})["ok"]
    commit = {"coding": "Do It!", "adaptation": "Save", "basic_settings": "Go!", "output_test": "Start"}[kind]
    r = b.handle("act", {"action": "click", "selector": {"text": commit, "kind": "push"}})
    assert r["error"] == "approval_required"
    assert b.vcds.commits == []


def test_the_agent_presses_go_itself_once_the_user_said_yes(make_bridge):
    b = make_bridge()
    b.handle("module", {"action": "open", "address": "53"})
    assert b.handle("act", {"action": "click", "selector": {"text": "Basic Settings - 04"}})["ok"]
    r = b.handle("act", {"action": "click", "selector": {"text": "Go!", "kind": "push"}, "user_confirmed": True})
    assert r["ok"] and r["risk"] == "write", r
    assert [c["op"] for c in b.vcds.commits] == ["basic_settings"]


def test_full_access_takes_one_yes_on_the_desktop_and_lasts_the_session(make_bridge):
    b = make_bridge(answers=[False, True])
    b.handle("module", {"action": "open", "address": "53"})
    assert b.handle("access", {"mode": "full"})["error"] == "approval_denied"
    assert b.handle("status", {})["access"] == "ask"
    assert b.handle("access", {"mode": "full"})["access"] == "full"
    assert "full access" in b.book.approver.asked[-1].lower()
    plan = prepare(b, "coding", CASES["coding"][0])
    assert "user_confirmed" not in plan.get("next_step", "") and execute(b, plan)["ok"]
    assert b.handle("clear_codes", {"address": "53"})["ok"]
    assert b.handle("access", {"mode": "full"})["access"] == "full" and len(b.book.approver.asked) == 2
    assert b.handle("access", {"mode": "ask"})["access"] == "ask"  # giving rights back needs no dialog
    assert b.handle("clear_codes", {"address": "53"})["error"] == "approval_required"


def test_full_access_ends_with_the_session(make_bridge):
    b = make_bridge(answers=[True])
    assert b.handle("access", {"mode": "full"})["access"] == "full"
    b.handle("stop", {})
    b.handle("start", {})
    assert b.handle("status", {})["access"] == "ask"


@pytest.mark.parametrize("kind", CASES)
def test_changed_vehicle_state_invalidates(make_bridge, kind):
    b = make_bridge()
    plan = prepare(b, kind, CASES[kind][0])
    b.vcds.sc["vin"] = b.vcds.sc["vin"][:-1] + ("8" if b.vcds.sc["vin"][-1] != "8" else "9")  # another car
    b.handle("autoscan", {})  # the scan learns the new VIN: vehicle identity differs from the plan
    r = execute(b, plan, user_confirmed=True)
    assert r["error"] == "approval_invalidated" and "vehicle" in r["changed"]
    assert b.vcds.commits == []


@pytest.mark.parametrize("kind", CASES)
def test_confirmed_runs_once_and_verifies(make_bridge, kind):
    b = make_bridge()
    plan = prepare(b, kind, CASES[kind][0])
    r = execute(b, plan, user_confirmed=True)
    assert r["ok"], r
    assert b.vcds.commits == [CASES[kind][1]]
    again = execute(b, plan, user_confirmed=True)
    assert again["error"] == "approval_invalidated"
    assert len(b.vcds.commits) == 1


def test_coding_is_verified_by_reading_back(make_bridge):
    b = make_bridge()
    plan = prepare(b, "coding", {"new_coding": "0000173"})
    r = execute(b, plan, user_confirmed=True)
    assert r["result"]["verify_controller_fields"]["Soft. Coding"] == "0000173"


def test_changed_parameters_need_new_plan(make_bridge):
    b = make_bridge()
    plan = prepare(b, "coding", {"new_coding": "0000173"})
    b.book.get(plan["plan_id"]).params["new_coding"] = "9999999"  # tampered after showing the user
    r = execute(b, plan, user_confirmed=True)
    assert r["ok"] is False and b.vcds.commits == []


def test_scripted_approver_refused_for_real_backend():
    with pytest.raises(BridgeError):
        ApprovalBook(ScriptedApprover([True]), backend="wine")
    ApprovalBook(GuiApprover(), backend="wine")


def test_prepare_rejects_unimplemented_kind_and_missing_params(make_bridge):
    b = make_bridge(answers=[True])
    for kind in ("service_reset", "raw_click"):  # any other button goes through vcds_act
        assert b.handle("change", {"action": "prepare", "kind": kind, "module": "17"})["error"] == "bad_request"
    assert b.handle("change", {"action": "prepare", "kind": "coding", "module": "53", "params": {}})["error"] == "bad_request"
    assert b.book.approver.asked == []


def test_close_on_unclassified_window_needs_approval_unless_it_has_cancel():
    import pytest
    from vcds_bridge.errors import BridgeError
    from vcds_bridge.screens import Control, Screen
    from vcds_bridge.session import Session

    def screen(*labels):
        ctrls = [Control(hwnd=10 + i, window=1, cls="Button", text=t, id=i, visible=True, enabled=True,
                         rect=[0, 0, 1, 1], kind="push") for i, t in enumerate(labels)]
        return Screen(hwnd=1, title="Odd", screen_id="unknown", risk="unknown", owner=0, enabled=True,
                      modal_over=None, controls=ctrls, message_text="")

    win = Control(hwnd=1, window=1, cls="window", text="Odd", id=0, visible=True, enabled=True,
                  rect=[0, 0, 0, 0], kind="window")
    guard = Session.guard
    with pytest.raises(BridgeError) as e:
        guard(None, screen("Go!"), win, "close")
    assert e.value.code == "approval_required"
    assert guard(None, screen("Go!", "Cancel"), win, "close") == "navigate"


def test_clear_flow_only_confirms_the_clear_codes_prompt():
    from vcds_bridge.flows import _is_clear_dialog
    from vcds_bridge.screens import Control, Screen

    def dlg(text, labels, owner=5, extra_kind=None):
        ctrls = [Control(hwnd=20, window=9, cls="Static", text=text, id=0, visible=True, enabled=True,
                         rect=[0, 0, 1, 1], kind="static")]
        ctrls += [Control(hwnd=21 + i, window=9, cls="Button", text=t, id=i + 1, visible=True, enabled=True,
                          rect=[0, 0, 1, 1], kind="push") for i, t in enumerate(labels)]
        if extra_kind:
            ctrls.append(Control(hwnd=40, window=9, cls="Edit", text="", id=9, visible=True, enabled=True,
                                 rect=[0, 0, 1, 1], kind=extra_kind))
        return Screen(hwnd=9, title="VCDS", screen_id="unknown", risk="unknown", owner=owner, enabled=True,
                      modal_over=owner, controls=ctrls, message_text="")

    assert _is_clear_dialog(dlg("Are you sure you want to clear all fault codes?", ["Yes", "No"]), 5)
    assert not _is_clear_dialog(dlg("Start basic setting?", ["Yes", "No"]), 5)
    assert not _is_clear_dialog(dlg("Clear codes?", ["Yes", "No"], owner=6), 5)
    assert not _is_clear_dialog(dlg("Clear codes?", ["Yes", "Continue"]), 5)
    assert not _is_clear_dialog(dlg("Clear codes?", ["Yes", "No"], extra_kind="edit"), 5)


def test_a_new_plan_for_the_same_change_runs_again(make_bridge):
    # Each plan runs once; repeating the same change (e.g. a function test) needs a new plan, and must not be
    # refused just because the parameters are equal.
    b = make_bridge()
    for _ in range(2):
        b.handle("module", {"action": "open", "address": "53"})  # same vehicle identity both times
        plan = prepare(b, "output_test", {"test": "Parking brake motor left", "run_seconds": 0})
        assert execute(b, plan, user_confirmed=True)["ok"]
    assert len(b.vcds.commits) == 2
