"""Direct tests for MCP server wrappers, full CLI parity, AMV settle with PACE > 0, and real Unix-socket daemon."""
from __future__ import annotations

import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from vcds_bridge import cli, config, mcp_server
from vcds_bridge.errors import BridgeError


class _BridgeAdapter:
    """In-process DaemonClient substitute backed by a sim Bridge for testing mcp_server wrappers."""

    def __init__(self, bridge, client: str = "mcp-test"):
        self.bridge = bridge
        self.client = client

    def call(self, op: str, **args) -> dict:
        return self.bridge.handle(op, args, self.client)


def test_mcp_all_tools_and_always_on_license_redaction(make_bridge, monkeypatch):
    b = make_bridge()
    monkeypatch.setattr(mcp_server, "_client", _BridgeAdapter(b, b.lease["client"]))
    monkeypatch.setattr(mcp_server, "_redact_vin", True)
    monkeypatch.setattr(mcp_server, "_last_session", b.session.id)

    st = mcp_server.vcds_status()
    assert st["ok"] and st["redact_vin"] is True

    # vcds_read requires ref or path
    bad_read = mcp_server.vcds_read()
    assert not bad_read["ok"] and bad_read["error"] == "bad_request"

    # vcds_inspect + vcds_screenshot
    insp = mcp_server.vcds_inspect(include_static=False)
    assert insp["ok"] and "snapshot_id" in insp
    shot = mcp_server.vcds_screenshot()
    assert shot["ok"] and "Saved locally" in shot.get("note", "")

    # vcds_port_test + vcds_autoscan(gateway_only=False) + vcds_module + vcds_measure
    assert mcp_server.vcds_port_test()["ok"]
    assert mcp_server.vcds_module(action="open", address="53")["ok"]
    assert mcp_server.vcds_module(action="faults", address="53", freeze_frame=False)["ok"]
    ch = mcp_server.vcds_measure(action="channels", address="53")
    assert ch["ok"]

    # Toggle show_vin -> VIN visible, BUT Ross-Tech license serial & owner PII stay redacted!
    assert mcp_server.vcds_session(action="show_vin")["redact_vin"] is False
    monkeypatch.setattr(
        b, "op_status",
        lambda: {"ok": True, "session": b.session.id, "redact_vin": False,
                 "info": "WVWZZZ3CZCE000000 abc123-def456-1234-5678-90ab-cdef Registered to: Secret Owner"},
    )
    shown = mcp_server.vcds_status()
    assert "WVWZZZ3CZCE000000" in shown["info"]
    assert "abc123-def456" not in shown["info"]
    assert "Secret Owner" not in shown["info"]

    # Toggle hide_vin -> VIN masked again
    assert mcp_server.vcds_session(action="hide_vin")["redact_vin"] is True
    assert mcp_server.vcds_session(action="stop")["stopped"] is True


def test_cli_to_request_full_subcommand_parity():
    cases = [
        (["status"], "status", {}),
        (["start", "--visible"], "start", {"visible": True, "attach": False, "pid": None}),
        (["start", "--attach", "--pid", "42"], "start", {"visible": False, "attach": True, "pid": 42}),
        (["stop"], "stop", {}),
        (["access", "full"], "access", {"mode": "full"}),
        (["access", "ask"], "access", {"mode": "ask"}),
        (["inspect", "--screen", "main", "--no-static"], "inspect", {"screen": "main", "include_static": False}),
        (["act", "click", "c1", "--snapshot-id", "5", "--user-confirmed"],
         "act", {"action": "click", "ref": "c1", "snapshot_id": 5, "user_confirmed": True}),
        (["act", "check", "c1", "--index", "2", "--unchecked"],
         "act", {"action": "check", "ref": "c1", "index": 2, "checked": False}),
        (["read", "c1", "--offset", "10", "--limit", "50"], "read", {"ref": "c1", "offset": 10, "limit": 50}),
        (["screenshot"], "screenshot", {"ref": None}),
        (["back"], "back", {}),
        (["port-test"], "port_test", {}),
        (["autoscan", "--gateway-only", "--timeout", "120"],
         "autoscan", {"chassis": None, "timeout": 120.0, "gateway_only": True}),
        (["module", "faults", "01", "--no-freeze-frame"],
         "module", {"action": "faults", "address": "01", "freeze_frame": False, "function": None, "channel": None}),
        (["measure", "select", "01", "--channel", "IDE00021", "--channel", "IDE00025"],
         "measure", {"action": "select", "address": "01", "search": None, "seconds": 10,
                     "channels": ["IDE00021", "IDE00025"], "groups": None}),
        (["clear-codes", "53", "--user-confirmed"], "clear_codes", {"address": "53", "user_confirmed": True}),
        (["change", "prepare", "--kind", "coding", "--module", "53", "--params", '{"new_coding":"0000173"}'],
         "change", {"action": "prepare", "kind": "coding", "module": "53", "params": {"new_coding": "0000173"},
                    "expected_effect": "", "preconditions": [], "plan_id": None, "user_confirmed": False}),
        (["vin", "show"], "vin", {"mode": "show"}),
        (["check-update"], "check_update", {}),
        (["lease", "release"], "lease", {"action": "release"}),
        (["events", "--last", "25"], "events", {"last": 25}),
    ]
    parser = cli.build_parser()
    for argv, want_op, want_args in cases:
        op, args = cli.to_request(parser.parse_args(argv))
        assert op == want_op and args == want_args, (argv, op, args)

    # Non-dict --selector and --params must fail cleanly with bad_request
    for bad_argv in (["act", "click", "--selector", '["Select"]'], ["change", "prepare", "--params", "[1,2]"]):
        with pytest.raises(BridgeError) as e:
            cli.to_request(parser.parse_args(bad_argv))
        assert e.value.code == "bad_request"


def test_amv_select_waits_out_please_wait_under_nonzero_pace(make_bridge, monkeypatch):
    b = make_bridge()
    ch = b.handle("measure", {"action": "channels", "address": "53"})
    assert ch["ok"] and ch["channels"]
    pick = [ch["channels"][0]["loc"]]

    # Simulate 2 transient "Please Wait..." reads on the AMV values ListView before real values settle.
    orig_read = b.session.read_control
    amv_reads = {"n": 0}

    def flaky_read(ref: str, offset: int = 0, limit: int = 200):
        r = orig_read(ref, offset, limit)
        # Values table has <= 12 rows and no checkboxes (channel selector has checked key)
        if "checked" not in r and r.get("rows") and len(r["rows"]) == len(pick):
            amv_reads["n"] += 1
            if amv_reads["n"] <= 2:
                return {**r, "rows": [[r["rows"][0][0], r["rows"][0][1], "Please Wait..."]]}
        return r

    monkeypatch.setattr(b.session, "read_control", flaky_read)
    monkeypatch.setattr(config, "PACE", 0.05)

    sel = b.handle("measure", {"action": "select", "address": "53", "channels": pick})
    assert sel["ok"], sel
    assert amv_reads["n"] >= 3, f"expected amv_select to wait out Please Wait..., got {amv_reads['n']} reads"
    snap = b.handle("measure", {"action": "snapshot", "address": "53"})
    assert snap["ok"] and "pending_channels" not in snap


@pytest.mark.skipif(platform.system() == "Windows", reason="Unix domain socket daemon test")
def test_real_unix_socket_daemon_multi_client_and_permissions():
    with tempfile.TemporaryDirectory() as td:
        env = dict(os.environ)
        env["XDG_STATE_HOME"] = td
        env["XDG_RUNTIME_DIR"] = td
        env["VCDS_BRIDGE_BACKEND"] = "sim"
        env["VCDS_BRIDGE_PACE"] = "0"
        proc = subprocess.Popen(
            [sys.executable, "-m", "vcds_bridge.daemon"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            # Wait for socket to appear
            sock = None
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                cands = list(Path(td).glob("vcds-bridge-*.sock"))
                if cands:
                    sock = cands[0]
                    break
                time.sleep(0.05)
            assert sock is not None, "daemon socket did not appear"
            assert (sock.stat().st_mode & 0o077) == 0, "daemon socket must be 0600"

            # Verify 32-byte 0600 key and 2-client lease handoff over real IPC
            key_files = list((Path(td) / "vcds-bridge").glob("daemon*.key"))
            assert key_files and len(key_files[0].read_bytes()) == 32
            assert (key_files[0].stat().st_mode & 0o077) == 0

            # Run a short client check in a subprocess sharing the same XDG env
            code = """
from vcds_bridge.daemon import DaemonClient
a = DaemonClient("client-a", autostart=False)
b = DaemonClient("client-b", autostart=False)
assert a.call("start")["ok"]
assert a.call("module", action="open", address="53")["ok"]
r = b.call("module", action="open", address="01")
assert not r["ok"] and r["error"] == "session_busy"
a.conn.close()  # disconnect releases client-a's lease
import time; time.sleep(0.1)
assert b.call("module", action="open", address="01")["ok"]
assert b.call("stop")["ok"]
"""
            res = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=15)
            assert res.returncode == 0, res.stderr
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def test_helper_process_lifecycle_timeouts_and_fd_cleanup():
    from vcds_bridge.helper import HelperProcess

    # Tiny Python subprocess speaking the same JSON-lines protocol as vcdshelper.exe
    stub = """
import json, sys, time
for line in sys.stdin:
    req = json.loads(line)
    op = req.get("op")
    if op == "ping":
        print(json.dumps({"ok": True, "version": "0.6.3"}), flush=True)
    elif op == "bad_json":
        print("not-json-at-all", flush=True)
    elif op in ("slow_read", "click"):
        time.sleep(5)
    elif op == "quit":
        print(json.dumps({"ok": True}), flush=True)
        break
"""
    hp = HelperProcess([sys.executable, "-c", stub], env=dict(os.environ))
    try:
        assert hp.alive
        assert hp.call("ping")["version"] == "0.6.3"

        # Bad JSON reply raises helper_failed
        with pytest.raises(BridgeError) as e_bad:
            hp.call("bad_json")
        assert e_bad.value.code == "helper_failed"

        # Timeout on idempotent op raises timeout and kills + closes pipes
        with pytest.raises(BridgeError) as e_to:
            hp.call("slow_read", timeout=0.15)
        assert e_to.value.code == "timeout"
        assert not hp.alive
        assert hp._proc.stdin.closed and hp._proc.stdout.closed and hp._proc.stderr.closed

        # Restart brings helper back; timeout on NON_IDEMPOTENT op ('click') raises unknown_outcome
        hp.restart()
        assert hp.alive and hp.call("ping")["ok"]
        with pytest.raises(BridgeError) as e_unk:
            hp.call("click", timeout=0.15)
        assert e_unk.value.code == "unknown_outcome"
        assert not hp.alive

        # Clean close sends quit and closes pipes
        hp.restart()
        hp.close()
        assert not hp.alive
    finally:
        hp.kill()


def test_post_commit_failure_reports_unknown_outcome_with_committed_true(make_bridge, monkeypatch):
    from vcds_bridge import flows
    b = make_bridge()
    plan = b.handle("change", {"action": "prepare", "kind": "coding", "module": "53",
                               "params": {"new_coding": "0000173"}})
    assert plan["ok"]
    orig_open = flows.open_module
    calls = {"n": 0}

    def fail_reopen(sess, address):
        calls["n"] += 1
        if calls["n"] >= 2:  # post-commit verify reopen fails with timeout
            raise BridgeError("timeout", "reopen timed out")
        return orig_open(sess, address)

    monkeypatch.setattr(flows, "open_module", fail_reopen)
    r = b.handle("change", {"action": "execute", "plan_id": plan["plan"]["plan_id"], "user_confirmed": True})
    assert not r["ok"] and r["error"] == "unknown_outcome" and r.get("committed") is True, r


def test_can_bus_cooldown_prevents_retry_storm_after_no_communication(make_bridge, monkeypatch):
    from vcds_bridge import flows
    b = make_bridge()
    monkeypatch.setattr(config, "PACE", 0.2)
    monkeypatch.setattr(flows, "MODULE_COOLDOWN_S", 5.0)
    # Module 99 does not respond in sim -> no_communication sets cooldown
    r1 = b.handle("module", {"action": "open", "address": "99"})
    assert not r1["ok"] and r1["error"] == "no_communication", r1
    calls_before = b.session.helper_calls
    r2 = b.handle("module", {"action": "open", "address": "99"})
    assert not r2["ok"] and r2["error"] == "cooldown" and r2.get("retry_after", 0) > 0, r2
    assert b.session.helper_calls == calls_before  # zero Go! presses on CAN bus during cooldown


def test_shared_busy_grace_and_sane_timeout_message(make_bridge):
    b = make_bridge()
    b.session._busy_budget = 0.0
    with pytest.raises(BridgeError) as e:
        b.session.wait_for(lambda s: None, timeout=0.05, interval=0.02, what="test screen")
    assert e.value.code == "timeout"
    # Must report ~0s, never a Unix epoch timestamp like 1796556322s
    assert "waited 0s" in e.value.message or "waited 1s" in e.value.message, e.value.message


def test_mcp_stop_bypasses_blocked_lock_and_selector_validation(make_bridge, monkeypatch):
    import threading
    b = make_bridge()
    # P2-5: Invalid selector keys and string-bool include_hidden must return bad_request
    r_key = b.handle("act", {"action": "click", "selector": {"text": "Select", "bogus": "1"}})
    assert not r_key["ok"] and r_key["error"] == "bad_request", r_key
    r_bool = b.handle("act", {"action": "click", "selector": {"text": "Select", "include_hidden": "false"}})
    assert not r_bool["ok"] and r_bool["error"] == "bad_request", r_bool

    # P1-4: MCP stop bypasses a held _lock via out-of-band DaemonClient
    stopped_oob = []

    class _FakeOob:
        def __init__(self, client_id, autostart=True):
            self.conn = type("C", (), {"close": lambda self: None})()

        def call(self, op, **args):
            stopped_oob.append((op, args))
            return {"ok": True, "stopped": True, "forced": True}

    monkeypatch.setattr(mcp_server, "DaemonClient", _FakeOob)
    held = threading.Event()
    release = threading.Event()

    def hold_lock():
        with mcp_server._lock:
            held.set()
            release.wait(timeout=5)

    t = threading.Thread(target=hold_lock)
    t.start()
    assert held.wait(timeout=2)
    try:
        t0 = time.monotonic()
        res = mcp_server.vcds_session(action="stop")
        dt = time.monotonic() - t0
        assert res["ok"] and res.get("stopped") is True and dt < 1.0, (res, dt)
        assert stopped_oob == [("stop", {})]
    finally:
        release.set()
        t.join(timeout=5)


def test_set_field_rejects_truncated_readback_before_commit(make_bridge, monkeypatch):
    from vcds_bridge.flows import _set_field
    from vcds_bridge.screens import Control, Screen
    b = make_bridge()
    e1 = Control(hwnd=101, window=30, cls="Edit", text="", id=1,
                 visible=True, enabled=True, rect=[10, 10, 100, 30], kind="edit", context="New coding")
    b.session.screens = [Screen(hwnd=30, title="VCDS: Recode Module", screen_id="coding", risk="write",
                                owner=0, enabled=True, modal_over=None, controls=[e1])]
    monkeypatch.setattr(b.session, "act", lambda *a, **kw: {"ok": True, "readback": "00001"})
    with pytest.raises(BridgeError) as e:
        _set_field(b.session, "coding", "0000173", context_hint="new coding", fresh=True)
    assert e.value.code == "incomplete_data"


def test_randomized_concurrency_stress_preserves_stop_invariants(tmp_path):
    """Random interleaved start/status/inspect/stop from 4 threads must never trigger internal_error or leak sessions."""
    import random
    import threading
    from vcds_bridge.approval import ScriptedApprover
    from vcds_bridge.bridge import Bridge
    from vcds_bridge.config import Config

    b = Bridge(Config(backend="sim", runs_dir=str(tmp_path)), approver=ScriptedApprover([]))
    errors = []
    seen_helpers = []

    def worker(wid: int):
        rng = random.Random(100 + wid)
        ops = ["start", "status", "inspect", "stop"]
        for _ in range(15):
            op = rng.choice(ops)
            r = b.handle(op, {}, client="stress-owner")
            if r.get("error") == "internal_error":
                errors.append((wid, op, r))
            if b.session and b.session.helper:
                seen_helpers.append(b.session.helper)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert not errors, errors
    final_stop = b.handle("stop", {}, client="stress-owner")
    assert final_stop["ok"] and final_stop.get("stopped") is True
    assert b.session is None and b.lease is None
    assert all(not h.alive for h in seen_helpers)
