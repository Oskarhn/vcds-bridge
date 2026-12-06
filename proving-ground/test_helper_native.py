"""Native Wine contract & fuzz tests for hands/vcdshelper.exe (skipped automatically if Wine is absent)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from vcds_bridge.config import load_config
from vcds_bridge.session import MIN_HELPER_VERSION

ROOT = Path(__file__).resolve().parent.parent
HELPER_EXE = ROOT / "bridge" / "vcds_bridge" / "bin" / "vcdshelper.exe"


def _wine_bin() -> str | None:
    cfg = load_config()
    if cfg.wine and Path(cfg.wine).exists():
        return cfg.wine
    return shutil.which("wine")


WINE = _wine_bin()
SKIP = pytest.mark.skipif(not WINE or not HELPER_EXE.is_file(), reason="Wine or vcdshelper.exe not available")


@SKIP
def test_helper_ping_version_and_json_fuzz_survival():
    cfg = load_config()
    env = cfg.wine_env(os.environ.get("DISPLAY") or ":0")
    proc = subprocess.Popen(
        [WINE, str(HELPER_EXE)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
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

        # 3. Line > 65536 bytes: helper must stay alive and still answer ping afterwards
        proc.stdin.write('{"op":"ping","pad":"' + ("A" * 70000) + '"}\n')
        proc.stdin.flush()
        proc.stdin.write('{"op":"ping"}\n')
        proc.stdin.flush()
        got_ping = False
        for _ in range(5):
            out = proc.stdout.readline()
            if not out:
                break
            d = json.loads(out)
            if d.get("ok") and "version" in d:
                got_ping = True
                break
        assert got_ping, "helper did not recover after >64KB line"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
