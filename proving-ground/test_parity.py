"""CLI/MCP parity, address normalization, helper version enforcement, non-English UI detection, and repo hygiene."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from vcds_bridge.errors import BridgeError
from vcds_bridge.flows import addr
from vcds_bridge.parsers import VIN_RE
from vcds_bridge.screens import Control, Screen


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
