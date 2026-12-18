"""vcds-bridge: JSON CLI over the shared daemon (or in-process with --direct)."""
from __future__ import annotations

import argparse
import json
import os
import sys

from .errors import BridgeError, daemon_lost


class JsonArgumentParser(argparse.ArgumentParser):
    """A wrong argument is answered in JSON like everything else, so an agent reading stdout can act on it."""

    def error(self, message: str):
        _emit(BridgeError("bad_request", f"{self.prog}: {message}", usage=self.format_usage().strip(),
                          next_step=f"Fix the arguments; `{self.prog} --help` lists them.").to_dict())
        sys.exit(2)


def _flag_alias(s: argparse.ArgumentParser, name: str) -> None:
    """Accept --ref/--address as well as the bare value: agents that know the MCP tools write it that way."""
    s.add_argument(f"--{name}", dest=f"{name}_flag", help=argparse.SUPPRESS)


def build_parser() -> argparse.ArgumentParser:
    p = JsonArgumentParser(prog="vcds-bridge", description="Drive Ross-Tech VCDS and read results as JSON.")
    from .updates import bridge_version
    p.add_argument("--version", action="version", version=f"vcds-bridge {bridge_version()}")
    p.add_argument("--direct", action="store_true", help="run in this process instead of the shared daemon")
    p.add_argument("--client", default=os.environ.get("VCDS_BRIDGE_CLIENT", "cli"), help="client id for the lease")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="session, adapter and vehicle state")
    s = sub.add_parser("start", help="start VCDS (on your screen unless --hidden) or --attach to a running one")
    s.add_argument("--visible", action="store_true", default=None, help="show VCDS so you can watch")
    s.add_argument("--hidden", dest="visible", action="store_false", default=None, help="keep VCDS out of sight")
    s.add_argument("--attach", action="store_true")
    s.add_argument("--pid", type=int)
    s.add_argument("--vcds-exe", help="full path of VCDS.EXE if it is not found by itself (remembered)")
    sub.add_parser("stop", help="close the session (and VCDS if the bridge started it)")
    s = sub.add_parser("access", help="full: write without asking (one yes on the desktop) | ask: confirm each write"
                                      " | read_only: send nothing that changes the car (a yes on the desktop lifts it)")
    s.add_argument("mode", choices=["full", "ask", "read_only"])
    s = sub.add_parser("inspect", help="windows and controls of the current view, with refs and risk")
    s.add_argument("--screen")
    s.add_argument("--no-static", action="store_true")
    s = sub.add_parser("act", help="low-level action on a ref from inspect")
    s.add_argument("action", choices=["click", "set_text", "select", "check", "key", "mouse", "close", "command"])
    s.add_argument("ref", nargs="?")
    _flag_alias(s, "ref")
    s.add_argument("--snapshot-id", type=int)
    s.add_argument("--text")
    s.add_argument("--index", type=int)
    s.add_argument("--vk", type=int)
    s.add_argument("--x", type=int)
    s.add_argument("--y", type=int)
    s.add_argument("--double", action="store_true")
    s.add_argument("--id", type=int)
    s.add_argument("--unchecked", action="store_true", help="with check: untick the row")
    s.add_argument("--selector", help='JSON, e.g. {"text":"Options","kind":"push","screen":"main"}')
    s.add_argument("--user-confirmed", action="store_true", help="you agreed to this write")
    s = sub.add_parser("read", help="page through a list, table or text control")
    s.add_argument("ref", nargs="?")
    _flag_alias(s, "ref")
    s.add_argument("--offset", type=int, default=0)
    s.add_argument("--limit", type=int, default=200)
    s = sub.add_parser("screenshot", help="window-bounded PNG of the active (or given) window")
    s.add_argument("ref", nargs="?")
    _flag_alias(s, "ref")
    sub.add_parser("back", help="return to the main screen without committing anything")
    s = sub.add_parser("show", help="put VCDS on the user's screen (on a module's fault codes with an address)")
    s.add_argument("address", nargs="?")
    _flag_alias(s, "address")
    sub.add_parser("hide", help="run VCDS out of sight again")
    sub.add_parser("port-test", help="Options > Test: adapter vs. car power")
    s = sub.add_parser("autoscan", help="run, save and parse a full Auto-Scan")
    s.add_argument("--chassis")
    s.add_argument("--timeout", type=float, default=900)
    s.add_argument("--gateway-only", action="store_true", help="4-second CAN Gateway Installation List only")
    s = sub.add_parser("module", help="open | close | faults | read (with --function)")
    s.add_argument("action", choices=["open", "close", "faults", "read"])
    s.add_argument("address", nargs="?")
    _flag_alias(s, "address")
    s.add_argument("--no-freeze-frame", action="store_true", help="with faults: omit freeze frames")
    s.add_argument("--function", choices=["advanced_id", "readiness", "supported_codes", "adaptation"])
    s.add_argument("--channel", help="adaptation channel: a listed name or a number")
    s = sub.add_parser("measure", help="channels | select | snapshot | log (AMV) | blocks (Measuring Blocks)")
    s.add_argument("action", choices=["channels", "select", "snapshot", "log", "blocks"])
    s.add_argument("address", nargs="?")
    _flag_alias(s, "address")
    s.add_argument("--search")
    s.add_argument("--channel", action="append", dest="channels", help="loc or name; repeat up to 12 times")
    s.add_argument("--group", action="append", dest="groups", help="measuring block group; repeat up to 3 times")
    s.add_argument("--seconds", type=float, default=10)
    s = sub.add_parser("clear-codes", help="clear fault codes in one module (needs --user-confirmed)")
    s.add_argument("address", nargs="?")
    _flag_alias(s, "address")
    s.add_argument("--user-confirmed", action="store_true")
    s = sub.add_parser("change", help="prepare | execute a guided change (coding, adaptation, ...)")
    s.add_argument("action", choices=["prepare", "execute", "resolve"])
    s.add_argument("--kind")
    s.add_argument("--module")
    s.add_argument("--params", default="{}")
    s.add_argument("--expected-effect", default="")
    s.add_argument("--precondition", action="append", default=[])
    s.add_argument("--plan-id")
    s.add_argument("--user-confirmed", action="store_true")
    s = sub.add_parser("artifact", help="page through a saved export/log")
    s.add_argument("path")
    s.add_argument("--offset", type=int, default=0)
    s.add_argument("--limit", type=int, default=200)
    s = sub.add_parser("events", help="recent actions and errors")
    s.add_argument("--last", type=int, default=50)
    s = sub.add_parser("accessibility", help="compare Win32, MSAA and UIA coverage of a window")
    s.add_argument("ref", nargs="?")
    s = sub.add_parser("vin", help="show | hide VIN in MCP replies for this session")
    s.add_argument("mode", choices=["show", "hide"])
    sub.add_parser("check-update", help="check GitHub Releases for a newer vcds-bridge release")
    sub.add_parser("doctor", help="check VCDS, the helper, the agent app and folders; says what to fix (never touches "
                                  "VCDS or the car)")
    s = sub.add_parser("support-bundle", help="one zip of versions and recent logs, VINs and serials masked, to send "
                                              "to whoever helps you")
    s.add_argument("--out", help="folder for the zip (default: the bridge's state folder)")
    s = sub.add_parser("setup-claude", help="add vcds-bridge to Claude Desktop's MCP servers (asks first, keeps a copy)")
    s.add_argument("--yes", action="store_true", help="do not ask")
    s.add_argument("--app", choices=["desktop", "claude-code", "codex"], default="desktop")
    s = sub.add_parser("cars", help="list the car book (one folder per car with its reports)")
    s.add_argument("--open", action="store_true", help="open the folder in the file manager")
    s.add_argument("--name", help="with --open: the car folder to open")
    s = sub.add_parser("lease", help="status | release the session lease")
    s.add_argument("action", choices=["status", "release"], default="status", nargs="?")
    s = sub.add_parser("daemon", help="run | stop the shared daemon")
    s.add_argument("action", choices=["run", "stop"])
    s.add_argument("--force", action="store_true",
                   help="stop even if another client holds the session, or kill a daemon that does not answer")
    return p


def to_request(a: argparse.Namespace) -> tuple[str, dict]:
    for name in ("ref", "address"):
        flag = getattr(a, f"{name}_flag", None)
        if flag is not None:
            if getattr(a, name, None) not in (None, flag):
                raise BridgeError("bad_request", f"two different {name}s given: {getattr(a, name)} and --{name} {flag}")
            setattr(a, name, flag)
    c = a.cmd
    if c in ("read", "clear-codes") and not getattr(a, "ref" if c == "read" else "address", None):
        raise BridgeError("bad_request", f"{c} needs a {'ref (from inspect)' if c == 'read' else 'module address'}")
    if c == "start":
        return "start", {"visible": a.visible, "attach": a.attach, "pid": a.pid,
                         **({"vcds_exe": a.vcds_exe} if a.vcds_exe else {})}
    if c == "access":
        return "access", {"mode": a.mode}
    if c in ("show", "hide"):
        return "show", {"visible": c == "show", **({"address": a.address} if getattr(a, "address", None) else {})}
    if c == "inspect":
        return "inspect", {"screen": a.screen, "include_static": not a.no_static}
    if c == "act":
        args = {k: getattr(a, k) for k in ("ref", "text", "index", "vk", "x", "y", "id") if getattr(a, k) is not None}
        if a.double:
            args["double"] = True
        if a.action == "check":
            args["checked"] = not a.unchecked
        if a.user_confirmed:
            args["user_confirmed"] = True
        if a.snapshot_id is not None:
            args["snapshot_id"] = a.snapshot_id
        if a.selector:
            sel = _parse_json_arg("--selector", a.selector)
            if not isinstance(sel, dict):
                raise BridgeError("bad_request", "--selector must be a JSON object")
            args["selector"] = sel
        return "act", {"action": a.action, **args}
    if c == "read":
        return "read", {"ref": a.ref, "offset": a.offset, "limit": a.limit}
    if c == "screenshot":
        return "screenshot", {"ref": a.ref}
    if c == "port-test":
        return "port_test", {}
    if c == "autoscan":
        return "autoscan", {"chassis": a.chassis, "timeout": a.timeout, "gateway_only": a.gateway_only}
    if c == "module":
        return "module", {"action": a.action, "address": a.address, "freeze_frame": not a.no_freeze_frame,
                          "function": a.function, "channel": a.channel}
    if c == "measure":
        return "measure", {"action": a.action, "address": a.address, "search": a.search, "seconds": a.seconds,
                           "channels": a.channels, "groups": a.groups}
    if c == "clear-codes":
        return "clear_codes", {"address": a.address, "user_confirmed": a.user_confirmed}
    if c == "change":
        params = _parse_json_arg("--params", a.params)
        if not isinstance(params, dict):
            raise BridgeError("bad_request", "--params must be a JSON object")
        return "change", {"action": a.action, "kind": a.kind, "module": a.module,
                          "params": params,
                          "expected_effect": a.expected_effect, "preconditions": a.precondition,
                          "plan_id": a.plan_id, "user_confirmed": a.user_confirmed}
    if c == "vin":
        return "vin", {"mode": a.mode}
    if c == "check-update":
        return "check_update", {}
    if c == "cars":
        return "cars", {"open_folder": a.open, "name": a.name}
    if c == "lease":
        return "lease", {"action": a.action}
    if c == "artifact":
        return "artifact", {"path": a.path, "offset": a.offset, "limit": a.limit}
    if c == "events":
        return "events", {"last": a.last}
    if c == "accessibility":
        return "accessibility", {"ref": a.ref}
    return c, {}


def _parse_json_arg(flag: str, raw: str):
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise BridgeError("bad_request", f"invalid JSON for {flag}: {e.msg}") from None


DAEMON_STOP_WAIT_S = 20.0  # a graceful VCDS close takes about 1 s; a stuck one is killed after 5 s


def _stop_daemon(daemon, client: str, force: bool) -> dict:
    try:
        cl = daemon.DaemonClient(client, autostart=False)
    except (BridgeError, OSError):
        return _kill_stale_daemon(daemon) if force else \
            {"ok": True, "stopped": False, "message": "daemon was not running"}
    try:
        cl.conn.send({"op": "shutdown", "client": client, "force": force})
        if not cl.conn.poll(DAEMON_STOP_WAIT_S):
            return _kill_stale_daemon(daemon) if force else BridgeError(
                "timeout", "daemon did not answer the stop request",
                next_step="Run `vcds-bridge daemon stop --force`.").to_dict()
        return cl.conn.recv()
    except (EOFError, OSError):
        return {"ok": True, "stopped": True}


def _kill_stale_daemon(daemon) -> dict:
    """Last resort for a daemon that holds its lock but no longer answers."""
    lock = daemon._acquire_daemon_lock()
    if lock is not False:  # nobody holds the lock, so the pid in the file may already belong to another program
        lock.close()
        return {"ok": True, "stopped": False, "message": "daemon was not running"}
    try:
        pid = int(daemon.pid_path().read_text().strip())
    except (OSError, ValueError):
        return {"ok": True, "stopped": False, "message": "daemon was not running"}
    import signal
    try:
        os.kill(pid, signal.SIGTERM)  # Windows: TerminateProcess
    except OSError:
        return {"ok": True, "stopped": False, "message": "daemon was not running", "stale_pid": pid}
    try:
        daemon.pid_path().unlink()
    except OSError:
        pass
    return {"ok": True, "stopped": True, "killed_pid": pid}


def _ask_on_stderr(question: str) -> str:
    sys.stderr.write(question)  # stdout carries only the JSON answer
    sys.stderr.flush()
    return input()


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    if a.cmd in ("doctor", "support-bundle", "setup-claude"):  # for a user on their own: no daemon, no VCDS needed
        from . import support
        from .config import load_config
        if a.cmd == "setup-claude":
            res = support.setup_claude((lambda _q: "y") if a.yes else _ask_on_stderr, a.app)
        else:
            res = support.doctor(load_config()) if a.cmd == "doctor" else support.bundle(load_config(), a.out)
        _emit(res)
        return 0 if res.get("ok", True) else 2
    if a.cmd == "daemon":
        from . import daemon
        if a.action == "run":
            daemon.serve()
            return 0
        reply = _stop_daemon(daemon, a.client, a.force)
        _emit(reply)
        return 0 if reply.get("ok", True) else 2
    try:
        op, args = to_request(a)
        if a.direct:
            from .bridge import Bridge  # in-process only: the daemon path never needs the heavy imports
            res = Bridge().handle(op, args, a.client)
        else:
            from .daemon import DaemonClient
            autostart = op not in ("status", "stop")
            try:
                client = DaemonClient(a.client, autostart=autostart)
            except (BridgeError, OSError) as e:
                if not autostart:
                    res = ({"ok": True, "stopped": True, "daemon_running": False} if op == "stop"
                           else {"ok": True, "session": None, "daemon_running": False})
                else:
                    raise e
            else:
                try:
                    res = client.call(op, **args)
                finally:
                    client.close()
    except BridgeError as e:
        res = e.to_dict()
    except (EOFError, OSError):
        res = daemon_lost().to_dict()
    _emit(res)
    return 0 if res.get("ok", True) else 2


def _emit(res: dict) -> None:
    """Print one JSON reply. A Windows pipe defaults to cp1252, which cannot hold every character VCDS shows
    (Polish letters, arrows): there, escape non-ASCII as \\uXXXX so the JSON always arrives whole and parseable.
    A console (tty) gets readable text; Python writes it through the wide-character console API."""
    if sys.stdout.isatty():
        print(json.dumps(res, indent=2, ensure_ascii=False, default=str))
        return
    utf8 = (sys.stdout.encoding or "").lower().replace("-", "") in ("utf8", "utf8sig")
    print(json.dumps(res, ensure_ascii=not utf8, default=str))


if __name__ == "__main__":
    sys.exit(main())
