"""Review 2026-12-11: records before writes, read-only mode, the car/module check after navigation, car-book
document ids and history. All on the simulator: evidence for the bridge's logic, never for a car."""
import copy
import os

import pytest

from vcds_bridge import cars, changes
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
    res = {"modules": {"01": {"faults": [], "complete": True, "declared_count": None, "no_faults_reported": False},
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
