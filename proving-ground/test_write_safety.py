"""Review 2026-12-11: records before writes, read-only mode, the car/module check after navigation, car-book
document ids and history. All on the simulator: evidence for the bridge's logic, never for a car."""
import copy
import os

import pytest

from vcds_bridge import cars, changes
from vcds_bridge.session import Session

ORIGINAL_RUN_CHANGE = changes._run_change
ORIGINAL_JOURNAL = Session.journal
from vcds_bridge.sim import DEFAULT_SCENARIO


def _prepare(b, value="0000173"):
    return b.handle("change", {"action": "prepare", "kind": "coding", "module": "53",
                               "params": {"new_coding": value}, "expected_effect": "test"})


def _execute(b, prep):
    return b.handle("change", {"action": "execute", "plan_id": prep["plan"]["plan_id"], "user_confirmed": True})


def test_prepare_opens_the_module_so_the_plan_knows_its_part_number(make_bridge):
    b = make_bridge()
    prep = _prepare(b)
    assert prep["plan"]["vehicle"]["part_no"]  # the controller screen was read to make the plan


def test_no_change_reaches_the_car_when_its_record_cannot_be_written(make_bridge, monkeypatch):
    b = make_bridge()
    prep = _prepare(b)
    monkeypatch.setattr(type(b.session), "journal", lambda self, entry: "the change journal could not be written")
    r = _execute(b, prep)
    assert r["error"] == "journal_failed" and r["committed"] is False
    assert b.vcds.commits == []


def test_an_agent_press_that_can_change_the_car_is_recorded_first(make_bridge, monkeypatch):
    b = make_bridge()
    monkeypatch.setattr(type(b.session), "journal", lambda self, entry: "disk full")
    b.handle("module", {"action": "open", "address": "53"})
    b.handle("act", {"action": "click", "selector": {"text": "Coding - 07"}})
    r = b.handle("act", {"action": "click", "selector": {"text": "Do It!"}, "user_confirmed": True})
    assert r["error"] == "journal_failed" and b.vcds.commits == []


def test_read_only_holds_even_when_the_agent_says_the_user_confirmed(make_bridge):
    b = make_bridge(answers=[False, True])
    prep = _prepare(b)
    assert b.handle("access", {"mode": "read_only"})["access"] == "read_only"
    assert _execute(b, prep)["error"] == "read_only"
    assert b.handle("clear_codes", {"address": "53", "user_confirmed": True})["error"] == "read_only"
    assert b.handle("access", {"mode": "ask"})["error"] == "approval_denied"  # the user said no on the desktop
    assert b.handle("access", {"mode": "ask"})["access"] == "ask"  # and then yes
    assert b.vcds.commits == []


def test_read_only_survives_a_stop_and_start(make_bridge):
    # Code review 2026-12-11: read-only lived on the session, so stop + start lifted it without the user.
    b = make_bridge()
    b.handle("access", {"mode": "read_only"})
    b.handle("stop", {})
    assert b.handle("start", {})["ok"]
    assert b.handle("status", {})["access"] == "read_only"
    assert b.handle("clear_codes", {"address": "53", "user_confirmed": True})["error"] == "read_only"


def test_a_module_whose_faults_were_not_read_is_not_compared():
    # Code review 2026-12-11: an empty list from a Malfunction module that did not parse looked like "no faults".
    res = {"modules": {"01": {"faults": [], "complete": None, "declared_count": None, "no_faults_reported": False},
                       "17": {"faults": [], "complete": True, "declared_count": None, "no_faults_reported": True}}}
    assert cars.fault_codes("autoscan", res) == {"17": []}


def test_listing_cars_writes_nothing(make_bridge):
    b = make_bridge()
    scan = b.handle("autoscan", {})
    marker = cars.Path(scan["car_folder"]) / cars.MARKER
    before = marker.read_bytes()
    listed = b.handle("cars", {})["cars"]
    assert marker.read_bytes() == before and scan["car_id"] in [c["id"] for c in listed]


def test_read_only_can_be_the_start_setting(monkeypatch):
    monkeypatch.setenv("VCDS_BRIDGE_READ_ONLY", "1")
    from vcds_bridge.config import load_config
    assert load_config().read_only is True


def test_a_vin_learned_on_the_way_to_the_module_invalidates_the_plan(make_bridge, monkeypatch):
    b = make_bridge()
    prep = _prepare(b)
    real = changes._to_controller

    def other_car(sess, module):
        real(sess, module)
        vin = sess.vehicle.get("vin") or DEFAULT_SCENARIO["vin"]
        sess.vehicle = {**sess.vehicle, "vin": vin[:-1] + ("8" if vin[-1] != "8" else "9")}
    monkeypatch.setattr(changes, "_to_controller", other_car)
    b.handle("back", {})  # off the module, so execute has to walk there
    r = _execute(b, prep)
    assert r["error"] == "approval_invalidated" and "vin_hash" in r["changed"]
    assert b.vcds.commits == []


def test_history_names_new_and_gone_codes(make_bridge):
    b = make_bridge(copy.deepcopy(DEFAULT_SCENARIO))
    b.handle("autoscan", {})
    b.vcds.faults["01"] = ("1 Fault Found:\n01234 - New Sensor\n"
                           "            008 - Implausible Signal - Intermittent\n")
    b.vcds.faults["53"] = "No fault code found."
    again = b.handle("autoscan", {})
    assert again["since_last"]["new"] == {"01": ["01234"]} and again["since_last"]["gone"] == {"53": ["03228"]}
    assert "new 01: 01234" in again["overview"] and "gone 53: 03228" in again["overview"]


def test_a_cut_short_list_is_not_compared_as_a_repair():
    res = {"modules": {"01": {"faults": [{"code": "01234"}], "complete": False},
                       "53": {"faults": [], "complete": True, "no_faults_reported": True}}}
    assert cars.fault_codes("autoscan", res) == {"53": []}


def test_book_ids_read_only_inside_the_car_folder(make_bridge):
    b = make_bridge()
    scan = b.handle("autoscan", {})
    assert scan["report_id"].startswith(f"book:{scan['car_id']}/")
    assert b.handle("artifact", {"path": scan["report_id"]})["lines"][0].startswith("<!doctype html>")
    for bad in (f"book:{scan['car_id']}/../../x.txt", f"book:{scan['car_id']}/C:/Windows/win.ini",
                "book:0000000000/a"):
        r = b.handle("artifact", {"path": bad})
        assert r["error"] in ("not_found", "bad_request"), bad


def test_a_marker_path_that_leaves_the_folder_is_not_moved(tmp_path):
    unknown, car = tmp_path / "unknown", tmp_path / "car"
    unknown.mkdir()
    car.mkdir()
    (tmp_path / "secret.txt").write_text("x", encoding="utf-8")
    cars._move_entry(unknown, car, {"t": "1", "report": "../secret.txt", "files": ["../secret.txt"]})
    assert (tmp_path / "secret.txt").is_file() and not list(car.rglob("secret*"))


@pytest.mark.skipif(os.name == "nt", reason="POSIX rights")
def test_fallback_run_folder_never_changes_the_temp_folder(tmp_path, monkeypatch):
    from vcds_bridge.config import Config
    from vcds_bridge.session import Session
    changed = []
    monkeypatch.setattr(os, "chmod", lambda p, m: changed.append(str(p)))
    blocked = tmp_path / "ro"
    blocked.write_text("a file, so no folder can be made under it", encoding="utf-8")
    s = Session(Config(backend="sim", runs_dir=str(blocked)))
    assert s.runs_fallback and changed == [str(s.run_dir)]


# ---- second review 2026-12-11 (ChatGPT findings, weighed one by one)

def test_read_only_survives_a_restart_of_the_daemon_itself(make_bridge):
    b = make_bridge()
    b.handle("access", {"mode": "read_only"})
    b.handle("stop", {})
    again = make_bridge()  # a new Bridge on the same runs folder: what a daemon restart does
    assert again.read_only and again.handle("status", {}).get("access", "read_only") == "read_only"
    assert _prepare(again)["error"] == "read_only"  # not even the module is opened for a plan


def test_a_no_to_full_access_after_a_yes_to_leave_read_only_changes_nothing(make_bridge):
    b = make_bridge(answers=[True, False])  # yes: allow changes; no: full access
    b.handle("access", {"mode": "read_only"})
    assert b.handle("access", {"mode": "full"})["error"] == "approval_denied"
    assert b.read_only and b.session.access == "read_only"
    assert (b._read_only_file).is_file()


def test_a_fault_list_with_no_count_and_no_words_is_not_complete():
    from vcds_bridge.parsers import parse_faults
    assert parse_faults("")["complete"] is None
    assert parse_faults("garbled text")["complete"] is None
    assert parse_faults("No fault code found.")["complete"] is True
    assert parse_faults("0 Faults Found:")["complete"] is True


def test_each_module_is_compared_with_its_own_latest_read():
    data = {"entries": [{"t": "1", "faults": {"01": ["A"], "17": []}},  # an Auto-Scan
                        {"t": "2", "faults": {"17": ["B"]}}]}             # then 17 alone
    d = cars.since_last(data, {"01": ["A"], "17": ["B"]})
    assert d["new"] == {} and d["gone"] == {} and d["modules_compared"] == 2
    assert "1 to 2" in cars.since_last_line(d)


def test_the_plan_digest_covers_what_the_user_was_told_it_does(make_bridge):
    plan = _prepare(make_bridge())["plan"]
    from vcds_bridge.approval import ChangePlan
    keep = {k: plan[k] for k in ("kind", "module", "vcds_function", "params", "expected_effect", "preconditions",
                                 "vehicle")}
    assert ChangePlan(**keep).digest() != ChangePlan(**{**keep, "expected_effect": "else"}).digest()


def test_a_write_waits_for_a_battery_that_reads_too_low(make_bridge):
    b = make_bridge()
    prep = _prepare(b)
    b.session.vehicle["vbat_v"] = 11.2
    r = _execute(b, prep)
    assert r["error"] == "battery_low" and b.vcds.commits == []
    b.session.vehicle["vbat_v"] = 12.5
    assert _execute(b, prep)["ok"]


def test_a_change_cut_off_mid_way_is_reported_at_the_next_start(make_bridge, monkeypatch):
    b = make_bridge()
    prep = _prepare(b)
    monkeypatch.setattr(changes, "_run_change", lambda *a: (_ for _ in ()).throw(SystemExit("power cut")))
    monkeypatch.setattr(type(b.session), "journal", lambda self, e: None if e["stage"] == "intent" else "gone")
    with pytest.raises(SystemExit):
        _execute(b, prep)
    monkeypatch.setattr(changes, "_run_change", ORIGINAL_RUN_CHANGE)
    monkeypatch.setattr(type(b.session), "journal", ORIGINAL_JOURNAL)
    b.handle("stop", {})
    for _ in range(2):  # every start, until resolved
        left = b.handle("start", {})["unfinished_changes"]["changes"]
        assert [x["plan_id"] for x in left] == [prep["plan"]["plan_id"]] and left[0]["module"] == "53"
        b.handle("stop", {})
    b.handle("start", {})
    assert _execute(b, _prepare(b))["error"] == "unsettled_change"  # that module takes no other change
    assert b.handle("change", {"action": "resolve", "plan_id": prep["plan"]["plan_id"]})["ok"]
    assert _execute(b, _prepare(b))["ok"]
    b.handle("stop", {})
    assert "unfinished_changes" not in b.handle("start", {})


def test_a_finished_change_leaves_nothing_unfinished(make_bridge):
    b = make_bridge()
    assert _execute(b, _prepare(b))["ok"]
    b.handle("stop", {})
    assert "unfinished_changes" not in b.handle("start", {})


def test_a_change_with_no_car_or_module_identity_is_refused(monkeypatch):
    from types import SimpleNamespace
    from vcds_bridge.approval import ChangePlan
    sess = SimpleNamespace(id="s", vehicle={}, current_module={})
    plan = ChangePlan(kind="coding", module="53", vcds_function="x", params={}, expected_effect="t",
                      preconditions=[], vehicle={"vin_hash": None, "part_no": None})
    with pytest.raises(changes.BridgeError) as e:
        changes._recheck_identity(sess, plan, {})
    assert e.value.code == "identity_unknown"


def _uds_adapt(b, value="on"):
    prep = b.handle("change", {"action": "prepare", "kind": "adaptation", "module": "53",
                               "params": {"channel": "Service mode", "new_value": value}, "expected_effect": "t"})
    return b.handle("change", {"action": "execute", "plan_id": prep["plan"]["plan_id"], "user_confirmed": True})


def test_a_uds_adaptation_is_read_back(make_bridge):
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["uds_adaptation"] = True
    r = _uds_adapt(make_bridge(scenario=sc))
    assert r["ok"] and r["outcome"] == "verified" and r["result"]["read_back"] == "on", r


def test_a_uds_adaptation_that_did_not_hold_is_not_called_verified(make_bridge):
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["uds_adaptation"] = sc["adaptation_ignores_save"] = True
    b = make_bridge(scenario=sc)
    r = _uds_adapt(b)
    assert r["error"] == "incomplete_data" and r["committed"] is True, r  # a fresh read showed the old value
    b.handle("stop", {})
    assert b.handle("start", {})["unfinished_changes"]["changes"][0]["plan_id"] == r["plan_id"]


def test_a_port_test_and_an_auto_scan_note_the_battery_for_the_write_check(make_bridge):
    b = make_bridge()
    b.handle("port_test", {})
    assert isinstance(b.session.vehicle.get("vbat_v"), float)
    b.session.vehicle.pop("vbat_v")
    b.handle("autoscan", {})
    assert isinstance(b.session.vehicle.get("vbat_v"), float)


def test_an_unreadable_crash_marker_is_still_reported(make_bridge, tmp_path):
    b = make_bridge()
    from vcds_bridge.unsettled import _open_dir
    d = _open_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "abc123.json").write_text('{"t": "2026', encoding="utf-8")  # cut off mid-write
    b.handle("stop", {})
    assert b.handle("start", {})["unfinished_changes"]["changes"] == [
        {"plan_id": "abc123", "note": "its marker could not be read"}]


def test_a_fault_list_without_a_count_does_not_claim_a_cut_short_list():
    from vcds_bridge.report import faults_overview
    text = faults_overview({"address": "01", "faults": [{"code": "P0300"}], "complete": None})
    assert "VCDS listed" not in text


# ---- third review 2026-12-11

def test_a_stale_battery_reading_is_taken_again_before_a_write(make_bridge):
    b = make_bridge()
    b.handle("module", {"action": "open", "address": "53"})
    b.session.vehicle.update(vbat_v=12.6, vbat_at=-10_000.0)  # long ago
    assert b.session.battery() is None
    assert _execute(b, _prepare(b))["ok"]  # prepare took a new reading on the way in
    assert b.session.battery() is not None


def test_an_agent_write_press_is_held_back_by_a_low_battery(make_bridge):
    b = make_bridge()
    b.handle("port_test", {})
    b.handle("module", {"action": "open", "address": "53"})
    b.handle("act", {"action": "click", "selector": {"text": "Coding - 07"}})
    b.session.vehicle["vbat_v"] = 11.0
    r = b.handle("act", {"action": "click", "selector": {"text": "Do It!"}, "user_confirmed": True})
    assert r["error"] == "battery_low" and b.vcds.commits == []


def test_no_change_without_the_value_to_undo_it_with(make_bridge, monkeypatch):
    b = make_bridge()
    prep = _prepare(b)
    monkeypatch.setattr(changes, "_original_value", lambda plan, before: None)
    r = _execute(b, prep)
    assert r["error"] == "original_unknown" and r["committed"] is False and b.vcds.commits == []


def test_a_channel_that_may_reset_several_values_is_flagged_in_the_plan():
    assert changes.WIDE_EFFECT_RE.search("Reset of all adaptations")
    assert changes.WIDE_EFFECT_RE.search("Zurücksetzen aller Anlernwerte")
    assert not changes.WIDE_EFFECT_RE.search("Service mode")


def test_an_ambiguous_channel_name_is_never_guessed_when_reading(make_bridge):
    r = make_bridge().handle("module", {"action": "adaptation", "address": "53", "channel": "a"})
    assert r.get("error") in ("ambiguous_control", "bad_request"), r


def test_clear_codes_says_whether_the_list_after_it_was_read_in_full(make_bridge):
    r = make_bridge().handle("clear_codes", {"address": "53", "user_confirmed": True})
    assert r["ok"] and r["after_complete"] is True and "warning" not in r


def test_a_security_access_code_never_reaches_the_disk(make_bridge):
    b = make_bridge()
    prep = b.handle("change", {"action": "prepare", "kind": "security_access", "module": "53",
                               "params": {"code": "25194"}, "expected_effect": "t"})
    _execute(b, prep)
    assert "25194" not in (b.session.run_dir / "changes.jsonl").read_text(encoding="utf-8")


def test_a_second_bridge_waits_for_the_car_book(tmp_path, monkeypatch):
    monkeypatch.setattr(cars, "LOCK_WAIT_S", 0.2)
    with cars.book_lock(tmp_path):
        with pytest.raises(OSError):
            with cars.book_lock(tmp_path):
                pass
    with cars.book_lock(tmp_path):  # released again
        pass


def test_a_long_file_is_paged_without_reading_it_whole(tmp_path):
    from vcds_bridge.paths import page_file
    f = tmp_path / "log.csv"
    f.write_text("\n".join(str(i) for i in range(1000)), encoding="utf-8")
    r = page_file(f, "log.csv", 10, 3)
    assert r["lines"] == ["10", "11", "12"] and r["total_lines"] == 1000 and r["next_offset"] == 13


def test_a_car_book_move_never_follows_a_link(tmp_path):
    unknown, folder = tmp_path / "u", tmp_path / "car"
    unknown.mkdir()
    folder.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("x", encoding="utf-8")
    try:
        (unknown / "r.html").symlink_to(outside)
    except OSError:
        pytest.skip("this system does not allow links here")
    cars._move_entry(unknown, folder, {"report": "r.html", "files": []})
    assert outside.is_file() and not (folder / "r.html").exists()


def test_a_change_of_any_kind_cut_off_before_its_result_stays_unsettled():
    from vcds_bridge.approval import ChangePlan
    for kind in ("basic_settings", "output_test", "security_access", "coding"):
        plan = ChangePlan(kind=kind, module="53", vcds_function="x", params={}, expected_effect="t",
                          preconditions=[], vehicle={})
        assert changes._settled(plan, None, None) is False


def test_resolve_needs_no_running_vcds(make_bridge):
    from vcds_bridge.unsettled import _open_dir
    b = make_bridge()
    _open_dir().mkdir(parents=True, exist_ok=True)
    (_open_dir() / "abc123.json").write_text('{"plan_id": "abc123", "module": "53"}', encoding="utf-8")
    b.handle("stop", {})
    assert b.handle("change", {"action": "resolve", "plan_id": "abc123"})["resolved"] == "abc123"


def test_a_bridge_only_removes_its_own_car_book_lock(tmp_path):
    with cars.book_lock(tmp_path):
        (tmp_path / ".vcds-book.lock").write_text("someone else", encoding="utf-8")  # taken over meanwhile
    assert (tmp_path / ".vcds-book.lock").read_text(encoding="utf-8") == "someone else"


# --- Antigravity audit 2026-12-18 (F06): clearing codes meets the same gates as a module write ---

def test_clear_codes_with_a_low_battery_is_refused_before_anything_is_pressed(make_bridge):
    b = make_bridge()
    b.handle("start", {})
    b.session.vehicle = {**(b.session.vehicle or {}), "vbat_v": 11.0, "vbat_at": __import__("time").time()}
    r = b.handle("clear_codes", {"address": "53", "user_confirmed": True})
    assert r["error"] == "battery_low" and r["committed"] is False, r


def test_clear_codes_on_a_module_with_an_unsettled_change_is_refused(make_bridge, monkeypatch):
    from vcds_bridge import changes
    from vcds_bridge.errors import BridgeError

    def unsettled(module, vin_hash=None):
        raise BridgeError("unsettled_change", f"an earlier change to module {module} is not settled")
    monkeypatch.setattr(changes, "_module_settled", unsettled)
    b = make_bridge()
    r = b.handle("clear_codes", {"address": "53", "user_confirmed": True})
    assert r["error"] == "unsettled_change", r


def test_a_session_born_read_only_from_config_still_needs_the_users_yes_after_an_earlier_unlock(make_bridge):
    # Audit F04: the user unlocked once; the next session starts read-only again, and the agent must not lift it alone.
    b = make_bridge(answers=[True])  # one yes only
    b.cfg.read_only = True
    b.read_only = True
    assert b.handle("access", {"mode": "ask"})["access"] == "ask"  # the user said yes, once
    b.handle("stop", {})
    assert b.handle("start", {})["ok"]
    assert b.session.access == "read_only"
    r = b.handle("access", {"mode": "ask"})  # no second yes in the queue
    assert r["error"] == "approval_denied" and b.session.access == "read_only", r


@pytest.mark.parametrize("text", ["Fault codes could not be cleared!", "Incorrect key", "Required time delay not expired",
                                  "Conditions not correct", "Funktion nicht möglich", "Zugriff gesperrt"])
def test_vcds_refusals_are_recognised_as_refusals_not_as_success(text):
    from vcds_bridge.changes import REJECT_RE
    assert REJECT_RE.search(text)


@pytest.mark.parametrize("shown,wanted,same", [("1,000", "1", False), ("1.000", "1", False), ("1,000", "1,000", True),
                                               ("4.0", "4", True), ("4 km", "4", True), ("12 34", "12", False)])
def test_a_thousands_separator_is_never_read_as_a_decimal_point(shown, wanted, same):
    from vcds_bridge.changes import same_value
    assert same_value(shown, wanted) is same


def test_a_network_path_is_not_taken_as_the_vcds_program(make_bridge):
    # Audit F25: \\host\share\VCDS_x.exe passed the name check and was then remembered and started.
    b = make_bridge()
    for bad in ("\\\\host\\share\\VCDS_evil.exe", "//host/share/VCDS.EXE"):
        r = b.handle("start", {"vcds_exe": bad})
        assert not r["ok"] and r["error"] == "bad_request", (bad, r)


def test_a_one_or_two_character_secret_does_not_mask_ordinary_numbers(make_bridge):
    b = make_bridge()
    b.handle("start", {})
    b.session.secrets.add("5")
    assert b.session.scrub("module 5 reads 5 V") == "module 5 reads 5 V"
    b.session.secrets.add("123456")
    assert b.session.scrub("code 123456 sent") == "code *** sent"
