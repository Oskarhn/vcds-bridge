"""Local daemon that owns the VCDS session; CLI and MCP processes are clients.

Linux/macOS: AF_UNIX socket in the state dir. Windows: a named pipe.
Both are authenticated with a random key stored 0600 in the state dir.
"""
from __future__ import annotations

import os
import platform
import secrets
import signal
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
    # sun_path is limited to 107 bytes, so keep the socket on a short path
    # (/run/user/<uid>) and name it after the state dir it belongs to.
    import hashlib
    tag = hashlib.sha256(str(state_dir()).encode()).hexdigest()[:10]
    return str(_private_runtime_dir() / f"vcds-bridge-{tag}{_suffix()}.sock")


def _private_runtime_dir() -> Path:
    """XDG_RUNTIME_DIR, else a 0700 per-user folder in /tmp that we verify we own."""
    if os.environ.get("XDG_RUNTIME_DIR"):
        return Path(os.environ["XDG_RUNTIME_DIR"])
    d = Path(f"/tmp/vcds-bridge-{os.getuid()}")
    try:
        d.mkdir(mode=0o700)
    except FileExistsError:
        pass
    st = os.lstat(d)
    import stat as _stat
    if not _stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise BridgeError("bad_request", f"{d} is not a private directory owned by you")
    return d


def authkey() -> bytes:
    p = state_dir() / f"daemon{_suffix()}.key"
    if not p.exists():
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(secrets.token_bytes(32))
    return p.read_bytes()


def serve() -> None:
    addr = address()
    if platform.system() != "Windows" and Path(addr).exists():
        Path(addr).unlink()
    bridge = Bridge()
    listener = Listener(addr, authkey=authkey())
    if platform.system() != "Windows":
        os.chmod(addr, 0o600)
    stop = threading.Event()
    print(f"vcds-bridge daemon listening on {addr} (backend={bridge.cfg.backend})", file=sys.stderr, flush=True)

    def client_loop(conn):
        try:
            while True:
                req = conn.recv()
                if req.get("op") == "shutdown":
                    # Exit even if the requester already hung up.
                    try:
                        bridge.handle("stop", {}, req.get("client", "anon"))
                        conn.send({"ok": True, "shutdown": True})
                    finally:
                        listener.close()
                        os._exit(0)
                conn.send(bridge.handle(req.get("op", ""), req.get("args") or {}, req.get("client", "anon")))
        except (EOFError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            conn.close()

    def on_term(*_):
        try:
            bridge.handle("stop", {}, "daemon")
        finally:
            os._exit(0)
    signal.signal(signal.SIGTERM, on_term)
    while not stop.is_set():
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
                raise BridgeError("no_session", "daemon is not running")
        log = open(state_dir() / f"daemon{_suffix()}.log", "ab")
        kw = {"start_new_session": True} if platform.system() != "Windows" else \
            {"creationflags": 0x00000008 | 0x00000200}  # DETACHED_PROCESS | NEW_PROCESS_GROUP
        subprocess.Popen([sys.executable, "-m", "vcds_bridge.daemon"], stdout=log, stderr=log,
                         stdin=subprocess.DEVNULL, **kw)
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                return Client(address(), authkey=authkey())
            except (FileNotFoundError, ConnectionRefusedError, OSError):
                time.sleep(0.2)
        logfile = state_dir() / f"daemon{_suffix()}.log"
        tail = logfile.read_text(errors="replace").splitlines()[-8:] if logfile.exists() else []
        raise BridgeError("helper_failed", "daemon did not start", log=str(logfile), log_tail=tail)

    def call(self, op: str, **args) -> dict:
        self.conn.send({"op": op, "args": args, "client": self.client_id})
        return self.conn.recv()

    def close(self) -> None:
        self.conn.close()


if __name__ == "__main__":
    serve()
