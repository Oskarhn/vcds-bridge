"""Calls the way a small, slow local model makes them, and the files a user or a cleaner deletes mid-session.
Probed over MCP stdio on 2026-12-08: "Start", "Faults", address 17, channels "rpm", selector "Options" and
snapshot_id "latest" were refused with a pydantic error that ended in a web link; every answer came back as indented
JSON (up to 46 % longer); a deleted runs folder broke screenshots; a quarantined vcdshelper.exe gave internal_error.
"""
import json
import time
from pathlib import Path

import anyio
import pytest

from mcp.server.mcpserver.exceptions import ToolError

from vcds_bridge import mcp_server
from vcds_bridge.config import Config
from vcds_bridge.errors import BridgeError


class _Recorder:
    def __init__(self):
        self.calls = []

    def call(self, op, **args):
        self.calls.append((op, args))
        return {"ok": True, "op": op, "note": "Øl og bøker"}


@pytest.fixture
def recorder(monkeypatch):
    r = _Recorder()
    monkeypatch.setattr(mcp_server, "_client", r)
    return r


def _call(name, args):
    return anyio.run(mcp_server.mcp.call_tool, name, args)


@pytest.mark.parametrize("name,args,op,expect", [
    ("vcds_session", {"action": "Start"}, "start", {}),
    ("vcds_session", {"action": " FULL-ACCESS "}, "access", {"mode": "full"}),
    ("vcds_module", {"action": "Faults", "address": 17}, "module", {"action": "faults", "address": "17"}),
    ("vcds_module", {"action": "read", "address": "53", "function": "Advanced ID"}, "module",
     {"function": "advanced_id"}),
    ("vcds_measure", {"action": "channels", "address": "01", "channels": "rpm"}, "measure", {"channels": ["rpm"]}),
    ("vcds_measure", {"action": "select", "address": "01", "channels": [1, 2]}, "measure", {"channels": ["1", "2"]}),
    ("vcds_act", {"action": "Click", "selector": "Options"}, "act", {"selector": {"text": "Options"}}),
    ("vcds_act", {"action": "click", "ref": 12345, "snapshot_id": "latest"}, "act", {"ref": "12345"}),
    ("vcds_change", {"action": "Prepare", "kind": "Output Test", "module": 9}, "change",
     {"kind": "output_test", "module": "9"}),
])
def test_what_a_small_model_means_is_taken_when_it_can_mean_only_one_thing(recorder, name, args, op, expect):
    res = _call(name, args)
    assert not res.is_error, res.content[0].text
    got_op, got = recorder.calls[-1]
    assert got_op == op and expect.items() <= got.items()
    assert "snapshot_id" not in got  # "latest" is the same as leaving it out


def test_consent_is_never_read_into_a_vague_answer(recorder):
    for vague in ("maybe", "ask the user", "sure thing"):
        with pytest.raises(ToolError):
            _call("vcds_clear_codes", {"address": "53", "user_confirmed": vague})
    assert recorder.calls == []  # nothing reached the bridge
    _call("vcds_clear_codes", {"address": "53", "user_confirmed": "false"})
    assert recorder.calls[-1][1]["user_confirmed"] is False


def test_a_decimal_is_never_rewritten_into_other_text(recorder):
    with pytest.raises(ToolError):
        _call("vcds_act", {"action": "set_text", "ref": "c5", "text": 1.50})  # "1.5" would be another value
    assert recorder.calls == []


def test_argument_errors_are_short_and_have_no_web_link(recorder):
    with pytest.raises(ToolError) as e:
        _call("vcds_session", {"action": "begin"})
    text = str(e.value)
    assert "'start'" in text and "http" not in text and len(text) < 300


def test_answers_are_compact_json_and_keep_the_letters(recorder):
    res = _call("vcds_status", {})
    text = res.content[0].text
    assert "\n" not in text and ": " not in text and "Øl og bøker" in text
    assert json.loads(text)["ok"] and res.structured_content is None  # one copy: it used to be sent twice


def test_schema_the_model_sees_is_unchanged_by_the_leniency():
    tools = {t.name: t for t in anyio.run(mcp_server.mcp.list_tools)}
    props = tools["vcds_module"].input_schema["properties"]
    assert props["action"]["enum"] == ["open", "close", "faults", "read"]
    assert props["address"]["type"] == "string"
    assert tools["vcds_act"].input_schema["properties"]["snapshot_id"]["type"] == "integer"


def test_tool_schemas_carry_no_pydantic_noise_but_keep_every_argument():
    import json
    tools = anyio.run(mcp_server.mcp.list_tools)
    text = json.dumps([t.input_schema for t in tools])
    assert '"title"' not in text and '"null"' not in text
    act = next(t for t in tools if t.name == "vcds_act").input_schema
    assert act["required"] == ["action"] and act["properties"]["double"] == {"default": False, "type": "boolean"}
    assert act["properties"]["selector"]["type"] == "object"
    assert sum(len(json.dumps(t.input_schema, separators=(",", ":"))) for t in tools) < 3500


@pytest.mark.parametrize("ref,hwnd", [("c12345", 12345), ("C12345", 12345), (" c 12345 ", 12345), ("12345", 12345)])
def test_refs_copied_with_odd_case_or_spaces_still_work(ref, hwnd):
    from vcds_bridge.screens import parse_ref
    assert parse_ref(ref) == hwnd


@pytest.mark.parametrize("ref", ["w1.c999", "nonsense", "c-5", "c0", "c²", "", None, True])
def test_a_bad_ref_says_where_good_refs_come_from(ref):
    from vcds_bridge.screens import parse_ref
    with pytest.raises(BridgeError) as e:
        parse_ref(ref)
    assert "vcds_inspect" in e.value.to_dict()["next_step"]


def test_a_module_name_instead_of_an_address_points_to_autoscan():
    from vcds_bridge.flows import addr
    with pytest.raises(BridgeError) as e:
        addr("Engine")
    assert "vcds_autoscan" in e.value.to_dict()["next_step"]


# ------------------------------------------------------- files that disappear
def test_runs_folder_deleted_mid_session_is_made_again(make_bridge):
    import shutil
    b = make_bridge()
    shutil.rmtree(b.cfg.runs_dir)
    shot = b.handle("screenshot", {})
    assert shot["ok"] and Path(shot["path"]).exists()
    assert b.handle("module", {"action": "faults", "address": "53"})["ok"]
    assert (b.session.run_dir / "events.jsonl").exists()


def test_quarantined_helper_is_named_and_nothing_is_started(tmp_path):
    from vcds_bridge.session import Session
    exe = tmp_path / "VCDS" / "VCDS.EXE"
    exe.parent.mkdir()
    exe.write_bytes(b"MZ")
    cfg = Config(backend="wine", runs_dir=str(tmp_path / "runs"), vcds_exe=str(exe),
                 helper_exe=str(tmp_path / "gone" / "vcdshelper.exe"))
    s = Session(cfg)
    with pytest.raises(BridgeError) as e:
        s.start()
    d = e.value.to_dict()
    assert d["error"] == "helper_missing" and "quarantine" in d["user_action"]
    assert s.vcds_proc is None and s.display is None


def test_helper_vanishing_between_restarts_is_named(tmp_path):
    from vcds_bridge.helper import HelperProcess
    with pytest.raises(BridgeError) as e:
        HelperProcess([str(tmp_path / "vcdshelper.exe")], {})
    assert e.value.code == "helper_missing"


# ------------------------------------------------------------------ the clock
def test_a_clock_change_cannot_lock_other_clients_out(make_bridge, monkeypatch):
    from vcds_bridge.bridge import LEASE_TTL
    b = make_bridge()
    owner = b.lease["client"]
    assert 0 < b.handle("lease", {}, owner)["lease"]["seconds_left"] <= LEASE_TTL
    wall, mono = time.time, time.monotonic
    # The owner went quiet for longer than the lease, and meanwhile Windows set the clock an hour back.
    monkeypatch.setattr(time, "monotonic", lambda: mono() + LEASE_TTL + 1)
    monkeypatch.setattr(time, "time", lambda: wall() - 3600)
    assert b.handle("lease", {}, owner)["lease"] is None
    b._take_lease("another-agent")  # on time.time() this raised session_busy for another hour
    assert b.handle("lease", {}, "another-agent")["lease"]["client"] == "another-agent"


# ------------------------------------------------------ refs from elsewhere
def test_a_ref_that_is_not_vcds_is_neither_captured_nor_read(make_bridge):
    # The real helper refuses any handle outside the bound VCDS (owned()); the simulator now does too, so a
    # made-up ref can never photograph or read the user's other windows.
    b = make_bridge()
    shot = b.handle("screenshot", {"ref": "c987654"})
    assert shot["error"] == "stale_view" and not shot.get("path")
    assert b.handle("read", {"ref": "c987654"})["error"] == "stale_view"


@pytest.mark.parametrize("ref", ["c" + "9" * 400, "c18446744073709551616"])
def test_a_ref_too_big_for_a_window_handle_is_refused(ref):
    from vcds_bridge.screens import parse_ref
    with pytest.raises(BridgeError):
        parse_ref(ref)


def test_an_absurdly_long_channel_gets_a_plain_answer(make_bridge):
    b = make_bridge()
    r = b.handle("module", {"action": "read", "address": "53", "function": "adaptation", "channel": "9" * 5000})
    assert r["error"] == "bad_request" and "too long" in r["message"]
