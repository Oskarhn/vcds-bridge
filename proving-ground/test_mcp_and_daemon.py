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
        (["start", "--attach", "--pid", "42"], "start", {"visible": None, "attach": True, "pid": 42}),
        (["start", "--hidden"], "start", {"visible": False, "attach": False, "pid": None}),
        (["start", "--visible"], "start", {"visible": True, "attach": False, "pid": None}),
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
            # The socket lives in the bridge's private runtime dir (never XDG_RUNTIME_DIR), named after the state dir.
            where = subprocess.run([sys.executable, "-c", "from vcds_bridge.daemon import default_address as a; "
                                    "print(a())"], env=env, capture_output=True, text=True, timeout=15)
            expected = Path(where.stdout.strip())
            sock = None
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if expected.exists():
                    sock = expected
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
            # A venv python.exe on Windows is a launcher: terminate() would leave the real daemon running.
            subprocess.run([sys.executable, "-m", "vcds_bridge.cli", "daemon", "stop", "--force"],
                           env=env, capture_output=True, timeout=30)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


@pytest.mark.skipif(platform.system() != "Windows", reason="Windows named pipe daemon test")
def test_real_named_pipe_daemon_multi_client_windows():
    with tempfile.TemporaryDirectory() as td:
        env = dict(os.environ)
        env["LOCALAPPDATA"] = td
        env["VCDS_BRIDGE_BACKEND"] = "sim"
        env["VCDS_BRIDGE_PACE"] = "0"
        proc = subprocess.Popen(
            [sys.executable, "-m", "vcds_bridge.daemon"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            # Wait for 32-byte key to appear (daemon listening on named pipe)
            key_files = []
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                key_files = list((Path(td) / "vcds-bridge").glob("daemon*.key"))
                if key_files:
                    break
                time.sleep(0.05)
            assert key_files and len(key_files[0].read_bytes()) == 32

            # Verify a second daemon instance exits cleanly due to the Windows lock
            dup = subprocess.run([sys.executable, "-m", "vcds_bridge.daemon"],
                                 env=env, capture_output=True, text=True, timeout=5)
            assert dup.returncode == 0 and "already running" in dup.stderr

            # Two concurrent clients over named pipe: lease conflict, disconnect release, emergency stop
            code = """
import time
from vcds_bridge.daemon import DaemonClient, address
addr = address()
assert addr.startswith(r"\\\\.\\pipe\\vcds-bridge-"), addr
a = DaemonClient("client-a", autostart=False)
b = DaemonClient("client-b", autostart=False)
assert a.call("start")["ok"]
assert a.call("module", action="open", address="53")["ok"]
r = b.call("module", action="open", address="01")
assert not r["ok"] and r["error"] == "session_busy"
a.conn.close()
time.sleep(0.2)
assert b.call("module", action="open", address="01")["ok"]
assert b.call("stop")["ok"]
"""
            res = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=15)
            assert res.returncode == 0, res.stderr
        finally:
            # A venv python.exe on Windows is a launcher: terminate() would leave the real daemon running.
            subprocess.run([sys.executable, "-m", "vcds_bridge.cli", "daemon", "stop", "--force"],
                           env=env, capture_output=True, timeout=30)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def test_balloon_notice_classified_and_dismissed_on_wait_main(monkeypatch, tmp_path):
    from vcds_bridge.config import Config
    from vcds_bridge.session import Session

    closed = []

    class _H:
        alive = True

        def call(self, op, timeout=10.0, **a):
            if op == "close":
                closed.append(a["hwnd"])
            return {"ok": True}

        def close(self):
            pass

    s = Session(Config(runs_dir=str(tmp_path)), helper=_H())
    balloon = {"hwnd": 10, "title": "VCDS: software out of date", "class": "BalloonHelpClassDS",
               "visible": True, "enabled": True, "owner": 0, "rect": [0, 0, 300, 100], "controls": []}
    main_disabled = {"hwnd": 20, "title": "VCDS:  Main Screen", "class": "#32770", "visible": True, "enabled": True,
                     "owner": 0, "rect": [0, 0, 640, 460],
                     "controls": [{"hwnd": 21, "class": "Button", "text": "Options", "id": 1029,
                                   "visible": True, "enabled": False, "button_kind": "push", "rect": [10, 10, 80, 40]}]}
    main_enabled = {**main_disabled, "controls": [{**main_disabled["controls"][0], "enabled": True}]}
    monkeypatch.setattr(s, "_fetch_windows_with_controls", lambda: [main_enabled] if closed else [balloon, main_disabled])
    assert s._wait_main(time.time() + 5) is True
    assert closed == [10]


def test_stable_text_tolerates_transient_busy_window(make_bridge, monkeypatch):
    from vcds_bridge import flows
    from vcds_bridge.screens import Control, Screen

    b = make_bridge()
    monkeypatch.setattr(config, "PACE", 0.0)
    busy_scr = Screen(hwnd=1, title="VCDS: Auto-Scan", screen_id="busy", risk="unknown",
                      owner=0, enabled=True, modal_over=None, controls=[])
    ok_ctrl = Control(hwnd=2, window=1, cls="Edit", text="01-Engine -- Status: OK 0000", id=1,
                      visible=True, enabled=True, rect=[0, 0, 500, 300], kind="edit")
    ready_scr = Screen(hwnd=1, title="VCDS: Auto-Scan", screen_id="autoscan", risk="read",
                       owner=0, enabled=True, modal_over=None, controls=[ok_ctrl])
    seq = iter([busy_scr, busy_scr, ready_scr, ready_scr, ready_scr])
    b.session.screens = [busy_scr]

    def fake_snap(*, bump=True):
        b.session.screens = [next(seq, ready_scr)]
        return b.session

    monkeypatch.setattr(b.session, "snapshot", fake_snap)
    txt = flows._stable_text(b.session, "autoscan", 5.0)
    assert "01-Engine -- Status: OK 0000" in txt


def test_start_error_is_not_masked_as_stopped_during_start(tmp_path):
    from vcds_bridge.bridge import Bridge
    from vcds_bridge.config import Config

    class _NeverAsked:  # a real backend refuses ScriptedApprover; start never asks anyway
        def ask(self, *a, **k):
            raise AssertionError("start must not ask for approval")

    b = Bridge(Config(backend="native", native_windows=True, vcds_exe=str(tmp_path / "missing.exe"),
                      runs_dir=str(tmp_path)), approver=_NeverAsked())
    r = b.handle("start", {}, client="c1")
    assert not r["ok"] and r["error"] == "bad_request" and "not found" in r["message"]


def test_windows_uac_input_indicator_overlay_windows_are_ignored(monkeypatch, tmp_path):
    from vcds_bridge.config import Config
    from vcds_bridge.session import Session

    class _H:
        alive = True
        def call(self, op, timeout=10.0, **a):
            return {"ok": True}
        def close(self):
            pass

    s = Session(Config(runs_dir=str(tmp_path)), helper=_H())
    raw = [
        {"hwnd": 1, "title": "", "class": "UAC_InputIndicatorOverlayWnd", "visible": True, "enabled": True,
         "owner": 0, "rect": [0, 0, 0, 0], "controls": []},
        {"hwnd": 2, "title": "", "class": "UAC Input Indicator", "visible": True, "enabled": True,
         "owner": 0, "rect": [1488, 912, 1488, 912],
         "controls": [{"hwnd": 3, "class": "DirectUIHWND", "text": "", "id": 0, "visible": True, "enabled": True}]},
        {"hwnd": 4, "title": "VCDS Release 26.3.0: Main Screen", "class": "#32770", "visible": True, "enabled": True,
         "owner": 0, "rect": [0, 0, 700, 500], "controls": []},
    ]
    monkeypatch.setattr(s, "_fetch_windows_with_controls", lambda: raw)
    screens = s.snapshot().screens
    assert len(screens) == 1 and screens[0].screen_id == "main", screens


def test_windows_elevation_mismatch_reports_clear_error(monkeypatch):
    import ctypes
    from vcds_bridge import procs as sess_mod

    class _FakeK32:
        def OpenProcess(self, access, inherit, pid):
            return 0

    monkeypatch.setattr(sess_mod.os, "name", "nt")
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, use_last_error=False: _FakeK32(), raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    with pytest.raises(BridgeError) as e:
        sess_mod._check_windows_elevation(1234)
    assert e.value.code == "access_denied" and "Administrator" in e.value.message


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
        stuck = hp._proc
        with pytest.raises(BridgeError) as e_to:
            hp.call("slow_read", timeout=0.15)
        assert e_to.value.code == "timeout"
        assert not hp.alive and hp._proc is None  # a killed helper is forgotten, not left half-open
        assert stuck.stdin.closed and stuck.stdout.closed and stuck.stderr.closed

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
        if calls["n"] >= 1:  # changes reopens only to verify after the commit: that reopen times out
            raise BridgeError("timeout", "reopen timed out")
        return orig_open(sess, address)

    from vcds_bridge import changes
    monkeypatch.setattr(changes, "open_module", fail_reopen)
    r = b.handle("change", {"action": "execute", "plan_id": plan["plan"]["plan_id"], "user_confirmed": True})
    assert not r["ok"] and r["error"] == "unknown_outcome" and r.get("committed") is True, r


def test_can_bus_cooldown_prevents_retry_storm_after_no_communication(make_bridge, monkeypatch):
    b = make_bridge()
    monkeypatch.setattr(config, "PACE", 0.2)
    from vcds_bridge import nav
    monkeypatch.setattr(nav, "MODULE_COOLDOWN_S", 5.0)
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
