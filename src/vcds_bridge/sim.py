"""Simulated VCDS speaking the vcdshelper protocol. TEST USE ONLY.

It models the screens and control texts observed on VCDS 26.9.0 (main
screen and Options verified live) plus the documented module screens. Car
data comes from a scenario dict. Everything it produces is labelled
simulated; it is evidence for the bridge's logic, never for a car.
"""
from __future__ import annotations

import itertools
import json
import os
import time
from pathlib import Path

from .errors import BridgeError



class W:
    """A simulated control."""
    _ids = itertools.count(1000)

    def __init__(self, cls, text="", kind=None, enabled=True, visible=True, rect=(0, 0, 10, 10), checked=None,
                 items=None, on_click=None, ctrl_id=None):
        self.hwnd = next(W._ids) * 2
        self.cls, self.text, self.kind = cls, text, kind
        self.enabled, self.visible, self.rect = enabled, visible, list(rect)
        self.checked, self.items, self.on_click = checked, items, on_click
        self.selected = 0 if items else -1
        self.id = ctrl_id or self.hwnd % 5000

    def raw(self, parent):
        d = {"hwnd": self.hwnd, "parent": parent, "depth": 1, "class": self.cls, "text": self.text, "id": self.id,
             "style": 0, "visible": self.visible, "enabled": self.enabled, "rect": self.rect}
        if self.cls == "Button":
            d["button_kind"] = self.kind or "push"
            if self.kind in ("checkbox", "radio"):
                d["checked"] = self.checked or 0
        if self.cls in ("ComboBox", "ListBox"):
            d["items"] = len(self.items or [])
            d["selected"] = self.selected
        if self.cls == "SysListView32":
            d["items"] = len(self.items or [])
            d["owner_data"] = False
            d["columns"] = len(self.items[0]) if self.items else 0
        return d


class Win:
    _ids = itertools.count(1)

    def __init__(self, title, controls, owner=0, cls="#32770"):
        self.hwnd = 70000 + next(Win._ids) * 2
        self.title, self.controls, self.owner, self.cls = title, controls, owner, cls
        self.enabled = True


def B(text, on_click=None, kind="push", **kw):
    return W("Button", text, kind=kind, on_click=on_click, **kw)


DEFAULT_SCENARIO = {
    "label": "SIMULATED Audi A4 B8 (8K), EPB in 53",
    "adapter": {"found": True, "vbat": 12.4, "vign": 12.1},
    "vin": "WAUZZZ8K0AA000000",
    "mileage": "123456km-76712miles",
    "chassis": "8K0",
    "modules": {
        "01": {"name": "Engine", "faults": "No fault code found."},
        "03": {"name": "ABS Brakes", "faults": "No fault code found.",
               "amv": [["Brake pressure", "0.0", "bar"], ["Vehicle speed", "0", "km/h"]]},
        "53": {"name": "Parking Brake", "faults":
               "1 Fault Found:\n03228 - Parking Brake Motor Left (V282)\n            "
               "008 - Implausible Signal - Intermittent\n             Freeze Frame:\n"
               "                    Fault Status: 00101000\n                    Fault Priority: 2\n"
               "                    Mileage: 123401 km\n                    Voltage terminal 30: 12.2 V\n",
               "amv": [["Parking brake motor current left", "0.00", "A"],
                       ["Parking brake motor current right", "0.00", "A"],
                       ["Brake pad thickness left", "6.2", "mm"],
                       ["Parking brake switch", "not operated", ""]],
               "coding": "0000172", "adaptation": {"Service mode": "off"},
               "basic_settings": ["Open for pad change", "Close after pad change"],
               "output_tests": ["Parking brake motor left", "Parking brake motor right"]},
        "17": {"name": "Instruments", "faults": "No fault code found."},
        "19": {"name": "CAN Gateway", "faults": "No fault code found."},
    },
}


class FakeVcds:
    def __init__(self, scenario: dict, vcds_dir: Path):
        self.sc = scenario
        self.dir = vcds_dir
        (vcds_dir / "Logs").mkdir(parents=True, exist_ok=True)
        (vcds_dir / "Scans").mkdir(parents=True, exist_ok=True)
        self.windows: list[Win] = []
        self.module: str | None = None
        self.coding = {a: m.get("coding", "0000000") for a, m in scenario["modules"].items()}
        self.adapt = {a: dict(m.get("adaptation", {})) for a, m in scenario["modules"].items()}
        self.faults = {a: m.get("faults", "No fault code found.") for a, m in scenario["modules"].items()}
        self.commits: list[dict] = []
        self.hung = False
        self.push(self.main())

    # ------------------------------------------------------------ screens
    def push(self, w: Win):
        if self.windows:
            if w.owner:
                for x in self.windows:
                    if x.hwnd == w.owner:
                        x.enabled = False
        self.windows.insert(0, w)
        return w

    def pop(self, w: Win):
        self.windows.remove(w)
        for x in self.windows:
            if x.hwnd == w.owner:
                x.enabled = True

    def replace(self, old: Win, new: Win):
        self.windows.remove(old)
        self.windows.insert(0, new)

    def message(self, text, owner, buttons=("OK",), on=None):
        m = Win("", [], owner=owner)
        def make(label):
            def click():
                self.pop(m)
                if on:
                    on(label)
            return B(label, click)
        m.controls = [W("Static", text, kind=None)] + [make(b) for b in buttons]
        return self.push(m)

    def main(self):
        w = Win("VCDS:  Main Screen", [])
        w.controls = [
            B("&Select", lambda: self.replace(w, self.select_screen())),
            B("A&uto-Scan", lambda: self.replace(w, self.autoscan_screen())),
            B("SRI &Reset"), B("&OBD-II"), B("App&lications"),
            B("O&ptions", lambda: self.push(self.options_screen(w))),
            B("&About"), B("E&xit"),
            W("Button", "Select Control Module", kind="groupbox", rect=(17, 102, 237, 224)),
            W("Button", "Auto-Scan", kind="groupbox", rect=(255, 102, 475, 224)),
            W("Static", "34716 Codes Loaded"),
        ]
        return w

    def options_screen(self, main):
        w = Win("VCDS Release 26.9.0:  Program Options", [], owner=main.hwnd)
        ad = self.sc["adapter"]

        def test():
            if not ad.get("found"):
                text = "Port Status: OK\nInterface: Not Found!"
            else:
                k = "OK" if ad.get("vbat", 0) > 9 else "NO POWER"
                text = (f"Port Status: OK\nInterface: Found!\n  Type: HEX-V2\n  Version:\n    CB: 0.4713.4\n"
                        f"    FW: 0.258\n  Status: {'OK' if k == 'OK' else 'Questionable'}\n"
                        f"    CAN: {'OK' if k == 'OK' else 'Testing'}, K1: {k}, K2: {k}\n"
                        f"    VBat: {ad.get('vbat', 0):.2f}V, Vign: {ad.get('vign', 0):.2f}V")
            self.message(text, w.hwnd)
        w.controls = [B("&Save", lambda: self.pop(w)), B("&Apply"), B("&Cancel", lambda: self.pop(w)),
                      W("SysTabControl32", "Tab1"),
                      W("Button", "Select Port", kind="groupbox", rect=(30, 130, 290, 240)),
                      B("&Test", test, rect=(50, 200, 190, 225)),
                      B("COM1", kind="radio", checked=0, rect=(50, 150, 100, 170)),
                      B("USB", kind="radio", checked=1, rect=(200, 150, 250, 170))]
        return w

    def select_screen(self):
        w = Win("VCDS:  Select Control Module", [])
        entry = W("Edit", "")

        def go():
            a = entry.text.strip().upper()
            mod = self.sc["modules"].get(a)
            if not self.sc["adapter"].get("found"):
                self.message("Interface not found!", w.hwnd)
            elif self.sc["adapter"].get("vbat", 0) < 9 or not mod or mod.get("no_response"):
                self.message(f"No Response from Controller {a}\nCheck that ignition is on.", w.hwnd)
            else:
                self.module = a
                self.replace(w, self.controller_screen(a))
        w.controls = [W("SysTabControl32", "Tab1"), W("Static", "Direct Entry"), entry, B("&Go!", go),
                      B("Go &Back", lambda: self.replace(w, self.main()))]
        return w

    def controller_screen(self, a):
        mod = self.sc["modules"][a]
        w = Win("VCDS:  Open Controller", [])

        def sub(factory):
            return lambda: self.replace(w, factory(a))
        w.controls = [
            W("Static", f"VAG Number: 8K0 907 801 {a}"), W("Static", f"Component: {mod['name']}"),
            W("Static", f"Soft. Coding: {self.coding[a]}"), W("Static", "Shop #: WSC 00000"),
            B("Fault Codes - 02", sub(self.fault_screen)), B("Meas. Blocks - 08"),
            B("Adv. Meas. Values", sub(self.amv_screen)), B("Basic Settings - 04", sub(self.bs_screen)),
            B("Coding - 07", sub(self.coding_screen)), B("Adaptation - 10", sub(self.adapt_screen)),
            B("Output Tests - 03", sub(self.ot_screen)), B("Security Access - 16"), B("Advanced ID - 1A"),
            B("Close Controller, Go Back - 06", lambda: self.replace(w, self.main())),
        ]
        return w

    def back(self, w, a):
        return lambda: self.replace(w, self.controller_screen(a))

    def fault_screen(self, a):
        w = Win("VCDS:  Fault Codes", [])
        txt = W("Edit", self.faults[a], rect=(0, 0, 600, 300))

        def clear():
            def confirmed(label):
                if label == "Yes":
                    self.commits.append({"op": "clear_codes", "address": a})
                    self.faults[a] = "No fault code found."
                    txt.text = self.faults[a]
            self.message("Are you sure you want to clear all fault codes?", w.hwnd, ("Yes", "No"), confirmed)
        w.controls = [txt, B("Display Freeze Frame Data", kind="checkbox", checked=1),
                      B("Copy Codes"), B("Save Codes"), B("Clear Codes - 05", clear),
                      B("Done, Go Back", self.back(w, a))]
        return w

    def amv_screen(self, a):
        w = Win("VCDS:  Advanced Measuring Values", [])
        rows = [[n, v, u] for n, v, u in self.sc["modules"][a].get("amv", [])]
        lv = W("SysListView32", "", items=rows)

        def log():
            self.push(self.log_screen(w, a, rows))
        w.controls = [W("Edit", ""), lv, B("Log", log), B("Save"), B("Graph"), B("Done, Go Back", self.back(w, a))]
        return w

    def log_screen(self, amv, a, rows):
        w = Win("VCDS:  Log", [], owner=amv.hwnd)
        state = {"start": None}

        def stop():
            names = [r[0] for r in rows]
            lines = [f"{time.strftime('%A,%d,%B,%Y,%H:%M:%S')}:00000,VCDS Version: Release 26.9.0 (x64)",
                     f"Address {a}: {self.sc['modules'][a]['name']}",
                     "Marker,TIME," + ",TIME,".join(names), ",STAMP," + ",STAMP,".join(r[2] for r in rows)]
            for i in range(5):
                cells = [""]
                for r in rows:
                    cells += [f"{i * 0.2:.2f}", r[1]]
                lines.append(",".join(cells))
            (self.dir / "Logs" / f"LOG-{a}-{int(time.time())}.CSV").write_text("\n".join(lines) + "\n")
        w.controls = [B("Start", lambda: state.update(start=time.time())), B("Stop", stop), B("Marker"),
                      B("Done, Close", lambda: self.pop(w))]
        return w

    def coding_screen(self, a):
        w = Win("VCDS:  Coding", [])
        field = W("Edit", self.coding[a])

        def doit():
            self.commits.append({"op": "coding", "address": a, "value": field.text})
            self.coding[a] = field.text
            self.message("Coding accepted.", w.hwnd)
        w.controls = [W("Static", f"Original coding: {self.coding[a]}"), field, B("Do It!", doit),
                      B("Long Coding Helper"), B("Cancel", self.back(w, a))]
        return w

    def adapt_screen(self, a):
        w = Win("VCDS:  Adaptation", [])
        names = list(self.adapt[a]) or ["(none)"]
        combo = W("ComboBox", "", items=names)
        newv = W("Edit", "")

        def doit():
            ch = names[combo.selected]
            self.commits.append({"op": "adaptation", "address": a, "channel": ch, "value": newv.text})
            self.adapt[a][ch] = newv.text
            self.message("Adaptation saved.", w.hwnd)
        w.controls = [combo, W("Static", "Stored value: " + str(list(self.adapt[a].values())[:1])),
                      W("Button", "New value", kind="groupbox", rect=(0, 100, 300, 200)),
                      newv, B("Test"), B("Do It!", doit),
                      B("Done, Go Back", self.back(w, a))]
        newv.rect = [10, 120, 200, 140]
        return w

    def bs_screen(self, a):
        w = Win("VCDS:  Basic Settings", [])
        combo = W("ComboBox", "", items=self.sc["modules"][a].get("basic_settings", ["(none)"]))
        status = W("Edit", "", rect=(0, 0, 500, 200))

        def go():
            proc = combo.items[combo.selected]
            self.commits.append({"op": "basic_settings", "address": a, "procedure": proc})
            status.text = f"{proc}: Running ... Finished correctly"
        w.controls = [combo, B("Go!", go), status, B("Done, Go Back", self.back(w, a))]
        return w

    def ot_screen(self, a):
        w = Win("VCDS:  Output Tests", [])
        combo = W("ComboBox", "", items=self.sc["modules"][a].get("output_tests", ["(none)"]))
        status = W("Static", "Idle")

        def start():
            self.commits.append({"op": "output_test", "address": a, "test": combo.items[combo.selected]})
            status.text = "Running"
        w.controls = [combo, B("Start", start), B("Stop", lambda: setattr(status, "text", "Stopped")), status,
                      B("Done, Go Back", self.back(w, a))]
        return w

    def autoscan_screen(self):
        w = Win("VCDS:  Auto-Scan", [])
        brand = W("ComboBox", "All brands", items=["All brands", "Audi", "VW"])
        combo = W("ComboBox", "", items=["MyAutoScan", "Auto-detect (CAN only)", "8K0 - Audi A4 (2008 > 2016)",
                                         "8V0 - Audi A3"])
        out = W("Edit", "", rect=(0, 0, 700, 400))
        start_btn = B("Start")

        def start():
            if self.sc["adapter"].get("vbat", 0) < 9:
                self.message("No response from Gateway. Check ignition.", w.hwnd)
                return
            out.text = self.autoscan_text()
        start_btn.on_click = start

        def save():
            name = f"Scan-{self.sc['vin']}-{time.strftime('%Y%m%d-%H%M')}-{self.sc['mileage']}.txt"
            (self.dir / "Logs" / name).write_text(out.text)
        w.controls = [brand, combo, start_btn, B("Stop"), B("Gateway Installation List"), B("Clear all DTCs"), out,
                      B("Copy"), B("Save", save), B("Close", lambda: self.replace(w, self.main()))]
        return w

    def autoscan_text(self) -> str:
        sc = self.sc
        L = [time.strftime("%A,%d,%B,%Y,%H:%M:%S") + ":00000", "VCDS -- Windows Based VAG/VAS Emulator",
             "VCDS Version: Release 26.9.0 (x64)", "Data version: 20261102 DS371.0", "www.Ross-Tech.com", "",
             f"VIN: {sc['vin']}   License Plate: ", f"Mileage: {sc['mileage']}", "", "-" * 80, "",
             f"Chassis Type: {sc['chassis']}", "Scan: " + " ".join(sorted(sc["modules"])), "",
             f"VIN: {sc['vin']}   Mileage: {sc['mileage']}", ""]
        for a, m in sorted(sc["modules"].items()):
            if m.get("no_response"):
                L.append(f"{a}-{m['name']} -- Status: Cannot be reached 1100")
            else:
                bad = "Fault" in self.faults[a]
                L.append(f"{a}-{m['name']} -- Status: {'Malfunction 0010' if bad else 'OK 0000'}")
        for a, m in sorted(sc["modules"].items()):
            L += ["-" * 79, f"Address {a}: {m['name']}       Labels: None"]
            if m.get("no_response"):
                L += ["Cannot be reached", ""]
                continue
            L += [f"   Part No: 8K0 907 801 {a}", f"   Component: {m['name']}", f"   Coding: {self.coding[a]}", ""]
            L += self.faults[a].splitlines() + [""]
        L.append("End----------------------(Elapsed Time: 01:12, VBatt start/end: 12.4V/12.3V)--------")
        return "\n".join(L)

    # ----------------------------------------------------------- protocol
    def all_controls(self):
        for w in self.windows:
            for c in w.controls:
                yield w, c

    def win(self, hwnd):
        return next((w for w in self.windows if w.hwnd == hwnd), None)

    def ctl(self, hwnd):
        return next(((w, c) for w, c in self.all_controls() if c.hwnd == hwnd), (None, None))

    def handle(self, op: str, a: dict) -> dict:
        if self.hung and op not in ("ping", "quit"):
            time.sleep(60)
        if op == "ping":
            return {"ok": True, "version": "sim"}
        if op == "processes":
            return {"ok": True, "processes": [{"pid": 4242, "exe": "VCDS.EXE"}] if self.windows else []}
        if op == "bind":
            return {"ok": True, "bound_pid": a.get("pid")}
        if op == "windows":
            return {"ok": True, "windows": [{"hwnd": w.hwnd, "owner": w.owner, "title": w.title, "class": w.cls,
                                             "visible": True, "enabled": w.enabled, "foreground": i == 0,
                                             "rect": [0, 0, 700, 450]} for i, w in enumerate(self.windows)]}
        if op == "snapshot":
            return {"ok": True, "windows": [{"hwnd": w.hwnd, "owner": w.owner, "title": w.title, "class": w.cls,
                                             "visible": True, "enabled": w.enabled, "foreground": i == 0,
                                             "rect": [0, 0, 700, 450],
                                             "controls": [c.raw(w.hwnd) for c in w.controls]}
                                            for i, w in enumerate(self.windows)]}
        if op == "tree":
            w = self.win(a["hwnd"])
            if not w:
                return {"ok": False, "error": "stale_view", "message": "gone"}
            return {"ok": True, "window": {"hwnd": w.hwnd}, "controls": [c.raw(w.hwnd) for c in w.controls],
                    "count": len(w.controls)}
        w, c = self.ctl(a.get("hwnd"))
        if op == "describe":
            return {"ok": True, "control": c.raw(w.hwnd)} if c else {"ok": False, "error": "stale_view"}
        if op == "capture":
            Path(a["path"]).write_bytes(_tiny_bmp())
            return {"ok": True, "width": 1, "height": 1, "method": "sim"}
        if op == "close":
            target = self.win(a["hwnd"])
            if target and target.owner:
                self.pop(target)
            return {"ok": True, "delivery": "posted"}
        if c is None:
            return {"ok": False, "error": "stale_view", "message": "control gone"}
        if op == "click":
            if c.kind in ("checkbox", "radio"):
                c.checked = 0 if c.checked else 1
            if c.on_click:
                c.on_click()
            return {"ok": True, "delivery": "posted"}
        if op == "set_text":
            c.text = a.get("text", "")
            return {"ok": True, "readback": c.text}
        if op == "select":
            c.selected = int(a.get("index", 0))
            return {"ok": True, "selected": c.selected}
        if op == "items":
            items = c.items or []
            off, lim = int(a.get("offset", 0)), int(a.get("limit", 200))
            rows = [r if isinstance(r, list) else [r] for r in items[off:off + lim]]
            return {"ok": True, "source": "sim", "total": len(items), "rows": rows, "owner_data": False,
                    "columns": ["Name", "Value", "Unit"] if c.cls == "SysListView32" else None}
        if op in ("key", "mouse", "command"):
            return {"ok": True, "delivery": "posted"}
        return {"ok": False, "error": "unsupported", "message": op}


def _tiny_bmp() -> bytes:
    import struct
    return (b"BM" + struct.pack("<IHHI", 58, 0, 0, 54) + struct.pack("<IiiHHIIiiII", 40, 1, 1, 1, 24, 0, 4, 0, 0, 0, 0)
            + b"\x00\x00\xff\x00")


class FakeHelper:
    """In-process stand-in for HelperProcess."""

    def __init__(self, vcds: FakeVcds):
        self.vcds = vcds
        self._alive = True

    @property
    def alive(self):
        return self._alive

    def call(self, op, timeout=10.0, **args):
        if not self._alive:
            raise BridgeError("helper_failed", "sim helper killed")
        if self.vcds.hung and op not in ("ping",):
            self._alive = False
            raise BridgeError("unknown_outcome" if op in ("click", "set_text", "select") else "timeout",
                              f"helper op '{op}' timed out (simulated hang)")
        return self.vcds.handle(op, args)

    def close(self):
        self._alive = False

    def restart(self):
        self._alive = True
        self.vcds.hung = False


def load_scenario() -> dict:
    p = os.environ.get("VCDS_BRIDGE_SIM_SCENARIO")
    return json.loads(Path(p).read_text()) if p else DEFAULT_SCENARIO
