"""Windows only: run VCDS without getting in the user's way.

Hidden mode puts VCDS on a desktop of the bridge's own. The user never sees it, and it can never take focus or
cover another window, while the helper still reads and clicks it (window messages work across desktops).
Visible mode starts VCDS on the user's desktop and, if VCDS grabbed focus while starting, gives it back to the
window the user was in. Clicks themselves never move focus: the helper only posts window messages.
"""
from __future__ import annotations

import ctypes
import hashlib
import subprocess
from ctypes import wintypes

from .paths import state_dir

DESKTOP_PREFIX = "vcds-bridge"
_GENERIC_ALL = 0x10000000
_WAIT_TIMEOUT = 0x102
_STILL_ACTIVE = 259
_SWP_NOSIZE, _SWP_NOMOVE, _SWP_NOACTIVATE = 0x1, 0x2, 0x10

_u32 = ctypes.WinDLL("user32", use_last_error=True)
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)

_u32.CreateDesktopW.restype = wintypes.HANDLE
_u32.CreateDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, wintypes.DWORD,
                                wintypes.DWORD, ctypes.c_void_p]
_u32.OpenDesktopW.restype = wintypes.HANDLE
_u32.OpenDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_u32.CloseDesktop.argtypes = [wintypes.HANDLE]
_u32.GetForegroundWindow.restype = wintypes.HWND
_u32.GetWindowThreadProcessId.restype = wintypes.DWORD
_u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_u32.IsWindow.argtypes = [wintypes.HWND]
_u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
_u32.SetForegroundWindow.argtypes = [wintypes.HWND]
_u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, wintypes.UINT]
_k32.WaitForSingleObject.restype = wintypes.DWORD
_k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
_k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
                ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


_k32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
                                wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
                                ctypes.POINTER(_STARTUPINFOW), ctypes.POINTER(_PROCESS_INFORMATION)]


def desktop_name() -> str:
    """One desktop per bridge install (state folder), so a second bridge, or the test suite, never shares it."""
    return f"{DESKTOP_PREFIX}-{hashlib.sha256(str(state_dir()).encode()).hexdigest()[:10]}"


class HiddenDesktop:
    """The bridge's own desktop. It lives while this handle is open or any process runs on it."""

    def __init__(self, name: str | None = None):
        name = name or desktop_name()
        self.name = name
        self.handle = _u32.CreateDesktopW(name, None, None, 0, _GENERIC_ALL, None)  # opens it if it exists
        if not self.handle:
            raise OSError(ctypes.get_last_error(), f"CreateDesktop({name}) failed")

    def close(self) -> None:
        if self.handle:
            _u32.CloseDesktop(self.handle)
            self.handle = None


def desktop_exists(name: str | None = None) -> bool:
    h = _u32.OpenDesktopW(name or desktop_name(), 0, False, _GENERIC_ALL)
    if h:
        _u32.CloseDesktop(h)
    return bool(h)


class WinProcess:
    """The parts of subprocess.Popen that Session uses, for a process started with CreateProcessW."""

    def __init__(self, pi: _PROCESS_INFORMATION):
        self.pid = pi.dwProcessId
        self._h = pi.hProcess
        if pi.hThread:
            _k32.CloseHandle(pi.hThread)
        self.returncode: int | None = None

    def poll(self) -> int | None:
        if self.returncode is None:
            code = wintypes.DWORD()
            if _k32.GetExitCodeProcess(self._h, ctypes.byref(code)) and code.value != _STILL_ACTIVE:
                self.returncode = code.value
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        ms = 0xFFFFFFFF if timeout is None else max(0, int(timeout * 1000))
        if _k32.WaitForSingleObject(self._h, ms) == _WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired("VCDS.EXE", timeout)
        return self.poll() or 0

    def terminate(self) -> None:
        if self.poll() is None:
            _k32.TerminateProcess(self._h, 1)

    kill = terminate

    def __del__(self):
        if getattr(self, "_h", None):
            _k32.CloseHandle(self._h)
            self._h = None


_SYNCHRONIZE, _PROCESS_TERMINATE, _PROCESS_QUERY_LIMITED = 0x00100000, 0x0001, 0x1000
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]


def open_process(pid: int) -> WinProcess | None:
    """A handle on a running process the bridge did not start itself (e.g. its own VCDS from a dead daemon)."""
    h = _k32.OpenProcess(_SYNCHRONIZE | _PROCESS_TERMINATE | _PROCESS_QUERY_LIMITED, False, int(pid))
    if not h:
        return None
    pi = _PROCESS_INFORMATION(hProcess=h, hThread=None, dwProcessId=int(pid), dwThreadId=0)
    return WinProcess(pi)


def spawn(argv: list[str], cwd: str, desktop: str | None = None) -> WinProcess:
    """Start a program, on the named desktop if given (else the user's)."""
    si = _STARTUPINFOW()
    si.cb = ctypes.sizeof(si)
    if desktop:
        si.lpDesktop = desktop
    pi = _PROCESS_INFORMATION()
    cmd = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
    if not _k32.CreateProcessW(None, cmd, None, None, False, 0, None, cwd, ctypes.byref(si), ctypes.byref(pi)):
        raise OSError(ctypes.get_last_error(), f"CreateProcess failed for {argv[0]}")
    return WinProcess(pi)


def _window_pid(hwnd) -> int:
    pid = wintypes.DWORD()
    _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def foreground_window() -> int:
    return _u32.GetForegroundWindow() or 0


def give_focus_back(prev_hwnd: int, vcds_pid: int) -> bool:
    """If VCDS took the foreground while starting, hand it back to the window the user was in and put VCDS
    behind that window. Does nothing if the user has since moved on to something other than VCDS."""
    fg = _u32.GetForegroundWindow()
    if not prev_hwnd or not fg or _window_pid(fg) != vcds_pid or not _u32.IsWindow(prev_hwnd):
        return False
    if _window_pid(prev_hwnd) == vcds_pid:
        return False
    me, them = _k32.GetCurrentThreadId(), _u32.GetWindowThreadProcessId(fg, None)
    attached = bool(_u32.AttachThreadInput(me, them, True))  # lets a background process pass the focus on
    try:
        ok = bool(_u32.SetForegroundWindow(prev_hwnd))
    finally:
        if attached:
            _u32.AttachThreadInput(me, them, False)
    _u32.SetWindowPos(fg, prev_hwnd, 0, 0, 0, 0, _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE)
    return ok


def is_minimized(hwnd: int) -> bool:
    return bool(_u32.IsIconic(wintypes.HWND(hwnd)))


def seconds_since_input() -> float:
    lii = _LASTINPUTINFO(cbSize=ctypes.sizeof(_LASTINPUTINFO))
    if not _u32.GetLastInputInfo(ctypes.byref(lii)):
        return float("inf")
    return ((_k32.GetTickCount() - lii.dwTime) & 0xFFFFFFFF) / 1000.0


def user_is_in(pid: int, within_s: float = 3.0) -> bool:
    """True when the user is working in this process's window right now (it has focus and they just used it)."""
    fg = _u32.GetForegroundWindow()
    return bool(fg) and _window_pid(fg) == pid and seconds_since_input() <= within_s



_psapi = ctypes.WinDLL("psapi", use_last_error=True)
_psapi.EnumProcesses.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
_k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                            ctypes.POINTER(wintypes.DWORD)]


def all_pids() -> set[int]:
    """Every process id on the PC. Ids only, so it is cheap enough to call several times a second."""
    n = 2048
    while True:
        arr = (wintypes.DWORD * n)()
        got = wintypes.DWORD()
        if not _psapi.EnumProcesses(arr, ctypes.sizeof(arr), ctypes.byref(got)):
            return set()
        count = got.value // ctypes.sizeof(wintypes.DWORD)
        if count < n:
            return set(arr[:count])
        n *= 2


def exe_name(pid: int) -> str:
    """The program file name of a process ('' if it is gone or not ours to look at)."""
    return exe_path(pid).rsplit("\\", 1)[-1]


def exe_path(pid: int) -> str:
    """The full program path of a process ('' if it is gone or not ours to look at)."""
    h = _k32.OpenProcess(_PROCESS_QUERY_LIMITED, False, int(pid))
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if not _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return ""
        return buf.value
    finally:
        _k32.CloseHandle(h)


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]


_k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_k32.Process32FirstW.argtypes = _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_u32.EnumDesktopWindows.argtypes = [wintypes.HANDLE, _ENUM_PROC, wintypes.LPARAM]
_u32.EnumChildWindows.argtypes = [wintypes.HWND, _ENUM_PROC, wintypes.LPARAM]
_u32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPVOID,
                                     wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
_u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_u32.IsWindowVisible.argtypes = _u32.IsWindowEnabled.argtypes = [wintypes.HWND]  # a 64-bit handle must not be cut to an int


def _vciconfig_pids(vcds_pid: int) -> set[int]:
    """Interface Config processes this VCDS started, or that a process now gone started (a VCDS that was closed
    or killed): one the user opened from the Start menu has a live parent (Explorer) and is left alone."""
    snap = _k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return set()
    alive, found, e = set(), {}, _PROCESSENTRY32W(dwSize=ctypes.sizeof(_PROCESSENTRY32W))
    try:
        ok = _k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            alive.add(e.th32ProcessID)
            if e.szExeFile.lower() == "vciconfig.exe":
                found[e.th32ProcessID] = e.th32ParentProcessID
            ok = _k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        _k32.CloseHandle(snap)
    return {p for p, parent in found.items() if parent == vcds_pid or parent not in alive}


def _text(h) -> str:
    buf, got = ctypes.create_unicode_buffer(512), ctypes.c_size_t()
    _u32.SendMessageTimeoutW(h, 0x000D, 512, buf, 0x2, 300, ctypes.byref(got))  # WM_GETTEXT, SMTO_ABORTIFHUNG
    return buf.value


def vciconfig_idle(controls: list[tuple[str, bool]]) -> bool:
    """(text, enabled) of the visible controls of a VCDS Interface Config window: it has checked for an update,
    found none, and offers none (Download & Update greyed out), so closing it can stop nothing."""
    texts = " ".join(t for t, _ in controls).lower()
    download = [en for t, en in controls if t.lower().startswith("download")]
    return "up to date" in texts and download == [False]


def close_idle_vciconfig(vcds_pid: int, desktop=None) -> int:
    """Live 2026-12-10, HEX-V2 on USB: when the adapter is busy talking to VCDS-Cloud during a port test, VCDS
    says so in a box, and answering it opens Ross-Tech's Interface Config (VCIConfig -u -f) on its Update page.
    That window stays open and keeps the adapter busy, also after VCDS has gone. Close each such one
    (_vciconfig_pids) once it is idle (vciconfig_idle); leave any other. Returns how many are still open."""
    pids = _vciconfig_pids(vcds_pid)
    if not pids:
        return 0
    tops: list[int] = []

    def top(h, _):
        p = wintypes.DWORD()
        _u32.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value in pids and _u32.IsWindowVisible(h) and _text(h).startswith("VCDS Interface Config"):
            tops.append(h)
        return True
    cb = _ENUM_PROC(top)
    for desk in {desktop, None}:
        _u32.EnumDesktopWindows(desk, cb, 0)
    left = 0
    for h in tops:
        if vciconfig_idle(_visible_controls(h)):
            _u32.PostMessageW(h, 0x0010, 0, 0)  # WM_CLOSE, as its own close box does
        else:
            left += 1
    return left


def _visible_controls(h) -> list[tuple[str, bool]]:
    out: list[tuple[str, bool]] = []

    def kid(c, _):
        if _u32.IsWindowVisible(c):
            out.append((_text(c), bool(_u32.IsWindowEnabled(c))))
        return True
    _u32.EnumChildWindows(h, _ENUM_PROC(kid), 0)
    return out
