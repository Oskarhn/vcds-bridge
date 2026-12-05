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
from .parsers import redact_vins

logging.basicConfig(stream=sys.stderr, level=logging.INFO)

INSTRUCTIONS = """\
Bridge to the real Ross-Tech VCDS on this PC (HEX-V2 adapter). You drive VCDS yourself; do not ask the
user to click, copy codes or take screenshots during read-only diagnosis.

Typical diagnosis:
1. vcds_status, then vcds_session(action="start") if no session.
2. vcds_port_test: 'interface_found' means the adapter is found; 'obd_power'/'ignition_on' (VBat/Vign) tell
   whether the car side is powered. Adapter found does not mean the ECUs answer.
3. vcds_autoscan: saves and parses a full scan (chassis, installed modules, faults). This decides which
   modules exist; never assume.
4. vcds_module(action="faults", address=..) for detail with status and freeze frame; action="read" for
   Advanced ID, Readiness or adaptation channel values; vcds_measure for live values (channels -> select ->
   snapshot/log).
5. Report: per finding the module, code or channel, the value that supports it, and what VCDS data cannot
   decide (mechanical state, wiring under load, etc.). Ask the user for physical checks when needed.

Electro-mechanical parking brake (Ross-Tech wiki): address 53 'Parking Brake' on most platforms
(e.g. Audi A4/A5/Q5 8K/8T/8R, A6/A7 4F/4G, A8 4E/4H, VW Passat 3C/CC, Tiguan 5N, Touareg 7P);
address 03 'ABS Brakes' on MQB cars (Audi A3 8V, Q3 newer, VW Golf VII 5G and other MQB). Confirm from the
Auto-Scan module list before choosing.

Permissions: at the start of the session, before anything that writes, ask the user once:
- Clearing fault codes: may you clear them for the rest of this session when it helps the diagnosis
  (standing permission), or must you ask every time? Either way, read and report the codes first (clearing
  erases the freeze frames) and say which module you clear and why.
- Changes (Basic Settings, Coding, Adaptation, Output Tests, SRI reset): may you prepare and run them when
  needed, or must you ask in chat every time?
Follow the answer for the whole session. It never replaces the desktop dialog: each change goes through
vcds_change prepare -> show the plan -> execute, and the user approves each change locally.
Errors carry 'error' and 'next_step'. Never repeat an action that returned unknown_outcome; inspect first.
"""

mcp = MCPServer("vcds-bridge", instructions=INSTRUCTIONS, version="0.1.0")
_client: DaemonClient | None = None
_lock = threading.Lock()


def call(op: str, **args) -> dict[str, Any]:
    global _client
    with _lock:
        try:
            if _client is None:
                _client = DaemonClient(os.environ.get("VCDS_BRIDGE_CLIENT", f"mcp-{os.getpid()}"))
            # Agent output leaves this PC: no VIN in it (the local CLI shows everything).
            return redact_vins(_client.call(op, **{k: v for k, v in args.items() if v is not None}))
        except (EOFError, OSError):
            _client = None
            return BridgeError("helper_failed", "lost connection to the bridge daemon mid-call; the outcome is unknown, "
                                              "check vcds_status before repeating").to_dict()
        except BridgeError as e:
            return e.to_dict()


@mcp.tool()
def vcds_status() -> dict[str, Any]:
    """Session, adapter (last port test) and vehicle state, plus who holds the session lease."""
    return call("status")


@mcp.tool()
def vcds_session(action: Literal["start", "attach", "stop"] = "start", visible: bool = False,
                 pid: int | None = None) -> dict[str, Any]:
    """Start VCDS (hidden private display by default; visible=true shows it on the user's desktop),
    attach to an already running VCDS, or stop the session."""
    if action == "stop":
        return call("stop")
    return call("start", visible=visible, attach=action == "attach", pid=pid)


@mcp.tool()
def vcds_inspect(screen: str | None = None, include_static: bool = True) -> dict[str, Any]:
    """All VCDS windows and controls on the current view: ref, kind, text, enabled, checked, context and
    'risk' (read/navigate/staging/clear_codes/write). Windows disabled under the active one are listed
    without controls; pass screen=<id> to see one. Returns snapshot_id for vcds_act."""
    return call("inspect", screen=screen, include_static=include_static)


@mcp.tool()
def vcds_act(action: Literal["click", "set_text", "select", "check", "key", "mouse", "close", "command"],
             ref: str | None = None, snapshot_id: int | None = None, text: str | None = None,
             index: int | None = None, vk: int | None = None, x: int | None = None, y: int | None = None,
             double: bool = False, id: int | None = None, checked: bool | None = None,
             selector: dict[str, str] | None = None) -> dict[str, Any]:
    """Press any button, type into a field, select a tab/list item, tick a list row (check + index +
    checked), send a key or a window-scoped click.
    Target by ref from vcds_inspect (with its snapshot_id) or by selector {text, kind, screen, context}.
    Controls with risk 'write' or 'clear_codes' are refused here (approval_required)."""
    return call("act", action=action, ref=ref, snapshot_id=snapshot_id, text=text, index=index, vk=vk, x=x, y=y,
                double=double or None, id=id, checked=checked, selector=selector)


@mcp.tool()
def vcds_read(ref: str | None = None, path: str | None = None, offset: int = 0, limit: int = 200) -> dict[str, Any]:
    """Page through a list/table/text control (ref) or a saved export/log file (path). Reports total,
    returned rows, complete and next_offset."""
    if path:
        return call("artifact", path=path, offset=offset, limit=limit)
    if not ref:
        return BridgeError("bad_request", "provide either ref (from vcds_inspect) or path").to_dict()
    return call("read", ref=ref, offset=offset, limit=limit)


@mcp.tool()
def vcds_screenshot(ref: str | None = None) -> dict[str, Any]:
    """Save a PNG of one VCDS window (the active one by default) for the user to look at locally.
    Returns the file path only: pictures can show the VIN and other identifiers that text results
    redact. Read the screen with vcds_inspect, vcds_read and vcds_measure."""
    r = call("screenshot", ref=ref)
    if r.get("ok"):
        r["note"] = "Saved locally for the user; not sent to you. Use vcds_inspect for the screen's text."
    return r


@mcp.tool()
def vcds_port_test() -> dict[str, Any]:
    """Options > Test. Distinguishes adapter found (USB) from car power (VBat/Vign, K-line, CAN)."""
    return call("port_test")


@mcp.tool()
def vcds_autoscan(chassis: str | None = None, timeout: float = 900) -> dict[str, Any]:
    """Run a full Auto-Scan, save it, verify the export belongs to this run, and parse it: chassis,
    modules with status, faults per module. Raw file path included."""
    return call("autoscan", chassis=chassis, timeout=timeout)


@mcp.tool()
def vcds_module(action: Literal["open", "close", "faults", "read"], address: str | None = None,
                freeze_frame: bool = True,
                function: Literal["advanced_id", "readiness", "supported_codes", "adaptation"] | None = None,
                channel: str | None = None) -> dict[str, Any]:
    """Open a control module by hex address (e.g. '53'), read its fault codes with status and freeze frame,
    read one read-only function (action='read' + function), or close it. function='adaptation' lists the
    documented adaptation channels, or with channel (a listed name or a number) reads that channel's stored
    value, unit and allowed min/max; it never tests or saves. no_communication means the module did not
    answer; unsupported means VCDS says the function is not available on it."""
    return call("module", action=action, address=address, freeze_frame=freeze_frame, function=function,
                channel=channel)


@mcp.tool()
def vcds_measure(action: Literal["channels", "select", "snapshot", "log", "blocks"], address: str | None = None,
                 search: str | None = None, channels: list[str] | None = None, groups: list[str] | None = None,
                 seconds: float = 10) -> dict[str, Any]:
    """Live values. Advanced Measuring Values: channels lists every channel (loc, name, checked; with
    count/duplicate proof); select shows 1-12 of them (by loc or name); snapshot reads what is shown; log
    records them for N seconds via VCDS's CSV log. With address, every action opens that module's AMV
    first if it is not open (an open one is reused). blocks: classic Measuring Blocks, 1-3 groups (e.g.
    ["001","003"]), each field with its label and value."""
    return call("measure", action=action, address=address, search=search, channels=channels, groups=groups,
                seconds=seconds)


@mcp.tool()
def vcds_clear_codes(address: str, user_confirmed: bool = False) -> dict[str, Any]:
    """Clear fault codes in one module. user_confirmed=true only after the user agreed in chat to this clear,
    or gave standing permission for the session. Reads codes before and after."""
    return call("clear_codes", address=address, user_confirmed=user_confirmed)


@mcp.tool()
def vcds_change(action: Literal["prepare", "execute"],
                kind: Literal["basic_settings", "coding", "adaptation", "output_test", "raw_click"] | None = None,
                module: str | None = None, params: dict[str, Any] | None = None, expected_effect: str = "",
                preconditions: list[str] | None = None, plan_id: str | None = None) -> dict[str, Any]:
    """Operations that can change the car. prepare returns a plan (vehicle session, module, exact VCDS
    function, parameters, expected effect, preconditions); show it to the user. execute re-checks that
    nothing changed, asks the user in a local desktop dialog, runs it once, and verifies by reading back.
    params: coding {new_coding}; adaptation {channel, new_value}; basic_settings {procedure};
    output_test {test, run_seconds}; raw_click {ref, text}."""
    return call("change", action=action, kind=kind, module=module, params=params,
                expected_effect=expected_effect, preconditions=preconditions, plan_id=plan_id)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
