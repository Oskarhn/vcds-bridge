"""One VCDS session: display, VCDS process, helper, snapshots and guarded actions."""
from __future__ import annotations

from collections import deque
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from . import config
from .config import Config, pause, state_dir
from .errors import BridgeError
from .helper import HelperProcess
from .imaging import bmp_to_png
from .screens import (
    Control,
    Screen,
    assign_context,
    classify_window,
    control_from_raw,
    control_risk,
    parse_ref,
    resolve,
)

IGNORED_CLASSES = {"ime", "wine ime"}
RISK_ORDER = ["read", "navigate", "staging", "clear_codes", "write"]


def _worst_risk(risks) -> str:
    return max(risks, key=RISK_ORDER.index, default="write")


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
        else:
            raise BridgeError("bad_request", "no free X11 display in :90..:139")
        with open(state_dir() / "xvfb.log", "ab") as log:
            self.proc = subprocess.Popen([xvfb, f":{n}", "-screen", "0", "1400x1000x24", "-nolisten", "tcp"],
                                         stdout=log, stderr=log)
        for _ in range(50):
            if Path(f"/tmp/.X11-unix/X{n}").exists():
                self.name = f":{n}"
                return self.name
            if self.proc.poll() is not None:
                raise BridgeError("helper_failed", f"Xvfb exited with code {self.proc.returncode}")
            pause(0.1)
        self.stop()
        raise BridgeError("helper_failed", f"Xvfb :{n} did not create its X11 socket in time")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def _find_existing_vcds_linux() -> str | None:
    """If VCDS.EXE is already running under our uid on Linux, return its DISPLAY (or '' if unset).

    Inspecting /proc avoids starting a Wine probe process on :0, which would otherwise bind
    Wine's explorer.exe desktop to :0 and make captures on a private Xvfb come out black.
    """
    proc = Path("/proc")
    if not proc.is_dir():
        return None
    uid = os.getuid()
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
            cmdline = (entry / "cmdline").read_bytes().lower()
            if b"vcds.exe" not in cmdline:
                continue
            env = (entry / "environ").read_bytes().split(b"\0")
            for item in env:
                if item.startswith(b"DISPLAY="):
                    return item.split(b"=", 1)[1].decode("utf-8", "replace")
            return ""
        except OSError:
            continue
    return None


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
        self.run_dir = Path(cfg.runs_dir) / time.strftime("%Y%m%d-%H%M%S") / self.id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.started_by_us = False
        self.events: deque[dict] = deque(maxlen=500)
        self.adapter: dict | None = None
        self.vehicle: dict = {"state": "unknown"}
        self.current_module: dict = {}
        self._supports_snapshot = True

    # ------------------------------------------------------------- lifecycle
    def _helper_argv(self) -> list[str]:
        if self.cfg.native_windows:
            return [self.cfg.helper_exe]
        return [self.cfg.wine, self.cfg.helper_exe]

    def _start_helper(self, display: str | None) -> None:
        if self.helper is None:
            self.helper = HelperProcess(self._helper_argv(), self.cfg.wine_env(display))

    def start(self, visible: bool = False, timeout: float = 60) -> dict:
        try:
            return self._start(visible, timeout)
        except BaseException:
            self.stop()  # a failed start must not leave Xvfb, the helper or VCDS behind
            raise

    def _start(self, visible: bool, timeout: float) -> dict:
        if self.cfg.backend == "sim":
            return self._bind_first(timeout)
        exe = self.cfg.vcds_exe
        if not exe or not Path(exe).exists():
            raise BridgeError("bad_request", f"VCDS.EXE not found: {exe}")
        # Check for an already-open VCDS before starting Xvfb; a second one would fight over HEX-V2.
        if self.cfg.native_windows:
            probe = HelperProcess(self._helper_argv(), self.cfg.wine_env(None))
            try:
                running = probe.call("processes", name="VCDS.EXE").get("processes", [])
            except BaseException:
                probe.close()
                raise
            if running:
                self.helper = probe
                info = self._bind(running[-1]["pid"])
                return {**info, "attached_existing": True,
                        "note": "VCDS was already open; attached to it instead"}
            self.helper = probe
        else:
            existing_disp = _find_existing_vcds_linux()
            if existing_disp is not None:
                disp_attach = existing_disp or os.environ.get("DISPLAY") or ":0"
                self.display = Display(self.cfg, visible=True)
                self.display.name = disp_attach
                self._start_helper(disp_attach)
                running = self.helper.call("processes", name="VCDS.EXE").get("processes", [])
                if running:
                    info = self._bind(running[-1]["pid"])
                    return {**info, "attached_existing": True,
                            "note": "VCDS was already open (likely from the desktop); attached to it instead"}
                self.helper.close()
                self.helper = None
                self.display = None
        self.display = Display(self.cfg, visible)
        disp = self.display.start()
        argv = [exe] if self.cfg.native_windows else [self.cfg.wine, exe]
        with open(self.run_dir / "vcds.log", "ab") as log:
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
        step = 0.2
        while time.time() < deadline:
            try:
                if any(s.screen_id == "main" for s in self.snapshot().screens):
                    return True
            except BridgeError:
                pass
            pause(step)
            step = min(step * 1.5, 0.5)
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
    def _fetch_windows_with_controls(self) -> list[dict]:
        if self._supports_snapshot:
            try:
                return self.call("snapshot")["windows"]
            except BridgeError as e:
                if e.code != "bad_request":
                    raise
                self._supports_snapshot = False
        wins = self.call("windows")["windows"]
        out = []
        for w in wins:
            if not w["visible"] or w["class"].lower() in IGNORED_CLASSES:
                continue
            tree = self.call("tree", hwnd=w["hwnd"])
            out.append({**w, "controls": tree["controls"]})
        return out

    def snapshot(self) -> "Session":
        wins = self._fetch_windows_with_controls()
        screens: list[Screen] = []
        disabled = {w["hwnd"] for w in wins if not w["enabled"]}
        for w in wins:
            if not w.get("visible", True) or w["class"].lower() in IGNORED_CLASSES:
                continue
            controls = [control_from_raw(c, w["hwnd"]) for c in w["controls"]]
            assign_context(controls)
            visible_kinds = [c.kind for c in controls if c.visible and c.kind]
            push_texts = [c.text for c in controls if c.visible and c.kind == "push"]
            sid, risk = classify_window(w["title"], push_texts, control_kinds=visible_kinds)
            msg = ""
            if sid in ("message", "port_test_result"):
                msg = "\n".join(c.text for c in controls if c.kind == "static" and c.text.strip())
            modal_over = w["owner"] if (w["owner"] and w["owner"] in disabled) else None
            screens.append(Screen(hwnd=w["hwnd"], title=w["title"], screen_id=sid, risk=risk, owner=w["owner"],
                                  enabled=w["enabled"], modal_over=modal_over, controls=controls, message_text=msg))
        self.generation += 1
        self.screens = screens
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
        hwnd = parse_ref(ref)
        for s in self.screens:
            for c in s.controls:
                if c.hwnd == hwnd:
                    return s, c
            if s.hwnd == hwnd:
                return s, Control(hwnd=s.hwnd, window=s.hwnd, cls="#32770", text=s.title, id=0, visible=True,
                                  enabled=s.enabled, rect=[0, 0, 0, 0], kind="window")
        raise BridgeError("stale_view", f"{ref} is not in the current snapshot")

    def revalidate(self, ref: str, snapshot_id: int | None, *, fresh: bool = False) -> tuple[Screen, Control]:
        old_sig = None
        try:
            _, c0 = self.control(ref)
            old_sig = c0.signature() if c0.kind != "window" else None
        except BridgeError:
            if snapshot_id is not None:
                raise
        if not fresh or not self.screens:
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
        risk = control_risk(s, c)
        if action == "key":
            # Enter/Space reach the dialog's default button, so a key counts as its riskiest button.
            risk = "write" if s.risk in ("write", "unknown") else _worst_risk(
                [risk, *(control_risk(s, b) for b in s.controls if b.kind == "push" and b.visible)])
        elif action == "mouse" and (s.risk in ("write", "unknown") or c.kind == "window"):
            risk = "write"
        elif action == "command":
            # WM_COMMAND carries a 16-bit control id; judge every control with that id, unknown fails closed.
            if command_id is None or not 0 <= command_id <= 0xFFFF:
                raise BridgeError("bad_request", "command id must be 0..65535")
            risk = _worst_risk(control_risk(s, b) for b in s.controls if (b.id & 0xFFFF) == command_id)
        elif action == "close":
            # WM_CLOSE acts as Cancel on dialogs; on an unclassified window without Cancel we can't tell.
            has_cancel = any(b.kind == "push" and b.label.lower() == "cancel" for b in s.controls)
            risk = "navigate" if s.risk != "unknown" or has_cancel else "write"
        if risk in ("write", "clear_codes") and not approved:
            msg = ("Clearing fault codes goes through vcds_clear_codes" if risk == "clear_codes"
                   else f"'{c.label or c.cls}' on '{s.title}' can change the car")
            raise BridgeError("approval_required", msg, ref=c.ref, screen=s.screen_id, risk=risk)
        return risk

    def act(self, action: str, ref: str, snapshot_id: int | None = None, approved: bool = False,
            fresh: bool = False, **args) -> dict:
        s, c = self.revalidate(ref, snapshot_id, fresh=fresh)
        cmd_id = int(args["id"]) if action == "command" and args.get("id") is not None else None
        risk = self.guard(s, c, action, approved, command_id=cmd_id)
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
            r = self.call("command", hwnd=s.hwnd, id=cmd_id)
        else:
            raise BridgeError("bad_request", f"unknown action {action}")
        self.log("act", action=action, ref=ref, text=c.label, screen=s.screen_id, risk=risk)
        before = s.screen_id
        self._settle(float(args.get("settle", 0.4)))
        act = self.active()
        return {"ok": True, "action": action, "target": {"ref": c.ref, "text": c.label, "screen": before},
                "risk": risk, "delivery": r.get("delivery", "sent"), **({"readback": r["readback"]} if "readback" in r else {}),
                "now_active": act.summary() if act else None, "snapshot_id": self.generation}

    def _window_signature(self) -> tuple:
        return tuple((x.hwnd, x.title, x.enabled) for x in self.screens)

    def _settle(self, limit: float) -> None:
        """Wait up to `limit` s; stop early once the windows changed and held still for two polls."""
        start, prev = self._window_signature(), None
        deadline = time.time() + limit * config.PACE
        while True:
            pause(0.1)
            self.snapshot()
            sig = self._window_signature()
            if (sig != start and sig == prev) or time.time() >= deadline:
                return
            prev = sig

    def press(self, text: str, screen: str | None = None, kind: str = "push", approved: bool = False,
              context: str | None = None, settle: float = 0.4, fresh: bool = False) -> dict:
        if not fresh or not self.screens:
            self.snapshot()
        c = resolve(self.screens, text=text, kind=kind, screen=screen, context=context)
        return self.act("click", c.ref, snapshot_id=self.generation, approved=approved, settle=settle, fresh=True)

    def wait_for(self, pred, timeout: float, interval: float = 0.5, what: str = "screen",
                 check_current: bool = False):
        if check_current and self.screens:
            if hit := pred(self):
                return hit
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.snapshot()
            if hit := pred(self):
                return hit
            pause(interval)
        act = self.active()
        raise BridgeError("timeout", f"waited {timeout}s for {what}", active=act.summary() if act else None)

    # -------------------------------------------------------------- capture
    def capture(self, hwnd: int | None = None, name: str | None = None) -> dict:
        if hwnd is None:
            self.snapshot()
            act = self.active()
            hwnd = act.hwnd if act else None
        if not hwnd:
            raise BridgeError("no_session", "no VCDS window to capture")
        stem = name or f"cap-{int(time.time() * 1000)}"
        bmp = self.run_dir / f"{stem}.bmp"
        r = self.call("capture", hwnd=hwnd, path=self.cfg.unix_path_to_wine(bmp), timeout=15)
        png = self.run_dir / f"{stem}.png"
        if bmp.exists():
            bmp_to_png(bmp, png)
            bmp.unlink()
        return {"path": str(png), "width": r.get("width"), "height": r.get("height"), "method": r.get("method"),
                "window": hwnd}

    def read_control(self, ref: str, offset: int = 0, limit: int = 200) -> dict:
        hwnd = parse_ref(ref)
        kind = None
        for s in self.screens:
            for c in s.controls:
                if c.hwnd == hwnd:
                    kind = c.kind
                    break
            if kind is not None:
                break
        if kind is None:
            raw = self.call("describe", hwnd=hwnd)["control"]
            kind = control_from_raw(raw, raw.get("parent", 0)).kind
            described_text = raw.get("text", "")
        else:
            described_text = None
        if kind in ("listview", "listbox", "combobox"):
            r = self.call("items", hwnd=hwnd, offset=offset, limit=limit, timeout=30)
            rows = r.get("rows", [])
            total = r.get("total", 0)
            return {"ref": ref, "source": r.get("source"), "owner_data": r.get("owner_data", False),
                    "columns": r.get("columns"), "total": total, "offset": offset, "rows": rows,
                    "returned": len(rows), "complete": offset + len(rows) >= total,
                    "next_offset": offset + len(rows) if offset + len(rows) < total else None}
        text = described_text if described_text is not None else self.call("describe", hwnd=hwnd)["control"]["text"]
        lines = text.splitlines()
        page = lines[offset: offset + limit]
        return {"ref": ref, "source": "WM_GETTEXT", "total": len(lines), "offset": offset, "rows": page,
                "returned": len(page), "complete": offset + len(page) >= len(lines),
                "next_offset": offset + len(page) if offset + len(page) < len(lines) else None}
