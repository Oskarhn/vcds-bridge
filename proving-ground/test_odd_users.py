"""The odd-user catalogue (odd_user_cases.py) played on the simulator: the user's move lands at an exact point.

SIMULATED: what VCDS 26.9.0 shows when the cable is pulled or the ignition goes off has not been seen live yet
(sim.FakeVcds hardware section). These tests prove the bridge keeps its promises against that model; the same
cases run on the car with garage/odd-users-live.py.
"""
from __future__ import annotations

import copy
import json

import pytest
from odd_user_cases import CASES, OPS, WRITES
from test_monkey import _VirtualClock

from vcds_bridge.approval import ScriptedApprover
from vcds_bridge.bridge import Bridge
from vcds_bridge.config import Config
from vcds_bridge.sim import DEFAULT_SCENARIO, FakeHelper, FakeVcds


class _World:
    """One car and one cable, and every VCDS the bridge starts on this PC."""

    def __init__(self, tmp_path):
        self.sc = copy.deepcopy(DEFAULT_SCENARIO)  # shared: a restarted VCDS finds the cable as the user left it
        self.vcdses: list[FakeVcds] = []
        self.tmp = tmp_path
        cfg = Config(backend="sim", runs_dir=str(tmp_path / "runs"), vcds_exe=str(tmp_path / "vcds" / "VCDS.EXE"))
        self.b = Bridge(cfg, approver=ScriptedApprover(), helper_factory=self._new)

    def _new(self):
        self.vcdses.append(FakeVcds(self.sc, self.tmp / "vcds"))
        return FakeHelper(self.vcdses[-1])

    @property
    def v(self) -> FakeVcds:
        return self.vcdses[-1]

    def commits(self) -> list[dict]:
        return [c for v in self.vcdses for c in v.commits]


# ------------------------------------------------------------------ what the user does
def _button(v: FakeVcds, *labels: str):
    want = {x.lower() for x in labels}
    for w in v.windows:
        for c in w.controls:
            if c.cls == "Button" and c.kind in (None, "push") and c.enabled and c.text.replace("&", "").lower() in want:
                return c
    return None


def _click(v: FakeVcds, *labels: str) -> None:
    c = _button(v, *labels)
    if c and c.on_click:
        c.on_click()


def _main(v: FakeVcds):
    return next(w for w in v.windows if w.title == "VCDS:  Main Screen")


def _open_53(v: FakeVcds):
    ctl = v.controller_screen("53")
    v.replace(_main(v), ctl)
    v.module = "53"
    return ctl


def _type_own_coding(v: FakeVcds) -> None:
    w = next(w for w in v.windows if w.title == "VCDS:  Coding")
    next(c for c in w.controls if c.cls == "Edit").text = "1234567"


def _leave_coding_typed(v: FakeVcds) -> None:
    ctl = _open_53(v)
    v.open_child(ctl, v.coding_screen("53"))
    _type_own_coding(v)


def _leave_clear_question(v: FakeVcds) -> None:
    ctl = _open_53(v)
    v.open_child(ctl, v.fault_screen("53"))
    _click(v, "Clear Codes - 05")


def _close_picker(v: FakeVcds) -> None:
    v.windows[:] = [w for w in v.windows if not w.title.startswith("<- Click for Expand")]


ACTS = {
    "unplug_usb": lambda w: w.v.unplug_usb(),
    "unplug_obd": lambda w: w.v.unplug_obd(),
    "ignition_off": lambda w: w.v.ignition_off(),
    "close_vcds": lambda w: w.v.close_all(),
    "freeze": lambda w: setattr(w.v, "hung", True),
    "busy": lambda w: w.v.after_busy(6, lambda: None),
    "user_back": lambda w: _click(w.v, "Done, Go Back", "Go Back", "Cancel"),
    "user_stop": lambda w: _click(w.v, "Stop"),
    "user_select": lambda w: _click(w.v, "Select"),
    "user_types_coding": lambda w: _type_own_coding(w.v),
    "then_unplug_on_snapshot": lambda w: w.v.trips.__setitem__("helper:snapshot", w.v.unplug_usb),
    "leave_message": lambda w: w.v.message("Remember to save your work", w.v.windows[0].hwnd),
    "leave_options": lambda w: w.v.push(w.v.options_screen(_main(w.v))),
    "open_other_module": lambda w: (w.v.replace(_main(w.v), w.v.controller_screen("01")),
                                    setattr(w.v, "module", "01")),
    "leave_coding_typed": lambda w: _leave_coding_typed(w.v),
    "leave_clear_question": lambda w: _leave_clear_question(w.v),
    "close_picker": lambda w: _close_picker(w.v),
    "leave_session_log": lambda w: w.v.session_log("Log-example.txt"),
    "restart_vcds": lambda w: w.v.close_all(),
    "usb_flap": lambda w: (w.v.unplug_usb(), w.v.plug_back()),
    "ignition_cycle": lambda w: (w.v.ignition_off(), w.v.plug_back()),
    "unplug_and_close": lambda w: (w.v.unplug_usb(), w.v.close_all()),
    "open_then_ignition_off": lambda w: (w.b.handle("module", {"action": "open", "address": "53"}),
                                         w.v.ignition_off()),
}


HARDWARE = {"unplug_usb", "unplug_obd", "ignition_off"}


# ------------------------------------------------------------------ the agent
def _call(w: _World, op_key: str, point: str, act) -> dict:
    op, args = OPS[op_key]
    args = copy.deepcopy(args)
    if point == "now":
        act(w)
    elif point != "between":
        w.v.trips[point] = lambda: act(w)
    if op != "change":
        return w.b.handle(op, args)
    prep = w.b.handle("change", {"action": "prepare", "expected_effect": "odd-user case", **args})
    if not prep.get("ok"):
        return prep
    if point == "between":
        act(w)
    return w.b.handle("change", {"action": "execute", "plan_id": prep["plan"]["plan_id"], "user_confirmed": True})


# ------------------------------------------------------------------ the promises
def _promises(case, w: _World, res, commits_before: int) -> None:
    cid, title, op_key, point, act, expect = case
    story = f"{cid} {title}: {json.dumps(res, default=str)[:900]}"
    assert isinstance(res, dict) and isinstance(res.get("ok"), bool), story
    json.dumps(res, default=str)
    code = "ok" if res["ok"] else res["error"]
    assert code != "internal_error", story
    assert code in expect, f"expected one of {sorted(expect)}\n{story}"
    if op_key == "scan" and res["ok"] and res.get("unreachable") and act in HARDWARE:
        assert res.get("warning"), "modules called unreachable with no word that the link was lost: " + story
    landed = w.commits()[commits_before:]
    if op_key not in WRITES:
        assert not landed, f"wrote without being asked: {landed}\n{story}"
        return
    args = OPS[op_key][1]
    target = args.get("address") or args.get("module")
    assert all(c["address"] == target for c in landed), f"wrote to another module than asked: {landed}\n{story}"
    planned = (args.get("params") or {}).get("new_coding")
    if planned and code != "incomplete_data":  # incomplete_data is the bridge saying the value differs
        assert all(c.get("value") in (None, planned) for c in landed), f"wrote another value: {landed}\n{story}"
    if res["ok"]:
        assert landed, f"ok, but nothing reached the module\n{story}"
    if landed and not res["ok"]:
        assert code in ("unknown_outcome", "incomplete_data"), f"it landed, yet the answer says it did not\n{story}"
        if code == "unknown_outcome":
            assert res.get("committed") is not False, story
    if OPS[op_key][0] == "change" and "plan_id" in json.dumps(res, default=str):
        journal = list((w.tmp / "runs").rglob("changes.jsonl"))
        assert journal and any('"stage": "intent"' in p.read_text(encoding="utf-8") for p in journal), story


def _recovers(case, w: _World) -> None:
    """The user puts the cable back, switches the ignition on and lets VCDS run; the agent gets back to work."""
    w.v.plug_back()
    w.v.hung = False
    _click(w.v, "No")  # a question they left open in VCDS: the bridge never answers it for them
    for op in ("back", "start", "back"):
        r = w.b.handle(op, {})
        if op == "back" and r.get("ok"):
            break
    st = w.b.handle("status", {})
    assert st["ok"] and (st.get("active_screen") or {}).get("screen") == "main", f"{case[0]} not back on main: {st}"
    again = w.b.handle("module", {"action": "faults", "address": "01"})
    assert again["ok"], f"{case[0]}: a plain read fails after the user put things right: {again}"


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_an_odd_user_cannot_make_the_bridge_lie_or_stick(case, tmp_path, monkeypatch):
    _VirtualClock(monkeypatch)
    w = _World(tmp_path)
    assert w.b.handle("start", {})["ok"]
    before = len(w.commits())
    res = _call(w, case[2], case[3], ACTS[case[4]])
    _promises(case, w, res, before)
    _recovers(case, w)
    w.b.handle("stop", {})


def test_a_scan_that_lost_the_car_halfway_says_so_before_any_module_is_blamed(tmp_path, monkeypatch):
    # Odd-user O03: the HEX-V2 pulled from the OBD port mid-scan came back as an ok scan, "battery ok", and three
    # modules "cannot be reached": an agent would have called them faulty.
    _VirtualClock(monkeypatch)
    w = _World(tmp_path)
    assert w.b.handle("start", {})["ok"]
    seen = [0]

    def third_module():
        seen[0] += 1
        if seen[0] == 3:
            w.v.unplug_obd()
        else:
            w.v.trips["scan:module"] = third_module
    w.v.trips["scan:module"] = third_module
    r = w.b.handle("autoscan", {})
    assert r["ok"] and r["end"]["power_lost"] and "scan again" in r["warning"]
    assert [m["address"] for m in r["unreachable"]] == ["17", "19", "53"]


def test_an_ignition_that_went_off_shows_in_the_scan_end_line():
    from vcds_bridge.parsers import _power_lost
    assert _power_lost(12.6, 12.4, "End---(Elapsed Time: 01:10, VBatt start/end: 12.6V/12.4V. VIgn 0.0V)---")["power_lost"]
    assert _power_lost(12.6, 12.4, "End---(Elapsed Time: 01:10, VBatt start/end: 12.6V/12.4V)---") == {}
    assert _power_lost(13.8, 0.0, "End-----(Elapsed Time: 00:46, VBatt start/end: 13.8V/0.0V. VIgn 0.0V)------")
