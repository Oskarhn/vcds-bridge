"""Locating VCDS, Wine and the helper.

Resolution order for every setting: environment variable, then
~/.config/vcds-bridge/config.json, then auto-detection from the GNOME
launcher (ross-tech-vcds.desktop), then built-in defaults.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path

from .paths import state_dir  # noqa: F401  (re-exported: session, garage and toolbox import it from here)

DESKTOP_FILE = Path.home() / ".local/share/applications/ross-tech-vcds.desktop"
PACKAGE_DIR = Path(__file__).resolve().parent


def env_float(name: str, default: float) -> float:
    """A number from the environment; a typo there falls back to the default instead of stopping the bridge."""
    try:
        v = float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default
    return v if v == v and v >= 0 else default  # no NaN, no negatives


PACE = env_float("VCDS_BRIDGE_PACE", 1.0)


def _default_runtime_dir() -> None:
    """MCP clients start servers with a minimal env; Wine and the daemon socket need XDG_RUNTIME_DIR."""
    if os.name == "nt" or os.environ.get("XDG_RUNTIME_DIR"):
        return
    d = f"/run/user/{os.getuid()}"
    try:
        st = os.stat(d)
    except OSError:
        return
    if st.st_uid == os.getuid() and not st.st_mode & 0o077:
        os.environ["XDG_RUNTIME_DIR"] = d


_default_runtime_dir()


def pause(seconds: float) -> None:
    """Sleep scaled by VCDS_BRIDGE_PACE (tests on the simulator use 0)."""
    if seconds > 0 and PACE > 0:
        time.sleep(seconds * PACE)


@dataclass
class Config:
    native_windows: bool = False
    wine: str | None = None
    wineprefix: str | None = None
    wineserver: str | None = None
    winearch: str | None = None
    vcds_exe: str | None = None
    helper_exe: str = str(PACKAGE_DIR / "bin" / "vcdshelper.exe")
    xvfb: str | None = None
    runs_dir: str = field(default_factory=lambda: str(state_dir() / "runs"))
    backend: str = "wine"  # wine | native | sim
    library_dir: str | None = None  # the car book; None means <Documents>/VCDS Bridge
    visible: bool = True  # VCDS on the user's screen, so they can follow every click; False runs it out of sight
    read_only: bool = False  # sessions start read-only: nothing that can change the car is sent
    wine_audio: bool = False  # VCDS needs no sound; Wine's audio drivers can grab or reconfigure the PC's sound
    warnings: list[str] = field(default_factory=list)  # settings that were wrong and what the bridge did instead

    def wine_env(self, display: str | None) -> dict[str, str]:
        env = dict(os.environ)
        if self.wineprefix:
            env["WINEPREFIX"] = self.wineprefix
        if self.wineserver:
            env["WINESERVER"] = self.wineserver
        if self.winearch:
            env["WINEARCH"] = self.winearch
        env.setdefault("WINEDEBUG", "-all")
        if not self.wine_audio and not self.native_windows:
            # Seen on Fedora: sound on the PC cut out while VCDS ran under Wine. Wine opens the audio system when
            # a program starts; with its drivers off it opens nothing, and VCDS works the same.
            off = "winepulse.drv,winealsa.drv,wineoss.drv,winecoreaudio.drv=d"
            env["WINEDLLOVERRIDES"] = f"{env['WINEDLLOVERRIDES']};{off}" if env.get("WINEDLLOVERRIDES") else off
        if display:
            env["DISPLAY"] = display
            env.pop("WAYLAND_DISPLAY", None)  # keep Wine on X11 for the chosen display
        return env

    def vcds_dir(self) -> Path | None:
        return Path(self.vcds_exe).parent if self.vcds_exe else None

    def unix_path_to_wine(self, p: Path) -> str:
        if self.native_windows or self.backend == "sim":
            return str(p)
        return "Z:" + str(Path(p).resolve()).replace("/", "\\")


def _from_desktop(cfg: Config) -> None:
    if not DESKTOP_FILE.exists():
        return
    exec_line = None
    for line in DESKTOP_FILE.read_text(errors="replace").splitlines():
        if line.startswith("Exec="):
            exec_line = line[5:]
    if not exec_line:
        return
    parts = shlex.split(exec_line)
    if parts and parts[0].endswith("env"):
        parts = parts[1:]
    rest = []
    for p in parts:
        if "=" in p and not rest and p.split("=", 1)[0].isupper():
            k, v = p.split("=", 1)
            if k == "WINEPREFIX":
                cfg.wineprefix = cfg.wineprefix or v
            elif k == "WINESERVER":
                cfg.wineserver = cfg.wineserver or v
            elif k == "WINEARCH":
                cfg.winearch = cfg.winearch or v
        else:
            rest.append(p)
    if len(rest) >= 2:
        cfg.wine = cfg.wine or rest[0]
        exe = rest[1]
        if exe.lower().endswith(".exe"):
            cfg.vcds_exe = cfg.vcds_exe or exe


_UNINSTALL_KEYS = (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                   r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall")


def _version_key(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v or ""))


def _registry_vcds_installs() -> list[tuple[str, str]]:
    """(version, VCDS.EXE path) from the installer's Uninstall entries; finds installs on other drives."""
    try:
        import winreg
    except ImportError:
        return []
    found: list[tuple[str, str]] = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for base in _UNINSTALL_KEYS:
            try:
                root = winreg.OpenKey(hive, base)
            except OSError:
                continue
            with root:
                for i in range(winreg.QueryInfoKey(root)[0]):
                    try:
                        with winreg.OpenKey(root, winreg.EnumKey(root, i)) as k:
                            vals = {}
                            for name in ("DisplayName", "Publisher", "DisplayVersion", "DisplayIcon",
                                         "InstallLocation", "UninstallString"):
                                try:
                                    vals[name] = str(winreg.QueryValueEx(k, name)[0])
                                except OSError:
                                    vals[name] = ""
                    except OSError:
                        continue
                    if "ross-tech" not in vals["Publisher"].lower() or \
                            not vals["DisplayName"].upper().startswith("VCDS"):
                        continue  # VCIConfig and other Ross-Tech tools have their own entries
                    exe = _exe_from_uninstall(vals)
                    if exe:
                        found.append((vals["DisplayVersion"], exe))
    return sorted(found, key=lambda f: _version_key(f[0]), reverse=True)


def _exe_from_uninstall(vals: dict) -> str | None:
    icon = vals["DisplayIcon"].split(",")[0].strip().strip('"')
    dirs = [Path(icon).parent] if icon.lower().endswith(".exe") else []
    for raw in (vals["InstallLocation"], vals["UninstallString"]):
        raw = raw.strip().strip('"')
        if raw:
            p = Path(raw)
            dirs.append(p.parent if p.suffix.lower() == ".exe" else p)
    for d in dirs:
        cand = d / "VCDS.EXE"
        if cand.is_file():
            return str(cand)
    return None


def _fixed_drives() -> list[str]:
    """Letters of local hard drives (no network, CD or removable drives, which can hang or prompt)."""
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        mask = k32.GetLogicalDrives()
        return [chr(65 + i) for i in range(26) if mask >> i & 1 and k32.GetDriveTypeW(f"{chr(65 + i)}:\\") == 3]
    except (AttributeError, OSError):
        return []


def save_setting(key: str, value) -> Path:
    """Remember one setting in the user's config.json (keeping the rest), so the next start needs no help."""
    if key not in _BOOL_KEYS + _STR_KEYS:
        raise ValueError(f"unknown setting {key}")
    source = _config_file()  # the file the next start reads: its other keys (read_only!) must survive the move
    path = source
    if platform.system() == "Windows" and os.environ.get("APPDATA"):
        path = Path(os.environ["APPDATA"]) / "vcds-bridge" / "config.json"
    data = {}
    if source.exists():
        try:
            data = json.loads(source.read_text(encoding="utf-8-sig"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            data = {}
    data = {**(data if isinstance(data, dict) else {}), key: value}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return path


def _find_windows_vcds_exe() -> str:
    """Locate VCDS.EXE on Windows: the installer's registry entry (newest version) first, then the usual folders,
    including localized installs like VCDS-DRV."""
    installs = _registry_vcds_installs()
    if installs:
        return installs[0][1]
    drive = os.environ.get("SystemDrive", "C:") + "\\"
    roots = [Path(drive) / "Ross-Tech"] + [Path(os.environ[v]) / "Ross-Tech"
                                          for v in ("ProgramFiles(x86)", "ProgramFiles") if os.environ.get(v)]
    roots += [Path(f"{d}:\\Ross-Tech") for d in _fixed_drives() if f"{d}:\\" != drive.upper()]
    for root in roots:
        cand = root / "VCDS" / "VCDS.EXE"
        if cand.is_file():
            return str(cand)
    for root in roots:
        if root.is_dir():
            for cand in sorted(root.glob("VCDS*/VCDS.EXE")):
                if cand.is_file():
                    return str(cand)
    return str(Path(drive) / "Ross-Tech" / "VCDS" / "VCDS.EXE")


def _check_vcds_exe(cfg: Config) -> None:
    """A VCDS path that is gone or is not VCDS (a typo, an uninstalled copy, another program) is replaced by
    the VCDS that is installed, if there is one."""
    if cfg.backend == "sim":
        return
    given = cfg.vcds_exe
    if given and _looks_like_vcds(given) and Path(given).is_file():
        return
    found = _find_windows_vcds_exe()
    if not given:
        cfg.vcds_exe = found
        return
    why = "is not VCDS" if not _looks_like_vcds(given) else "does not exist"
    if Path(found).is_file():
        cfg.vcds_exe = found
        cfg.warnings.append(f"vcds_exe {given} {why}; using the installed VCDS at {found}")
    elif not _looks_like_vcds(given):
        cfg.vcds_exe = found  # never start another program in VCDS's place
        cfg.warnings.append(f"vcds_exe {given} is not VCDS; ignored it")


def _config_file() -> Path:
    """Return the active config.json path (%APPDATA%\\vcds-bridge\\config.json on Windows if present, else under XDG_CONFIG_HOME)."""
    if platform.system() == "Windows":
        appdata = os.environ.get("APPDATA")
        if appdata:
            win_cfg = Path(appdata) / "vcds-bridge" / "config.json"
            if win_cfg.exists():
                return win_cfg
    # Read the environment now, not at import, so a changed XDG_CONFIG_HOME (tests, other users) is honoured.
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "vcds-bridge" / "config.json"


_TRUE = ("1", "true", "yes", "on")
_FALSE = ("0", "false", "no", "off", "")
_BOOL_KEYS = ("visible", "wine_audio", "read_only")
_STR_KEYS = ("wine", "wineprefix", "wineserver", "winearch", "vcds_exe", "helper_exe", "xvfb", "runs_dir", "backend",
             "library_dir")


def _read_config_file(cfg: Config, path: Path) -> None:
    """Take what is usable from config.json. A file that cannot be read is moved aside (kept for the user) so
    the next start is clean; a value of the wrong kind is skipped. Either way the bridge starts and says so."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))  # -sig: Notepad may save with a BOM
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as e:
        raw, why = None, f"not valid JSON ({getattr(e, 'msg', e)})"
    else:
        why = "" if isinstance(raw, dict) else "not a JSON object"
    if why:
        aside = path.with_name("config.broken.json")
        try:
            os.replace(path, aside)
            cfg.warnings.append(f"{path} was {why}; moved it to {aside} and started with default settings")
        except OSError:
            cfg.warnings.append(f"{path} was {why}; ignored it and started with default settings")
        return
    for k, v in raw.items():
        if k in _BOOL_KEYS:
            b = v if isinstance(v, bool) else (str(v).strip().lower() in _TRUE if str(v).strip().lower()
                                               in _TRUE + _FALSE else None)
            if b is None:
                cfg.warnings.append(f"config.json: {k}={v!r} is not true/false; ignored")
            else:
                setattr(cfg, k, b)
        elif k in _STR_KEYS:
            if isinstance(v, str) or v is None:
                setattr(cfg, k, v)
            else:
                cfg.warnings.append(f"config.json: {k}={v!r} is not text; ignored")
        # unknown keys (notes, settings of a newer bridge) are left alone


def _looks_like_vcds(exe: str | None) -> bool:
    if not exe:
        return False
    p = Path(exe)
    return p.name.upper().startswith("VCDS") and p.suffix.upper() == ".EXE"


def load_config() -> Config:
    """Never fails: a wrong setting is replaced by a working default and reported in cfg.warnings."""
    cfg = Config()
    cfg_file = _config_file()
    if cfg_file.exists():
        _read_config_file(cfg, cfg_file)
    env_map = {
        "VCDS_BRIDGE_WINE": "wine", "VCDS_BRIDGE_WINEPREFIX": "wineprefix",
        "VCDS_BRIDGE_WINESERVER": "wineserver", "VCDS_BRIDGE_VCDS_EXE": "vcds_exe",
        "VCDS_BRIDGE_XVFB": "xvfb",
        "VCDS_BRIDGE_RUNS_DIR": "runs_dir", "VCDS_BRIDGE_BACKEND": "backend",
        "VCDS_BRIDGE_HELPER": "helper_exe", "VCDS_BRIDGE_LIBRARY": "library_dir",
    }
    for env, attr in env_map.items():
        if os.environ.get(env):
            setattr(cfg, attr, os.environ[env])
    for env, attr in (("VCDS_BRIDGE_VISIBLE", "visible"), ("VCDS_BRIDGE_WINE_AUDIO", "wine_audio"),
                      ("VCDS_BRIDGE_READ_ONLY", "read_only")):
        if os.environ.get(env):
            setattr(cfg, attr, os.environ[env].strip().lower() in _TRUE)
    if cfg.backend not in ("wine", "native", "sim"):
        cfg.warnings.append(f"backend={cfg.backend!r} is unknown; using the default")
        cfg.backend = "wine"
    if platform.system() == "Windows":
        cfg.native_windows = True
        if cfg.backend == "wine":
            cfg.backend = "native"
        _check_vcds_exe(cfg)
    else:
        _from_desktop(cfg)
        cfg.wine = cfg.wine or "wine"
    try:
        Path(cfg.runs_dir).mkdir(parents=True, exist_ok=True)
    except OSError as e:
        default = str(state_dir() / "runs")
        cfg.warnings.append(f"runs_dir {cfg.runs_dir} cannot be used ({e.strerror or e}); saving runs in {default}")
        cfg.runs_dir = default
        Path(cfg.runs_dir).mkdir(parents=True, exist_ok=True)
    if platform.system() != "Windows":
        try:
            os.chmod(cfg.runs_dir, 0o700)
        except OSError:
            pass
    return cfg
