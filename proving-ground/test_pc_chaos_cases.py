"""garage/pc-chaos.py draws 1000 cases of odd things on the PC; the list must be the same each run and cover
every disturbance. The cases themselves need the real VCDS and run by hand."""
import importlib.util
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the disturbances are Windows calls")


def _runner():
    path = Path(__file__).resolve().parents[1] / "garage" / "pc-chaos.py"
    spec = importlib.util.spec_from_file_location("pc_chaos_runner", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_thousand_different_cases_cover_every_disturbance_the_same_way_each_run():
    r = _runner()
    first, again = r.cases(), r.cases()
    assert first == again and len(first) == 1000
    keys = {(c["disturbance"], c["op"], c["timing"], c["mode"]) for c in first}
    assert len(keys) == 1000
    per = {d: sum(c["disturbance"] == d for c in first) for d in r.DISTURBANCES}
    assert min(per.values()) >= 15
    shown_only = {d for d, (_, shown, _) in r.DISTURBANCES.items() if shown}
    assert all(c["mode"] == "shown" for c in first if c["disturbance"] in shown_only)


def test_a_lie_or_a_hang_fails_the_case():
    r = _runner()
    c = {"op": "faults_01"}
    left = {"vcds": 1, "helpers": 1}
    assert r.judge(c, {"ok": False, "error": "no_adapter"}, False, 1, 120, [], False, True, "", left) == "pass"
    assert "without a car" in r.judge(c, {"ok": True}, False, 1, 120, [], False, True, "", left)
    assert "no answer" in r.judge(c, {}, True, 120, 120, [], False, True, "", left)
    assert "internal_error" in r.judge(c, {"ok": False, "error": "internal_error"}, False, 1, 120, [], False,
                                       True, "", left)
    assert "to the front" in r.judge(c, {"ok": False, "error": "no_adapter"}, False, 1, 120, ["0.3s"], False,
                                     True, "", left)


def test_judge_with_the_hex_v2_on_usb_and_no_car(monkeypatch):
    r = _runner()
    monkeypatch.setattr(r, "ADAPTER", True)
    left = {"vcds": 1, "helpers": 1}
    pt = next(c for c in r.cases() if c["op"] == "port_test")
    fa = next(c for c in r.cases() if c["op"] == "faults_01")
    assert r.judge(pt, {"ok": True, "interface_found": True}, False, 1, 120, [], False, True, "", left) == "pass"
    assert "missed" in r.judge(pt, {"ok": True, "interface_found": False}, False, 1, 120, [], False, True, "", left)
    assert r.judge(fa, {"ok": False, "error": "no_vehicle"}, False, 1, 120, [], False, True, "", left) == "pass"
    assert "no_vehicle" in r.judge(fa, {"ok": False, "error": "no_communication"}, False, 1, 120, [], False, True,
                                   "", left)
