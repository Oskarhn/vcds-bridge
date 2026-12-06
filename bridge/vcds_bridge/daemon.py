"""Local daemon that owns the VCDS session; CLI and MCP processes are clients.

Linux/macOS: AF_UNIX socket in $XDG_RUNTIME_DIR (or a private /tmp folder). Windows: a named pipe.
Both are authenticated with a random key stored 0600 in the state dir.
"""
from __future__ import annotations

import hashlib
import os
import platform
import secrets
import signal
import stat
import subprocess
import sys
import threading
import time
from multiprocessing.connection import Client, Listener
from pathlib import Path

from .bridge import Bridge
from .config import state_dir
from .errors import BridgeError


def _suffix() -> str:
    backend = os.environ.get("VCDS_BRIDGE_BACKEND", "")
    return f"-{backend}" if backend and backend != "wine" else ""


def address() -> str:
    if platform.system() == "Windows":
        return rf"\\.\pipe\vcds-bridge-{os.environ.get('USERNAME', 'user')}{_suffix()}"
    # sun_path holds 107 bytes: use a short runtime path, named after the state dir.
    tag = hashlib.sha256(str(state_dir()).encode()).hexdigest()[:10]
    return str(_private_runtime_dir() / f"vcds-bridge-{tag}{_suffix()}.sock")


def _private_runtime_dir() -> Path:
    """XDG_RUNTIME_DIR, else a 0700 per-user folder in /tmp that we verify we own."""
    if os.environ.get("XDG_RUNTIME_DIR"):
        return Path(os.environ["XDG_RUNTIME_DIR"])
    d = Path(f"/tmp/vcds-bridge-{os.getuid()}")
    d.mkdir(mode=0o700, exist_ok=True)
    st = os.lstat(d)  # lstat: a planted symlink must not pass
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise BridgeError("bad_request", f"{d} is not a private directory owned by you")
    return d


def authkey() -> bytes:
    d = state_dir()
    p = d / f"daemon{_suffix()}.key"
    if not p.exists():
        tmp = d / f".daemon{_suffix()}.key.{os.getpid()}.{secrets.token_hex(4)}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(secrets.token_bytes(32))
            try:
                os.link(tmp, p)
            except FileExistsError:
                pass
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
    key = p.read_bytes()
    if len(key) != 32:
        raise BridgeError("bad_request", f"corrupt daemon key at {p} (expected 32 bytes, got {len(key)})")
    return key


def _acquire_daemon_lock():
    """Prevent two auto-started daemons from unlinking each other's socket."""
    if platform.system() == "Windows":
        return None
    import fcntl
    f = open(state_dir() / f"daemon{_suffix()}.lock", "a+")
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return False
    return f


def serve() -> None:
    lock = _acquire_daemon_lock()
    if lock is False:
        print("vcds-bridge daemon already running", file=sys.stderr, flush=True)
        return
    addr = address()
    if platform.system() != "Windows" and Path(addr).exists():
        Path(addr).unlink()
    bridge = Bridge()
    listener = Listener(addr, authkey=authkey())
    if platform.system() != "Windows":
        os.chmod(addr, 0o600)
    print(f"vcds-bridge daemon listening on {addr} (backend={bridge.cfg.backend})", file=sys.stderr, flush=True)
    open_conns: dict[str, int] = {}  # client id -> open connections, to end a lease when its last one closes
    conns_lock = threading.Lock()

    def client_loop(conn):
        seen: set[str] = set()
        try:
            while True:
                req = conn.recv()
                client = req.get("client", "anon")
                if client not in seen:
                    seen.add(client)
                    with conns_lock:
                        open_conns[client] = open_conns.get(client, 0) + 1
                if req.get("op") == "shutdown":
                    res = bridge.handle("stop", {}, req.get("client", "anon"))
                    if not res.get("ok"):
                        conn.send(res)
                        continue
                    try:
                        conn.send({"ok": True, "shutdown": True})
                    finally:
                        listener.close()
                        os._exit(0)
                conn.send(bridge.handle(req.get("op", ""), req.get("args") or {}, req.get("client", "anon")))
        except (EOFError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            conn.close()
            to_release: list[str] = []
            with conns_lock:
                for client in seen:
                    open_conns[client] -= 1
                    if not open_conns[client]:
                        del open_conns[client]
                        to_release.append(client)
            for client in to_release:
                bridge.release_lease(client)

    def on_term(*_):
        try:
            acquired = bridge.lock.acquire(timeout=5)
            try:
                if bridge.session:
                    bridge.session.stop(force=not acquired)
            finally:
                if acquired:
                    bridge.lock.release()
        finally:
            os._exit(0)
    signal.signal(signal.SIGTERM, on_term)
    while True:
        try:
            conn = listener.accept()
        except Exception as e:  # authentication failure etc.: keep serving
            print(f"accept failed: {e}", file=sys.stderr, flush=True)
            continue
        threading.Thread(target=client_loop, args=(conn,), daemon=True).start()


class DaemonClient:
    def __init__(self, client_id: str, autostart: bool = True):
        self.client_id = client_id
        self.conn = self._connect(autostart)

    def _connect(self, autostart: bool):
        try:
            return Client(address(), authkey=authkey())
        except (FileNotFoundError, ConnectionRefusedError, OSError):
            if not autostart:
                raise BridgeError("no_session", "daemon is not running") from None
        kw = {"start_new_session": True} if platform.system() != "Windows" else \
            {"creationflags": 0x00000008 | 0x00000200}  # DETACHED_PROCESS | NEW_PROCESS_GROUP
        with open(state_dir() / f"daemon{_suffix()}.log", "ab") as log:
            subprocess.Popen([sys.executable, "-m", "vcds_bridge.daemon"], stdout=log, stderr=log,
                             stdin=subprocess.DEVNULL, **kw)
        deadline = time.time() + 20
        step = 0.05
        while time.time() < deadline:
            try:
                return Client(address(), authkey=authkey())
            except (FileNotFoundError, ConnectionRefusedError, OSError):
                time.sleep(step)
                step = min(step * 1.5, 0.2)
        logfile = state_dir() / f"daemon{_suffix()}.log"
        tail = logfile.read_text(errors="replace").splitlines()[-8:] if logfile.exists() else []
        raise BridgeError("helper_failed", "daemon did not start", log=str(logfile), log_tail=tail)

    def call(self, op: str, **args) -> dict:
        try:  # the daemon never speaks first, so a readable idle connection means it hung up (EOF)
            stale = self.conn.poll()
        except OSError:
            stale = True
        if stale:
            self.conn.close()
            self.conn = self._connect(autostart=True)
        self.conn.send({"op": op, "args": args, "client": self.client_id})
        return self.conn.recv()

    def close(self) -> None:
        self.conn.close()


if __name__ == "__main__":
    serve()
