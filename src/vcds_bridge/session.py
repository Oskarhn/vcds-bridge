"""One VCDS session: display, VCDS process, helper, snapshots and guarded actions."""
from __future__ import annotations

import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from .config import Config, state_dir
from .errors import BridgeError
from .config import pause
from .helper import HelperProcess
from .imaging import bmp_to_png
from .screens import Control, Screen, assign_context, classify_window, control_from_raw, control_risk, resolve

IGNORED_CLASSES = {"ime", "wine ime"}


class Display:
    """A private Xvfb server, or the user's own display in visible mode."""

    def __init__(self, cfg: Config, visible: bool):
        self.cfg = cfg
        self.visible = visible
        self.proc: subprocess.Popen | None = None
        self.name: str | None = None

    def start(self) -> str | None:
        if self.cfg.native_windows:
            return None
        if self.visible:
            self.name = os.environ.get("DISPLAY") or ":0"
            return self.name
        xvfb = self.cfg.xvfb or shutil.which("Xvfb") or str(state_dir() / "xvfb/usr/bin/Xvfb")
        if not Path(xvfb).exists():
            raise BridgeError("bad_request", f"Xvfb not found at {xvfb}; run scripts/fetch-xvfb.sh or use visible=true")
        for n in range(90, 140):
            if not Path(f"/tmp/.X11-unix/X{n}").exists() and not Path(f"/tmp/.X{n}-lock").exists():
                break
        log = open(state_dir() / "xvfb.log", "ab")
        self.proc = subprocess.Popen([xvfb, f":{n}", "-screen", "0", "1400x1000x24", "-nolisten", "tcp"],
                                     stdout=log, stderr=log)
        for _ in range(50):
            if Path(f"/tmp/.X11-unix/X{n}").exists():
                break
            pause(0.1)
        self.name = f":{n}"
        return self.name

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


class Session:
    def __init__(self, cfg: Config, helper=None):
        self.cfg = cfg
        self.id = uuid.uuid4().hex[:12]
        self.display: Display | None = None
        self.vcds_proc: subprocess.Popen | None = None
        self.helper = helper
        self.pid: int | None = None
        self.generation = 0
        self.screens: list[Screen] = []
        self.signatures: dict[int, tuple] = {}
        self.run_dir = Path(cfg.runs_dir) / time.strftime("%Y%m%d-%H%M%S") / self.id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.started_by_us = False
        self.events: list[dict] = []
        self.adapter: dict | None = None
        self.vehicle: dict = {"state": "unknown"}
        self.current_module: dict = {}
        self.last_autoscan: dict | None = None

    # ------------------------------------------------------------- lifecycle
    def _helper_argv(self) -> list[str]:
        if self.cfg.native_windows:
            return [self.cfg.helper_exe]
        return [self.cfg.wine, self.cfg.helper_exe]

    def _start_helper(self, display: str | None) -> None:
        if self.helper is None:
            self.helper = HelperProcess(self._helper_argv(), self.cfg.wine_env(display))

    def start(self, visible: bool = False, timeout: float = 60) -> dict:
        if self.cfg.backend == "sim":
            return self._bind_first(timeout)
        self.display = Display(self.cfg, visible)
        disp = self.display.start()
        exe = self.cfg.vcds_exe
        if not exe or not Path(exe).exists():
            raise BridgeError("bad_request", f"VCDS.EXE not found: {exe}")
        # A VCDS the user already opened owns the HEX-V2; a second one would fight it.
        probe = HelperProcess(self._helper_argv(), self.cfg.wine_env(os.environ.get("DISPLAY")))
        try:
            running = probe.call("processes", name="VCDS.EXE").get("processes", [])
        finally:
            probe.close()
        if running:
            self.display.stop()
            self.display = None
            info = self.attach(running[-1]["pid"])
            return {**info, "attached_existing": True,
                    "note": "VCDS was already open (likely from the desktop); attached to it instead"}
        argv = [exe] if self.cfg.native_windows else [self.cfg.wine, exe]
        log = open(self.run_dir / "vcds.log", "ab")
        self.vcds_proc = subprocess.Popen(argv, cwd=str(Path(exe).parent), env=self.cfg.wine_env(disp),
                                          stdout=log, stderr=log)
        self.started_by_us = True
        self._start_helper(disp)
        return self._bind_first(timeout, newest=True)

    def attach(self, pid: int | None = None, display: str | None = None, timeout: float = 10) -> dict:
        self._start_helper(display or os.environ.get("DISPLAY"))
        if pid:
            return self._bind(pid)
        return self._bind_first(timeout, newest=True)

    def _bind_first(self, timeout: float, newest: bool = False) -> dict:
        assert self.helper
        deadline = time.time() + timeout
        while time.time() < deadline:
            procs = self.helper.call("processes", name="VCDS.EXE").get("processes", [])
            if procs:
                pid = max(p["pid"] for p in procs) if newest else procs[0]["pid"]
                info = self._bind(pid)
                if self._wait_main(deadline):
                    return info
            pause(0.5)
        raise BridgeError("timeout", "VCDS main screen did not appear")

    def _bind(self, pid: int) -> dict:
        assert self.helper
        r = self.helper.call("bind", pid=pid)
        if not r.get("ok"):
            raise BridgeError(r.get("error", "no_process"), r.get("message", ""))
        self.pid = pid
        self.log("bind", pid=pid)
        return {"session": self.id, "vcds_pid": pid, "display": self.display.name if self.display else None,
                "run_dir": str(self.run_dir)}

    def _wait_main(self, deadline: float) -> bool:
        while time.time() < deadline:
            try:
                if any(s.screen_id == "main" for s in self.snapshot().screens_list):
                    return True
            except BridgeError:
                pass
            pause(0.5)
        return False

    def stop(self) -> None:
        if self.helper:
            self.helper.close()
        if self.started_by_us and self.vcds_proc and self.vcds_proc.poll() is None:
            self.vcds_proc.terminate()
            try:
                self.vcds_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.vcds_proc.kill()
        if self.display:
            self.display.stop()

    def log(self, event: str, **data) -> None:
        self.events.append({"t": round(time.time(), 3), "event": event, **data})
        self.events = self.events[-500:]

    def ensure_helper(self) -> None:
        if self.helper is None:
            raise BridgeError("no_session")
        if not self.helper.alive:
            # Restart after a crash or timeout; the old op's effect stays unknown.
            self.helper.restart()
            self.log("helper_restart")
            if self.pid:
                self._bind(self.pid)

    def call(self, op: str, timeout: float = 10, **args) -> dict:
        self.ensure_helper()
        assert self.helper
        r = self.helper.call(op, timeout=timeout, **args)
        if not r.get("ok"):
            raise BridgeError(r.get("error", "helper_failed"), r.get("message", ""))
        return r

    # -------------------------------------------------------------- snapshot
    @property
    def screens_list(self) -> list[Screen]:
        return self.screens

    def snapshot(self) -> "Session":
        wins = self.call("windows")["windows"]
        screens: list[Screen] = []
        disabled = {w["hwnd"] for w in wins if not w["enabled"]}
        for w in wins:
            if not w["visible"] or w["class"].lower() in IGNORED_CLASSES:
                continue
            tree = self.call("tree", hwnd=w["hwnd"])
            controls = [control_from_raw(c, w["hwnd"]) for c in tree["controls"]]
            assign_context(controls)
            sid, risk = classify_window(w["title"], [c.text for c in controls if c.cls.lower() == "button"])
            msg = ""
            if sid == "message":
                msg = "\n".join(c.text for c in controls if c.kind == "static" and c.text.strip())
                if sid == "unknown":
                    sid, risk = "message", "navigate"
            modal_over = w["owner"] if (w["owner"] and w["owner"] in disabled) else None
            screens.append(Screen(hwnd=w["hwnd"], title=w["title"], screen_id=sid, risk=risk, owner=w["owner"],
                                  enabled=w["enabled"], modal_over=modal_over, controls=controls, message_text=msg))
        self.generation += 1
        self.screens = screens
        self.signatures = {c.hwnd: c.signature() for s in screens for c in s.controls}
        return self

    def active(self) -> Screen | None:
        """Topmost enabled VCDS screen (Z-order from EnumWindows: first is topmost)."""
        for s in self.screens:
            if s.enabled:
                return s
        return self.screens[0] if self.screens else None

    def find(self, screen_id: str) -> Screen | None:
        return next((s for s in self.screens if s.screen_id == screen_id), None)

    def view(self, include_static: bool = True, screen_filter: str | None = None) -> dict:
        act = self.active()
        out = {"snapshot_id": self.generation, "session": self.id,
               "active_screen": act.summary() if act else None, "screens": []}
        for s in self.screens:
            if screen_filter and s.screen_id != screen_filter:
                continue
            ctrls = []
            for c in s.controls:
                if not c.visible or (not include_static and c.kind == "static"):
                    continue
                d = {"ref": c.ref, "kind": c.kind, "class": c.cls, "text": c.label, "id": c.id,
                     "enabled": c.enabled, "risk": control_risk(s, c)}
                if c.context:
                    d["context"] = c.context
                if c.checked is not None:
                    d["checked"] = c.checked
                if c.extra:
                    d.update(c.extra)
                ctrls.append(d)
            out["screens"].append({**s.summary(), "controls": ctrls})
        return out

    # --------------------------------------------------------------- actions
    def control(self, ref: str) -> tuple[Screen, Control]:
        try:
            hwnd = int(ref.lstrip("c"))
        except ValueError:
            raise BridgeError("bad_request", f"bad ref {ref!r}")
        for s in self.screens:
            for c in s.controls:
                if c.hwnd == hwnd:
                    return s, c
            if s.hwnd == hwnd:
                return s, Control(hwnd=s.hwnd, window=s.hwnd, cls="#32770", text=s.title, id=0, visible=True,
                                  enabled=s.enabled, rect=[0, 0, 0, 0], kind="window")
        raise BridgeError("stale_view", f"{ref} is not in the current snapshot")

    def revalidate(self, ref: str, snapshot_id: int | None) -> tuple[Screen, Control]:
        old_sig = None
        try:
            _, c0 = self.control(ref)
            old_sig = c0.signature() if c0.kind != "window" else None
        except BridgeError:
            if snapshot_id is not None:
                raise
        self.snapshot()
        s, c = self.control(ref)
        if old_sig is not None and c.signature() != old_sig:
            raise BridgeError("stale_view", f"{ref} now refers to a different control")
        if not s.enabled and c.kind != "window":
            blocker = next((m for m in self.screens if m.modal_over == s.hwnd), None)
            raise BridgeError("modal_blocked", f"'{s.title}' is blocked by a dialog",
                              dialog=blocker.summary() if blocker else None)
        return s, c

    def guard(self, s: Screen, c: Control, action: str, approved: bool = False, command_id: int | None = None) -> str:
        order = ["read", "navigate", "staging", "clear_codes", "write"]
        button_risks = [control_risk(s, b) for b in s.controls if b.kind == "push" and b.visible]
        worst_button = max(button_risks, key=order.index, default="navigate")
        risk = control_risk(s, c)
        if action == "key":
            # A dialog's message loop turns Enter/Space into its default button,
            # so a key is as risky as the riskiest button on that screen.
            risk = max(risk, worst_button, key=order.index)
            if s.risk in ("write", "unknown"):
                risk = "write"
        if action == "mouse" and (s.risk in ("write", "unknown") or c.kind == "window"):
            risk = "write"
        if action == "command":
            # The command id is the control id: judge the control it addresses.
            # Win32 keeps only the low 16 bits of the id; unknown ids fail closed.
            if command_id is None or not 0 <= command_id <= 0xFFFF:
                raise BridgeError("bad_request", "command id must be 0..65535")
            targets = [b for b in s.controls if (b.id & 0xFFFF) == command_id]
            risk = max((control_risk(s, b) for b in targets), key=order.index, default="write")
        if action == "close" and s.risk == "write":
            risk = "navigate"  # closing a function window without committing is safe
        if risk in ("write",) and not approved:
            raise BridgeError("approval_required", f"'{c.label or c.cls}' on '{s.title}' can change the car",
                              ref=c.ref, screen=s.screen_id, risk=risk)
        if risk == "clear_codes" and not approved:
            raise BridgeError("approval_required", "Clearing fault codes goes through vcds_clear_codes",
                              ref=c.ref, screen=s.screen_id, risk=risk)
        return risk

    def act(self, action: str, ref: str, snapshot_id: int | None = None, approved: bool = False,
            **args) -> dict:
        s, c = self.revalidate(ref, snapshot_id)
        risk = self.guard(s, c, action, approved,
                          command_id=int(args.get("id", 0)) if action == "command" else None)
        if action == "click":
            if c.kind not in ("push", "checkbox", "checkbox3", "radio"):
                raise BridgeError("unsupported", f"click is for buttons; {c.ref} is {c.kind}")
            r = self.call("click", hwnd=c.hwnd)
        elif action == "set_text":
            r = self.call("set_text", hwnd=c.hwnd, text=str(args.get("text", "")))
        elif action == "select":
            r = self.call("select", hwnd=c.hwnd, index=int(args.get("index", 0)))
        elif action == "key":
            r = self.call("key", hwnd=c.hwnd, vk=int(args.get("vk", 13)))
        elif action == "mouse":
            r = self.call("mouse", hwnd=c.hwnd, x=int(args.get("x", 0)), y=int(args.get("y", 0)),
                          double=int(bool(args.get("double"))))
        elif action == "close":
            r = self.call("close", hwnd=s.hwnd)
        elif action == "command":
            r = self.call("command", hwnd=s.hwnd, id=int(args.get("id", 0)))
        else:
            raise BridgeError("bad_request", f"unknown action {action}")
        self.log("act", action=action, ref=ref, text=c.label, screen=s.screen_id, risk=risk)
        pause(float(args.get("settle", 0.4)))
        before = s.screen_id
        self.snapshot()
        act = self.active()
        return {"ok": True, "action": action, "target": {"ref": c.ref, "text": c.label, "screen": before},
                "risk": risk, "delivery": r.get("delivery", "sent"), **({"readback": r["readback"]} if "readback" in r else {}),
                "now_active": act.summary() if act else None, "snapshot_id": self.generation}

    def press(self, text: str, screen: str | None = None, kind: str = "push", approved: bool = False,
              context: str | None = None, settle: float = 0.4) -> dict:
        self.snapshot()
        c = resolve(self.screens, text=text, kind=kind, screen=screen, context=context)
        return self.act("click", c.ref, snapshot_id=self.generation, approved=approved, settle=settle)

    def wait_for(self, pred, timeout: float, interval: float = 0.5, what: str = "screen"):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            self.snapshot()
            last = pred(self)
            if last:
                return last
            pause(interval)
        act = self.active()
        raise BridgeError("timeout", f"waited {timeout}s for {what}", active=act.summary() if act else None)

    # -------------------------------------------------------------- capture
    def capture(self, hwnd: int | None = None, name: str | None = None) -> dict:
        self.snapshot()
        target = hwnd or (self.active().hwnd if self.active() else None)
        if not target:
            raise BridgeError("no_session", "no VCDS window to capture")
        stem = name or f"cap-{int(time.time() * 1000)}"
        bmp = self.run_dir / f"{stem}.bmp"
        r = self.call("capture", hwnd=target, path=self.cfg.unix_path_to_wine(bmp), timeout=15)
        png = self.run_dir / f"{stem}.png"
        if bmp.exists():
            bmp_to_png(bmp, png)
            bmp.unlink()
        return {"path": str(png), "width": r.get("width"), "height": r.get("height"), "method": r.get("method"),
                "window": target}

    def read_control(self, ref: str, offset: int = 0, limit: int = 200) -> dict:
        s, c = self.revalidate(ref, None)
        if c.kind in ("listview", "listbox", "combobox"):
            r = self.call("items", hwnd=c.hwnd, offset=offset, limit=limit, timeout=30)
            rows = r.get("rows", [])
            total = r.get("total", 0)
            return {"ref": ref, "source": r.get("source"), "owner_data": r.get("owner_data", False),
                    "columns": r.get("columns"), "total": total, "offset": offset, "rows": rows,
                    "returned": len(rows), "complete": offset + len(rows) >= total,
                    "next_offset": offset + len(rows) if offset + len(rows) < total else None}
        text = self.call("describe", hwnd=c.hwnd)["control"]["text"]
        lines = text.splitlines()
        page = lines[offset: offset + limit]
        return {"ref": ref, "source": "WM_GETTEXT", "total": len(lines), "offset": offset, "rows": page,
                "returned": len(page), "complete": offset + len(page) >= len(lines),
                "next_offset": offset + len(page) if offset + len(page) < len(lines) else None}
