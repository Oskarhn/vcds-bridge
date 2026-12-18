"""MCP server (stdio). Protocol on stdout, logs on stderr. Same daemon as the CLI."""
from __future__ import annotations

import functools
import json
import logging
import os
import sys
import threading
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent
from pydantic import BeforeValidator

from .daemon import DaemonClient
from .errors import BridgeError, daemon_lost
from .parsers import redact_license, redact_vins

logging.basicConfig(stream=sys.stderr, level=logging.INFO)
os.environ.setdefault("PYDANTIC_ERRORS_INCLUDE_URL", "0")  # an argument error is read by the model: no web link

INSTRUCTIONS = """\
Bridge to Ross-Tech VCDS on this PC. Drive VCDS yourself; never ask the user to click, copy codes or take screenshots.

Reading never changes the car, so read freely:
1. Call vcds_session(action="start") directly (idempotent; returns full status).
   - Screen: VCDS is on the user's screen by default, so they can follow every click and scan (it opens behind their window and never moves their mouse). Their choice holds for the session: "hide" runs it out of sight, "show" brings it back. They may click in VCDS too: on user_activity, inspect before acting, and pause and ask them if it keeps happening.
   - VIN: saved locally on PC, masked in MCP by default. Ask once at session start if they want VIN hidden (default) or visible for this session (show_vin / hide_vin). Never post/commit a VIN online unless asked.
   - Version: start reports vcds_version and tested_vcds_version. Call check_update once per session; tell the user if a newer bridge or VCDS exists and offer to update (only on their yes). On 'version_notice' with no matching release, adapt via vcds_inspect + vcds_act.
2. vcds_autoscan (no port test needed first; it answers no_adapter or no_vehicle itself): authoritative installed-module list and faults. Never guess module addresses (e.g. EPB is 53 on most platforms, 03 on MQB; confirm from Auto-Scan).
3. vcds_port_test only when the link is in doubt or before long writes: adapter (interface_found) vs car power (VBat/Vign); pass on any battery_note. On vcds_exited, start again.
4. Dig into relevant modules: vcds_module (faults/freeze frames/read), vcds_measure (use search= on large UDS channel lists; for live driving, poll snapshot and swap channels via select without reconnecting). Any other screen (Security Access, SRI, OBD-II, Applications, Long Coding): vcds_inspect + vcds_act + vcds_read.
5. Explain findings so someone who is not a mechanic understands: what the part does, likely causes in order, what data rules out, and what needs physical inspection.
   Write replies and reports the Humanizer way (github.com/oskarhn/humanizer): keep every code, number, unit and doubt exact; lead with what matters; plain words, no filler or hype; never invent causes or certainty.

Showing results (you steer this; the user should not need VCDS's screens):
- Default: answer in chat, in the user's language, built on the result's `overview`: the verdict first, then each fault with its exact code, what the part does, what VCDS's status words mean, and what to do. Mention `report_file` once: the full report, tidy, to open in a browser or print. It is filed in `car_folder` (one folder per car, named by model; index.html lists everything done to it): tell the user once where it is; vcds_session(action="cars", address=<folder name>) opens it for them. Its paths show the VIN masked: read a filed page with vcds_read(path=report_id). `since_last` / the overview's last line say which codes are new or gone since the last read of this car.
- To let them see a module's fault codes in VCDS itself: vcds_session(action="show", address=<module>).
- Errors: say in one plain sentence what happened and what the user must do (user_action), if anything. Never only the error code.

Writes (coding, adaptation, Basic Settings, Output Tests, clearing codes, Do It!/Go!/Start/Save):
- Ask before each write (what, module, why). Only after the user says yes, pass user_confirmed=true. Never claim a yes the user did not give. It is their car: if they want something you think is risky (a change while driving, the VIN shown), name the risk once in one sentence, then do it on their yes.
- Full access: if the user grants it, call vcds_session(action="full_access") (one desktop yes); call action="ask" whenever they want you to ask again.
- Read before writing (keep prior value to revert) and read back after. Never repeat unknown_outcome; inspect first. A change's outcome is verified (read back equal) or unverified (read it yourself before saying it worked).
"""

mcp = MCPServer("vcds-bridge", instructions=INSTRUCTIONS, version="0.2.0")
_client: DaemonClient | None = None
_lock = threading.Lock()
_redact_vin = os.environ.get("VCDS_BRIDGE_REDACT_VIN", "1") != "0"
_last_session: str | None = None


# Small local models get the shape slightly wrong ("Start", address 17, channels "rpm"). Take what is meant
# when it can only mean one thing; the schema the model sees stays the same. Consent is never loosened here.
def _word(v: Any) -> Any:
    return "_".join(v.strip().lower().replace("-", " ").split()) if isinstance(v, str) else v


def _text(v: Any) -> Any:
    return str(v) if isinstance(v, int) and not isinstance(v, bool) else v  # not floats: 1.50 would become 1.5


def _listed(v: Any) -> Any:
    return [str(x) for x in v] if isinstance(v, list) else [_text(v)] if isinstance(v, (str, int)) else v


def _snapshot(v: Any) -> Any:
    return None if isinstance(v, str) and v.strip().lower() in ("", "latest", "current", "none", "null") else v


def _selector(v: Any) -> Any:
    return {"text": v} if isinstance(v, str) else v


Text = Annotated[str, BeforeValidator(_text)]
Texts = Annotated[list[str], BeforeValidator(_listed)]
Snapshot = Annotated[int | None, BeforeValidator(_snapshot)]
Selector = Annotated[dict[str, str | int | bool], BeforeValidator(_selector)]  # id is a number, include_hidden a bool
SessionAction = Annotated[Literal["start", "attach", "stop", "back", "show", "hide", "full_access", "ask", "read_only", "show_vin",
                                  "hide_vin", "check_update", "cars"], BeforeValidator(_word)]
ActAction = Annotated[Literal["click", "set_text", "select", "check", "key", "mouse", "close", "command"],
                      BeforeValidator(_word)]
ModuleAction = Annotated[Literal["open", "close", "faults", "read"], BeforeValidator(_word)]
ModuleFunction = Annotated[Literal["advanced_id", "readiness", "supported_codes", "adaptation"],
                           BeforeValidator(_word)]
MeasureAction = Annotated[Literal["channels", "select", "snapshot", "log", "blocks"], BeforeValidator(_word)]
ChangeAction = Annotated[Literal["prepare", "execute", "resolve"], BeforeValidator(_word)]
ChangeKind = Annotated[Literal["basic_settings", "coding", "adaptation", "output_test", "security_access"],
                       BeforeValidator(_word)]


def tool(fn):
    """Register fn as a tool whose text copy is compact JSON. The SDK's default indents it, which costs a third more
    tokens on every answer; clients that show the model only the text (common with small local models) pay that.
    fn itself stays a plain function that returns the dict."""
    @functools.wraps(fn)
    def run(*args, **kwargs):
        res = fn(*args, **kwargs)
        text = json.dumps(res, ensure_ascii=False, separators=(",", ":"), default=str)
        return CallToolResult(content=[TextContent(type="text", text=text)])  # one copy: structured_content doubled every reply
    mcp.tool(structured_output=False)(run)  # tokens: no output schema; it only said "an object"
    try:  # the SDK has no public hook for this; if its insides change, the schema just stays as it was
        registered = mcp._tool_manager._tools[fn.__name__]  # noqa: SLF001
        registered.parameters = slim_schema(registered.parameters)
    except (AttributeError, KeyError):
        pass
    return fn


def slim_schema(node: Any) -> Any:
    """The schema every client sends the model on every turn, without what pydantic adds for no one: titles, and
    `anyOf: [X, null]` with `default: null` for an optional argument (leaving it out already means none). The
    whole tool list went from 8.8k to 6.2k characters (measured 2026-12-10). Arguments are still checked by
    the function's own types."""
    if isinstance(node, list):
        return [slim_schema(x) for x in node]
    if not isinstance(node, dict):
        return node
    out = {k: slim_schema(v) for k, v in node.items() if k != "title" or not isinstance(v, str)}
    if "properties" in node:  # "title" there is an argument name, not pydantic's label
        out["properties"] = {k: slim_schema(v) for k, v in node["properties"].items()}
    kinds = out.get("anyOf")
    if isinstance(kinds, list) and {"type": "null"} in kinds:
        rest = [k for k in kinds if k != {"type": "null"}]
        out.pop("anyOf")
        if out.get("default", 0) is None:
            out.pop("default")
        out = {**(rest[0] if len(rest) == 1 else {"anyOf": rest}), **out}
    return out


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
        return daemon_lost().to_dict()
    except BridgeError as e:
        return e.to_dict()


_last_next_step: str | None = None


def _lean(res: dict[str, Any]) -> dict[str, Any]:
    """Tokens: an empty next_step says nothing, and the same one as on the last error the agent has just read."""
    global _last_next_step
    if not isinstance(res, dict) or "next_step" not in res:
        return res
    step, said = res["next_step"], _last_next_step
    _last_next_step = step or said
    return res if step and step != said else {k: v for k, v in res.items() if k != "next_step"}


# Claude Desktop cancels a tool call after about 60 s and ignores any timeout setting, while an Auto-Scan takes
# minutes. So a call that runs longer than REPLY_S answers with a job id and goes on in the background; the agent
# collects it with vcds_status(job=...). Nothing else may start meanwhile: a call queued behind it would run
# later, unseen by an agent whose own call was cancelled. 0 waits as long as the call takes.
REPLY_S = float(os.environ.get("VCDS_BRIDGE_MCP_REPLY_S", "45"))
_jobs: dict[str, tuple[threading.Thread, dict[str, Any]]] = {}
_job_seq = 0
_jobs_lock = threading.Lock()  # tool calls can arrive on several threads at once


def _open_job() -> str | None:
    """A job not yet handed to the agent, running or done: a write's outcome must be read before anything else."""
    return next(iter(_jobs), None)


def _job_list() -> dict[str, Any]:
    return {j: {"op": b["op"], "done": not t.is_alive()} for j, (t, b) in _jobs.items()}


def _await(job: str) -> dict[str, Any]:
    with _jobs_lock:
        entry = _jobs.get(job)
    if entry is None:
        return BridgeError("bad_request", f"no job {job}: its result was already returned").to_dict()
    thread, box = entry
    thread.join(REPLY_S if REPLY_S > 0 else None)
    if thread.is_alive():
        # the daemon answers status while a call runs, with what that call says it is doing (at most 5 s)
        said = _progress_of_running_call() if REPLY_S > 0 else None
        return {"still_running": box["op"], "job": job, **({"progress": said} if said else {}),
                "next_step": f"Still working. Call vcds_status(job='{job}') again; do not start it anew."}
    with _jobs_lock:
        if _jobs.pop(job, None) is None:  # another poll took it first
            return BridgeError("bad_request", f"no job {job}: its result was already returned").to_dict()
    return box.get("res") or BridgeError("internal_error", f"{box['op']} ended without an answer").to_dict()


def _gated(res: dict[str, Any]) -> dict[str, Any]:
    """Job hints always reach the agent: they are not dropped as a repeat of the last next_step."""
    return res if "still_running" in res or res.get("error") == "job_running" else _lean(res)


def call(op: str, **args) -> dict[str, Any]:
    global _job_seq
    if op in ("stop", "status"):  # quick, and must answer even while a job runs
        res = _call(op, **args)
        with _jobs_lock:
            if op == "status" and _jobs and isinstance(res, dict):
                res = {**res, "jobs": _job_list()}
            elif op == "stop" and isinstance(res, dict) and res.get("stopped"):
                done = {j: b.get("res") for j, (t, b) in _jobs.items() if not t.is_alive()}
                _jobs.clear()  # a call cut off by the stop ends on its own; it must not block the next session
                res = {**res, **({"uncollected": done} if done else {})}
        return _lean(res)
    box: dict[str, Any] = {"op": op}

    def work() -> None:
        try:
            box["res"] = _call(op, **args)
        except Exception as e:  # noqa: BLE001 - the agent must hear of it, not a dead thread
            box["res"] = BridgeError("internal_error", str(e)).to_dict()

    with _jobs_lock:  # check and register as one step, or two calls could both pass the check
        if busy := _open_job():
            t, b = _jobs[busy]
            return BridgeError("job_running", f"{b['op']} is {'still running' if t.is_alive() else 'done'}; "
                               f"collect it with vcds_status(job='{busy}')", job=busy).to_dict()
        _job_seq += 1
        job = f"j{_job_seq}"
        thread = threading.Thread(target=work, name=f"vcds-{op}", daemon=True)
        _jobs[job] = (thread, box)
        thread.start()
    return _gated(_await(job))


PROGRESS_LOOKUP_S = 6.0  # a wedged daemon must not push the reply past Claude Desktop's 60 s


def _progress_of_running_call() -> str | None:
    out: dict[str, Any] = {}
    t = threading.Thread(target=lambda: out.update(_call("status")), daemon=True)
    t.start()
    t.join(PROGRESS_LOOKUP_S)
    return out.get("progress")


def _call(op: str, **args) -> dict[str, Any]:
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
            return daemon_lost().to_dict()
        except BridgeError as e:
            return e.to_dict()
    with _lock:
        return _call_locked(op, clean)


@tool
def vcds_status(job: str | None = None) -> dict[str, Any]:
    """Session, adapter, vehicle, VIN mode, VCDS version and lease. job: wait for a call that answered still_running."""
    return _gated(_await(job)) if job else call("status")


@tool
def vcds_session(
    action: SessionAction = "start",
    visible: bool | None = None,
    pid: int | None = None,
    vcds_exe: str | None = None,
    address: Text | None = None,
) -> dict[str, Any]:
    """Session control: start/attach/stop, back (to the main screen, commits nothing), show/hide (VCDS on the user's
    screen; show with address opens that module's fault codes), full_access/ask/read_only, show_vin/hide_vin, check_update,
    or cars (the car book; address = a car folder's name opens it, "all" opens the book).
    visible: true shows VCDS so the user can watch, false keeps it out of sight; omit for the user's setting.
    vcds_exe: full path of VCDS.EXE when start says it was not found; it is remembered."""
    if action == "stop":
        return call("stop")
    if action == "back":
        return call("back")
    if action in ("show", "hide"):
        return call("show", visible=action == "show", address=address)
    if action in ("full_access", "ask", "read_only"):
        return call("access", mode={"full_access": "full"}.get(action, action))
    if action in ("show_vin", "hide_vin"):
        return call("vin", mode="show" if action == "show_vin" else "hide")
    if action == "check_update":
        return call("check_update")
    if action == "cars":
        return call("cars", open_folder=bool(address), name=None if address in (None, "all") else address)
    return call("start", visible=visible, attach=action == "attach", pid=pid, vcds_exe=vcds_exe)


@tool
def vcds_inspect(screen: Text | None = None, include_static: bool = True) -> dict[str, Any]:
    """Current VCDS windows and controls (ref, kind, text; enabled and risk only when not true and "read") plus snapshot_id for vcds_act."""
    return call("inspect", screen=screen, include_static=include_static)


@tool
def vcds_act(action: ActAction, ref: Text | None = None, snapshot_id: Snapshot = None, text: Text | None = None,
             index: int | None = None, vk: int | None = None, x: int | None = None, y: int | None = None,
             double: bool = False, id: int | None = None, checked: bool | None = None,
             selector: Selector | None = None, user_confirmed: bool = False) -> dict[str, Any]:
    """Act on any VCDS control by ref+snapshot_id or selector {text,kind,screen,context}. Write controls need user_confirmed=true or full access."""
    return call("act", action=action, ref=ref, snapshot_id=snapshot_id, text=text, index=index, vk=vk, x=x, y=y,
                double=double or None, id=id, checked=checked, selector=selector, user_confirmed=user_confirmed)


@tool
def vcds_read(ref: Text | None = None, path: str | None = None, offset: int = 0, limit: int = 200) -> dict[str, Any]:
    """Page through a list/table/text control (ref) or saved file (path)."""
    if path:
        return call("artifact", path=path, offset=offset, limit=limit)
    if not ref:
        return BridgeError("bad_request", "provide either ref (from vcds_inspect) or path").to_dict()
    return call("read", ref=ref, offset=offset, limit=limit)


@tool
def vcds_screenshot(ref: Text | None = None) -> dict[str, Any]:
    """Save a local PNG of a VCDS window for the user; returns path only (use vcds_inspect for text)."""
    r = call("screenshot", ref=ref)
    if r.get("ok"):
        r["note"] = "Saved locally for the user; not sent to you. Use vcds_inspect for the screen's text."
    return r


@tool
def vcds_port_test() -> dict[str, Any]:
    """Options > Test: adapter found vs. car power (VBat/Vign, K-line, CAN)."""
    return call("port_test")


@tool
def vcds_autoscan(chassis: Text | None = None, timeout: float = 900, gateway_only: bool = False) -> dict[str, Any]:
    """Run, save and parse a full Auto-Scan (or set gateway_only=true for a 2-second CAN Gateway module/status check)."""
    return call("autoscan", chassis=chassis, timeout=timeout, gateway_only=gateway_only)


@tool
def vcds_module(action: ModuleAction, address: Text | None = None,
                freeze_frame: bool = True,
                function: ModuleFunction | None = None, channel: Text | None = None) -> dict[str, Any]:
    """Open/close module (hex address), read faults+freeze frames, or read advanced_id/readiness/supported_codes/adaptation (read-only)."""
    return call("module", action=action, address=address, freeze_frame=freeze_frame, function=function,
                channel=channel)


@tool
def vcds_measure(action: MeasureAction, address: Text | None = None,
                 search: Text | None = None, channels: Texts | None = None, groups: Texts | None = None,
                 seconds: float = 10) -> dict[str, Any]:
    """Live values. AMV: channels (pass search= on large UDS lists), select (1-12), snapshot (live), log (CSV). blocks: 1-3 classic groups."""
    return call("measure", action=action, address=address, search=search, channels=channels, groups=groups,
                seconds=seconds)


@tool
def vcds_clear_codes(address: Text, user_confirmed: bool = False) -> dict[str, Any]:
    """Clear fault codes in one module (reads before/after; needs user_confirmed=true or full access)."""
    return call("clear_codes", address=address, user_confirmed=user_confirmed)


@tool
def vcds_change(action: ChangeAction, kind: ChangeKind | None = None, module: Text | None = None, params: dict[str, Any] | None = None, expected_effect: str = "",
                preconditions: list[str] | None = None, plan_id: str | None = None,
                user_confirmed: bool = False) -> dict[str, Any]:
    """Guided writes with before/after read-back: prepare then execute (user_confirmed=true or full access); resolve plan_id after reading an unsettled change. params: coding {new_coding}, adaptation {channel,new_value}, basic_settings {procedure}, output_test {test,run_seconds}, security_access {code}."""
    return call("change", action=action, kind=kind, module=module, params=params,
                expected_effect=expected_effect, preconditions=preconditions, plan_id=plan_id,
                user_confirmed=user_confirmed)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
