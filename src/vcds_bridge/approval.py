"""Local approval for operations that can change the car.

Flow: prepare -> the agent shows the plan in chat -> execute -> the bridge
re-checks that vehicle/module/parameters/preconditions still match the plan
-> a local dialog on the user's desktop asks for approval -> the approval is
consumed by exactly this execution.

The approver is chosen by the daemon, never by an MCP/CLI argument. The
scripted approver used by tests only works with the simulated backend.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
import uuid
from dataclasses import asdict, dataclass, field

from .errors import BridgeError

CHANGE_KINDS = {
    "basic_settings": "Basic Settings - 04",
    "coding": "Coding - 07",
    "long_coding": "Long Coding Helper",
    "adaptation": "Adaptation - 10",
    "output_test": "Output Tests - 03",
    "service_reset": "Service Reminder Interval Reset",
    "raw_click": "Press one VCDS button that can change the car",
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
    created: float = field(default_factory=time.time)
    state: str = "prepared"  # prepared | approved | denied | executed | invalidated | failed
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
            f"Vehicle session: {v.get('session')}  VIN: {v.get('vin_redacted') or 'unknown'}",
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


class GuiApprover:
    """zenity dialog on the user's own display (not the private Xvfb)."""

    name = "zenity"

    def ask(self, title: str, text: str, timeout: int = 180) -> bool:
        exe = shutil.which("zenity")
        if not exe:
            raise BridgeError("approval_denied", "no local approval dialog available (install zenity)")
        env = dict(os.environ)
        try:
            r = subprocess.run([exe, "--question", "--no-markup", f"--title={title}", f"--text={text}",
                                "--ok-label=Approve this operation", "--cancel-label=Deny", "--width=640",
                                f"--timeout={timeout}"], env=env, timeout=timeout + 10)
        except subprocess.TimeoutExpired:
            return False
        return r.returncode == 0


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
        self.used_digests: set[str] = set()

    def add(self, plan: ChangePlan) -> ChangePlan:
        self.plans[plan.plan_id] = plan
        return plan

    def get(self, plan_id: str) -> ChangePlan:
        if plan_id not in self.plans:
            raise BridgeError("bad_request", f"unknown plan {plan_id}")
        return self.plans[plan_id]

    def request(self, plan: ChangePlan, current: ChangePlan) -> None:
        """Check the plan still matches reality, then ask the user. Raises unless approved."""
        if plan.state != "prepared":
            raise BridgeError("approval_invalidated", f"plan {plan.plan_id} is {plan.state}; prepare a new one")
        if plan.digest() in self.used_digests:
            raise BridgeError("approval_invalidated", "this exact approval was already used")
        if plan.digest() != plan.shown_digest:
            plan.state = "invalidated"
            raise BridgeError("approval_invalidated", "plan was modified after it was shown")
        if current.digest() != plan.digest():
            plan.state = "invalidated"
            diff = {k: {"planned": getattr(plan, k), "now": getattr(current, k)}
                    for k in ("module", "vcds_function", "params", "preconditions", "vehicle")
                    if getattr(plan, k) != getattr(current, k)}
            raise BridgeError("approval_invalidated", "state changed since the plan was prepared", changed=diff)
        ok = self.approver.ask("VCDS bridge: approve vehicle change", plan.describe())
        if not ok:
            plan.state = "denied"
            raise BridgeError("approval_denied", "the user denied the operation", plan_id=plan.plan_id)
        plan.state = "approved"
        self.used_digests.add(plan.digest())
