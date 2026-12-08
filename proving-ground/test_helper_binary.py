"""The shipped vcdshelper.exe is the one its checksum and its source describe."""
import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "bridge" / "vcds_bridge" / "bin" / "vcdshelper.exe"


def test_the_shipped_helper_matches_its_checksum():
    want = (EXE.parent / "vcdshelper.exe.sha256").read_text().split()[0]
    assert hashlib.sha256(EXE.read_bytes()).hexdigest() == want, "rebuild with ./hands/build.sh (it writes both)"


def test_the_shipped_helper_is_built_from_the_source_version():
    ver = re.search(r'#define HELPER_VERSION "([^"]+)"', (ROOT / "hands" / "vcdshelper.c").read_text()).group(1)
    assert ver.encode() in EXE.read_bytes(), f"vcdshelper.exe was not rebuilt after the source became {ver}"
