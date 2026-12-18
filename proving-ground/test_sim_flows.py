"""Bridge logic against the simulated VCDS. These prove the bridge, not a car."""
import time
from pathlib import Path
import copy

from vcds_bridge.sim import DEFAULT_SCENARIO


def test_inspect_main_lists_duplicate_autoscan_texts(make_bridge):
    b = make_bridge()
    v = b.handle("inspect", {})
    main = v["screens"][0]
    assert main["screen"] == "main"
    autos = [c for c in main["controls"] if c["text"] == "Auto-Scan"]
    assert {c["kind"] for c in autos} == {"push", "groupbox"}


def test_ambiguous_selector_is_reported(make_bridge):
    b = make_bridge()
    r = b.handle("act", {"action": "click", "selector": {"text": "S", "screen": "main"}})  # Select, SRI Reset
    assert r["error"] == "ambiguous_control"
    assert len(r["candidates"]) == 3  # and the "Select Control Module" frame
    r = b.handle("act", {"action": "click", "selector": {"text": "Auto-Scan", "kind": "push", "screen": "main"}})
    assert r["ok"] and r["now_active"]["screen"] == "autoscan"


def test_port_test_separates_adapter_from_car(make_bridge):
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["adapter"] = {"found": True, "vbat": 0.01, "vign": 0.01}
    b = make_bridge(sc)
    r = b.handle("port_test", {})
    assert r["interface_found"] is True and r["obd_power"] is False
    assert "raw_text" not in r and "usb_checked" not in r  # the overview says it; the run folder keeps it
    assert b.handle("inspect", {})["active_screen"]["screen"] == "main"


def test_modal_blocks_owner_and_is_handled(make_bridge):
    b = make_bridge()
    b.handle("act", {"action": "click", "selector": {"text": "Options", "screen": "main"}})
    b.handle("act", {"action": "click", "selector": {"text": "Test", "screen": "options"}})
    v = b.handle("inspect", {})
    assert v["active_screen"]["screen"] == "port_test_result"  # titled "Port Test" on 26.9.0
    assert next(s for s in v["screens"] if s["screen"] == "options")["controls_omitted"]
    v = b.handle("inspect", {"screen": "options"})  # a blocked window's controls only on request
    cancel = next(c for c in v["screens"][0]["controls"] if c["text"] == "Cancel")
    r = b.handle("act", {"action": "click", "ref": cancel["ref"], "snapshot_id": v["snapshot_id"]})
    assert r["error"] == "modal_blocked"
    assert b.handle("back", {})["ok"]


def test_stale_ref_is_rejected(make_bridge):
    b = make_bridge()
    v = b.handle("inspect", {})
    sel = next(c for c in v["screens"][0]["controls"] if c["text"] == "Select")
    b.handle("act", {"action": "click", "ref": sel["ref"]})  # main screen replaced
    r = b.handle("act", {"action": "click", "ref": sel["ref"], "snapshot_id": v["snapshot_id"]})
    assert r["error"] == "stale_view"


def test_autoscan_saves_verifies_and_parses(make_bridge):
    b = make_bridge()
    r = b.handle("autoscan", {})
    assert r["ok"] and r["source"] == "export_file" and r["complete"]
    assert r["export_matches_screen"] is True
    assert "53" in r["modules"] and r["modules"]["53"]["fault_count"] == 1
    assert r["vin_redacted"].startswith("WAU") and "*" in r["vin_redacted"]
    assert "screen_lines" not in r  # bookkeeping stays out of a good answer


def test_autoscan_keeps_a_cut_short_fault_list_visible(make_bridge):
    # Review 2026-12-11: scan.py dropped the declared count, so 3 of 5 read faults looked like 3 faults.
    from vcds_bridge.report import autoscan_overview, module_state
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["modules"]["01"]["faults"] = "5 Faults Found:\n" + "".join(
        f"0{n}123 - Sensor {n}\n            008 - Implausible Signal - Intermittent\n" for n in range(3))
    r = make_bridge(sc).handle("autoscan", {})
    m = r["modules"]["01"]
    assert (m["fault_count"], m["declared_count"], m["complete"]) == (3, 5, False)
    assert module_state(m) == "partial"
    assert "3 of 5 (list cut short)" in autoscan_overview(r)


def test_read_faults_with_freeze_frame(make_bridge):
    b = make_bridge()
    r = b.handle("module", {"action": "faults", "address": "53"})
    f = r["faults"][0]
    assert f["code"] == "03228" and "Intermittent" in f["status"]
    assert f["freeze_frame"]["Voltage terminal 30"] == "12.2 V"


def test_no_communication_branch(make_bridge):
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["modules"]["53"]["no_response"] = True
    b = make_bridge(sc)
    r = b.handle("module", {"action": "faults", "address": "53"})
    assert r["error"] == "no_communication" and r["next_step"]


def test_no_vehicle_on_autoscan_without_power(make_bridge):
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["adapter"]["vbat"] = 0.0
    b = make_bridge(sc)
    assert b.handle("autoscan", {})["error"] == "no_vehicle"


def test_measure_channels_select_snapshot_and_log(make_bridge):
    # Real 26.9.0: channels live in a separate selector window with a checkbox list (Info1, Info2, Loc.).
    b = make_bridge()
    ch = b.handle("measure", {"action": "channels", "address": "53"})
    assert ch["ok"], ch
    assert ch["complete"] and ch["total"] == 4 and ch["duplicates"] == [] and ch["selected"] == []
    assert ch["channels"][2] == {"index": 2, "name": "Brake pad thickness left", "loc": "003-1", "checked": False}
    sel = b.handle("measure", {"action": "select", "channels": ["003-1", "Parking brake switch"]})
    assert sel["ok"] and sel["selected"] == ["003-1", "004-1"], sel
    snap = b.handle("measure", {"action": "snapshot"})
    assert [r[0] for r in snap["tables"][0]["rows"]] == ["Brake pad thickness left", "Parking brake switch"]
    log = b.handle("measure", {"action": "log", "seconds": 0.1})
    assert log["ok"] and log["sample_count"] == 5
    assert log["channel_names"] == ["Brake pad thickness left", "Parking brake switch"]


def test_measure_select_refuses_more_than_twelve_and_unknown_channels(make_bridge):
    b = make_bridge()
    b.handle("measure", {"action": "channels", "address": "53"})
    assert b.handle("measure", {"action": "select", "channels": ["001-1"] * 13})["error"] == "bad_request"
    assert b.handle("measure", {"action": "select", "channels": ["999-9"]})["error"] == "not_found"


def test_amv_selector_window_is_read_and_its_clear_only_clears_the_filter(make_bridge):
    b = make_bridge()
    b.handle("measure", {"action": "channels", "address": "53"})
    v = b.handle("inspect", {})
    sel = next(s for s in v["screens"] if s["screen"] == "amv_selector")
    assert sel["risk"] == "read"
    risks = {c["text"]: c["risk"] for s in v["screens"] for c in s["controls"] if c["kind"] == "push"}
    assert risks["Clear"] == "navigate" and risks["Clear DTCs"] == "clear_codes"


def test_write_buttons_are_blocked_without_approval(make_bridge):
    b = make_bridge()
    b.handle("module", {"action": "open", "address": "53"})
    b.handle("act", {"action": "click", "selector": {"text": "Coding - 07", "screen": "controller"}})
    r = b.handle("act", {"action": "click", "selector": {"text": "Do It!", "screen": "coding"}})
    assert r["error"] == "approval_required"
    # key and mouse on a write screen are blocked too
    v = b.handle("inspect", {"screen": "coding"})
    edit = next(c for c in v["screens"][0]["controls"] if c["kind"] == "edit")
    assert b.handle("act", {"action": "key", "ref": edit["ref"], "vk": 13})["error"] == "approval_required"
    assert b.handle("act", {"action": "mouse", "ref": edit["ref"], "x": 5, "y": 5})["error"] == "approval_required"
    assert b.vcds.commits == []


def test_clear_codes_needs_user_confirmation(make_bridge):
    b = make_bridge()
    assert b.handle("clear_codes", {"address": "53"})["error"] == "approval_required"
    b.handle("module", {"action": "open", "address": "53"})
    b.handle("act", {"action": "click", "selector": {"text": "Fault Codes - 02"}})
    r = b.handle("act", {"action": "click", "selector": {"text": "Clear Codes - 05"}})
    assert r["error"] == "approval_required" and r["risk"] == "clear_codes"
    b.handle("back", {})
    r = b.handle("clear_codes", {"address": "53", "user_confirmed": True})
    assert r["ok"] and r["before"] == 1 and r["after"] == 0
    assert b.vcds.commits == [{"op": "clear_codes", "address": "53"}]


def test_command_and_key_cannot_bypass_the_gate(make_bridge):
    b = make_bridge()
    b.handle("module", {"action": "open", "address": "53"})
    b.handle("act", {"action": "click", "selector": {"text": "Fault Codes - 02"}})
    v = b.handle("inspect", {"screen": "fault_codes"})
    ctrls = v["screens"][0]["controls"]
    clear = next(c for c in ctrls if c["text"] == "Clear Codes - 05")
    edit = next(c for c in ctrls if c["kind"] == "edit")
    r = b.handle("act", {"action": "command", "ref": edit["ref"], "id": clear["id"]})
    assert r["error"] == "approval_required"
    # Enter on any control of a screen whose riskiest button clears codes
    assert b.handle("act", {"action": "key", "ref": edit["ref"], "vk": 13})["error"] == "approval_required"
    # Enter on the "Are you sure?" dialog is a commit too
    b.handle("back", {})
    b.handle("module", {"action": "open", "address": "53"})
    b.handle("act", {"action": "click", "selector": {"text": "Coding - 07"}})
    v = b.handle("inspect", {"screen": "coding"})
    doit = next(c for c in v["screens"][0]["controls"] if c["text"] == "Do It!")
    assert b.handle("act", {"action": "command", "ref": doit["ref"], "id": doit["id"]})["error"] == "approval_required"
    assert b.vcds.commits == []


def test_artifact_paths_are_confined(make_bridge, tmp_path):
    b = make_bridge()
    evil = tmp_path / "runs-evil"
    evil.mkdir()
    (evil / "x.txt").write_text("secret")
    assert b.handle("artifact", {"path": str(evil / "x.txt")})["error"] == "bad_request"
    assert b.handle("artifact", {"path": str(tmp_path / "runs" / ".." / "runs-evil" / "x.txt")})["error"] == "bad_request"


def test_command_id_truncation_and_unknown_ids_fail_closed(make_bridge):
    b = make_bridge()
    b.handle("module", {"action": "open", "address": "53"})
    b.handle("act", {"action": "click", "selector": {"text": "Coding - 07"}})
    v = b.handle("inspect", {"screen": "coding"})
    ctrls = v["screens"][0]["controls"]
    doit = next(c for c in ctrls if c["text"] == "Do It!")
    edit = next(c for c in ctrls if c["kind"] == "edit")
    assert b.handle("act", {"action": "command", "ref": edit["ref"], "id": 0x10000 + doit["id"]})["error"] == "bad_request"
    assert b.handle("act", {"action": "command", "ref": edit["ref"]})["error"] == "bad_request"
    assert b.handle("act", {"action": "command", "ref": edit["ref"], "id": 0xFFFE})["error"] == "approval_required"
    assert b.vcds.commits == []


def test_sim_screenshot_writes_real_png_without_z_drive_leak(make_bridge, monkeypatch, tmp_path):
    from pathlib import Path
    work = tmp_path / "cwd"
    work.mkdir()
    monkeypatch.chdir(work)
    b = make_bridge()
    r = b.handle("screenshot", {})
    assert r["ok"]
    png = Path(r["path"])
    assert png.is_file() and png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert list(work.iterdir()) == []


def test_invalid_inputs_return_structured_errors(make_bridge, tmp_path):
    b = make_bridge()
    assert b.handle("module", {"action": "open", "address": "ZZ"})["error"] == "bad_request"
    assert b.handle("module", {"action": "open"})["error"] == "bad_request"
    assert b.handle("screenshot", {"ref": "not-a-ref"})["error"] == "bad_request"
    assert b.handle("artifact", {"path": str(tmp_path / "runs" / "missing.txt")})["error"] == "not_found"


def test_settle_returns_early_once_the_screen_has_changed(make_bridge, monkeypatch):
    from vcds_bridge import config
    monkeypatch.setattr(config, "PACE", 1.0)
    monkeypatch.setattr("vcds_bridge.session.pause", lambda s: None)
    b = make_bridge()
    b.handle("start", {})
    t = time.time()
    r = b.session.press("Options", screen="main", settle=5)
    assert r["now_active"]["screen"] == "options"
    assert time.time() - t < 2  # 5 s is a ceiling, not a fixed wait


def test_start_replaces_a_session_whose_vcds_died(make_bridge):
    b = make_bridge()
    b.vcds.windows.clear()  # VCDS.EXE gone, helper still alive
    assert b.handle("status", {})["vcds_running"] is False
    r = b.handle("start", {})
    assert r["ok"] and not r.get("already_running")
    assert b.handle("inspect", {})["active_screen"]["screen"] == "main"


def test_session_log_viewer_after_autoscan_save_does_not_block_navigation(make_bridge):
    b = make_bridge()
    assert b.handle("autoscan", {})["ok"]
    v = b.handle("inspect", {})
    assert v["active_screen"]["screen"] == "main"
    assert any(s["screen"] == "session_log" for s in v["screens"])
    # someone pressed Done, Close: the bridge answers the prompt with No and keeps the log
    assert b.handle("act", {"action": "click", "selector": {"text": "Done, Close", "screen": "session_log"}})["ok"]
    assert b.handle("inspect", {})["active_screen"]["screen"] == "session_log_close"
    assert b.handle("back", {})["ok"]
    v = b.handle("inspect", {})
    assert v["active_screen"]["screen"] == "main" and any(s["screen"] == "session_log" for s in v["screens"])
    assert b.vcds.commits == []


def test_second_autoscan_reports_only_its_own_scan(make_bridge):
    b = make_bridge()
    first = b.handle("autoscan", {})
    b.vcds.faults["53"] = "No fault code found."
    second = b.handle("autoscan", {})
    assert second["ok"] and second["export_matches_screen"] is True
    assert first["modules"]["53"]["fault_count"] == 1 and second["modules"]["53"]["fault_count"] == 0
    assert second["fault_total"] == 0
    # ANSI export decoded as cp1252, not mangled to U+FFFD
    assert "\ufffd" not in Path(second["raw_file"]).read_text() and "\u00b0C" in Path(second["raw_file"]).read_text()


def test_faults_wait_until_the_controller_has_enabled_its_functions(make_bridge):
    # Live 4F: the controller screen appears, then its buttons stay disabled for seconds while VCDS connects.
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["controller_init_calls"] = 6
    b = make_bridge(scenario=sc)
    r = b.handle("module", {"action": "faults", "address": "53"})
    assert r["ok"], r
    assert len(r["faults"]) == 1


def test_unreachable_module_while_vcds_is_busy_reports_no_communication(make_bridge):
    # Live 4F, address 08: VCDS blocks its UI thread for ~10 s retrying, then says "No Response".
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["connect_busy_calls"] = 6
    sc["modules"]["08"] = {"name": "Auto HVAC", "no_response": True}
    b = make_bridge(scenario=sc)
    r = b.handle("module", {"action": "faults", "address": "08"})
    assert r["error"] == "no_communication", r
    assert b.handle("inspect", {})["active_screen"]["screen"] == "select_module"  # message answered


def test_actions_on_a_busy_vcds_are_refused_not_guessed(make_bridge):
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["connect_busy_calls"] = 50
    sc["modules"]["08"] = {"name": "Auto HVAC", "no_response": True}
    b = make_bridge(scenario=sc)
    assert b.handle("act", {"action": "click", "selector": {"text": "Select"}})["ok"]
    sel = b.handle("inspect", {})["active_screen"]
    assert b.handle("act", {"action": "set_text", "text": "08",
                            "selector": {"kind": "edit", "screen": sel["screen"]}})["ok"]
    assert b.handle("act", {"action": "click", "selector": {"text": "Go!"}})["ok"]
    v = b.handle("inspect", {})
    assert v["active_screen"]["screen"] == "busy" and v["active_screen"]["risk"] == "unknown"
    ref = next(c["ref"] for s in v["screens"] for c in s["controls"] if c["kind"] == "push")
    r = b.handle("act", {"action": "click", "ref": ref, "snapshot_id": v["snapshot_id"]})
    assert r["error"] == "vcds_busy", r


def test_time_vcds_spends_busy_does_not_count_against_a_flow_wait(make_bridge, monkeypatch):
    # Live 4F: Select blocked VCDS for 30.2 s, longer than the 20 s wait for the Select screen.
    import types
    from vcds_bridge import session as sess_mod
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["select_busy_calls"] = 80  # about 40 s on the fake clock below
    b = make_bridge(scenario=sc)
    clock = [time.time()]

    def tick():  # every clock read is half a second later, as live polling is
        clock[0] += 0.5
        return clock[0]
    monkeypatch.setattr(sess_mod, "time", types.SimpleNamespace(time=tick, monotonic=tick))
    r = b.handle("module", {"action": "open", "address": "53"})
    assert r["ok"], r


def test_a_lost_select_click_is_clicked_once_more(make_bridge, monkeypatch):
    # Live 2026-12-08: VCDS just started on the user's screen ignored the first Select; the flow waited 35 s.
    import types
    from vcds_bridge import session as sess_mod
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["select_clicks_lost"] = 1
    b = make_bridge(scenario=sc)
    clock = [time.time()]

    def tick():
        clock[0] += 0.5
        return clock[0]
    monkeypatch.setattr(sess_mod, "time", types.SimpleNamespace(time=tick, monotonic=tick))
    r = b.handle("module", {"action": "open", "address": "53"})
    assert r["ok"], r
    assert b.vcds.select_clicks_seen == 1


def test_an_auto_scan_running_in_vcds_is_not_backed_out_of(make_bridge):
    # Live 2026-12-08: after the daemon was killed mid-scan, VCDS went on scanning on its own; each module's
    # window carries "ESC = Stop Auto-Run". A new call must not close that module.
    from vcds_bridge.sim import B, Win
    b = make_bridge()
    assert b.handle("status", {})["ok"]
    clicked = []
    main = b.vcds.windows[-1]
    b.vcds.push(Win("VCDS Release 26.9.0: 42-Door Elect, Driver,  Open Controller",
                    [B("Close Controller, Go Back - 06", lambda: clicked.append("close")),
                     B("ESC = Stop Auto-Run", lambda: clicked.append("stop"))], owner=main.hwnd))
    r = b.handle("module", {"action": "faults", "address": "01"})
    assert r["error"] == "scan_running" and "Wait 1-2 minutes" in r["next_step"], r
    assert clicked == []


def test_a_bad_log_length_is_refused_before_vcds_is_touched(make_bridge):
    # Live 2026-12-08: seconds=-5 opened module 01 and live data, then was refused.
    b = make_bridge()
    r = b.handle("measure", {"action": "log", "address": "01", "seconds": -5})
    assert r["error"] == "bad_request", r
    assert b.vcds.controller_opens == []


def test_an_auto_scan_between_modules_or_on_fault_codes_is_not_backed_out_of(make_bridge):
    # Live 2026-12-08: mid-scan VCDS showed a module's Fault Codes (no Stop Auto-Run), then its own window with
    # Stop and Close enabled. The bridge clicked Done, Go Back and then Close: the scan stopped at 53 s.
    from vcds_bridge.sim import B, Win
    for stack in ("fault_codes", "autoscan_with_stop"):
        b = make_bridge()
        assert b.handle("status", {})["ok"]
        clicked = []
        main = b.vcds.windows[-1]
        main.enabled = False
        scan = b.vcds.push(Win("VCDS:  Auto-Scan", [B("&Start", enabled=False), B("S&top"),
                                                   B("&Close", lambda c=clicked: c.append("close"))], owner=main.hwnd))
        if stack == "fault_codes":
            scan.enabled = False
            b.vcds.push(Win("VCDS Release 26.9.0: 09-Cent. Elect.,  Fault Codes",
                            [B("Done, &Go Back", lambda c=clicked: c.append("done"))], owner=scan.hwnd))
        r = b.handle("module", {"action": "faults", "address": "01"})
        assert r["error"] == "scan_running", (stack, r)
        assert clicked == [], stack


def test_a_silent_module_after_a_slow_module_list_is_called_a_quiet_bus(make_bridge, monkeypatch):
    # Live 2026-12-08: bus asleep with the ignition on; the list took 33 s, then "No Response from Controller!".
    import types
    from vcds_bridge import session as sess_mod
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["select_busy_calls"] = 60  # about 30 s on the fake clock below
    sc["modules"]["53"]["no_response"] = True
    b = make_bridge(scenario=sc)
    clock = [time.time()]

    def tick():
        clock[0] += 0.5
        return clock[0]
    monkeypatch.setattr(sess_mod, "time", types.SimpleNamespace(time=tick, monotonic=tick, sleep=lambda s: None))
    from vcds_bridge import nav
    monkeypatch.setattr(nav, "time", types.SimpleNamespace(time=tick, monotonic=tick, sleep=lambda s: None))
    r = b.handle("module", {"action": "open", "address": "53"})
    assert r["error"] == "no_communication" and r.get("bus_quiet") is True, r


def test_a_silent_module_after_a_quick_module_list_is_only_that_module(make_bridge):
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["modules"]["53"]["no_response"] = True
    r = make_bridge(scenario=sc).handle("module", {"action": "open", "address": "53"})
    assert r["error"] == "no_communication" and "bus_quiet" not in r, r


def test_a_button_named_like_the_frame_around_it_is_not_ambiguous(make_bridge):
    # Live 2026-12-08: act click text "Auto-Scan" on the main screen gave ambiguous_control (button + group box).
    b = make_bridge()
    r = b.handle("act", {"action": "click", "selector": {"text": "Auto-Scan", "screen": "main"}})
    assert r["ok"] and r["target"]["text"] == "Auto-Scan", r


def test_the_bridges_own_scan_cleanup_is_never_refused_as_a_running_scan(make_bridge, monkeypatch):
    # Review 2026-12-10: Stop can still be enabled when the bridge backs out of its own scan screen.
    from vcds_bridge import scan
    seen = []
    real = scan.go_main

    def spy(sess, *a, **kw):
        seen.append(kw.get("abort", False))
        return real(sess, *a, **kw)
    monkeypatch.setattr(scan, "go_main", spy)
    b = make_bridge()
    assert b.handle("autoscan", {})["ok"]
    assert seen[0] is False and seen[-1] is True, seen  # checks before it starts, backs out of its own at the end


def test_controller_still_initialising_is_not_reported_as_open(make_bridge):
    # Live 4F, address 01: "CAN init..." with buttons enabled, then "No Response from Controller!".
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["modules"]["01"]["drops_during_init"] = True
    b = make_bridge(scenario=sc)
    r = b.handle("module", {"action": "open", "address": "01"})
    assert r.get("error") == "no_communication", r


def test_autoscan_where_no_module_answers_is_an_error_not_an_empty_success(make_bridge):
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["gateway_silent"] = True
    b = make_bridge(scenario=sc)
    r = b.handle("autoscan", {})
    assert r["error"] == "no_vehicle", r
    assert "Function not supported by the gateway." in r["message"] and r["raw_file"]


def test_fault_read_waits_for_its_own_button_and_reports_a_late_no_response(make_bridge):
    # Live 4F, address 08: "Fault Codes - 02" was clicked while disabled, then VCDS said "No Response".
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["modules"]["08"] = {"name": "Auto HVAC", "fails_after_open": True}
    b = make_bridge(scenario=sc)
    r = b.handle("module", {"action": "faults", "address": "08"})
    assert r.get("error") == "no_communication", r


def test_back_from_amv_passes_the_modeless_selector_and_a_no_response_message(make_bridge):
    # Live 4F: 53 dropped while AMV was open; "No Response" sat over AMV under the always-on-top selector.
    b = make_bridge()
    assert b.handle("measure", {"action": "channels", "address": "53"})["ok"]
    amv = next(w for w in b.vcds.windows if "Advanced Measuring" in w.title)
    b.vcds.message("No Response from Controller!", amv.hwnd)
    b.vcds.windows.insert(0, b.vcds.windows.pop(next(i for i, w in enumerate(b.vcds.windows)
                                                       if w.title.startswith("<- Click"))))
    r = b.handle("back", {})
    assert r["ok"], r
    assert b.handle("inspect", {})["active_screen"]["screen"] == "main"


def test_second_measure_log_reports_only_its_own_samples(make_bridge):
    # Ross-Tech: a reused log file name gets the new data appended; the bridge must not mix runs.
    b = make_bridge()
    b.handle("measure", {"action": "channels", "address": "53"})
    b.handle("measure", {"action": "select", "channels": ["001-1", "003-1"]})
    first = b.handle("measure", {"action": "log", "seconds": 0.1})
    second = b.handle("measure", {"action": "log", "seconds": 0.1})
    assert first["ok"] and second["ok"], second
    assert first["export_file"] == second["export_file"]
    assert second["sample_count"] == 5


def test_measuring_blocks_pairs_values_with_their_labels(make_bridge):
    b = make_bridge()
    r = b.handle("measure", {"action": "blocks", "address": "53", "groups": ["1", "003"]})
    assert r["ok"], r
    assert r["mode_proof"] == "Switch To Basic Settings"
    g1, g3 = r["groups"]
    assert (g1["group"], g1["title"], g3["group"]) == ("001", "General", "003")
    assert g1["fields"][2] == {"field": 3, "label": "Maximum ECD Deceleration", "value": "8.00 m/s^2"}
    assert [f["value"] for f in g3["fields"]] == ["0.000 A", "0.000 A", "0.0", "0.0"]
    assert g3["fields"][0]["label"] == "Shut-Off Current Left (Calculated)"


def test_measuring_blocks_reopens_the_window_because_go_works_once(make_bridge):
    # Live 26.9.0: after a row's Go!, typing a new group does not enable Go! again; a stale field would lie.
    b = make_bridge()
    assert b.handle("measure", {"action": "blocks", "address": "53", "groups": ["001"]})["ok"]
    r = b.handle("measure", {"action": "blocks", "address": "53", "groups": ["003"]})
    assert r["ok"], r
    assert r["groups"][0]["fields"][0]["value"] == "0.000 A"


def test_measuring_blocks_validates_groups_and_never_presses_in_basic_settings_mode(make_bridge):
    b = make_bridge()
    assert b.handle("measure", {"action": "blocks", "address": "53", "groups": []})["error"] == "bad_request"
    assert b.handle("measure", {"action": "blocks", "address": "53",
                                "groups": ["1", "2", "3", "4"]})["error"] == "bad_request"
    assert b.handle("measure", {"action": "blocks", "address": "53", "groups": ["256"]})["error"] == "bad_request"
    orig = b.vcds.mb_screen

    def bs_mode(a):  # the shared window without the toggle that proves read mode
        w = orig(a)
        w.controls = [c for c in w.controls if c.text != "Switch To Basic Settings"]
        return w
    b.vcds.mb_screen = bs_mode
    r = b.handle("measure", {"action": "blocks", "address": "53", "groups": ["001"]})
    assert r["error"] == "unsupported", r
    assert b.vcds.commits == []
