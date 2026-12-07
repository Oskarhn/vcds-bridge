"""Does Windows see a Ross-Tech HEX interface on USB right now?

Splits "VCDS cannot find the adapter" into a cable/port problem (Windows sees nothing) and a driver or VCDS
problem (Windows sees it). Reads the USB enum key and asks the configuration manager which of those devices is
present; no subprocess, a few milliseconds. The device serial in the key name is never returned.
"""
from __future__ import annotations

import sys

# HEX-V2 (seen live). HEX-NET over USB uses the same vendor; add its product id here once seen live.
ROSS_TECH_USB_IDS = ("VID_0483&PID_A0CB",)
_CM_LOCATE_DEVNODE_NORMAL = 0
_CR_SUCCESS = 0


def adapter_on_usb() -> bool | None:
    """True if a Ross-Tech interface is plugged in, False if Windows sees none, None off Windows or on error."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        import winreg
        cfgmgr = ctypes.WinDLL("cfgmgr32")
        locate = cfgmgr.CM_Locate_DevNodeW
        locate.argtypes = [ctypes.POINTER(ctypes.c_uint32), ctypes.c_wchar_p, ctypes.c_uint32]
        locate.restype = ctypes.c_uint32
    except (ImportError, OSError, AttributeError):
        return None
    for usb_id in ROSS_TECH_USB_IDS:
        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"SYSTEM\CurrentControlSet\Enum\USB\{usb_id}")
        except OSError:
            continue  # never plugged in on this PC
        with key:
            for i in range(winreg.QueryInfoKey(key)[0]):
                node = ctypes.c_uint32()
                instance = rf"USB\{usb_id}\{winreg.EnumKey(key, i)}"
                if locate(ctypes.byref(node), instance, _CM_LOCATE_DEVNODE_NORMAL) == _CR_SUCCESS:
                    return True
    return False
