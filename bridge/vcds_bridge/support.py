"""Help for a user on their own: `doctor` says in plain words what is missing, `support-bundle` packs what someone
helping them needs to see, masked. Neither needs the daemon or VCDS running."""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

from .config import Config, _registry_vcds_installs
from .parsers import redact_vins
from .paths import state_dir

SERIAL_RE = re.compile(r"\bH[A-Z0-9]{2}-[0-9]{6}\b|\bHC[A-Z0-9]?[0-9]{5,8}\b")  # an interface's serial (HEX-V2, HEX-NET/CAN)
WSC_RE = re.compile(r"\bWSC\s*[0-9]{5}\b")  # the workshop code coding screens show: it names a shop
SHOP_RE = re.compile(r"(Shop #:|Betriebsnr\.:|Atelier:|Taller:|Warsztat:|Werkstatt:)[^\n\"<>\\]*", re.I)  # Auto-Scan header: workshop, importer and equipment numbers
IDENT_RE = re.compile(r"\b(License Plate|Kennzeichen|Plaque|Matr[ií]cula|Registreringsnummer|Skilt|VCID|VINID|Serial(?: number)?|Seriennummer)\b(\s*[:=]\s*)[^\n\"<>\\]*", re.I)  # plate, VCID and serial lines
CLOUD_DIR_RE = re.compile(r"(OneDrive - )[^\\/\"\n]+", re.I)  # a business OneDrive folder carries the organisation or a name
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


def _desktop_configs() -> list[Path]:
    """Where Claude Desktop keeps its settings. The Store app reads its own copy under Packages, so it comes first."""
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
    store = [d / "claude_desktop_config.json" for d in sorted(local.glob("Packages/Claude_*/LocalCache/Roaming/Claude*"))
             if d.is_dir()]
    return [*store, appdata / "Claude" / "claude_desktop_config.json",
            home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json",
            home / ".config" / "Claude" / "claude_desktop_config.json"]


def _mcp_exe() -> Path:
    name = "vcds-bridge-mcp" + (".exe" if os.name == "nt" else "")
    found = shutil.which("vcds-bridge-mcp")
    return Path(found) if found else Path(sys.argv[0]).resolve().with_name(name)


CODE_ENTRY = {"type": "stdio", "args": [], "env": {}, "timeout": 1_200_000}  # an Auto-Scan takes minutes


def setup_claude(ask=input, app: str = "desktop") -> dict:
    """Add vcds-bridge to an agent app's MCP servers, after a yes. app: desktop (Claude Desktop), claude-code or
    codex. Other settings stay; the old file is kept; files are written as UTF-8 without a BOM whatever the shell."""
    exe = _mcp_exe()
    if not exe.is_file():
        return {"ok": False, "detail": f"{exe} not found", "fix": "Install the bridge first (README, Install)."}
    if app == "codex":
        return _setup_codex(exe, ask)
    if app == "claude-code":
        target = Path.home() / ".claude.json"
        if not target.is_file():
            return {"ok": False, "detail": f"{target} not found", "fix": "Start Claude Code once, then run this again."}
    else:
        # The Store app's own folder wins when it exists: it never reads %APPDATA%\Claude, even if an old file is there.
        target = next((f for f in _desktop_configs() if f.parent.is_dir()), None)
    if target is None:
        return {"ok": False, "detail": "Claude Desktop's settings folder was not found",
                "fix": "Install Claude Desktop, start it once, then run this again."}
    try:
        text = target.read_text(encoding="utf-8-sig").strip() if target.is_file() else ""  # Notepad adds a BOM
        data = json.loads(text) if text else {}
    except (OSError, ValueError) as e:
        return {"ok": False, "detail": f"{target} could not be read: {e}",
                "fix": "Fix or remove that file by hand; it was left as it is."}
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(data, dict) or not isinstance(servers, (dict, type(None))):
        return {"ok": False, "detail": f"{target} is not laid out as expected", "fix": "It was left as it is."}
    old = (servers or {}).get("vcds-bridge")
    base = CODE_ENTRY if app == "claude-code" else {}
    entry = {**base, **(old if isinstance(old, dict) else {}), "command": str(exe)}  # a hand-set env or args stays
    if old == entry:
        return {"ok": True, "changed": False, "file": str(target), "detail": "already set up"}
    try:
        yes = ask(f"Add vcds-bridge to {'Claude Code' if app == 'claude-code' else 'Claude Desktop'} ({target})? "
                  f"Quit the app first; a copy of the old file is kept. [y/N] ")
    except EOFError:
        yes = ""
    if yes.strip().lower() not in ("y", "yes", "j", "ja"):
        return {"ok": True, "changed": False, "file": str(target), "detail": "nothing changed (you said no)"}
    backup = None
    new = {**data, "mcpServers": {**(servers or {}), "vcds-bridge": entry}}
    tmp = target.with_name(target.name + ".tmp")
    try:
        if target.is_file():
            backup = target.with_name(f"{target.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
            shutil.copy2(target, backup)
        tmp.write_text(json.dumps(new, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, target)
    except OSError as e:
        tmp.unlink(missing_ok=True)
        return {"ok": False, "detail": f"{target} could not be written: {e}",
                "fix": "Quit Claude Desktop completely and try again; the old file is unchanged."}
    return {"ok": True, "changed": True, "file": str(target), "backup": str(backup) if backup else None,
            "next_step": "Start Claude Desktop (quit it fully first if it was open, also from the taskbar tray)."}


def _codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _setup_codex(exe: Path, ask) -> dict:
    """Codex keeps its MCP servers as tables in ~/.codex/config.toml: append ours, once, as UTF-8 without a BOM."""
    target = _codex_home() / "config.toml"
    try:
        text = target.read_text(encoding="utf-8-sig") if target.is_file() else ""
    except (OSError, ValueError) as e:  # a file in another encoding is left alone: appending would corrupt it
        return {"ok": False, "detail": f"{target} could not be read as UTF-8: {e}", "fix": "It was left as it is."}
    if re.search(r'^\s*\[mcp_servers\.(?:"vcds-bridge"|\'vcds-bridge\'|vcds-bridge)\]', text, re.M):
        return {"ok": True, "changed": False, "file": str(target), "detail": "already set up"}
    try:
        yes = ask(f"Add vcds-bridge to Codex ({target})? A copy of the old file is kept. [y/N] ")
    except EOFError:
        yes = ""
    if yes.strip().lower() not in ("y", "yes", "j", "ja"):
        return {"ok": True, "changed": False, "file": str(target), "detail": "nothing changed (you said no)"}
    table = (f'\n[mcp_servers.vcds-bridge]\ncommand = {json.dumps(str(exe), ensure_ascii=False)}\n'
             "startup_timeout_sec = 30\ntool_timeout_sec = 1200\n")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        backup = None
        if target.is_file():
            backup = target.with_name(f"{target.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
            shutil.copy2(target, backup)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes((text + table).encode("utf-8"))
        os.replace(tmp, target)
    except OSError as e:
        return {"ok": False, "detail": f"{target} could not be written: {e}", "fix": "The old file is unchanged."}
    return {"ok": True, "changed": True, "file": str(target), "backup": str(backup) if backup else None,
            "next_step": "Start Codex again so it sees the vcds_* tools."}


def _mcp_clients() -> list[str]:
    """Agent apps on this PC whose settings start vcds-bridge's MCP server."""
    places = {"Claude Desktop": _desktop_configs(), "Claude Code": [Path.home() / ".claude.json"]}
    found = []
    try:
        if re.search(r"^\s*\[mcp_servers\.[\"']?vcds-bridge", (_codex_home() / "config.toml").read_text(
                encoding="utf-8-sig"), re.M):
            found.append("Codex")
    except (OSError, ValueError):
        pass
    for app, files in places.items():
        for f in files:
            try:
                data = json.loads(f.read_text(encoding="utf-8-sig"))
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
                         "Run vcds-bridge setup-claude --app desktop|claude-code|codex for the app you use (README, "
                         "'Connect your agent'). Ignore this only if you use another app or the command line."))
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
    left = unfinished_changes()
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
    text = CLOUD_DIR_RE.sub(r"\1<org>", IDENT_RE.sub(r"\1\2<masked>", text))
    text = SHOP_RE.sub(r"\1 <masked>", redact_vins(text))  # before the others: their <masked> would end its line
    return WSC_RE.sub("WSC <masked>", SERIAL_RE.sub("<serial>", text))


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
                    start = max(0, f.stat().st_size - BUNDLE_FILE_MAX)
                    fh.seek(start)
                    if start:
                        fh.readline()  # the cut can fall inside a token: start at the next whole line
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
