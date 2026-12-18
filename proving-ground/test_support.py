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
    from vcds_bridge import mcp_server
    root = Path(__file__).resolve().parents[1]
    want = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    src = (root / "bridge/vcds_bridge/mcp_server.py").read_text(encoding="utf-8")
    assert re.search(rf'version="{re.escape(want)}"', src)
    fallback = re.search(r'return "(\d+\.\d+\.\d+)"', (root / "bridge/vcds_bridge/updates.py").read_text(encoding="utf-8"))
    assert fallback and fallback.group(1) == want
    assert mcp_server.mcp is not None


def test_mask_covers_plates_serials_ids_shop_headers_and_cloud_folders():
    # Audit F07: none of these passed through unmasked any more.
    raw = ("License Plate: AB12345\nKennzeichen: XY 99 999\nSerial: HN1-000123\nHC123456\nVCID: 1234567890ABCDEF\n"
           "VINID: 55AA\nSerial number: S-77\nBetriebsnr.: 12345\nC:\\Users\\x\\OneDrive - Acme Corp\\Documents")
    out = support.mask(raw)
    for leaked in ("AB12345", "XY 99", "000123", "HC123456", "1234567890ABCDEF", "55AA", "S-77", "12345", "Acme"):
        assert leaked not in out, leaked


def test_the_license_holder_redaction_leaves_json_and_html_whole():
    # Audit F08: it ate the closing quote and brace, or the end of the page.
    import json
    from vcds_bridge import parsers
    assert json.loads(parsers.redact_vins('{"text":"Registered to: Jane Doe","ok":true}'))["ok"] is True
    assert parsers.redact_vins("<body>Registered to: Jane Doe</body></html>").endswith("</body></html>")


def _home_with_exe(tmp_path, monkeypatch, name="Bjørn Å"):
    home = tmp_path / name  # non-ASCII and a space, as on many Norwegian PCs
    home.mkdir()
    exe = home / "bin" / "vcds-bridge-mcp.exe"
    exe.parent.mkdir()
    exe.write_text("x")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(support, "_mcp_exe", lambda: exe)
    return home, exe


def test_setup_codex_writes_valid_utf8_toml_once_and_keeps_the_rest(tmp_path, monkeypatch):
    # Audit F01: Add-Content in Windows PowerShell 5.1 wrote ANSI bytes, which broke Codex's whole config.
    import tomllib
    home, exe = _home_with_exe(tmp_path, monkeypatch)
    cfgf = home / ".codex" / "config.toml"
    cfgf.parent.mkdir()
    cfgf.write_bytes('model = "x"\n# kommentar æøå\n[mcp_servers."other"]\ncommand = "o"\n'.encode("utf-8"))
    res = support.setup_claude(lambda q: "y", "codex")
    assert res["changed"] and Path(res["backup"]).is_file()
    data = tomllib.loads(cfgf.read_bytes().decode("utf-8"))  # strict: invalid bytes would raise
    assert data["model"] == "x" and data["mcp_servers"]["other"]["command"] == "o"
    assert data["mcp_servers"]["vcds-bridge"]["command"] == str(exe)
    assert not cfgf.read_bytes().startswith(b"\xef\xbb\xbf")
    assert not support.setup_claude(lambda q: pytest.fail("asked twice"), "codex")["changed"]


def test_setup_codex_sees_a_quoted_table_name_and_leaves_a_file_in_another_encoding_alone(tmp_path, monkeypatch):
    home, _ = _home_with_exe(tmp_path, monkeypatch)
    cfgf = home / ".codex" / "config.toml"
    cfgf.parent.mkdir()
    cfgf.write_text('[mcp_servers."vcds-bridge"]\ncommand = "x"\n', encoding="utf-8")
    assert not support.setup_claude(lambda q: pytest.fail("asked"), "codex")["changed"]
    cfgf.write_bytes(b"# \xe6\xf8\xe5 old ANSI file\n")
    res = support.setup_claude(lambda q: "y", "codex")
    assert not res["ok"] and cfgf.read_bytes() == b"# \xe6\xf8\xe5 old ANSI file\n"


def test_setup_claude_code_adds_a_stdio_entry_with_the_long_timeout(tmp_path, monkeypatch):
    home, exe = _home_with_exe(tmp_path, monkeypatch)
    f = home / ".claude.json"
    f.write_text('{"numStartups": 3, "mcpServers": {}}', encoding="utf-8")
    res = support.setup_claude(lambda q: "y", "claude-code")
    assert res["changed"]
    data = json.loads(f.read_text(encoding="utf-8"))
    assert data["numStartups"] == 3
    assert data["mcpServers"]["vcds-bridge"] == {"type": "stdio", "args": [], "env": {}, "timeout": 1_200_000,
                                                 "command": str(exe)}
    assert "Claude Code" in support._mcp_clients()


def test_doctor_sees_codex(tmp_path, monkeypatch):
    home, _ = _home_with_exe(tmp_path, monkeypatch)
    (home / ".codex").mkdir()
    (home / ".codex" / "config.toml").write_text('[mcp_servers.vcds-bridge]\ncommand = "x"\n', encoding="utf-8")
    assert "Codex" in support._mcp_clients()


def test_the_command_line_answers_version(capsys):
    from vcds_bridge import cli, updates
    with pytest.raises(SystemExit) as e:
        cli.main(["--version"])
    assert e.value.code == 0 and updates.bridge_version() in capsys.readouterr().out


def test_saving_a_setting_on_windows_keeps_read_only_from_the_older_config_file(tmp_path, monkeypatch):
    # Audit F27: the next start read the new %APPDATA% file only, so read_only silently went back to off.
    import platform
    from vcds_bridge import config
    xdg, appdata = tmp_path / "xdg", tmp_path / "appdata"
    old = xdg / "vcds-bridge" / "config.json"
    old.parent.mkdir(parents=True)
    old.write_text('{"read_only": true}', encoding="utf-8")
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.setenv("APPDATA", str(appdata))
    path = config.save_setting("vcds_exe", "C:/x/VCDS.EXE")
    assert path == appdata / "vcds-bridge" / "config.json"
    assert json.loads(path.read_text(encoding="utf-8")) == {"read_only": True, "vcds_exe": "C:/x/VCDS.EXE"}
    with pytest.raises(ValueError):
        config.save_setting("load_config", "x")  # a method of Config, not a setting
