"""Local daemon that owns the VCDS session; CLI and MCP processes are clients.

Linux/macOS: AF_UNIX socket in $XDG_RUNTIME_DIR (or a private /tmp folder). Windows: a named pipe.
Both are authenticated with a random key stored 0600 in the state dir.
"""
from __future__ import annotations

import hashlib
import os
import signal
import stat
import sys
import threading
import time
from multiprocessing.connection import Client, Listener
from pathlib import Path

from .paths import IS_WINDOWS, state_dir
from .errors import BridgeError


def _suffix() -> str:
    backend = os.environ.get("VCDS_BRIDGE_BACKEND", "")
    return f"-{backend}" if backend and backend != "wine" else ""


CONNECT_TIMEOUT_S = 5.0  # a pipe or socket that accepts but never answers belongs to some other program


def default_address() -> str:
    # Derive a short, username-free tag from state_dir() so minimal client envs agree on the same endpoint.
    tag = hashlib.sha256(str(state_dir()).encode()).hexdigest()[:10]
    if IS_WINDOWS:
        return rf"\\.\pipe\vcds-bridge-{tag}{_suffix()}"
    # sun_path holds 107 bytes: use a short runtime path, named after the state dir.
    return str(_private_runtime_dir() / f"vcds-bridge-{tag}{_suffix()}.sock")


def addr_path() -> Path:
    return state_dir() / f"daemon{_suffix()}.addr"


def address() -> str:
    """VCDS_BRIDGE_ENDPOINT if set; else the endpoint the running daemon wrote down (it moves there when another
    program already holds the default name); else the default. There is no TCP port, so no port can clash."""
    if env := os.environ.get("VCDS_BRIDGE_ENDPOINT"):
        return env if not IS_WINDOWS or env.startswith("\\\\.\\pipe\\") else rf"\\.\pipe\{env}"
    try:
        written = addr_path().read_text().strip()
        if written:
            return written
    except OSError:
        pass
    return default_address()


def _alternative_address() -> str:
    import secrets
    base = default_address()
    tail = f"-{secrets.token_hex(3)}"
    return base + tail if IS_WINDOWS else base[:-len(".sock")] + tail + ".sock"


def _listen(key: bytes):
    """Listen on the usual endpoint, or on a fresh one if another program holds it; write down which."""
    fixed = os.environ.get("VCDS_BRIDGE_ENDPOINT")
    addr = address() if fixed else default_address()
    try:
        if not IS_WINDOWS and Path(addr).exists():
            Path(addr).unlink()
        listener = Listener(addr, authkey=key)
    except OSError as e:
        if fixed:
            raise BridgeError("bad_request", f"VCDS_BRIDGE_ENDPOINT {addr} is taken by another program: {e}") from None
        addr = _alternative_address()
        listener = Listener(addr, authkey=key)
        addr_path().write_text(addr)
        print(f"default endpoint taken ({e}); using {addr}", file=sys.stderr, flush=True)
        return listener, addr
    try:
        addr_path().unlink()  # the default works again: forget an old alternative
    except OSError:
        pass
    return listener, addr


def _connect(addr: str, key: bytes, timeout: float = CONNECT_TIMEOUT_S):
    """Client() with a time limit: it blocks forever on a pipe whose owner accepts but never answers."""
    from multiprocessing import AuthenticationError
    box: dict = {}

    def run():
        try:
            box["conn"] = Client(addr, authkey=key)
        except BaseException as e:  # noqa: B036 - handed to the caller below
            box["err"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    if "conn" in box:
        return box["conn"]
    err = box.get("err")
    if t.is_alive() or isinstance(err, (AuthenticationError, EOFError)):
        raise ConnectionRefusedError(f"{addr} is not a vcds-bridge daemon")
    raise err if err else ConnectionRefusedError(addr)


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
        import secrets  # only the first run on this machine writes a key
        tmp = d / f".daemon{_suffix()}.key.{os.getpid()}.{secrets.token_hex(4)}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(secrets.token_bytes(32))
            try:
                os.link(tmp, p)
            except FileExistsError:
                pass
            except OSError:
                # Non-NTFS or restricted Windows volumes may not support hard links.
                os.replace(tmp, p)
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
    """Prevent two auto-started daemons from colliding on the same socket or named pipe."""
    lock_path = state_dir() / f"daemon{_suffix()}.lock"
    if IS_WINDOWS:
        import msvcrt
        f = open(lock_path, "a+b")
        try:
            f.seek(0)
            if not f.read(1):
                f.write(b"0")
                f.flush()
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            f.close()
            return False
        return f
    import fcntl
    f = open(lock_path, "a+")
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return False
    return f


DEFAULT_IDLE_EXIT_S = 1800.0  # a daemon with no VCDS session and no client for this long exits
IDLE_CHECK_S = 5.0


def idle_exit_seconds() -> float:
    """VCDS_BRIDGE_DAEMON_IDLE_S; 0 or less keeps an idle daemon forever."""
    raw = os.environ.get("VCDS_BRIDGE_DAEMON_IDLE_S", "")
    try:
        return float(raw) if raw else DEFAULT_IDLE_EXIT_S
    except ValueError:
        return DEFAULT_IDLE_EXIT_S


def pid_path() -> Path:
    return state_dir() / f"daemon{_suffix()}.pid"


def _remove_pid_file() -> None:
    """Called on every exit path: drop the pid file, and the endpoint note so clients go back to the default."""
    try:
        if pid_path().read_text().strip() == str(os.getpid()):
            pid_path().unlink()
            addr_path().unlink(missing_ok=True)
    except OSError:
        pass


def serve() -> None:
    lock = _acquire_daemon_lock()
    if lock is False:
        print("vcds-bridge daemon already running", file=sys.stderr, flush=True)
        return
    pid_path().write_text(str(os.getpid()))
    from .bridge import Bridge  # clients import this module too; only the server needs the bridge
    bridge = Bridge()
    listener, addr = _listen(authkey())
    if not IS_WINDOWS:
        os.chmod(addr, 0o600)
    print(f"vcds-bridge daemon listening on {addr} (backend={bridge.cfg.backend})", file=sys.stderr, flush=True)
    open_conns: dict[str, int] = {}  # client id -> open connections, to end a lease when its last one closes
    conns_lock = threading.Lock()
    live = {"conns": 0, "idle_since": time.monotonic()}

    def stop_session_and_exit(*_):
        """Close VCDS the way a user would (or kill it if a call is stuck), then exit."""
        try:
            acquired = bridge.lock.acquire(timeout=5)
            try:
                if bridge.session:
                    bridge.session.stop(force=not acquired)
            finally:
                if acquired:
                    bridge.lock.release()
        finally:
            _remove_pid_file()
            os._exit(0)

    def client_loop(conn):
        seen: set[str] = set()
        with conns_lock:
            live["conns"] += 1
        try:
            while True:
                req = conn.recv()
                client = req.get("client", "anon")
                if client not in seen:
                    seen.add(client)
                    with conns_lock:
                        open_conns[client] = open_conns.get(client, 0) + 1
                if req.get("op") == "shutdown":
                    if req.get("force"):  # `daemon stop --force`: the user ends the session whoever holds it
                        conn.send({"ok": True, "shutdown": True, "forced": True})
                        listener.close()
                        stop_session_and_exit()
                    res = bridge.handle("stop", {}, client)
                    if not res.get("ok"):
                        if res.get("error") == "session_busy":
                            res["next_step"] = ("Another client holds the VCDS session. Ask the user; "
                                                "`vcds-bridge daemon stop --force` ends it anyway.")
                        conn.send(res)
                        continue
                    try:
                        conn.send({"ok": True, "shutdown": True})
                    finally:
                        listener.close()
                        _remove_pid_file()
                        os._exit(0)
                conn.send(bridge.handle(req.get("op", ""), req.get("args") or {}, client))
        except (EOFError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            conn.close()
            to_release: list[str] = []
            with conns_lock:
                live["conns"] -= 1
                if not live["conns"]:
                    live["idle_since"] = time.monotonic()
                for client in seen:
                    open_conns[client] -= 1
                    if not open_conns[client]:
                        del open_conns[client]
                        to_release.append(client)
            for client in to_release:
                bridge.release_lease(client)

    def idle_watchdog(limit: float):
        # Without this, every agent run that autostarts a daemon and never stops it leaves a process behind.
        while True:
            time.sleep(min(IDLE_CHECK_S, limit))
            with conns_lock:
                idle = not live["conns"] and time.monotonic() - live["idle_since"] >= limit
            if idle and bridge.session is None:
                print(f"idle for {limit:.0f} s with no VCDS session: exiting", file=sys.stderr, flush=True)
                _remove_pid_file()
                os._exit(0)

    limit = idle_exit_seconds()
    if limit > 0:
        threading.Thread(target=idle_watchdog, args=(limit,), daemon=True).start()
    signal.signal(signal.SIGTERM, stop_session_and_exit)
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
            return _connect(address(), authkey())
        except (FileNotFoundError, ConnectionRefusedError, OSError):
            if not autostart:
                raise BridgeError("no_session", "daemon is not running") from None
        import subprocess  # only needed to autostart the daemon
        kw = {"start_new_session": True} if not IS_WINDOWS else \
            {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
        with open(state_dir() / f"daemon{_suffix()}.log", "ab") as log:
            subprocess.Popen([sys.executable, "-m", "vcds_bridge.daemon"], stdout=log, stderr=log,
                             stdin=subprocess.DEVNULL, **kw)
        deadline = time.time() + 20
        step = 0.05
        while time.time() < deadline:
            try:
                return _connect(address(), authkey(), timeout=max(0.5, min(CONNECT_TIMEOUT_S, deadline - time.time())))
            except (FileNotFoundError, ConnectionRefusedError, OSError):
                time.sleep(step)
                step = min(step * 1.5, 0.2)
        logfile = state_dir() / f"daemon{_suffix()}.log"
        tail = logfile.read_text(encoding="utf-8", errors="replace").splitlines()[-8:] if logfile.exists() else []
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
