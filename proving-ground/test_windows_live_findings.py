"""Regressions for what live Windows 11 + VCDS 26.3.0 + HEX-V2 showed (2026-12-06). Each test names the screen."""
import io
import json
import os
import re

import pytest

from vcds_bridge.screens import Control, Screen, classify_window, control_risk

windows_only = pytest.mark.skipif(os.name != "nt", reason="ctypes.wintypes and user32 are Windows-only")


def _btn(text, id_, hwnd=10):
    return Control(hwnd=hwnd, window=1, cls="Button", text=text, id=id_, visible=True, enabled=True,
                   rect=[0, 0, 50, 20], kind="push")


def _msg(text, *buttons):
    static = Control(hwnd=99, window=1, cls="Static", text=text, id=65535, visible=True, enabled=True,
                     rect=[0, 0, 200, 20], kind="static")
    sid, risk = classify_window("VCDS: Session Unreliable", [b.text for b in buttons],
                                control_kinds=["static", *["push"] * len(buttons)], message=text,
                                push_ids={b.id for b in buttons})
    return Screen(hwnd=1, title="VCDS: Session Unreliable", screen_id=sid, risk=risk, owner=2, enabled=True,
                  modal_over=2, controls=[*buttons, static], message_text=text)


def test_session_unreliable_ok_is_a_way_out_not_a_commit():
    # Live 26.3.0: "Too Many Communications Errors to Continue!" with one OK whose id is IDCANCEL (2).
    # "Continue" is a confirm word, so this used to be gated as a write and stranded the agent.
    ok = _btn("OK", 2)
    scr = _msg("Too Many Communications Errors to Continue!", ok)
    assert scr.screen_id == "message"
    assert control_risk(scr, ok) == "navigate"


def test_single_idok_with_confirm_words_still_fails_closed():
    ok = _btn("OK", 1)
    scr = _msg("Coding will be written. Continue?", ok)
    assert control_risk(scr, ok) == "write"


def test_idcancel_ok_next_to_another_button_is_not_waved_through():
    ok, yes = _btn("OK", 2, hwnd=10), _btn("Yes", 6, hwnd=11)
    scr = _msg("Clear all codes?", ok, yes)
    assert control_risk(scr, yes) == "write"


def test_too_many_communication_errors_maps_to_no_communication():
    from vcds_bridge.flows import NO_RESPONSE
    assert NO_RESPONSE.search("Too Many Communications Errors to Continue!")
    assert NO_RESPONSE.search("VCDS: Session Unreliable")


@pytest.mark.parametrize("encoding", ["cp1252", "utf-8"])
def test_cli_output_survives_a_windows_pipe(monkeypatch, encoding):
    # A Windows pipe is cp1252 by default; "→" and Polish letters are not in it and used to crash print().
    from vcds_bridge import cli
    buf = io.BytesIO()
    out = io.TextIOWrapper(buf, encoding=encoding)
    monkeypatch.setattr(cli.sys, "stdout", out)
    cli._emit({"ok": True, "text": "Wybór → 90 °C"})
    out.flush()
    raw = buf.getvalue().decode(encoding)
    assert json.loads(raw)["text"] == "Wybór → 90 °C"
    if encoding == "cp1252":
        assert re.fullmatch(r"[\x00-\x7f]*", raw)


class _FakeTimedBox:
    argtypes = restype = None

    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def __call__(self, hwnd, text, title, flags, lang, ms):
        self.calls.append({"flags": flags, "ms": ms})
        return self.answer


def _fake_user32(monkeypatch, answer):
    import ctypes
    box = _FakeTimedBox(answer)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: type("U", (), {"MessageBoxTimeoutW": box})())
    return box


@windows_only
def test_windows_approval_dialog_times_out_as_no(monkeypatch):
    # MessageBoxW had no timeout: an unanswered box held the bridge lock forever. 32000 = MB_TIMEDOUT.
    from vcds_bridge import approval
    box = _fake_user32(monkeypatch, 32000)
    assert approval.GuiApprover().ask("t", "x", timeout=7) is False
    assert box.calls[0]["ms"] == 7000
    assert box.calls[0]["flags"] & 0x40000 and box.calls[0]["flags"] & 0x100  # topmost; No is the default


@windows_only
def test_windows_approval_dialog_yes(monkeypatch):
    from vcds_bridge import approval
    _fake_user32(monkeypatch, 6)
    assert approval.GuiApprover().ask("t", "x", timeout=1) is True


def test_press_tolerates_transient_busy_while_waiting_for_disabled_button(monkeypatch, tmp_path):
    from vcds_bridge import config
    from vcds_bridge.config import Config
    from vcds_bridge.session import Session

    monkeypatch.setattr(config, "PACE", 0.0)
    clicked = []

    class _H:
        alive = True

        def call(self, op, timeout=10.0, **a):
            if op == "click":
                clicked.append(a["hwnd"])
            return {"ok": True, "windows": []}

        def close(self):
            pass

    s = Session(Config(runs_dir=str(tmp_path)), helper=_H())
    main_off = [{"hwnd": 1, "title": "VCDS:  Main Screen", "class": "#32770", "visible": True, "enabled": True,
                 "owner": 0, "rect": [0, 0, 640, 460],
                 "controls": [{"hwnd": 11, "class": "Button", "text": "Select", "id": 1017,
                               "visible": True, "enabled": False, "button_kind": "push", "rect": [10, 10, 80, 40]}]}]
    main_busy = [{**main_off[0], "busy": True, "controls": []}]
    main_on = [{**main_off[0], "controls": [{**main_off[0]["controls"][0], "enabled": True}]}]
    seq = iter([main_off, main_busy, main_on, main_on])
    monkeypatch.setattr(s, "_fetch_windows_with_controls", lambda: next(seq, main_on))
    r = s.press("Select", screen="main", settle=0)
    assert r["ok"] and clicked == [11]


# ---- live Windows 11 + VCDS 26.9.0 + HEX-V2 (2026-12-07) ----

PORT_TEST_26_9 = ("Port Status: OK\nInterface: Found!\n  Type: HEX-V2   \n  Version: \n    CB: 0.4713.4\n"
                  "    FW: 0.258   \n  Status: Ready\n    CAN: OK, K1: OK, K2: OK\n    VBat: 11.65V, VIgn: 11.71V")


def test_port_test_text_is_told_apart_from_the_firmware_notice():
    # 26.9.0 raised "Firmware update recommended" on its own; the port test took it for its result.
    from vcds_bridge.parsers import is_port_test_text
    assert is_port_test_text(PORT_TEST_26_9)
    assert is_port_test_text("Port Status: OK\nInterface: Not Found!")
    assert not is_port_test_text("Firmware update recommended.\nAn internet connection will be required.\n"
                                 "Please go to Options->Test for more details.")


def test_unknown_chassis_suggests_the_closest_entries_not_the_first_60():
    # 26.9.0 lists 312 chassis; the Passat B7 is "36 - ...", far past the first 60 in alphabetical order.
    from vcds_bridge.flows import _closest_labels
    labels = [f"{i:02d} - VW Filler {i}" for i in range(80)] + [
        "3C - VW Passat B6 (2005 > 2010)", "36 - VW Passat B7 (2011 > 2014)", "3G - VW Passat B8 (2015 >)"]
    best = _closest_labels("Passat B7 3C-VW46", labels)
    assert best[0] in ("3C - VW Passat B6 (2005 > 2010)", "36 - VW Passat B7 (2011 > 2014)")
    assert "36 - VW Passat B7 (2011 > 2014)" in best[:3]
    assert not any("Filler" in b for b in best)


def test_check_update_reports_the_newest_vcds(monkeypatch):
    import urllib.request
    from vcds_bridge import bridge

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    page = b'<a href="https://dltemp.ross-tech.com/VCDS/download/X/VCDS-Release-26.9.0-Installer.exe">'
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=5: _Resp(page))
    old = bridge._latest_vcds("26.3.0", "0.1.0")
    assert old["vcds_latest_release"] == "26.9.0" and old["vcds_update_available"] is True
    assert bridge._latest_vcds("26.9.0", "0.1.0")["vcds_update_available"] is False


def test_check_update_survives_ross_tech_being_offline(monkeypatch):
    import urllib.request
    from vcds_bridge import bridge

    def boom(*a, **k):
        raise OSError("offline")
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    r = bridge._latest_vcds("26.9.0", "0.1.0")
    assert r["vcds_latest_release"] is None and "unreachable" in r["vcds_note"]


@windows_only
def test_elevated_vcds_tells_the_agent_what_the_user_must_do(monkeypatch):
    # The installer started VCDS as Administrator; the bridge could neither drive nor close it.
    import ctypes
    from vcds_bridge import session
    from vcds_bridge.errors import BridgeError
    k32 = type("K", (), {"OpenProcess": staticmethod(lambda *a: 0), "CloseHandle": staticmethod(lambda h: 1)})()
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: k32)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5)
    with pytest.raises(BridgeError) as e:
        session._check_windows_elevation(4321)
    d = e.value.to_dict()
    assert d["error"] == "access_denied" and d["elevated_vcds_pid"] == 4321
    assert "Close the open VCDS window" in d["user_action"]


def test_norwegian_windows_yes_no_buttons_read_as_yes_and_no():
    # "VCDS: Erase DTCs" on a Norwegian Windows: the OS drew "Ja"/"Nei", and clear-codes stopped as modal_blocked.
    from vcds_bridge.screens import canonical_msgbox_labels
    ja, nei = _btn("Ja", 6, hwnd=10), _btn("Nei", 7, hwnd=11)
    static = Control(hwnd=12, window=1, cls="Static", text="Are you sure you want to erase DTCs?", id=65535,
                     visible=True, enabled=True, rect=[0, 0, 200, 20], kind="static")
    canonical_msgbox_labels("#32770", [ja, nei, static])
    assert (ja.text, nei.text) == ("Yes", "No")
    assert ja.extra["shown_text"] == "Ja"


def test_english_ok_with_idcancel_keeps_its_label():
    # VCDS's "Session Unreliable" OK has id 2 (IDCANCEL); renaming it to Cancel would change its meaning.
    from vcds_bridge.screens import canonical_msgbox_labels
    ok = _btn("OK", 2)
    canonical_msgbox_labels("#32770", [ok])
    assert ok.text == "OK" and "shown_text" not in ok.extra


def test_only_plain_standard_dialogs_are_relabelled():
    from vcds_bridge.screens import canonical_msgbox_labels
    vcds_button = _btn("Ja", 1084)  # not a standard message box id
    canonical_msgbox_labels("#32770", [vcds_button])
    assert vcds_button.text == "Ja"
    ja = _btn("Ja", 6)
    canonical_msgbox_labels("Afx:400000:0", [ja])  # not a dialog class
    assert ja.text == "Ja"


def test_artifact_and_authkey_and_windows_appdata_config(monkeypatch, tmp_path):
    from vcds_bridge import config, daemon
    from vcds_bridge.bridge import Bridge

    # 1. op_artifact reads UTF-8 files cleanly (non-cp1252 chars like '→' and Polish letters)
    runs = tmp_path / "runs"
    runs.mkdir()
    art = runs / "faults.txt"
    art.write_text("Wybór → 90 °C (Ω)", encoding="utf-8")
    b = Bridge(config.Config(backend="sim", runs_dir=str(runs)))
    r = b.op_artifact(str(art))
    assert r["lines"] == ["Wybór → 90 °C (Ω)"]

    # 2. authkey falls back to os.replace when os.link is unsupported (e.g. non-NTFS volume)
    monkeypatch.setattr(daemon, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(daemon.os, "link", lambda src, dst: (_ for _ in ()).throw(PermissionError("no hardlinks")))
    key = daemon.authkey()
    assert len(key) == 32 and daemon.authkey() == key

    # 3. Windows config lookup finds %APPDATA%\vcds-bridge\config.json when present
    appdata = tmp_path / "appdata"
    win_cfg = appdata / "vcds-bridge" / "config.json"
    win_cfg.parent.mkdir(parents=True)
    win_cfg.write_text('{"vcds_exe": "D:\\\\VCDS\\\\VCDS.EXE"}', encoding="utf-8")
    monkeypatch.setattr(config.platform, "system", lambda: "Windows")
    monkeypatch.setenv("APPDATA", str(appdata))
    assert config._config_file() == win_cfg
