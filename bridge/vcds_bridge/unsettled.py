"""Changes whose effect on the car is not settled yet: a marker per change in the state folder, from before
anything is sent until the outcome is known or the agent resolves it after reading the module."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .approval import ChangePlan
from .errors import BridgeError
from .paths import state_dir

if TYPE_CHECKING:
    from .session import Session


def _open_dir() -> Path:
    return state_dir() / "open-changes"  # not the runs folder: config can move it, and it may be read-only


def _mark_open(sess: Session, plan: ChangePlan) -> Path:
    """A change that has started and whose effect on the car is not yet settled. It stays until the outcome is
    known (verified, refused, nothing sent) or the agent resolves it after reading the module: every start lists
    it, and no other change goes to that module meanwhile. Flushed to disk; if it cannot be, nothing is sent."""
    f = _open_dir() / f"{plan.plan_id}.json"
    body = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "plan_id": plan.plan_id, "kind": plan.kind,
            "module": plan.module, "params": _safe_params(plan), "journal": str(sess.run_dir / "changes.jsonl"),
            "vin_hash": (plan.vehicle or {}).get("vin_hash")}
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(body))
            fh.flush()
            os.fsync(fh.fileno())
    except OSError as e:
        raise BridgeError("journal_failed", f"the marker for an unsettled change could not be written "
                          f"({e.strerror or e}); nothing was sent to the car", committed=False,
                          plan_id=plan.plan_id) from None
    return f


def _safe_params(plan: ChangePlan) -> dict:
    """A Security Access code is the user's secret: never on disk."""
    return {k: ("***" if k == "code" else v) for k, v in (plan.params or {}).items()}


UNFINISHED_NEXT = ("These changes may or may not be on the car. Tell the user, read each module's value (coding, "
                   "or the adaptation channel) and compare it with the plan's params and the original value in "
                   "the journal; then call vcds_change(action='resolve', plan_id=...) for each.")


def unfinished_changes(cfg=None) -> list[dict]:
    """Changes whose effect on the car is not settled: cut off by a crash, a power cut or a killed process, or
    ended without a read-back. Listed at every start until resolved."""
    out = []
    for f in sorted(_open_dir().glob("*.json")) if _open_dir().is_dir() else []:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None  # cut off while it was written: the crash came right at the start of the change
        out.append(data if isinstance(data, dict) else {"plan_id": f.stem, "note": "its marker could not be read"})
    return out


def resolve_change(plan_id: str) -> dict:
    """The agent read the module after an unsettled change and told the user: the module is free again."""
    if not isinstance(plan_id, str) or not plan_id.isalnum() or not (_open_dir() / f"{plan_id}.json").is_file():
        raise BridgeError("not_found", f"no unsettled change {plan_id!r}",
                          open=[x.get("plan_id") for x in unfinished_changes()])
    (_open_dir() / f"{plan_id}.json").unlink()
    return {"resolved": plan_id}


def _module_settled(module: str, vin_hash: str | None = None) -> None:
    left = [x for x in unfinished_changes() if x.get("module") in (module, None)
            and (not vin_hash or not x.get("vin_hash") or x["vin_hash"] == vin_hash)]
    if left:
        raise BridgeError("unsettled_change", f"an earlier change to module {module} is not settled; read the "
                          "module and resolve it first", unfinished=left)
