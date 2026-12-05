"""A VCDS left on the bridge's own Xvfb by a dead daemon is adopted and cleaned up; a desktop VCDS is not."""
import subprocess
import sys

from vcds_bridge import session as sess_mod
from vcds_bridge.config import Config
from vcds_bridge.session import Session


class Helper:
    alive = True

    def call(self, op, timeout=10.0, **a):
        if op == "processes":
            return {"ok": True, "processes": [{"pid": 4242}]}
        return {"ok": True}

    def close(self):
        pass


def _sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


def _run(monkeypatch, tmp_path, display, xvfb_pid):
    vcds, xvfb = _sleeper(), _sleeper()
    monkeypatch.setattr(sess_mod, "_find_existing_vcds_linux", lambda: (vcds.pid, display))
    monkeypatch.setattr(sess_mod, "_bridge_xvfb_pid", lambda d: xvfb.pid if xvfb_pid else None)
    s = Session(Config(runs_dir=str(tmp_path)), helper=Helper())
    info = s._attach_existing_linux()
    s.stop()
    alive = (vcds.poll() is None, xvfb.poll() is None)
    for p in (vcds, xvfb):
        p.kill()
        p.wait()
    return info, alive


def test_orphan_on_bridge_xvfb_is_adopted_and_stopped(monkeypatch, tmp_path):
    info, alive = _run(monkeypatch, tmp_path, ":93", xvfb_pid=True)
    assert info["attached_existing"] and info["adopted"]
    assert alive == (False, False)


def test_desktop_vcds_is_attached_but_never_killed(monkeypatch, tmp_path):
    info, alive = _run(monkeypatch, tmp_path, ":0", xvfb_pid=False)
    assert info["attached_existing"] and not info["adopted"]
    assert alive == (True, True)
