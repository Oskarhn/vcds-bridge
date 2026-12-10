"""The odd-user catalogue on a real car: the user does the odd thing, the runner checks the bridge's answer.

Run (VCDS shown, so you can see when to act):
  uv run python garage/odd-users-live.py --list
  uv run python garage/odd-users-live.py --only U01,U02 --module 53
  uv run python garage/odd-users-live.py --group U,O,I --coding 0000173   # a coding you chose for the module

The cases are proving-ground/odd_user_cases.py: 75 played exactly on the simulator, plus 25 only the car can
answer (K01-K25). On the car the moment is yours, so each case is judged against what the car holds afterwards:
- the answer is one the case allows (CUES tells you when to act);
- a write the bridge called refused or not done must have left the value as it was, and one it called verified
  must read back as asked;
- after you put things right, the agent gets back to VCDS's main screen and a plain read works.

Writes: by default every write case writes the value the module already has (coding, adaptation), so the car
ends as it began; pass --coding/--adapt-value to see a real change land (the runner offers to put the original
back). Clearing codes erases the module's stored codes and freeze frames: it runs only with --clear-module.
Output tests, Basic Settings and Security Access run only when you name the test, procedure or code. The runner
says what it will do and waits for Enter before each case.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proving-ground"))
from odd_user_cases import ACT_WORDS, CAR_ONLY, CASES, CUES, OPS, SIM_ONLY, WRITES  # noqa: E402

from vcds_bridge.config import state_dir  # noqa: E402
from vcds_bridge.daemon import DaemonClient  # noqa: E402
from vcds_bridge.parsers import redact_vins  # noqa: E402

NOTHING_DONE = {"rejected", "no_adapter", "no_communication", "no_vehicle", "vcds_exited"}


def _ask(text: str) -> str:
    return input(f"\n>>> {text}\n    [Enter] to go on, s to skip, q to stop: ").strip().lower()


class Runner:
    def __init__(self, a: argparse.Namespace):
        self.a = a
        self.cl = DaemonClient("odd-users-live")
        self.report: dict = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "module": a.module, "cases": []}

    def call(self, op: str, **args) -> dict:
        return redact_vins(self.cl.call(op, **args))

    # ---------------------------------------------------------- what the car holds
    def coding(self) -> str | None:
        f = self.call("module", action="open", address=self.a.module).get("controller_fields") or {}
        return f.get("Soft. Coding") or f.get("Coding")

    def adaptation(self) -> str | None:
        return self.call("module", action="read", function="adaptation", address=self.a.module,
                         channel=self.a.adapt_channel).get("stored_value")

    def holds(self, key: str):
        """What the car holds that this case's write could change."""
        if key == "coding":
            return self.coding()
        if key == "adapt":
            return self.adaptation()
        if key in ("clear", "clear17") and self.a.clear_module:
            return self.call("module", action="faults", address=self.a.clear_module).get("parsed_count")
        return None

    # ---------------------------------------------------------- the agent's call, with this car's values
    def args_for(self, key: str) -> tuple[str, dict] | str:
        op, args = OPS[key]
        args = json.loads(json.dumps(args))
        a = self.a
        if key in ("clear", "clear17"):
            if not a.clear_module:
                return "clearing codes needs --clear-module"
            return op, {**args, "address": a.clear_module}
        if "address" in args and key != "faults17":
            args["address"] = a.module
        if op != "change":
            return op, args
        args["module"] = a.module
        need = {"output": (a.output_test, "output tests need --output-test"),
                "basic": (a.procedure, "Basic Settings needs --procedure"),
                "login": (a.login, "Security Access needs --login")}
        if key in need and not need[key][0]:
            return need[key][1]
        if key == "coding":
            now = self.coding()
            if not now or now.lower() == "long coding":
                return "the module has no short coding the runner can write"
            args["params"] = {"new_coding": a.coding or now}
        elif key == "adapt":
            now = self.adaptation()
            if now is None:
                return f"adaptation channel {a.adapt_channel} could not be read"
            args["params"] = {"channel": a.adapt_channel, "new_value": a.adapt_value or now}
        elif key == "output":
            args["params"] = {"test": a.output_test, "run_seconds": 3}
        elif key == "basic":
            args["params"] = {"procedure": a.procedure}
        elif key == "login":
            args["params"] = {"code": a.login}
        return op, args

    def run_op(self, op: str, args: dict, point: str, words: str) -> dict:
        if op != "change":
            return self.call(op, **args)
        prep = self.call("change", action="prepare", expected_effect="odd-user live case", **args)
        if not prep.get("ok"):
            return prep
        if point == "between":
            _ask(f"NOW: {words}")
        return self.call("change", action="execute", plan_id=prep["plan"]["plan_id"], user_confirmed=True)

    # ---------------------------------------------------------- one case
    def case(self, cid: str, title: str, key: str, point: str, act: str, expect: set[str] | None) -> bool:
        words = ACT_WORDS.get(act, act)
        print(f"\n=== {cid} {title}")
        if act in SIM_ONLY:
            print("    simulator only, skipped")
            return True
        built = self.args_for(key)
        if isinstance(built, str):
            print(f"    skipped: {built}")
            self.report["cases"].append({"id": cid, "title": title, "verdict": "skipped", "why": built})
            return True
        op, args = built
        before = self.holds(key)
        answer = _ask(f"{cid}: the agent will call {op} {json.dumps(args)}.\n    You: {words}; "
                      f"{CUES.get(point, 'when it feels right')}.")
        if answer in ("q", "s"):
            return answer != "q"
        if point == "now":
            _ask(f"NOW: {words}")
        elif point != "between":
            print(f"    The agent starts now. {CUES.get(point, '')}: {words}.")
        t0 = time.monotonic()
        res = self.run_op(op, args, point, words)
        took = round(time.monotonic() - t0, 1)
        _ask("Put things right: USB and OBD plugged in, ignition on, VCDS open, any question answered.")
        recovered = self.recover()
        after = self.holds(key)
        verdict = judge(key, expect, res, before, after, args) if recovered else "FAIL no way back to work"
        print(f"    answer: {'ok' if res.get('ok') else res.get('error')} in {took} s -> {verdict}")
        if not res.get("ok"):
            print(f"    message: {str(res.get('message'))[:200]}")
        self.report["cases"].append({"id": cid, "title": title, "answer": res, "verdict": verdict,
                                     "seconds": took, "before": before, "after": after})
        self.save()
        return True

    def recover(self) -> bool:
        for op in ("back", "start", "back"):
            if op == "back" and self.call(op).get("ok"):
                break
            if op == "start":
                self.call(op)
        on_main = (self.call("status").get("active_screen") or {}).get("screen") == "main"
        again = self.call("module", action="faults", address="01")
        print(f"    back on main: {on_main}, a plain read: {'ok' if again.get('ok') else again.get('error')}")
        return on_main and bool(again.get("ok"))

    def save(self) -> None:
        d = state_dir() / "odd-users"
        d.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.strptime(self.report["started"], "%Y-%m-%d %H:%M:%S"))
        (d / f"{stamp}.json").write_text(json.dumps(self.report, indent=1, default=str), encoding="utf-8")


def judge(key: str, expect: set[str] | None, res: dict, before, after, args: dict) -> str:
    code = "ok" if res.get("ok") else res.get("error")
    if code == "internal_error":
        return "FAIL internal_error"
    if expect is not None and code not in expect:
        return f"FAIL answer {code}, expected one of {sorted(expect)}"
    if key in WRITES and before is not None:
        if code in NOTHING_DONE and after != before:
            return f"FAIL said nothing was written, but {before!r} became {after!r}"
        params = args.get("params") or {}
        asked = params.get("new_coding") or params.get("new_value")
        if res.get("outcome") == "verified" and asked and str(after).lower() != str(asked).lower():
            return f"FAIL called verified, but the car holds {after!r}"
    return "pass"


def restore(r: Runner, original: dict) -> None:
    """Offer to put back what --coding / --adapt-value changed (a write like any other: you say yes here)."""
    for key, value in original.items():
        if value is None or _ask(f"Put the original {key} {value!r} back on {r.a.module}?") != "":
            continue
        params = ({"new_coding": value} if key == "coding" else {"channel": r.a.adapt_channel, "new_value": value})
        prep = r.call("change", action="prepare", kind="coding" if key == "coding" else "adaptation",
                      module=r.a.module, params=params, expected_effect="restore after odd-user cases")
        if prep.get("ok"):
            done = r.call("change", action="execute", plan_id=prep["plan"]["plan_id"], user_confirmed=True)
            print(f"    restored {key}: {done.get('outcome') or done.get('error')}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--list", action="store_true", help="print the cases and stop")
    ap.add_argument("--only", default="", help="case ids, comma separated")
    ap.add_argument("--group", default="", help="first letters: U (USB), O (OBD), I (ignition), V (VCDS closed), "
                                                "F (frozen), C (clicks), K (car only)")
    ap.add_argument("--module", default="53")
    ap.add_argument("--coding", help="a coding you chose for --module; the runner offers to put the original back")
    ap.add_argument("--adapt-channel", default="1")
    ap.add_argument("--adapt-value", help="a value you chose for the channel; the original is offered back")
    ap.add_argument("--clear-module", help="module whose fault codes may be cleared")
    ap.add_argument("--output-test", help="output test name, as VCDS lists it")
    ap.add_argument("--procedure", help="Basic Settings procedure, as VCDS lists it")
    ap.add_argument("--login", help="Security Access code for --module")
    a = ap.parse_args()
    cases = [tuple(c) for c in CASES] + [(k, t, op, "during", instr, None) for k, t, op, instr in CAR_ONLY]
    only = {x.strip().upper() for x in a.only.split(",") if x.strip()}
    groups = {x.strip().upper() for x in a.group.split(",") if x.strip()}
    cases = [c for c in cases if (not only or c[0] in only) and (not groups or c[0][0] in groups)]
    if a.list:
        for c in cases:
            print(f"{c[0]}  {c[1]}  [{c[2]}; {ACT_WORDS.get(c[4], c[4])}; {CUES.get(c[3], '')}]")
        return 0
    r = Runner(a)
    r.call("start", visible=True)
    original = {"coding": r.coding() if a.coding else None, "adapt": r.adaptation() if a.adapt_value else None}
    try:
        for c in cases:
            if not r.case(*c):
                break
    finally:
        r.save()
        restore(r, original)
    fails = [c for c in r.report["cases"] if str(c.get("verdict", "")).startswith("FAIL")]
    print(f"\n{len(r.report['cases'])} cases, {len(fails)} failed. Report: {state_dir() / 'odd-users'}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
