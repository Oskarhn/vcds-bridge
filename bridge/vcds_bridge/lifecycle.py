"""Starting, attaching to and stopping VCDS and its helper: the lifecycle half of session.Session."""
from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

from .config import pause
from .errors import BridgeError
from .helper import HelperProcess, missing_helper
from .procs import (Display, _bridge_xvfb_pid, _check_windows_elevation, _find_existing_vcds_linux, _pidfd,
                    _terminate_pidfd)
from .screens import classify_window

IGNORED_CLASSES = {
    "ime",
    "wine ime",
    "msctfime ui",
    "uac_inputindicatoroverlaywnd",
    "uac input indicator",
}
MIN_HELPER_VERSION = (0, 7, 0)  # 0.7.0: runs on the bridge's hidden desktop (VCDS_BRIDGE_DESKTOP)


class Lifecycle:
    """Mixed into Session; uses its cfg, helper, snapshot(), call() and log()."""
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
            self.visible = visible
            return self._bind_first(timeout)
        exe = self.cfg.vcds_exe
        if not exe or not Path(exe).exists():
            raise BridgeError("bad_request", f"VCDS.EXE not found: {exe}", next_step=(
                "Look for VCDS.EXE on this PC (or ask the user where VCDS is installed), then call start with "
                "vcds_exe=<full path>; the bridge remembers it."), user_action=(
                "If VCDS is not installed: install it from ross-tech.com (the user runs the installer)."))
        if not Path(self.cfg.helper_exe).is_file():
            raise missing_helper(self.cfg.helper_exe)  # before VCDS opens: nothing to clean up
        # Check for an already-open VCDS before starting Xvfb; a second one would fight over HEX-V2.
        if self.cfg.native_windows:
            return self._start_windows(exe, visible, timeout)
        if info := self._attach_existing_linux():
            self.visible = not info.get("adopted")
            return info
        self.visible = visible
        self.display = Display(self.cfg, visible)
        disp = self.display.start()
        argv = [exe] if self.cfg.native_windows else [self.cfg.wine, exe]
        with open(self.run_dir / "vcds.log", "ab") as log:
            self.vcds_proc = subprocess.Popen(argv, cwd=str(Path(exe).parent), env=self.cfg.wine_env(disp),
                                              stdout=log, stderr=log)
        self.started_by_us = True
        self._start_helper(disp)
        return self._bind_first(timeout, newest=True)

    def _windows_helper(self, desktop: str | None) -> HelperProcess:
        env = self.cfg.wine_env(None)
        if desktop:
            env["VCDS_BRIDGE_DESKTOP"] = desktop
        else:
            env.pop("VCDS_BRIDGE_DESKTOP", None)
        return HelperProcess(self._helper_argv(), env)

    def _start_windows(self, exe: str, visible: bool, timeout: float) -> dict:
        from . import winproc
        probe = self._windows_helper(None)
        self.helper = probe  # stop() closes it if anything below fails
        running = probe.call("processes", name="VCDS.EXE").get("processes", [])
        if running:
            if (taken := self._take_over_hidden([p["pid"] for p in running])) is not None:
                probe.close()
                return taken
            pid = running[-1]["pid"]
            info = self._bind(pid)
            self._require_windows_here(pid)
            self.visible = True
            return {**info, "attached_existing": True, "visible": True,
                    "note": "VCDS was already open; attached to it instead"
                            + ("" if visible else ". It stays on screen, since the user opened it")}
        self.visible = visible
        if not visible:
            probe.close()
            self.desktop = winproc.HiddenDesktop()
            self.helper = self._windows_helper(self.desktop.name)
        before = winproc.foreground_window()
        self.vcds_proc = winproc.spawn([exe], cwd=str(Path(exe).parent),
                                       desktop=self.desktop.name if self.desktop else None)
        self.started_by_us = True
        info = self._bind_first(timeout, newest=True)
        out = {**info, "visible": visible}
        if visible and self.focus_back:
            out["focus_returned"] = winproc.give_focus_back(before, self.pid or 0)
        return out

    def _require_windows_here(self, pid: int, wait: float = 5.0) -> None:
        """A VCDS whose windows are on no desktop we can see is driven out of sight by another vcds-bridge (another
        install or a second copy). Attaching would leave this one blind, so refuse. A VCDS still opening gets a
        moment to show its first window."""
        deadline = time.monotonic() + wait
        while not self.helper.call("windows", timeout=3).get("windows"):
            if time.monotonic() >= deadline:
                raise BridgeError("session_busy", f"VCDS (pid {pid}) is open, but out of sight: another vcds-bridge "
                                  "is driving it", next_step=(
                                      "Only one bridge can drive VCDS. Ask the user which agent should have it; the "
                                      "other one calls vcds_session(action='stop') or its daemon is stopped."))
            pause(0.2)

    def _take_over_hidden(self, pids: list[int]) -> dict | None:
        """A VCDS left on this bridge's hidden desktop by a daemon that died: follow it there and own it again.
        Only a VCDS that has its windows on that desktop counts, so a VCDS the user opened is never taken."""
        from . import winproc
        if not winproc.desktop_exists():
            return None
        desk = winproc.HiddenDesktop()
        helper = self._windows_helper(desk.name)
        for pid in reversed(pids):
            r = helper.call("bind", pid=pid)
            if r.get("ok") and helper.call("windows", timeout=3).get("windows"):
                self.desktop, self.helper = desk, helper
                info = self._bind(pid)
                self.vcds_proc = winproc.open_process(pid)
                self.visible, self.started_by_us = False, self.vcds_proc is not None
                return {**info, "attached_existing": True, "visible": False,
                        "note": "took over a hidden VCDS left by an earlier bridge session; stop will close it"}
        helper.close()
        desk.close()
        return None

    def _attach_existing_linux(self) -> dict | None:
        found = _find_existing_vcds_linux()
        if found is None:
            return None
        vcds_pid, disp = found
        disp = disp or os.environ.get("DISPLAY") or ":0"
        self.display = Display(self.cfg, visible=True)
        self.display.name = disp
        self._start_helper(disp)
        running = self.helper.call("processes", name="VCDS.EXE").get("processes", [])
        if not running:
            self.helper.close()
            self.helper, self.display = None, None
            return None
        info = self._bind(running[-1]["pid"])
        # Left on our own Xvfb by a daemon that died: adopt it, so stop() cleans it up.
        xvfb_pid = _bridge_xvfb_pid(disp)
        if xvfb_pid:
            self.adopted = {k: fd for k, fd in (("vcds", _pidfd(vcds_pid)), ("xvfb", _pidfd(xvfb_pid)))
                            if fd is not None}
            note = "adopted a VCDS left on the bridge's private display; stop will close it"
        else:
            note = "VCDS was already open (likely from the desktop); attached to it instead"
        return {**info, "attached_existing": True, "adopted": bool(xvfb_pid), "note": note}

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
        if self.cfg.native_windows and self.cfg.backend != "sim":
            _check_windows_elevation(pid)
        r = self.helper.call("bind", pid=pid)
        if not r.get("ok"):
            raise BridgeError(r.get("error", "no_process"), r.get("message", ""))
        ver = str(r.get("version") or "")
        if ver and not ver.startswith("sim"):
            nums = tuple(int(x) for x in re.findall(r"\d+", ver))
            if nums and nums < MIN_HELPER_VERSION:
                raise BridgeError("helper_failed",
                                  f"vcdshelper.exe {ver} is older than required {'.'.join(map(str, MIN_HELPER_VERSION))}; "
                                  "rebuild with ./hands/build.sh")
        self.pid = pid
        self.log("bind", pid=pid, helper_version=ver or None)
        return {"session": self.id, "vcds_pid": pid, "display": self.display.name if self.display else None,
                "run_dir": str(self.run_dir)}

    def _wait_main(self, deadline: float) -> bool:
        self._starting = True
        try:
            return self._wait_main_screen(deadline)
        finally:
            self._starting = False

    def _wait_main_screen(self, deadline: float) -> bool:
        step = 0.2
        while time.time() < deadline:
            try:
                screens = self.snapshot().screens
                # Dismiss non-interactive startup balloons (e.g. "VCDS: software out of date" BalloonHelpClassDS)
                # that leave Main Screen buttons disabled until closed.
                for b in screens:
                    if b.screen_id == "balloon_notice":
                        try:
                            self.call("close", hwnd=b.hwnd)
                        except BridgeError:
                            pass
                main = next((s for s in screens if s.screen_id == "main"), None)
                if main and (not main.controls or any(c.kind == "push" and c.enabled for c in main.controls)):
                    return True
            except BridgeError as e:
                # Live (garage/pc-chaos.py): Esc closed VCDS as it came up, and this wait ran its full 60 s.
                if e.code == "vcds_exited":
                    raise BridgeError("vcds_exited", "VCDS closed again while it was starting (a key press or "
                                      "another program may have closed it)") from None
            pause(step)
            step = min(step * 1.5, 0.5)
        return False

    def _close_vcds_politely(self, wait: float = 8.0) -> bool:
        """Ask our own VCDS to exit the way a user does (WM_CLOSE on the Main Screen), so it releases the
        HEX-V2 cleanly. Killing it mid-conversation can leave the interface confused for the next session."""
        if not (self.vcds_proc and self.vcds_proc.poll() is None and self.helper and self.helper.alive):
            return False
        try:
            main = next((w for w in self.call("windows", timeout=3)["windows"]
                         if w.get("visible", True) and w["enabled"] and classify_window(w["title"], [])[0] == "main"),
                        None)
            if main is None:  # a dialog is open over it, or VCDS is busy: the caller falls back to terminate
                return False
            self.call("close", hwnd=main["hwnd"], timeout=3)
            self.vcds_proc.wait(timeout=wait)
            return True
        except (BridgeError, subprocess.TimeoutExpired):
            return False

    def stop(self, *, force: bool = False) -> None:
        if self.watcher:
            self.watcher.stop()
            self.watcher = None
        if not force and self.started_by_us:
            self._close_vcds_politely()
        self.stopped = True
        if self.helper:
            if force and hasattr(self.helper, "kill"):
                self.helper.kill()
            else:
                self.helper.close()
        if self.started_by_us and self.vcds_proc and self.vcds_proc.poll() is None:
            self.vcds_proc.terminate()
            try:
                self.vcds_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.vcds_proc.kill()
        if self.started_by_us:
            try:
                self.close_vciconfig()  # one left behind keeps the adapter busy for the next VCDS
            except Exception as e:  # noqa: BLE001 - cleanup below must still run
                self.log("vciconfig_close_failed", error=f"{type(e).__name__}: {e}")
        if self.display:
            self.display.stop()
        if self.desktop:  # Windows frees it once VCDS and the helper on it have exited
            self.desktop.close()
            self.desktop = None
        for fd in self.adopted.values():  # VCDS first, then its Xvfb
            _terminate_pidfd(fd, 10)
        self.adopted = {}

    def vcds_running(self) -> bool:
        """Whether the bound VCDS.EXE still exists (the helper can outlive it)."""
        return bool(self._vcds_listed())

    def _vcds_listed(self) -> bool | None:
        """True / False: VCDS is or is not in the process list. None: the list could not be had (helper gone)."""
        try:
            procs = self.call("processes", name="VCDS.EXE").get("processes", [])
        except BridgeError:
            return None
        return any(p["pid"] == self.pid for p in procs)

    def close_vciconfig(self, wait_s: float = 0.0) -> int:
        """Close the idle Interface Config windows this VCDS opened (winproc.close_idle_vciconfig), waiting up to
        wait_s for one that is still checking for updates (it holds the adapter meanwhile). Returns how many
        are still open."""
        if not (self.pid and self.cfg.native_windows and self.cfg.backend != "sim"):
            return 0
        from . import winproc
        end = time.monotonic() + wait_s
        while (left := winproc.close_idle_vciconfig(self.pid, self.desktop.handle if self.desktop else None))                 and time.monotonic() < end:
            pause(0.5)
        return left

    def raise_if_closing(self, wait_s: float = 5.0) -> None:
        """Live 2026-12-10 (garage/pc-chaos.py): VCDS closed (X, Alt+F4, Esc) or killed just before or during a
        call. Its windows were gone while the process was still ending (VCDS takes a few seconds to let go of the
        interface), so the answer was not_found, stale_view or no_session. With no VCDS window left at all (a
        hidden one is shown again or named before this), wait for the process: if it ends, say vcds_exited."""
        if not self.pid:
            return
        try:
            if any(w.get("visible", True) and w["class"].lower() not in IGNORED_CLASSES
                   for w in self.call("windows")["windows"]):
                return  # VCDS is still there: the error stands as it is (Windows' own input windows do not count)
        except BridgeError:
            return
        end = time.monotonic() + wait_s
        while True:
            if self._vcds_listed() is False:
                raise BridgeError("vcds_exited", f"VCDS (pid {self.pid}) was closed")
            if time.monotonic() >= end:
                return
            pause(0.25)
