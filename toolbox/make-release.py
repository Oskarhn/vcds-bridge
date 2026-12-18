"""Build dist/vcds-bridge-skill-<version>.zip: the skill folder with the wheel, ready to send to another PC.

    uv run python toolbox/make-release.py

The zip holds one folder, vcds-bridge/, with SKILL.md, install.ps1, the wheel, the beginner guides and SHA256SUMS.
Unzip it into the agent's skills folder (~/.claude/skills or ~/.codex/skills) or anywhere, and tell the agent to
read SKILL.md. The wheel carries vcdshelper.exe; the build refuses to go on if its hash is not the recorded one.
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skill" / "vcds-bridge"
HELPER = ROOT / "bridge" / "vcds_bridge" / "bin"
GUIDES = ("KOM-I-GANG.md", "GETTING-STARTED.md", "LICENSE")


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def check_helper() -> None:
    want = (HELPER / "vcdshelper.exe.sha256").read_text(encoding="utf-8").split()[0].lower()
    if sha256(HELPER / "vcdshelper.exe") != want:
        sys.exit("vcdshelper.exe does not match vcdshelper.exe.sha256: rebuild it with hands/build.sh first")


def build_wheel(out: Path) -> Path:
    subprocess.run(["uv", "build", "--wheel", "--out-dir", str(out), str(ROOT)], check=True)
    wheels = sorted(out.glob("vcds_bridge-*.whl"))
    if not wheels:
        sys.exit("uv build made no wheel")
    return wheels[-1]


def check_wheel_has_helper(wheel: Path) -> None:
    with zipfile.ZipFile(wheel) as z:
        if "vcds_bridge/bin/vcdshelper.exe" not in z.namelist():
            sys.exit(f"{wheel.name} has no vcdshelper.exe")


def main() -> None:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    check_helper()
    dist = ROOT / "dist"
    stage = dist / "stage" / "vcds-bridge"
    shutil.rmtree(dist / "stage", ignore_errors=True)
    stage.mkdir(parents=True)
    for old in dist.glob("vcds_bridge-*.whl"):
        old.unlink()
    wheel = build_wheel(dist)
    check_wheel_has_helper(wheel)
    shutil.copy2(wheel, stage / wheel.name)
    for f in SKILL.iterdir():
        shutil.copy2(f, stage / f.name)
    for g in GUIDES:
        shutil.copy2(ROOT / g, stage / g)
    sums = "".join(f"{sha256(f)}  {f.name}\n" for f in sorted(stage.iterdir()))
    (stage / "SHA256SUMS").write_bytes(sums.encode("utf-8"))  # LF, so sha256sum -c works on any system
    target = dist / f"vcds-bridge-skill-{version}.zip"
    target.unlink(missing_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(stage.iterdir()):
            z.write(f, f"vcds-bridge/{f.name}")
    shutil.rmtree(dist / "stage")
    print(f"{target}  {target.stat().st_size // 1024} KB  sha256 {sha256(target)}")


if __name__ == "__main__":
    main()
