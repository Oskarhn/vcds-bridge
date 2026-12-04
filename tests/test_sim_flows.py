"""Bridge logic against the simulated VCDS. These prove the bridge, not a car."""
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
    r = b.handle("act", {"action": "click", "selector": {"text": "Auto-Scan"}})
    assert r["error"] == "ambiguous_control"
    assert len(r["candidates"]) == 2
    r = b.handle("act", {"action": "click", "selector": {"text": "Auto-Scan", "kind": "push", "screen": "main"}})
    assert r["ok"] and r["now_active"]["screen"] == "autoscan"


def test_port_test_separates_adapter_from_car(make_bridge):
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["adapter"] = {"found": True, "vbat": 0.01, "vign": 0.01}
    b = make_bridge(sc)
    r = b.handle("port_test", {})
    assert r["interface_found"] is True and r["obd_power"] is False
    assert r["usb_checked"] is True
    assert b.handle("inspect", {})["active_screen"]["screen"] == "main"


def test_modal_blocks_owner_and_is_handled(make_bridge):
    b = make_bridge()
    b.handle("act", {"action": "click", "selector": {"text": "Options", "screen": "main"}})
    b.handle("act", {"action": "click", "selector": {"text": "Test", "screen": "options"}})
    v = b.handle("inspect", {})
    assert v["active_screen"]["screen"] == "message"
    opts = next(s for s in v["screens"] if s["screen"] == "options")
    cancel = next(c for c in opts["controls"] if c["text"] == "Cancel")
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


def test_measure_channels_and_log(make_bridge):
    b = make_bridge()
    ch = b.handle("measure", {"action": "channels", "address": "53"})
    assert ch["complete"] and ch["total"] == 4 and ch["duplicates"] == []
    log = b.handle("measure", {"action": "log", "seconds": 0.1})
    assert log["ok"] and log["sample_count"] == 5
    assert "Brake pad thickness left" in log["channel_names"]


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
    assert b.handle("clear_codes", {"address": "53"})["error"] == "user_confirmation_required"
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
    assert b.handle("act", {"action": "command", "ref": edit["ref"], "id": 0xFFFE})["error"] == "approval_required"
    assert b.vcds.commits == []
