"""Read-only car session in one run: time each read, check fault lists against Auto-Scan, and see which
EPB adaptation channels (53: 20, 21) change when the parking brake is operated once by hand.

Run:  uv run python garage/car-check.py [--addresses 53,01,03] [--no-brake]
      (VCDS_BRIDGE_BACKEND=sim tries it on the simulator)
Nothing here changes the car: every call is a read. The report, VIN-redacted, stays in the bridge's state dir.
"""
from __future__ import annotations

import argparse
import json
import time

from vcds_bridge.config import state_dir
from vcds_bridge.daemon import DaemonClient
from vcds_bridge.parsers import redact_vins

EPB = "53"
EPB_CHANNELS = ("20", "21")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--addresses", default="53,01,03", help="modules whose fault lists are read and timed")
    ap.add_argument("--no-brake", action="store_true", help="skip the parking-brake step")
    a = ap.parse_args()
    cl = DaemonClient("car-check")
    report: dict = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "steps": []}

    def step(name: str, op: str, **args) -> dict:
        t = time.monotonic()
        r = redact_vins(cl.call(op, **args))
        took = round(time.monotonic() - t, 1)
        report["steps"].append({"step": name, "seconds": took, "ok": r.get("ok", True), "result": r})
        print(f"{name:<34} {took:6.1f} s  {'ok' if r.get('ok', True) else r.get('error')}")
        return r

    step("start", "start")
    pt = step("port test", "port_test")
    if not pt.get("ignition_on"):
        print("Ignition looks off (VIgn); switch it on and run again.")
        return _save(report)
    scan = step("auto-scan", "autoscan")
    counts = {m: d.get("fault_count") for m, d in scan.get("modules", {}).items()}

    checks = []
    for addr in [x.strip().upper() for x in a.addresses.split(",") if x.strip()]:
        if addr not in counts:
            print(f"  {addr}: not in the Auto-Scan, skipped")
            continue
        first = step(f"faults {addr} (opens module)", "module", action="faults", address=addr)
        again = step(f"faults {addr} (module open)", "module", action="faults", address=addr)
        for label, r in (("first", first), ("again", again)):
            got = r.get("parsed_count")
            checks.append({"address": addr, "read": label, "auto_scan": counts[addr], "parsed": got,
                           "complete": r.get("complete"),
                           "freeze_frames": sum(bool(f.get("freeze_frame")) for f in r.get("faults", []))})
            flag = "" if got == counts[addr] and r.get("complete") else "   <-- check"
            print(f"  {addr} {label}: Auto-Scan {counts[addr]}, read {got}, complete={r.get('complete')}{flag}")
    report["fault_checks"] = checks

    adv = step("advanced id 53", "module", action="read", address=EPB, function="advanced_id")
    print(f"  {adv.get('total')} lines, last: {(adv.get('lines') or [''])[-1][:40]!r}")
    listed = step("adaptation list 53", "module", action="read", address=EPB, function="adaptation")
    names = listed.get("channels", [])
    print(f"  {len(names)} channels listed")
    if names:
        step("adaptation 53 by name (first)", "module", action="read", address=EPB, function="adaptation",
             channel=names[0])
    step("adaptation 53 channel 1 by number", "module", action="read", address=EPB, function="adaptation",
         channel="1")
    before = {ch: step(f"adaptation 53 channel {ch}", "module", action="read", address=EPB,
                       function="adaptation", channel=ch) for ch in EPB_CHANNELS}

    if not a.no_brake:
        input("\nOperate the parking brake once (apply, then release), then press Enter... ")
        after = {ch: step(f"adaptation 53 channel {ch} (after)", "module", action="read", address=EPB,
                          function="adaptation", channel=ch) for ch in EPB_CHANNELS}
        report["brake"] = {}
        for ch in EPB_CHANNELS:
            b, f = (_values(x[ch]) for x in (before, after))
            report["brake"][ch] = {"before": b, "after": f, "changed": b != f}
            print(f"  channel {ch}: {b} -> {f}{'   CHANGED' if b != f else ''}")
    return _save(report)


def _values(r: dict) -> dict:
    return {k: r.get(k) for k in ("channel", "available", "stored_value", "min", "max", "message")
            if r.get(k) is not None}


def _save(report: dict) -> int:
    path = state_dir() / f"car-check-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(report, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"\nreport: {path}")
    return 0 if all(s["ok"] for s in report["steps"]) else 2


if __name__ == "__main__":
    raise SystemExit(main())
