"""The simulator's module screens (controller, faults, measuring, coding, adaptation, basic settings, output
tests): mixed into sim.FakeVcds."""
from __future__ import annotations

import itertools
import time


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
        self.id = ctrl_id or 30000 + self.hwnd % 5000  # never one of the real IDs the bridge knows (1114 = Clear all DTCs)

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


class ModuleScreens:
    """Uses FakeVcds's scenario, push(), message() and open_child()."""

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
        if self.sc.get("uds_adaptation"):
            return self.uds_adapt_screen(a)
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

    def uds_adapt_screen(self, a):
        """UDS Adaptation: pick a channel, VCDS reads it; type a new value, Do It! writes it. Not drawn from a live
        window yet (only its title and Do It! are known): enough to drive the bridge's UDS path."""
        w = Win(f"VCDS Release 26.9.0: {a}-{self.sc['modules'][a]['name']},  UDS Adaptation", [])
        names = list(self.adapt[a])
        combo = W("ComboBox", "Please select a channel", rect=(23, 39, 691, 60), items=["Please select a channel", *names])
        stored = W("Static", "Please select a channel", rect=(29, 105, 400, 122))
        newv = W("Edit", "", rect=(29, 150, 400, 172))

        def chosen():
            if combo.selected > 0:
                combo.text = names[combo.selected - 1]
                stored.text = newv.text = self.adapt[a][combo.text]

        def do_it():
            n = combo.text
            self._trip("adapt:before")
            if self.link_error():
                self.message(f"Adaptation failed! {self.link_error()}", w.hwnd)
                return
            self.commits.append({"op": "adaptation", "address": a, "channel": n, "value": newv.text})
            if not self.sc.get("adaptation_ignores_save"):
                self.adapt[a][n] = newv.text
            self.message("Adaptation saved.", w.hwnd)
        combo.on_select = chosen
        w.controls = [W("Button", "Channel", kind="groupbox", rect=(17, 30, 700, 66)), combo,
                      W("Button", "Stored value", kind="groupbox", rect=(17, 95, 410, 128)), stored,
                      W("Button", "New value", kind="groupbox", rect=(17, 140, 410, 178)), newv,
                      B("Do It!", do_it, rect=(71, 310, 210, 337)), B("Done, Go Back", self.back(w, a), rect=(503, 310, 642, 337))]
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
            if self.sc.get("bs_idle_only"):
                status.text = f"{proc}: Not Running"  # what VCDS shows before a procedure has started
            elif self.sc.get("bs_never_finishes"):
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
