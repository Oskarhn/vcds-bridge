"""Daemon, two clients, connection loss, installed CLI and MCP stdio (simulated backend)."""
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

import pytest

from vcds_bridge.daemon import DaemonClient

BIN = Path(sys.executable).parent


@pytest.fixture
def sim_env(tmp_path, monkeypatch):
    env = {"VCDS_BRIDGE_BACKEND": "sim", "VCDS_BRIDGE_RUNS_DIR": str(tmp_path / "runs"), "VCDS_BRIDGE_PACE": "0",
           "XDG_STATE_HOME": str(tmp_path / "state"), "LOCALAPPDATA": str(tmp_path / "state")}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    yield {**os.environ, **env}
    # --force: a client the test kept alive (e.g. in a traceback) may still hold the lease
    subprocess.run([BIN / "vcds-bridge", "daemon", "stop", "--force"], env={**os.environ, **env}, capture_output=True)


def cli(env, *args):
    r = subprocess.run([BIN / "vcds-bridge", *args], env=env, capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout), r.returncode


def test_installed_cli_roundtrip(sim_env):
    out, rc = cli(sim_env, "start")
    assert rc == 0 and out["ok"]
    out, rc = cli(sim_env, "inspect", "--no-static")
    assert out["active_screen"]["screen"] == "main"
    out, rc = cli(sim_env, "act", "click", "--selector", '{"text":"S","screen":"main"}')  # Select, SRI Reset
    assert rc == 2 and out["error"] == "ambiguous_control"


def test_two_clients_share_one_session_with_lease(sim_env):
    a, b = DaemonClient("client-A"), DaemonClient("client-B")
    assert a.call("start")["ok"]
    assert a.call("back")["ok"]
    busy = b.call("autoscan")
    assert busy["error"] == "session_busy" and busy["lease"]["client"] == "client-A"
    assert b.call("status")["session"]  # reads stay open
    assert b.call("inspect")["ok"]
    a.call("lease", action="release", client="client-A")
    assert b.call("back")["ok"]


def test_lease_ends_when_its_last_connection_closes(sim_env):
    # A finished CLI command or exited MCP server must not lock others out for the lease TTL.
    a1, a2, b = DaemonClient("client-A"), DaemonClient("client-A"), DaemonClient("client-B")
    assert a1.call("start")["ok"] and a2.call("status")["ok"]
    a1.close()
    time.sleep(0.2)
    assert b.call("back")["error"] == "session_busy"  # client-A still has a2 open
    a2.close()
    time.sleep(0.2)
    assert b.call("back")["ok"]
    # nobody can release someone else's lease by naming them
    c = DaemonClient("client-C")
    c.call("lease", action="release", client="client-B")
    assert c.call("back")["error"] == "session_busy"


def test_connection_lost_between_calls_reconnects_but_mid_call_loss_is_reported(sim_env):
    c = DaemonClient("x")
    assert c.call("start")["ok"]
    subprocess.run([BIN / "vcds-bridge", "daemon", "stop"], env=sim_env, capture_output=True)
    time.sleep(0.5)
    assert c.call("status")["ok"]  # the request never reached a daemon, so sending it again is safe
    real = c.conn

    class DiesAfterSend:  # the daemon took the request and then vanished
        def poll(self):
            return False

        def send(self, msg):
            real.send(msg)

        def recv(self):
            raise EOFError

        def close(self):
            real.close()
    c.conn = DiesAfterSend()
    with pytest.raises(EOFError):
        c.call("status")


def _daemon_pid(env) -> int | None:
    from vcds_bridge import daemon
    p = daemon.pid_path()
    return int(p.read_text()) if p.exists() else None


def _alive(pid: int) -> bool:
    if platform.system() == "Windows":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
        with open(f"/proc/{pid}/stat") as f:  # an exited child not yet reaped (zombie) is dead too
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def _wait_dead(pid: int, seconds: float = 10) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.1)
    return False


def test_daemon_stop_is_refused_while_another_client_holds_the_session_but_force_ends_it(sim_env):
    # Windows live: test runs left 13 daemons behind, because a client kept alive in a traceback held the lease
    # and the teardown's plain stop was refused.
    holder = DaemonClient("holder")
    assert holder.call("start")["ok"]
    pid = _daemon_pid(sim_env)
    assert pid and _alive(pid)
    out, rc = cli(sim_env, "daemon", "stop")
    assert rc == 2 and out["error"] == "session_busy" and "--force" in out["next_step"]
    out, rc = cli(sim_env, "daemon", "stop", "--force")
    assert rc == 0 and out["shutdown"] and out["forced"]
    assert _wait_dead(pid)
    holder.close()


def test_daemon_with_no_session_and_no_client_exits_when_idle(sim_env):
    env = {**sim_env, "VCDS_BRIDGE_DAEMON_IDLE_S": "1"}
    c = subprocess.Popen([sys.executable, "-m", "vcds_bridge.daemon"], env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 10
    while _daemon_pid(env) is None and time.monotonic() < deadline:
        time.sleep(0.05)
    pid = _daemon_pid(env)
    assert pid
    assert _wait_dead(pid, 15)
    c.wait(timeout=5)
    assert _daemon_pid(env) is None  # it removed its pid file


def test_force_stop_never_kills_a_pid_when_no_daemon_holds_the_lock(sim_env):
    # A stale pid file can name a process that Windows has since given to another program.
    from vcds_bridge import cli as cli_mod, daemon
    daemon.pid_path().write_text(str(os.getpid()))
    assert cli_mod._kill_stale_daemon(daemon) == {"ok": True, "stopped": False, "message": "daemon was not running"}


def test_helper_hang_gives_unknown_outcome_and_recovers(make_bridge):
    b = make_bridge()
    b.vcds.hung = True
    r = b.handle("act", {"action": "click", "selector": {"text": "Options", "screen": "main"}})
    assert r["error"] in ("unknown_outcome", "timeout")
    b.vcds.hung = False
    assert b.handle("inspect", {})["ok"]  # helper restarted, view re-read
    assert any(e["event"] == "helper_restart" for e in b.session.events)


def test_mcp_stdio_initialize_list_call(sim_env):
    import anyio
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    async def run():
        params = StdioServerParameters(command=str(BIN / "vcds-bridge-mcp"), env=sim_env)
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                init = await s.initialize()
                tools = await s.list_tools()
                names = {t.name for t in tools.tools}
                start = await s.call_tool("vcds_session", {"action": "start"})
                scan = await s.call_tool("vcds_autoscan", {})
                blocked = await s.call_tool("vcds_act", {"action": "click",
                                                         "selector": {"text": "Clear Codes - 05"}})
                bad_read = await s.call_tool("vcds_read", {})
                act_tool = next(t for t in tools.tools if t.name == "vcds_act")
                return init, names, start, scan, blocked, bad_read, act_tool.input_schema

    init, names, start, scan, blocked, bad_read, act_schema = anyio.run(run)
    assert init.server_info.name == "vcds-bridge"
    assert {"vcds_status", "vcds_inspect", "vcds_act", "vcds_autoscan", "vcds_change"} <= names
    assert len(names) <= 12
    assert {"id", "double"} <= set(act_schema.get("properties", {}))
    body = lambda r: json.loads(r.content[0].text)  # noqa: E731 - one copy of the answer: the text, no structured twin
    assert all(r.structured_content is None for r in (start, scan, blocked, bad_read))
    assert body(start)["ok"]
    assert body(scan)["modules"]["53"]["fault_count"] == 1
    assert body(blocked)["ok"] is False
    assert body(bad_read)["error"] == "bad_request"


def test_socket_path_stays_short_for_deep_state_dirs(monkeypatch, tmp_path):
    from vcds_bridge import daemon
    deep = tmp_path / ("x" * 80) / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(deep))
    assert len(daemon.address()) < 100


@pytest.mark.skipif(platform.system() == "Windows", reason="POSIX AF_UNIX socket fallback")
def test_socket_fallback_is_private(monkeypatch, tmp_path):
    from vcds_bridge import daemon
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    addr = daemon.address()
    d = Path(addr).parent
    assert d.stat().st_uid == os.getuid() and (d.stat().st_mode & 0o077) == 0


def test_minimal_client_env_gets_the_same_socket_as_a_full_env():
    # MCP clients pass a stripped env; both ends must still agree on the address.
    code = "from vcds_bridge import daemon; print(daemon.address())"
    real = dict(os.environ)
    if platform.system() == "Windows":  # conftest points LOCALAPPDATA at tmp; a real full env has the default
        real["LOCALAPPDATA"] = os.path.join(os.environ["USERPROFILE"], "AppData", "Local")
    full = subprocess.run([sys.executable, "-c", code], env=real, capture_output=True, text=True).stdout
    keep = ("PATH", "SYSTEMROOT", "USERPROFILE") if platform.system() == "Windows" else ("HOME", "PATH", "USER", "XDG_STATE_HOME")
    env = {k: v for k, v in os.environ.items() if k in keep}
    bare = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True).stdout
    assert full and full == bare


def test_cli_reports_a_daemon_that_dies_mid_call_as_json(monkeypatch, capsys):
    from vcds_bridge import cli, daemon

    class Dying:
        def __init__(self, *a, **k):
            pass

        def call(self, *a, **k):
            raise EOFError

        def close(self):
            pass

    monkeypatch.setattr(daemon, "DaemonClient", Dying)
    assert cli.main(["status"]) == 2
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "daemon_lost" and "daemon" in out["message"]


def test_mcp_screenshot_never_sends_pixels(monkeypatch, tmp_path):
    # Live E2E: an agent read the VIN off a screenshot of the Auto-Scan save dialog. Text results are
    # redacted; pixels cannot be, so the tool returns only where the local file is.
    from vcds_bridge import mcp_server
    png = tmp_path / "cap.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n")
    monkeypatch.setattr(mcp_server, "call", lambda op, **a: {"ok": True, "path": str(png), "width": 700})
    r = mcp_server.vcds_screenshot()
    assert isinstance(r, dict) and r["path"] == str(png) and "image" not in str(type(r)).lower()
    assert "vcds_inspect" in r["note"]


def test_instructions_ask_before_writes_by_default_and_explain_full_access():
    # Reads are free; each write is asked in chat unless the user gave full access (one desktop yes).
    from vcds_bridge import mcp_server
    text = mcp_server.INSTRUCTIONS.lower()
    assert "reading never changes the car" in text
    assert "ask before each write" in text and "user_confirmed=true" in text
    assert 'vcds_session(action="full_access")' in text and "never claim a yes" in text
    assert "not a mechanic" in text  # explain findings to people who are not car or PC experts
    assert "user_confirmed" in mcp_server.vcds_act.__doc__ + str(mcp_server.vcds_act.__annotations__)


def test_change_schema_offers_only_implemented_kinds():
    import typing
    from vcds_bridge import flows, mcp_server
    kinds = set(typing.get_args(typing.get_args(typing.get_type_hints(mcp_server.vcds_change)["kind"])[0]))
    assert kinds == set(flows.REQUIRED_PARAMS)


def test_daemon_moves_to_a_new_endpoint_when_another_program_holds_the_name(sim_env):
    # Windows: a program that held the bridge's pipe name made every CLI call hang forever (it accepted the
    # connection and never answered). The client now gives up after a few seconds and the daemon moves.
    from multiprocessing.connection import Listener
    from vcds_bridge import daemon
    squatter = Listener(daemon.default_address(), authkey=b"x" * 32)
    try:
        c = DaemonClient("after-squat")
        assert c.call("status")["ok"]
        assert daemon.addr_path().exists() and daemon.address() != daemon.default_address()
        c.close()
    finally:
        cli(sim_env, "daemon", "stop", "--force")
        squatter.close()
    deadline = time.monotonic() + 10
    while daemon.addr_path().exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not daemon.addr_path().exists()  # clients go back to the default once that daemon is gone


def test_endpoint_can_be_set_by_the_user(monkeypatch):
    from vcds_bridge import daemon
    monkeypatch.setenv("VCDS_BRIDGE_ENDPOINT", "my-bridge")
    addr = daemon.address()
    assert addr.endswith("my-bridge") and (not daemon.IS_WINDOWS or addr.startswith("\\\\.\\pipe\\"))


def test_an_empty_or_repeated_next_step_is_left_out(monkeypatch):
    from vcds_bridge import mcp_server
    monkeypatch.setattr(mcp_server, "_last_next_step", None)
    err = {"ok": False, "error": "adapter_busy", "next_step": "Wait a minute, then call again."}
    assert "next_step" in mcp_server._lean(dict(err))
    assert "next_step" not in mcp_server._lean(dict(err))  # the agent has just read it
    assert "next_step" not in mcp_server._lean({"ok": False, "error": "x", "next_step": ""})
    assert "next_step" not in mcp_server._lean(dict(err))  # still the last one said
    assert "next_step" in mcp_server._lean({**err, "next_step": "Something else."})


def test_a_client_made_without_autostart_does_not_start_a_daemon_when_it_reconnects():
    # Audit F26: status and stop must not bring back a daemon that just left.
    from vcds_bridge import daemon
    c = daemon.DaemonClient.__new__(daemon.DaemonClient)
    seen = []

    class Stale:
        def poll(self):
            return True

        def close(self):
            pass

    c.conn, c._autostart, c.client_id = Stale(), False, "t"
    c._connect = lambda autostart: seen.append(autostart) or (_ for _ in ()).throw(OSError("gone"))
    with pytest.raises(OSError):
        c.call("status")
    assert seen == [False]


def test_a_negative_frame_size_on_the_socket_is_a_hang_up_not_a_read():
    import socket
    import struct
    from vcds_bridge import wire
    if not hasattr(wire, "SockConn"):
        pytest.skip("Windows uses pipes")
    a, b = socket.socketpair()
    a.sendall(struct.pack("!i", -5))
    with pytest.raises(EOFError):
        wire.SockConn(b).recv_bytes(1000)


def test_instructions_tell_the_user_about_full_access_and_never_call_a_running_job_a_timeout():
    from vcds_bridge import mcp_server
    text = mcp_server.INSTRUCTIONS
    assert "full access" in text and "never report it as a timeout" in text
    assert len(text) < 3200  # every turn pays for these


def test_codex_setup_follows_codex_home(tmp_path, monkeypatch):
    from vcds_bridge import support
    home = tmp_path / "codexhome"
    monkeypatch.setenv("CODEX_HOME", str(home))
    exe = tmp_path / "vcds-bridge-mcp.exe"
    exe.write_text("x")
    r = support._setup_codex(exe, lambda q: "y")
    assert r["ok"] and (home / "config.toml").is_file() and "tool_timeout_sec = 1200" in (home / "config.toml").read_text()
    assert support._setup_codex(exe, lambda q: "y")["changed"] is False
