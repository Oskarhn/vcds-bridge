"""A long call must not be lost to a client that cancels tool calls after ~60 s (Claude Desktop)."""
from __future__ import annotations

import threading

import pytest

from vcds_bridge import mcp_server


@pytest.fixture
def slow(monkeypatch):
    gate = threading.Event()
    calls = []

    def fake(op, **args):
        calls.append(op)
        if op == "autoscan":
            gate.wait(5)
        return {"ok": True, "op": op}

    monkeypatch.setattr(mcp_server, "_call", fake)
    monkeypatch.setattr(mcp_server, "_jobs", {})
    monkeypatch.setattr(mcp_server, "_last_next_step", None)
    monkeypatch.setattr(mcp_server, "REPLY_S", 0.2)
    yield gate, calls
    gate.set()


def test_a_long_call_answers_with_a_job_and_status_collects_the_result(slow):
    gate, _ = slow
    first = mcp_server.vcds_autoscan()
    assert first["still_running"] == "autoscan" and "vcds_status(job=" in first["next_step"]
    again = mcp_server.vcds_status(job=first["job"])
    assert again["still_running"] == "autoscan"
    gate.set()
    assert mcp_server.vcds_status(job=first["job"]) == {"ok": True, "op": "autoscan"}
    assert mcp_server.vcds_status(job=first["job"])["error"] == "bad_request"  # handed out once


def test_nothing_else_starts_while_a_job_runs_but_stop_and_status_do(slow):
    gate, calls = slow
    job = mcp_server.vcds_autoscan()["job"]
    busy = mcp_server.vcds_module(action="faults", address="01")
    assert busy["error"] == "job_running" and busy["job"] == job and busy["next_step"]
    assert "module" not in calls  # refused, not queued to run later unseen
    assert mcp_server.vcds_status()["op"] == "status"
    gate.set()
    mcp_server.vcds_status(job=job)
    assert mcp_server.vcds_module(action="faults", address="01")["op"] == "module"


def test_a_quick_call_answers_directly(slow):
    assert mcp_server.vcds_port_test() == {"ok": True, "op": "port_test"}
    assert mcp_server._jobs == {}


def test_reply_s_zero_waits_for_the_call(slow, monkeypatch):
    gate, _ = slow
    monkeypatch.setattr(mcp_server, "REPLY_S", 0)
    threading.Timer(0.3, gate.set).start()
    assert mcp_server.vcds_autoscan() == {"ok": True, "op": "autoscan"}


def test_two_calls_at_once_start_only_one(slow):
    gate, calls = slow
    answers = []
    threads = [threading.Thread(target=lambda: answers.append(mcp_server.vcds_autoscan())) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert calls.count("autoscan") == 1
    assert sorted(a.get("error", "running") for a in answers) == ["job_running", "running"]


def test_a_finished_job_nobody_collected_still_blocks_and_status_names_it(slow):
    gate, calls = slow
    job = mcp_server.vcds_autoscan()["job"]
    gate.set()
    mcp_server._jobs[job][0].join()
    busy = mcp_server.vcds_module(action="faults", address="01")
    assert busy["error"] == "job_running" and "done" in busy["message"] and "module" not in calls
    assert mcp_server.vcds_status()["jobs"] == {job: {"op": "autoscan", "done": True}}
    assert mcp_server.vcds_status(job=job) == {"ok": True, "op": "autoscan"}
    assert "jobs" not in mcp_server.vcds_status()


def test_stop_drops_jobs_and_hands_over_what_was_not_collected(slow, monkeypatch):
    gate, _ = slow
    job = mcp_server.vcds_autoscan()["job"]
    gate.set()
    mcp_server._jobs[job][0].join()
    real = mcp_server._call
    monkeypatch.setattr(mcp_server, "_call", lambda op, **a: {"ok": True, "stopped": True} if op == "stop" else real(op, **a))
    res = mcp_server.vcds_session(action="stop")
    assert res["uncollected"] == {job: {"ok": True, "op": "autoscan"}} and mcp_server._jobs == {}


def test_stop_names_a_call_it_cut_off_so_its_outcome_is_not_assumed(slow, monkeypatch):
    # Audit F20: a running call vanished on stop; if it was a write, nobody learned its outcome was unknown.
    gate, _ = slow
    mcp_server.vcds_autoscan()  # still running: the gate is closed
    real = mcp_server._call
    monkeypatch.setattr(mcp_server, "_call", lambda op, **a: {"ok": True, "stopped": True} if op == "stop" else real(op, **a))
    res = mcp_server.vcds_session(action="stop")
    gate.set()
    assert res["cut_off"] == ["autoscan"] and "unknown" in res["cut_off_note"] and mcp_server._jobs == {}


def test_a_running_job_says_what_it_is_doing(slow, monkeypatch):
    gate, _ = slow
    real = mcp_server._call
    monkeypatch.setattr(mcp_server, "_call", lambda op, **a: {"ok": False, "progress": "Auto-Scan running: 12 lines"}
                        if op == "status" else real(op, **a))
    first = mcp_server.vcds_autoscan()
    assert first["still_running"] == "autoscan" and first["progress"] == "Auto-Scan running: 12 lines"


def test_a_wedged_daemon_does_not_hold_the_still_running_reply(monkeypatch):
    # The progress lookup asks the daemon; if it never answers, the reply still goes out.
    import time
    from vcds_bridge import mcp_server
    monkeypatch.setattr(mcp_server, "PROGRESS_LOOKUP_S", 0.2)
    monkeypatch.setattr(mcp_server, "_call", lambda op, **a: time.sleep(5) or {"progress": "late"})
    t0 = time.monotonic()
    assert mcp_server._progress_of_running_call() is None
    assert time.monotonic() - t0 < 2
