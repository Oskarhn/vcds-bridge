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


MAIN, MAIN_GREY, SELECT = (1, "VCDS:  Main Screen", True), (1, "VCDS:  Main Screen", False), \
    (2, "VCDS Release 26.9.0:   Select Control Module", True)


def _scripted_session(timeline, tmp_path):
    """A session whose top-level windows follow `timeline` [(from_s, windows)] on the virtual clock."""
    from vcds_bridge.config import Config
    from vcds_bridge.session import Session
    s = Session(Config(backend="sim", runs_dir=str(tmp_path / "runs")))
    t0 = time.monotonic()

    def windows():
        now = time.monotonic() - t0
        return next(w for start, w in reversed(timeline) if now >= start)
    s._quick_window_signature = windows
    s.snapshots = []
    s.snapshot = lambda: s.snapshots.append((round(time.monotonic() - t0, 3), windows()))
    return s


def test_a_click_is_settled_on_the_next_screen_not_on_the_grey_moment_before_it(clock, tmp_path):
    # Live 26.9.0, Select: main greys out at 254 ms, the Select window shows at 376 ms. The bridge used to
    # stop in between and report the main screen as active.
    s = _scripted_session([(0, (MAIN,)), (0.254, (MAIN_GREY,)), (0.376, (SELECT, MAIN_GREY))], tmp_path)
    s._settle(0.4, (MAIN,))
    at, seen = s.snapshots[-1]
    assert seen == (SELECT, MAIN_GREY) and 0.376 < at < 0.45


def test_a_click_that_opens_nothing_waits_only_the_limit(clock, tmp_path):
    s = _scripted_session([(0, (MAIN,))], tmp_path)
    s._settle(0.4, (MAIN,))
    assert 0.4 <= s.snapshots[-1][0] < 0.45


def test_a_screen_that_never_comes_back_does_not_hold_the_bridge(clock, tmp_path):
    from vcds_bridge.session import TRANSITION_S
    s = _scripted_session([(0, (MAIN,)), (0.1, (MAIN_GREY,))], tmp_path)
    s._settle(0.4, (MAIN,))
    assert 0.4 + TRANSITION_S <= s.snapshots[-1][0] < 0.45 + TRANSITION_S


def test_a_new_window_is_seen_within_a_poll_not_after_the_backoff(clock, tmp_path):
    # Full snapshots back off to 0.5 s; a window that opens in between used to wait for the next one.
    s = _scripted_session([(0, (MAIN,)), (1.1, (SELECT, MAIN_GREY))], tmp_path)
    t0 = time.monotonic()
    s.wait_for(lambda x: x.snapshots and x.snapshots[-1][1][0] == SELECT, 10)
    assert time.monotonic() - t0 < 1.1 + 0.1
    assert len(s.snapshots) <= 10  # the full snapshots kept their back-off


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


def test_vcds_closing_mid_click_ends_the_wait_at_once(clock, tmp_path):
    s = _scripted_session([(0, (MAIN,)), (0.1, ())], tmp_path)
    s._settle(0.4, (MAIN,))
    assert s.snapshots[-1][0] < 0.2  # the snapshot then reports vcds_exited
