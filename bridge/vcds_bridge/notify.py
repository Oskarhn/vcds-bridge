"""A quiet desktop notice for the user, for when VCDS runs out of sight.

Windows: a silent toast through the built-in Windows PowerShell (no extra modules, no console window, never
takes focus; Do Not Disturb holds it back like any toast). Linux: notify-send when installed. Elsewhere, or
when switched off (VCDS_BRIDGE_NOTIFY=0), nothing happens. It never blocks and never raises.
"""
from __future__ import annotations

import os
import shutil
import subprocess

APP = "VCDS bridge"
_AUMID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
# Title and text arrive through the environment and are XML-escaped, so no text can change the script.
_PS = (
    "[void][Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime];"
    "[void][Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom.XmlDocument,ContentType=WindowsRuntime];"
    "$t=[Security.SecurityElement]::Escape($env:VCDS_BRIDGE_TOAST_TITLE);"
    "$b=[Security.SecurityElement]::Escape($env:VCDS_BRIDGE_TOAST_TEXT);"
    "$o=[Security.SecurityElement]::Escape($env:VCDS_BRIDGE_TOAST_OPEN);"
    "$a=if($o){\" activationType='protocol' launch='$o'\"}else{''};"
    "$x=New-Object Windows.Data.Xml.Dom.XmlDocument;"
    "$x.LoadXml(\"<toast$a><visual><binding template='ToastGeneric'><text>$t</text><text>$b</text></binding>"
    "</visual><audio silent='true'/></toast>\");"
    "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:VCDS_BRIDGE_TOAST_APP)"
    ".Show([Windows.UI.Notifications.ToastNotification]::new($x))"
)
_CREATE_NO_WINDOW = 0x08000000


def enabled() -> bool:
    return os.environ.get("VCDS_BRIDGE_NOTIFY", "1").strip().lower() not in ("0", "false", "no", "off")


def command(title: str, text: str, open_path: str | None = None) -> tuple[list[str], dict[str, str]] | None:
    """The command that shows the notice on this PC, or None if there is no way to. open_path: a file or folder
    that a click on the notice opens (live 2026-12-08: clicking a notice did nothing, which the user noticed)."""
    if os.name == "nt":
        root = os.environ.get("SystemRoot", r"C:\Windows")
        ps = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        env = {**os.environ, "VCDS_BRIDGE_TOAST_TITLE": title, "VCDS_BRIDGE_TOAST_TEXT": text,
               "VCDS_BRIDGE_TOAST_APP": _AUMID, "VCDS_BRIDGE_TOAST_OPEN": _file_uri(open_path)}
        return [ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _PS], env
    tool = shutil.which("notify-send")
    if tool:
        return [tool, "--app-name", APP, title, text], dict(os.environ)
    return None


def _file_uri(path: str | None) -> str:
    if not path or not os.path.exists(path):
        return ""
    from pathlib import Path
    return Path(path).resolve().as_uri()


def can_open(path: str | None) -> bool:
    """Only the Windows toast opens a file when clicked, and only one that exists."""
    return os.name == "nt" and bool(_file_uri(path))


def notify(title: str, text: str, open_path: str | None = None) -> bool:
    """Show the notice without waiting for it. True if one was sent off."""
    if not enabled():
        return False
    cmd = command(title, text, open_path)
    if cmd is None:
        return False
    argv, env = cmd
    try:
        subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True,
                         creationflags=_CREATE_NO_WINDOW if os.name == "nt" else 0)
    except OSError:
        return False
    return True
