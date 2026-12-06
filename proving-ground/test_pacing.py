"""The bridge's own waiting, on a virtual clock: on the simulator VCDS answers at once, so every second
counted here is time the bridge adds on top of what the adapter and the car need."""
import time

import pytest

from vcds_bridge import config


@pytest.fixture
def clock(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(config, "PACE", 1.0)
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(time, "sleep", lambda s: now.__setitem__(0, now[0] + s))

    def spent(fn):
        t = now[0]
        r = fn()
        assert r.get("ok"), r
        return now[0] - t
    return spent


def test_reads_wait_on_vcds_not_on_fixed_pauses(make_bridge, clock):
    b = make_bridge()
    assert clock(lambda: b.handle("port_test", {})) < 1.2
    assert clock(lambda: b.handle("module", {"action": "faults", "address": "53"})) < 1.5
    assert clock(lambda: b.handle("module", {"action": "faults", "address": "53"})) < 1.0  # module already open
    assert clock(lambda: b.handle("module", {"action": "read", "address": "53", "function": "advanced_id"})) < 1.5
    assert clock(lambda: b.handle("autoscan", {})) < 1.5


def test_measuring_and_adaptation_reads_wait_on_vcds(make_bridge, clock):
    b = make_bridge()
    adapt = lambda **k: b.handle("module", {"action": "read", "address": "53", "function": "adaptation", **k})
    assert clock(lambda: adapt(channel="1")) < 1.2  # includes opening module 53
    assert clock(lambda: adapt(channel="1")) < 0.6
    assert clock(lambda: b.handle("measure", {"action": "blocks", "address": "53", "groups": ["1", "3"]})) < 0.6
    chans = b.handle("measure", {"action": "channels", "address": "53"})["channels"]
    pick = [c["loc"] for c in chans[:7]]
    assert clock(lambda: b.handle("measure", {"action": "select", "address": "53", "channels": pick})) < 0.5
    assert clock(lambda: b.handle("measure", {"action": "log", "address": "53", "seconds": 2})) < 3.0


def test_a_screen_still_filling_is_not_cut_short(clock):
    # Text that keeps changing is never returned early, and an incomplete fault list waits the full quiet time.
    from vcds_bridge import flows
    texts = iter(["1 Fault Found:", "1 Fault Found:\n01316 - ABS Control Module", *["1 Fault Found:\n01316 - ABS Control Module"] * 50])
    t0 = time.time()
    assert flows._quiet_text(lambda: next(texts), 30, "faults", complete=flows._faults_whole).endswith("Module")
    assert time.time() - t0 >= 2.0  # no status line yet: not provably whole
    moving = iter(range(10_000))
    with pytest.raises(Exception) as e:
        flows._quiet_text(lambda: str(next(moving)), 5, "faults")
    assert getattr(e.value, "code", None) == "incomplete_data"
