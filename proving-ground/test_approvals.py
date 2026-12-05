"""Approval model for state-changing operations (simulated VCDS, scripted approver)."""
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


@pytest.mark.parametrize("kind", CASES)
def test_denied_does_nothing(make_bridge, kind):
    b = make_bridge(answers=[False])
    plan = prepare(b, kind, CASES[kind][0])
    r = b.handle("change", {"action": "execute", "plan_id": plan["plan_id"]})
    assert r["error"] == "approval_denied"
    assert b.vcds.commits == []


@pytest.mark.parametrize("kind", CASES)
def test_missing_approval_blocks_direct_commit(make_bridge, kind):
    b = make_bridge()
    b.handle("module", {"action": "open", "address": "53"})
    label = {"coding": "Coding - 07", "adaptation": "Adaptation - 10", "basic_settings": "Basic Settings - 04",
             "output_test": "Output Tests - 03"}[kind]
    assert b.handle("act", {"action": "click", "selector": {"text": label}})["ok"]
    commit = {"coding": "Do It!", "adaptation": "Save", "basic_settings": "Go!", "output_test": "Start"}[kind]
    r = b.handle("act", {"action": "click", "selector": {"text": commit, "kind": "push"}})
    assert r["error"] == "approval_required"
    assert b.vcds.commits == []


@pytest.mark.parametrize("kind", CASES)
def test_changed_vehicle_state_invalidates(make_bridge, kind):
    b = make_bridge(answers=[True])
    plan = prepare(b, kind, CASES[kind][0])
    b.handle("autoscan", {})  # VIN now known: vehicle identity differs from the plan
    r = b.handle("change", {"action": "execute", "plan_id": plan["plan_id"]})
    assert r["error"] == "approval_invalidated" and "vehicle" in r["changed"]
    assert b.vcds.commits == []
    assert b.book.approver.asked == []  # the user was never asked to approve a stale plan


@pytest.mark.parametrize("kind", CASES)
def test_approved_runs_once_and_verifies(make_bridge, kind):
    b = make_bridge(answers=[True, True])
    plan = prepare(b, kind, CASES[kind][0])
    r = b.handle("change", {"action": "execute", "plan_id": plan["plan_id"]})
    assert r["ok"], r
    assert b.vcds.commits == [CASES[kind][1]]
    assert "53" in b.book.approver.asked[0] and plan["digest"] in b.book.approver.asked[0]
    again = b.handle("change", {"action": "execute", "plan_id": plan["plan_id"]})
    assert again["error"] == "approval_invalidated"
    assert len(b.vcds.commits) == 1


def test_coding_is_verified_by_reading_back(make_bridge):
    b = make_bridge(answers=[True])
    plan = prepare(b, "coding", {"new_coding": "0000173"})
    r = b.handle("change", {"action": "execute", "plan_id": plan["plan_id"]})
    assert r["result"]["verify_controller_fields"]["Soft. Coding"] == "0000173"


def test_changed_parameters_need_new_plan(make_bridge):
    b = make_bridge(answers=[True])
    plan = prepare(b, "coding", {"new_coding": "0000173"})
    b.book.get(plan["plan_id"]).params["new_coding"] = "9999999"  # tampered after showing the user
    r = b.handle("change", {"action": "execute", "plan_id": plan["plan_id"]})
    assert r["ok"] is False and b.vcds.commits == []


def test_raw_click_needs_same_button(make_bridge):
    b = make_bridge(answers=[True])
    b.handle("module", {"action": "open", "address": "53"})
    b.handle("act", {"action": "click", "selector": {"text": "Coding - 07"}})
    v = b.handle("inspect", {"screen": "coding"})
    doit = next(c for c in v["screens"][0]["controls"] if c["text"] == "Do It!")
    plan = b.handle("change", {"action": "prepare", "kind": "raw_click", "module": "53",
                               "params": {"ref": doit["ref"], "text": "Cancel"}})["plan"]
    r = b.handle("change", {"action": "execute", "plan_id": plan["plan_id"]})
    assert r["error"] == "approval_invalidated" and b.vcds.commits == []


def test_scripted_approver_refused_for_real_backend():
    with pytest.raises(BridgeError):
        ApprovalBook(ScriptedApprover([True]), backend="wine")
    ApprovalBook(GuiApprover(), backend="wine")


def test_prepare_rejects_unimplemented_kind_and_missing_params(make_bridge):
    b = make_bridge(answers=[True])
    assert b.handle("change", {"action": "prepare", "kind": "service_reset", "module": "17"})["error"] == "bad_request"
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


def test_a_new_plan_for_the_same_change_gets_its_own_approval(make_bridge):
    # Each plan is approved once; repeating the same change (e.g. a function test) needs a new plan and a
    # new "yes" in the dialog, and must not be refused just because the parameters are equal.
    b = make_bridge(answers=[True, True])
    for _ in range(2):
        b.handle("module", {"action": "open", "address": "53"})  # same vehicle identity both times
        plan = prepare(b, "output_test", {"test": "Parking brake motor left", "run_seconds": 0})
        assert b.handle("change", {"action": "execute", "plan_id": plan["plan_id"]})["ok"]
    assert len(b.vcds.commits) == 2 and len(b.book.approver.asked) == 2
