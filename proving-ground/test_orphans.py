"""A VCDS left on the bridge's own Xvfb by a dead daemon is adopted and cleaned up; a desktop VCDS is not."""
import os
import subprocess
import sys

import pytest

from vcds_bridge import lifecycle as sess_mod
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


@pytest.mark.skipif(not hasattr(os, "pidfd_open"), reason="Linux pidfd/Xvfb adoption test")
def test_orphan_on_bridge_xvfb_is_adopted_and_stopped(monkeypatch, tmp_path):
    info, alive = _run(monkeypatch, tmp_path, ":93", xvfb_pid=True)
    assert info["attached_existing"] and info["adopted"]
    assert alive == (False, False)


def test_desktop_vcds_is_attached_but_never_killed(monkeypatch, tmp_path):
    info, alive = _run(monkeypatch, tmp_path, ":0", xvfb_pid=False)
    assert info["attached_existing"] and not info["adopted"]
    assert alive == (True, True)


@pytest.mark.skipif(not hasattr(os, "pidfd_open"), reason="Linux pidfd/Xvfb adoption test")
def test_adopted_process_that_already_exited_is_never_signalled_by_pid(monkeypatch, tmp_path):
    # PID reuse: if the adopted VCDS died before stop(), its number may now belong to another process.
    vcds, xvfb = _sleeper(), _sleeper()
    monkeypatch.setattr(sess_mod, "_find_existing_vcds_linux", lambda: (vcds.pid, ":93"))
    monkeypatch.setattr(sess_mod, "_bridge_xvfb_pid", lambda d: xvfb.pid)
    s = Session(Config(runs_dir=str(tmp_path)), helper=Helper())
    s._attach_existing_linux()
    vcds.kill()
    vcds.wait()
    sent = []
    monkeypatch.setattr(sess_mod.os, "kill", lambda pid, sig: sent.append(pid))
    s.stop()
    monkeypatch.undo()
    xvfb.kill()
    xvfb.wait()
    assert vcds.pid not in sent


def test_adaptation_channel_help_balloon_is_read_and_closable(monkeypatch, tmp_path):
    # Live 26.9.0: choosing a documented channel pops a window titled with the channel's name and no
    # controls (the label file's description). It is information only, so `back` may close it.
    s = Session(Config(runs_dir=str(tmp_path)), helper=Helper())
    name = "Left Parking Brake Caliper Motor Actuation Counter"
    adapt = {"hwnd": 2, "title": "VCDS Release 26.9.0: 53-Parking Brake,  Adaptation", "class": "#32770",
             "visible": True, "enabled": True, "owner": 0,
             "controls": [{"hwnd": 20, "class": "ComboBox", "text": name, "id": 1415, "visible": True,
                           "enabled": True, "rect": [23, 39, 691, 60]}]}
    balloon = {"hwnd": 1, "title": name, "class": "#32770", "visible": True, "enabled": True,
               "owner": 0, "controls": []}
    monkeypatch.setattr(s, "_fetch_windows_with_controls", lambda: [balloon, adapt])
    top = s.snapshot().screens[0]
    assert (top.screen_id, top.risk) == ("channel_help", "read")
    ok = {"hwnd": 30, "class": "Button", "text": "OK", "id": 1, "visible": True, "enabled": True}
    hidden = {**ok, "visible": False}  # security review: a hidden button may show up later
    for wins in ([{**balloon, "title": "Reset adaptations?"}, adapt], [{**balloon, "controls": [ok]}, adapt],
                 [{**balloon, "controls": [hidden]}, adapt], [adapt, balloon]):  # last: below Adaptation
        monkeypatch.setattr(s, "_fetch_windows_with_controls", lambda w=wins: w)
        assert all(x.screen_id != "channel_help" for x in s.snapshot().screens)
