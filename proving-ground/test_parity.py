"""CLI/MCP parity, address normalization, helper version enforcement, non-English UI detection, and repo hygiene."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from vcds_bridge.errors import BridgeError
from vcds_bridge.flows import _set_field, addr
from vcds_bridge.parsers import VIN_RE, parse_port_test, redact_license, redact_vins
from vcds_bridge.screens import Control, Screen, classify_window, control_risk, resolve


def test_address_normalization_accepts_common_formats_and_rejects_bad():
    for raw, want in [("53", "53"), ("0x53", "53"), (53, "53"), (" 53 ", "53"), ("5", "05"), ("4f", "4F"), (1, "01")]:
        assert addr(raw) == want
    for bad in ("", "   ", None, "G3", "-1"):
        with pytest.raises(BridgeError) as e:
            addr(bad)
        assert e.value.code == "bad_request"


def test_outdated_helper_version_is_rejected_on_bind(make_bridge, monkeypatch):
    b = make_bridge()
    orig = b.session.helper.call

    def old_bind(op, **kw):
        if op == "bind":
            return {"ok": True, "version": "0.5.0", "bound_pid": kw.get("pid", 1)}
        return orig(op, **kw)

    monkeypatch.setattr(b.session.helper, "call", old_bind)
    with pytest.raises(BridgeError) as e:
        b.session._bind(1)
    assert e.value.code == "helper_failed" and "0.5.0" in e.value.message


def test_non_english_vcds_ui_triggers_language_notice(make_bridge):
    b = make_bridge()
    de_main = Screen(hwnd=10, title="VCDS: Hauptbildschirm", screen_id="unknown", risk="unknown",
                     owner=0, enabled=True, modal_over=None,
                     controls=[Control(hwnd=1, window=10, cls="Button", text="Auswahl", id=1017,
                                       visible=True, enabled=True, rect=[0, 0, 80, 24], kind="push")])
    b.session.screens = [de_main]
    b.session.non_english_ui = True
    st = b.handle("status", {})
    assert st["ok"] and "language_notice" in st


def test_two_client_lease_conflict_blocks_second_client_writes(make_bridge):
    b = make_bridge()
    owner = b.lease["client"]
    assert b.handle("module", {"action": "open", "address": "53"}, client=owner)["ok"]
    r = b.handle("module", {"action": "open", "address": "01"}, client="client-b")
    assert not r["ok"] and r["error"] == "session_busy"
    assert b.handle("lease", {"action": "release"}, client=owner)["ok"]
    assert b.handle("module", {"action": "open", "address": "01"}, client="client-b")["ok"]


def test_no_real_vins_in_any_git_tracked_text_file():
    root = Path(__file__).resolve().parent.parent
    if not (root / ".git").exists():
        pytest.skip("not a git checkout (e.g. archive/sdist)")
    out = subprocess.check_output(["git", "-C", str(root), "ls-files"], text=True)
    leaks = []
    for rel in out.splitlines():
        p = root / rel
        if not p.is_file() or p.suffix.lower() in (".png", ".jpg", ".bmp", ".exe", ".lock"):
            continue
        text = p.read_text(errors="ignore")
        for m in VIN_RE.findall(text):
            if not m.endswith("000000") and "XXXXXXXX" not in m and m not in ("WAUZZZ4F05N012345", "0A1B2C3D4E5F60718"):
                leaks.append((rel, m))
    assert leaks == [], f"unredacted VIN(s) in git-tracked files: {leaks}"


def test_options_screen_gates_save_and_apply_as_write():
    opt = Screen(hwnd=20, title="VCDS: Program Options", screen_id="options", risk="config",
                 owner=0, enabled=True, modal_over=None, controls=[])
    def btn(txt):
        return Control(hwnd=1, window=20, cls="Button", text=txt, id=1,
                       visible=True, enabled=True, rect=[0, 0, 80, 24], kind="push")
    assert control_risk(opt, btn("Test")) == "navigate"
    assert control_risk(opt, btn("Cancel")) == "navigate"
    assert control_risk(opt, btn("Save")) == "write"
    assert control_risk(opt, btn("Apply")) == "write"


def test_lowercase_vin_and_always_on_license_redaction():
    # Lowercase VIN is redacted; mixed-case base64 token is not a VIN.
    s = "vin=wvwzzz3czce000000 tok=eWgv2Svx4DRUeuDEn serial=abc123-def456-1234-5678-90ab-cdef Registered to: Test User"
    masked = redact_vins(s)
    assert "wvwzzz3czce000000" not in masked
    assert "eWgv2Svx4DRUeuDEn" in masked
    assert "abc123-def456" not in masked
    assert "Test User" not in masked
    # Even when VIN display is enabled (show_vin), license serial & owner PII stay redacted.
    lic_only = redact_license(s)
    assert "wvwzzz3czce000000" in lic_only
    assert "abc123-def456" not in lic_only
    assert "Test User" not in lic_only


def test_set_field_fails_closed_on_context_hint_miss(make_bridge):
    b = make_bridge()
    e1 = Control(hwnd=101, window=30, cls="Edit", text="12345", id=1,
                 visible=True, enabled=True, rect=[10, 10, 100, 30], kind="edit", context="Workshop Code")
    scr = Screen(hwnd=30, title="VCDS: Recode Module", screen_id="coding", risk="write",
                 owner=0, enabled=True, modal_over=None, controls=[e1])
    b.session.screens = [scr]
    with pytest.raises(BridgeError) as e:
        _set_field(b.session, "coding", "0000173", context_hint="new coding", fresh=True)
    assert e.value.code == "not_found"


def test_revalidate_rejects_stale_snapshot_id_and_op_read_bounds(make_bridge):
    b = make_bridge()
    b.session.snapshot()
    s = b.session.active()
    btn = next(c for c in s.controls if c.kind == "push")
    with pytest.raises(BridgeError) as e:
        b.session.revalidate(btn.ref, snapshot_id=b.session.generation - 1, fresh=True)
    assert e.value.code == "stale_view"

    for bad in ({"offset": -1}, {"limit": 0}, {"limit": 2001}, {"offset": True}, {"limit": False}):
        r = b.handle("read", {"ref": btn.ref, **bad})
        assert not r["ok"] and r["error"] == "bad_request", (bad, r)


def test_op_stop_clears_approval_book(make_bridge):
    b = make_bridge()
    plan = b.handle("change", {"action": "prepare", "kind": "coding", "module": "53",
                               "params": {"new_coding": "0000173"}})
    assert plan["ok"] and b.book.plans
    assert b.handle("stop", {})["ok"]
    assert not b.book.plans


def test_hostile_input_fuzz_never_triggers_internal_error(make_bridge):
    b = make_bridge()
    evil = [
        ("events", {"last": "fifty"}),
        ("events", {"last": 0}),
        ("events", {"last": True}),
        ("lease", {"action": "steal"}),
        ("autoscan", {"timeout": -1}),
        ("autoscan", {"timeout": True}),
        ("artifact", {"path": 123}),
        ("artifact", {"path": "/etc/passwd", "offset": True}),
        ("module", {"action": "open", "address": True}),
        ("clear_codes", {"address": "01", "user_confirmed": "true"}),
    ]
    for op, args in evil:
        r = b.handle(op, args)
        assert not r["ok"] and r["error"] != "internal_error", (op, args, r)


def test_stop_force_unblocks_when_lock_is_wedged(make_bridge, monkeypatch):
    b = make_bridge()
    owner = b.lease["client"]

    class _InstantLock:
        def acquire(self, timeout=None):
            return False

        def release(self):
            pass

    monkeypatch.setattr(b, "lock", _InstantLock())
    # Another client still gets session_busy while the owner's lease is active.
    r_other = b.handle("stop", {}, client="intruder")
    assert not r_other["ok"] and r_other["error"] == "session_busy"
    # The lease owner can force-stop immediately instead of waiting 30 minutes.
    r_owner = b.handle("stop", {}, client=owner)
    assert r_owner["ok"] and r_owner.get("stopped") is True and r_owner.get("forced") is True
    assert b.session is None and b.lease is None


def test_in_flight_op_protected_and_stopped_session_never_restarts_helper(make_bridge, monkeypatch):
    b = make_bridge()
    owner = b.lease["client"]
    sess = b.session
    b._in_flight_client = owner
    # Expire the lease TTL while an op is still in flight: another client MUST be rejected.
    b.lease["expires"] = 0.0

    class _InstantLock:
        def acquire(self, timeout=None):
            return False

        def release(self):
            pass

    monkeypatch.setattr(b, "lock", _InstantLock())
    r_other = b.handle("stop", {}, client="intruder")
    assert not r_other["ok"] and r_other["error"] == "session_busy"
    assert b.session is sess

    # Once stopped, ensure_helper() must NEVER revive the helper process.
    sess.stop(force=True)
    with pytest.raises(BridgeError) as e:
        sess.ensure_helper()
    assert e.value.code == "no_session"


def test_release_lease_never_blocks_on_bridge_lock(make_bridge, monkeypatch):
    b = make_bridge()
    owner = b.lease["client"]

    class _DeadlockIfTouched:
        def acquire(self, *a, **kw):
            raise AssertionError("release_lease must not acquire bridge.lock")

        def __enter__(self):
            raise AssertionError("release_lease must not acquire bridge.lock")

        def __exit__(self, *a):
            pass

    monkeypatch.setattr(b, "lock", _DeadlockIfTouched())
    b.release_lease(owner)
    assert b.lease is None


def test_status_poll_does_not_invalidate_other_clients_snapshot_id(make_bridge):
    b = make_bridge()
    owner = b.lease["client"]
    view = b.handle("inspect", {"include_static": False}, client=owner)
    sid = view["snapshot_id"]
    btn = next(c for c in view["screens"][0]["controls"] if c["kind"] == "push" and c["text"] == "Select")
    # Another client polls status: must NOT bump generation or cause stale_view.
    assert b.handle("status", {}, client="monitor")["ok"]
    res = b.handle("act", {"action": "click", "ref": btn["ref"], "snapshot_id": sid}, client=owner)
    assert res["ok"], res


def test_dict_key_redaction_and_private_run_dir_and_strict_addr(make_bridge):
    import os
    from vcds_bridge.parsers import parse_faults
    b = make_bridge()
    if os.name != "nt":
        assert (b.session.run_dir.stat().st_mode & 0o077) == 0
    masked = redact_vins({"WVWZZZ3CZCE000000": "ok"})
    assert "WVWZZZ3CZCE000000" not in next(iter(masked.keys()))
    for bad in ("7FF", "08123", "123"):
        with pytest.raises(BridgeError) as e:
            addr(bad)
        assert e.value.code == "bad_request"
    assert addr("8123") == "8123"
    fc = parse_faults("1 Fault Found:\n00257/P0101/000 - Mass Air Flow Sensor\n")
    assert fc["parsed_count"] == 1 and fc["faults"][0]["code"] == "00257/P0101/000"


def test_real_concurrent_emergency_stop_semantics(make_bridge, monkeypatch):
    """Real multi-threaded proofs for R6-1 (unknown_outcome), R6-2 (stop during start), R6-3 (RO inversion)."""
    import threading
    from vcds_bridge.bridge import Bridge
    from vcds_bridge.config import Config
    from vcds_bridge.approval import ScriptedApprover

    # R6-1: Emergency stop mid-write must return unknown_outcome (not helper_failed).
    b = make_bridge()
    owner = b.lease["client"]
    entered, release = threading.Event(), threading.Event()
    orig_call = b.session.helper.call

    def slow_click(op, **kw):
        if op == "click":
            entered.set()
            release.wait(timeout=10)
            raise BridgeError("helper_failed", "helper exited")
        return orig_call(op, **kw)

    monkeypatch.setattr(b.session.helper, "call", slow_click)
    view = b.handle("inspect", {"include_static": False}, client=owner)
    btn = next(c for c in view["screens"][0]["controls"] if c["kind"] == "push" and c["text"] == "Select")
    out = {}
    t = threading.Thread(target=lambda: out.update(b.handle("act", {"action": "click", "ref": btn["ref"]}, client=owner)))
    t.start()
    assert entered.wait(timeout=5)
    stop_res = b.handle("stop", {}, client=owner)
    assert stop_res["ok"] and stop_res.get("forced") is True
    release.set()
    t.join(timeout=10)
    assert not out["ok"] and out["error"] == "unknown_outcome", out

    # R6-3: Read-only poll in flight must NOT let monitor steal force-stop from lease owner.
    b2 = make_bridge()
    ro_entered, ro_release = threading.Event(), threading.Event()
    orig_snap = b2.session.snapshot

    def slow_status_snap(*a, **kw):
        ro_entered.set()
        ro_release.wait(timeout=10)
        return orig_snap(*a, **kw)

    monkeypatch.setattr(b2.session, "snapshot", slow_status_snap)
    t2 = threading.Thread(target=lambda: b2.handle("status", {}, client="monitor"))
    t2.start()
    assert ro_entered.wait(timeout=5)
    r_mon = b2.handle("stop", {}, client="monitor")
    assert not r_mon["ok"] and r_mon["error"] == "session_busy", r_mon
    ro_release.set()
    t2.join(timeout=10)
    assert b2.session is not None

    # R6-2: Emergency stop during op_start must never leave a live unleased session behind.
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        b3 = Bridge(Config(backend="sim", runs_dir=td), approver=ScriptedApprover([]))
        st_entered, st_release = threading.Event(), threading.Event()
        from vcds_bridge.session import Session
        orig_start = Session.start

        def slow_start(self, *a, **kw):
            st_entered.set()
            st_release.wait(timeout=10)
            return orig_start(self, *a, **kw)

        monkeypatch.setattr(Session, "start", slow_start)
        res3 = {}
        t3 = threading.Thread(target=lambda: res3.update(b3.handle("start", {}, client="owner3")))
        t3.start()
        assert st_entered.wait(timeout=5)
        st_stop = b3.handle("stop", {}, client="owner3")
        assert st_stop["ok"] and st_stop.get("forced") is True
        st_release.set()
        t3.join(timeout=10)
        assert not res3["ok"] and res3["error"] == "no_session", res3
        assert b3.session is None and b3.lease is None


def test_raw_act_cannot_bypass_clear_codes_flow(make_bridge):
    b = make_bridge()
    assert b.handle("module", {"action": "faults", "address": "53"})["ok"]
    view = b.handle("inspect", {"include_static": False})
    fc_scr = next(s for s in view["screens"] if s["screen"] == "fault_codes")
    clr = next(c for c in fc_scr["controls"] if "clear codes" in c["text"].lower())
    # Even with user_confirmed=True, raw act must reject Clear Codes so freeze frames are read before/after.
    r = b.handle("act", {"action": "click", "ref": clr["ref"], "user_confirmed": True})
    assert not r["ok"] and r["error"] == "unsupported", r
    # The guided clear_codes flow still works with user_confirmed=True.
    r2 = b.handle("clear_codes", {"address": "53", "user_confirmed": True})
    assert r2["ok"], r2


def test_multilingual_vcds_control_id_classification_resolution_and_port_test():
    # German VCDS DRV 26.9.0 Main Screen & Options classified purely via Win32 Control IDs
    sid, risk = classify_window("VCDS: Hauptmenü", ["Auswahl", "Auto-Scan", "Einstellungen", "Anwendungen"],
                                control_kinds=["push"] * 4, control_ids={1017, 1015, 1029, 1032})
    assert (sid, risk) == ("main", "read")
    de_main = Screen(hwnd=1, title="VCDS: Hauptmenü", screen_id="main", risk="read", owner=0, enabled=True,
                     modal_over=None, controls=[
                         Control(hwnd=10, window=1, cls="Button", text="&Einstellungen", id=1029,
                                 visible=True, enabled=True, rect=[0, 0, 80, 24], kind="push"),
                     ])
    assert resolve([de_main], text="Options", screen="main").id == 1029

    sid_opt, risk_opt = classify_window("VCDS DRV 26.9.0: Einstellungen",
                                        ["Speichern", "Übernehmen", "Abbrechen", "Anschlusstest"],
                                        control_kinds=["push"] * 4, control_ids={1084, 1085, 1086, 1080})
    assert (sid_opt, risk_opt) == ("options", "config")
    de_opt = Screen(hwnd=2, title="VCDS DRV 26.9.0: Einstellungen", screen_id="options", risk="config",
                    owner=0, enabled=True, modal_over=None, controls=[])
    def _b(cid, txt):
        return Control(hwnd=cid, window=2, cls="Button", text=txt, id=cid,
                       visible=True, enabled=True, rect=[0, 0, 80, 24], kind="push")
    assert control_risk(de_opt, _b(1080, "Anschlusstest")) == "navigate"
    assert control_risk(de_opt, _b(1086, "Abbrechen")) == "navigate"
    assert control_risk(de_opt, _b(1084, "Speichern")) == "write"
    assert control_risk(de_opt, _b(1085, "Übernehmen")) == "write"

    # French/German localized clear_codes IDs on autoscan/applications are still gated as clear_codes
    fr_scan = Screen(hwnd=3, title="VCDS FRM: Auto-Scan", screen_id="autoscan", risk="read",
                     owner=0, enabled=True, modal_over=None, controls=[])
    assert control_risk(fr_scan, _b(1114, "Effacer tous les défauts")) == "clear_codes"

    # Localized German port-test text parses cleanly
    pt = parse_port_test("Anschlussstatus: OK\nInterface: Gefunden!\nTyp: HEX-V2\nStatus: Bereit\nCAN: OK, K1: OK, K2: OK\nVBat: 12,10V, VIgn: 12,05V")
    assert pt["interface_found"] is True and pt["port_status"] == "OK" and pt["vbat_v"] == 12.10
