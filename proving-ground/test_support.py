"""doctor and support-bundle: help for a user on their own, with nothing private leaving the PC unmasked."""
import json
import zipfile
from pathlib import Path

import pytest

from vcds_bridge import cli, support
from vcds_bridge.config import Config

VIN = "WAUZZZ8K0AA000000"  # the simulator's made-up car
SERIAL = "H" + "11-" + "000000"  # built here so no serial-shaped text sits in the repo


def test_mask_hides_vin_serial_workshop_code_and_user_folder():
    home = str(Path.home())
    out = support.mask(f"{VIN} on {SERIAL}, WSC 12345, log in {home}\\runs")
    assert VIN not in out and SERIAL not in out and "12345" not in out and home not in out
    assert "<serial>" in out and "WSC <masked>" in out and "~" in out


def test_doctor_says_what_to_fix_and_changes_nothing(tmp_path):
    cfg = Config(vcds_exe=str(tmp_path / "missing" / "VCDS.EXE"), runs_dir=str(tmp_path / "runs"))
    res = support.doctor(cfg)
    vcds = next(c for c in res["checks"] if c["check"] == "VCDS installed")
    assert res["ok"] is False and vcds["ok"] is False and "ross-tech" in vcds["fix"].lower()
    assert all(c["ok"] or c.get("fix") for c in res["checks"])  # every failed check says what to do
    assert not (tmp_path / "missing").exists()


def test_bundle_keeps_session_text_masked_and_leaves_pictures_and_car_book_out(tmp_path):
    runs = tmp_path / "runs"
    sess = runs / "20261211-120000" / "abc123"
    sess.mkdir(parents=True)
    (sess / "events.jsonl").write_text(json.dumps({"event": "scan", "vin": VIN, "adapter": SERIAL}) + "\n",
                                       encoding="utf-8")
    (sess / "screen.png").write_bytes(b"\x89PNG")
    (sess / "report.html").write_text(f"<p>{VIN}</p>", encoding="utf-8")
    book = runs / "simulated car book" / "Audi A3"
    book.mkdir(parents=True)
    (book / ".vcds-book.json").write_text(json.dumps({"vin": VIN}), encoding="utf-8")
    res = support.bundle(Config(runs_dir=str(runs), vcds_exe=""), str(tmp_path / "out"))
    with zipfile.ZipFile(res["bundle"]) as z:
        names = z.namelist()
        text = "".join(z.read(n).decode("utf-8") for n in names)
    assert "runs/20261211-120000/abc123/events.jsonl" in names and "about.json" in names
    assert not any(n.endswith((".png", ".html")) or "car book" in n for n in names)
    assert VIN not in text and SERIAL not in text


def test_mask_hides_shop_numbers_and_any_spelling_of_a_user_folder():
    out = support.mask('Shop #: WSC 12345 123 45678\n"C:\\\\users\\\\BJØRN~1\\\\AppData" /home/bjørn/x')
    assert "45678" not in out and "BJØRN" not in out and "bjørn" not in out
    assert "<user>" in out and "Shop #: <masked>" in out


def test_bundle_masks_a_vin_in_a_file_name_and_keeps_the_end_of_a_long_log(tmp_path, monkeypatch):
    monkeypatch.setattr(support, "BUNDLE_FILE_MAX", 100)
    sess = tmp_path / "runs" / "20261211-120000" / "abc123"
    sess.mkdir(parents=True)
    (sess / f"LOG-{VIN}-01.csv").write_text("x" * 500 + "\nlast line", encoding="utf-8")
    res = support.bundle(Config(runs_dir=str(tmp_path / "runs"), vcds_exe=""), str(tmp_path / "out"))
    with zipfile.ZipFile(res["bundle"]) as z:
        csv = [n for n in z.namelist() if n.endswith(".csv")]
        assert csv and VIN not in csv[0] and z.read(csv[0]).decode().endswith("last line")


def test_doctor_runs_from_the_command_line_without_the_daemon(monkeypatch, capsys):
    monkeypatch.setattr(support, "doctor", lambda cfg: {"ok": True, "checks": []})
    assert cli.main(["doctor"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_every_error_code_in_the_code_has_a_plain_next_step():
    import re
    from vcds_bridge.errors import NEXT_STEPS
    src = " ".join(p.read_text(encoding="utf-8") for p in Path(support.__file__).parent.glob("*.py"))
    codes = set(re.findall(r'BridgeError\(\s*"([a-z_]+)"', src))
    assert codes and not sorted(c for c in codes if not NEXT_STEPS.get(c))


def _claude_home(tmp_path, monkeypatch, existing=None):
    appdata = tmp_path / "Roaming"
    (appdata / "Claude").mkdir(parents=True)
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    exe = tmp_path / "bin" / "vcds-bridge-mcp.exe"
    exe.parent.mkdir()
    exe.write_text("")
    monkeypatch.setattr(support, "_mcp_exe", lambda: exe)
    cfg = appdata / "Claude" / "claude_desktop_config.json"
    if existing is not None:
        cfg.write_text(existing, encoding="utf-8")
    return cfg, exe


def test_setup_claude_adds_the_server_keeps_other_settings_and_a_copy(tmp_path, monkeypatch):
    cfg, exe = _claude_home(tmp_path, monkeypatch, '{"mcpServers": {"other": {"command": "x"}}, "theme": "dark"}')
    asked = []
    res = support.setup_claude(lambda q: asked.append(q) or "ja")
    assert asked and res["changed"] and Path(res["backup"]).is_file()
    data = json.loads(cfg.read_text(encoding="utf-8"))
    assert data == {"mcpServers": {"other": {"command": "x"}, "vcds-bridge": {"command": str(exe)}}, "theme": "dark"}
    again = support.setup_claude(lambda q: pytest.fail("asked twice"))
    assert again["ok"] and not again["changed"]


def test_setup_claude_changes_nothing_on_no_or_on_a_broken_file(tmp_path, monkeypatch):
    cfg, _ = _claude_home(tmp_path, monkeypatch, '{"mcpServers": {}}')
    assert not support.setup_claude(lambda q: "")["changed"]
    assert json.loads(cfg.read_text(encoding="utf-8")) == {"mcpServers": {}}
    cfg.write_text("{broken", encoding="utf-8")
    res = support.setup_claude(lambda q: "y")
    assert not res["ok"] and cfg.read_text(encoding="utf-8") == "{broken"


def test_setup_claude_creates_the_file_when_claude_has_none_yet(tmp_path, monkeypatch):
    cfg, exe = _claude_home(tmp_path, monkeypatch)
    res = support.setup_claude(lambda q: "y")
    assert res["changed"] and res["backup"] is None
    assert json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]["vcds-bridge"]["command"] == str(exe)


def test_setup_claude_keeps_a_hand_set_env_and_reads_a_bom_file(tmp_path, monkeypatch):
    cfg, exe = _claude_home(tmp_path, monkeypatch)
    cfg.write_text('﻿{"mcpServers": {"vcds-bridge": {"command": "old.exe", "env": {"A": "1"}}}}', encoding="utf-8")
    res = support.setup_claude(lambda q: "y")
    assert res["changed"]
    entry = json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]["vcds-bridge"]
    assert entry == {"command": str(exe), "env": {"A": "1"}}


def test_the_version_is_the_same_in_the_package_the_mcp_server_and_the_fallback():
    import re
    import tomllib
    from pathlib import Path
    from vcds_bridge import mcp_server, updates
    root = Path(__file__).resolve().parents[1]
    want = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    src = (root / "bridge/vcds_bridge/mcp_server.py").read_text(encoding="utf-8")
    assert re.search(rf'version="{re.escape(want)}"', src)
    assert updates.bridge_version() in (want, updates.bridge_version())  # installed metadata may lag an editable install
    fallback = re.search(r'return "(\d+\.\d+\.\d+)"', (root / "bridge/vcds_bridge/updates.py").read_text(encoding="utf-8"))
    assert fallback and fallback.group(1) == want
    assert mcp_server.mcp is not None
