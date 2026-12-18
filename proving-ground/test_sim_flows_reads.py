"""Module reads, measuring and the rest of the simulated-VCDS flows (split from test_sim_flows.py)."""
import time
from pathlib import Path
import copy

from vcds_bridge.sim import DEFAULT_SCENARIO




def test_module_read_functions(make_bridge):
    b = make_bridge()
    r = b.handle("module", {"action": "read", "address": "53", "function": "advanced_id"})
    assert r["ok"], r
    assert r["lines"][1].strip() == "Revision: C63C0030" and r["total"] == 7
    assert r["lines"][-1].strip().startswith("Labels:")  # read to VCDS's own closing block
    r = b.handle("module", {"action": "read", "address": "01", "function": "readiness"})
    assert r["ok"], r
    assert r["values"]["Readiness Status:"] == "0010 0001"
    assert r["values"] == {"Readiness Status:": "0010 0001", "Exhaust Gas Recirculation": "Passed",
                           "Oxygen Sensor(s)": "Failed or Incomplete", "Catalyst Heating": "Passed"}
    r = b.handle("module", {"action": "read", "address": "01", "function": "supported_codes"})
    assert r["error"] == "unsupported" and "Function Not Available" in r["message"]
    assert b.handle("inspect", {})["active_screen"]["screen"] == "controller"  # message dismissed
    assert b.handle("module", {"action": "read", "address": "01", "function": "coding"})["error"] == "bad_request"
    assert b.vcds.commits == []


def _selects(b):
    return sum(1 for e in b.handle("events", {"last": 500})["events"]
               if e["event"] == "act" and e.get("screen") == "select_module")


def test_repeat_reads_on_the_open_module_do_not_reconnect(make_bridge):
    # Part B: going back to the open controller instead of Main -> Select -> address saves the reconnect.
    b = make_bridge()
    assert b.handle("module", {"action": "faults", "address": "53"})["ok"]
    n = _selects(b)
    r = b.handle("module", {"action": "faults", "address": "53"})
    assert r["ok"] and r["module"], r
    assert b.handle("measure", {"action": "channels", "address": "53"})["ok"]
    assert b.handle("measure", {"action": "channels", "address": "53"})["ok"]
    assert b.handle("measure", {"action": "blocks", "address": "53", "groups": ["1"]})["ok"]
    assert _selects(b) == n
    assert b.handle("module", {"action": "faults", "address": "03"})["ok"]  # another module still opens
    assert _selects(b) > n


def test_inspect_lists_blocked_windows_without_their_controls(make_bridge):
    # Live E2E run 3: 14k of 15.8k inspect chars were controls of disabled windows under the active one.
    b = make_bridge()
    b.handle("module", {"action": "faults", "address": "53"})
    v = b.handle("inspect", {})
    blocked = [s for s in v["screens"] if not s["enabled"]]
    assert blocked and all(s["controls"] == [] and s["controls_omitted"] > 0 for s in blocked)
    assert any(s["controls"] for s in v["screens"] if s["enabled"])
    full = b.handle("inspect", {"screen": "controller"})["screens"][0]
    assert full["controls"] and "controls_omitted" not in full


def test_measure_select_and_snapshot_open_the_named_module(make_bridge):
    # Live E2E run 4: select on 03 after closing the module gave stale_view and cost a call; and a
    # snapshot naming 03 must never return the values of the AMV window still open on 53.
    b = make_bridge()
    ch = b.handle("measure", {"action": "channels", "address": "53"})
    b.handle("module", {"action": "close"})
    r = b.handle("measure", {"action": "select", "address": "53", "channels": [ch["channels"][0]["loc"]]})
    assert r["ok"], r
    assert b.handle("measure", {"action": "snapshot", "address": "53"})["ok"]
    r = b.handle("measure", {"action": "snapshot", "address": "03"})
    assert r["ok"] and b.session.current_module.get("address") == "03", r
    if not any(t["total"] for t in r["tables"]):  # a freshly opened AMV shows nothing until select
        assert "select" in r["note"]


def test_adaptation_read_lists_and_reads_channels_without_writing(make_bridge):
    # Read-only tool for Adaptation: only the channel list, the channel field and Read are used (a3 §10).
    b = make_bridge()
    rd = lambda **k: b.handle("module", {"action": "read", "address": "53", "function": "adaptation", **k})
    r = rd()
    assert r["ok"] and r["channels"] == ["Service mode", "Left Parking Brake Caliper Motor Actuation Counter"], r
    r = rd(channel="left parking brake caliper motor actuation counter")
    assert r["ok"] and r["available"] and r["channel"] == "20", r
    assert (r["stored_value"], r["min"], r["max"], r["unit"]) == ("1", "0", "1", "Count")
    assert r["name"] == "Left Parking Brake Caliper Motor Actuation Counter"
    assert b.session.active().screen_id == "controller"  # description window closed, module still open
    r = rd(channel="1")
    assert r["ok"] and r["available"] and r["stored_value"] == "off" and r["channel"] == "01", r
    r = rd(channel="2")
    assert r["ok"] and not r["available"] and r["message"] == "ERROR: Channel 02 Not Available", r
    assert rd(channel="Rear wiper")["error"] == "not_found"
    assert rd(channel="999")["error"] == "bad_request"
    assert b.vcds.commits == [] and b.book.approver.asked == []


def test_measure_without_address_and_without_amv_asks_for_the_address(make_bridge):
    # stale_view told the agent to re-inspect, which cannot help; the fix is to name the module.
    b = make_bridge()
    for action in ("select", "snapshot", "log"):
        r = b.handle("measure", {"action": action, "channels": ["001-1"], "seconds": 0.1})
        assert r["error"] == "bad_request" and "address" in r["message"], r


def test_controller_info_pairs_separate_label_and_value_controls():
    # Live 26.9.0 puts labels in Static controls to the left of their value Static/Edit boxes.
    from vcds_bridge.flows import controller_info
    from vcds_bridge.screens import Control, Screen

    def c(hwnd, kind, cls, text, rect):
        return Control(hwnd=hwnd, window=10, cls=cls, text=text, id=hwnd, visible=True, enabled=True, rect=rect, kind=kind)

    ctrls = [
        c(1, "static", "Static", "VAG Number:", [10, 20, 90, 36]),
        c(2, "static", "Static", "4F0 910 801 A", [96, 20, 220, 36]),
        c(3, "static", "Static", "Component:", [10, 42, 90, 58]),
        c(4, "static", "Static", "EPB  C63C0030   H03 0030", [96, 42, 260, 58]),
        c(5, "static", "Static", "Soft. Coding:", [10, 64, 90, 80]),
        c(6, "edit", "Edit", "0000321", [96, 64, 180, 80]),
        c(7, "static", "Static", "Shop #:", [10, 86, 90, 102]),
        c(8, "static", "Static", "WSC 02325", [96, 86, 180, 102]),
        c(9, "push", "Button", "Fault Codes - 02", [10, 120, 140, 145]),
    ]
    scr = Screen(hwnd=10, title="Open Controller", screen_id="controller", risk="read",
                 owner=0, enabled=True, modal_over=None, controls=ctrls)
    info = controller_info(scr)
    assert info["controller_fields"]["VAG Number"] == "4F0 910 801 A"
    assert info["controller_fields"]["Component"] == "EPB C63C0030 H03 0030"
    assert info["controller_fields"]["Soft. Coding"] == "0000321"
    assert info["controller_fields"]["Shop #"] == "WSC 02325"


def test_active_ignores_zero_control_tooltips_and_channel_help(make_bridge):
    # Coding - 07 and Security Access - 16 pop up a 0-control tooltip above the real dialog;
    # Adaptation - 10 pops up channel_help. active() must still return the real dialog, while
    # keeping "busy" (also 0 controls) when VCDS is blocked.
    from vcds_bridge.screens import Control, Screen
    b = make_bridge()
    tooltip = Screen(hwnd=99, title="Parking Brake (J540) Coding", screen_id="unknown", risk="write",
                     owner=10, enabled=True, modal_over=None, controls=[])
    coding = Screen(hwnd=10, title="Recode Module", screen_id="coding", risk="write",
                    owner=0, enabled=True, modal_over=None,
                    controls=[Control(hwnd=1, window=10, cls="Edit", text="0000321", id=101,
                                      visible=True, enabled=True, rect=[120, 40, 220, 60], kind="edit")])
    b.session.screens = [tooltip, coding]
    assert b.session.active().screen_id == "coding"

    help_win = Screen(hwnd=98, title="Service mode", screen_id="channel_help", risk="read",
                      owner=11, enabled=True, modal_over=None,
                      controls=[Control(hwnd=2, window=98, cls="Static", text="info", id=102,
                                        visible=True, enabled=True, rect=[10, 10, 100, 30], kind="static")])
    adapt = Screen(hwnd=11, title="Adaptation", screen_id="adaptation", risk="write",
                   owner=0, enabled=True, modal_over=None,
                   controls=[Control(hwnd=3, window=11, cls="Button", text="Read", id=103,
                                     visible=True, enabled=True, rect=[10, 40, 80, 60], kind="push")])
    b.session.screens = [help_win, adapt]
    assert b.session.active().screen_id == "adaptation"

    busy = Screen(hwnd=0, title="VCDS (busy)", screen_id="busy", risk="read",
                  owner=0, enabled=True, modal_over=None, controls=[])
    b.session.screens = [busy]
    assert b.session.active().screen_id == "busy"


def test_set_field_disambiguates_recode_module_by_adjacent_label():
    # Live Recode Module has 4 enabled Edit boxes without groupboxes; _field_hint_text must pick Software Coding.
    from vcds_bridge.flows import _field_hint_text
    from vcds_bridge.screens import Control, Screen

    def c(hwnd, kind, cls, text, rect):
        return Control(hwnd=hwnd, window=10, cls=cls, text=text, id=hwnd, visible=True, enabled=True, rect=rect, kind=kind)

    edits = [
        c(1, "edit", "Edit", "0000321", [140, 40, 240, 60]),
        c(2, "edit", "Edit", "02325", [140, 70, 240, 90]),
        c(3, "edit", "Edit", "785", [140, 100, 240, 120]),
        c(4, "edit", "Edit", "00200", [140, 130, 240, 150]),
    ]
    labels = [
        c(5, "static", "Static", "Software Coding (0-8388607):", [10, 40, 135, 60]),
        c(6, "static", "Static", "WorkShop Code (0-99999):", [10, 70, 135, 90]),
        c(7, "static", "Static", "Importer Number (0-999):", [10, 100, 135, 120]),
        c(8, "static", "Static", "Equipment Number (0-262143):", [10, 130, 135, 150]),
    ]
    scr = Screen(hwnd=10, title="Recode Module", screen_id="coding", risk="write",
                 owner=0, enabled=True, modal_over=None, controls=labels + edits)
    matches = [e for e in edits if "coding" in _field_hint_text(scr, e)]
    assert [e.ref for e in matches] == ["c1"]


def test_after_commit_recognizes_titled_yes_no_dialog():
    # screens.py keeps titled Yes/No prompts as "unknown" so stray clicks cannot accept them,
    # but _after_commit (for an already-approved change) must recognize and confirm them.
    from vcds_bridge.flows import _is_commit_dialog
    from vcds_bridge.screens import Control, Screen

    def c(hwnd, kind, cls, text, rect):
        return Control(hwnd=hwnd, window=20, cls=cls, text=text, id=hwnd, visible=True, enabled=True, rect=rect, kind=kind)

    ctrls = [
        c(1, "static", "Static", "Are you sure you want to save?", [10, 10, 260, 40]),
        c(2, "push", "Button", "Yes", [40, 60, 100, 84]),
        c(3, "push", "Button", "No", [120, 60, 180, 84]),
    ]
    yes_no = Screen(hwnd=20, title="Confirm Adaptation", screen_id="unknown", risk="write",
                    owner=10, enabled=True, modal_over=10, controls=ctrls)
    assert _is_commit_dialog(yes_no)
    not_modal = Screen(hwnd=21, title="Confirm Adaptation", screen_id="unknown", risk="write",
                       owner=0, enabled=True, modal_over=None, controls=ctrls)
    assert not _is_commit_dialog(not_modal)


def test_adaptation_change_by_channel_number(make_bridge):
    # Approved adaptation changes must work with numeric channels ("1") as well as ComboBox names.
    b = make_bridge()
    prep = b.handle("change", {"action": "prepare", "kind": "adaptation", "module": "53",
                               "params": {"channel": "1", "new_value": "on"},
                               "expected_effect": "test numeric channel adaptation"})
    assert prep["ok"], prep
    res = b.handle("change", {"action": "execute", "plan_id": prep["plan"]["plan_id"], "user_confirmed": True})
    assert res["ok"], res
    assert res["before"]["channel"] == "01"
    assert b.session.active().screen_id == "main"


def test_vin_visibility_defaults_hidden_and_toggles_per_session(make_bridge):
    b = make_bridge()
    st = b.handle("status", {})
    assert st["redact_vin"] is True
    r = b.handle("vin", {"mode": "show"})
    assert r["ok"] and r["redact_vin"] is False
    assert b.handle("status", {})["redact_vin"] is False
    r = b.handle("vin", {"mode": "hide"})
    assert r["ok"] and r["redact_vin"] is True
    assert b.handle("vin", {"mode": "bogus"})["error"] == "bad_request"


def test_vcds_version_mismatch_emits_version_notice(make_bridge):
    b = make_bridge()
    b.session.vcds_version = "27.1.0"
    st = b.handle("status", {})
    assert st["vcds_version"] == "27.1.0"
    assert "27.1.0" in st["version_notice"] and "check_update" in st["version_notice"]


def test_check_update_degrades_cleanly_when_offline(make_bridge, monkeypatch):
    import urllib.error
    import urllib.request
    b = make_bridge()
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda *a, **k: (_ for _ in ()).throw(urllib.error.URLError("offline")))
    r = b.handle("check_update", {})
    assert r["ok"] and r["online"] is False and r["update_available"] is False


def test_uds_diesel_readiness_pairs_by_control_id():
    from vcds_bridge.flows import _label_values
    from vcds_bridge.screens import Control, Screen

    def st(hwnd, cid, text, rect):
        return Control(hwnd=hwnd, window=10, cls="Static", text=text, id=cid, visible=True, enabled=True,
                       rect=rect, kind="static")

    ctrls = [
        st(1, 1346, "MIL Status", [10, 80, 120, 96]),
        st(2, 1347, "Comprehensive Components", [10, 100, 160, 116]),
        st(3, 1236, "MIL OFF", [180, 80, 240, 96]),
        st(4, 1237, "Passed", [180, 100, 240, 116]),
        st(5, 1244, "00000000", [10, 30, 80, 46]),
        st(6, 1245, "00001110", [90, 30, 160, 46]),
    ]
    scr = Screen(hwnd=10, title="View Readiness", screen_id="readiness", risk="read",
                 owner=0, enabled=True, modal_over=None, controls=ctrls)
    vals = _label_values(scr)
    assert vals["MIL Status"] == "MIL OFF"
    assert vals["Comprehensive Components"] == "Passed"
    assert vals["Readiness Status"] == "00000000 00001110"


def test_uds_adaptation_values_reads_stored_value_context():
    from vcds_bridge.flows import _adaptation_values
    from vcds_bridge.screens import Control, Screen
    ctrls = [
        Control(hwnd=1, window=20, cls="ComboBox", text="IDE00263-Injector 1 correction value", id=1415,
                visible=True, enabled=True, rect=[10, 20, 300, 40], kind="combobox", context="Channel (7B)"),
        Control(hwnd=2, window=20, cls="Static", text="ARZ3DS8", id=1530,
                visible=True, enabled=True, rect=[10, 60, 150, 80], kind="static", context="Stored value"),
        Control(hwnd=3, window=20, cls="Button", text="Do It!", id=1,
                visible=True, enabled=False, rect=[10, 100, 80, 124], kind="push"),
    ]
    scr = Screen(hwnd=20, title="VCDS Release 26.9.0: 01-Engine,  UDS Adaptation", screen_id="adaptation",
                 risk="write", owner=0, enabled=True, modal_over=None, controls=ctrls)
    v = _adaptation_values(scr)
    assert v["uds"] is True and v["stored_value"] == "ARZ3DS8" and v["channel"] == "IDE00263-Injector 1 correction value"


def test_two_choice_message_dialog_treats_ok_as_write_and_title_beats_close_button():
    from vcds_bridge.screens import Control, Screen, classify_window, control_risk

    def c(hwnd, kind, text):
        return Control(hwnd=hwnd, window=10, cls="Button" if kind == "push" else "Static", text=text,
                       id=hwnd, visible=True, enabled=True, rect=[0, 0, 100, 24], kind=kind)

    msg = Screen(hwnd=10, title="VCDS", screen_id="message", risk="navigate", owner=1, enabled=True, modal_over=1,
                 controls=[c(1, "static", "Brake pads will be moved to service position. Proceed?"),
                           c(2, "push", "OK"), c(3, "push", "Cancel")],
                 message_text="Brake pads will be moved to service position. Proceed?")
    assert control_risk(msg, msg.controls[1]) == "write"
    assert control_risk(msg, msg.controls[2]) == "navigate"
    # Title rule ("Output Tests") must win even if a Close Controller button exists.
    assert classify_window("Output Tests", ["Start", "Close Controller, Go Back - 06"],
                           control_kinds=["push"]) == ("output_tests", "write")


def test_match_row_refuses_ambiguous_substring_like_activated_vs_not_activated():
    import pytest
    from vcds_bridge.errors import BridgeError
    from vcds_bridge.flows import _match_row
    rows = ["Not activated", "Activated"]
    assert _match_row(rows, "Activated", "New value") == 1
    assert _match_row(rows, "Not activated", "New value") == 0
    with pytest.raises(BridgeError) as e:
        _match_row(["Not activated (mode A)", "Activated (mode B)"], "activated", "New value")
    assert e.value.code == "ambiguous_control"


def test_events_logged_to_disk_and_semver_update_check(make_bridge, monkeypatch):
    import io
    import json
    import urllib.request
    b = make_bridge()
    b.handle("status", {})
    log_path = b.session.run_dir / "events.jsonl"
    assert log_path.is_file() and len(log_path.read_text().splitlines()) >= 1

    def fake_urlopen(req, timeout=5):
        payload = json.dumps({"tag_name": "v0.0.9", "html_url": "https://example.com", "body": "ignore me"}).encode()
        return io.BytesIO(payload)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    r = b.handle("check_update", {})
    assert r["ok"] and r["update_available"] is False and "notes" not in r


def test_round2_p1_message_interface_word_and_log_title_stay_write():
    from vcds_bridge.screens import Control, Screen, classify_window, control_risk

    def c(hwnd, kind, text):
        return Control(hwnd=hwnd, window=10, cls="Button" if kind == "push" else "Static", text=text,
                       id=hwnd, visible=True, enabled=True, rect=[0, 0, 100, 24], kind=kind)

    msg = Screen(hwnd=10, title="VCDS", screen_id="message", risk="navigate", owner=1, enabled=True, modal_over=1,
                 controls=[c(1, "static", "Write new coding to the controller via the interface?"),
                           c(2, "push", "OK"), c(3, "push", "Cancel")],
                 message_text="Write new coding to the controller via the interface?")
    assert control_risk(msg, msg.controls[1]) == "write"
    assert classify_window("VCDS: Adaptation Log", ["Save", "Go Back"], control_kinds=["push"]) == ("adaptation", "write")


def test_round2_p1_after_commit_refuses_unexpected_yes_no_and_output_test_requires_name(make_bridge):
    import pytest
    from vcds_bridge.errors import BridgeError
    from vcds_bridge.flows import _after_commit
    from vcds_bridge.screens import Control, Screen
    b = make_bridge()
    # output_test without named test must be rejected at prepare time
    r = b.handle("change", {"action": "prepare", "kind": "output_test", "module": "53", "params": {}})
    assert not r["ok"] and r["error"] == "bad_request"
    # unexpected Yes/No follow-up after commit must raise modal_blocked, never click Yes
    def c(hwnd, kind, text):
        return Control(hwnd=hwnd, window=20, cls="Button" if kind == "push" else "Static", text=text,
                       id=hwnd, visible=True, enabled=True, rect=[0, 0, 100, 24], kind=kind)
    evil = Screen(hwnd=20, title="Confirm", screen_id="unknown", risk="write", owner=10, enabled=True, modal_over=10,
                  controls=[c(1, "static", "Do you want to reset all adaptation values?"),
                            c(2, "push", "Yes"), c(3, "push", "No")])
    b.session.screens = [evil]
    with pytest.raises(BridgeError) as e:
        _after_commit(b.session)
    assert e.value.code == "modal_blocked"


def test_round2_p1_live_part_no_mismatch_invalidates_plan(make_bridge, monkeypatch):
    from vcds_bridge import flows
    b = make_bridge()
    b.handle("module", {"action": "open", "address": "53"})
    prep = b.handle("change", {"action": "prepare", "kind": "coding", "module": "53",
                               "params": {"new_coding": "0000173"}, "expected_effect": "test"})
    assert prep["ok"], prep
    orig_info = flows.controller_info
    from vcds_bridge import changes
    monkeypatch.setattr(changes, "controller_info", lambda s: {
        **orig_info(s), "controller_fields": {"VAG Number": "5Q0 907 801 X"}})
    res = b.handle("change", {"action": "execute", "plan_id": prep["plan"]["plan_id"], "user_confirmed": True})
    assert not res["ok"] and res["error"] == "approval_invalidated", res


def test_round3_p1_empty_or_none_required_params_rejected(make_bridge):
    b = make_bridge()
    for bad in ("", "   ", None):
        r = b.handle("change", {"action": "prepare", "kind": "output_test", "module": "53",
                                "params": {"test": bad}})
        assert not r["ok"] and r["error"] == "bad_request", (bad, r)
        r2 = b.handle("change", {"action": "prepare", "kind": "coding", "module": "53",
                                 "params": {"new_coding": bad}})
        assert not r2["ok"] and r2["error"] == "bad_request", (bad, r2)


def test_round4_addr_int_and_cli_parity_and_artifact_scope(make_bridge, tmp_path):
    from vcds_bridge.cli import build_parser, to_request
    from vcds_bridge.flows import addr
    assert addr(53) == "53" and addr("4f") == "4F"
    # CLI parity flags parse cleanly
    p = build_parser()
    assert to_request(p.parse_args(["autoscan", "--gateway-only"]))[1]["gateway_only"] is True
    assert to_request(p.parse_args(["vin", "show"])) == ("vin", {"mode": "show"})
    assert to_request(p.parse_args(["module", "faults", "53", "--no-freeze-frame"]))[1]["freeze_frame"] is False
    assert to_request(p.parse_args(["check-update"])) == ("check_update", {})
    assert to_request(p.parse_args(["lease", "release"])) == ("lease", {"action": "release"})
    # op_artifact refuses VCDS root files (only Logs/Scans and runs_dir allowed)
    b = make_bridge()
    secret = b.cfg.vcds_dir() / "VCDS.EXE"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text("binary")
    r = b.handle("artifact", {"path": str(secret)})
    assert not r["ok"] and r["error"] == "bad_request", r


def test_a_saved_scan_that_differs_from_the_screen_is_not_used(make_bridge):
    # Before, the file was parsed anyway: ok true and export_matches_screen false, built on the wrong text.
    b = make_bridge()
    b.vcds.sc["export_differs"] = True
    r = b.handle("autoscan", {})
    assert r["ok"] and r["export_matches_screen"] is False and r["source"] == "control_text"
    assert "Malfunction" in Path(r["raw_file"]).read_text(encoding="utf-8")
    assert "differed from its screen" in r["overview"]


def test_a_log_without_channels_is_not_ok_and_channels_given_to_log_are_logged(make_bridge):
    # Live 2026-12-08: after a restart AMV opened with no channels; `log` said ok with 0 samples.
    b = make_bridge()
    empty = b.handle("measure", {"action": "log", "address": "53", "seconds": 0.1})
    assert empty["ok"] is False and empty["error"] == "incomplete_data", empty
    log = b.handle("measure", {"action": "log", "address": "53", "seconds": 0.1, "channels": ["003-1", "004-1"]})
    assert log["ok"] and log["sample_count"] > 0, log


def test_live_data_waits_out_a_vcds_that_is_busy_for_a_moment(make_bridge):
    # Live 2026-12-08: VCDS did not answer for 1.5 s during live data; the bridge said "AMV is not open" and the
    # next select reopened the module (25 s).
    b = make_bridge()
    assert b.handle("measure", {"action": "select", "address": "53", "channels": ["003-1"]})["ok"]
    s = b.session
    real, busy_left = s._fetch_windows_with_controls, [2]

    def stalled():
        wins = real()
        if busy_left[0] > 0:
            busy_left[0] -= 1
            return [{**w, "busy": True, "controls": []} for w in wins]
        return wins
    s._fetch_windows_with_controls = stalled
    snap = b.handle("measure", {"action": "snapshot"})
    assert snap["ok"] and snap["tables"][0]["rows"], snap


def test_an_autoscan_that_times_out_is_stopped_so_the_next_call_works(make_bridge):
    # Review 2026-12-11: a scan left running after the timeout made every later call answer scan_running.
    import copy
    from vcds_bridge.sim import DEFAULT_SCENARIO
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["autoscan_hangs"] = True
    b = make_bridge(sc)
    r = b.handle("autoscan", {"timeout": 1})
    assert r["error"] == "timeout" and r.get("stopped") is True, r
    assert b.handle("back", {})["ok"]


def test_a_chassis_that_matches_several_entries_is_not_guessed(make_bridge):
    b = make_bridge()
    r = b.handle("autoscan", {"chassis": "Audi"})
    assert r["error"] == "ambiguous_control" and len(r["candidates"]) == 2
    r = b.handle("autoscan", {"chassis": "8K0"})
    assert r["ok"], r


def test_a_measuring_group_vcds_says_is_not_available_is_marked_not_read(make_bridge):
    # Review 2026-12-11: "ERROR: Group N Not Available" came back as an ok value.
    b = make_bridge()
    r = b.handle("measure", {"action": "blocks", "address": "53", "groups": ["001", "099"]})
    assert r["ok"] and "available" not in r["groups"][0] and r["groups"][1]["available"] is False, r
    r = b.handle("measure", {"action": "blocks", "address": "53", "groups": ["099"]})
    assert r["error"] == "unsupported", r


def test_an_adaptation_read_back_in_another_number_format_still_matches():
    from vcds_bridge.changes import same_value
    assert same_value("4.0", "4") and same_value("4 km", "4") and same_value("12,5", "12.5")
    assert not same_value("5", "4") and not same_value("4 h", "4 km") and not same_value("On", "Off")
    assert same_value("Not active", "not active")


def test_a_read_back_with_other_digits_after_the_number_never_matches():
    # Review 2026-12-11: "12 34" or a date passed as a match for "12".
    from vcds_bridge.changes import same_value
    for shown, wanted in (("12 34", "12"), ("2024-01-05", "2024"), ("10:30", "10"), ("5 10", "5")):
        assert not same_value(shown, wanted), (shown, wanted)


def test_after_a_quiet_bus_no_other_module_is_tried_for_a_while(make_bridge, monkeypatch):
    # Live 2026-12-17: Select took 33 s and every retry hung VCDS for minutes; retries into a quiet bus help nothing.
    import types
    from vcds_bridge import nav
    from vcds_bridge import session as sess_mod
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["select_busy_calls"] = 60
    sc["modules"]["53"]["no_response"] = True
    b = make_bridge(scenario=sc)
    clock = [time.time()]

    def tick():
        clock[0] += 0.5
        return clock[0]
    fake = types.SimpleNamespace(time=tick, monotonic=tick, sleep=lambda s: None)
    monkeypatch.setattr(sess_mod, "time", fake)
    monkeypatch.setattr(nav, "time", fake)
    monkeypatch.setattr(nav.config, "PACE", 1.0)  # pauses are scaled to zero in tests
    assert b.handle("module", {"action": "open", "address": "53"})["bus_quiet"] is True
    calls_before = b.session.helper_calls
    r = b.handle("module", {"action": "open", "address": "01"})
    assert r["error"] == "bus_quiet" and r["retry_after"] > 0 and r["next_step"], r
    assert b.session.helper_calls == calls_before  # refused before VCDS was touched
    clock[0] += nav.BUS_QUIET_BACKOFF_S + 1
    # the pause is over: the module is tried again
    assert b.handle("module", {"action": "open", "address": "01"}).get("error") != "bus_quiet"


def test_a_gateway_that_does_not_answer_pauses_every_read_not_only_module_opens(make_bridge, monkeypatch):
    # Live 2026-12-17: the gateway list took 36 s to say "not supported", an Auto-Scan 372 s; neither helped.
    from vcds_bridge import nav
    monkeypatch.setattr(nav.config, "PACE", 1.0)  # pauses are scaled to zero in tests
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["gateway_silent"] = True
    b = make_bridge(scenario=sc)
    assert b.handle("autoscan", {})["error"] == "no_vehicle"
    for op, args in (("autoscan", {}), ("autoscan", {"gateway_only": True}), ("module", {"action": "open", "address": "01"})):
        r = b.handle(op, args)
        assert r["error"] == "bus_quiet" and r["retry_after"] > 0 and r["next_step"] and r["committed"] is False, (op, r)


def test_a_channel_list_that_is_still_empty_is_waited_for_not_called_missing(make_bridge, monkeypatch):
    # Live 2026-12-18: right after a log the selector was open with no rows yet: "no channel 'Engine speed'".
    from vcds_bridge import config, measure
    monkeypatch.setattr(config, "PACE", 1.0)
    monkeypatch.setattr(measure, "pause", lambda s: None)
    b = make_bridge()
    listed = b.handle("measure", {"action": "channels", "address": "53"})
    loc = listed["channels"][0]["loc"]
    real, calls = measure._read_channels, []

    def lazy(sess):
        calls.append(1)
        ref, chans, page = real(sess)
        return (ref, [], page) if len(calls) < 3 else (ref, chans, page)
    monkeypatch.setattr(measure, "_read_channels", lazy)
    r = b.handle("measure", {"action": "select", "channels": [loc]})
    assert r.get("ok") and len(calls) >= 3, r


def test_a_silent_abs_or_parking_brake_gets_the_standstill_hint(make_bridge):
    # Live 2026-12-18: 03 and 53 refused diagnostics at 34-62 km/h, 4 of 4.
    for addr, hinted in (("53", True), ("17", False)):
        sc = copy.deepcopy(DEFAULT_SCENARIO)
        sc["modules"][addr]["no_response"] = True
        r = make_bridge(scenario=sc).handle("module", {"action": "open", "address": addr})
        assert r["error"] == "no_communication" and ("moving" in r.get("note", "")) is hinted, r


def test_a_selector_by_id_or_class_works_and_a_wrong_type_is_a_bad_request_not_a_crash(make_bridge):
    # Audit F12: {"id": n} crashed with internal_error, {"class": ...} was refused though a hint told agents to use it.
    b = make_bridge()
    b.handle("start", {})
    seen = b.handle("inspect", {})
    ctl = next(c for s in seen["screens"] for c in s["controls"] if c.get("kind") == "push")
    label = ctl.get("label") or ctl.get("text")
    for sel in ({"text": label, "class": "Button"}, {"text": label}):
        r = b.handle("act", {"action": "focus", "selector": sel})
        assert r.get("error") != "internal_error" and "unknown selector" not in str(r.get("message")), (sel, r)
    for sel in ({"text": 123}, {"id": "x"}, {"id": True}, {"bogus": 1}):
        assert b.handle("act", {"action": "focus", "selector": sel})["error"] == "bad_request", sel
    assert b.handle("act", {"action": "focus", "selector": {"id": 99999}})["error"] != "internal_error"


def test_change_resolve_is_reachable_from_the_command_line():
    from vcds_bridge import cli
    p = cli.build_parser() if hasattr(cli, "build_parser") else None
    src = (__import__("pathlib").Path(cli.__file__)).read_text(encoding="utf-8")
    assert '"prepare", "execute", "resolve"' in src and p is not False
