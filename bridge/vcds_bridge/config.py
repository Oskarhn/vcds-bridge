"""Locating VCDS, Wine and the helper.

Resolution order for every setting: environment variable, then
~/.config/vcds-bridge/config.json, then auto-detection from the GNOME
launcher (ross-tech-vcds.desktop), then built-in defaults.
"""
from __future__ import annotations

import json
import os
import platform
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

    def wine_env(self, display: str | None) -> dict[str, str]:
        env = dict(os.environ)
        if self.wineprefix:
            env["WINEPREFIX"] = self.wineprefix
        if self.wineserver:
            env["WINESERVER"] = self.wineserver
        if self.winearch:
            env["WINEARCH"] = self.winearch
        env.setdefault("WINEDEBUG", "-all")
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


def _find_windows_vcds_exe() -> str:
    """Locate VCDS.EXE on Windows, including localized installs like VCDS-DRV."""
    exact = (
        Path(r"C:\Ross-Tech\VCDS\VCDS.EXE"),
        Path(r"C:\Program Files (x86)\Ross-Tech\VCDS\VCDS.EXE"),
        Path(r"C:\Program Files\Ross-Tech\VCDS\VCDS.EXE"),
    )
    for cand in exact:
        if cand.is_file():
            return str(cand)
    for root in (Path(r"C:\Ross-Tech"), Path(r"C:\Program Files (x86)\Ross-Tech"), Path(r"C:\Program Files\Ross-Tech")):
        if root.is_dir():
            for cand in sorted(root.glob("VCDS*/VCDS.EXE")):
                if cand.is_file():
                    return str(cand)
    return r"C:\Ross-Tech\VCDS\VCDS.EXE"


def _config_file() -> Path:
    """Return the active config.json path (%APPDATA%\\vcds-bridge\\config.json on Windows if present, else CONFIG_FILE)."""
    if platform.system() == "Windows":
        appdata = os.environ.get("APPDATA")
        if appdata:
            win_cfg = Path(appdata) / "vcds-bridge" / "config.json"
            if win_cfg.exists():
                return win_cfg
    return CONFIG_FILE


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
