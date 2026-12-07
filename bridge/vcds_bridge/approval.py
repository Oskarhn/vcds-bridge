"""Change plans, and the one desktop dialog that gives an agent full access.

A plan freezes what the user was shown (module, function, parameters, vehicle). execute re-checks that
nothing changed since, needs the user's yes (asked in chat, or full access), and runs once.

The desktop dialog is asked only for full access. The approver is chosen by the daemon, never by an
MCP/CLI argument; the scripted approver used by tests only works with the simulated backend.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import uuid
from dataclasses import asdict, dataclass, field

from .errors import BridgeError

CHANGE_KINDS = {
    "basic_settings": "Basic Settings - 04",
    "coding": "Coding - 07",
    "adaptation": "Adaptation - 10",
    "output_test": "Output Tests - 03",
    "security_access": "Security Access - 16",
}


@dataclass
class ChangePlan:
    kind: str
    module: str | None
    vcds_function: str
    params: dict
    expected_effect: str
    preconditions: list[str]
    vehicle: dict
    plan_id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    state: str = "prepared"  # prepared | approved | executed | invalidated | failed
    shown_digest: str = ""  # frozen at prepare: what the user was shown

    def __post_init__(self):
        self.shown_digest = self.shown_digest or self.digest()

    def digest(self) -> str:
        body = {"kind": self.kind, "module": self.module, "fn": self.vcds_function, "params": self.params,
                "pre": self.preconditions, "vehicle": self.vehicle}
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]

    def describe(self) -> str:
        v = self.vehicle
        lines = [
            f"Plan {self.plan_id}  (digest {self.digest()})",
            f"Vehicle session: {v.get('session')}  VIN: {v.get('vin') or v.get('vin_redacted') or 'unknown'}",
            f"Module: {self.module or '-'}   Part No: {v.get('part_no') or 'unknown'}",
            f"VCDS function: {self.vcds_function}",
            "Parameters: " + json.dumps(self.params, ensure_ascii=False),
            f"Expected effect: {self.expected_effect}",
            "Preconditions: " + ("; ".join(self.preconditions) or "-"),
        ]
        return "\n".join(lines)

    def public(self) -> dict:
        d = asdict(self)
        d["digest"] = self.digest()
        d["summary"] = self.describe()
        return d


# MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2 (No is the default) | MB_SYSTEMMODAL | MB_SETFOREGROUND | MB_TOPMOST.
# The daemon has no window of its own, so without TOPMOST the box can open behind whatever the user is looking at.
MB_FLAGS = 0x04 | 0x30 | 0x100 | 0x1000 | 0x10000 | 0x40000
IDYES = 6


def _windows_yes_no(title: str, text: str, timeout: int) -> bool:
    """Ask on the user's desktop and give up after `timeout` s, so an unanswered box never holds the session.

    MessageBoxTimeoutW has shipped in user32 since Windows XP but is undocumented. It answers 32000 when time
    runs out, which counts as No. If it is ever missing, plain MessageBoxW still asks, only without the limit."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    timed = getattr(user32, "MessageBoxTimeoutW", None)
    if timed is None:
        return user32.MessageBoxW(None, text, title, MB_FLAGS) == IDYES
    timed.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT, wintypes.WORD,
                      wintypes.DWORD]
    timed.restype = ctypes.c_int
    return timed(None, text, title, MB_FLAGS, 0, max(1, int(timeout)) * 1000) == IDYES


class GuiApprover:
    """Local approval dialog on the user's own display (zenity on Linux, MessageBoxW on Windows)."""

    name = "windows" if os.name == "nt" else "zenity"

    def ask(self, title: str, text: str, timeout: int = 180) -> bool:
        if os.name == "nt":
            import ctypes
            # MB_YESNO (0x04) | MB_ICONWARNING (0x30) | MB_DEFBUTTON2 (0x100)
            # | MB_SYSTEMMODAL (0x1000) | MB_SETFOREGROUND (0x10000) | MB_TOPMOST (0x40000); IDYES == 6.
            return ctypes.windll.user32.MessageBoxW(0, text, title, 0x00051134) == 6
        exe = shutil.which("zenity")
        if not exe:
            raise BridgeError("approval_denied", "no local approval dialog available (install zenity)")
        env = dict(os.environ)
        try:
            r = subprocess.run([exe, "--question", "--no-markup", "--default-cancel", f"--title={title}",
                                f"--text={text}", "--ok-label=Give full access", "--cancel-label=Keep asking",
                                "--width=640", f"--timeout={timeout}"], env=env, capture_output=True, text=True,
                               timeout=timeout + 10)
        except subprocess.TimeoutExpired:
            return False
        if r.returncode == 0:
            return True
        if r.returncode in (1, 5):  # 1 = Cancel/closed, 5 = timeout
            return False
        err = (r.stderr or "").strip().splitlines()
        raise BridgeError("approval_denied",
                          f"could not display the local approval dialog (zenity exit {r.returncode}: {err[-1] if err else 'no display'})")


class ScriptedApprover:
    """Test double: answers from a queue. Refused with real VCDS backends."""

    name = "scripted"

    def __init__(self, answers: list[bool] | None = None):
        self.answers = list(answers or [])
        self.asked: list[str] = []

    def ask(self, title: str, text: str, timeout: int = 0) -> bool:
        self.asked.append(text)
        return self.answers.pop(0) if self.answers else False


class ApprovalBook:
    def __init__(self, approver, backend: str):
        if isinstance(approver, ScriptedApprover) and backend != "sim":
            raise BridgeError("bad_request", "scripted approvals are only allowed with the simulated backend")
        self.approver = approver
        self.plans: dict[str, ChangePlan] = {}

    def add(self, plan: ChangePlan) -> ChangePlan:
        self.plans[plan.plan_id] = plan
        while len(self.plans) > 200:
            self.plans.pop(next(iter(self.plans)))
        return plan

    def get(self, plan_id: str) -> ChangePlan:
        if plan_id not in self.plans:
            raise BridgeError("bad_request", f"unknown plan {plan_id}")
        return self.plans[plan_id]

    def check(self, plan: ChangePlan, current: ChangePlan) -> None:
        """The plan is unused and still matches what is on screen now. Raises otherwise."""
        if plan.state != "prepared":
            raise BridgeError("approval_invalidated", f"plan {plan.plan_id} is {plan.state}; prepare a new one")
        if plan.digest() != plan.shown_digest:
            plan.state = "invalidated"
            raise BridgeError("approval_invalidated", "plan was modified after it was shown")
        if current.digest() != plan.digest():
            plan.state = "invalidated"
            diff = {k: {"planned": getattr(plan, k), "now": getattr(current, k)}
                    for k in ("module", "vcds_function", "params", "preconditions", "vehicle")
                    if getattr(plan, k) != getattr(current, k)}
            raise BridgeError("approval_invalidated", "state changed since the plan was prepared", changed=diff)
