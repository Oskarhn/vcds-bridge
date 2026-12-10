"""Notice when the user opens VCDS while the bridge runs it out of sight.

VCDS allows one copy at a time. A second copy started by the user finds the hidden one, exits within half a
second and shows nothing, so to the user VCDS seems broken. A light poll of process ids (no subprocess, about
0.1 ms) catches that short-lived second copy and tells the bridge, which tells the user and the agent.
"""
from __future__ import annotations

import threading
import time
from typing import Callable

POLL_S = 0.25
QUIET_S = 5.0  # one notice per burst of launches (a double-click starts two copies)


class OpenWatcher:
    def __init__(self, own_pid: int, on_open: Callable[[int], None], *, all_pids: Callable[[], set[int]],
                 exe_name: Callable[[int], str], exe: str = "VCDS.EXE", poll_s: float = POLL_S,
                 quiet_s: float = QUIET_S):
        self.own_pid = own_pid
        self.on_open = on_open
        self._all_pids, self._exe_name, self._exe = all_pids, exe_name, exe.lower().replace("/", "\\")
        self.poll_s, self.quiet_s = poll_s, quiet_s
        self._seen = set(all_pids())  # everything already running is not news
        self._last = float("-inf")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def check(self) -> int | None:
        """One poll. Returns the pid of a new VCDS that is not ours, and calls on_open for it (rate-limited)."""
        now_pids = self._all_pids()
        new = now_pids - self._seen
        self._seen = now_pids
        for pid in sorted(new):
            if pid != self.own_pid and self._is_vcds(self._exe_name(pid)):
                now = time.monotonic()
                if now - self._last >= self.quiet_s:
                    self._last = now
                    self.on_open(pid)
                return pid
        return None

    def _is_vcds(self, name: str) -> bool:
        """exe is a file name, or the full path of the user's VCDS. Live 2026-12-08: a full path keeps other
        programs called VCDS.EXE out (the test suite's dummy one set off this notice nine times)."""
        name = name.lower().replace("/", "\\")
        return name == self._exe if "\\" in self._exe else name.rsplit("\\", 1)[-1] == self._exe

    def _run(self) -> None:
        while not self._stop.wait(self.poll_s):
            try:
                self.check()
            except Exception:  # noqa: BLE001 - a watcher must never take the daemon down
                pass

    def start(self) -> OpenWatcher:
        self._thread = threading.Thread(target=self._run, name="vcds-open-watcher", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t and t is not threading.current_thread():
            t.join(timeout=2)
