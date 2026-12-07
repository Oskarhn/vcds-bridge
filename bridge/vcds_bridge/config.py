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

CONFIG_FILE = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "vcds-bridge" / "config.json"
DESKTOP_FILE = Path.home() / ".local/share/applications/ross-tech-vcds.desktop"
PACKAGE_DIR = Path(__file__).resolve().parent
PACE = float(os.environ.get("VCDS_BRIDGE_PACE", "1"))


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
    visible: bool = False  # show VCDS on the user's screen; hidden runs it where it cannot get in the way
    wine_audio: bool = False  # VCDS needs no sound; Wine's audio drivers can grab or reconfigure the PC's sound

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
    if not hasattr(Config, key):
        raise ValueError(f"unknown setting {key}")
    path = _config_file()
    if platform.system() == "Windows" and os.environ.get("APPDATA"):
        path = Path(os.environ["APPDATA"]) / "vcds-bridge" / "config.json"
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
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


def _config_file() -> Path:
    """Return the active config.json path (%APPDATA%\\vcds-bridge\\config.json on Windows if present, else CONFIG_FILE)."""
    if platform.system() == "Windows":
        appdata = os.environ.get("APPDATA")
        if appdata:
            win_cfg = Path(appdata) / "vcds-bridge" / "config.json"
            if win_cfg.exists():
                return win_cfg
    # Read the environment now, not at import, so a changed XDG_CONFIG_HOME (tests, other users) is honoured.
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "vcds-bridge" / "config.json"


def load_config() -> Config:
    cfg = Config()
    cfg_file = _config_file()
    if cfg_file.exists():
        try:
            raw = json.loads(cfg_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            from .errors import BridgeError
            raise BridgeError("bad_request", f"invalid JSON in {cfg_file}: {e.msg}") from None
        if not isinstance(raw, dict):
            from .errors import BridgeError
            raise BridgeError("bad_request", f"{cfg_file} must contain a JSON object")
        for k, v in raw.items():
            if hasattr(cfg, k):
                setattr(cfg, k, v)
    env_map = {
        "VCDS_BRIDGE_WINE": "wine", "VCDS_BRIDGE_WINEPREFIX": "wineprefix",
        "VCDS_BRIDGE_WINESERVER": "wineserver", "VCDS_BRIDGE_VCDS_EXE": "vcds_exe",
        "VCDS_BRIDGE_XVFB": "xvfb",
        "VCDS_BRIDGE_RUNS_DIR": "runs_dir", "VCDS_BRIDGE_BACKEND": "backend",
        "VCDS_BRIDGE_HELPER": "helper_exe",
    }
    for env, attr in env_map.items():
        if os.environ.get(env):
            setattr(cfg, attr, os.environ[env])
    for env, attr in (("VCDS_BRIDGE_VISIBLE", "visible"), ("VCDS_BRIDGE_WINE_AUDIO", "wine_audio")):
        if os.environ.get(env):
            setattr(cfg, attr, os.environ[env].strip().lower() in ("1", "true", "yes", "on"))
    if platform.system() == "Windows":
        cfg.native_windows = True
        if cfg.backend == "wine":
            cfg.backend = "native"
        if not cfg.vcds_exe:
            cfg.vcds_exe = _find_windows_vcds_exe()
    else:
        _from_desktop(cfg)
        cfg.wine = cfg.wine or "wine"
    Path(cfg.runs_dir).mkdir(parents=True, exist_ok=True)
    if platform.system() != "Windows":
        try:
            os.chmod(cfg.runs_dir, 0o700)
        except OSError:
            pass
    return cfg
