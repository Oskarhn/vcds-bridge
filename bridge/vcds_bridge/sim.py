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
        self.checks = None  # list-view rows with LVS_EX_CHECKBOXES
        self.on_check = None
        self.on_select = None  # real VCDS acts on CBN_SELCHANGE (Adaptation reads the chosen channel)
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
            d["checkboxes"] = self.checks is not None
            d["owner_data"] = False
            d["columns"] = len(self.items[0]) if self.items else 0
        return d


class Win:
    _ids = itertools.count(1)

    def __init__(self, title, controls, owner=0, cls="#32770"):
        self.hwnd = 70000 + next(Win._ids) * 2
        self.title, self.controls, self.owner, self.cls = title, controls, owner, cls
        self.enabled = True
        self.shown = True  # False: another program hid it (ShowWindow SW_HIDE)
        self.on_tick = None  # called on every helper call: lets a window change over time


def B(text, on_click=None, kind="push", **kw):
    return W("Button", text, kind=kind, on_click=on_click, **kw)


DEFAULT_SCENARIO = {
    "label": "SIMULATED Audi A4 B8 (8K), EPB in 53",
    "adapter": {"found": True, "vbat": 12.4, "vign": 12.1},
    "vin": "WAUZZZ8K0AA000000",
    "mileage": "123456km-76712miles",
    "chassis": "8K0",
    "modules": {
        "01": {"name": "Engine", "faults": "No fault code found.",
               "readiness": {"Readiness Status:": "0010 0001", "Exhaust Gas Recirculation": "Passed",
                             "Oxygen Sensor(s)": "Failed or Incomplete", "Catalyst Heating": "Passed"}},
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
               # Measuring blocks as 26.9.0 shows them on a 4F EPB: group -> (title, [value, label line 1, line 2]).
               "blocks": {"001": ["General", [["01010100", "System", "Configuration"],
                                              ["11111111", "Brake Pad", "Replacement Mode"],
                                              ["8.00 m/s^2", "Maximum ECD", "Deceleration"],
                                              ["11111111", "Transmission", "Type"]]],
                          "003": ["", [["0.000 A", "Shut-Off Current", "Left (Calculated)"],
                                       ["0.000 A", "Shut-Off Current", "Right (Calculated)"],
                                       ["0.0", "Brake Status", "(Left)"], ["0.0", "Brake Status", "(Right)"]]]},
               "coding": "0000172", "adaptation": {"Service mode": "off", "Left Parking Brake Caliper Motor Actuation Counter": "1"},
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
        self.sa_granted: dict[str, bool] = {}
        self.controller_opens: list[str] = []
        self.hung = False
        self.busy = False  # UI thread not answering window messages (helper reports windows as busy)
        self.select_clicks_seen = 0
        self.after_push = None  # a second window that opens together with the next screen
        self.tickers: list = []  # pending after_busy countdowns, one step per helper call
        self.dead = False  # closed by the user: nothing it was doing goes on, no window comes back
        self.lingers = 0  # process checks that still see VCDS after its windows are gone
        self.trips: dict = {}  # point name -> what the user does right there (see _trip and the hardware section)
        self.push(self.main())

    # ------------------------------------- the cable, the car and the user (SIMULATED, not seen live)
    # What 26.9.0 does when the HEX-V2 is pulled or the ignition goes off in the middle of a session is not
    # verified yet (logbook/testplan C-tests). These model a plausible worst case: a dialog over whatever is
    # open, no write when the link is down at the click, values that stop, modules that are no longer reached.
    LINK_LOST = "Too many communication errors to continue!"

    def close_all(self):
        self.dead = True
        self.windows.clear()
        self.tickers.clear()

    def link_error(self) -> str | None:
        if self.dead:
            return "VCDS closed"
        ad = self.sc["adapter"]
        if not ad.get("found"):
            return "Interface not found!"
        if ad.get("vbat", 0) < 9 or ad.get("vign", 12.0) < 9:
            return "No Response from Controller!"
        return None

    def unplug_usb(self):
        self.sc["adapter"]["found"] = False
        self._link_lost()

    def unplug_obd(self):  # the HEX-V2 takes its power from the OBD port
        self.sc["adapter"].update(vbat=0.0, vign=0.0)
        self._link_lost()

    def ignition_off(self):
        self.sc["adapter"]["vign"] = 0.0
        self._link_lost()

    def plug_back(self):
        self.sc["adapter"].update(found=True, vbat=12.4, vign=12.1)

    def _link_lost(self):
        ctl = next((w for w in self.windows if w.title.startswith("VCDS:  Open Controller")), None)
        if ctl is None:
            return
        self.sa_granted.clear()
        for c in ctl.controls:
            if c.cls == "Static" and c.text in ("CAN", "CAN init...", "KLine Init Failed"):
                c.text = "Lost"
        self.message(self.LINK_LOST, self.windows[0].hwnd)

    def _trip(self, point: str):
        fn = self.trips.pop(point, None)
        if fn:
            fn()

    # ------------------------------------------------------------ screens
    def push(self, w: Win):
        if self.dead:
            return w
        if self.windows:
            if w.owner:
                for x in self.windows:
                    if x.hwnd == w.owner:
                        x.enabled = False
        self.windows.insert(0, w)
        return w

    def after_busy(self, calls: int, then, busy: bool = True):
        """Live 26.9.0: some steps block VCDS's UI thread (e.g. Select waited 30 s for the bus)."""
        if not calls:
            return then()
        left = [calls]
        self.busy = busy

        def tick():
            left[0] -= 1
            if left[0] <= 0:
                self.tickers.remove(tick)
                self.busy = any(getattr(t, "busy", False) for t in self.tickers)
                then()
        tick.busy = busy
        self.tickers.append(tick)  # on VCDS, not a window: the user may close or replace that window meanwhile

    def pop(self, w: Win):
        if w not in self.windows:  # already closed by the user
            return
        self.windows.remove(w)
        for x in self.windows:
            if x.hwnd == w.owner:
                x.enabled = True

    def replace(self, old: Win, new: Win):
        if self.dead:
            return
        if old in self.windows:
            self.windows.remove(old)
        self.windows.insert(0, new)
        if self.after_push:
            self.windows.insert(0, self.after_push)
            self.after_push = None

    def message(self, text, owner, buttons=("OK",), on=None, title=""):
        m = Win(title, [], owner=owner)
        # Standard MessageBox ids. Live 26.9.0: a box with one OK gives it IDCANCEL (2) (logbook/windows-live.md).
        ids = {"OK": 2} if tuple(buttons) == ("OK",) else {"OK": 1, "Cancel": 2, "Yes": 6, "No": 7}

        def make(label):
            def click():
                self.pop(m)
                if on:
                    on(label)
            return B(label, click, ctrl_id=ids.get(label))
        m.controls = [W("Static", text, kind=None)] + [make(b) for b in buttons]
        return self.push(m)

    def main(self):
        w = Win("VCDS:  Main Screen", [])
        w.controls = [
            B("&Select", lambda: self.select_click(w)),
            B("A&uto-Scan", lambda: self.replace(w, self.autoscan_screen())),
            B("SRI &Reset"), B("&OBD-II"), B("App&lications", lambda: self.replace(w, self.applications_screen())),
            B("O&ptions", lambda: self.push(self.options_screen(w))),
            B("&About"), B("E&xit"),
            W("Button", "Select Control Module", kind="groupbox", rect=(17, 102, 237, 224)),
            W("Button", "Auto-Scan", kind="groupbox", rect=(255, 102, 475, 224)),
            W("Static", "Release 26.9.0"),  # as on the live 26.9.0 main screen
            W("Static", "34716 Codes Loaded"),
        ]
        return w

    def select_click(self, w: Win):
        lost = self.sc.get("select_clicks_lost", 0)  # live 2026-12-08: a fresh visible VCDS ignored the first Select
        if self.select_clicks_seen < lost:
            self.select_clicks_seen += 1
            return
        self.after_busy(self.sc.get("select_busy_calls", 0), lambda: self.replace(w, self.select_screen()))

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
            self.message(text, w.hwnd, title="VCDS Release 26.9.0:  Port Test")  # titled, as on 26.9.0
        w.controls = [B("&Save", lambda: self.pop(w)), B("&Apply"), B("&Cancel", lambda: self.pop(w)),
                      W("SysTabControl32", "Tab1"),
                      W("Button", "Select Port", kind="groupbox", rect=(30, 130, 290, 240)),
                      B("&Test", test, rect=(50, 200, 190, 225)),
                      B("COM1", kind="radio", checked=0, rect=(50, 150, 100, 170)),
                      B("USB", kind="radio", checked=1, rect=(200, 150, 250, 170))]
        return w

    def select_screen(self):
        # Live 26.9.0 with a car: "VCDS Release 26.9.0:   Select Control Module - <VIN read from the gateway>"
        vin = self.sc.get("vin")
        w = Win(f"VCDS:  Select Control Module - {vin}" if vin else "VCDS:  Select Control Module", [])
        entry = W("Edit", "")

        def go():
            self._trip("select")
            a = entry.text.strip().upper()
            mod = self.sc["modules"].get(a)
            if not self.sc["adapter"].get("found"):
                self.message("Interface not found!", w.hwnd)
            elif self.link_error() or not mod or mod.get("no_response"):
                # Live 26.9.0: the UI thread blocks while VCDS retries the module; the helper sees "busy".
                self.after_busy(self.sc.get("connect_busy_calls", 0),
                                lambda: self.message("No Response from Controller!", w.hwnd))
            elif mod.get("fails_after_open"):
                # Live 4F, address 08: the controller screen looks open, then "KLine Init Failed" and a message.
                ctl = self.controller_screen(a, status="KLine Init Failed")
                for c in ctl.controls:
                    if c.text.startswith("Fault Codes"):
                        c.enabled = False
                self.replace(w, ctl)
                self.after_busy(3, lambda: self.message("No Response from Controller!", ctl.hwnd), busy=False)
            elif mod.get("drops_during_init"):
                # Live 4F: the controller screen shows "CAN init..." with buttons enabled, then gives up.
                ctl = self.controller_screen(a, status="CAN init...")
                self.replace(w, ctl)
                self.after_busy(4, lambda: self.message("No Response from Controller!", ctl.hwnd), busy=False)
            else:
                self.module = a
                self.replace(w, self.controller_screen(a))
        w.controls = [W("SysTabControl32", "Tab1"), W("Static", "Direct Entry"), entry, B("&Go!", go),
                      B("Go &Back", lambda: self.replace(w, self.main()))]
        return w

    def controller_screen(self, a, status="CAN"):
        mod = self.sc["modules"][a]
        w = Win("VCDS:  Open Controller", [])

        self.controller_opens.append(a)
        w = Win(f"VCDS:  Open Controller ({a} - {mod['name']})", [])

        def close_ctl():
            self.sa_granted.pop(a, None)
            self.replace(w, self.main())

        def sub(factory):
            def open_fn():
                if self.link_error():  # nothing answers: VCDS says so instead of opening the function
                    self.message(self.LINK_LOST, w.hwnd)
                    return
                self.open_child(w, factory(a))
            return open_fn
        w.controls = [
            W("Static", f"VAG Number: 8K0 907 801 {a}"), W("Static", f"Component: {mod['name']}"),
            W("Static", f"Soft. Coding: {self.coding[a]}"), W("Static", "Shop #: WSC 00000"),
            W("Static", "Comm Status"), W("Static", status),
            B("Fault Codes - 02", sub(self.fault_screen)), B("Meas. Blocks - 08", sub(self.mb_screen)),
            B("Adv. Meas. Values", sub(self.amv_screen)), B("Basic Settings - 04", sub(self.bs_screen)),
            B("Coding - 07", sub(self.coding_screen)), B("Adaptation - 10", sub(self.adapt_screen)),
            B("Output Tests - 03", sub(self.ot_screen)), B("Security Access - 16", sub(self.sa_screen)),
            B("Advanced ID - 1A", sub(self.adv_id_screen)), B("Readiness - 15", sub(self.readiness_screen)),
            B("Supp. Codes - 18", lambda: self.message("ERROR: Function Not Available", w.hwnd)),
            B("Close Controller, Go Back - 06", close_ctl),
        ]
        # Real VCDS shows the controller screen first and enables its functions once the ECU has answered.
        # Counted in helper calls, not seconds: tests run with pauses scaled to zero.
        left = [self.sc.get("controller_init_calls", 0)]
        if left[0]:
            for c in w.controls:
                if c.cls == "Button" and not c.text.startswith("Close"):
                    c.enabled = False

            def tick():
                left[0] -= 1
                if left[0] <= 0:
                    for c in w.controls:
                        c.enabled = True
            w.on_tick = tick
        return w

    def open_child(self, ctl: Win, w: Win):
        """Real VCDS keeps the controller window open, disabled, under each function screen."""
        w.owner = ctl.hwnd
        self.push(w)
        if self.after_push:
            self.windows.insert(0, self.after_push)
            self.after_push = None

    def back(self, w, a):
        return lambda: self.pop(w)  # Done, Go Back: the controller window underneath is enabled again

    def fault_screen(self, a):
        w = Win("VCDS:  Fault Codes", [])
        txt = W("Edit", self.faults[a], rect=(0, 0, 600, 300))

        def clear():
            def confirmed(label):
                if label == "Yes":
                    self._trip("clear:before")
                    if self.link_error():
                        self.message("Fault codes could not be cleared! No Response from Controller!", w.hwnd)
                        return
                    self.commits.append({"op": "clear_codes", "address": a})
                    self.faults[a] = "No fault code found."
                    txt.text = self.faults[a]
                    self._trip("clear:after")
                    if not self.link_error():  # NOT seen live: assumed result box, so the bridge's OK step runs
                        self.message("Fault codes were cleared.", w.hwnd)
            self.message("Are you sure you want to clear all fault codes?", w.hwnd, ("Yes", "No"), confirmed)
        w.controls = [txt, B("Display Freeze Frame Data", kind="checkbox", checked=1),
                      B("Copy Codes"), B("Save Codes"), B("Clear Codes - 05", clear),
                      B("Done, Go Back", self.back(w, a))]
        return w

    def amv_screen(self, a):
        """Real 26.9.0: the AMV window shows only the checked channels; a separate selector window
        ("<- Click for Expand, Selection Save/Load") holds every channel in a checkbox list."""
        w = Win("VCDS:  Advanced Measuring Values", [])
        chans = self.sc["modules"][a].get("amv", [])
        values = W("SysListView32", "", items=[])
        sel_list = W("SysListView32", "", items=[[n, "", f"{i + 1:03d}-1"] for i, (n, _, _) in enumerate(chans)])
        sel_list.checks = [False] * len(chans)

        def on_check():
            values.items = [list(chans[i]) for i, on in enumerate(sel_list.checks) if on]
        sel_list.on_check = on_check
        selector = Win("<- Click for Expand, Selection Save/Load",
                       [W("Edit", ""), sel_list, W("SysHeader32", ""), B("Clear")])

        def log():
            self.push(self.log_screen(w, a, values.items))

        def done():
            if selector in self.windows:
                self.windows.remove(selector)
            self.back(w, a)()
        w.controls = [B("Done, Go Back", done), values, B("Graph"), B("Log", log), B("Save"), B("Clear DTCs"),
                      B("Bypass Windows Timers", kind="checkbox")]
        self.after_push = selector  # opened on top of the AMV window, like VCDS does
        return w

    def log_screen(self, amv, a, rows):
        """Real 26.9.0: untitled dialog; one Start/Stop/Resume button; the default file name is reused,
        and Ross-Tech says new data is then appended to that file."""
        w = Win("", [], owner=amv.hwnd)
        name = f"LOG-{a}-002-003.CSV"
        toggle = B("Start")

        def press():
            if toggle.text != "Stop":
                toggle.text = "Stop"
                return
            toggle.text = "Resume"
            names = [r[0] for r in rows]
            lines = [f"{time.strftime('%A,%d,%B,%Y,%H:%M:%S')}:00000,VCDS Version: Release 26.9.0 (x64)",
                     f"Address {a}: {self.sc['modules'][a]['name']}",
                     "Marker,TIME," + ",TIME,".join(names), ",STAMP," + ",STAMP,".join(r[2] for r in rows)]
            for i in range(5):
                self._trip("log:row")
                lost = bool(self.link_error())
                cells = [""]
                for r in rows:
                    cells += [f"{i * 0.2:.2f}", "" if lost else r[1]]
                lines.append(",".join(cells))
            with (self.dir / "Logs" / name).open("a", encoding="cp1252") as f:
                f.write("\n".join(lines) + "\n")
        toggle.on_click = press
        w.controls = [B("Done, Close", lambda: self.pop(w)), toggle, B("Marker"), B("Browse"),
                      W("Edit", f"Logs\\{name}"), W("Static", "File Name:"), W("Static", "0")]
        return w

    def coding_screen(self, a):
        w = Win("VCDS:  Coding", [])
        field = W("Edit", self.coding[a])

        def doit():
            self._trip("coding:before")
            if self.link_error():
                self.message(f"Coding rejected! {self.link_error()}", w.hwnd)
                return
            self.commits.append({"op": "coding", "address": a, "value": field.text})
            if not self.sc.get("coding_ignores_save"):  # "accepted", yet the module keeps its old coding
                self.coding[a] = field.text
            self._trip("coding:after")
            self.message(self.LINK_LOST if self.link_error() else "Coding accepted.", w.hwnd)
        w.controls = [W("Static", f"Original coding: {self.coding[a]}"), field, B("Do It!", doit),
                      B("Long Coding Helper"), B("Cancel", self.back(w, a))]
        return w

    ADAPT_NUMBERS = {"Service mode": 1, "Left Parking Brake Caliper Motor Actuation Counter": 20}

    def adapt_screen(self, a):
        """Shaped like the live 26.9.0 window on 53 (see logbook/img/53-live-adaptation-53-channel-row.png)."""
        w = Win(f"VCDS Release 26.9.0: {a}-{self.sc['modules'][a]['name']},  Adaptation", [])
        names = list(self.adapt[a])
        by_no = {self.ADAPT_NUMBERS.get(n, 30 + i): n for i, n in enumerate(names)}
        combo = W("ComboBox", "Documented adaptation channels can be selected here", rect=(23, 39, 691, 60),
                  items=["Documented adaptation channels can be selected here", *names], ctrl_id=1415)
        chan = W("Edit", "00", rect=(29, 149, 137, 170), ctrl_id=1135)
        info = [W("Static", "", rect=(23 + 180 * i, 70, 153 + 180 * i, 94), ctrl_id=1131 + i) for i in range(4)]
        stored = W("Static", "", rect=(29, 195, 137, 212), ctrl_id=1136)
        unit = W("Static", "", rect=(151, 195, 200, 212), ctrl_id=1225)
        newv = W("Edit", "", rect=(29, 232, 137, 255), enabled=False, ctrl_id=1047)
        testv = W("Static", "", rect=(29, 278, 137, 296), ctrl_id=1137)
        test, save = B("Test", enabled=False, rect=(71, 310, 210, 337)), B("Save", enabled=False, rect=(287, 310, 426, 337))

        def read():
            n = by_no.get(int(chan.text or 0))
            if self.link_error():  # the module no longer answers: VCDS shows an error instead of a value
                for box, t in zip(info, ["ERROR:", "No", "Response", ""], strict=True):
                    box.text = t
                stored.text = unit.text = ""
                return
            if n is None:
                for box, t in zip(info, ["ERROR:", f"Channel {int(chan.text or 0):02d}", "Not", "Available"], strict=True):
                    box.text = t
                stored.text = unit.text = newv.text = ""
                newv.enabled = test.enabled = save.enabled = False
                return
            for box, t in zip(info, ["Min. Value", "0", "Max. Value", "1"], strict=True):
                box.text = t
            stored.text = newv.text = self.adapt[a][n]
            unit.text = "Count" if "Counter" in n else ""
            newv.enabled = test.enabled = True

        def step(d):
            def go():
                chan.text = f"{max(0, int(chan.text or 0) + d):02d}"
                read()
            return go

        def chosen():
            if combo.selected <= 0:
                return
            n = names[combo.selected - 1]
            combo.text = n
            chan.text = f"{next(k for k, v in by_no.items() if v == n):02d}"
            read()
            # The label file's description of the channel: no controls, and (live) the Adaptation window
            # stays enabled under it, so it is inserted without disabling its owner.
            self.windows.insert(0, Win(n, [], owner=w.hwnd))

        def tested():
            testv.text = newv.text
            save.enabled = True

        def saved():
            n = by_no[int(chan.text)]
            self._trip("adapt:before")
            if self.link_error():
                self.message(f"Adaptation failed! {self.link_error()}", w.hwnd)
                return
            self.commits.append({"op": "adaptation", "address": a, "channel": n, "value": newv.text})
            if not self.sc.get("adaptation_ignores_save"):  # a module that says "saved" and keeps the old value
                self.adapt[a][n] = newv.text
            self._trip("adapt:after")
            self.message(self.LINK_LOST if self.link_error() else "Adaptation saved.", w.hwnd)
        combo.on_select = chosen
        test.on_click, save.on_click = tested, saved
        w.controls = [combo, *info,
                      W("Button", "Channel", kind="groupbox", rect=(17, 135, 148, 178)), chan,
                      B("Up", step(1), rect=(151, 140, 194, 158)), B("Dn", step(-1), rect=(151, 160, 194, 178)),
                      B("Read", read, rect=(213, 145, 312, 170)), B("Add to Log", rect=(503, 143, 642, 170)),
                      W("Button", "Stored value", kind="groupbox", rect=(17, 182, 148, 215)), stored, unit,
                      W("Button", "New value", kind="groupbox", rect=(17, 218, 148, 262)), newv,
                      B("Up", rect=(151, 222, 194, 240), enabled=False), B("Dn", rect=(151, 243, 194, 261), enabled=False),
                      W("Button", "Test value", kind="groupbox", rect=(17, 265, 148, 300)), testv,
                      test, save, B("Done, Go Back", self.back(w, a), rect=(503, 310, 642, 337))]
        return w

    def adv_id_screen(self, a):
        w = Win(f"VCDS Release 26.9.0: {a}-{self.sc['modules'][a]['name']},  Advanced Identification", [])
        lines = ["Advanced Identification", "     Revision: C63C0030", "Misc.", "     Hardware number: 4F0 907 801 ",
                 "VCDS Info:", "     VCID: 00000000000000000000-0000", "     Labels: 4F0-910-801.clb"]  # live order
        w.controls = [B("Go Back", self.back(w, a)), W("ListBox", "", items=lines, rect=(10, 10, 600, 400)),
                      B("Copy"), B("Save")]
        return w

    def readiness_screen(self, a):
        """Real 26.9.0: each label sits right above its value box; Set Readiness starts a guided script."""
        w = Win(f"VCDS Release 26.9.0: {a}-Engine,  View Readiness -- 06E-910-559-BKH", [])
        ctl = [B("Go Back", self.back(w, a)), B("Set Readiness"), B("Save")]
        for i, (label, value) in enumerate(self.sc["modules"][a].get("readiness", {}).items()):
            x, y = 33 + 330 * (i % 2), 45 + 38 * (i // 2)
            ctl += [W("Static", label, rect=(x, y, x + 200, y + 14)),
                    W("Static", value, rect=(x + 20, y + 16, x + 210, y + 34))]
        w.controls = ctl
        return w

    def mb_screen(self, a):
        """Real 26.9.0 layout (pixels from a live capture): one window for Measuring Blocks and Basic Settings;
        three rows of group field, Up/Dn, Go! and four value boxes, labels under each box, the group title
        above. Each row's Go! works once per window, and typing a new group does not enable it again."""
        w = Win("VCDS Release 26.9.0: 53-Parking Brake,  Measuring Blocks / Basic Settings", [])
        blocks = self.sc["modules"][a].get("blocks", {})
        ctl = [B("Done, Go Back", self.back(w, a), rect=(276, 395, 452, 420)), B("Clear DTCs", rect=(498, 67, 606, 92)),
               B("Switch To Basic Settings", enabled=False, rect=(18, 395, 198, 420)), B("Graph"), B("Log"),
               W("Static", "Measuring Blocks", rect=(313, 75, 417, 89))]
        for r in range(3):
            y = 123 + 85 * r
            edit = W("Edit", f"{r + 1:03d}", rect=(24, y, 72, y + 22))
            title = W("Static", "", rect=(203, y - 18, 260, y - 4))
            vals = [W("Static", "", rect=(193 + 130 * i, y, 313 + 130 * i, y + 24)) for i in range(4)]
            labs = [[W("Static", "", rect=(193 + 130 * i, y + 28 + 15 * k, 313 + 130 * i, y + 42 + 15 * k))
                     for k in range(2)] for i in range(4)]
            go = B("Go!", rect=(132, y, 184, y + 24))

            def press(edit=edit, title=title, vals=vals, labs=labs, go=go):
                if edit.text.strip() not in blocks:  # live 26.9.0: the text in the first box; Go! stays enabled
                    vals[0].text = f"ERROR: Group {int(edit.text)} Not Available"
                    return
                t, fields = blocks.get(edit.text.strip(), ["", []])
                title.text = t
                for i in range(4):
                    v, l1, l2 = fields[i] if i < len(fields) else ("", "", "")
                    vals[i].text, labs[i][0].text, labs[i][1].text = v, l1, l2
                go.enabled = False
            go.on_click = press
            ctl += [W("Static", "Group", rect=(24, y - 16, 60, y - 2)), edit, go, B("Up", rect=(82, y, 124, y + 18)),
                    B("Dn", rect=(82, y + 20, 124, y + 38)), title, *vals, *(x for pair in labs for x in pair)]
        w.controls = ctl
        return w

    def bs_screen(self, a):
        w = Win("VCDS:  Basic Settings", [])
        combo = W("ComboBox", "", items=self.sc["modules"][a].get("basic_settings", ["(none)"]))
        status = W("Edit", "", rect=(0, 0, 500, 200))

        stop = B("Stop", lambda: (setattr(stop, "enabled", False), setattr(status, "text", "Stopped")), enabled=False)

        def go():
            proc = combo.items[combo.selected]
            self._trip("bs:before")
            if self.link_error():
                status.text = f"{proc}: {self.link_error()}"
                return
            self.commits.append({"op": "basic_settings", "address": a, "procedure": proc})
            if self.sc.get("bs_never_finishes"):
                stop.enabled = True
                status.text = f"{proc}: Running"
            else:
                status.text = f"{proc}: Running ... Finished correctly"
        w.controls = [combo, B("Go!", go), stop, status, B("Done, Go Back", self.back(w, a))]
        return w

    def sa_screen(self, a):
        w = Win(f"VCDS Release 26.9.0: {a},  Security Access", [])
        key_lab = W("Static", "Enter security access key (0 - 999999):", rect=(10, 20, 220, 38))
        key_edit = W("Edit", "", rect=(10, 42, 120, 64))
        opt_lab = W("Static", "Option:", rect=(10, 90, 80, 108))
        opt_edit = W("Edit", "", rect=(90, 90, 160, 110))
        valid = self.sc.get("sa_codes", {"01": "27971", "53": "25194"}).get(a, "27971")

        def do_it():
            code = key_edit.text.strip()
            self._trip("sa:before")
            if self.link_error():
                self.message(f"Security access failed! {self.link_error()}", w.hwnd)
                return
            if code == valid:
                self.sa_granted[a] = True
                self.commits.append({"op": "security_access", "address": a, "code": code})
                self.pop(w)
                self.message(f"Security access {code} accepted!", self.windows[0].hwnd if self.windows else 0)
            else:
                self.message("Controller refused the key!\nError 35: Invalid key", w.hwnd)
        w.controls = [key_lab, key_edit, opt_lab, opt_edit, B("Do it!", do_it), B("Cancel", self.back(w, a))]
        return w

    def ot_screen(self, a):
        w = Win("VCDS:  Output Tests", [])
        combo = W("ComboBox", "", items=self.sc["modules"][a].get("output_tests", ["(none)"]))
        status = W("Static", "Idle")

        start_b, stop_b = B("Start"), B("Stop", enabled=False)

        def start():
            self._trip("ot:before")
            if self.link_error():
                self.message(f"Output test failed! {self.link_error()}", w.hwnd)
                return
            self.commits.append({"op": "output_test", "address": a, "test": combo.items[combo.selected]})
            status.text, start_b.enabled, stop_b.enabled = "Running", False, True
            self._trip("ot:after")
            if self.link_error():  # the module is no longer reached: VCDS gives up on the test
                status.text, start_b.enabled, stop_b.enabled = "Stopped", True, False
            if self.sc.get("output_test_ends_at_once"):  # stopped by the user, or a fixed-length test, or refused
                status.text, start_b.enabled, stop_b.enabled = "Stopped", True, False

        def stop():
            if self.sc.get("output_test_sticks"):  # Stop pressed, the module keeps the test going
                return
            status.text, start_b.enabled, stop_b.enabled = "Stopped", True, False
        start_b.on_click, stop_b.on_click = start, stop
        w.controls = [combo, start_b, stop_b, status, B("Done, Go Back", self.back(w, a))]
        return w

    def autoscan_screen(self):
        w = Win("VCDS:  Auto-Scan", [])
        brand = W("ComboBox", "All brands", items=["All brands", "Audi", "VW"])
        combo = W("ComboBox", "", items=["MyAutoScan", "Auto-detect (CAN only)", "8K0 - Audi A4 (2008 > 2016)",
                                         "8V0 - Audi A3"])
        out = W("Edit", "", rect=(0, 0, 700, 400))
        start_btn, stop_btn = B("Start"), B("Stop", enabled=False, ctrl_id=1257)

        def start():
            if not self.sc["adapter"].get("found"):
                self.message("Interface not found!", w.hwnd)
                return
            if self.link_error():
                self.message("No response from Gateway. Check ignition.", w.hwnd)
                return
            if self.sc.get("autoscan_hangs"):  # a scan that never ends: Stop stays enabled until pressed
                stop_btn.enabled = True
                return
            out.text = "\n".join(self.autoscan_text(live=True).splitlines()[6:])  # the list has no file header
        start_btn.on_click = start

        def save():
            name = f"Log-{self.sc['vin']}-{self.sc['mileage']}.txt"  # real VCDS appends to VIN+km file
            with (self.dir / "Logs" / name).open("a", encoding="cp1252", errors="replace") as f:  # ANSI: "?" for the rest
                body = out.text
                if self.sc.get("export_differs"):  # the file says something else than the screen (a bad save)
                    body = body.replace("Malfunction", "OK")
                f.write("\n".join(self.autoscan_text().splitlines()[:6] + [body]) + "\n")
            self.session_log(name)
        # Live 26.9.0: Stop is enabled only while a scan runs; this scan finishes inside the Start click.
        stop_btn.on_click = lambda: setattr(stop_btn, "enabled", False)
        w.controls = [brand, combo, start_btn, stop_btn, B("Gateway Installation List"), B("Clear all DTCs"), out,
                      B("Copy"), B("Save", save), B("Close", lambda: self.replace(w, self.main()))]
        return w

    def applications_screen(self):
        """Control ids as screens.BUTTON_IDS has them from live 26.9.0."""
        w = Win("VCDS:  Applications", [])

        def gateway_list():
            if not self.sc["adapter"].get("found"):
                self.message("Interface not found!", w.hwnd)
                return
            if self.link_error():
                self.message("No Response from Controller!", w.hwnd)
                return
            text = self.autoscan_text(live=True).splitlines()
            lst = Win("VCDS:  Gateway Installation List", [])
            body = [ln for ln in text[16:] if " -- Status:" in ln or "not supported" in ln]
            lst.controls = [W("Edit", "\n".join(body), rect=(0, 0, 700, 400)),
                            B("Done, Go Back", lambda: self.replace(lst, self.main()), ctrl_id=2)]
            self.replace(w, lst)
        w.controls = [B("Gateway Installation List", gateway_list, ctrl_id=1251), B("Erase All DTCs", ctrl_id=1250),
                      B("Controller Channel Map", ctrl_id=1254), B("History Data", ctrl_id=1260),
                      B("Done, Go Back", lambda: self.replace(w, self.main()), ctrl_id=2)]
        return w

    def session_log(self, name):
        """Real 26.9.0: a modeless viewer of the saved file; closing it asks a titled Yes/No question."""
        log = Win("Session Log", [])

        def done():
            m = self.message("Do you really want to permanently close the session log?", log.hwnd, ("Yes", "No"),
                             on=lambda label: self.pop(log) if label == "Yes" else None)
            m.title = "VCDS"
        log.controls = [W("Static", f".\\Logs\\{name} 802 Lines"), B("Done, Close", done), B("View/Print"),
                        B("Show Location")]
        self.push(log)

    def autoscan_text(self, live: bool = False) -> str:
        sc = self.sc
        lost = set()
        if live:  # the user may pull the cable between two modules (trip "scan:module")
            for a in sorted(sc["modules"]):
                self._trip("scan:module")
                if self.link_error():
                    lost.add(a)
        L = [time.strftime("%A,%d,%B,%Y,%H:%M:%S") + ":00000", "VCDS -- Windows Based VAG/VAS Emulator",
             "VCDS Version: Release 26.9.0 (x64)", "Data version: 20261102 DS371.0", "www.Ross-Tech.com", "",
             f"VIN: {sc['vin']}   License Plate: ", f"Mileage: {sc['mileage']}", "", "-" * 80, "",
             f"Chassis Type: {sc['chassis']}", "Scan: " + " ".join(sorted(sc["modules"])), "",
             f"VIN: {sc['vin']}   Mileage: {sc['mileage']}", ""]
        if sc.get("gateway_silent"):  # live 4F 01:52: the gateway stopped answering diagnostics
            L += ["Scan: Auto-detect", "Function not supported by the gateway.", f"VIN: {sc['vin']}   ",
                  "End-----(Elapsed Time: 00:46, VBatt start/end: 13.8V/0.0V. VIgn 0.0V)------"]
            return "\n".join(L)
        for a, m in sorted(sc["modules"].items()):
            if m.get("no_response") or a in lost:
                L.append(f"{a}-{m['name']} -- Status: Cannot be reached 1100")
            else:
                bad = "Fault" in self.faults[a]
                L.append(f"{a}-{m['name']} -- Status: {'Malfunction 0010' if bad else 'OK 0000'}")
        for a, m in sorted(sc["modules"].items()):
            L += ["-" * 79, f"Address {a}: {m['name']}       Labels: None"]
            if m.get("no_response") or a in lost:
                L += ["Cannot be reached", ""]
                continue
            L += [f"   Part No: 8K0 907 801 {a}", f"   Component: {m['name']}", f"   Coding: {self.coding[a]}",
                  "   Shop #: WSC 00000        VCID: 0000000000000000000-0000", "   Serial number: 00000000000000",
                  "   Temperature: 9.0\u00b0C", ""]
            L += self.faults[a].splitlines() + [""]
        ad = sc["adapter"]
        end_v = ad.get("vbat", 0) if ad.get("found") else 0.0
        # Live 4F: the only end line seen with a dead link added ". VIgn 0.0V"; a normal one has no VIgn.
        vign = f". VIgn {ad.get('vign', 0):.1f}V" if ad.get("vign", 12.0) < 9 or end_v < 9 else ""
        L.append(f"End----------------------(Elapsed Time: 01:12, VBatt start/end: 12.4V/{end_v:.1f}V{vign})--------")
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
        self._trip(f"helper:{op}")  # the user acts just before this call reaches VCDS
        for w in list(self.windows):
            if w.on_tick:
                w.on_tick()
        for t in list(self.tickers):
            t()
        if op == "ping":
            return {"ok": True, "version": "sim"}
        if op == "processes":
            alive = bool(self.windows) or self.lingers > 0
            if not self.windows and self.lingers > 0:
                self.lingers -= 1  # live: the process outlives its windows for a moment while it ends
            return {"ok": True, "processes": [{"pid": 4242, "exe": "VCDS.EXE"}] if alive else []}
        if op == "bind":
            return {"ok": True, "bound_pid": a.get("pid")}
        if op == "unhide":
            for w in self.windows:
                if w.hwnd == a.get("hwnd"):
                    w.shown = True
            return {"ok": True, "visible": True}
        if op == "windows":
            return {"ok": True, "windows": [{"hwnd": w.hwnd, "owner": w.owner, "title": w.title, "class": w.cls,
                                             "visible": w.shown, "enabled": w.enabled, "foreground": i == 0,
                                             "rect": [0, 0, 700, 450]} for i, w in enumerate(self.windows)]}
        if op == "snapshot":  # like the helper: visible windows only
            return {"ok": True, "windows": [{"hwnd": w.hwnd, "owner": w.owner, "title": w.title, "class": w.cls,
                                             "visible": True, "enabled": w.enabled, "foreground": i == 0,
                                             "rect": [0, 0, 700, 450], "busy": self.busy,
                                             "controls": [{**c.raw(w.hwnd), "text": ""} if self.busy
                                                          else c.raw(w.hwnd) for c in w.controls]}
                                            for i, w in enumerate(x for x in self.windows if x.shown)]}
        if op == "tree":
            w = self.win(a["hwnd"])
            if not w:
                return {"ok": False, "error": "stale_view", "message": "gone"}
            return {"ok": True, "window": {"hwnd": w.hwnd}, "controls": [c.raw(w.hwnd) for c in w.controls],
                    "count": len(w.controls)}
        w, c = self.ctl(a.get("hwnd"))
        if op in ("describe", "capture", "close") and not (c or self.win(a.get("hwnd"))):
            # as the real helper: every op on a handle checks that it belongs to the bound VCDS (owned())
            return {"ok": False, "error": "stale_view", "message": "window no longer exists or is not owned by bound VCDS"}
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
            if not (c.enabled and c.visible):  # as the real helper (vcdshelper.c op_click)
                return {"ok": False, "error": "not_actionable", "message": "control is hidden or disabled"}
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
            if c.on_select:
                c.on_select()
            return {"ok": True, "selected": c.selected}
        if op == "items":
            items = c.items or []
            off, lim = int(a.get("offset", 0)), int(a.get("limit", 200))
            rows = [r if isinstance(r, list) else [r] for r in items[off:off + lim]]
            out = {"ok": True, "source": "sim", "total": len(items), "rows": rows, "owner_data": False,
                   "columns": ["Name", "Value", "Unit"] if c.cls == "SysListView32" else None}
            if c.checks is not None:
                out["columns"] = ["Info1", "Info2", "Loc."]
                out["checked"] = [int(x) for x in c.checks[off:off + lim]]
            return out
        if op == "check":
            if c.checks is None:
                return {"ok": False, "error": "unsupported", "message": "list has no checkboxes"}
            i = int(a.get("index", -1))
            if not 0 <= i < len(c.checks):
                return {"ok": False, "error": "bad_request", "message": "index out of range"}
            c.checks[i] = bool(a.get("checked"))
            if c.on_check:
                c.on_check()
            return {"ok": True, "checked": int(c.checks[i])}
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
