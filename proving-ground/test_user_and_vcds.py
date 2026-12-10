"""The user and a VCDS they cannot see: opening VCDS during a hidden session, and notices when long jobs end.

Seen live on Windows 11 + VCDS 26.9.0 (2026-12-07): with VCDS hidden on the bridge's desktop, starting VCDS from
the Start menu showed nothing. VCDS runs one copy at a time; the second copy exited after 0.47 s with code 0.
Everything here except the last two tests runs on the simulator.
"""
import os
import time

import pytest

from vcds_bridge import bridge as bridge_mod
from vcds_bridge import notify
from vcds_bridge.watch import OpenWatcher


class Procs:
    """A fake process table for the watcher."""

    def __init__(self, **names):
        self.names = {int(k[1:]): v for k, v in names.items()}

    def pids(self):
        return set(self.names)

    def name(self, pid):
        return self.names.get(pid, "")


def test_watcher_reports_a_new_vcds_but_not_ours_or_other_programs():
    procs = Procs(p10="VCDS.EXE", p11="explorer.exe")
    seen = []
    w = OpenWatcher(10, seen.append, all_pids=procs.pids, exe_name=procs.name, quiet_s=0)
    procs.names[12] = "chrome.exe"
    assert w.check() is None
    procs.names[13] = "vcds.exe"  # names come in any case
    assert w.check() == 13 and seen == [13]
    del procs.names[13]
    assert w.check() is None and seen == [13]


def test_watcher_with_a_full_path_ignores_other_programs_called_vcds_exe():
    # Live 2026-12-08: the test suite's dummy VCDS.EXE in a temp folder was taken for the user opening VCDS.
    procs = Procs(p10=r"C:\Ross-Tech\VCDS\VCDS.EXE")
    seen = []
    w = OpenWatcher(10, seen.append, all_pids=procs.pids, exe_name=procs.name, exe="C:/Ross-Tech/VCDS/VCDS.EXE",
                    quiet_s=0)
    procs.names[12] = r"C:\Users\x\AppData\Local\Temp\pytest-1\VCDS.EXE"
    assert w.check() is None and seen == []
    procs.names[13] = r"c:\ross-tech\vcds\vcds.exe"
    assert w.check() == 13 and seen == [13]


def test_watcher_gives_one_notice_for_a_double_click():
    procs = Procs(p10="VCDS.EXE")
    seen = []
    w = OpenWatcher(10, seen.append, all_pids=procs.pids, exe_name=procs.name, quiet_s=60)
    procs.names[20] = "VCDS.EXE"
    w.check()
    procs.names[21] = "VCDS.EXE"
    w.check()
    assert seen == [20]


def test_watcher_thread_starts_and_stops_cleanly():
    procs = Procs(p10="VCDS.EXE")
    seen = []
    w = OpenWatcher(10, seen.append, all_pids=procs.pids, exe_name=procs.name, poll_s=0.01, quiet_s=0).start()
    procs.names[30] = "VCDS.EXE"
    for _ in range(200):
        if seen:
            break
        time.sleep(0.01)
    w.stop()
    assert seen == [30] and not w._thread.is_alive()


@pytest.fixture
def notices(monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "notify", lambda title, text, open_path=None: sent.append((title, text)) or True)
    return sent


def _hidden_and_ours(b, idle=True):
    b.session.visible, b.session.started_by_us = False, True
    if idle:
        b.lease, b._last_act = None, float("-inf")


def test_idle_bridge_shows_vcds_and_hands_it_to_the_user(make_bridge, notices):
    b = make_bridge()
    _hidden_and_ours(b)
    old = b.session
    b.lease = None
    assert b.user_opened_vcds(old) is True
    assert b.session is not old and b.session.visible and not b.session.started_by_us  # stop leaves it open
    assert b.session.focus_back is False
    assert notices[0][0] == "VCDS is on your screen"
    r = b.handle("inspect", {})
    assert r["user_activity"]["user_opened_vcds"] and r["user_activity"]["shown"]
    assert "user_activity" not in b.handle("inspect", {})  # told once


def test_busy_agent_keeps_vcds_hidden_and_both_are_told(make_bridge, notices):
    b = make_bridge()
    _hidden_and_ours(b)
    old = b.session
    b.handle("inspect", {}, client="agent-1")  # the agent holds the lease: it is mid-task
    assert b.user_opened_vcds(old) is False
    assert b.session is old and not old.visible
    assert notices == [("VCDS is busy with your AI agent",
                        "It runs out of sight while the agent works. Ask the agent to show it, or wait until it is done.")]
    note = b.handle("inspect", {}, client="agent-1")["user_activity"]
    assert note["shown"] is False and "visible=true" in note["note"]


def test_a_cli_agent_between_commands_counts_as_busy(make_bridge, notices):
    # Seen live: the CLI lets go of its lease when each command exits, so the bridge looked idle mid-task.
    b = make_bridge()
    b.handle("inspect", {}, client="cli-1")
    b.lease = None  # every CLI command has exited, and with it its lease
    _hidden_and_ours(b, idle=False)
    old = b.session
    assert b.user_opened_vcds(old) is False and b.session is old


def test_vcds_off_the_main_screen_is_not_pulled_away_from_the_agent(make_bridge, notices):
    b = make_bridge()
    assert b.handle("act", {"action": "click", "selector": {"text": "Options", "screen": "main"}})["ok"]
    _hidden_and_ours(b)
    old = b.session
    b.lease = None
    assert b.user_opened_vcds(old) is False and b.session is old


def test_a_failed_reopen_tells_the_user_to_open_vcds_themselves(make_bridge, notices, monkeypatch):
    b = make_bridge()
    _hidden_and_ours(b)
    b.lease = None

    def broken_start(self, visible=False, timeout=60):
        raise OSError("CreateProcess failed")
    monkeypatch.setattr(bridge_mod.Session, "start", broken_start)
    assert b.user_opened_vcds(b.session) is False
    assert b.session is None and notices[0][0] == "Open VCDS again"


def test_a_long_job_with_vcds_hidden_ends_with_a_notice(make_bridge, notices, monkeypatch):
    b = make_bridge()
    monkeypatch.setattr(bridge_mod, "LONG_OP_S", 0.0)
    b.session.visible = False
    scan = b.handle("autoscan", {})
    assert scan["ok"]
    # Only the Windows toast opens what it names; elsewhere a click does nothing, so it does not offer one.
    said = "Click to open the report." if os.name == "nt" else "Your AI agent has the result."
    assert notices == [("Auto-Scan done", said)]
    b.session.visible = True  # the user is watching: no notice needed
    b.handle("autoscan", {})
    assert len(notices) == 1


def test_short_jobs_and_reads_of_the_screen_give_no_notice(make_bridge, notices):
    b = make_bridge()
    b.session.visible = False
    b.handle("autoscan", {})
    b.handle("inspect", {})
    assert notices == []


def test_notices_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("VCDS_BRIDGE_NOTIFY", "0")
    called = []
    monkeypatch.setattr(notify.subprocess, "Popen", lambda *a, **k: called.append(a))
    assert notify.notify("t", "x") is False and called == []


def test_notice_text_never_reaches_the_command_line(monkeypatch):
    # Title and text come from the bridge, but keep them out of the script so no text can change it.
    monkeypatch.setenv("VCDS_BRIDGE_NOTIFY", "1")
    evil = "x\"); Remove-Item C:\\ -Recurse; (\""
    cmd = notify.command("VCDS", evil)
    if cmd is None:
        pytest.skip("no notifier on this PC")
    argv, env = cmd
    if os.name == "nt":
        assert evil not in " ".join(argv) and env["VCDS_BRIDGE_TOAST_TEXT"] == evil
        assert "SecurityElement]::Escape" in argv[-1] and "silent='true'" in argv[-1]
    else:
        assert argv[-1] == evil  # notify-send takes it as one argument, no shell


@pytest.mark.skipif(os.name != "nt", reason="Windows process table")
def test_process_ids_and_names_come_from_windows_cheaply():
    import sys
    from vcds_bridge import winproc
    t = time.perf_counter()
    pids = winproc.all_pids()
    assert time.perf_counter() - t < 0.05
    assert os.getpid() in pids
    assert winproc.exe_name(os.getpid()).lower() == os.path.basename(sys.executable).lower()
    assert winproc.exe_name(0) == ""


@pytest.mark.skipif(os.name != "nt", reason="Windows desktops")
def test_each_bridge_install_has_its_own_hidden_desktop(monkeypatch, tmp_path):
    from vcds_bridge import winproc
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "a"))
    a = winproc.desktop_name()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "b"))
    assert winproc.desktop_name() != a and a.startswith("vcds-bridge-")


@pytest.mark.skipif(os.name != "nt", reason="Windows toast; pathlib cannot pretend to be Windows elsewhere")
def test_a_notice_opens_the_report_when_clicked(tmp_path):
    # Live 2026-12-08: clicking a notice did nothing.
    page = tmp_path / "report.html"
    page.write_text("x")
    _, env = notify.command("Auto-Scan done", "Click to open the report.", open_path=str(page))
    assert env["VCDS_BRIDGE_TOAST_OPEN"] == page.resolve().as_uri()
    _, env = notify.command("t", "x", open_path=str(tmp_path / "gone.html"))
    assert env["VCDS_BRIDGE_TOAST_OPEN"] == ""  # nothing to open: a plain notice


def test_an_op_that_replaces_the_session_logs_its_own_helper_calls(make_bridge, tmp_path):
    # Live 2026-12-08: show/hide/start replace the session; the old count was subtracted (-3670 helper calls).
    b = make_bridge()
    assert b.handle("module", {"action": "faults", "address": "01"})["ok"]
    logged = []

    class NewSession:
        helper_calls, vehicle, vcds_version, redact_vin, id, run_dir = 3, {}, "26.9.0", True, "new", tmp_path

        def log(self, event, **kw):
            logged.append((event, kw))

        def reset_busy_budget(self):
            pass

    def replace():
        b.session = NewSession()
        return {"ok": True}
    b.op_status = replace
    b.handle("status", {})
    assert [kw["helper_calls"] for ev, kw in logged if ev == "op"] == [3]


def test_status_does_not_call_the_car_connected_once_vcds_is_gone(make_bridge):
    b = make_bridge()
    assert b.handle("module", {"action": "faults", "address": "01"})["ok"]
    b.session.vehicle = {**b.session.vehicle, "state": "connected"}
    b.session.vcds_running = lambda: False
    st = b.handle("status", {})
    assert st["vcds_running"] is False and st["vehicle"]["state"] == "unknown", st


def test_a_plain_start_keeps_vcds_on_screen_when_the_user_asked_to_see_it(make_bridge):
    # Live 2026-12-10 (garage/pc-chaos.py): start with no arguments, as the agent calls it freely, closed the VCDS
    # the user was watching and opened it again out of sight.
    b = make_bridge()
    b.session.visible = b.session.started_by_us = True  # as after vcds_session(action="show") on Windows
    pid = b.session.pid
    r = b.handle("start", {})
    assert r.get("already_running") and b.session.visible and b.session.pid == pid, r
