"""What a user who has never used a PC might do to the bridge, and how it heals. Found live on Windows 11
(2026-12-08); the settings and file tests run anywhere, the daemon tests use the simulator backend.

Before the fixes: a typo in VCDS_BRIDGE_PACE, a config.json with a syntax error, a BOM (Notepad) or an unknown
drive in runs_dir each stopped the daemon from starting (20 s wait, then a wrong "helper" error); a number where
text belongs gave internal_error; vcds_exe pointing at notepad started Notepad and waited 60 s; deleting the key
file while the daemon ran orphaned VCDS; one program that connected to the pipe and stayed silent blocked every
client; and a minimised VCDS gave a screenshot of its title bar.
"""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from vcds_bridge import config, wire
from vcds_bridge.daemon import DaemonClient

BIN = Path(sys.executable).parent
PIPE_PREFIX = "\\\\.\\pipe\\"


# ------------------------------------------------------------------ settings
@pytest.fixture
def cfg_file(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    p = config._config_file()
    if os.name == "nt":
        p = tmp_path / "appdata" / "vcds-bridge" / "config.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("VCDS_BRIDGE_RUNS_DIR", str(tmp_path / "runs"))
    return p


def test_a_typo_in_a_number_setting_falls_back_to_the_default(monkeypatch):
    for bad in ("abc", "", "-3", "nan"):
        monkeypatch.setenv("VCDS_BRIDGE_PACE", bad)
        assert config.env_float("VCDS_BRIDGE_PACE", 1.0) == 1.0
    monkeypatch.setenv("VCDS_BRIDGE_PACE", "0.5")
    assert config.env_float("VCDS_BRIDGE_PACE", 1.0) == 0.5


def test_broken_config_is_kept_aside_and_the_bridge_starts(cfg_file):
    cfg_file.write_text('{ "vcds_exe": "C:\\Ross-Tech\\VCDS\\VCDS.EXE", ', encoding="utf-8")
    cfg = config.load_config()
    aside = cfg_file.with_name("config.broken.json")
    assert aside.exists() and not cfg_file.exists()
    assert "not valid JSON" in cfg.warnings[0] and str(aside) in cfg.warnings[0]
    assert config.load_config().warnings == []  # the next start is clean


def test_config_saved_by_notepad_with_a_bom_is_read(cfg_file):
    cfg_file.write_bytes(b"\xef\xbb\xbf" + json.dumps({"visible": True}).encode())
    cfg = config.load_config()
    assert cfg.visible is True and cfg.warnings == []


def test_values_of_the_wrong_kind_are_skipped_with_a_warning(cfg_file):
    cfg_file.write_text(json.dumps({"vcds_exe": 42, "visible": "yes please", "wine_audio": "on",
                                    "my_note": "kept"}), encoding="utf-8")
    cfg = config.load_config()
    assert cfg.wine_audio is True and cfg.visible is True  # the default
    assert any("vcds_exe=42" in w for w in cfg.warnings) and any("visible=" in w for w in cfg.warnings)
    assert json.loads(cfg_file.read_text())["my_note"] == "kept"  # the user's file is not rewritten


def test_a_runs_folder_that_cannot_be_made_falls_back(cfg_file, tmp_path, monkeypatch):
    blocker = tmp_path / "a-file"
    blocker.write_text("x")
    monkeypatch.setenv("VCDS_BRIDGE_RUNS_DIR", str(blocker / "runs"))  # a folder inside a file cannot exist
    cfg = config.load_config()
    assert Path(cfg.runs_dir).is_dir() and "cannot be used" in cfg.warnings[0]


@pytest.mark.skipif(os.name != "nt", reason="VCDS paths are checked on Windows")
def test_another_program_is_never_started_in_place_of_vcds(cfg_file, monkeypatch, tmp_path):
    real = tmp_path / "Ross-Tech" / "VCDS" / "VCDS.EXE"
    real.parent.mkdir(parents=True)
    real.write_bytes(b"MZ")
    monkeypatch.setattr(config, "_find_windows_vcds_exe", lambda: str(real))
    cfg_file.write_text(json.dumps({"vcds_exe": r"C:\Windows\notepad.exe"}), encoding="utf-8")
    cfg = config.load_config()
    assert cfg.vcds_exe == str(real) and "is not VCDS" in cfg.warnings[0]
    monkeypatch.setenv("VCDS_BRIDGE_VCDS_EXE", r"D:\nothing\VCDS.EXE")
    cfg = config.load_config()
    assert cfg.vcds_exe == str(real) and "does not exist" in cfg.warnings[-1]


def test_start_reports_what_was_wrong_with_the_settings(make_bridge):
    b = make_bridge()
    b.cfg.warnings = ["config.json: visible='yes please' is not true/false; ignored"]
    b.handle("stop", {})
    assert b.handle("start", {})["config_warnings"] == b.cfg.warnings


# ------------------------------------------------------------- the key check
class _Pipe:
    """One end of an in-memory connection."""

    def __init__(self, inbox, outbox):
        self.inbox, self.outbox = inbox, outbox

    def send_bytes(self, b):
        self.outbox.append(b)

    def recv_bytes(self, maxlength=None):
        deadline = time.monotonic() + 5
        while not self.inbox:
            if time.monotonic() > deadline:
                raise EOFError
            time.sleep(0.001)
        return self.inbox.pop(0)


def _handshake(server_key, client_key):
    a, b = [], []
    server, client = _Pipe(a, b), _Pipe(b, a)
    errors = {}

    def run_server():
        try:
            wire.server_handshake(server, server_key)
        except (wire.AuthError, EOFError) as e:
            errors["server"] = e
    t = threading.Thread(target=run_server)
    t.start()
    try:
        wire.client_handshake(client, client_key)
    except (wire.AuthError, EOFError) as e:
        errors["client"] = e
    t.join(10)
    return errors


def test_key_check_passes_with_the_same_key_and_fails_with_another():
    assert _handshake(b"k" * 32, b"k" * 32) == {}
    errors = _handshake(b"k" * 32, b"x" * 32)
    assert isinstance(errors.get("client"), wire.AuthError) and "server" in errors


def test_client_refuses_something_that_is_not_the_daemon():
    a, b = [b"HELLO I AM SOMETHING ELSE"], []
    with pytest.raises(wire.AuthError):
        wire.client_handshake(_Pipe(a, b), b"k" * 32)


# --------------------------------------------------------- daemon and files
@pytest.fixture
def sim_env(tmp_path, monkeypatch):
    env = {"VCDS_BRIDGE_BACKEND": "sim", "VCDS_BRIDGE_RUNS_DIR": str(tmp_path / "runs"), "VCDS_BRIDGE_PACE": "0",
           "XDG_STATE_HOME": str(tmp_path / "state"), "LOCALAPPDATA": str(tmp_path / "state")}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    yield {**os.environ, **env}
    subprocess.run([BIN / "vcds-bridge", "daemon", "stop", "--force"], env={**os.environ, **env}, capture_output=True)


def cli(env, *args):
    r = subprocess.run([BIN / "vcds-bridge", *args], env=env, capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout), r.returncode


def test_a_silent_program_on_the_pipe_does_not_hold_up_other_clients(sim_env):
    from vcds_bridge import daemon
    first = DaemonClient("first")
    assert first.call("status")["ok"]
    silent = wire.connect(daemon.address())  # connects, never answers the key check
    try:
        t = time.monotonic()
        out, rc = cli(sim_env, "lease")
        assert rc == 0 and out["ok"] and time.monotonic() - t < 4
    finally:
        silent.close()
        first.close()


def test_daemon_puts_back_a_deleted_or_damaged_key(sim_env):
    from vcds_bridge import daemon
    c = DaemonClient("keeper")
    assert c.call("start")["ok"]
    key = daemon.key_path().read_bytes()
    daemon.key_path().unlink()
    out, rc = cli(sim_env, "inspect")  # waits for the daemon to write it back instead of making a new one
    assert rc == 0 and out["ok"] and daemon.key_path().read_bytes() == key
    daemon.key_path().write_bytes(b"hello")
    out, rc = cli(sim_env, "status")
    assert out["ok"] and out["session"] and daemon.key_path().read_bytes() == key
    daemon.pid_path().unlink()
    deadline = time.monotonic() + 10
    while not daemon.pid_path().exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert daemon.pid_path().exists()
    c.close()


def test_daemon_log_is_rotated_when_it_grows(tmp_path):
    from vcds_bridge import daemon
    log = tmp_path / "daemon.log"
    log.write_bytes(b"x" * (daemon.LOG_MAX_BYTES + 1))
    daemon._rotate_log(log)
    assert not log.exists() and (tmp_path / "daemon.log.1").stat().st_size > daemon.LOG_MAX_BYTES
    log.write_text("small")
    daemon._rotate_log(log)
    assert log.read_text() == "small"


def test_a_daemon_that_dies_while_starting_is_reported_at_once(sim_env, monkeypatch, tmp_path):
    # The user fixed the endpoint by hand to a name another program holds: the daemon cannot start. Before,
    # the client waited 20 s and blamed the helper.
    from multiprocessing.connection import Listener
    name = PIPE_PREFIX + "vcds-bridge-test-taken" if os.name == "nt" else str(tmp_path / "taken.sock")
    other = Listener(name, authkey=b"o" * 32)
    try:
        t = time.monotonic()
        out, rc = cli({**sim_env, "VCDS_BRIDGE_ENDPOINT": name}, "inspect")
    finally:
        other.close()
    assert rc == 2 and out["error"] == "daemon_failed" and time.monotonic() - t < 15
    assert any("taken by another program" in line for line in out["log_tail"])


# ----------------------------------------------------------------------- CLI
def test_cli_argument_mistakes_come_back_as_json(sim_env):
    out, rc = cli(sim_env, "make-coffee")
    assert rc == 2 and out["error"] == "bad_request" and "invalid choice" in out["message"]
    out, rc = cli(sim_env, "module", "open", "--adress", "01")
    assert rc == 2 and out["error"] == "bad_request" and "--adress" in out["message"] and out["usage"]


def test_cli_takes_ref_and_address_the_way_the_mcp_tools_name_them():
    from vcds_bridge.cli import build_parser, to_request
    p = build_parser()
    assert to_request(p.parse_args(["read", "--ref", "w1.c2"]))[1]["ref"] == "w1.c2"
    assert to_request(p.parse_args(["module", "open", "--address", "17"]))[1]["address"] == "17"
    assert to_request(p.parse_args(["clear-codes", "--address", "53"]))[1]["address"] == "53"
    assert to_request(p.parse_args(["act", "click", "--ref", "w1.c3"]))[1]["ref"] == "w1.c3"
    from vcds_bridge.errors import BridgeError
    with pytest.raises(BridgeError):
        to_request(p.parse_args(["module", "open", "01", "--address", "02"]))
    with pytest.raises(BridgeError):
        to_request(p.parse_args(["read"]))


@pytest.mark.skipif(os.name != "nt", reason="Windows windows")
def test_minimised_check_is_safe_on_any_handle():
    from vcds_bridge import winproc
    assert winproc.is_minimized(0) is False


def test_the_daemon_takes_json_only_and_never_unpickles(sim_env, tmp_path):
    # A pickle that would create a file if it were ever loaded. The daemon answers bad_request instead.
    import pickle

    from vcds_bridge import daemon
    flag = tmp_path / "pwned"

    class Boom:
        def __reduce__(self):
            return (open, (str(flag), "w"))
    c = DaemonClient("json-only")
    try:
        c.conn.send_bytes(pickle.dumps(Boom()))
        assert c.conn.recv()["error"] == "bad_request" and not flag.exists()
        c.conn.send_bytes(b'["op", "status"]')
        assert c.conn.recv()["error"] == "bad_request"
        assert c.call("status")["ok"]  # the same connection still works
        assert daemon.address()
    finally:
        c.close()


@pytest.mark.skipif(not hasattr(__import__("socket"), "AF_UNIX") or os.name == "nt", reason="Unix sockets")
def test_a_socket_file_in_use_or_a_plain_file_is_never_deleted(tmp_path):
    import socket

    from vcds_bridge import daemon
    live = str(tmp_path / "live.sock")
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(live)
    srv.listen()
    with pytest.raises(OSError):
        daemon._remove_stale_socket(live)
    assert os.path.exists(live)
    srv.close()  # the owner died; the file stays behind
    daemon._remove_stale_socket(live)
    assert not os.path.exists(live)
    plain = tmp_path / "notes.sock"
    plain.write_text("mine")
    with pytest.raises(OSError):
        daemon._remove_stale_socket(str(plain))
    assert plain.read_text() == "mine"


def test_an_oversized_request_costs_that_connection_only(sim_env):
    big = DaemonClient("too-big")
    try:
        with pytest.raises((EOFError, OSError)):  # the daemon hangs up; Windows may say so already on the write
            big.conn.send_bytes(b"[" * (wire.MAX_REQUEST + 10))
            big.conn.recv()
    finally:
        big.close()
    other = DaemonClient("after")
    try:
        assert other.call("status")["ok"]
    finally:
        other.close()


def test_a_flood_of_silent_connections_is_dropped_and_clients_get_back_in(sim_env):
    from vcds_bridge import daemon
    first = DaemonClient("first")
    assert first.call("status")["ok"]
    silent = []
    try:
        for _ in range(daemon.MAX_CONNECTIONS + 8):  # more than the daemon serves at once, all saying nothing
            try:
                silent.append(wire.connect(daemon.address()))
            except OSError:
                break
        assert first.call("status")["ok"]  # an existing client keeps its connection
        time.sleep(daemon.AUTH_TIMEOUT_S + 1.5)  # the silent ones are dropped after the key-check timeout
        late = DaemonClient("late")
        try:
            assert late.call("status")["ok"]
        finally:
            late.close()
    finally:
        for c in silent:
            c.close()
        first.close()
