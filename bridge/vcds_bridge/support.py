"""Help for a user on their own: `doctor` says in plain words what is missing, `support-bundle` packs what someone
helping them needs to see, masked. Neither needs the daemon or VCDS running."""
from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

from .config import Config, _registry_vcds_installs
from .parsers import redact_vins
from .paths import state_dir

SERIAL_RE = re.compile(r"\bH[0-9]{2}-[0-9]{6}\b")  # an interface's serial (HEX-V2, HEX-NET)
WSC_RE = re.compile(r"\bWSC\s*[0-9]{5}\b")  # the workshop code coding screens show: it names a shop
SHOP_RE = re.compile(r"(Shop #:)[^\n\"]*", re.I)  # Auto-Scan header: workshop, importer and equipment numbers
USER_DIR_RE = re.compile(r"((?:[\\/]|\\\\)(?:Users|home)(?:[\\/]|\\\\)+)[^\\/\"\n]+", re.I)  # also 8.3 and other case
BUNDLE_SESSIONS = 5
BUNDLE_FILE_MAX = 2_000_000
BUNDLE_SUFFIXES = {".jsonl", ".json", ".txt", ".csv", ".log"}  # text only: screenshots and pages can show the VIN


def _check(name: str, ok: bool, detail: str, fix: str = "") -> dict:
    return {"check": name, "ok": ok, "detail": detail, **({"fix": fix} if fix and not ok else {})}


def _helper_version(exe: str) -> str | None:
    try:
        r = subprocess.run([exe], input="", capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"vcdshelper (\d+\.\d+\.\d+)", r.stderr + r.stdout)
    return m.group(1) if m else None


def _running_vcds_pid() -> int | None:
    if os.name != "nt":
        return None
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq VCDS.EXE", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r'"VCDS\.EXE","(\d+)"', out, re.I)
    return int(m.group(1)) if m else None


def _mcp_clients() -> list[str]:
    """Agent apps on this PC whose settings start vcds-bridge's MCP server."""
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
    store = sorted(local.glob("Packages/Claude_*/LocalCache/Roaming/Claude*/claude_desktop_config.json"))  # Store app
    places = {"Claude Desktop": [appdata / "Claude" / "claude_desktop_config.json", *store,
                                 home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json",
                                 home / ".config" / "Claude" / "claude_desktop_config.json"],
              "Claude Code": [home / ".claude.json"]}
    found = []
    for app, files in places.items():
        for f in files:
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            # Claude Code keeps servers per project too (projects.<folder>.mcpServers)
            projects = data.get("projects")
            tables = [data.get("mcpServers"), *(p.get("mcpServers") for p in
                                                (projects.values() if isinstance(projects, dict) else ())
                                                if isinstance(p, dict))]
            if any(isinstance(t, dict) and any(re.search(r"vcds[-_]bridge", k + json.dumps(v), re.I)
                                               for k, v in t.items()) for t in tables):
                found.append(app)
                break
    return found


def doctor(cfg: Config) -> dict:
    """Each check with what it found and, when it failed, what to do. Neither VCDS nor the car is touched."""
    from .lifecycle import MIN_HELPER_VERSION
    from .procs import _check_windows_elevation
    from .unsettled import unfinished_changes
    checks = []
    exe = cfg.vcds_exe or ""
    installs = _registry_vcds_installs()
    ver = next((v for v, p in installs if Path(p) == Path(exe)), None) if exe else None
    checks.append(_check("VCDS installed", bool(exe) and Path(exe).is_file(),
                         f"{exe or 'not found'}{f' (version {ver})' if ver else ''}",
                         "Install VCDS from ross-tech.com (it needs your Ross-Tech interface), or set vcds_exe in "
                         "the bridge's config.json to where VCDS.EXE is."))
    pid = _running_vcds_pid()
    if pid:
        try:
            _check_windows_elevation(pid)
            checks.append(_check("VCDS not as Administrator", True, f"VCDS is open (pid {pid}) and the bridge can use it"))
        except Exception as e:  # noqa: BLE001 - access_denied, said in plain words below
            checks.append(_check("VCDS not as Administrator", False, str(e),
                                 "Close the VCDS window. Let the agent start VCDS, or open it normally (not 'Run as "
                                 "administrator', not from the installer's last page)."))
    hv = _helper_version(cfg.helper_exe) if os.name == "nt" else None
    want = ".".join(map(str, MIN_HELPER_VERSION))
    ok_helper = hv is not None and tuple(map(int, hv.split("."))) >= MIN_HELPER_VERSION
    if os.name == "nt":
        checks.append(_check("Bridge helper", ok_helper, f"vcdshelper {hv or 'did not start'} (needs {want}+)",
                             "Antivirus may have quarantined vcdshelper.exe: restore it, or reinstall vcds-bridge."))
    clients = _mcp_clients()
    checks.append(_check("Agent app set up", bool(clients), ", ".join(clients) or "no Claude app starts vcds-bridge",
                         "Add vcds-bridge to your agent app's MCP servers (README, 'Use it from an agent'). "
                         "Ignore this if you use another app or only the command line."))
    for name, folder in (("Run folder writable", Path(cfg.runs_dir)),):
        try:
            folder.mkdir(parents=True, exist_ok=True)
            probe = folder / f".doctor-{os.getpid()}"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            checks.append(_check(name, True, str(folder)))
        except OSError as e:
            checks.append(_check(name, False, f"{folder}: {e.strerror or e}",
                                 "Free disk space, or set runs_dir in config.json to a folder you can write."))
    left = unfinished_changes(cfg)
    checks.append(_check("No unsettled changes", not left, f"{len(left)} change(s) not confirmed" if left else "none",
                         "Start a session; the agent lists them and checks each module with you."))
    for w in cfg.warnings:
        checks.append(_check("Setting", False, w, "Fix or remove that setting in config.json."))
    return {"ok": all(c["ok"] for c in checks), "checks": checks,
            "next_step": "Connect the cable, ignition on, engine off, then: vcds-bridge port-test"
            if all(c["ok"] for c in checks) else "Fix the checks marked ok=false, top first, then run doctor again."}


def mask(text: str) -> str:
    """VINs, the VCDS license holder, interface serials and this PC's user folder out of a text."""
    home = str(Path.home())
    for form in {home, home.replace("\\", "\\\\"), home.replace("\\", "/")}:
        text = re.sub(re.escape(form), "~", text, flags=re.I)
    text = USER_DIR_RE.sub(r"\1<user>", text)  # any other spelling of a user folder (C:\users\LONGUS~1)
    return SHOP_RE.sub(r"\1 <masked>", WSC_RE.sub("WSC <masked>", SERIAL_RE.sub("<serial>", redact_vins(text))))


def bundle(cfg: Config, out_dir: str | None = None, sessions: int = BUNDLE_SESSIONS) -> dict:
    """One zip with versions, the doctor's checks, the last sessions' logs and the daemon log, all masked."""
    from .updates import bridge_version
    runs = Path(cfg.runs_dir)
    session_dirs = sorted((d for d in runs.glob("*/*") if d.is_dir() and re.fullmatch(r"\d{8}-\d{6}", d.parent.name)),
                          key=lambda d: d.stat().st_mtime)[-sessions:]  # sessions only, never a car book
    out = Path(out_dir) if out_dir else state_dir() / "support"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"vcds-bridge-support-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    about = {"bridge": bridge_version(), "python": sys.version.split()[0], "os": platform.platform(),
             "doctor": doctor(cfg)}
    files = [(f, f"runs/{d.parent.name}/{d.name}/{f.name}") for d in session_dirs for f in sorted(d.iterdir())
             if f.is_file() and f.suffix.lower() in BUNDLE_SUFFIXES]
    files += [(f, f.name) for f in sorted(state_dir().glob("daemon*.log*"))]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("about.json", mask(json.dumps(about, indent=2, default=str, ensure_ascii=False)))
        taken: set[str] = set()
        for f, name in files:
            try:
                with f.open("rb") as fh:  # a long log keeps its end: the newest lines are the ones that help
                    fh.seek(max(0, f.stat().st_size - BUNDLE_FILE_MAX))
                    text = fh.read().decode("utf-8", errors="replace")
            except OSError:
                continue  # a file in use: the rest still helps
            entry, n = mask(name), 2  # VCDS names its logs after the VIN
            while entry in taken:
                entry, n = f"{mask(name)}-{n}", n + 1
            taken.add(entry)
            z.writestr(entry, mask(text))
    return {"ok": True, "bundle": str(path), "files": len(files) + 1, "sessions": len(session_dirs),
            "note": "VINs, the license holder, interface serials and your user name are masked. Look inside before "
                    "you send it; nothing is sent by the bridge."}
