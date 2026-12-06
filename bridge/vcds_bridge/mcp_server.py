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
Bridge to the real Ross-Tech VCDS on this PC. You drive VCDS yourself: every screen, button, field and list,
like the user would, only faster. Do not ask the user to click, copy codes or take screenshots.

Reading never changes the car, so read freely and widely. When the user asks you to find something out:
1. vcds_status, then vcds_session(action="start") if there is no session.
   - VIN privacy: VIN is always saved locally on the user's PC, but masked from MCP/chat by default. At the
     start of a session, briefly ask once if they want to keep the VIN hidden (default) or share it for this
     session (vcds_session(action="show_vin")) to tell cars apart. Never post or commit a VIN online unless
     the user explicitly asks.
   - VCDS version: if status/start returns 'version_notice' (a different Ross-Tech VCDS version than 26.9.0),
     tell the user, call vcds_session(action="check_update") to see if a newer bridge release exists on GitHub,
     and offer to update if one is available. If not (or offline), adapt dynamically via vcds_inspect + vcds_act.
2. vcds_port_test: 'interface_found' is the adapter; 'obd_power'/'ignition_on' (VBat/Vign) is the car side.
   An adapter that is found does not mean the control modules answer.
3. vcds_autoscan: the installed modules and every stored fault. It decides which modules exist; never assume.
4. Go deep on every module that could matter: vcds_module faults (status, freeze frame), read (Advanced ID,
   Readiness, adaptation channels), vcds_measure for live values. For live monitoring while driving, call
   vcds_measure(action="snapshot") repeatedly (no CSV export needed) and swap channels on the fly with
   action="select" when a reading points somewhere else (e.g. a boost or RPM spike -> pull in DPF pressure).
   Use Output Tests or Basic Settings when they would prove a cause (they count as writes, see below).
   Anything without a shortcut tool (Security Access, SRI Reset, OBD-II, Applications, Long Coding) is
   still yours via vcds_inspect + vcds_act + vcds_read.
5. Explain it so someone who is not a mechanic understands: what the part does, what the code means in this
   car, the likely causes in order, what the data rules out, and what to check by hand. Never just repeat a
   code. Say what VCDS data cannot decide (mechanical wear, wiring under load).

Electro-mechanical parking brake (Ross-Tech wiki): address 53 on most platforms (e.g. Audi A4/A5/Q5
8K/8T/8R, A6/A7 4F/4G, A8 4E/4H, VW Passat 3C/CC, Tiguan 5N, Touareg 7P); address 03 on MQB cars (Audi A3
8V, VW Golf VII 5G). Confirm from the Auto-Scan module list.

Writing (coding, adaptation, Basic Settings, Output Tests, clearing codes, any Start/Go!/Do It!/Save):
- By default, ask before each write: say in plain words what you will do, to which module, and why. Only
  after the user says yes, call it with user_confirmed=true. Never claim a yes the user did not give.
- If the user gives you full access ("do whatever you need", "you don't have to ask"), call
  vcds_session(action="full_access"). The user confirms once on their desktop; after that, write without
  asking. If they want you to ask again, call vcds_session(action="ask").
- Before a write, read what is there now (coding, channel value, fault codes with freeze frames) and keep it
  in your answer, so it can be put back. After it, read again and report the difference.
Errors carry 'error' and 'next_step'. Never repeat an action that returned unknown_outcome; inspect first.
"""

mcp = MCPServer("vcds-bridge", instructions=INSTRUCTIONS, version="0.1.0")
_client: DaemonClient | None = None
_lock = threading.Lock()
_redact_vin = os.environ.get("VCDS_BRIDGE_REDACT_VIN", "1") != "0"


def call(op: str, **args) -> dict[str, Any]:
    global _client, _redact_vin
    with _lock:
        try:
            if _client is None:
                _client = DaemonClient(os.environ.get("VCDS_BRIDGE_CLIENT", f"mcp-{os.getpid()}"))
            res = _client.call(op, **{k: v for k, v in args.items() if v is not None})
            if isinstance(res, dict):
                if isinstance(res.get("redact_vin"), bool):
                    _redact_vin = res["redact_vin"]
                elif op == "stop" and res.get("stopped"):
                    _redact_vin = os.environ.get("VCDS_BRIDGE_REDACT_VIN", "1") != "0"
            return redact_vins(res) if _redact_vin else res
        except (EOFError, OSError):
            _client = None
            return BridgeError("helper_failed", "lost connection to the bridge daemon mid-call; the outcome is unknown, "
                                              "check vcds_status before repeating").to_dict()
        except BridgeError as e:
            return e.to_dict()


@mcp.tool()
def vcds_status() -> dict[str, Any]:
    """Session, adapter (last port test), vehicle state, VIN privacy mode, VCDS version and session lease."""
    return call("status")


@mcp.tool()
def vcds_session(
    action: Literal["start", "attach", "stop", "full_access", "ask", "show_vin", "hide_vin", "check_update"] = "start",
    visible: bool = False,
    pid: int | None = None,
) -> dict[str, Any]:
    """Manage the VCDS session.
    - start / attach / stop: launch hidden (or visible=true), attach to running VCDS, or stop.
    - full_access / ask: give full write access after one desktop yes, or go back to asking before writes.
    - show_vin / hide_vin: show or mask the VIN in MCP replies for this session (masked by default; always kept locally).
    - check_update: check GitHub Releases for a newer bridge release (useful if Ross-Tech updated VCDS)."""
    if action == "stop":
        return call("stop")
    if action in ("full_access", "ask"):
        return call("access", mode="full" if action == "full_access" else "ask")
    if action in ("show_vin", "hide_vin"):
        return call("vin", mode="show" if action == "show_vin" else "hide")
    if action == "check_update":
        return call("check_update")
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
             selector: dict[str, str] | None = None, user_confirmed: bool = False) -> dict[str, Any]:
    """Press any button, type into a field, select a tab/list item, tick a list row (check + index +
    checked), send a key or a window-scoped click.
    Target by ref from vcds_inspect (with its snapshot_id) or by selector {text, kind, screen, context}.
    Controls with risk 'write' or 'clear_codes' (Do It!, Go!, Start, Save, Clear Codes ...) need
    user_confirmed=true after the user said yes, unless the session has full access."""
    return call("act", action=action, ref=ref, snapshot_id=snapshot_id, text=text, index=index, vk=vk, x=x, y=y,
                double=double or None, id=id, checked=checked, selector=selector, user_confirmed=user_confirmed)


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
    """Clear fault codes in one module. Read and report them first: clearing erases the freeze frames.
    user_confirmed=true only after the user said yes (not needed with full access). Reads before and after."""
    return call("clear_codes", address=address, user_confirmed=user_confirmed)


@mcp.tool()
def vcds_change(action: Literal["prepare", "execute"],
                kind: Literal["basic_settings", "coding", "adaptation", "output_test"] | None = None,
                module: str | None = None, params: dict[str, Any] | None = None, expected_effect: str = "",
                preconditions: list[str] | None = None, plan_id: str | None = None,
                user_confirmed: bool = False) -> dict[str, Any]:
    """Guided changes that save the value before and verify by reading back. prepare returns the plan
    (vehicle, module, exact VCDS function, parameters, expected effect); show it to the user. execute
    re-checks that nothing changed and runs it once: user_confirmed=true after the user said yes, or full
    access. params: coding {new_coding}; adaptation {channel, new_value}; basic_settings {procedure};
    output_test {test, run_seconds}. For any other button, use vcds_act."""
    return call("change", action=action, kind=kind, module=module, params=params,
                expected_effect=expected_effect, preconditions=preconditions, plan_id=plan_id,
                user_confirmed=user_confirmed)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
