"""Native Windows / Wine contract & fuzz tests for hands/vcdshelper.exe."""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from vcds_bridge.config import load_config
from vcds_bridge.session import MIN_HELPER_VERSION

ROOT = Path(__file__).resolve().parent.parent
HELPER_EXE = ROOT / "bridge" / "vcds_bridge" / "bin" / "vcdshelper.exe"
IS_WINDOWS = platform.system() == "Windows"


def _wine_bin() -> str | None:
    if IS_WINDOWS:
        return None
    cfg = load_config()
    if cfg.wine and Path(cfg.wine).exists():
        return cfg.wine
    return shutil.which("wine")


def _win32_cmd(exe: Path) -> list[str]:
    return [str(exe)] if IS_WINDOWS else [WINE, str(exe)]  # type: ignore[list-item]


def _win32_env() -> dict[str, str]:
    if IS_WINDOWS:
        return dict(os.environ)
    return load_config().wine_env(os.environ.get("DISPLAY") or ":0")


WINE = _wine_bin()
SKIP = pytest.mark.skipif((not IS_WINDOWS and not WINE) or not HELPER_EXE.is_file(),
                          reason="Neither Windows nor Wine available, or vcdshelper.exe missing")


@SKIP
def test_helper_ping_version_and_json_fuzz_survival():
    proc = subprocess.Popen(
        _win32_cmd(HELPER_EXE),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_win32_env(),
    )
    try:
        assert proc.stdin and proc.stdout

        def ask(raw_line: str) -> dict:
            proc.stdin.write(raw_line + "\n")
            proc.stdin.flush()
            out = proc.stdout.readline()
            assert out, "helper exited unexpectedly on input"
            return json.loads(out)

        # 1. ping must match MIN_HELPER_VERSION
        r = ask('{"op":"ping"}')
        assert r["ok"] is True
        ver = tuple(int(x) for x in re.findall(r"\d+", r["version"]))
        assert ver >= MIN_HELPER_VERSION, r

        # 2. Malformed / adversarial inputs must never crash the helper
        fuzz_inputs = [
            "{}",
            '{"op":"no_such_op"}',
            '{"op":"bind","pid":999999999}',
            '{"op":"bind","pid":-1}',
            '{"op":"click","hwnd":123456}',
            '{"op":"set_text","hwnd":123456,"text":"unterminated',
            '{"op":"ping","x":"\\u0000\\uD800"}',
            '{"op":"bind","pid":99999999999999999999999999999}',
            '{"op":"ping","nested":{"a":{"b":[1,2,3]}}}',
            "not json at all",
        ]
        for line in fuzz_inputs:
            resp = ask(line)
            assert isinstance(resp, dict) and "ok" in resp

        # 3. Line > 65536 bytes must drain and emit EXACTLY ONE bad_request (never desync IPC)
        over = ask('{"op":"ping","pad":"' + ("A" * 70000) + '"}')
        assert over["ok"] is False and over["error"] == "bad_request", over
        after = ask('{"op":"ping"}')
        assert after["ok"] is True and "version" in after, after

        # 4. Overlong op/string fields must stay NUL-terminated and never crash
        long_op = ask('{"op":"' + ("x" * 3000) + '"}')
        assert long_op["ok"] is False and long_op["error"] == "bad_request", long_op

        # 5. Nested keys must never hijack top-level op (v0.6.4 depth-aware jfind)
        nested = ask('{"x":{"op":"quit"},"op":"ping"}')
        assert nested["ok"] is True and "version" in nested, nested
        still_alive = ask('{"op":"ping"}')
        assert still_alive["ok"] is True, still_alive
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


_DUMMY_VCDS_C = r"""
#define UNICODE
#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <commctrl.h>

static HWND g_status = NULL;

static LRESULT CALLBACK WndProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    if (msg == WM_COMMAND && LOWORD(wp) == 101 && HIWORD(wp) == BN_CLICKED) {
        if (g_status) SetWindowTextW(g_status, L"clicked");
        return 0;
    }
    if (msg == WM_DESTROY) { PostQuitMessage(0); return 0; }
    return DefWindowProcW(hwnd, msg, wp, lp);
}

int WINAPI WinMain(HINSTANCE hi, HINSTANCE hp, LPSTR cmd, int show) {
    (void)hp; (void)cmd; (void)show;
    INITCOMMONCONTROLSEX ic = {sizeof ic, ICC_LISTVIEW_CLASSES | ICC_STANDARD_CLASSES};
    InitCommonControlsEx(&ic);
    WNDCLASSW wc = {0};
    wc.lpfnWndProc = WndProc;
    wc.hInstance = hi;
    wc.lpszClassName = L"DummyVcdsWnd";
    RegisterClassW(&wc);
    HWND w = CreateWindowW(L"DummyVcdsWnd", L"VCDS: Main Screen", WS_OVERLAPPEDWINDOW | WS_VISIBLE,
                           40, 40, 500, 400, NULL, NULL, hi, NULL);
    CreateWindowW(L"Button", L"TestBtn", WS_CHILD | WS_VISIBLE | BS_PUSHBUTTON, 10, 10, 90, 28, w, (HMENU)101, hi, NULL);
    g_status = CreateWindowW(L"Static", L"idle", WS_CHILD | WS_VISIBLE, 110, 14, 120, 24, w, (HMENU)102, hi, NULL);
    CreateWindowW(L"Edit", L"init", WS_CHILD | WS_VISIBLE | WS_BORDER, 10, 46, 160, 24, w, (HMENU)103, hi, NULL);
    CreateWindowW(L"Edit", L"locked", WS_CHILD | WS_VISIBLE | WS_BORDER | ES_READONLY, 180, 46, 120, 24, w, (HMENU)104, hi, NULL);
    HWND cb = CreateWindowW(L"ComboBox", L"", WS_CHILD | WS_VISIBLE | CBS_DROPDOWNLIST, 10, 80, 160, 120, w, (HMENU)105, hi, NULL);
    SendMessageW(cb, CB_ADDSTRING, 0, (LPARAM)L"Alpha");
    SendMessageW(cb, CB_ADDSTRING, 0, (LPARAM)L"Beta");
    SendMessageW(cb, CB_ADDSTRING, 0, (LPARAM)L"Gamma");
    HWND lv = CreateWindowW(WC_LISTVIEWW, L"", WS_CHILD | WS_VISIBLE | WS_BORDER | LVS_REPORT,
                            10, 120, 320, 160, w, (HMENU)106, hi, NULL);
    ListView_SetExtendedListViewStyle(lv, LVS_EX_CHECKBOXES);
    LVCOLUMNW col = {0};
    col.mask = LVCF_TEXT | LVCF_WIDTH;
    col.pszText = L"Loc.";
    col.cx = 140;
    ListView_InsertColumn(lv, 0, &col);
    LVITEMW it = {0};
    it.mask = LVIF_TEXT;
    it.iItem = 0; it.pszText = L"IDE00021"; ListView_InsertItem(lv, &it);
    it.iItem = 1; it.pszText = L"IDE00025"; ListView_InsertItem(lv, &it);
    ShowWindow(w, SW_SHOW);
    UpdateWindow(w);
    MSG m;
    while (GetMessageW(&m, NULL, 0, 0) > 0) { TranslateMessage(&m); DispatchMessageW(&m); }
    return 0;
}
"""


def _mingw_cc() -> list[str] | None:
    if shutil.which("x86_64-w64-mingw32-gcc"):
        return ["x86_64-w64-mingw32-gcc"]
    if IS_WINDOWS and shutil.which("gcc"):
        return ["gcc"]
    tc = ROOT / ".toolchain" / "root" / "usr"
    gcc = tc / "bin" / "x86_64-w64-mingw32-gcc"
    if gcc.is_file():
        return [str(gcc), f"-B{tc}/libexec/gcc/x86_64-w64-mingw32/16/", f"--sysroot={tc}/x86_64-w64-mingw32/sys-root"]
    return None


@SKIP
def test_helper_bound_win32_controls_under_wine(tmp_path):
    """T1: Bind vcdshelper.exe to a real dummy Win32 VCDS.EXE (native on Windows, Wine on Linux) and test controls."""
    cc = _mingw_cc()
    if not cc:
        pytest.skip("MinGW compiler not available to build dummy VCDS.EXE")
    src = tmp_path / "dummy_vcds.c"
    exe = tmp_path / "VCDS.EXE"
    src.write_text(_DUMMY_VCDS_C, encoding="utf-8")
    env_cc = dict(os.environ)
    tc_bin = ROOT / ".toolchain" / "root" / "usr" / "bin"
    if tc_bin.is_dir():
        env_cc["PATH"] = f"{tc_bin}{os.pathsep}{env_cc.get('PATH', '')}"
    subprocess.run(
        [*cc, "-O2", "-mwindows", "-o", str(exe), str(src), "-static", "-lcomctl32", "-luser32", "-lgdi32"],
        check=True, env=env_cc, capture_output=True, text=True,
    )

    env = _win32_env()
    vcds = subprocess.Popen(_win32_cmd(exe), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    helper = subprocess.Popen(
        _win32_cmd(HELPER_EXE), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", env=env,
    )
    try:
        assert helper.stdin and helper.stdout

        def ask(obj: dict) -> dict:
            helper.stdin.write(json.dumps(obj) + "\n")
            helper.stdin.flush()
            out = helper.stdout.readline()
            assert out, "helper exited unexpectedly"
            return json.loads(out)

        # Wait for dummy VCDS.EXE to appear in processes and bind to it
        import time
        pid = None
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            procs = ask({"op": "processes", "name": "VCDS.EXE"}).get("processes", [])
            if procs:
                pid = procs[-1]["pid"]
                if ask({"op": "bind", "pid": pid}).get("ok"):
                    snap = ask({"op": "snapshot"})
                    if snap.get("ok") and snap.get("windows"):
                        break
            time.sleep(0.2)
        assert pid is not None, "dummy VCDS.EXE did not appear"
        snap = ask({"op": "snapshot"})
        assert snap["ok"] and snap["windows"], snap
        win = next(w for w in snap["windows"] if w.get("class") == "DummyVcdsWnd")
        ctrls = {c["id"]: c for c in win["controls"]}
        assert {101, 102, 103, 104, 105, 106} <= set(ctrls), ctrls

        # 1. click button -> Static changes from 'idle' to 'clicked'
        assert ask({"op": "click", "hwnd": ctrls[101]["hwnd"]})["ok"]
        time.sleep(0.15)
        snap2 = ask({"op": "snapshot"})
        win2 = next(w for w in snap2["windows"] if w["hwnd"] == win["hwnd"])
        c2 = {c["id"]: c for c in win2["controls"]}
        assert c2[102]["text"] == "clicked", c2[102]

        # 2. set_text on Edit (readback verified), missing text -> bad_request, ES_READONLY -> not_actionable
        r_set = ask({"op": "set_text", "hwnd": ctrls[103]["hwnd"], "text": "0000173"})
        assert r_set["ok"] and r_set["readback"] == "0000173", r_set
        r_miss = ask({"op": "set_text", "hwnd": ctrls[103]["hwnd"]})
        assert not r_miss["ok"] and r_miss["error"] == "bad_request", r_miss
        r_ro = ask({"op": "set_text", "hwnd": ctrls[104]["hwnd"], "text": "hack"})
        assert not r_ro["ok"] and r_ro["error"] == "not_actionable", r_ro

        # 3. ComboBox items + select + negative index rejection
        r_cb_items = ask({"op": "items", "hwnd": ctrls[105]["hwnd"], "offset": 0, "limit": 10})
        assert r_cb_items["ok"] and r_cb_items["rows"] == [["Alpha"], ["Beta"], ["Gamma"]], r_cb_items
        r_cb_sel = ask({"op": "select", "hwnd": ctrls[105]["hwnd"], "index": 1})
        assert r_cb_sel["ok"] and r_cb_sel["selected"] == 1, r_cb_sel
        r_neg = ask({"op": "select", "hwnd": ctrls[105]["hwnd"], "index": -1})
        assert not r_neg["ok"] and r_neg["error"] == "bad_request", r_neg

        # 4. SysListView32 checkboxes: items + check + readback
        r_lv = ask({"op": "items", "hwnd": ctrls[106]["hwnd"], "offset": 0, "limit": 10})
        assert r_lv["ok"] and r_lv["rows"] == [["IDE00021"], ["IDE00025"]] and r_lv["checked"] == [0, 0], r_lv
        r_chk = ask({"op": "check", "hwnd": ctrls[106]["hwnd"], "index": 1, "checked": 1})
        assert r_chk["ok"] and r_chk["checked"] == 1, r_chk
        r_lv2 = ask({"op": "items", "hwnd": ctrls[106]["hwnd"], "offset": 0, "limit": 10})
        assert r_lv2["checked"] == [0, 1], r_lv2

        # 5. close dummy VCDS.EXE -> bound_alive() drops windows cleanly
        assert ask({"op": "close", "hwnd": win["hwnd"]})["ok"]
        vcds.wait(timeout=10)
        assert ask({"op": "snapshot"})["windows"] == []
    finally:
        for p in (helper, vcds):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
