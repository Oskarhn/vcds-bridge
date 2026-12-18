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


MAX_CONNECTIONS = 32  # agents, CLIs and scripts at once; far above real use, low enough that a loop cannot exhaust it
AUTH_TIMEOUT_S = 5.0


def _alternative_address() -> str:
    import secrets
    base = default_address()
    tail = f"-{secrets.token_hex(3)}"
    return base + tail if IS_WINDOWS else base[:-len(".sock")] + tail + ".sock"


def _remove_stale_socket(addr: str) -> None:
    """Remove a socket file left by a daemon that died. Anything else at that path (a live socket, a regular file,
    a link) is not ours to delete: OSError, and the caller listens somewhere else."""
    import socket
    if not stat.S_ISSOCK(os.lstat(addr).st_mode):
        raise OSError(f"{addr} exists and is not a socket")
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(1)
    try:
        probe.connect(addr)
    except (ConnectionRefusedError, FileNotFoundError):
        Path(addr).unlink(missing_ok=True)  # nobody listens: left by a daemon that died
        return
    except OSError:
        pass  # timed out or similar: someone may be there
    finally:
        probe.close()
    raise OSError(f"{addr} is in use by another program")


def _listen():
    """Listen on the usual endpoint, or on a fresh one if another program holds it; write down which.
    No authkey here: Listener would run the key handshake inside accept(), so one program that connects and
    stays silent would block every client. Each client thread checks the key instead (_authenticate)."""
    fixed = os.environ.get("VCDS_BRIDGE_ENDPOINT")
    addr = address() if fixed else default_address()
    try:
        from multiprocessing.connection import Listener  # the server only; clients use the lighter wire module
        if not IS_WINDOWS and os.path.lexists(addr):
            _remove_stale_socket(addr)
        listener = Listener(addr)
    except OSError as e:
        if fixed:
            raise BridgeError("bad_request", f"VCDS_BRIDGE_ENDPOINT {addr} is taken by another program: {e}") from None
        addr = _alternative_address()
        listener = Listener(addr)
        addr_path().write_text(addr)
        print(f"default endpoint taken ({e}); using {addr}", file=sys.stderr, flush=True)
        return listener, addr
    try:
        addr_path().unlink()  # the default works again: forget an old alternative
    except OSError:
        pass
    return listener, addr


def _connect(addr: str, key: bytes, timeout: float = CONNECT_TIMEOUT_S):
    """Connect and check keys both ways, with a time limit: a pipe whose owner accepts but never answers would
    otherwise block forever."""
    from . import wire
    box: dict = {}

    def run():
        conn = None
        try:
            conn = wire.connect(addr)
            wire.client_handshake(conn, key)
            box["conn"] = conn
        except BaseException as e:  # noqa: B036 - handed to the caller below
            if conn is not None:
                conn.close()
            box["err"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    if "conn" in box:
        return box["conn"]
    err = box.get("err")
    if t.is_alive() or isinstance(err, (wire.AuthError, EOFError)):
        raise ConnectionRefusedError(f"{addr} is not a vcds-bridge daemon")
    raise err if err else ConnectionRefusedError(addr)


def _private_runtime_dir() -> Path:
    """/run/user/<uid> when it is ours and private, else a 0700 per-user folder in /tmp that we verify we own.
    Never XDG_RUNTIME_DIR itself: MCP clients start the server with a stripped environment, and both ends must
    reach the same socket (Linux: the CLI found /run/user/1000, the MCP server /tmp/vcds-bridge-1000)."""
    run = Path(f"/run/user/{os.getuid()}")
    try:
        st = os.lstat(run)
        if stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077:
            return run
    except OSError:
        pass
    d = Path(f"/tmp/vcds-bridge-{os.getuid()}")
    d.mkdir(mode=0o700, exist_ok=True)
    st = os.lstat(d)  # lstat: a planted symlink must not pass
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise BridgeError("bad_request", f"{d} is not a private directory owned by you")
    return d


def _authenticate(conn, key: bytes) -> bool:
    """A two-way key check, run in the client's own thread (see wire.py). A program that connects and then says
    nothing is dropped after AUTH_TIMEOUT_S, so it does not hold a connection slot for ever."""
    from . import wire
    try:
        wire.server_handshake(conn, key, timeout=AUTH_TIMEOUT_S)
    except (wire.AuthError, EOFError, OSError):
        return False
    return True


def key_path() -> Path:
    return state_dir() / f"daemon{_suffix()}.key"


def _daemon_lock_held() -> bool:
    lock = _acquire_daemon_lock()
    if lock is False:
        return True
    lock.close()
    return False


def authkey() -> bytes:
    d = state_dir()
    p = key_path()
    if not p.exists() or p.stat().st_size != 32:
        # Deleted or damaged while a daemon runs (a user tidying up): it writes its key back within seconds.
        # A new key now would lock this client out and start a second daemon that cannot get the pipe.
        deadline = time.monotonic() + KEEP_FILES_S * 2.5
        while time.monotonic() < deadline and not (p.exists() and p.stat().st_size == 32) and _daemon_lock_held():
            time.sleep(0.1)
        if p.exists() and p.stat().st_size != 32 and not _daemon_lock_held():
            p.unlink()  # damaged and nobody uses it: make a fresh one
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
        raise BridgeError("bad_request", f"corrupt daemon key at {p} (expected 32 bytes, got {len(key)})",
                          next_step="Run `vcds-bridge daemon stop --force`, then try again; a new key is made.")
    return key


KEEP_FILES_S = 2.0
LOG_MAX_BYTES = 1_000_000


def _keep_files(key: bytes, addr: str, alternative: bool) -> None:
    """Put back the key, pid and endpoint files if someone deletes or changes them while the daemon runs."""
    wanted = [(key_path(), key), (pid_path(), str(os.getpid()).encode())]
    if alternative:
        wanted.append((addr_path(), addr.encode()))
    for path, data in wanted:
        try:
            if path.exists() and path.read_bytes() == data:
                continue
            tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
            tmp.write_bytes(data)
            if not IS_WINDOWS:
                os.chmod(tmp, 0o600)
            os.replace(tmp, path)
            print(f"{path.name} was missing or changed; restored it", file=sys.stderr, flush=True)
        except OSError:
            pass


def _rotate_log(path: Path) -> None:
    """Keep one older log; without this daemon.log grew past 1 MB on a PC used for a few days."""
    try:
        if path.stat().st_size > LOG_MAX_BYTES:
            os.replace(path, path.with_name(path.name + ".1"))
    except OSError:
        pass  # missing, or still open in a daemon that is running: try again next time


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
    key = authkey()
    old = None if IS_WINDOWS else os.umask(0o077)  # owner-only from the moment the socket exists (WSL test race)
    try:
        listener, addr = _listen()
    finally:
        if old is not None:
            os.umask(old)
    alternative = addr != default_address() and not os.environ.get("VCDS_BRIDGE_ENDPOINT")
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
        if not _authenticate(conn, key):  # not a vcds-bridge client: hang up, the others are not held up
            conn.close()
            return
        seen: set[str] = set()
        with conns_lock:
            live["conns"] += 1
        try:
            from . import wire
            def send(obj) -> None:  # JSON both ways, never pickle
                try:
                    data = wire.encode(obj)
                except (TypeError, ValueError, RecursionError) as e:
                    data = wire.encode({"ok": False, "error": "internal_error",
                                        "message": f"reply could not be encoded: {type(e).__name__}"})
                conn.send_bytes(data)
            while True:
                try:
                    data = conn.recv_bytes(wire.MAX_REQUEST)
                except (EOFError, ConnectionResetError, BrokenPipeError):
                    raise
                except OSError:  # longer than MAX_REQUEST: the stream cannot be trusted after it, so hang up
                    return
                try:
                    req = wire.decode_request(data)
                except (ValueError, UnicodeDecodeError, RecursionError) as e:
                    send({"ok": False, "error": "bad_request", "message": f"not a bridge request: {str(e)[:200]}"})
                    continue
                client = req.get("client", "anon")
                if client not in seen:
                    seen.add(client)
                    with conns_lock:
                        open_conns[client] = open_conns.get(client, 0) + 1
                if req.get("op") == "shutdown":
                    if req.get("force"):  # `daemon stop --force`: the user ends the session whoever holds it
                        send({"ok": True, "shutdown": True, "forced": True})
                        listener.close()
                        stop_session_and_exit()
                    res = bridge.handle("stop", {}, client)
                    if not res.get("ok"):
                        if res.get("error") == "session_busy":
                            res["next_step"] = ("Another client holds the VCDS session. Ask the user; "
                                                "`vcds-bridge daemon stop --force` ends it anyway.")
                        send(res)
                        continue
                    try:
                        send({"ok": True, "shutdown": True})
                    finally:
                        listener.close()
                        _remove_pid_file()
                        os._exit(0)
                send(bridge.handle(req.get("op", ""), req.get("args") or {}, client))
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
            with conns_lock:  # decide and leave under the lock: a client that connects now is counted or not at all
                idle = not live["conns"] and time.monotonic() - live["idle_since"] >= limit
                if idle and bridge.session is None:
                    print(f"idle for {limit:.0f} s with no VCDS session: exiting", file=sys.stderr, flush=True)
                    _remove_pid_file()
                    os._exit(0)

    def keeper():
        while True:
            time.sleep(KEEP_FILES_S)
            _keep_files(key, addr, alternative)

    threading.Thread(target=keeper, daemon=True).start()
    limit = idle_exit_seconds()
    if limit > 0:
        threading.Thread(target=idle_watchdog, args=(limit,), daemon=True).start()
    signal.signal(signal.SIGTERM, stop_session_and_exit)
    slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
    while True:
        try:
            conn = listener.accept()
        except Exception as e:  # authentication failure etc.: keep serving
            print(f"accept failed: {e}", file=sys.stderr, flush=True)
            continue
        if not slots.acquire(blocking=False):  # every slot taken: a runaway local program cannot starve the rest
            print("too many connections; refusing one", file=sys.stderr, flush=True)
            conn.close()
            continue

        def run(c=conn):
            try:
                client_loop(c)
            finally:
                slots.release()
        threading.Thread(target=run, daemon=True).start()


class DaemonClient:
    def __init__(self, client_id: str, autostart: bool = True):
        self.client_id = client_id
        self._autostart = autostart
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
        logfile = state_dir() / f"daemon{_suffix()}.log"
        _rotate_log(logfile)
        start_at = logfile.stat().st_size if logfile.exists() else 0
        with open(logfile, "ab") as log:
            proc = subprocess.Popen([sys.executable, "-m", "vcds_bridge.daemon"], stdout=log, stderr=log,
                                    stdin=subprocess.DEVNULL, **kw)
        if not IS_WINDOWS:  # collect its exit status when it ends, so a long-lived MCP server keeps no zombie
            threading.Thread(target=proc.wait, name="reap-daemon", daemon=True).start()
        deadline = time.time() + 20
        step = 0.05
        while time.time() < deadline:
            try:
                return _connect(address(), authkey(), timeout=max(0.5, min(CONNECT_TIMEOUT_S, deadline - time.time())))
            except (FileNotFoundError, ConnectionRefusedError, OSError):
                if proc.poll() is not None:  # it died: no point in waiting out the 20 seconds
                    try:
                        return _connect(address(), authkey(), timeout=1)  # another client's daemon won the race
                    except (FileNotFoundError, ConnectionRefusedError, OSError):
                        break
                time.sleep(step)
                step = min(step * 1.5, 0.2)
        tail = []
        if logfile.exists():
            with open(logfile, "rb") as f:
                f.seek(start_at)
                tail = f.read().decode("utf-8", "replace").splitlines()[-8:]
        raise BridgeError("daemon_failed", "the bridge's background process did not start", log=str(logfile),
                          log_tail=tail, exit_code=proc.poll())

    def call(self, op: str, **args) -> dict:
        try:  # the daemon never speaks first, so a readable idle connection means it hung up (EOF)
            stale = self.conn.poll()
        except OSError:
            stale = True
        if stale:
            self.conn.close()
            self.conn = self._connect(self._autostart)  # status/stop must not start a daemon that just left
        self.conn.send({"op": op, "args": args, "client": self.client_id})
        return self.conn.recv()

    def close(self) -> None:
        self.conn.close()


if __name__ == "__main__":
    serve()
