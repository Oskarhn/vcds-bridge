"""The skill folder and the release builder: what goes to another PC must hold together."""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skill" / "vcds-bridge"


def _builder():
    spec = importlib.util.spec_from_file_location("make_release", ROOT / "toolbox" / "make-release.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_skill_has_the_frontmatter_agents_need():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    head = re.match(r"---\nname: (.+)\ndescription: (.+)\n---\n", text)
    assert head and head.group(1) == "vcds-bridge" and len(head.group(2)) > 40


def test_the_skill_tells_the_agent_the_rules_that_protect_the_car():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    for must in ("user_confirmed=true", "yes in chat", "bus_quiet", "install.ps1", "doctor", "VIN"):
        assert must in text, must


def test_the_installer_is_ps5_safe_and_asks_before_it_changes_anything():
    ps = (SKILL / "install.ps1").read_text(encoding="utf-8")
    assert "param(" in ps and "[switch]$Yes" in ps
    assert ps.count("Ask \"") >= 4  # uv, the bridge, each agent app, the skill copy
    assert "&&" not in ps and "?." not in ps and "??" not in ps  # Windows PowerShell 5.1 has none of these
    assert "--force" in ps and "setup-claude --yes --app" in ps  # the bridge edits the settings files, not the script
    assert "Add-Content" not in ps and "add-json" not in ps  # ANSI writes and PowerShell quoting broke these
    assert "archive/refs/heads/main.zip" in ps  # a skill copied from GitHub has no wheel: it installs from the repo
    assert ps.isascii()  # Windows PowerShell 5.1 reads a script without a BOM as ANSI


def test_the_release_builder_refuses_a_helper_that_is_not_the_recorded_one(tmp_path, monkeypatch):
    b = _builder()
    b.check_helper()  # the repo's own helper matches its hash
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "vcdshelper.exe").write_bytes(b"not the helper")
    (fake / "vcdshelper.exe.sha256").write_text("0" * 64 + " *vcdshelper.exe\n", encoding="utf-8")
    monkeypatch.setattr(b, "HELPER", fake)
    try:
        b.check_helper()
    except SystemExit as e:
        assert "does not match" in str(e)
    else:
        raise AssertionError("a wrong helper went through")


def test_the_checksum_file_has_unix_line_endings():
    src = (ROOT / "toolbox" / "make-release.py").read_text(encoding="utf-8")
    assert 'write_bytes(sums.encode("utf-8"))' in src and "write_text(sums" not in src
