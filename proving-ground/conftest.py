import os

os.environ.setdefault("VCDS_BRIDGE_PACE", "0")  # no real-VCDS settle delays on the simulator
import copy

import pytest

from vcds_bridge.approval import ScriptedApprover
from vcds_bridge.bridge import Bridge
from vcds_bridge.config import Config
from vcds_bridge.sim import DEFAULT_SCENARIO, FakeHelper, FakeVcds


@pytest.fixture
def make_bridge(tmp_path):
    """Bridge on the simulated backend with a scripted approver. Results are SIMULATED."""
    def make(scenario=None, answers=None):
        cfg = Config(backend="sim", runs_dir=str(tmp_path / "runs"), vcds_exe=str(tmp_path / "vcds" / "VCDS.EXE"))
        sc = copy.deepcopy(scenario or DEFAULT_SCENARIO)
        holder = {}

        def factory():
            holder["vcds"] = FakeVcds(sc, tmp_path / "vcds")
            return FakeHelper(holder["vcds"])
        b = Bridge(cfg, approver=ScriptedApprover(answers), helper_factory=factory)
        assert b.handle("start", {})["ok"]
        b.vcds = holder["vcds"]
        return b
    return make


@pytest.fixture(autouse=True)
def _isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    # Windows keeps state in %LOCALAPPDATA%: without this, tests would share the user's real daemon pipe and key.
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("VCDS_BRIDGE_LIBRARY", str(tmp_path / "car-book"))  # never the real Documents folder
