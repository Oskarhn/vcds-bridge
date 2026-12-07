"""MCP server (stdio). Protocol on stdout, logs on stderr. Same daemon as the CLI."""
from __future__ import annotations

import logging
import os
import sys
import threading
from typing import Any, Literal

from mcp.server import MCPServer

from .daemon import DaemonClient
from .errors import BridgeError
from .parsers import redact_license, redact_vins

logging.basicConfig(stream=sys.stderr, level=logging.INFO)

INSTRUCTIONS = """\
Bridge to Ross-Tech VCDS on this PC. Drive VCDS yourself; never ask the user to click, copy codes or take screenshots.

Reading never changes the car, so read freely:
1. Call vcds_session(action="start") directly (idempotent; returns full status).
   - Screen: VCDS runs out of sight by default, so the user can use the PC as normal; nothing takes focus or sound. If they want to watch, start with visible=true (and false to hide again). They may click in VCDS too: on user_activity, inspect before acting, and pause and ask them if it keeps happening.
   - VIN: saved locally on PC, masked in MCP by default. Ask once at session start if they want VIN hidden (default) or visible for this session (show_vin / hide_vin). Never post/commit a VIN online unless asked.
   - Version: start reports vcds_version and tested_vcds_version. Call check_update once per session; tell the user if a newer bridge or VCDS exists and offer to update (only on their yes). On 'version_notice' with no matching release, adapt via vcds_inspect + vcds_act.
2. vcds_port_test: distinguishes USB adapter (interface_found) from car power (VBat/Vign). Pass on any battery_note before long reads or writes. On vcds_exited, start again.
3. vcds_autoscan: authoritative installed-module list and faults. Never guess module addresses (e.g. EPB is 53 on most platforms, 03 on MQB; confirm from Auto-Scan).
4. Dig into relevant modules: vcds_module (faults/freeze frames/read), vcds_measure (use search= on large UDS channel lists; for live driving, poll snapshot and swap channels via select without reconnecting). Any other screen (Security Access, SRI, OBD-II, Applications, Long Coding): vcds_inspect + vcds_act + vcds_read.
5. Explain findings so someone who is not a mechanic understands: what the part does, likely causes in order, what data rules out, and what needs physical inspection.
   Write replies and reports the Humanizer way (github.com/oskarhn/humanizer): keep every code, number, unit and doubt exact; lead with what matters; plain words, no filler or hype; never invent causes or certainty.

Writes (coding, adaptation, Basic Settings, Output Tests, clearing codes, Do It!/Go!/Start/Save):
- Ask before each write (what, module, why). Only after the user says yes, pass user_confirmed=true. Never claim a yes the user did not give.
- Full access: if the user grants it, call vcds_session(action="full_access") (one desktop yes); call action="ask" whenever they want you to ask again.
- Read before writing (keep prior value to revert) and read back after. Never repeat unknown_outcome; inspect first.
"""

mcp = MCPServer("vcds-bridge", instructions=INSTRUCTIONS, version="0.1.0")
_client: DaemonClient | None = None
_lock = threading.Lock()
_redact_vin = os.environ.get("VCDS_BRIDGE_REDACT_VIN", "1") != "0"
_last_session: str | None = None


def _client_id() -> str:
    return os.environ.get("VCDS_BRIDGE_CLIENT", f"mcp-{os.getpid()}")


def _apply_redaction(op: str, res: Any) -> Any:
    global _redact_vin, _last_session
    if isinstance(res, dict):
        sid = res.get("session")
        if sid and sid != _last_session:
            _last_session = sid
            _redact_vin = os.environ.get("VCDS_BRIDGE_REDACT_VIN", "1") != "0"
        if isinstance(res.get("redact_vin"), bool):
            _redact_vin = res["redact_vin"]
        elif op == "stop" and res.get("stopped"):
            _last_session = None
            _redact_vin = os.environ.get("VCDS_BRIDGE_REDACT_VIN", "1") != "0"
    return redact_vins(res) if _redact_vin else redact_license(res)


def _call_locked(op: str, clean: dict[str, Any]) -> dict[str, Any]:
    global _client
    try:
        if _client is None:
            _client = DaemonClient(_client_id())
        return _apply_redaction(op, _client.call(op, **clean))
    except (EOFError, OSError):
        _client = None
        return BridgeError("helper_failed", "lost connection to the bridge daemon mid-call; the outcome is unknown, "
                                          "check vcds_status before repeating").to_dict()
    except BridgeError as e:
        return e.to_dict()


def call(op: str, **args) -> dict[str, Any]:
    clean = {k: v for k, v in args.items() if v is not None}
    # Allow stop and status to bypass a blocked _lock on an out-of-band connection so emergency stop works from MCP.
    if op in ("stop", "status"):
        if _lock.acquire(blocking=False):
            try:
                return _call_locked(op, clean)
            finally:
                _lock.release()
        try:
            oob = DaemonClient(_client_id(), autostart=False)
            try:
                return _apply_redaction(op, oob.call(op, **clean))
            finally:
                try:
                    oob.conn.close()
                except OSError:
                    pass
        except (EOFError, OSError):
            return BridgeError("helper_failed", "lost connection to the bridge daemon mid-call; the outcome is unknown, "
                                              "check vcds_status before repeating").to_dict()
        except BridgeError as e:
            return e.to_dict()
    with _lock:
        return _call_locked(op, clean)


@mcp.tool()
def vcds_status() -> dict[str, Any]:
    """Session, adapter, vehicle, VIN mode, VCDS version and lease."""
    return call("status")


@mcp.tool()
def vcds_session(
    action: Literal["start", "attach", "stop", "back", "full_access", "ask", "show_vin", "hide_vin",
                    "check_update"] = "start",
    visible: bool | None = None,
    pid: int | None = None,
    vcds_exe: str | None = None,
) -> dict[str, Any]:
    """Session control: start/attach/stop, back (to the main screen, commits nothing), full_access/ask, show_vin/hide_vin,
    or check_update.
    visible: true shows VCDS so the user can watch, false keeps it out of sight; omit for the user's setting.
    vcds_exe: full path of VCDS.EXE when start says it was not found; it is remembered."""
    if action == "stop":
        return call("stop")
    if action == "back":
        return call("back")
    if action in ("full_access", "ask"):
        return call("access", mode="full" if action == "full_access" else "ask")
    if action in ("show_vin", "hide_vin"):
        return call("vin", mode="show" if action == "show_vin" else "hide")
    if action == "check_update":
        return call("check_update")
    return call("start", visible=visible, attach=action == "attach", pid=pid, vcds_exe=vcds_exe)


@mcp.tool()
def vcds_inspect(screen: str | None = None, include_static: bool = True) -> dict[str, Any]:
    """Current VCDS windows and controls (ref, kind, text, enabled, risk) plus snapshot_id for vcds_act."""
    return call("inspect", screen=screen, include_static=include_static)


@mcp.tool()
def vcds_act(action: Literal["click", "set_text", "select", "check", "key", "mouse", "close", "command"],
             ref: str | None = None, snapshot_id: int | None = None, text: str | None = None,
             index: int | None = None, vk: int | None = None, x: int | None = None, y: int | None = None,
             double: bool = False, id: int | None = None, checked: bool | None = None,
             selector: dict[str, str] | None = None, user_confirmed: bool = False) -> dict[str, Any]:
    """Act on any VCDS control by ref+snapshot_id or selector {text,kind,screen,context}. Write controls need user_confirmed=true or full access."""
    return call("act", action=action, ref=ref, snapshot_id=snapshot_id, text=text, index=index, vk=vk, x=x, y=y,
                double=double or None, id=id, checked=checked, selector=selector, user_confirmed=user_confirmed)


@mcp.tool()
def vcds_read(ref: str | None = None, path: str | None = None, offset: int = 0, limit: int = 200) -> dict[str, Any]:
    """Page through a list/table/text control (ref) or saved file (path)."""
    if path:
        return call("artifact", path=path, offset=offset, limit=limit)
    if not ref:
        return BridgeError("bad_request", "provide either ref (from vcds_inspect) or path").to_dict()
    return call("read", ref=ref, offset=offset, limit=limit)


@mcp.tool()
def vcds_screenshot(ref: str | None = None) -> dict[str, Any]:
    """Save a local PNG of a VCDS window for the user; returns path only (use vcds_inspect for text)."""
    r = call("screenshot", ref=ref)
    if r.get("ok"):
        r["note"] = "Saved locally for the user; not sent to you. Use vcds_inspect for the screen's text."
    return r


@mcp.tool()
def vcds_port_test() -> dict[str, Any]:
    """Options > Test: adapter found vs. car power (VBat/Vign, K-line, CAN)."""
    return call("port_test")


@mcp.tool()
def vcds_autoscan(chassis: str | None = None, timeout: float = 900, gateway_only: bool = False) -> dict[str, Any]:
    """Run, save and parse a full Auto-Scan (or set gateway_only=true for a 2-second CAN Gateway module/status check)."""
    return call("autoscan", chassis=chassis, timeout=timeout, gateway_only=gateway_only)


@mcp.tool()
def vcds_module(action: Literal["open", "close", "faults", "read"], address: str | None = None,
                freeze_frame: bool = True,
                function: Literal["advanced_id", "readiness", "supported_codes", "adaptation"] | None = None,
                channel: str | None = None) -> dict[str, Any]:
    """Open/close module (hex address), read faults+freeze frames, or read advanced_id/readiness/supported_codes/adaptation (read-only)."""
    return call("module", action=action, address=address, freeze_frame=freeze_frame, function=function,
                channel=channel)


@mcp.tool()
def vcds_measure(action: Literal["channels", "select", "snapshot", "log", "blocks"], address: str | None = None,
                 search: str | None = None, channels: list[str] | None = None, groups: list[str] | None = None,
                 seconds: float = 10) -> dict[str, Any]:
    """Live values. AMV: channels (pass search= on large UDS lists), select (1-12), snapshot (live), log (CSV). blocks: 1-3 classic groups."""
    return call("measure", action=action, address=address, search=search, channels=channels, groups=groups,
                seconds=seconds)


@mcp.tool()
def vcds_clear_codes(address: str, user_confirmed: bool = False) -> dict[str, Any]:
    """Clear fault codes in one module (reads before/after; needs user_confirmed=true or full access)."""
    return call("clear_codes", address=address, user_confirmed=user_confirmed)


@mcp.tool()
def vcds_change(action: Literal["prepare", "execute"],
                kind: Literal["basic_settings", "coding", "adaptation", "output_test", "security_access"] | None = None,
                module: str | None = None, params: dict[str, Any] | None = None, expected_effect: str = "",
                preconditions: list[str] | None = None, plan_id: str | None = None,
                user_confirmed: bool = False) -> dict[str, Any]:
    """Guided writes with before/after read-back: prepare then execute (user_confirmed=true or full access). params: coding {new_coding}, adaptation {channel,new_value}, basic_settings {procedure}, output_test {test,run_seconds}, security_access {code}."""
    return call("change", action=action, kind=kind, module=module, params=params,
                expected_effect=expected_effect, preconditions=preconditions, plan_id=plan_id,
                user_confirmed=user_confirmed)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
