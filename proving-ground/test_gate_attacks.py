"""Safety-gate attacks shaped like real VCDS 26.9.0 windows (statics carry IDC_STATIC = -1)."""
import pytest

from vcds_bridge.errors import BridgeError
from vcds_bridge.screens import Control, Screen, classify_window
from vcds_bridge.session import Session


def ctl(hwnd, text, kind, cls="Button", id=0, visible=True):
    return Control(hwnd=hwnd, window=1, cls=cls, text=text, id=id, visible=visible, enabled=True,
                   rect=[0, 0, 1, 1], kind=kind)


def screen(sid, risk, controls, title="VCDS", message=""):
    return Screen(hwnd=1, title=title, screen_id=sid, risk=risk, owner=0, enabled=True, modal_over=None,
                  controls=controls, message_text=message)


WINDOW = Control(hwnd=1, window=1, cls="#32770", text="VCDS", id=0, visible=True, enabled=True,
                 rect=[0, 0, 0, 0], kind="window")


def refused(s, c, action, **kw):
    with pytest.raises(BridgeError) as e:
        Session.guard(None, s, c, action, **kw)
    return e.value.code == "approval_required"


@pytest.mark.parametrize("sid,risk", [("coding", "write"), ("applications", "write"), ("main", "read")])
def test_command_id_shared_with_statics_is_not_a_control_command(sid, risk):
    # WM_COMMAND with lParam=0 is a menu/accelerator command; a static's -1 id says nothing about it.
    s = screen(sid, risk, [ctl(10, "Original coding:", "static", cls="Static", id=-1),
                           ctl(11, "", "groupbox", id=-1), ctl(12, "Do It!", "push", id=1110)])
    assert refused(s, s.controls[0], "command", command_id=0xFFFF)


def test_command_to_a_clickable_navigation_button_still_works():
    s = screen("main", "read", [ctl(10, "Options", "push", id=1012), ctl(11, "x", "static", cls="Static", id=-1)])
    assert Session.guard(None, s, s.controls[0], "command", command_id=1012) == "navigate"


def test_close_on_ok_only_confirmation_counts_as_its_ok_button():
    # MessageBox(MB_OK): WM_CLOSE/Esc returns IDOK, so closing it is pressing OK.
    msg = screen("message", "navigate", [ctl(10, "Erase all codes in all modules now?", "static", cls="Static"),
                                         ctl(11, "OK", "push", id=1)],
                 message="Erase all codes in all modules now?")
    assert refused(msg, WINDOW, "close")
    info = screen("message", "navigate", [ctl(10, "Interface not found.", "static", cls="Static"),
                                          ctl(11, "OK", "push", id=1)], message="Interface not found.")
    assert Session.guard(None, info, WINDOW, "close") == "navigate"


def test_close_on_titled_ok_only_box_classed_as_write_screen_is_refused():
    # A MessageBox titled "Coding" is classed by its title; WM_CLOSE still means its only button.
    sid, risk = classify_window("Coding", ["OK"], control_kinds=["static", "push"])
    s = screen(sid, risk, [ctl(10, "Write new coding?", "static", cls="Static"), ctl(11, "OK", "push", id=1)])
    assert refused(s, WINDOW, "close")


def test_refused_close_points_the_agent_to_back():
    # Seen live: 'close' on Applications is refused; without a way out an agent can get stuck there.
    s = screen("applications", "write", [ctl(10, "Go!", "push", id=5), ctl(11, "Done, Go Back", "push", id=6)])
    with pytest.raises(BridgeError) as e:
        Session.guard(None, s, WINDOW, "close")
    assert "back" in e.value.to_dict()["next_step"]


def test_close_with_cancel_stays_navigation_on_write_screens():
    s = screen("coding", "write", [ctl(10, "Do It!", "push", id=5), ctl(11, "Cancel", "push", id=2)])
    assert Session.guard(None, s, WINDOW, "close") == "navigate"


@pytest.mark.parametrize("kind", ["edit", "combobox", "listbox", "checkbox", "radio", "listview"])
def test_staging_on_unclassified_windows_fails_closed(kind):
    s = screen("unknown", "unknown", [ctl(10, "", kind)])
    assert refused(s, s.controls[0], "set_text" if kind == "edit" else "select")


def test_key_counts_hidden_push_buttons_too():
    s = screen("fault_codes", "read", [ctl(10, "", "edit", cls="Edit"),
                                       ctl(11, "Clear Codes - 05", "push", visible=False)])
    with pytest.raises(BridgeError) as e:
        Session.guard(None, s, s.controls[0], "key")
    assert e.value.code == "approval_required"


def test_set_text_is_only_for_text_fields(make_bridge):
    b = make_bridge()
    v = b.handle("inspect", {})
    main = v["screens"][0]
    btn = next(c for c in main["controls"] if c["kind"] == "push")
    r = b.handle("act", {"action": "set_text", "ref": btn["ref"], "text": "Done, Go Back"})
    assert r["error"] == "unsupported"
    r = b.handle("act", {"action": "set_text", "ref": f"c{main['hwnd']}", "text": "VCDS: Main Screen"})
    assert r["error"] == "unsupported"


def test_actions_on_a_window_behind_a_modal_are_blocked(make_bridge):
    b = make_bridge()
    b.handle("act", {"action": "click", "selector": {"text": "Options", "screen": "main"}})
    b.handle("act", {"action": "click", "selector": {"text": "Test", "screen": "options"}})
    v = b.handle("inspect", {})
    opts = next(s for s in v["screens"] if s["screen"] == "options")
    for action in ("close", "key"):
        r = b.handle("act", {"action": action, "ref": f"c{opts['hwnd']}"})
        assert r["error"] == "modal_blocked", action


def test_stop_on_a_running_output_test_or_basic_setting_needs_no_yes():
    # Review 2026-12-11: changes.py tells the agent to press Stop itself when a test is still running, but the
    # gate classed Stop as a write, so the agent could not stop an actuator without the user.
    from vcds_bridge.screens import Control, Screen, control_risk
    for sid in ("output_tests", "basic_settings"):
        stop = Control(hwnd=5, window=1, cls="Button", text="Stop", id=900, visible=True, enabled=True,
                       rect=[0, 0, 50, 20], kind="push")
        start = Control(hwnd=6, window=1, cls="Button", text="Start", id=901, visible=True, enabled=True,
                        rect=[0, 0, 50, 20], kind="push")
        scr = Screen(hwnd=1, title=sid, screen_id=sid, risk="write", owner=0, enabled=True, modal_over=None,
                     controls=[stop, start])
        assert control_risk(scr, stop) == "navigate" and control_risk(scr, start) == "write"


# --- Antigravity audit 2026-12-18 (F02, F03, F05): the raw-click paths must not slip past the gates ---

def _faults_screen():
    return screen("fault_codes", "read", [ctl(10, "Fault Codes - 02", "static", cls="Static", id=-1),
                                          ctl(11, "", "edit", cls="Edit", id=1000),
                                          ctl(12, "Clear Codes - 05", "push", id=1114),
                                          ctl(13, "Done, Go Back", "push", id=1130)])


def test_a_raw_mouse_click_on_a_read_screen_with_a_clear_button_needs_the_clear_path():
    s = _faults_screen()
    assert refused(s, s.controls[1], "mouse")  # the click may land on Clear Codes
    with pytest.raises(BridgeError) as e:
        Session.guard(None, s, s.controls[1], "mouse", approved=True, allow_clear_codes=False)
    assert e.value.code == "unsupported"


def test_a_raw_mouse_click_is_refused_in_read_only_mode():
    from types import SimpleNamespace
    s = _faults_screen()
    with pytest.raises(BridgeError) as e:
        Session.guard(SimpleNamespace(access="read_only"), s, s.controls[1], "mouse", approved=True)
    assert e.value.code == "read_only"


@pytest.mark.parametrize("action", ["key", "mouse"])
def test_a_key_or_click_on_a_write_screen_with_a_clear_button_keeps_the_clear_codes_rule(action):
    s = screen("applications", "write", [ctl(10, "Erase All DTCs", "push", id=1250), ctl(11, "x", "edit", id=5)])
    with pytest.raises(BridgeError) as e:
        Session.guard(None, s, s.controls[1], action, approved=True, allow_clear_codes=False)
    assert e.value.code == "unsupported"


@pytest.mark.parametrize("label", ["Clear Fault Codes", "Clear All Fault Codes", "Mode 04 - Clear DTCs (Reset)",
                                   "Erase Diagnostic Trouble Codes", "Clear Codes - 05"])
def test_clear_code_buttons_are_recognised_under_every_name_vcds_uses(label):
    from vcds_bridge.screens import control_risk
    s = screen("fault_codes", "read", [ctl(10, label, "push", id=7)])
    assert control_risk(s, s.controls[0]) == "clear_codes"


def test_a_write_button_that_shares_a_control_id_with_a_safe_one_stays_a_write():
    from vcds_bridge.screens import control_risk
    s = screen("controller", "read", [ctl(10, "Do It!", "push", id=1095)])  # 1095 is a navigation id on another controller
    assert control_risk(s, s.controls[0]) == "write"


def test_a_hidden_cancel_does_not_make_close_on_a_write_screen_a_navigation():
    # Audit F24: WM_CLOSE on a screen whose only Cancel is hidden does not cancel; the screen's risk stands.
    s = screen("coding", "write", [ctl(10, "Do It!", "push", id=5),
                                   ctl(11, "Cancel", "push", id=2, visible=False)])
    assert refused(s, WINDOW, "close")


@pytest.mark.parametrize("cid", [0, 0xFFFF])
def test_command_ids_zero_and_static_name_no_control(cid):
    s = screen("coding", "write", [ctl(10, "Options", "push", id=cid), ctl(11, "Do It!", "push", id=5)])
    assert refused(s, s.controls[0], "command", command_id=cid)


def test_text_typed_on_an_unclassified_or_security_screen_is_not_written_to_the_journal():
    # Audit F25: the code reached changes.jsonl before the flow knew it was a secret to mask.
    from types import SimpleNamespace
    written = []
    me = SimpleNamespace(journal=lambda e: written.append(e))
    field = ctl(10, "", "edit", cls="Edit")
    for sid in ("unknown", "security_access"):
        s = screen(sid, "write", [field])
        Session._journal_write(me, "set_text", s, field, {"text": "123456"})
    coding = screen("coding", "write", [field])
    Session._journal_write(me, "set_text", coding, field, {"text": "0022167"})
    assert [e["text"] for e in written[:2]] == ["<not logged: may be a Security Access code>"] * 2
    assert written[2]["text"] == "0022167"


def test_closing_the_helper_does_not_wait_for_a_call_that_holds_it(monkeypatch):
    # Audit F28: an emergency stop blocked on the lock of a call stuck in VCDS, so nothing was ever killed.
    import threading
    from vcds_bridge import helper
    h = helper.HelperProcess.__new__(helper.HelperProcess)
    h._lock = threading.Lock()
    killed = []
    monkeypatch.setattr(helper.HelperProcess, "alive", property(lambda self: True))
    monkeypatch.setattr(helper.HelperProcess, "kill", lambda self: killed.append(True))
    with h._lock:  # a call in flight
        h.close()
    assert killed == [True]
