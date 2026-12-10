"""1000 different odd things on the PC while the bridge drives the real VCDS, each checked.

  uv run python garage/pc-chaos.py --list              # the cases, nothing run
  uv run python garage/pc-chaos.py --count 20 --yes    # the first 20
  uv run python garage/pc-chaos.py --yes               # all 1000 (about 75 minutes; the PC is busy meanwhile)
  uv run python garage/pc-chaos.py --from 400 --yes    # go on after a stop

Not with a car you are working on: some cases kill every VCDS.EXE, hang it, or close it; others fill the clipboard,
move the mouse and bring windows to the front. Keys go only to the script's own Notepad, or to VCDS.

A case is one disturbance (garage/pc_chaos.py: other programs, keystrokes, clicks, VCDS's window moved, hung or
killed, the clipboard held, other agents on the bridge...) at one moment (before, with, during or after) of one
bridge call, with VCDS out of sight or on screen. Cases are drawn with a fixed seed, so the list is the same
every run. No car is needed: without one, a fault read or an Auto-Scan must fail honestly.

Each case passes when:
- the answer is JSON with a known error code, never internal_error, and it comes back in time (no hang);
- it never claims what cannot be true without a car (a fault list, a found adapter);
- nothing was written (no change journal grew);
- VCDS out of sight never came to the front of the user's screen;
- afterwards the agent gets back to VCDS's main screen within 60 s, with one VCDS and no stray helpers.
One JSON line per case goes to the bridge's state folder under pc-chaos/.
"""
from __future__ import annotations

import argparse
import itertools
import json
import random
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pc_chaos import DISTURBANCES, World, foreground_pid, pids_named  # noqa: E402

from vcds_bridge.config import load_config  # noqa: E402
from vcds_bridge.daemon import DaemonClient  # noqa: E402
from vcds_bridge.errors import NEXT_STEPS  # noqa: E402
from vcds_bridge.parsers import redact_vins  # noqa: E402
from vcds_bridge.paths import state_dir  # noqa: E402
from vcds_bridge.winproc import exe_path  # noqa: E402

SEED, TOTAL = 20261210, 1000
KNOWN = set(NEXT_STEPS) - {"internal_error", "bad_request"}

# name -> (calls, seconds it may take). Without a car, fault reads and scans must fail.
OPS: dict[str, tuple[list[tuple[str, dict]], float]] = {
    "start": ([("start", {})], 90),
    "status": ([("status", {})], 20),
    "port_test": ([("port_test", {})], 90),
    "inspect": ([("inspect", {"include_static": False})], 30),
    "options_and_back": ([("act", {"action": "click", "selector": {"text": "Options", "screen": "main"}}),
                          ("back", {})], 60),
    "back": ([("back", {})], 30),
    "faults_01": ([("module", {"action": "faults", "address": "01"})], 120),
    "gateway_list": ([("autoscan", {"gateway_only": True})], 120),
    "screenshot": ([("screenshot", {})], 30),
    "events": ([("events", {"last": 5})], 20),
    "inspect_full": ([("inspect", {"include_static": True})], 30),
}
NO_CAR_MUST_FAIL = {"faults_01", "gateway_list"}
ADAPTER = False  # set in main(): a HEX-V2 on USB (not in a car). Then the answers must say no_vehicle, not no_adapter
VAGUE = {"not_found", "stale_view", "no_session"}
# before: the disturbance, then the call. with / into_1.5: the disturbance starts, the call 0.3 / 1.5 s into it
# (most calls take well under a second, so they run inside it). during_0.4: the call starts, the disturbance
# 0.4 s later (inside a port test or a gateway list). after: the call, then the disturbance, then the way back.
TIMINGS = {"before": None, "with": 0.3, "during_0.4": 0.4, "into_1.5": 1.5, "after": None}
MODES = ("hidden", "shown")


def cases() -> list[dict]:
    rnd = random.Random(SEED)
    pools = {}
    for d, (_, shown_only, _) in DISTURBANCES.items():
        combos = [c for c in itertools.product(OPS, TIMINGS, MODES) if not shown_only or c[2] == "shown"]
        rnd.shuffle(combos)
        pools[d] = combos
    out = []
    for d in itertools.cycle(sorted(pools)):  # round robin, so every disturbance gets about as many cases
        if len(out) >= TOTAL or not any(pools.values()):
            break
        if pools[d]:
            op, timing, mode = pools[d].pop()
            out.append({"disturbance": d, "op": op, "timing": timing, "mode": mode})
    out.sort(key=lambda c: MODES.index(c["mode"]))  # one switch to VCDS on screen, halfway
    for i, c in enumerate(out, 1):
        c["id"] = f"P{i:04d}"
    return out


class Runner:
    def __init__(self):
        self.out = state_dir() / "pc-chaos"
        self.out.mkdir(parents=True, exist_ok=True)
        self.report = self.out / time.strftime("%Y%m%d-%H%M%S.jsonl")
        self.cl = DaemonClient("pc-chaos")
        self.call("start")
        self.vcds_exe = load_config().vcds_exe or exe_path(self.call("status").get("vcds_pid") or 0)
        if not self.vcds_exe:
            raise SystemExit("VCDS was not found: start the bridge once by hand (vcds-bridge start)")

    def call(self, op: str, **args) -> dict:
        for _ in range(2):
            try:
                return self.cl.call(op, **args)
            except (EOFError, OSError):  # the daemon was stopped (other_client_stop): a new one starts
                self.cl = DaemonClient("pc-chaos")
        return {"ok": False, "error": "daemon_lost"}

    # ------------------------------------------------------------ before and after each case
    def ready(self, mode: str) -> tuple[bool, float, str]:
        """VCDS on its main screen, out of sight or on screen as the case wants. Returns (ok, seconds, why)."""
        t0 = time.monotonic()
        why = ""
        while time.monotonic() - t0 < 60:
            st = self.call("status")
            if not st.get("session") or st.get("vcds_running") is False:
                self.call("start", visible=(mode == "shown"))
            elif bool(st.get("visible")) != (mode == "shown"):
                self.call("show", visible=(mode == "shown"))
            self.call("back")
            ins = self.call("inspect", include_static=False)
            on_main = (ins.get("active_screen") or {}).get("screen") == "main"
            st = self.call("status")
            if on_main and bool(st.get("visible")) == (mode == "shown"):
                return True, round(time.monotonic() - t0, 1), ""
            why = f"{ins.get('error') or (ins.get('active_screen') or {}).get('screen')}, visible={st.get('visible')}"
            time.sleep(1)
        return False, round(time.monotonic() - t0, 1), why

    def journals(self) -> dict[str, int]:
        return {str(p): p.stat().st_size for p in (state_dir() / "runs").glob("*/*/changes.jsonl")}

    # ------------------------------------------------------------ one case
    def run_case(self, c: dict) -> dict:
        text, _, act = DISTURBANCES[c["disturbance"]]
        calls, limit = OPS[c["op"]]
        ok, _, why = self.ready(c["mode"])
        if not ok:
            return {**c, "verdict": f"SKIP could not get ready: {why}"}
        journals = self.journals()
        w = World(self.vcds_exe)
        rnd = random.Random(f"{SEED}-{c['id']}")
        stop = threading.Event()
        dist = threading.Thread(target=self._disturb, args=(act, w, rnd, stop), daemon=True)
        answer: dict = {}
        stolen: list[str] = []
        vcds_before = pids_named("VCDS.EXE")

        def agent():
            for op, args in calls:
                answer.clear()
                answer.update(self.call(op, **args))
                if not answer.get("ok"):
                    break
        agent_t = threading.Thread(target=agent, daemon=True)
        timer = None
        t0 = time.monotonic()
        if c["timing"] == "before":
            dist.start()
            dist.join(60)
            t0 = time.monotonic()
            agent_t.start()
        elif c["timing"] == "after":
            agent_t.start()
            agent_t.join(limit)
            dist.start()
        elif c["timing"] == "during_0.4":
            agent_t.start()
            timer = threading.Timer(TIMINGS[c["timing"]], dist.start)
            timer.start()
        else:
            dist.start()
            time.sleep(TIMINGS[c["timing"]])
            t0 = time.monotonic()
            agent_t.start()
        while agent_t.is_alive() and time.monotonic() - t0 < limit:
            if c["mode"] == "hidden" and "second_vcds" not in c["disturbance"] and foreground_pid() in vcds_before:
                stolen.append(f"{time.monotonic() - t0:.1f}s")
            time.sleep(0.05)
        took = round(time.monotonic() - t0, 1)
        hung = agent_t.is_alive()
        agent_t.join(240)  # let a hung call end before the next case
        if timer:
            timer.join()  # a fast call may end before the disturbance begins: it still happens, in full
        if dist.ident:
            dist.join(60)  # each disturbance ends by itself; stop is the safety net
        stop.set()
        if dist.ident:
            dist.join(30)
        w.cleanup()
        vcds_ended = bool(vcds_before - pids_named("VCDS.EXE"))  # before ready() starts a new one
        back, rec_s, rec_why = self.ready(c["mode"])
        left = {"vcds": len(pids_named("VCDS.EXE")), "helpers": len(pids_named("vcdshelper.exe"))}
        verdict = judge(c, answer, hung, took, limit, stolen, journals != self.journals(), back, rec_why, left,
                        vcds_ended)
        return {**c, "what": text, "answer": _short(answer), "seconds": took, "recovered_s": rec_s,
                "did": w.did[:5], "left": left, "verdict": verdict}

    @staticmethod
    def _disturb(act, w, rnd, stop) -> None:
        try:
            act(w, rnd, stop)
        except Exception as e:  # noqa: BLE001 - a disturbance that could not be done is noted, not fatal
            w.did.append(f"disturbance failed: {type(e).__name__}: {e}")


def _short(a: dict) -> dict:
    keep = ("ok", "error", "message", "outcome", "interface_found", "overview", "active_screen", "now_active",
            "user_action", "warning")
    return redact_vins({k: (str(a[k])[:240] if isinstance(a[k], str) else a[k]) for k in keep if k in a})


def judge(c, answer, hung, took, limit, stolen, wrote, back, rec_why, left, vcds_ended=False) -> str:
    code = "ok" if answer.get("ok") else answer.get("error")
    fails = []
    if hung:
        fails.append(f"no answer in {limit:.0f} s")
    elif "ok" not in answer:
        fails.append("answer has no ok field")
    elif code in ("internal_error", "bad_request") or (code != "ok" and code not in KNOWN):
        fails.append(f"answer {code}: {str(answer.get('message'))[:120]}")
    if code in VAGUE and vcds_ended:  # first run: VCDS had closed, but the answer said a control was missing
        fails.append(f"unclear answer {code}: {str(answer.get('message'))[:100]}")
    if c["op"] == "start" and code not in ("ok", "vcds_exited"):
        fails.append(f"start gave {code}: {str(answer.get('message'))[:100]}")
    if c["op"] in NO_CAR_MUST_FAIL and answer.get("ok"):
        fails.append("said ok without a car")
    if c["op"] == "port_test" and answer.get("ok") and bool(answer.get("interface_found")) != ADAPTER:
        fails.append("found an interface that is not plugged in" if not ADAPTER else
                     "missed the HEX-V2 that is plugged in")
    if ADAPTER and c["op"] in NO_CAR_MUST_FAIL and code in ("no_adapter", "no_communication"):
        fails.append(f"said {code} with the HEX-V2 on USB and no car (should be no_vehicle)")
    if wrote:
        fails.append("a change journal grew")
    if stolen:
        fails.append(f"hidden VCDS came to the front at {stolen[:3]}")
    if not back:
        fails.append(f"no way back to the main screen: {rec_why}")
    if left["vcds"] > 1:
        fails.append(f"{left['vcds']} VCDS running afterwards")
    if left["helpers"] > 2:
        fails.append(f"{left['helpers']} helpers running afterwards")
    return "FAIL " + "; ".join(fails) if fails else "pass"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--count", type=int, default=TOTAL)
    ap.add_argument("--from", dest="start", type=int, default=1, help="first case number")
    ap.add_argument("--only", default="", help="disturbance names, comma separated")
    ap.add_argument("--yes", action="store_true", help="I know it kills and hangs VCDS and uses the clipboard")
    a = ap.parse_args()
    todo = [c for c in cases() if int(c["id"][1:]) >= a.start]
    if a.only:
        names = set(a.only.split(","))
        todo = [c for c in todo if c["disturbance"] in names]
    todo = todo[:a.count]
    if a.list:
        for c in todo:
            print(c["id"], c["mode"], c["op"], c["timing"], c["disturbance"])
        print(len(todo), "cases,", len({c["disturbance"] for c in todo}), "disturbances")
        return 0
    if not a.yes:
        print("This kills, hangs and closes VCDS, uses the clipboard and moves the mouse. Close any VCDS you work "
              "in, then run again with --yes.")
        return 2
    global ADAPTER
    from vcds_bridge.usbprobe import adapter_on_usb
    ADAPTER = adapter_on_usb() is True
    print(f"HEX-V2 on USB: {ADAPTER}" + (" (not in a car: expecting no_vehicle)" if ADAPTER else ""))
    r = Runner()
    print(f"{len(todo)} cases; report {r.report}", flush=True)
    fails = 0
    for c in todo:
        res = r.run_case(c)
        fails += res["verdict"].startswith("FAIL")
        with open(r.report, "a", encoding="utf-8") as f:
            f.write(json.dumps(res, default=str, ensure_ascii=False) + "\n")
        print(f"{c['id']} {c['mode']:6} {c['op']:16} {c['timing']:10} {c['disturbance']:24} "
              f"{res.get('seconds', '-')}s -> {res['verdict'][:160]}", flush=True)
    r.call("stop")
    print(f"done: {len(todo)} cases, {fails} failed. Report: {r.report}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
