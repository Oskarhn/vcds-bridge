"""A monkey on the simulator: seeded random runs where a user who has never used a PC clicks anything in VCDS,
closes windows, types nonsense, kills VCDS and freezes the helper, while an agent sends random (often absurd)
calls. After every step the bridge must hold its promises:

1. every answer is JSON with ok, and an error is one of the known codes, never internal_error;
2. nothing is written to the car unless the call said user_confirmed=true (the user's own clicks may write);
3. once the user stops, the agent gets back to the main screen.

Earlier stress passes tried one odd thing at a time. This one mixes them at random, on a virtual clock so the
bridge's real waits (up to 45 s) cost no wall time. A failing seed reproduces exactly: run_monkey(seed).
"""
from __future__ import annotations

import copy
import json
import random
import time

import pytest

from vcds_bridge import config
from vcds_bridge.approval import ScriptedApprover
from vcds_bridge.bridge import Bridge
from vcds_bridge.config import Config
from vcds_bridge.errors import NEXT_STEPS
from vcds_bridge.sim import DEFAULT_SCENARIO, FakeHelper, FakeVcds

ADDRESSES = ["01", "03", "17", "19", "53", "77", "0x53", "5", 53, "zz", "", None, "Engine"]
NONSENSE = ["", " ", "x" * 3000, "Ø", "\n\r\t", "<b>", "'; DROP TABLE", "1e309", "-1", "😀"]


class _VirtualClock:
    def __init__(self, monkeypatch):
        self.now = 1_000_000.0
        monkeypatch.setattr(config, "PACE", 1.0)
        monkeypatch.setattr(time, "time", lambda: self.now)
        monkeypatch.setattr(time, "monotonic", lambda: self.now)
        monkeypatch.setattr(time, "sleep", self.sleep)

    def sleep(self, s):
        self.now += max(0.0, s)


def _bridge(tmp_path):
    holder = {}

    def factory():
        holder["vcds"] = FakeVcds(copy.deepcopy(DEFAULT_SCENARIO), tmp_path / "vcds")
        return FakeHelper(holder["vcds"])
    cfg = Config(backend="sim", runs_dir=str(tmp_path / "runs"), vcds_exe=str(tmp_path / "vcds" / "VCDS.EXE"))
    return Bridge(cfg, approver=ScriptedApprover(), helper_factory=factory), holder


# ------------------------------------------------------------- the user
def _user_does_something(rng: random.Random, vcds: FakeVcds) -> str:
    """What a user who has never used a PC might do to VCDS directly, behind the bridge's back."""
    wins = [w for w in vcds.windows if w.enabled] or vcds.windows
    pick = rng.random()
    if not wins:
        return "nothing to do (VCDS closed)"
    w = rng.choice(wins)
    clickable = [c for c in w.controls if c.cls == "Button" and c.enabled and c.visible]
    if pick < 0.45 and clickable:
        c = rng.choice(clickable)
        if c.kind in ("checkbox", "radio"):
            c.checked = 0 if c.checked else 1
        if c.on_click:
            c.on_click()
        return f"clicked {c.text!r} on {w.title!r}"
    if pick < 0.6 and w.owner:
        vcds.pop(w)
        return f"closed {w.title!r} with its X"
    if pick < 0.72:
        edits = [c for c in w.controls if c.cls == "Edit"]
        if edits:
            rng.choice(edits).text = rng.choice(NONSENSE)
            return f"typed nonsense into {w.title!r}"
    if pick < 0.78:
        vcds.windows.clear()
        return "closed VCDS completely"
    if pick < 0.84:
        vcds.hung = True
        return "froze VCDS's helper"
    if pick < 0.9:
        vcds.after_busy(rng.randint(1, 6), lambda: None)
        return "made VCDS busy (talking to the car)"
    return "did nothing"


# ------------------------------------------------------------ the agent
def _agent_call(rng: random.Random, last_refs: list[str]) -> tuple[str, dict]:
    a = rng.choice(ADDRESSES)
    ref = rng.choice(last_refs) if last_refs and rng.random() < 0.8 else rng.choice(["c1", "c0", "w1.c2", "", None])
    yes = rng.random() < 0.15  # a careless agent that claims consent now and then
    calls = [
        ("status", {}), ("inspect", {"include_static": rng.random() < 0.5}), ("back", {}), ("events", {"last": 5}),
        ("act", {"action": rng.choice(["click", "click", "close", "key", "set_text", "select", "mouse", "command"]),
                 "ref": ref, "text": rng.choice(NONSENSE), "index": rng.randint(-2, 5), "id": rng.randint(-1, 70000),
                 **({"user_confirmed": True} if yes else {})}),
        ("act", {"action": "click", "selector": {"text": rng.choice(["Options", "Select", "Cancel", "Go Back",
                                                                      "Clear Codes - 05", "Do It!", "Yes", "OK"])}}),
        ("read", {"ref": ref, "offset": rng.choice([0, 3, -1]), "limit": rng.choice([1, 200, 0])}),
        ("screenshot", {"ref": ref} if rng.random() < 0.3 else {}),
        ("port_test", {}), ("autoscan", {"timeout": rng.choice([5, 30, 0])}),
        ("module", {"action": rng.choice(["open", "faults", "close", "read"]), "address": a,
                    "function": rng.choice([None, "advanced_id", "readiness", "adaptation", "nope"])}),
        ("measure", {"action": rng.choice(["channels", "select", "snapshot", "blocks"]), "address": a,
                     "channels": rng.choice([None, ["1"], ["zz"], []]), "groups": rng.choice([None, ["1"], ["999"]])}),
        ("clear_codes", {"address": a, **({"user_confirmed": True} if yes else {})}),
        ("change", {"action": rng.choice(["prepare", "execute"]),
                    "kind": rng.choice(["coding", "adaptation", "basic_settings", "output_test", None]),
                    "module": a, "params": rng.choice([None, {}, {"new_coding": "0000000"}]),
                    "plan_id": rng.choice([None, "nope"]), **({"user_confirmed": True} if yes else {})}),
        ("start", {}), ("stop", {}), ("lease", {"action": rng.choice(["status", "release"])}),
    ]
    return rng.choice(calls)


def _refs(res: dict) -> list[str]:
    return [c["ref"] for s in res.get("screens", []) for c in s.get("controls", [])]


def _check(op: str, args: dict, res, writes_before: int, writes_after: int, story: list[str]) -> None:
    where = "\n".join(story[-12:])
    assert isinstance(res, dict) and isinstance(res.get("ok"), bool), f"{op} gave {res!r}\n{where}"
    json.dumps(res, default=str)
    if not res["ok"]:
        assert res["error"] in NEXT_STEPS and res["error"] != "internal_error", f"{op}: {res}\n{where}"
    if writes_after > writes_before:
        assert args.get("user_confirmed") is True, f"{op} wrote without a yes: {args}\n{where}"


def run_monkey(seed: int, steps: int, tmp_path, monkeypatch) -> list[str]:
    rng = random.Random(seed)
    _VirtualClock(monkeypatch)
    b, holder = _bridge(tmp_path)
    story = [f"seed {seed}"]
    refs: list[str] = []
    need_start = False
    assert b.handle("start", {})["ok"]
    for _ in range(steps):
        vcds = holder["vcds"]
        if rng.random() < 0.35:
            story.append("user: " + _user_does_something(rng, vcds))
            continue
        op, args = _agent_call(rng, refs)
        if need_start and rng.random() < 0.8:  # a sensible agent follows the error's next_step
            op, args = "start", {}
        before = len(vcds.commits)
        res = b.handle(op, args)
        after = len(vcds.commits)  # the VCDS this call started on, even if a start replaced it
        story.append(f"agent: {op} {json.dumps(args, default=str)[:90]} -> "
                     f"{'ok' if res.get('ok') else res.get('error')}")
        _check(op, args, res, before, after, story)
        refs = _refs(res) or refs
        need_start = res.get("error") in ("no_session", "vcds_exited")
    # The user stops; the agent must get VCDS back to the main screen with at most a fresh start.
    holder["vcds"].hung = False
    for op in ("back", "start", "back"):
        res = b.handle(op, {})
        if op == "back" and res.get("ok"):
            break
    status = b.handle("status", {})
    assert status["ok"] and (status.get("active_screen") or {}).get("screen") == "main", \
        f"not back on the main screen: {status}\n" + "\n".join(story[-15:])
    b.handle("stop", {})
    return story


@pytest.mark.parametrize("seed", range(40))
def test_a_monkey_cannot_break_the_bridge(seed, tmp_path, monkeypatch):
    run_monkey(seed, 40, tmp_path, monkeypatch)


def test_a_selector_on_a_frozen_vcds_says_busy_not_missing(make_bridge):
    # Live 26.9.0: with VCDS suspended, clicking "Options" by text said not_found; the button was there.
    b = make_bridge()
    b.vcds.busy = True
    r = b.handle("act", {"action": "click", "selector": {"text": "Options", "screen": "main"}})
    assert r["error"] == "vcds_busy"


def test_a_vcds_that_never_answers_is_named_and_stop_still_works(tmp_path, monkeypatch):
    # Live 26.9.0, VCDS suspended: back waited out the whole busy budget, then said only "timeout".
    clock = _VirtualClock(monkeypatch)
    b, holder = _bridge(tmp_path)
    assert b.handle("start", {})["ok"]
    holder["vcds"].busy = True
    r = b.handle("back", {})
    assert r["error"] == "vcds_unresponsive" and "stop" in r["next_step"]
    t = clock.now
    assert b.handle("stop", {})["ok"] and clock.now - t < 10


def test_a_runs_folder_that_cannot_be_written_moves_the_files_not_the_session(tmp_path):
    # A user saved a file named "runs" where the folder should be: every start used to fail with internal_error.
    b, _ = _bridge(tmp_path)
    (tmp_path / "runs").write_text("my notes")
    r = b.handle("start", {})
    assert r["ok"] and "cannot be written" in r["runs_notice"]
    scan = b.handle("autoscan", {})
    assert scan["ok"] and "vcds-bridge-runs" in scan["report_file"]
    b.handle("stop", {})


def test_a_short_wait_that_ends_on_a_busy_vcds_is_a_timeout_not_a_hang(tmp_path, monkeypatch):
    _VirtualClock(monkeypatch)
    b, holder = _bridge(tmp_path)
    b.handle("start", {})
    s = b.session
    s._busy_budget = 0  # the op's busy budget is already spent: no long wait
    holder["vcds"].busy = True
    with pytest.raises(Exception) as e:
        s.wait_for(lambda x: None, 5)
    assert e.value.code == "timeout"
