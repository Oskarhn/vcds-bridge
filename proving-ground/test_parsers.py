import json
from pathlib import Path

import pytest

from vcds_bridge.parsers import (_power_lost, battery_assessment, parse_autoscan, parse_faults, parse_measure_csv,
                                 parse_port_test)

FIX = Path(__file__).parent / "fixtures"


# Mutation testing 2026-12-11 (mutmut on parsers.py): the battery and power-loss thresholds survived every
# mutant (< vs <=, 9.0 vs 10.0). Each edge is pinned here, on both sides.
@pytest.mark.parametrize("vbat,state", [(None, None), (8.99, None), (9.0, "very_low"), (11.49, "very_low"),
                                        (11.5, "low"), (11.99, "low"), (12.0, "ok"), (14.4, "ok")])
def test_battery_state_at_each_threshold(vbat, state):
    r = battery_assessment(vbat)
    assert r.get("battery") == state
    if state in ("low", "very_low"):
        assert f"{vbat:.1f} V" in r["battery_note"]
    assert ("charger" in r.get("battery_note", "")) == (state in ("low", "very_low"))


@pytest.mark.parametrize("start,end,line,cause", [
    (13.8, 0.0, "VBatt start/end: 13.8V/0.0V. VIgn 0.0V", "lost the car"),
    (13.8, 8.99, "VBatt start/end: 13.8V/8.99V", "lost the car"),
    (13.8, 9.0, "VBatt start/end: 13.8V/9.0V", None),
    (9.0, 0.0, "VBatt start/end: 9.0V/0.0V", "lost the car"),
    (8.99, 0.0, "VBatt start/end: 8.99V/0.0V", None),
    (13.8, 13.6, "VBatt start/end: 13.8V/13.6V. VIgn 8.9V", "ignition was off"),
    (13.8, 13.6, "VBatt start/end: 13.8V/13.6V. VIgn: 9.0V", None),
    (8.9, 13.6, "VBatt start/end: 8.9V/13.6V. VIgn 0.0V", None),
    (None, 0.0, "VBatt start/end: ?/0.0V", None),
])
def test_power_lost_only_when_it_really_went(start, end, line, cause):
    r = _power_lost(start, end, line)
    assert bool(r) == bool(cause)
    if cause:
        assert r["power_lost"] is True and cause in r["power_note"] and "scan again" in r["power_note"]


def test_port_test_real_dialog_without_car():
    r = parse_port_test((FIX / "port_test_no_car.txt").read_text())
    assert r["interface_found"] and r["interface_type"] == "HEX-V2"
    assert r["obd_power"] is False and r["ignition_on"] is False
    assert r["k1"] == "NO POWER" and r["vbat_v"] == 0.01


def test_autoscan_mqb_epb_in_abs():
    r = parse_autoscan((FIX / "autoscan_mqb_synthetic.txt").read_text())
    assert r["complete"] and r["end"]["vbatt_start"] == 12.5
    assert r["chassis"] == "8V (5Q0)" and r["vin"] == "WAUZZZ8V0JA000000"
    assert len(r["status_list"]) == 9 and "53" not in r["modules"]
    abs_ = r["modules"]["03"]
    assert abs_["faults"]["declared_count"] == 2 and abs_["faults"]["complete"]
    f = abs_["faults"]["faults"][0]
    assert f["code"] == "C10E900" and "Confirmed" in f["status"]
    assert f["freeze_frame"]["Parking brake motor current left"] == "0.0 A"
    assert abs_["identification"]["Component"].startswith("ESC")
    assert r["modules"]["5F"]["reachable"] is False
    assert r["modules"]["01"]["faults"]["no_faults_reported"] is True


def test_kwp_fault_with_inline_status():
    r = parse_faults((FIX / "faults_kwp_synthetic.txt").read_text())
    f = r["faults"][0]
    assert f["code"] == "00532" and f["symptom"]["code"] == "07-10"
    assert "Intermittent" in f["status"] and f["freeze_frame"]["RPM"] == "0 /min"


def test_incomplete_autoscan_is_flagged():
    text = (FIX / "autoscan_mqb_synthetic.txt").read_text().split("End---")[0]
    assert parse_autoscan(text)["complete"] is False


def test_fault_count_mismatch_is_flagged():
    r = parse_faults("3 Faults Found:\n01314 - Engine Control Module\n  49-10 - No Communications - Intermittent\n")
    assert r["complete"] is False and r["declared_count"] == 3


def test_measure_csv_pairs_values_with_their_time():
    r = parse_measure_csv((FIX / "amv_log_synthetic.csv").read_text())
    assert r["ok"] and r["sample_count"] == 4
    assert [c["unit"] for c in r["channels"]] == ["A", "A", "mm"]
    v = r["samples"][2]["values"]["Parking brake motor current left"]
    assert v == {"raw": "4.80", "value": 4.8, "t": 0.5}
    assert r["samples"][2]["marker"] == "1"


def test_measure_csv_without_header_is_incomplete():
    assert parse_measure_csv("just,some\nrandom,text\n")["error"] == "incomplete_data"


def test_port_test_adapter_on_usb_without_car():
    from vcds_bridge.parsers import parse_port_test
    r = parse_port_test((FIX / "port_test_adapter_no_car.txt").read_text())
    assert r["interface_found"] is True and r["obd_power"] is False
    assert r["vbat_v"] == 0.0 and r["ignition_on"] is False
    assert r["k1"] == "NO POWER" and r["can"] == "Testing"


def test_port_test_window_is_a_read_screen():
    from vcds_bridge.screens import classify_window
    assert classify_window("VCDS Release 26.9.0:  Port Test", ["", "OK", "Port Status: OK"]) == ("port_test_result", "read")


def test_titled_message_box_is_classified_and_unknown_dialog_fails_closed():
    from vcds_bridge.screens import Control, Screen, classify_window, control_risk
    assert classify_window("VCDS: Interface Check", ["OK"], control_kinds=["static", "push", "static"]) == (
        "message", "navigate")
    # A custom dialog with an Edit field must NOT be treated as a plain message box.
    assert classify_window("VCDS: Custom Flash", ["OK", "Cancel"], control_kinds=["static", "edit", "push", "push"]) == (
        "unknown", "unknown")
    # Titled confirmation dialogs still gate OK/Yes as write.
    btn = Control(hwnd=10, window=1, cls="Button", text="Yes", id=6, visible=True, enabled=True,
                  rect=[0, 0, 50, 20], kind="push")
    scr = Screen(hwnd=1, title="VCDS: Confirm", screen_id="message", risk="navigate", owner=0, enabled=True,
                 modal_over=None, controls=[btn], message_text="Are you sure you want to reset coding?")
    assert control_risk(scr, btn) == "write"


def test_shared_meas_blocks_window_is_write_in_basic_settings_mode():
    # Seen live on 53-Parking Brake (A6 4F): one window, two modes; the toggle button tells them apart.
    from vcds_bridge.screens import classify_window
    title = "VCDS Release 26.9.0: 53-Parking Brake,  Measuring Blocks / Basic Settings"
    assert classify_window(title, ["Go!", "ON/OFF/Next", "Switch to Meas. Blocks"]) == ("basic_settings", "write")
    assert classify_window(title, ["Go!", "Switch to Basic Settings"]) == ("measuring_blocks", "read")
    assert classify_window(title, ["Go!"]) == ("basic_settings", "write")  # mode unknown: fail closed
    assert classify_window("VCDS Release 26.9.0: 53-Parking Brake,  Recode Module", ["Do It!"])[1] == "write"


def test_titled_yes_no_dialog_stays_unknown():
    from vcds_bridge.screens import classify_window
    kinds = ["static", "push", "push"]
    assert classify_window("VCDS", ["Yes", "No"], control_kinds=kinds) == ("unknown", "unknown")
    assert classify_window("VCDS", ["OK", "Cancel"], control_kinds=kinds) == ("message", "navigate")


def test_session_log_window_and_its_close_prompt_are_classified_narrowly():
    from vcds_bridge.screens import classify_window
    # Real 26.9.0: Auto-Scan Save opens "Session Log"; Done, Close asks this titled Yes/No question.
    kinds = ["static", "static", "push", "push"]
    q = "Do you really want to permanently close the session log?"
    assert classify_window("VCDS", ["Yes", "No"], control_kinds=kinds, message=q) == ("session_log_close", "navigate")
    assert classify_window("VCDS", ["Yes", "No"], control_kinds=kinds, message="Start basic setting?")[1] == "unknown"
    assert classify_window("VCDS", ["Yes", "Continue"], control_kinds=kinds, message=q)[1] == "unknown"
    assert classify_window("VCDS", ["Yes", "No"], control_kinds=kinds + ["edit"], message=q)[1] == "unknown"
    assert classify_window("Session Log", ["Done, Close", "View/Print", "Show Location"],
                           control_kinds=["push"] * 3) == ("session_log", "read")


def test_vins_are_redacted_everywhere_in_agent_output():
    from vcds_bridge.parsers import redact_vins
    vin = "WAUZZZ8K0AA000000"
    out = redact_vins({"title": f"VCDS:  Auto-Scan - {vin}", "rows": [[f".\\Logs\\Log-{vin}-1km.txt"]], "n": 3,
                       "coding": "0000172", "part": "8K0907801H", "hex": "0A1B2C3D4E5F60718"})
    flat = json.dumps(out)
    assert vin not in flat and "WAU********000***" in flat
    assert out["coding"] == "0000172" and out["part"] == "8K0907801H" and out["n"] == 3


def test_appended_session_log_keeps_only_the_last_scan():
    # VCDS appends every Auto-Scan of the same VIN+km to one Log file; older scans must not leak in.
    from vcds_bridge.parsers import last_scan
    one = (FIX / "autoscan_mqb_synthetic.txt").read_text()
    old = one.replace("10:12:41", "09:00:00").replace("03 Brakes", "03 OLDBRAKES")
    both = old + "\n" + one
    assert last_scan(both) == one.strip("\n")
    assert last_scan(one) == one.strip("\n")
    assert parse_autoscan(last_scan(both)) == parse_autoscan(one)


def test_empty_controller_field_does_not_borrow_the_next_label():
    # Live 4F while "CAN init...": labels are separate statics and the values are still empty.
    from vcds_bridge.flows import controller_info
    from vcds_bridge.screens import Control, Screen
    texts = ["VAG Number:", "Component:", "Soft. Coding:", "Shop #:"]
    ctl = [Control(hwnd=i, window=1, cls="Static", text=t, id=i, visible=True, enabled=True, rect=[0, 0, 1, 1],
                   kind="static") for i, t in enumerate(texts)]
    info = controller_info(Screen(1, "x", "controller", "navigate", 0, True, None, ctl))
    assert info["controller_fields"] == {}


def test_amv_selector_needs_its_exact_shape():
    from vcds_bridge.screens import classify_window
    t = "<- Click for Expand, Selection Save/Load"
    kinds = ["edit", "listview", "sysheader32", "push"]
    assert classify_window(t, ["Clear"], control_kinds=kinds) == ("amv_selector", "read")
    assert classify_window(t, ["Clear", "Do It!"], control_kinds=kinds + ["push"])[1] == "unknown"


def test_untitled_log_dialog_is_recognised_by_its_buttons():
    # Real 26.9.0 AMV Log dialog has no title; Ross-Tech: every button only writes a local CSV.
    from vcds_bridge.screens import classify_window
    kinds = ["push", "push", "push", "push", "edit", "static", "static"]
    assert classify_window("", ["Done, Close", "Start", "Marker", "Browse"], control_kinds=kinds) == ("log", "read")
    assert classify_window("", ["Done, Close", "Stop", "Marker", "Browse"], control_kinds=kinds) == ("log", "read")
    assert classify_window("", ["Done, Close", "Start", "Do It!"], control_kinds=kinds)[1] == "unknown"


def test_real_advmb_log_names_units_and_first_sample():
    # Real 26.9.0 AMV log (4F EPB, redacted): header row, then a STAMP row with the channel names,
    # then a unit row, then data. The unit row is not a sample.
    text = (FIX / "amv_log_4f_epb_advmb.csv").read_text(encoding="cp1252")
    r = parse_measure_csv(text)
    assert r["ok"]
    assert r["channel_names"][:2] == ["Internal Battery - Voltage", "Operating Button"]
    assert [c["unit"] for c in r["channels"][:3]] == ["V", "", "°C"]
    assert r["channels"][0]["field"] == "Group 2 - Field 0"
    first = r["samples"][0]["values"]
    assert first["Internal Battery - Voltage"] == {"raw": "13.15", "value": 13.15, "t": 0.07}
    assert first["Operating Button"]["raw"] == "Not Oper."
    assert r["sample_count"] == sum(1 for ln in text.splitlines()[7:] if ln.strip())


def test_set_readiness_on_the_read_only_readiness_screen_is_write():
    # Live 01-Engine (4F): Readiness is a read screen, but [Set Readiness] starts Ross-Tech's guided
    # readiness script for the engine. Save on the same screen only writes a local file.
    from vcds_bridge.screens import Control, Screen, control_risk

    def btn(text):
        return Control(hwnd=10, window=1, cls="Button", text=text, id=6, visible=True, enabled=True,
                       rect=[0, 0, 50, 20], kind="push")
    scr = Screen(hwnd=1, title="VCDS Release 26.9.0: 01-Engine,  View Readiness -- 06E-910-559-BKH",
                 screen_id="readiness", risk="read", owner=0, enabled=True, modal_over=None, controls=[])
    assert control_risk(scr, btn("Set Readiness")) == "write"
    assert control_risk(scr, btn("Save")) == "navigate"


def test_unknown_button_on_a_read_screen_fails_closed():
    # Set Readiness showed the old default (any button on a read screen = navigation) was unsafe.
    from vcds_bridge.screens import Control, Screen, control_risk

    def risk(screen_id, text, screen_risk="read"):
        b = Control(hwnd=10, window=1, cls="Button", text=text, id=6, visible=True, enabled=True,
                    rect=[0, 0, 50, 20], kind="push")
        s = Screen(hwnd=1, title="t", screen_id=screen_id, risk=screen_risk, owner=0, enabled=True,
                   modal_over=None, controls=[b])
        return control_risk(s, b)
    assert risk("readiness", "Run Script") == "write"
    assert risk("advanced_id", "Flash") == "write"
    assert risk("main", "SRI &Reset") == "navigate"  # opens the SRI screen; its commit is gated there
    for t in ("Save", "Copy", "Graph", "Log", "Up", "Dn", "Go!", "Add to Log", "Marker", "Browse"):
        assert risk("measuring_blocks", t) == "navigate", t
    assert risk("autoscan", "Clear") == "navigate" and risk("amv_selector", "Clear") == "navigate"
    assert risk("advanced_id", "Clear") == "write"


def test_generic_obd2_screen_reads_modes_but_mode_4_clears():
    # Live 26.9.0 "Generic OBD2"; SAE J1979: mode 04 clears DTCs, the other modes VCDS offers only read.
    from vcds_bridge.screens import Control, Screen, classify_window, control_risk
    assert classify_window("VCDS Release 26.9.0:  Generic OBD2", ["Mode 1 Read Data", "Done, Go Back"]) == (
        "obd2", "read")

    def risk(text):
        b = Control(hwnd=10, window=1, cls="Button", text=text, id=6, visible=True, enabled=True,
                    rect=[0, 0, 50, 20], kind="push")
        return control_risk(Screen(hwnd=1, title="t", screen_id="obd2", risk="read", owner=0, enabled=True,
                                   modal_over=None, controls=[b]), b)
    for t in ("Mode 1 Read Data", "Mode 1-01 Readiness", "Mode 2 Freeze Frame", "Mode 3 Current DTCs",
              "Mode 5 O2 Sensors", "Mode 6 Non cont. tests", "Mode 7 Pending DTCs", "Mode 9 Vehicle Info",
              "Mode A Perm. DTCs"):
        assert risk(t) == "navigate", t
    assert risk("Mode 4 Clear DTCs") == "clear_codes"
    assert risk("Mode 8 Control") == "write"


def test_information_and_local_save_windows_keep_their_ok():
    # Regression from failing read screens closed: Port Test (live, titled) and the Auto-Scan save dialog
    # (live mapping 0c55bfc, local file only) are dismissed with OK by the flows.
    from vcds_bridge.screens import Control, Screen, control_risk
    for sid in ("port_test_result",):
        b = Control(hwnd=10, window=1, cls="Button", text="OK", id=1, visible=True, enabled=True,
                    rect=[0, 0, 50, 20], kind="push")
        s = Screen(hwnd=1, title="t", screen_id=sid, risk="read", owner=0, enabled=True, modal_over=None,
                   controls=[b])
        assert control_risk(s, b) == "navigate", sid


def test_ok_is_navigation_only_on_exactly_shaped_information_windows():
    # Security review: an unanchored title rule plus a by-id OK exception could wave through a commit OK.
    from vcds_bridge.screens import Control, Screen, classify_window, control_risk
    assert classify_window("VCDS Release 26.9.0:  Port Test", ["OK"], control_kinds=["static", "push"])[0] == \
        "port_test_result"
    assert classify_window("Coding: Run Port Test", ["OK"], control_kinds=["static", "push"])[0] != "port_test_result"
    assert classify_window("About to reset adaptation", ["OK"], control_kinds=["static", "push"])[0] != "about"

    def ok_risk(sid, extra=()):
        ctl = [Control(hwnd=10 + i, window=1, cls="Button", text=t, id=1 + i, visible=True, enabled=True,
                       rect=[0, 0, 50, 20], kind=k) for i, (t, k) in enumerate([("OK", "push"), *extra])]
        s = Screen(hwnd=1, title="t", screen_id=sid, risk="read", owner=0, enabled=True, modal_over=None,
                   controls=ctl)
        return control_risk(s, ctl[0])
    assert ok_risk("port_test_result") == "navigate"
    assert ok_risk("port_test_result", [("Reset", "push")]) == "write"  # extra button: not a plain box
    assert ok_risk("port_test_result", [("", "combobox")]) == "write"
    assert ok_risk("about") == "write"


def test_save_dialog_ok_stays_gated_and_plain_box_reads_the_statics():
    # Security review: no live record of the save dialog's controls, so its OK has no exception; and the
    # commit-word check must use the window's own statics, not a message field that may be empty.
    from vcds_bridge.screens import Control, Screen, classify_window, control_risk
    assert classify_window("Coding: Enter Vehicle Data", ["OK"], control_kinds=["static", "push"])[0] != "save_dialog"

    def ok_risk(sid, statics):
        ctl = [Control(hwnd=10, window=1, cls="Button", text="OK", id=1, visible=True, enabled=True,
                       rect=[0, 0, 50, 20], kind="push")]
        ctl += [Control(hwnd=20 + i, window=1, cls="Static", text=t, id=-1, visible=True, enabled=True,
                        rect=[0, 0, 50, 20], kind="static") for i, t in enumerate(statics)]
        s = Screen(hwnd=1, title="t", screen_id=sid, risk="read", owner=0, enabled=True, modal_over=None,
                   controls=ctl, message_text="")
        return control_risk(s, ctl[0])
    assert ok_risk("save_dialog", ["VIN:", "Mileage:"]) == "navigate"  # its shape is proven by classify_window
    assert ok_risk("port_test_result", ["Port Status: OK"]) == "navigate"
    assert ok_risk("port_test_result", ["Reset coding now?"]) == "write"


SAVE_STATICS = ["VIN (Chassis Number):", "License Plate:", "Repair Order Number:", "Mileage:", "Log file location:"]
SAVE_KINDS = ["static", "edit"] * 4 + ["push", "static", "edit", "push"]


def test_live_autoscan_save_dialog_is_recognised_only_by_its_exact_shape():
    # Live 26.9.0 (E2E run 2): "VCDS:  Enter Vehicle Data"; OK writes the local Auto-Scan log only.
    from vcds_bridge.screens import classify_window
    title, msg = "VCDS:  Enter Vehicle Data", "\n".join(SAVE_STATICS)
    assert classify_window(title, ["OK", "Browse"], control_kinds=SAVE_KINDS, message=msg) == ("save_dialog", "read")
    assert classify_window(title, ["OK", "Browse", "Reset"], control_kinds=SAVE_KINDS + ["push"],
                           message=msg)[0] != "save_dialog"
    assert classify_window(title, ["OK", "Browse"], control_kinds=SAVE_KINDS + ["static"],
                           message=msg + "\nWrite coding:")[0] != "save_dialog"
    assert classify_window("VCDS: Coding - Enter Vehicle Data", ["OK", "Browse"], control_kinds=SAVE_KINDS,
                           message=msg)[0] != "save_dialog"


def test_adaptation_read_and_channel_stepping_are_navigation_value_stepping_is_not():
    # Ross-Tech VCDS manual (Adaptation): Up/Dn beside Channel and Read only choose and read a channel's
    # stored value; Up/Dn beside New value stage a value, which Test/Save then send. Geometry from the
    # live 53 Adaptation window on 26.9.0.
    from vcds_bridge.screens import Control, Screen, control_risk

    def ctl(kind, text, rect, i):
        return Control(hwnd=100 + i, window=1, cls="Button", text=text, id=i, visible=True, enabled=True,
                       rect=list(rect), kind=kind)
    cs = [ctl("groupbox", "Channel", (17, 135, 148, 178), 1), ctl("groupbox", "New value", (17, 218, 148, 262), 2),
          ctl("push", "Up", (151, 140, 194, 158), 3), ctl("push", "Dn", (151, 160, 194, 178), 4),
          ctl("push", "Read", (213, 145, 312, 170), 5),
          ctl("push", "Up", (151, 222, 194, 240), 6), ctl("push", "Dn", (151, 243, 194, 261), 7),
          ctl("push", "Test", (71, 310, 210, 337), 8), ctl("push", "Save", (287, 310, 426, 337), 9),
          ctl("push", "Add to Log", (503, 143, 642, 170), 10)]
    s = Screen(hwnd=1, title="VCDS Release 26.9.0: 53-Parking Brake,  Adaptation", screen_id="adaptation",
               risk="write", owner=0, enabled=True, modal_over=None, controls=cs)
    risk = {c.id: control_risk(s, c) for c in cs if c.kind == "push"}
    assert risk == {3: "navigate", 4: "navigate", 5: "navigate", 6: "write", 7: "write", 8: "write", 9: "write",
                    10: "write"}
    s.controls = [c for c in cs if c.label != "Channel"]  # no Channel box found: stepping stays gated
    assert control_risk(s, cs[2]) == "write"


def test_license_serial_and_owner_never_reach_the_agent():
    # The About screen shows the VCDS serial number and who it is registered to: as private as the VIN.
    from vcds_bridge.parsers import redact_vins
    out = redact_vins({"controls": [{"label": "ab12c34-000123-f00baa-0d0e0f-xyzxyz-9876"},
                                    {"label": "Registered to: Kari Nordmann Oslo, NO DTC Clears: 3"},
                                    {"label": "Release 26.9.0 x64"}]})
    labels = [c["label"] for c in out["controls"]]
    assert "000123" not in labels[0] and "Nordmann" not in labels[1]
    assert labels[1].startswith("Registered to:") and labels[2] == "Release 26.9.0 x64"


def test_classify_window_falls_back_to_control_fingerprint_on_renamed_titles():
    # If a future VCDS update renames a window title, control fingerprints still classify known screens,
    # while genuinely unknown dialogs continue to fail closed.
    from vcds_bridge.screens import classify_window
    assert classify_window("VCDS 27 Home", ["Select", "Auto-Scan", "Options", "Exit"],
                           control_kinds=["push"]) == ("main", "read")
    assert classify_window("Live Data", ["Switch To Basic Settings", "Go!", "Done, Go Back"],
                           control_kinds=["push", "edit"]) == ("measuring_blocks", "read")
    assert classify_window("Service Mode", ["Switch To Meas. Blocks", "Go!", "Done, Go Back"],
                           control_kinds=["push", "edit"]) == ("basic_settings", "write")
    assert classify_window("ECU DTCs", ["Clear Codes - 05", "Copy Codes", "Done, Go Back"],
                           control_kinds=["push", "listbox"]) == ("fault_codes", "read")
    assert classify_window("Channel Config", ["Read", "Test", "Save", "Done, Go Back"],
                           control_kinds=["push", "combobox", "edit"]) == ("adaptation", "write")
    assert classify_window("Brand New Dialog", ["Flash ECU", "Cancel"],
                           control_kinds=["push"]) == ("unknown", "unknown")


def test_no_real_vins_in_repo_fixtures_and_logbook():
    # Real VINs belong in the user's local runs and chat, never committed into the Git repository.
    from pathlib import Path
    from vcds_bridge.parsers import VIN_RE
    root = Path(__file__).resolve().parent.parent
    leaks = []
    for folder in (root / "proving-ground" / "fixtures", root / "logbook"):
        if not folder.exists():
            continue
        for p in folder.rglob("*"):
            if not p.is_file() or p.suffix.lower() in (".png", ".jpg", ".bmp", ".exe"):
                continue
            text = p.read_text(errors="ignore")
            for m in VIN_RE.findall(text):
                if not m.endswith("000000"):
                    leaks.append((str(p.relative_to(root)), m))
    assert leaks == [], f"unredacted VIN(s) in repo: {leaks}"


def test_mqb_evo_4hex_addresses_and_european_decimal_commas():
    scan = """\
Chassis Type: E1-VW38 (5WA)
Scan: 01 19 8123

01-Engine -- Status: OK 0000
8123-Application Server -- Status: OK 0000

-------------------------------------------------------------------------------
Address 8123: Application Server (J1264)       Labels: None
   Part No SW: 10A 907 044 B    HW: 10A 907 044
No fault code found.

End----(Elapsed Time: 00:42, VBatt start/end: 12,4V/12,3V)----
"""
    r = parse_autoscan(scan)
    assert r["complete"] is True
    assert "8123" in r["modules"] and "8123" in r["scan_list"]
    assert any(s["address"] == "8123" for s in r["status_list"])
    assert r["end"]["vbatt_start"] == 12.4 and r["end"]["vbatt_end"] == 12.3

    pt = parse_port_test("Port Status: OK\nInterface: Found!\nVBat: 12,14V, VIgn: 12,05V\nCAN: OK")
    assert pt["vbat_v"] == 12.14 and pt["vign_v"] == 12.05 and pt["obd_power"] is True


def test_legacy_kwp_slash_fault_code_and_csv_duplicate_channels():
    fc = parse_faults("1 Fault Found:\n17965/P1557/005463 - Charge Pressure Control: Positive Deviation\n            35-10 - - - Intermittent\n")
    assert fc["parsed_count"] == 1 and fc["faults"][0]["code"] == "17965/P1557/005463"

    csv_text = "Marker,TIME,Temperature,TIME,Temperature\n,0.1,85.0,0.2,42.5\n"
    res = parse_measure_csv(csv_text)
    assert res["ok"] and res["duplicate_channel_names"] == ["Temperature"]
    vals = res["samples"][0]["values"]
    assert len(vals) == 2 and sorted(v["value"] for v in vals.values()) == [42.5, 85.0]


def test_multilingual_autoscan_faults_and_csv_parsers():
    from vcds_bridge.screens import classify_window

    de_scan = """\
VCDS DRV: 26.9.0
Datenstand: 20261117 DS378.1
Fahrzeugtyp: 3C-VW46
Scan: 01 53
Fahrzeug-Ident.-Nr.: WVWZZZ3CZCE000000   Kilometerstand: 185000km

01-Motorelektronik -- Status: Fehler 0010
53-Feststellbremse -- Status: nicht erreichbar 1100

-------------------------------------------------------------------------------
Adresse 01: Motorelektronik       Labeldatei: 03L-906-018-CFF.clb
   Teilenummer SW: 03L 906 018 PA    HW: 03L 907 309 AE
   Bauteil: R4 2.0l TDI   H25 9978
   Codierung: 001D0012042401080000
1 Fehler gefunden:
4891 - Ventil für Abgasrückführung (N18)
          P0403 00 [039] - Fehlfunktion
          Unbestätigt - Geprüft seit letzter Löschung
             Umgebungsbedingungen:
                    Fehlerstatus: 00000001
                    Kilometerstand: 184990 km

-------------------------------------------------------------------------------
Adresse 53: Feststellbremse
   nicht erreichbar

Ende----(Dauer: 01:12, UBatt: 12,4V/12,2V)----
"""
    r = parse_autoscan(de_scan)
    assert r["complete"] is True and r["vin"] == "WVWZZZ3CZCE000000" and r["mileage"] == "185000km"
    assert r["modules"]["01"]["faults"]["parsed_count"] == 1
    assert r["modules"]["01"]["faults"]["faults"][0]["freeze_frame"]["Fehlerstatus"] == "00000001"
    assert r["modules"]["53"]["reachable"] is False
    assert r["end"]["vbatt_start"] == 12.4 and r["end"]["vbatt_end"] == 12.2

    # French, Spanish, Polish, Dutch, Danish, Swedish fault blocks
    fr = parse_faults("1 Code défaut trouvé:\n01316 - Calculateur de freins\n   Capture:\n      Statut: 00000001\n")
    assert fr["parsed_count"] == 1 and fr["complete"] and fr["faults"][0]["freeze_frame"]["Statut"] == "00000001"
    pl = parse_faults("Znaleziono 1 błąd:\n01316 - Sterownik ABS\n   Ramka zamrożona:\n      Stan: 00000001\n")
    assert pl["parsed_count"] == 1 and pl["complete"] and pl["faults"][0]["freeze_frame"]["Stan"] == "00000001"
    for nf in ("No se encontraron averías.", "Geen foutcode gevonden.", "Ingen fejlkoder fundet.",
               "Inga felkoder hittades.", "Aucun code défaut trouvé.", "Kein Fehlercode gefunden."):
        assert parse_faults(nf)["no_faults_reported"] is True, nf

    # German CSV log header (MARKE / ZEIT)
    de_csv = "Marke,ZEIT,Motordrehzahl\n,0.10,850\n"
    csv_r = parse_measure_csv(de_csv)
    assert csv_r["ok"] and csv_r["samples"][0]["values"]["Motordrehzahl"]["value"] == 850.0

    # Localized sub-screen titles across DE/FR/ES/PL
    for title, want in [
        ("VCDS DRV 26.9.0: Fehlerspeicher", "fault_codes"),
        ("VCDS DRV 26.9.0: Anpassung", "adaptation"),
        ("VCDS DRV 26.9.0: Grundeinstellung", "basic_settings"),
        ("VCDS DRV 26.9.0: Stellglieddiagnose", "output_tests"),
        ("VCDS DRV 26.9.0: Codierung", "coding"),
        ("VCDS DRV 26.9.0: Zugriffsberechtigung", "security_access"),
        ("VCDS FRM 26.9.0: Codes Défauts", "fault_codes"),
        ("VCDS FRM 26.9.0: Réglage de base", "basic_settings"),
        ("VCDS EST 26.9.0: Códigos de Avería", "fault_codes"),
        ("VCDS AKP 26.9.0: Kody Błędów", "fault_codes"),
    ]:
        assert classify_window(title, [])[0] == want, title
