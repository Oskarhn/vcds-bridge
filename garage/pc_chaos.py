"""What a user, or another program, can do to the PC while the bridge drives VCDS: the disturbances for
garage/pc-chaos.py. Windows only.

Safe for the person at the PC: keystrokes and clicks sent with SendInput go only to a Notepad this module started
(or to VCDS when it is on screen), checked just before each one, so nothing is typed into the user's own work.
Everything started here is stopped afterwards (World.cleanup).
"""
from __future__ import annotations

import ctypes
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))

_u32 = ctypes.WinDLL("user32", use_last_error=True)
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_ntdll = ctypes.WinDLL("ntdll")

WM_CLOSE, WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP, WM_CHAR = 0x10, 0x100, 0x101, 0x104, 0x105, 0x102
WM_SYSCOMMAND, SC_CLOSE, BM_CLICK = 0x112, 0xF060, 0xF5
SW_HIDE, SW_SHOWNORMAL, SW_MINIMIZE, SW_MAXIMIZE, SW_RESTORE = 0, 1, 6, 3, 9
HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
VK = {"esc": 0x1B, "enter": 0x0D, "tab": 0x09, "space": 0x20, "alt": 0x12, "ctrl": 0x11, "shift": 0x10,
      "f1": 0x70, "f4": 0x73, "f5": 0x74, "f10": 0x79, "caps": 0x14, "num": 0x90, "win": 0x5B, "snapshot": 0x2C,
      "c": 0x43, "v": 0x56, "a": 0x41, "z": 0x5A, "del": 0x2E, "back": 0x08, "left": 0x25, "down": 0x28}

_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_u32.EnumDesktopWindows.argtypes = [wintypes.HANDLE, _WNDENUMPROC, wintypes.LPARAM]
_u32.EnumChildWindows.argtypes = [wintypes.HWND, _WNDENUMPROC, wintypes.LPARAM]
_u32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
_u32.OpenDesktopW.restype = wintypes.HANDLE
_u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, wintypes.UINT]
_u32.GetLastActivePopup.restype = wintypes.HWND
_u32.GetForegroundWindow.restype = wintypes.HWND
_u32.WindowFromPoint.restype = wintypes.HWND
_u32.GetAncestor.restype = wintypes.HWND
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.CreateFileW.restype = wintypes.HANDLE


# ------------------------------------------------------------------ windows and processes
def pids_named(exe: str) -> set[int]:
    """Processes by program name, in a few milliseconds (tasklist took half a second a call)."""
    from vcds_bridge.winproc import all_pids, exe_name
    return {p for p in all_pids() if exe_name(p).lower() == exe.lower()}


def window_pid(hwnd) -> int:
    pid = wintypes.DWORD()
    _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def title(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    _u32.GetWindowTextW(hwnd, buf, 256)
    return buf.value


def class_name(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(64)
    _u32.GetClassNameW(hwnd, buf, 64)
    return buf.value


_DESK = None
# Windows of VCDS's process that are not VCDS: the input indicator and the IME. On the hidden desktop the first of
# them came before VCDS's own window, so "minimise VCDS" minimised nothing (first 1000-case run).
NOT_VCDS = ("UAC_InputIndicatorOverlayWnd", "UAC Input Indicator", "Touch Tooltip Window", "CicLoaderWndClass",
            "CiceroUIWndFrame", "MSCTFIME UI", "IME")


def top_windows(pids: set[int]) -> list[int]:
    """Visible top windows of these processes, on the user's desktop and on the bridge's hidden one. The hidden
    desktop stays open: with it closed, Windows gave these windows no title or class."""
    global _DESK
    from vcds_bridge.winproc import desktop_name
    found: list[int] = []

    def cb(hwnd, _):
        if window_pid(hwnd) in pids and _u32.IsWindowVisible(hwnd) and class_name(hwnd) not in NOT_VCDS:
            found.append(hwnd)
        return True
    proc = _WNDENUMPROC(cb)
    _u32.EnumWindows(proc, 0)
    if not _DESK:
        _DESK = _u32.OpenDesktopW(desktop_name(), 0, False, 0x10000000)
    if _DESK:
        _u32.EnumDesktopWindows(_DESK, proc, 0)
    return list(dict.fromkeys(found))


def children(hwnd) -> list[int]:
    found: list[int] = []
    proc = _WNDENUMPROC(lambda h, _: found.append(h) or True)
    _u32.EnumChildWindows(hwnd, proc, 0)
    return found


def foreground_pid() -> int:
    return window_pid(_u32.GetForegroundWindow())


def post(hwnd, msg: int, wp: int = 0, lp: int = 0) -> None:
    _u32.PostMessageW(hwnd, msg, wp, lp)


def suspend(pid: int, seconds: float, stop: threading.Event) -> None:
    h = _k32.OpenProcess(0x0800, False, pid)  # PROCESS_SUSPEND_RESUME
    if not h:
        return
    try:
        _ntdll.NtSuspendProcess(h)
        stop.wait(seconds)
    finally:
        _ntdll.NtResumeProcess(h)
        _k32.CloseHandle(h)


def set_priority(pid: int, cls: int) -> None:
    h = _k32.OpenProcess(0x0200, False, pid)  # PROCESS_SET_INFORMATION
    if h:
        _k32.SetPriorityClass(h, cls)
        _k32.CloseHandle(h)


def rect(hwnd) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    _u32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


# ------------------------------------------------------------------ input, only where it is safe
class _KI(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _MI(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _U(ctypes.Union):
    _fields_ = [("ki", _KI), ("mi", _MI), ("pad", ctypes.c_byte * 32)]


class _IN(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


def _send(inputs: list[_IN]) -> None:
    arr = (_IN * len(inputs))(*inputs)
    _u32.SendInput(len(inputs), arr, ctypes.sizeof(_IN))


def _key(vk: int, up: bool = False) -> _IN:
    i = _IN(type=1)
    i.ki = _KI(wVk=vk, dwFlags=2 if up else 0)
    return i


def _char(ch: str, up: bool = False) -> _IN:
    i = _IN(type=1)
    i.ki = _KI(wScan=ord(ch), dwFlags=0x4 | (2 if up else 0))  # KEYEVENTF_UNICODE
    return i


def safe_keys(allowed: set[int], combo: list[str] | str) -> bool:
    """Press keys only while a window of an allowed process is in front. Returns whether they were sent."""
    if not allowed or foreground_pid() not in allowed:
        return False
    if isinstance(combo, str):
        _send([x for ch in combo for x in (_char(ch), _char(ch, True))])
    else:
        vks = [VK[k] for k in combo]
        _send([_key(v) for v in vks] + [_key(v, True) for v in reversed(vks)])
    return True


def safe_click(allowed: set[int], x: int, y: int) -> bool:
    hwnd = _u32.WindowFromPoint(wintypes.POINT(x, y))
    if not hwnd or window_pid(_u32.GetAncestor(hwnd, 2) or hwnd) not in allowed or foreground_pid() not in allowed:
        return False
    _u32.SetCursorPos(x, y)
    for flag in (2, 4):  # left down, left up
        i = _IN(type=0)
        i.mi = _MI(dwFlags=flag)
        _send([i])
    return True


# ------------------------------------------------------------------ the world one case acts on
@dataclass
class World:
    vcds_exe: str
    started: list[subprocess.Popen] = field(default_factory=list)
    notepads: set[int] = field(default_factory=set)
    restore: list[Callable[[], object]] = field(default_factory=list)
    did: list[str] = field(default_factory=list)  # what actually happened, for the report

    def vcds_pids(self) -> set[int]:
        return pids_named("VCDS.EXE")

    def vcds_main(self):
        wins = top_windows(self.vcds_pids())
        named = [h for h in wins if title(h).startswith("VCDS")]
        return (named or wins or [None])[0]

    def run(self, argv: list[str], **kw) -> subprocess.Popen:
        p = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
        self.started.append(p)
        return p

    def notepad(self) -> set[int]:
        if not self.notepads:
            before = pids_named("Notepad.exe")
            self.run(["notepad.exe"])
            for _ in range(50):
                time.sleep(0.1)
                new = pids_named("Notepad.exe") - before
                if new and top_windows(new):
                    self.notepads = new
                    break
        for h in top_windows(self.notepads):
            _u32.SetForegroundWindow(h)
        return self.notepads

    def cleanup(self) -> None:
        for fn in reversed(self.restore):
            try:
                fn()
            except Exception:  # noqa: BLE001 - put back what can be put back
                pass
        for pid in self.notepads:  # Notepad may ask to save: it is simply ended
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
        for p in self.started:
            if p.poll() is None:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)


# ------------------------------------------------------------------ the disturbances
def _repeat(stop: threading.Event, seconds: float, every: float, fn: Callable[[], object]) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end and not stop.is_set():
        fn()
        stop.wait(every)


def _vcds_target(w: World):
    main = w.vcds_main()
    return (_u32.GetLastActivePopup(main) or main) if main else None


def _vcds_keys(w: World, msgs: list[tuple[int, int, int]], stop: threading.Event, seconds: float = 2.0) -> None:
    def once():
        target = _vcds_target(w)
        if target:
            focus = [c for c in children(target) if _u32.IsWindowVisible(c)][:1] or [target]
            for m, wp, lp in msgs:
                post(focus[0], m, wp, lp)
    _repeat(stop, seconds, 0.25, once)


def _key_msgs(name: str) -> list[tuple[int, int, int]]:
    v = VK[name]
    return [(WM_KEYDOWN, v, 1), (WM_KEYUP, v, 0xC0000001)]


NEVER_CLICK = ("do it", "go!", "save", "yes", "exit", "clear", "start", "test", "ok")


def _vcds_click_random(w: World, rnd: random.Random) -> None:
    target = _vcds_target(w)
    if not target:
        return
    buttons = [c for c in children(target) if class_name(c) == "Button" and _u32.IsWindowVisible(c)
               and _u32.IsWindowEnabled(c) and title(c).strip()]
    safe = [b for b in buttons if not any(t in title(b).lower() for t in NEVER_CLICK)]
    if safe:
        b = rnd.choice(safe)
        w.did.append(f"clicked VCDS '{title(b)}'")
        post(b, BM_CLICK)


def _on_vcds(w: World, fn: Callable[[int], object]) -> None:
    main = w.vcds_main()
    if main:
        w.did.append(f"on '{title(main)}'")
        fn(main)
    else:
        w.did.append("no VCDS window found")


def _move(w: World, x: int, y: int, cx: int = 0, cy: int = 0) -> None:
    def go(h):
        left, top, right, bottom = rect(h)
        w.restore.append(lambda: _u32.SetWindowPos(h, 0, left, top, right - left, bottom - top, 0x14))
        _u32.SetWindowPos(h, 0, x, y, cx, cy, 0x14 | (0 if cx else 0x1))  # NOZORDER|NOACTIVATE (|NOSIZE)
    _on_vcds(w, go)


def _show(w: World, how: int) -> None:
    def go(h):
        w.restore.append(lambda: _u32.ShowWindow(h, SW_RESTORE if how != SW_HIDE else SW_SHOWNORMAL))
        _u32.ShowWindow(h, how)
    _on_vcds(w, go)


def _topmost(w: World) -> None:
    def go(h):
        w.restore.append(lambda: _u32.SetWindowPos(h, HWND_NOTOPMOST, 0, 0, 0, 0, 0x13))
        _u32.SetWindowPos(h, HWND_TOPMOST, 0, 0, 0, 0, 0x13)
    _on_vcds(w, go)


def _disable(w: World, seconds: float, stop: threading.Event) -> None:
    def go(h):
        _u32.EnableWindow(h, False)
        w.restore.append(lambda: _u32.EnableWindow(h, True))
        stop.wait(seconds)
        _u32.EnableWindow(h, True)
    _on_vcds(w, go)


def _close_popup(w: World, stop: threading.Event) -> None:
    def once():
        main = w.vcds_main()
        pop = _u32.GetLastActivePopup(main) if main else None
        if pop and pop != main:
            w.did.append(f"closed '{title(pop)}'")
            post(pop, WM_CLOSE)
    _repeat(stop, 3.0, 0.2, once)


def _kill(exe: str) -> None:
    subprocess.run(["taskkill", "/F", "/IM", exe], capture_output=True)


def _suspend_vcds(w: World, seconds: float, stop: threading.Event) -> None:
    ts = [threading.Thread(target=suspend, args=(pid, seconds, stop)) for pid in w.vcds_pids()]
    for t in ts:
        t.start()
    for t in ts:
        t.join()


def _cpu_burn(w: World, seconds: float) -> None:
    code = f"import time\nend=time.time()+{seconds}\nwhile time.time()<end: pass"
    ps = [w.run([sys.executable, "-c", code]) for _ in range(os.cpu_count() or 4)]
    for p in ps:
        set_priority(p.pid, 0x80)  # HIGH_PRIORITY_CLASS
    for p in ps:
        p.wait(seconds + 20)


def _memory(w: World, mb: int, seconds: float) -> None:
    w.run([sys.executable, "-c", f"import time;b=bytearray({mb}*1024*1024);time.sleep({seconds})"]).wait(seconds + 60)


def _disk(mb: int) -> None:
    path = Path(tempfile.gettempdir()) / f"pc-chaos-{os.getpid()}.bin"
    block = os.urandom(1024 * 1024)
    try:
        with open(path, "wb") as f:
            for _ in range(mb):
                f.write(block)
            f.flush()
            os.fsync(f.fileno())
    finally:
        path.unlink(missing_ok=True)


def _clipboard_hold(seconds: float, stop: threading.Event) -> None:
    if _u32.OpenClipboard(None):
        try:
            stop.wait(seconds)
        finally:
            _u32.CloseClipboard()


def _clipboard_spam(stop: threading.Event) -> None:
    _repeat(stop, 2.0, 0.1, lambda: subprocess.run(["cmd", "/c", "echo pc-chaos %RANDOM%| clip"],
                                                   capture_output=True))


def _second_vcds(w: World, stop: threading.Event, close_after: float) -> None:
    before = w.vcds_pids()
    subprocess.Popen([w.vcds_exe], cwd=str(Path(w.vcds_exe).parent))
    stop.wait(close_after)
    for pid in w.vcds_pids() - before:
        w.did.append("closed the second VCDS")
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)


def _other_client(w: World, op: str, args: dict, n: int = 1) -> None:
    from vcds_bridge.daemon import DaemonClient

    def one(i):
        try:
            r = DaemonClient(f"pc-chaos-other-{i}").call(op, **args)
            w.did.append(f"other client {op}: {'ok' if r.get('ok') else r.get('error')}")
        except Exception as e:  # noqa: BLE001 - the other client's fate is not what is tested
            w.did.append(f"other client {op}: {type(e).__name__}")
    ts = [threading.Thread(target=one, args=(i,)) for i in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(120)


def _lock_vcds_logs(w: World, seconds: float, stop: threading.Event) -> None:
    logs = Path(w.vcds_exe).parent / "Logs"
    files = sorted(logs.rglob("*.txt"), key=lambda p: p.stat().st_mtime)[-3:] if logs.exists() else []
    handles = []
    for f in files:  # share mode 0: nobody else may read or write it while held
        h = _k32.CreateFileW(str(f), 0x80000000, 0, None, 3, 0, None)
        if h and h != wintypes.HANDLE(-1).value:
            handles.append(h)
    w.did.append(f"locked {len(handles)} VCDS log files")
    stop.wait(seconds)
    for h in handles:
        _k32.CloseHandle(h)


def _notepad_typing(w: World, rnd: random.Random, stop: threading.Event) -> None:
    pads = w.notepad()
    words = ["hello ", "ÆØÅ æøå ", "\t", "x" * 40, "12345", "VCDS ", "{}[]() ", "\r"]
    sent = []
    _repeat(stop, 2.5, 0.05, lambda: sent.append(safe_keys(pads, rnd.choice(words))))
    w.did.append(f"typed {sum(sent)} of {len(sent)} times (only with Notepad in front)")


def _notepad_keys(w: World, combos: list[list[str]], stop: threading.Event) -> None:
    pads = w.notepad()
    sent = []
    _repeat(stop, 2.0, 0.15, lambda: sent.extend(safe_keys(pads, c) for c in combos))
    w.did.append(f"pressed {sum(sent)} of {len(sent)} times (only with Notepad in front)")


def _toggle_lock(w: World, key: str) -> None:
    pads = w.notepad()
    if safe_keys(pads, [key]):
        w.restore.append(lambda: safe_keys(w.notepad(), [key]))


def _notepad_clicks(w: World, rnd: random.Random, stop: threading.Event) -> None:
    pads = w.notepad()

    def once():
        for h in top_windows(pads):
            left, top, right, bottom = rect(h)
            safe_click(pads, rnd.randint(left + 20, max(left + 21, right - 20)),
                       rnd.randint(top + 80, max(top + 81, bottom - 20)))
    _repeat(stop, 2.0, 0.1, once)


def _focus_thief(w: World, stop: threading.Event) -> None:
    pads = w.notepad()
    _repeat(stop, 3.0, 0.1, lambda: [_u32.SetForegroundWindow(h) for h in top_windows(pads)])


def _vcds_shown_keys(w: World, combos: list[list[str]], stop: threading.Event) -> None:
    """Real keystrokes into VCDS on screen: bring it forward, then press, only while it is in front."""
    def once():
        main = w.vcds_main()
        if main:
            _u32.SetForegroundWindow(_u32.GetLastActivePopup(main) or main)
            for c in combos:
                if safe_keys(w.vcds_pids(), c):
                    w.did.append(f"pressed {'+'.join(c)} in VCDS")
    _repeat(stop, 2.0, 0.3, once)


def _many_processes(w: World) -> None:
    for p in [w.run(["cmd", "/c", "exit"]) for _ in range(30)]:
        p.wait(30)


def _delete_screenshots() -> None:
    from vcds_bridge.paths import state_dir
    runs = sorted((state_dir() / "runs").glob("*/*"), key=lambda p: p.stat().st_mtime)
    for f in (list(runs[-1].glob("*.png"))[-5:] if runs else []):
        f.unlink(missing_ok=True)


def _mouse_wander(rnd: random.Random, stop: threading.Event) -> None:
    pt = wintypes.POINT()
    _u32.GetCursorPos(ctypes.byref(pt))
    try:
        _repeat(stop, 2.0, 0.02, lambda: _u32.SetCursorPos(rnd.randint(0, 1900), rnd.randint(0, 1000)))
    finally:
        _u32.SetCursorPos(pt.x, pt.y)


Act = Callable[[World, random.Random, threading.Event], object]
# name -> (what the user does, needs VCDS on screen, act)
DISTURBANCES: dict[str, tuple[str, bool, Act]] = {
    # other programs
    "notepad_open": ("opens Notepad", False, lambda w, r, s: w.notepad()),
    "notepad_typing": ("types in Notepad", False, _notepad_typing),
    "calc": ("opens Calculator", False, lambda w, r, s: w.run(["calc.exe"])),
    "mspaint": ("opens Paint", False, lambda w, r, s: w.run(["mspaint.exe"])),
    "cmd_window": ("opens a command window", False,
                   lambda w, r, s: w.run(["cmd.exe", "/k", "title pc-chaos"], creationflags=0x10)),
    "cpu_burn": ("runs something that uses every CPU core", False, lambda w, r, s: _cpu_burn(w, 4)),
    "memory_hog": ("runs something that takes 2 GB of memory", False, lambda w, r, s: _memory(w, 2048, 4)),
    "disk_write": ("copies a big file (writes 400 MB)", False, lambda w, r, s: _disk(400)),
    "many_processes": ("starts 30 small programs at once", False, lambda w, r, s: _many_processes(w)),
    "second_vcds": ("opens VCDS a second time", False, lambda w, r, s: _second_vcds(w, s, 4)),
    "second_vcds_left": ("opens VCDS a second time and leaves it a while", False,
                         lambda w, r, s: _second_vcds(w, s, 12)),
    "focus_thief": ("keeps clicking another window to the front", False, lambda w, r, s: _focus_thief(w, s)),
    # keys and the mouse, in Notepad
    "keys_esc": ("presses Esc again and again", False, lambda w, r, s: _notepad_keys(w, [["esc"]], s)),
    "keys_enter": ("presses Enter again and again", False, lambda w, r, s: _notepad_keys(w, [["enter"]], s)),
    "keys_alt_tab": ("presses Alt+Tab", False, lambda w, r, s: _notepad_keys(w, [["alt", "tab"]], s)),
    "keys_copy_paste": ("copies and pastes", False,
                        lambda w, r, s: _notepad_keys(w, [["ctrl", "a"], ["ctrl", "c"], ["ctrl", "v"]], s)),
    "keys_f_keys": ("presses F1, F5 and F10", False, lambda w, r, s: _notepad_keys(w, [["f1"], ["f5"], ["f10"]], s)),
    "keys_undo_del": ("presses Ctrl+Z, Delete and Backspace", False,
                      lambda w, r, s: _notepad_keys(w, [["ctrl", "z"], ["del"], ["back"]], s)),
    "keys_win": ("taps the Windows key", False, lambda w, r, s: _notepad_keys(w, [["win"], ["esc"]], s)),
    "keys_printscreen": ("presses Print Screen", False, lambda w, r, s: _notepad_keys(w, [["snapshot"]], s)),
    "keys_layout": ("switches keyboard layout twice (Alt+Shift)", False,
                    lambda w, r, s: _notepad_keys(w, [["alt", "shift"], ["alt", "shift"]], s)),
    "caps_lock": ("turns Caps Lock on", False, lambda w, r, s: _toggle_lock(w, "caps")),
    "num_lock": ("turns Num Lock off", False, lambda w, r, s: _toggle_lock(w, "num")),
    "mouse_clicks": ("clicks around in Notepad", False, _notepad_clicks),
    "mouse_wander": ("moves the mouse all over", False, lambda w, r, s: _mouse_wander(r, s)),
    # the clipboard
    "clipboard_hold": ("a program holds the clipboard open", False, lambda w, r, s: _clipboard_hold(4, s)),
    "clipboard_spam": ("a clipboard tool copies all the time", False, lambda w, r, s: _clipboard_spam(s)),
    # VCDS's window, from outside
    "vcds_minimize": ("minimises VCDS", False, lambda w, r, s: _show(w, SW_MINIMIZE)),
    "vcds_maximize": ("maximises VCDS", False, lambda w, r, s: _show(w, SW_MAXIMIZE)),
    "vcds_hide": ("a tool hides VCDS's window", False, lambda w, r, s: _show(w, SW_HIDE)),
    "vcds_offscreen": ("drags VCDS off the screen", False, lambda w, r, s: _move(w, -3000, -3000)),
    "vcds_tiny": ("shrinks VCDS to a sliver", False, lambda w, r, s: _move(w, 50, 50, 120, 40)),
    "vcds_topmost": ("a tool pins VCDS on top", False, lambda w, r, s: _topmost(w)),
    "vcds_disabled": ("VCDS stops taking input for 3 s", False, lambda w, r, s: _disable(w, 3, s)),
    "vcds_close_popup": ("closes whatever dialog VCDS shows", False, lambda w, r, s: _close_popup(w, s)),
    "vcds_wm_close": ("closes VCDS with the X", False, lambda w, r, s: _on_vcds(w, lambda h: post(h, WM_CLOSE))),
    "vcds_sys_close": ("presses Alt+F4 on VCDS", False,
                       lambda w, r, s: _on_vcds(w, lambda h: post(h, WM_SYSCOMMAND, SC_CLOSE))),
    "vcds_click_random": ("clicks a harmless button in VCDS", False, lambda w, r, s: _vcds_click_random(w, r)),
    "vcds_post_esc": ("presses Esc in VCDS", False, lambda w, r, s: _vcds_keys(w, _key_msgs("esc"), s)),
    "vcds_post_enter": ("presses Enter in VCDS", False, lambda w, r, s: _vcds_keys(w, _key_msgs("enter"), s)),
    "vcds_post_tab": ("presses Tab in VCDS", False, lambda w, r, s: _vcds_keys(w, _key_msgs("tab"), s)),
    "vcds_post_f1": ("presses F1 (help) in VCDS", False, lambda w, r, s: _vcds_keys(w, _key_msgs("f1"), s, 0.5)),
    "vcds_post_alt": ("taps Alt in VCDS (menu)", False,
                      lambda w, r, s: _vcds_keys(w, [(WM_SYSKEYDOWN, VK["alt"], 0x20000001),
                                                     (WM_SYSKEYUP, VK["alt"], 0xC0000001)], s)),
    "vcds_post_chars": ("types letters in VCDS", False,
                        lambda w, r, s: _vcds_keys(w, [(WM_CHAR, ord(c), 1) for c in "17abc"], s)),
    # VCDS on screen, real keys
    "shown_keys_esc": ("presses Esc with VCDS in front", True, lambda w, r, s: _vcds_shown_keys(w, [["esc"]], s)),
    "shown_keys_enter": ("presses Enter with VCDS in front", True,
                         lambda w, r, s: _vcds_shown_keys(w, [["enter"]], s)),
    "shown_keys_tab_space": ("presses Tab and Space with VCDS in front", True,
                             lambda w, r, s: _vcds_shown_keys(w, [["tab"], ["space"]], s)),
    "shown_keys_alt_f4": ("presses Alt+F4 with VCDS in front", True,
                          lambda w, r, s: _vcds_shown_keys(w, [["alt", "f4"]], s)),
    "shown_keys_arrows": ("presses arrow keys with VCDS in front", True,
                          lambda w, r, s: _vcds_shown_keys(w, [["down"], ["left"]], s)),
    # VCDS and the bridge's own processes
    "kill_vcds": ("VCDS crashes (killed)", False, lambda w, r, s: _kill("VCDS.EXE")),
    "suspend_vcds_short": ("VCDS hangs for 2 s", False, lambda w, r, s: _suspend_vcds(w, 2, s)),
    "suspend_vcds_long": ("VCDS hangs for 25 s", False, lambda w, r, s: _suspend_vcds(w, 25, s)),
    "vcds_low_priority": ("VCDS set to the lowest priority", False,
                          lambda w, r, s: [set_priority(p, 0x40) for p in w.vcds_pids()]),
    "kill_helper": ("antivirus kills the bridge's helper", False, lambda w, r, s: _kill("vcdshelper.exe")),
    "lock_vcds_logs": ("backup software locks VCDS's newest log files", False,
                       lambda w, r, s: _lock_vcds_logs(w, 4, s)),
    "delete_screenshots": ("a cleaner deletes the bridge's screenshots", False,
                           lambda w, r, s: _delete_screenshots()),
    # other agents and tools on the bridge
    "other_client_status": ("five other programs ask the bridge for status", False,
                            lambda w, r, s: _other_client(w, "status", {}, 5)),
    "other_client_inspect": ("another agent reads the screen", False,
                             lambda w, r, s: _other_client(w, "inspect", {"include_static": False}, 2)),
    "other_client_click": ("another agent clicks Options", False,
                           lambda w, r, s: _other_client(w, "act", {"action": "click",
                                                                 "selector": {"text": "Options", "screen": "main"}})),
    "other_client_port_test": ("another agent runs a port test", False,
                               lambda w, r, s: _other_client(w, "port_test", {})),
    "other_client_stop": ("another program stops the bridge", False, lambda w, r, s: _other_client(w, "stop", {})),
    "nothing": ("does nothing (control)", False, lambda w, r, s: None),
}
