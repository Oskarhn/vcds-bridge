"""Where the bridge keeps its state. Kept tiny on purpose: every CLI call imports it before it reaches the daemon,
so it must not pull in dataclasses, platform or subprocess (that alone was ~100 ms per call on Windows)."""
from __future__ import annotations

import os
from pathlib import Path

IS_WINDOWS = os.name == "nt"


def state_dir() -> Path:
    """%LOCALAPPDATA%\\vcds-bridge on Windows, $XDG_STATE_HOME/vcds-bridge elsewhere. Created on first use.

    MCP clients may start us with a stripped environment, so both fall back to the documented default
    under the home folder: client and daemon must always agree on this folder, because the pipe name
    and the shared key are derived from it."""
    if IS_WINDOWS:
        local = os.environ.get("LOCALAPPDATA")
        base = (Path(local) if local else Path.home() / "AppData" / "Local") / "vcds-bridge"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "vcds-bridge"
    base.mkdir(parents=True, exist_ok=True)
    if not IS_WINDOWS:
        try:
            os.chmod(base, 0o700)
        except OSError:
            pass
    return base
