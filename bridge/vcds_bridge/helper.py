"""JSON-lines client for vcdshelper.exe (runs under Wine, or natively on Windows)."""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading

from .errors import BridgeError

# Operations whose effect is a posted message or a write: never auto-retried.
NON_IDEMPOTENT = {"click", "command", "set_text", "select", "check", "key", "mouse", "close"}


def missing_helper(path: str) -> BridgeError:
    return BridgeError("helper_missing", f"helper not found: {path}", user_action=(
        "Antivirus may have moved vcdshelper.exe to quarantine. Restore it there (it is part of vcds-bridge), "
        "or reinstall the bridge: open PowerShell in the vcds-bridge folder and run: uv tool install --editable ."))


class HelperProcess:
    def __init__(self, argv: list[str], env: dict[str, str], cwd: str | None = None):
        self.argv, self.env, self.cwd = argv, env, cwd
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._start()

    def _start(self) -> None:
        self._lines = queue.Queue()
        kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if hasattr(subprocess, "CREATE_NO_WINDOW") else {}
        try:
            self._proc = subprocess.Popen(
                self.argv, env=self.env, cwd=self.cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", bufsize=1, **kwargs)
        except FileNotFoundError as e:
            if not os.path.exists(self.argv[-1]):  # not Wine itself missing
                raise missing_helper(self.argv[-1]) from e
            raise
        threading.Thread(target=self._pump, args=(self._proc, self._lines), daemon=True).start()
        threading.Thread(target=self._drain_stderr, args=(self._proc,), daemon=True).start()

    @staticmethod
    def _pump(proc: subprocess.Popen, q: queue.Queue) -> None:
        assert proc.stdout
        try:
            for line in proc.stdout:
                q.put(line)
        except (ValueError, OSError):  # kill() closed the pipe under us
            pass
        finally:
            q.put(None)

    @staticmethod
    def _drain_stderr(proc: subprocess.Popen) -> None:
        assert proc.stderr
        try:
            for line in proc.stderr:
                print(f"[helper] {line.rstrip()}", file=sys.stderr)
        except (ValueError, OSError):  # kill() closed the pipe under us
            pass

    @property
    def alive(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    def call(self, op: str, timeout: float = 10.0, **args) -> dict:
        with self._lock:
            if not self.alive:
                raise BridgeError("helper_failed", "helper process is not running")
            msg = json.dumps({"op": op, **args}, ensure_ascii=True)
            proc = self._proc
            if proc is None or proc.stdin is None:  # killed by an emergency stop between the check and here
                raise BridgeError("helper_failed", "helper process is not running")
            try:
                proc.stdin.write(msg + "\n")
                proc.stdin.flush()
            except (OSError, ValueError) as e:
                raise BridgeError("helper_failed", str(e)) from e
            try:
                line = self._lines.get(timeout=timeout)
            except queue.Empty:
                # The helper may be stuck inside a SendMessage; kill it so the
                # next call starts clean. The effect of this op is unknown.
                self.kill()
                code = "unknown_outcome" if op in NON_IDEMPOTENT else "timeout"
                raise BridgeError(code, f"helper op '{op}' timed out after {timeout}s") from None
            if line is None:
                raise BridgeError("helper_failed", "helper exited")
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                raise BridgeError("helper_failed", f"bad helper output: {line[:200]}") from None

    def restart(self) -> None:
        self.kill()
        self._start()

    def kill(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass

    def close(self) -> None:
        # A call stuck in VCDS holds the lock: an emergency stop must not wait for it, so kill the helper then.
        if self.alive and self._lock.acquire(blocking=False):
            self._lock.release()
            try:
                self.call("quit", timeout=3)
            except BridgeError:
                pass
        self.kill()
