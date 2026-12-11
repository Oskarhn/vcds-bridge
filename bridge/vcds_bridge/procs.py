"""The VCDS process around a session: its display (Xvfb on Linux), elevation and process lookups."""
from __future__ import annotations

import os
import select
import shutil
import signal
import subprocess
from pathlib import Path

from .config import Config, pause, state_dir
from .errors import BridgeError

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
            raise BridgeError("bad_request", f"Xvfb not found at {xvfb}; run toolbox/fetch-xvfb.sh or use visible=true")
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


def _check_windows_elevation(pid: int) -> None:
    """Detect UAC/UIPI elevation mismatch when binding to VCDS.EXE on native Windows."""
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # PROCESS_QUERY_INFORMATION (0x0400) | PROCESS_VM_READ (0x0010) fails with ERROR_ACCESS_DENIED (5)
    # when target VCDS.EXE is elevated (Run as Administrator) and vcds-bridge is not.
    open_proc = k32.OpenProcess
    if hasattr(open_proc, "restype"):
        open_proc.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        open_proc.restype = wintypes.HANDLE
    handle = open_proc(0x0410, False, int(pid))
    if handle:
        close_handle = k32.CloseHandle
        if hasattr(close_handle, "argtypes"):
            close_handle.argtypes = [wintypes.HANDLE]
            close_handle.restype = wintypes.BOOL
        close_handle(handle)
        return
    if ctypes.get_last_error() == 5:
        # Seen live 2026-12-07: the VCDS installer's last page starts VCDS with the installer's
        # Administrator rights. Windows then blocks us from reading, clicking or even closing it,
        # so only the user can close that window. A VCDS the user opened normally is attached as is.
        raise BridgeError(
            "access_denied",
            "VCDS.EXE is running as Administrator (often because the VCDS installer started it), "
            "while vcds-bridge is not, so Windows blocks the bridge from reading, clicking or closing it.",
            elevated_vcds_pid=int(pid),
            user_action="Close the open VCDS window, then let the agent start VCDS again. "
                        "Do not tick 'Run as administrator' for VCDS.",
        )


def _pidfd(pid: int) -> int | None:
    """A handle on this exact process, taken at adoption: unlike a pid it can never point at a reused number."""
    try:
        return os.pidfd_open(pid)
    except (ProcessLookupError, OSError):
        return None


def _terminate_pidfd(fd: int, timeout: float) -> None:
    """SIGTERM an adopted process (not our child) through its pidfd, SIGKILL it if it lingers."""
    try:
        signal.pidfd_send_signal(fd, signal.SIGTERM)
        if not select.select([fd], [], [], timeout)[0]:  # a pidfd turns readable when the process exits
            signal.pidfd_send_signal(fd, signal.SIGKILL)
    except ProcessLookupError:
        pass  # already gone
    finally:
        os.close(fd)


def _bridge_xvfb_pid(display: str) -> int | None:
    """Pid of the Xvfb serving `display` if it is one the bridge starts (:90..:139, our uid)."""
    try:
        n = int(display.lstrip(":").split(".")[0])
        if not 90 <= n < 140:
            return None
        pid = int(Path(f"/tmp/.X{n}-lock").read_text().strip())
        proc = Path(f"/proc/{pid}")
        argv0 = (proc / "cmdline").read_bytes().split(b"\0")[0]
        if proc.stat().st_uid == os.getuid() and Path(argv0.decode(errors="replace")).name == "Xvfb":
            return pid
    except (OSError, ValueError):
        pass
    return None


def _find_existing_vcds_linux() -> tuple[int, str] | None:
    """If VCDS.EXE is already running under our uid on Linux, return its pid and DISPLAY ('' if unset).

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
            disp = next((i.split(b"=", 1)[1] for i in env if i.startswith(b"DISPLAY=")), b"")
            return int(entry.name), disp.decode("utf-8", "replace")
        except OSError:
            continue
    return None
