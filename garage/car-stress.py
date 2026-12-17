"""Read-only stress loops for a car on a battery charger: the same reads many times, each answer checked
against the first, every call timed. A loop stops at its first wrong answer so it can be looked at.

Run:  uv run python garage/car-stress.py [--loops open,faults,scan,live,showhide] [--modules 01,03,17,19,53]
      (VCDS_BRIDGE_BACKEND=sim tries it on the simulator)
Nothing here changes the car. The report, VIN-redacted, goes to the bridge's state dir under car-stress/.
"""
from __future__ import annotations

import argparse
import json
import time

from vcds_bridge.config import state_dir
from vcds_bridge.daemon import DaemonClient
from vcds_bridge.parsers import redact_vins

ROUNDS = {"open": 20, "faults": 10, "scan": 10, "live": 1800, "showhide": 20}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--loops", default="open,faults,scan,live,showhide")
    ap.add_argument("--modules", default="01,03,17,19,53")
    ap.add_argument("--channels", default="", help="live data: 1-4 channel names on the last of --modules")
    ap.add_argument("--pause", type=float, default=1.0, help="seconds between module opens and fault reads")
    a = ap.parse_args()
    cl, mods = DaemonClient("car-stress"), [m.strip().upper() for m in a.modules.split(",") if m.strip()]
    report: dict = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "loops": {}}

    def call(op: str, **args) -> tuple[dict, float]:
        t = time.monotonic()
        r = redact_vins(cl.call(op, **args))
        return r, round(time.monotonic() - t, 2)

    quiet = []  # set when the bus stops answering: nothing more is sent, the car is left alone

    def run(name: str, steps, pause: float = 0.0, insane=lambda got: False) -> None:
        times, seen, bad = [], {}, None
        if quiet:
            report["loops"][name] = {"calls": 0, "max_s": 0, "avg_s": 0, "first_wrong": None,
                                     "skipped": "the bus went quiet in an earlier loop"}
            print(f"{name:<9} skipped: the bus went quiet in an earlier loop")
            return
        for key, op, args, judge in steps:
            r, took = call(op, **args)
            times.append(took)
            got = judge(r)
            if not r.get("ok", True) or seen.setdefault(key, got) != got or insane(got):
                bad = {"call": [op, args], "expected": seen.get(key), "got": got, "answer": r}
                if r.get("bus_quiet") or r.get("error") in ("bus_quiet", "no_vehicle"):
                    quiet.append(name)
                break
            time.sleep(pause)
        n = len(times)
        report["loops"][name] = {"calls": n, "max_s": max(times or [0]), "avg_s": round(sum(times) / max(n, 1), 2),
                                 "first_wrong": bad}
        print(f"{name:<9} {n:4} calls  avg {report['loops'][name]['avg_s']:5.2f} s  "
              f"max {report['loops'][name]['max_s']:5.2f} s  {'WRONG' if bad else 'ok'}")

    def codes(r: dict) -> list:
        return sorted(str(f.get("code")) for f in r.get("faults", []))

    call("start")
    loops = a.loops.split(",")
    if "open" in loops:
        run("open", [(m, "module", {"action": "open", "address": m}, lambda r: bool(r.get("functions")))
                     for _ in range(ROUNDS["open"]) for m in mods], a.pause)
    if "faults" in loops:
        run("faults", [(m, "module", {"action": "faults", "address": m}, codes)
                       for _ in range(ROUNDS["faults"]) for m in mods], a.pause)
    if "scan" in loops:
        counts = lambda r: {k: v.get("fault_count") for k, v in r.get("modules", {}).items()}  # noqa: E731
        # equal answers are not enough: ten scans that reach no module are equal too
        run("scan", [("scan", "autoscan", {}, counts) for _ in range(ROUNDS["scan"])], a.pause,
            insane=lambda got: sum(v is not None for v in got.values()) < 3)
    if "live" in loops and a.channels:
        sel, _ = call("measure", action="select", address=mods[-1], channels=a.channels.split(","))
        names = lambda r: [row[0] for t in r.get("tables", []) for row in t["rows"]]  # noqa: E731
        steps = [("live", "measure", {"action": "snapshot"}, names) for _ in range(ROUNDS["live"])]
        if sel.get("ok", True):
            run("live", steps)
        else:  # the channels could not be picked: say so, do not read an AMV that is not open
            report["loops"]["live"] = {"calls": 1, "max_s": 0, "avg_s": 0,
                                       "first_wrong": {"call": ["measure", "select"], "answer": sel}}
            print("live      select failed:", sel.get("error"), sel.get("message"))
            if sel.get("bus_quiet") or sel.get("error") in ("bus_quiet", "no_vehicle"):
                quiet.append("live")
    if "showhide" in loops:
        run("showhide", [(i % 2, "show", {"visible": bool(i % 2)}, lambda r: r.get("visible"))
                         for i in range(ROUNDS["showhide"])])
    if quiet:
        print(f"the bus went quiet in '{quiet[0]}': nothing more was sent. Wake the car, then run again.")
    out = state_dir() / "car-stress" / f"{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"report: {out}")
    return 1 if any(v["first_wrong"] for v in report["loops"].values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
