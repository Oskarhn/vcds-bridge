"""Fourth outside review: records that stay true, picks that are never guessed, and contracts that match."""
import re

import pytest
from pydantic import TypeAdapter

from vcds_bridge import cars, changes, measure, mcp_server
from vcds_bridge.approval import ChangePlan
from vcds_bridge.errors import BridgeError
from vcds_bridge.session import Session


def _plan(kind: str) -> ChangePlan:
    return ChangePlan(kind=kind, module="53", vcds_function="x", params={}, expected_effect="t",
                      preconditions=[], vehicle={})


def test_masking_a_code_keeps_numbers_and_the_json_intact():
    s = Session.__new__(Session)
    s.secrets = {"12345"}
    out = s.scrub({"mileage": 12345, "text": "Security access 12345 accepted!", "typed": ["12345"], "n": None})
    assert out == {"mileage": 12345, "text": "Security access *** accepted!", "typed": ["***"], "n": None}


def test_a_test_or_basic_setting_still_running_stays_unsettled():
    assert changes._settled(_plan("output_test"), {"test_state": "running"}, None) is False
    assert changes._settled(_plan("output_test"), {"test_state": "screen_gone"}, None) is False
    assert changes._settled(_plan("output_test"), {"test_state": "stopped"}, None) is True
    assert changes._settled(_plan("basic_settings"), {"still_running": True}, None) is False
    assert changes._settled(_plan("basic_settings"), {"still_running": False, "status_text": "Finished"}, None) is True


def test_two_measuring_channels_with_one_name_are_not_guessed(monkeypatch):
    chans = [{"loc": "001-1", "name": "Speed", "index": 0, "checked": False},
             {"loc": "002-1", "name": "Speed", "index": 1, "checked": False}]
    monkeypatch.setattr(measure, "_snapshot_when_answering", lambda s: None)
    monkeypatch.setattr(measure, "_read_channels", lambda s: ("r", chans, None))
    with pytest.raises(BridgeError) as e:
        measure.amv_select(object(), ["speed"])
    assert e.value.code == "ambiguous_control" and e.value.details["options"] == ["001-1 Speed", "002-1 Speed"]


def test_the_wide_effect_pattern_has_word_boundaries_not_control_characters():
    assert not re.search(r"[\x00-\x08]", changes.WIDE_EFFECT_RE.pattern)
    assert changes.WIDE_EFFECT_RE.search("Werte alle") and changes.WIDE_EFFECT_RE.search("Reset all")
    assert not changes.WIDE_EFFECT_RE.search("Installation list")


def test_the_mcp_selector_takes_a_control_id_and_include_hidden():
    sel = TypeAdapter(mcp_server.Selector).validate_python({"text": "OK", "id": 2, "include_hidden": True})
    assert sel == {"text": "OK", "id": 2, "include_hidden": True}
    assert isinstance(sel["include_hidden"], bool) and isinstance(sel["id"], int)


def test_the_instructions_name_only_tools_that_exist():
    named = set(re.findall(r"\b(vcds_[a-z_]+)\(", mcp_server.INSTRUCTIONS))
    assert named and all(callable(getattr(mcp_server, n, None)) for n in named), named


def test_a_failed_write_is_kept_in_the_cars_history_as_what_is_known():
    ex = {"action": "execute"}
    assert cars._what("change", ex, {"ok": False, "error_code": "rejected", "address": "53"}) == \
        ("Change 53", "rejected: the module refused it")
    assert cars._what("change", ex, {"ok": False, "error_code": "battery_low", "committed": False})[1] == \
        "battery_low: nothing was sent"
    assert cars._what("change", ex, {"ok": False, "error_code": "unknown_outcome"})[1] == \
        "unknown_outcome: may have reached the car, not confirmed"
    assert cars._what("clear_codes", {"address": "09"}, {"ok": False, "error_code": "timeout"})[0] == \
        "Fault codes not cleared 09"
    assert cars._what("module", {"action": "faults"}, {"ok": False}) is None  # a failed read changed nothing


def test_a_security_access_code_sent_as_a_number_is_masked_too(make_bridge):
    b = make_bridge()
    b.handle("start", {})
    plan = changes.build_plan(b.session, "security_access", "53", {"code": 12345}, "login", [])
    assert plan.params["code"] == "12345"


def test_basic_settings_with_no_word_from_vcds_stays_unsettled():
    assert changes._settled(_plan("basic_settings"), {"still_running": False, "status_text": ""}, None) is False


def test_calls_that_file_nothing_never_wait_for_the_book_lock(monkeypatch):
    def locked(root):
        raise AssertionError("took the lock")
    monkeypatch.setattr(cars, "book_lock", locked)
    assert cars.file_result(None, "inspect", {}, {"ok": True}, {}) == {}


def test_a_simulated_button_never_borrows_a_real_vcds_control_id():
    # Flaky before: ids were hwnd % 5000, so a plain Start could become 1114 (Clear all DTCs) by count alone.
    from vcds_bridge.sim_screens import B
    ids = {B("Start").id for _ in range(6000)}
    assert min(ids) >= 30000


def test_a_car_book_that_cannot_be_written_is_said_so(make_bridge, monkeypatch):
    b = make_bridge()
    b.handle("start", {})

    def broken(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(cars, "file_result", broken)
    res = b.handle("autoscan", {})
    assert res["ok"] and "car_book_error" in res


def test_a_busy_status_says_what_the_running_call_is_doing(make_bridge):
    import types
    b = make_bridge()
    b.session.set_progress("Auto-Scan running: 7 lines in the result list so far")
    b.lock = types.SimpleNamespace(acquire=lambda timeout=None: False, release=lambda: None)
    r = b.handle("status", {}, "someone-else")
    assert r["error"] == "session_busy" and r["progress"].startswith("Auto-Scan running: 7")
    b.session._progress = ("old", b.session._progress[1] - 60)  # a call that ended long ago says nothing
    assert "progress" not in b.handle("status", {}, "someone-else")


def test_the_car_marker_with_the_vin_fingerprint_cannot_be_read_through_the_book(make_bridge):
    # Audit F21: book:<id>/.vcds-car.json held sha256(vin)[:16], which a masked VIN lets anyone brute-force.
    b = make_bridge()
    b.handle("autoscan", {})
    cars = b.handle("cars", {})
    car_id = next(iter(cars["cars"]))["id"] if isinstance(cars.get("cars"), list) else None
    assert car_id, cars
    for hidden in (".vcds-car.json", "./.vcds-car.json", "sub/.hidden"):
        assert b.handle("artifact", {"path": f"book:{car_id}/{hidden}"})["error"] == "not_found", hidden


def test_advanced_id_lines_that_name_the_owner_or_the_shop_do_not_reach_the_agent():
    from vcds_bridge import report
    res = {"ok": True, "lines": ["Part No: 1K0 907 379", "VCID: 1234567890", "Shop #: 12345", "Serial number: ZZZ"]}
    assert report.for_agent("module", res)["lines"] == ["Part No: 1K0 907 379"]


def test_safe_names_keep_the_extension_and_never_end_in_a_dot_or_space_or_a_device_name():
    # Audit F22: a long title lost its .txt, a cut left a trailing space, and CON/NUL are illegal on Windows.
    from vcds_bridge.cars import _safe
    long_name = _safe("2026-12-08 14.03 Auto-Scan - " + "x" * 100 + ".txt")
    assert long_name.endswith(".txt") and len(long_name) <= 120
    assert not _safe("a" * 119 + " b").endswith((" ", "."))
    assert _safe("CON") != "CON" and _safe("nul.txt") != "nul.txt" and _safe("Report. ") == "Report"


def test_a_car_marker_that_cannot_be_read_is_never_written_over(tmp_path):
    # Audit F22: a locked or half-written marker used to be replaced by an empty one, losing id and history.
    from vcds_bridge import cars
    folder = tmp_path / "Audi A6"
    folder.mkdir()
    (folder / cars.MARKER).write_text('{"id": "abc', encoding="utf-8")  # half written
    with pytest.raises(OSError):
        cars._add_entry(folder, {"t": "x", "files": []}, {}, {})
    assert (folder / cars.MARKER).read_text(encoding="utf-8") == '{"id": "abc'
