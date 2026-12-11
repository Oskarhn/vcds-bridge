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
    a = ap.parse_args()
    cl, mods = DaemonClient("car-stress"), [m.strip().upper() for m in a.modules.split(",") if m.strip()]
    report: dict = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "loops": {}}

    def call(op: str, **args) -> tuple[dict, float]:
        t = time.monotonic()
        r = redact_vins(cl.call(op, **args))
        return r, round(time.monotonic() - t, 2)

    def run(name: str, steps) -> None:
        times, seen, bad = [], {}, None
        for key, op, args, judge in steps:
            r, took = call(op, **args)
            times.append(took)
            got = judge(r)
            if not r.get("ok", True) or seen.setdefault(key, got) != got:
                bad = {"call": [op, args], "expected": seen.get(key), "got": got, "answer": r}
                break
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
                     for _ in range(ROUNDS["open"]) for m in mods])
    if "faults" in loops:
        run("faults", [(m, "module", {"action": "faults", "address": m}, codes)
                       for _ in range(ROUNDS["faults"]) for m in mods])
    if "scan" in loops:
        run("scan", [("scan", "autoscan", {},
                      lambda r: {k: v.get("fault_count") for k, v in r.get("modules", {}).items()})
                     for _ in range(ROUNDS["scan"])])
    if "live" in loops and a.channels:
        call("measure", action="select", address=mods[-1], channels=a.channels.split(","))
        names = lambda r: [row[0] for t in r.get("tables", []) for row in t["rows"]]  # noqa: E731
        run("live", [("live", "measure", {"action": "snapshot"}, names) for _ in range(ROUNDS["live"])])
    if "showhide" in loops:
        run("showhide", [(i % 2, "show", {"visible": bool(i % 2)}, lambda r: r.get("visible"))
                         for i in range(ROUNDS["showhide"])])
    out = state_dir() / "car-stress" / f"{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"report: {out}")
    return 1 if any(v["first_wrong"] for v in report["loops"].values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
