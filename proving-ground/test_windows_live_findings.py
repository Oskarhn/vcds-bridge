"""Regressions for what live Windows 11 + VCDS 26.3.0 + HEX-V2 showed (2026-12-06). Each test names the screen."""
import io
import json
import os
import platform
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
    from vcds_bridge.screens import NO_RESPONSE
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
    from vcds_bridge import updates as bridge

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
    from vcds_bridge import updates as bridge

    def boom(*a, **k):
        raise OSError("offline")
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    r = bridge._latest_vcds("26.9.0", "0.1.0")
    assert r["vcds_latest_release"] is None and "unreachable" in r["vcds_note"]


@windows_only
def test_elevated_vcds_tells_the_agent_what_the_user_must_do(monkeypatch):
    # The installer started VCDS as Administrator; the bridge could neither drive nor close it.
    import ctypes
    from vcds_bridge import procs as session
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


def test_a_vcds_dialog_with_labelled_values_keeps_its_own_button_names():
    # Live 2026-12-08, UDS Readiness: Save (id 1), Set Readiness (id 2), Go Back (id 3) and value labels with ids of
    # their own. Read as a message box, Go Back became "Abort" and the bridge could not leave the screen.
    from vcds_bridge.screens import canonical_msgbox_labels
    save, set_r, back = _btn("Save", 1, hwnd=20), _btn("Set Readiness", 2, hwnd=21), _btn("Go Back", 3, hwnd=22)
    label = Control(hwnd=23, window=1, cls="Static", text="MIL Status", id=1346, visible=True, enabled=True,
                    rect=[0, 0, 80, 20], kind="static")
    canonical_msgbox_labels("#32770", [save, set_r, back, label])
    assert (save.text, set_r.text, back.text) == ("Save", "Set Readiness", "Go Back")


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


def test_vcds_closed_under_the_bridge_says_vcds_exited_and_start_recovers(make_bridge):
    # Windows live: after VCDS was killed, inspect answered ok with no screens, which tells an agent nothing.
    b = make_bridge()
    b.vcds.windows.clear()  # the user closed VCDS (the simulator then lists no VCDS.EXE)
    r = b.handle("inspect", {})
    assert r["error"] == "vcds_exited" and "start" in r["next_step"]
    assert b.handle("status", {})["vcds_running"] is False
    again = b.handle("start", {})
    assert again["ok"] and again["session"] and not again.get("already_running")
    assert b.handle("inspect", {})["ok"]

def test_start_reports_the_vcds_version_when_it_attaches(make_bridge, monkeypatch):
    # Windows live: attaching to a VCDS the user had opened returned vcds_version null.
    from vcds_bridge import session as session_mod
    b = make_bridge()
    version = b.session.vcds_version
    assert version  # the simulator shows a release on its main screen
    b.handle("stop", {})
    real_start = session_mod.Session.start

    def attach_like(self, *a, **k):
        info = real_start(self, *a, **k)
        self.vcds_version = None  # binding to an open VCDS reads no screen
        return {**info, "attached_existing": True}
    monkeypatch.setattr(session_mod.Session, "start", attach_like)
    out = b.handle("start", {})
    assert out["ok"] and out["attached_existing"] and out["vcds_version"] == version
    assert out["started"] is False  # the bridge did not open this VCDS, so stop should not be a surprise

def test_port_test_warns_about_a_low_battery_in_plain_words():
    # Windows live: VBat sank from 11.88 V to 11.43 V while the charger was not charging; modules got slow.
    from vcds_bridge.parsers import parse_port_test
    base = "Port Status: OK\nInterface: Found!\nType: HEX-V2\nCAN: OK\nK1: OK, K2: OK\nVBat: {v}V, Vign: 11.40V"
    assert parse_port_test(base.format(v="12.55"))["battery"] == "ok"
    low = parse_port_test(base.format(v="11.88"))
    assert low["battery"] == "low" and "charger" in low["battery_note"]
    very = parse_port_test(base.format(v="11.43"))
    assert very["battery"] == "very_low" and "11.4 V" in very["battery_note"]
    assert "battery" not in parse_port_test(base.format(v="0.00"))  # no OBD power is its own case


def test_autoscan_end_line_carries_the_battery_state():
    from vcds_bridge.parsers import parse_autoscan
    text = ("Chassis Type: 3C0\nScan: 01 09\n\n"
            "End----------------------(Elapsed Time: 01:30, VBatt start/end: 11.6V/11.4V)--------\n")
    end = parse_autoscan(text)["end"]
    assert end["battery"] == "very_low"


def test_port_test_without_an_adapter_says_what_the_user_should_check(make_bridge):
    import copy
    from vcds_bridge.sim import DEFAULT_SCENARIO
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["adapter"]["found"] = False
    b = make_bridge(sc)
    r = b.handle("port_test", {})
    assert r["interface_found"] is False and "USB port" in r["next_step"]


def test_vcds_is_found_through_the_installer_registry_entry_on_any_drive(monkeypatch, tmp_path):
    # Windows: the paths were hard-coded to C:. The installer writes an Uninstall entry whose DisplayIcon
    # names VCDS.exe, so an install on D: (or a renamed folder) is found too, newest version first.
    import sys
    import types
    from vcds_bridge import config
    old = tmp_path / "C" / "Ross-Tech" / "VCDS"
    new = tmp_path / "D" / "Diag" / "VCDS"
    for d in (old, new):
        d.mkdir(parents=True)
        (d / "VCDS.EXE").write_bytes(b"MZ")
    entries = {
        "VCDS Release": {"DisplayName": "VCDS Release 26.3.0", "Publisher": "Ross-Tech", "DisplayVersion": "26.3.0",
                         "DisplayIcon": str(old / "VCDS.exe")},
        "VCDS Release 2": {"DisplayName": "VCDS Release 26.9.0", "Publisher": "Ross-Tech",
                           "DisplayVersion": "26.9.0", "UninstallString": f'"{new / "UnInstall.exe"}"'},
        "VCIConfig": {"DisplayName": "VCI Config", "Publisher": "Ross-Tech", "DisplayIcon": str(old / "VCDS.exe")},
        "Other": {"DisplayName": "VCDS clone", "Publisher": "Someone", "DisplayIcon": str(old / "VCDS.exe")},
    }

    class Key:
        def __init__(self, name):
            self.name = name

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    fake = types.SimpleNamespace(HKEY_LOCAL_MACHINE="HKLM", HKEY_CURRENT_USER="HKCU")

    def open_key(parent, sub):
        if parent == "HKLM" and sub == config._UNINSTALL_KEYS[0]:
            return Key("root")
        if isinstance(parent, Key) and sub in entries:
            return Key(sub)
        raise OSError
    fake.OpenKey = open_key
    fake.QueryInfoKey = lambda k: (len(entries), 0, 0)
    fake.EnumKey = lambda k, i: list(entries)[i]

    def query(k, name):
        if name not in entries[k.name]:
            raise OSError
        return entries[k.name][name], 1
    fake.QueryValueEx = query
    monkeypatch.setitem(sys.modules, "winreg", fake)
    assert config._registry_vcds_installs() == [("26.9.0", str(new / "VCDS.EXE")), ("26.3.0", str(old / "VCDS.EXE"))]
    assert config._find_windows_vcds_exe() == str(new / "VCDS.EXE")


def test_missing_vcds_tells_the_user_what_to_do(tmp_path):
    from vcds_bridge.bridge import Bridge
    from vcds_bridge.config import Config
    b = Bridge(Config(backend="native", native_windows=True, vcds_exe=str(tmp_path / "nope" / "VCDS.EXE"),
                      runs_dir=str(tmp_path / "runs")))
    r = b.handle("start", {})
    assert r["error"] == "bad_request" and "ross-tech.com" in r["user_action"]


def test_no_adapter_hint_says_whether_windows_sees_the_hex_v2(monkeypatch):
    # Windows live: with the HEX-V2 unplugged, Windows listed no VID_0483&PID_A0CB device; that points at the
    # cable or port, not at VCDS.
    from vcds_bridge import flows, usbprobe
    monkeypatch.setattr(usbprobe, "adapter_on_usb", lambda: False)
    assert "cable" in flows._no_adapter_hint()["likely_cause"]
    monkeypatch.setattr(usbprobe, "adapter_on_usb", lambda: True)
    assert "Options > Test > Save" in flows._no_adapter_hint()["likely_cause"]
    monkeypatch.setattr(usbprobe, "adapter_on_usb", lambda: None)
    hint = flows._no_adapter_hint()
    assert hint["usb_seen_by_windows"] is None and "likely_cause" not in hint and hint["next_step"]


def test_visible_and_wine_audio_come_from_config_or_environment(monkeypatch, tmp_path):
    # Fedora: the PC's sound cut out while VCDS ran under Wine. VCDS needs no sound, so Wine's audio drivers
    # stay off for VCDS unless the user turns them on.
    from vcds_bridge import config
    monkeypatch.setattr(config.platform, "system", lambda: "Linux")
    monkeypatch.setattr(config, "_from_desktop", lambda cfg: None)
    monkeypatch.setenv("VCDS_BRIDGE_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.delenv("VCDS_BRIDGE_VISIBLE", raising=False)
    monkeypatch.setenv("WINEDLLOVERRIDES", "mscoree=d")
    cfg = config.load_config()
    assert cfg.visible is True  # the user follows every click unless they choose otherwise
    env = cfg.wine_env(":91")
    assert env["WINEDLLOVERRIDES"].startswith("mscoree=d;") and "winepulse.drv" in env["WINEDLLOVERRIDES"]
    monkeypatch.setenv("VCDS_BRIDGE_VISIBLE", "0")
    monkeypatch.setenv("VCDS_BRIDGE_WINE_AUDIO", "yes")
    cfg = config.load_config()
    assert cfg.visible is False and cfg.wine_env(None)["WINEDLLOVERRIDES"] == "mscoree=d"


def test_start_without_visible_uses_the_users_setting_and_reports_it(make_bridge):
    b = make_bridge()
    st = b.handle("status", {})
    assert st["visible"] is True
    assert b.handle("start", {})["already_running"]  # same mode: nothing restarts


def test_user_activity_is_only_watched_on_a_visible_windows_vcds(make_bridge):
    b = make_bridge()
    assert b.session.user_activity() is None  # simulator: nothing to watch
    r = b.handle("act", {"action": "click", "selector": {"text": "Options", "screen": "main"}})
    assert r["ok"] and "user_activity" not in r


@pytest.mark.skipif(platform.system() != "Windows", reason="Windows desktops")
def test_a_program_on_the_hidden_desktop_runs_without_a_window_on_the_users_screen():
    # Windows live: VCDS took focus from the user's window when the bridge started it. On the bridge's own
    # desktop it cannot: nothing of it reaches the user's screen.
    import subprocess as sp
    from vcds_bridge import winproc
    desk = winproc.HiddenDesktop("vcds-bridge-test")
    try:
        fg = winproc.foreground_window()
        p = winproc.spawn(["cmd.exe", "/c", "exit", "3"], cwd="C:\\", desktop=desk.name)
        assert p.wait(timeout=15) == 3 and p.poll() == 3
        assert winproc.foreground_window() == fg
        assert winproc.desktop_exists("vcds-bridge-test")
        q = winproc.spawn(["cmd.exe", "/c", "ping", "-n", "30", "127.0.0.1"], cwd="C:\\", desktop=desk.name)
        other = winproc.open_process(q.pid)
        with pytest.raises(sp.TimeoutExpired):
            other.wait(timeout=0.2)
        other.terminate()
        assert q.wait(timeout=10) is not None
    finally:
        desk.close()


def test_agent_can_point_the_bridge_at_vcds_and_it_is_remembered(make_bridge, monkeypatch, tmp_path):
    # VCDS can live anywhere. When start cannot find it, the agent passes the path once; the next start finds it.
    import json as _json
    from vcds_bridge import config
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    exe = tmp_path / "D" / "Tools" / "VCDS-DRV" / "VCDS.EXE"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    b = make_bridge()
    b.handle("stop", {})
    out = b.handle("start", {"vcds_exe": str(exe)})
    assert out["ok"] and b.cfg.vcds_exe == str(exe)
    saved = _json.loads(open(out["vcds_exe_saved_to"], encoding="utf-8").read())
    assert saved["vcds_exe"] == str(exe)
    assert str(tmp_path) in out["vcds_exe_saved_to"]  # never the real user's config in tests
    bad = b.handle("start", {"vcds_exe": str(tmp_path / "notepad.exe")})
    assert bad["error"] == "bad_request"
    assert config.save_setting.__doc__


def test_a_gateway_list_the_gateway_does_not_answer_is_no_vehicle_not_unsupported():
    # Live 2026-12-08: 24 modules at 14:5x, then "Function not supported by the gateway." once the bus went quiet.
    from vcds_bridge.scan import _gateway_list_failure
    e = _gateway_list_failure("Function not supported by the gateway.")
    assert e.code == "no_vehicle" and "ignition" in e.to_dict()["next_step"]
    assert _gateway_list_failure("").code == "no_communication"
    # Live 2026-12-10: the same words with no HEX-V2 plugged in at all. Windows seeing none settles it.
    e = _gateway_list_failure("Please Wait... Function not supported by the gateway.", "no_adapter")
    assert e.code == "no_adapter" and e.details["next_step"]
    e = _gateway_list_failure("Gateway does not respond.", "no_vehicle")
    assert e.code == "no_vehicle" and "no power" in e.message
    assert _gateway_list_failure("Function not supported by the gateway.").code == "no_vehicle"


def test_a_vcds_window_another_program_hid_comes_back_out_of_sight_and_is_named_on_screen(make_bridge):
    # Live 2026-12-10 (garage/pc-chaos.py): a tool hid VCDS's window; a click then said "no control matches
    # 'Options'". On the bridge's own desktop it is shown again; on the user's screen the answer says what happened.
    b = make_bridge()
    b.handle("start", {})
    sess = b.session
    sess.visible = False  # on the bridge's own desktop
    for w in sess.helper.vcds.windows:
        w.shown = False
    r = b.handle("act", {"action": "click", "selector": {"text": "Options", "screen": "main"}})
    assert r["ok"], r
    assert any(e.get("event") == "vcds_window_unhidden" for e in b.handle("events", {"last": 50})["events"])
    b.handle("back", {})
    sess.visible = True
    for w in sess.helper.vcds.windows:
        w.shown = False
    r = b.handle("inspect", {})
    assert r["error"] == "window_hidden" and r["next_step"], r


def test_a_click_on_a_vcds_that_is_closing_says_it_closed_not_that_the_button_is_missing(make_bridge):
    # Live 2026-12-10 (garage/pc-chaos.py): Alt+F4 on VCDS just before the agent clicked Options gave not_found.
    b = make_bridge()
    b.handle("start", {})
    vcds = b.session.helper.vcds
    vcds.lingers = 2  # still listed for the snapshot and the first look
    vcds.close_all()
    r = b.handle("act", {"action": "click", "selector": {"text": "Options", "screen": "main"}})
    assert r["error"] == "vcds_exited", r


def test_a_window_gone_with_vcds_is_vcds_exited_not_a_stale_view(make_bridge):
    # Live 2026-12-10 (garage/pc-chaos.py): VCDS closed during a port test gave stale_view; killed before a
    # screenshot gave no_session.
    b = make_bridge()
    b.handle("start", {})
    sess = b.session
    hwnd = sess.helper.vcds.windows[0].hwnd
    sess.helper.vcds.close_all()
    try:
        sess.call("click", hwnd=hwnd, id=1)
    except Exception as e:  # noqa: BLE001
        assert getattr(e, "code", None) == "vcds_exited", e
    else:
        raise AssertionError("a click on a closed VCDS succeeded")
    assert b.handle("screenshot", {})["error"] == "vcds_exited"


def test_vcds_closing_while_it_starts_ends_the_wait_at_once(make_bridge, monkeypatch):
    # Live 2026-12-10 (garage/pc-chaos.py): Esc closed VCDS as it came up; start waited 60 s for a main screen.
    import time as _time
    from vcds_bridge.errors import BridgeError
    b = make_bridge()
    sess = b.session

    def gone(*a, **k):
        raise BridgeError("vcds_exited", "VCDS (pid 1) has exited")
    monkeypatch.setattr(sess, "snapshot", gone)
    t0 = _time.monotonic()
    try:
        sess._wait_main(_time.time() + 60)
    except BridgeError as e:
        assert e.code == "vcds_exited" and "while it was starting" in e.message
    else:
        raise AssertionError("waited on a VCDS that had closed")
    assert _time.monotonic() - t0 < 5


def test_a_port_test_closed_under_the_bridge_is_named_at_once(make_bridge):
    # Live 2026-12-10 (garage/pc-chaos.py): WM_CLOSE on Options during the port test; the wait ran its full 45 s.
    import time as _time
    b = make_bridge()
    vcds = b.vcds
    real = vcds.options_screen

    def closing_options(main):
        w = real(main)
        test = next(c for c in w.controls if c.text == "&Test")
        test.on_click = lambda: vcds.pop(w)  # someone closes Options as the test starts
        return w
    vcds.options_screen = closing_options
    t0 = _time.monotonic()
    r = b.handle("port_test", {})
    assert not r["ok"] and r["error"] == "stale_view" and "closed before VCDS finished" in r["message"], r
    assert _time.monotonic() - t0 < 10
    vcds.options_screen = real
    assert b.handle("port_test", {})["ok"]


def test_a_stale_view_from_a_vcds_that_then_closes_says_vcds_exited(make_bridge, monkeypatch):
    # Live 2026-12-10 (garage/pc-chaos.py, P0805): Alt+F4 twice during a gateway list (played
    # here on the port test); VCDS's main window was still
    # up when the answer went out as stale_view, and VCDS was gone a moment later.
    from vcds_bridge import flows
    from vcds_bridge.errors import BridgeError
    b = make_bridge()

    def closing(*a, **k):
        b.vcds.windows.clear()
        b.vcds.lingers = 0
        raise BridgeError("stale_view", "control no longer exists")
    monkeypatch.setattr(flows, "port_test", closing)
    r = b.handle("port_test", {})
    assert r["error"] == "vcds_exited", r


def test_an_ordinary_stale_view_stands(make_bridge, monkeypatch):
    from vcds_bridge import flows
    from vcds_bridge.errors import BridgeError
    b = make_bridge()

    def stale(*a, **k):
        raise BridgeError("stale_view", "control no longer exists")
    monkeypatch.setattr(flows, "port_test", stale)
    assert b.handle("port_test", {})["error"] == "stale_view"


def test_no_answer_with_an_adapter_that_has_no_obd_power_is_no_vehicle(monkeypatch):
    # Live 2026-12-10: HEX-V2 on USB, not in a car (VBat 0.01 V). Module 01 and the gateway list said
    # no_communication ("the bus may be asleep"); the adapter's own port test says why.
    import time as _time
    from types import SimpleNamespace
    from vcds_bridge import nav
    calls = []

    def fake_port_test(sess, found=True, power=False):
        calls.append(1)
        sess.adapter = {"interface_found": found, "obd_power": power if found else None, "checked_at": _time.time(), "checked_mono": _time.monotonic()}
        return sess.adapter
    monkeypatch.setattr(nav, "port_test", fake_port_test)
    sess = SimpleNamespace(cfg=SimpleNamespace(backend="native"), adapter=None)
    assert nav.link_state(sess) == "no_vehicle" and len(calls) == 1
    assert nav.link_state(sess) == "no_vehicle" and len(calls) == 1  # a port test from the last minute is reused
    sess.adapter = {"interface_found": True, "obd_power": True, "checked_at": _time.time(), "checked_mono": _time.monotonic()}
    assert nav.link_state(sess) is None  # a powered car: the module itself did not answer
    sess.adapter = {"interface_found": False, "obd_power": None, "checked_at": _time.time(), "checked_mono": _time.monotonic()}
    assert nav.link_state(sess) == "no_adapter"
    sess.adapter, sess.cfg.backend = None, "sim"
    assert nav.link_state(sess) is None and len(calls) == 1


def test_a_busy_adapter_is_retried_and_its_interface_config_closed(monkeypatch):
    # Live 2026-12-10, HEX-V2 on USB: "The HEX-NET interface is busy talking to VCDS-Cloud. Please try again in a
    # few seconds." came on module reads and port tests; the bridge answered modal_blocked or waited 45 s.
    from types import SimpleNamespace
    from vcds_bridge import config, nav
    from vcds_bridge.errors import BridgeError
    from vcds_bridge.screens import CLOUD_BUSY
    assert CLOUD_BUSY.search("The HEX-NET interface is busy talking to VCDS-Cloud.\nPlease try again in a few seconds.")
    monkeypatch.setattr(config, "PACE", 0.001)
    closed, tries = [], []
    sess = SimpleNamespace(log=lambda *a, **k: None, close_vciconfig=lambda *a: closed.append(1) or 0)

    @nav.cloud_retry
    def op(s, busy_times):
        tries.append(1)
        if len(tries) <= busy_times:
            raise BridgeError("adapter_busy", "busy talking to VCDS-Cloud")
        return {"ok": True}
    assert op(sess, 2) == {"ok": True} and len(tries) == 3 and len(closed) == 3  # before, and after each busy
    tries.clear()
    with pytest.raises(BridgeError) as e:
        op(sess, 10 ** 6)  # past the budget: the agent gets adapter_busy
    assert e.value.code == "adapter_busy" and len(tries) > 1
    tries.clear()

    @nav.cloud_retry
    def port(s):  # right after the busy box the port test finds no adapter for a while
        tries.append(1)
        if len(tries) == 1:
            raise BridgeError("adapter_busy", "busy talking to VCDS-Cloud")
        return {"ok": True, "interface_found": len(tries) > 3}
    assert port(sess)["interface_found"] and len(tries) == 4
    tries.clear()

    @nav.cloud_retry
    def other(s):
        tries.append(1)
        raise BridgeError("no_vehicle", "x")
    with pytest.raises(BridgeError):
        other(sess)
    assert len(tries) == 1  # only a busy adapter is retried


@windows_only
def test_interface_config_is_closed_only_when_it_offers_no_update():
    from vcds_bridge.winproc import vciconfig_idle
    done = [("Checking for updates...\r\nYou are up to date\r\n", True), ("Done.", True),
            ("Recheck for Updates", True), ("Download && Update", False)]
    assert vciconfig_idle(done)
    assert not vciconfig_idle([("Checking for updates...", True), ("Download && Update", False)])
    assert not vciconfig_idle([("You are up to date", True), ("Download && Update", True)])  # an update is offered
    assert not vciconfig_idle([("You are up to date", True)])  # not the Update page


def test_a_busy_box_on_an_adapter_without_obd_power_is_no_vehicle():
    # Live 2026-12-11, HEX-V2 on USB, no car: the VCDS-Cloud box came on every module read; a fresh port test
    # had already said no OBD power, so no car can answer whatever the adapter does.
    import time as _time
    from types import SimpleNamespace
    from vcds_bridge import nav
    from vcds_bridge.errors import BridgeError
    box = _msg("The HEX-NET interface is busy talking to VCDS-Cloud.\nPlease try again in a few seconds.",
               _btn("OK", 1))
    clicks = []
    sess = SimpleNamespace(act=lambda *a, **k: clicks.append(a),
                           adapter={"interface_found": True, "obd_power": False, "checked_at": _time.time(), "checked_mono": _time.monotonic()})
    with pytest.raises(BridgeError) as e:
        nav._raise_for_message(sess, box, "01")
    assert e.value.code == "no_vehicle" and clicks
    sess.adapter = None
    with pytest.raises(BridgeError) as e:
        nav._raise_for_message(sess, box, "01")
    assert e.value.code == "adapter_busy"


def test_the_vcds_cloud_busy_box_is_answered_ok_on_the_way_back(make_bridge):
    # Live pc-chaos P0850 (2026-12-11): keys started an Auto-Scan and this box then held it still for good,
    # because going back never answered a box over a running scan.
    b = make_bridge()
    b.vcds.message("The HEX-NET interface is busy talking to VCDS-Cloud.\nPlease try again in a few seconds.",
                   b.vcds.windows[0].hwnd)
    r = b.handle("back", {})
    assert r["ok"] and "message:OK" in r.get("path", []), r


def test_an_ok_only_box_over_a_running_autoscan_is_answered_but_the_scan_is_left_alone(make_bridge):
    # Live pc-chaos P0850 rerun: "Failure to communicate (-1)" over an Auto-Scan the user's keys started.
    import copy
    from vcds_bridge.sim import DEFAULT_SCENARIO
    sc = copy.deepcopy(DEFAULT_SCENARIO)
    sc["autoscan_hangs"] = True
    b = make_bridge(sc)

    def press(label):
        v = b.handle("inspect", {})
        ref = next(c["ref"] for s in v["screens"] for c in s["controls"] if c["text"].replace("&", "") == label)
        assert b.handle("act", {"action": "click", "ref": ref, "snapshot_id": v["snapshot_id"]})["ok"]
    press("Auto-Scan")
    press("Start")  # the scan the user's keys started: it hangs, Stop stays enabled
    scan = next(w for w in b.vcds.windows if "Auto-Scan" in w.title)
    b.vcds.message("Failure to communicate (-1). Please use [Options] > [Test] for further details.", scan.hwnd)
    assert b.handle("back", {})["error"] == "scan_running"  # never cut short
    assert not any(s["screen"] == "message" for s in b.handle("inspect", {})["screens"])  # but the box is answered
