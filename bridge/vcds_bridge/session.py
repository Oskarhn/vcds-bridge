"""One VCDS session: display, VCDS process, helper, snapshots and guarded actions."""
from __future__ import annotations

from collections import deque
import json
import os
import re
import subprocess
import time
import uuid
from pathlib import Path

from . import config
from .config import Config, pause
from .errors import BridgeError
from .imaging import bmp_to_png
from .lifecycle import IGNORED_CLASSES, MIN_HELPER_VERSION, Lifecycle  # noqa: F401 - re-exported
from .parsers import NO_POWER_V, VERY_LOW_BATTERY_V, VIN_RE
from .procs import Display
from .screens import (
    Control,
    Screen,
    assign_context,
    canonical_msgbox_labels,
    classify_window,
    control_from_raw,
    control_risk,
    link_error_code,
    parse_ref,
    resolve,
)

RISK_ORDER = ["read", "navigate", "staging", "clear_codes", "write"]
BUSY_GRACE = 120.0  # max extra wait while VCDS is blocked talking to the car
UNRESPONSIVE_S = 60.0  # busy at least this long within one wait, and still busy at its end: vcds_unresponsive
PRESS_ENABLE_WAIT_S = 8.0  # how long a flow waits for a greyed-out VCDS button to come back
BUSY_PRESS_WAIT_S = 30.0  # as go_main waits for a busy VCDS
HIDDEN_RECHECK_S = 0.8  # how long VCDS's windows must stay hidden before the bridge calls it another program's doing
SETTLE_POLL_S = 0.03  # top-level window checks after a click; they send VCDS no messages, so they cost it nothing
PROGRESS_FRESH_S = 10.0  # a progress text older than this belongs to an earlier call
QUICK_POLL_S = 0.04  # the same check between full snapshots in wait_for
# Live 26.9.0, Select: the main window greys out at 254 ms and the next window shows at 376 ms. While no VCDS window
# can be used, VCDS is between two screens: wait for the next one, up to this much past the settle limit.
TRANSITION_S = 2.0
# Live 2026-12-08 with a car on the HEX-V2: after Select, VCDS reads the gateway before it changes any window, and
# the main window stays as it was for over 0.4 s. Every main-screen button opens a window, so wait for it this long.
MAIN_OPENS_S = 4.0
MODELESS = ("session_log", "amv_selector", "channel_help")
CLICKABLE = ("push", "checkbox", "checkbox3", "radio")
KNOWN_KINDS = CLICKABLE + ("static", "edit", "listbox", "combobox", "listview", "tab", "groupbox", "page")
TESTED_VCDS_VERSION = "26.9.0"
VCDS_RELEASE_RE = re.compile(r"\b(?:Release|DRV|FRM|EST|AKP|NEZ|PRI|HGJ|PCI|MFT|RKS)\s+(\d+\.\d+(?:\.\d+)?)\b", re.I)
NON_ENGLISH_VCDS_RE = re.compile(
    r"Hauptbildschirm|Hauptmenü|Steuergeräte|Fehlerspeicher|Einstellungen|Écran Principal|Sélection|Configuración|Wybór",
    re.I,
)


def _worst_risk(risks) -> str:
    return max(risks, key=RISK_ORDER.index, default="write")

BATTERY_FRESH_S = 3600  # a reading older than this is not taken as the battery now


class Session(Lifecycle):
    def __init__(self, cfg: Config, helper=None):
        self.cfg = cfg
        self.id = uuid.uuid4().hex[:12]
        # "full" only after the user said yes in the desktop dialog (Bridge.op_access); "read_only" sends nothing
        # that can change the car, and only that dialog lifts it
        self.access = "read_only" if cfg.read_only else "ask"
        self.redact_vin = os.environ.get("VCDS_BRIDGE_REDACT_VIN", "1") != "0"  # local files keep VIN; MCP masks by default
        self.vcds_version: str | None = None
        self.non_english_ui: bool = False
        self.display: Display | None = None
        self.visible: bool = cfg.visible
        self.desktop = None  # winproc.HiddenDesktop when VCDS runs out of sight on Windows
        self._starting = False  # while waiting for VCDS's main screen: its windows are hidden on purpose
        self.watcher = None  # watch.OpenWatcher: notices the user opening VCDS while it is hidden
        self.focus_back = True  # visible start: give focus back to the user's window (not when they asked for VCDS)
        self.vcds_proc: subprocess.Popen | None = None
        self.helper = helper
        self.pid: int | None = None
        self.stopped = False
        self.generation = 0
        self.screens: list[Screen] = []
        self.runs_fallback: str | None = None  # set when cfg.runs_dir could not be written
        self._run_dir = self._make_run_dir(Path(cfg.runs_dir))
        self.started_by_us = False
        self.events: deque[dict] = deque(maxlen=500)
        self.adapter: dict | None = None
        self.vehicle: dict = {"state": "unknown"}
        self.secrets: set[str] = set()  # Security Access codes typed this session: never written to disk
        self.current_module: dict = {}
        self.helper_calls = 0
        self.adopted: dict[str, int] = {}  # pidfds of an orphaned VCDS + Xvfb we took over
        self._busy_budget: float = BUSY_GRACE
        self._module_cooldowns: dict[str, float] = {}
        self._progress: tuple[str, float] | None = None  # what a long call is doing now, and when that was said
        self._bus_quiet_until = 0.0  # after a quiet-bus answer no module is opened until then (nav.open_module)

    def reset_busy_budget(self) -> None:
        self._busy_budget = BUSY_GRACE

    def user_activity(self) -> dict | None:
        """Report that the user is clicking or typing in VCDS while the agent drives it. Not an error: the user may
        use VCDS at any time. The agent re-reads the screen, and after several in a row asks them to pause."""
        if not (self.visible and self.pid and self.cfg.native_windows and self.cfg.backend != "sim"):
            return None
        from . import winproc
        if not winproc.user_is_in(self.pid):
            self._user_activity_streak = 0
            return None
        self._user_activity_streak = getattr(self, "_user_activity_streak", 0) + 1
        out = {"times_in_a_row": self._user_activity_streak,
               "note": "The user is working in the VCDS window too. Inspect before the next action."}
        if self._user_activity_streak >= 3:
            out["note"] += " It keeps happening: ask the user to leave VCDS alone until you say you are done."
        return out

    def _make_run_dir(self, root: Path) -> Path:
        """This session's folder under `root`. A runs folder that cannot be written (read-only, a synced or
        protected folder, a full disk) costs the saved files their usual place, not the session: they go to the
        temp folder instead, and start says where."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        try:
            d = root / stamp / self.id
            self._own_dirs = [x for x in (d.parent, d) if not x.exists()]  # only what this session makes
            d.mkdir(parents=True, exist_ok=True)
            probe = d / ".write-test"
            probe.write_bytes(b"")
            probe.unlink()
        except OSError as e:
            import tempfile
            # mkdtemp: a fresh folder only this user can open (a shared /tmp cannot be pre-seeded with a link).
            # Its parent is the system temp folder, which is never ours to change.
            d = Path(tempfile.mkdtemp(prefix=f"vcds-bridge-runs-{stamp}-"))
            self._own_dirs = [d]
            self.runs_fallback = f"{root} cannot be written ({e.strerror or e}); this session saves to {d}"
        self._run_dir = d
        self._private_run_dir()
        return d

    def _private_run_dir(self) -> None:
        """Owner-only rights, on folders this session made and this user owns: never on the runs folder the user
        picked, and never on /tmp (as root, a chmod there would break every other user's programs)."""
        if os.name == "nt":
            return
        for d in getattr(self, "_own_dirs", []):
            try:
                if d.stat().st_uid == os.getuid():
                    os.chmod(d, 0o700)
            except OSError:
                pass

    @property
    def run_dir(self) -> Path:
        """This session's folder, made again if the user (or a cleaner) deleted it mid-session."""
        if not self._run_dir.is_dir():
            try:
                self._run_dir.mkdir(parents=True, exist_ok=True)
                self._private_run_dir()
            except OSError:
                pass  # the write that follows reports the real error
        return self._run_dir

    def log(self, event: str, **data) -> None:
        entry = {"t": round(time.time(), 3), "event": event, **data}
        self.events.append(entry)
        try:
            with (self.run_dir / "events.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(self.scrub(entry), ensure_ascii=False, default=str) + "\n")
        except OSError:
            pass

    def ensure_helper(self) -> None:
        if self.stopped or self.helper is None:
            raise BridgeError("no_session", "session was stopped")
        if not self.helper.alive:
            # Restart after a crash or timeout; the old op's effect stays unknown.
            self.helper.restart()
            self.log("helper_restart")
            if self.pid:
                self._bind(self.pid)

    def call(self, op: str, timeout: float = 10, **args) -> dict:
        self.ensure_helper()
        assert self.helper
        self.helper_calls += 1
        r = self.helper.call(op, timeout=timeout, **args)
        if not r.get("ok"):
            code = r.get("error", "helper_failed")
            # Live 2026-12-10 (garage/pc-chaos.py): VCDS closed during a port test came back as stale_view
            # "window no longer exists". The window is gone because VCDS is: say that.
            if code == "stale_view" and op not in ("processes", "windows"):
                self.raise_if_closing()
            raise BridgeError(code, r.get("message", ""))
        return r

    # -------------------------------------------------------------- snapshot
    def _fetch_windows_with_controls(self) -> list[dict]:
        return self.call("snapshot")["windows"]  # every window with its controls in one round trip (helper 0.4+)

    def _learn_vin(self, screens: list[Screen]) -> None:
        """VCDS puts the VIN it read from the gateway in the module list's title ("Select Control Module - <VIN>").
        Learn it there when no Auto-Scan ran this session, and notice when another car was plugged in.
        Live 2026-12-08: a freshly started VCDS shows the VIN only once it has talked to a module, from the
        second time the list opens; the car book moves what it filed before then (cars.file_result)."""
        for x in screens:
            if x.screen_id != "select_module":
                continue
            m = VIN_RE.search(x.title)
            if not m:
                return
            vin = m.group().upper()
            if vin != (self.vehicle.get("vin") or "").upper():
                # another car (or the first VIN): nothing known about a previous car may carry over
                first = not self.vehicle.get("vin")  # the first VIN of this car: what was read of it still holds
                keep = {k: self.vehicle[k] for k in ("vbat_v", "vbat_at") if first and k in self.vehicle}
                self.vehicle = {"state": self.vehicle.get("state", "unknown"), "vin": vin, "chassis": None,
                                "vin_source": "select_module_title", **keep}
                self.current_module = {}
            return

    def snapshot(self, *, bump: bool = True) -> "Session":
        wins = self._fetch_windows_with_controls()
        if not wins and self.pid and self._vcds_listed() is False:  # checked only when nothing is on screen
            raise BridgeError("vcds_exited", f"VCDS (pid {self.pid}) has exited")
        wins = self._unless_hidden(wins)
        screens: list[Screen] = []
        disabled = {w["hwnd"] for w in wins if not w["enabled"]}
        for w in wins:
            if not w.get("visible", True) or w["class"].lower() in IGNORED_CLASSES:
                continue
            controls = [control_from_raw(c, w["hwnd"]) for c in w["controls"]]
            canonical_msgbox_labels(w["class"], controls)
            assign_context(controls)
            visible_kinds = [c.kind for c in controls if c.visible and c.kind]
            push_texts = [c.text for c in controls if c.visible and c.kind == "push"]
            visible_ids = {c.id for c in controls if c.visible and c.id > 0}
            push_ids = {c.id for c in controls if c.visible and c.kind == "push" and c.id > 0}
            statics = "\n".join(c.text for c in controls if c.kind == "static" and c.text.strip())
            sid, risk = classify_window(w["title"], push_texts, control_kinds=visible_kinds,
                                        message=statics, control_ids=visible_ids, push_ids=push_ids)
            if w["class"].lower() == "balloonhelpclassds" and not controls:
                sid, risk = "balloon_notice", "read"
            if w.get("busy"):  # UI thread did not answer: control texts are missing, so nothing is known
                sid, risk = "busy", "unknown"
            msg = statics if sid in ("message", "port_test_result", "session_log_close") else ""
            modal_over = w["owner"] if (w["owner"] and w["owner"] in disabled) else None
            screens.append(Screen(hwnd=w["hwnd"], title=w["title"], screen_id=sid, risk=risk, owner=w["owner"],
                                  enabled=w["enabled"], modal_over=modal_over, controls=controls, message_text=msg))
        self._learn_vin(screens)
        # A window without any controls, above the Adaptation screen and titled exactly like the channel chosen
        # there, is the label file's description of that channel (live 26.9.0): information only.
        for i, a in enumerate(screens):
            if a.screen_id != "adaptation":
                continue
            chosen = {c.text for c in a.controls if c.kind == "combobox" and c.text}
            for x in screens[:i]:  # EnumWindows order: earlier is higher in Z-order
                if x.screen_id == "unknown" and x.title in chosen and not x.controls:
                    x.screen_id, x.risk = "channel_help", "read"
        if not self.non_english_ui:
            for s in screens:
                if NON_ENGLISH_VCDS_RE.search(s.title) or any(
                        NON_ENGLISH_VCDS_RE.search(c.text) for c in s.controls if c.kind == "push"):
                    self.non_english_ui = True
                    break
        if self.vcds_version is None:
            for s in screens:
                if m := VCDS_RELEASE_RE.search(s.title):
                    self.vcds_version = m.group(1)
                    break
                if s.screen_id == "main":
                    for c in s.controls:
                        if c.kind == "static" and (m := VCDS_RELEASE_RE.search(c.text)):
                            self.vcds_version = m.group(1)
                            break
        if bump:
            self.generation += 1
        self.screens = screens
        return self

    def _unless_hidden(self, wins: list[dict]) -> list[dict]:
        """Live 2026-12-10 (garage/pc-chaos.py): another program hid VCDS's window (ShowWindow SW_HIDE). The
        snapshot lists visible windows only, so every control looked missing and a click said not_found. Only
        when nothing of VCDS is visible: look at all its windows. On the bridge's own desktop nobody sees VCDS,
        so the helper (which runs there) shows it again without focus. On the user's screen it is their window:
        say what happened."""
        def hidden_now() -> list[dict]:
            return [w for w in self.call("windows")["windows"] if not w.get("visible", True)
                    and w["title"].startswith("VCDS") and w["class"].lower() not in IGNORED_CLASSES]
        if self._starting or not self.pid or any(w.get("visible", True) and w["class"].lower() not in
                                                 IGNORED_CLASSES for w in wins):
            return wins  # a starting VCDS makes its windows hidden first: that is VCDS, not another program
        if not hidden_now():
            return wins
        pause(HIDDEN_RECHECK_S)  # a closing VCDS hides its windows too, then ends: only a hide that lasts counts
        wins = self._fetch_windows_with_controls()
        if any(w.get("visible", True) and w["class"].lower() not in IGNORED_CLASSES for w in wins):
            return wins
        if self._vcds_listed() is False:
            raise BridgeError("vcds_exited", f"VCDS (pid {self.pid}) has exited")
        hidden = hidden_now()
        if not hidden:
            return wins
        titles = ", ".join(repr(w["title"]) for w in hidden[:3])
        if self.visible or not (self.cfg.backend == "sim" or self.cfg.native_windows):
            raise BridgeError("window_hidden", f"VCDS still runs, but another program hid its window ({titles})")
        try:
            for w in hidden:
                self.call("unhide", hwnd=w["hwnd"])
        except BridgeError as e:  # a helper older than 0.7.1 has no unhide
            raise BridgeError("window_hidden", f"VCDS still runs, but its window is hidden ({titles}) and could "
                              f"not be shown again ({e.code})") from None
        self.log("vcds_window_unhidden", windows=titles)
        wins = self._fetch_windows_with_controls()
        if not any(w.get("visible", True) for w in wins):
            raise BridgeError("window_hidden", f"VCDS still runs, but its window stays hidden ({titles})")
        return wins

    def active(self) -> Screen | None:
        """Topmost enabled VCDS screen (Z-order from EnumWindows: first is topmost).

        Modeless helper windows (Session Log viewer, AMV channel selector, channel help) and
        0-control tooltip popups block nothing and stay on top, so they only count when nothing
        else is open."""
        for s in self.screens:
            if s.enabled and s.controls and s.screen_id not in MODELESS:
                return s
        for s in self.screens:
            if s.enabled and s.screen_id not in MODELESS:
                return s
        return self.screens[0] if self.screens else None

    def find(self, screen_id: str) -> Screen | None:
        return (next((s for s in self.screens if s.screen_id == screen_id and s.controls), None)
                or next((s for s in self.screens if s.screen_id == screen_id), None))

    def view(self, include_static: bool = True, screen_filter: str | None = None) -> dict:
        act = self.active()
        out = {"snapshot_id": self.generation, "session": self.id,
               "active_screen": act.summary() if act else None, "screens": []}
        for s in self.screens:
            if screen_filter and s.screen_id != screen_filter:
                continue
            ctrls = []
            for c in s.controls:
                if not c.visible or (not include_static and c.kind == "static"):
                    continue
                # Tokens: only what is not the usual (enabled, read-only); id only where act command uses it.
                d = {"ref": c.ref, "kind": c.kind, "text": c.label}
                if c.kind not in KNOWN_KINDS:
                    d["class"] = c.cls
                if c.kind in CLICKABLE:
                    d["id"] = c.id
                if not c.enabled:
                    d["enabled"] = False
                if (risk := control_risk(s, c)) != "read":
                    d["risk"] = risk
                if c.context:
                    d["context"] = c.context
                if c.checked is not None:
                    d["checked"] = c.checked
                if c.extra:
                    d.update(c.extra)
                ctrls.append(d)
            if not s.enabled and not screen_filter:
                # A window blocked by the one above it cannot be used; ask for it by screen to see it.
                out["screens"].append({**s.summary(), "controls": [], "controls_omitted": len(ctrls)})
                continue
            out["screens"].append({**s.summary(), "controls": ctrls})
        return out

    # --------------------------------------------------------------- actions
    def control(self, ref: str) -> tuple[Screen, Control]:
        hwnd = parse_ref(ref)
        for s in self.screens:
            for c in s.controls:
                if c.hwnd == hwnd:
                    return s, c
            if s.hwnd == hwnd:
                return s, Control(hwnd=s.hwnd, window=s.hwnd, cls="#32770", text=s.title, id=0, visible=True,
                                  enabled=s.enabled, rect=[0, 0, 0, 0], kind="window")
        raise BridgeError("stale_view", f"{ref} is not in the current snapshot")

    def revalidate(self, ref: str, snapshot_id: int | None, *, fresh: bool = False) -> tuple[Screen, Control]:
        if snapshot_id is not None and snapshot_id != self.generation:
            raise BridgeError("stale_view", f"snapshot {snapshot_id} is stale (current is {self.generation})")
        old_sig = None
        try:
            _, c0 = self.control(ref)
            old_sig = c0.signature() if c0.kind != "window" else None
        except BridgeError:
            if snapshot_id is not None:
                raise
        if not fresh or not self.screens:
            self.snapshot()
        s, c = self.control(ref)
        if old_sig is not None and c.signature() != old_sig:
            raise BridgeError("stale_view", f"{ref} now refers to a different control")
        if s.screen_id == "busy":
            raise BridgeError("vcds_busy", f"'{s.title}' does not answer window messages")
        if not s.enabled:
            blocker = next((m for m in self.screens if m.modal_over == s.hwnd), None)
            said = ""
            if blocker:
                said = blocker.message_text or " ".join(c.text for c in blocker.controls if c.kind == "static")
            code = link_error_code(said)
            if code:  # the cable or the car went away while VCDS was in the middle of something
                raise BridgeError(code, said.strip(), dialog=blocker.summary())
            raise BridgeError("modal_blocked", f"'{s.title}' is blocked by a dialog",
                              dialog=blocker.summary() if blocker else None)
        return s, c

    def guard(self, s: Screen, c: Control, action: str, approved: bool = False, command_id: int | None = None,
              *, allow_clear_codes: bool = True) -> str:
        risk = control_risk(s, c)
        buttons = [b for b in s.controls if b.kind == "push"]
        clears = risk == "clear_codes"
        if action in ("key", "mouse"):
            # Enter/Space reach the dialog's default button (even a hidden one) and a click at x,y may land on any
            # button: count the riskiest one. A write screen is a write, but Clear Codes stays Clear Codes below.
            worst = [risk, *(control_risk(s, b) for b in buttons)]
            clears = "clear_codes" in worst
            risk = "write" if s.risk in ("write", "unknown") or c.kind == "window" else _worst_risk(worst)
        elif action == "command":
            # Posted with lParam=0, WM_COMMAND is a menu/accelerator command; only a clickable control
            # with the same id tells us what it does (statics share IDC_STATIC). No match fails closed.
            if command_id is None or not 0 <= command_id <= 0xFFFF:
                raise BridgeError("bad_request", "command id must be 0..65535")
            risk = _worst_risk(control_risk(s, b) for b in s.controls
                               if b.kind in CLICKABLE and (b.id & 0xFFFF) == command_id and command_id not in (0, 0xFFFF))  # 0 and IDC_STATIC name no control
        elif action == "close":
            # WM_CLOSE is Cancel when there is one; a box with a single button (MB_OK) returns that button.
            if any(b.label.lower() == "cancel" and b.visible and b.enabled for b in buttons):  # a hidden Cancel closes nothing
                risk = "navigate"
            elif len(buttons) == 1:
                risk = control_risk(s, buttons[0])
            else:
                risk = "write" if s.risk in ("write", "unknown") else "navigate"
        if risk in ("write", "clear_codes") and getattr(self, "access", None) == "read_only":
            raise BridgeError("read_only", f"'{c.label or c.cls}' on '{s.title}' can change the car, and this "
                              "session is read-only", ref=c.ref, screen=s.screen_id, risk=risk)
        vb = self.battery() if hasattr(self, "vehicle") else None
        if risk == "write" and vb is not None and vb < VERY_LOW_BATTERY_V:  # flows and vcds_act alike
            raise BridgeError("battery_low", f"the battery read {vb:.1f} V; a write now can leave the module "
                              "half-written, so nothing was sent", vbat_v=vb, ref=c.ref)
        if risk in ("write", "clear_codes") and not approved:
            msg = ("Clearing fault codes goes through vcds_clear_codes" if risk == "clear_codes"
                   else f"'{c.label or c.cls}' on '{s.title}' can change the car")
            hint = ({"next_step": "To leave without changing anything, use vcds_session(action='back') "
                                  "(CLI: vcds-bridge back)."} if action == "close" else {})
            raise BridgeError("approval_required", msg, ref=c.ref, screen=s.screen_id, risk=risk, **hint)
        if (risk == "clear_codes" or clears) and not allow_clear_codes:
            raise BridgeError("unsupported",
                              "Clearing fault codes must go through vcds_clear_codes so codes and freeze frames are read before and after.",
                              ref=c.ref, screen=s.screen_id, risk=risk)
        return risk

    def act(self, action: str, ref: str, snapshot_id: int | None = None, approved: bool = False,
            fresh: bool = False, *, allow_clear_codes: bool = True, **args) -> dict:
        s, c = self.revalidate(ref, snapshot_id, fresh=fresh)
        if action == "set_text" and c.kind not in ("edit", "combobox"):  # renaming buttons or windows would
            raise BridgeError("unsupported", f"set_text is for text fields; {c.ref} is {c.kind}")  # fool the classifier
        cmd_id = int(args["id"]) if action == "command" and args.get("id") is not None else None
        risk = self.guard(s, c, action, approved, command_id=cmd_id, allow_clear_codes=allow_clear_codes)
        if risk in ("write", "clear_codes"):
            self._journal_write(action, s, c, args)
        settle = float(args.get("settle", 0.4))
        start = self._quick_window_signature() if settle > 0 else ()  # what changes is judged against before
        try:
            r = self._send(action, s, c, cmd_id, args)
        except BridgeError as e:  # failed acts belong in the trail too
            self.log("act_failed", action=action, ref=ref, text=c.label, screen=s.screen_id, code=e.code,
                     control_enabled=c.enabled, window_enabled=s.enabled)
            raise
        self.log("act", action=action, ref=ref, text=c.label, screen=s.screen_id, risk=risk)
        before = s.screen_id
        opens = MAIN_OPENS_S if action == "click" and before == "main" and settle > 0 else 0.0
        self._settle(settle, start, expect_change=opens)
        act = self.active()
        return {"ok": True, "action": action, "target": {"ref": c.ref, "text": c.label, "screen": before},
                "risk": risk, "delivery": r.get("delivery", "sent"), **({"readback": r["readback"]} if "readback" in r else {}),
                "now_active": act.summary() if act else None, "snapshot_id": self.generation}

    def scrub(self, obj):
        """A record on its way to disk, with every Security Access code of this session masked in its text. Done
        before serializing, so numbers (a mileage that happens to equal a code) and the JSON itself stay intact."""
        if isinstance(obj, str):
            for code in getattr(self, "secrets", ()):
                if len(code) < 3:  # a 1-2 character "code" would mask ordinary numbers all over the log
                    continue
                obj = re.sub(rf"(?<![0-9A-Za-z]){re.escape(code)}(?![0-9A-Za-z])", "***", obj)
            return obj
        if isinstance(obj, dict):
            return {k: self.scrub(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [self.scrub(v) for v in obj]
        return obj

    def note_battery(self, vbat: float | None) -> None:
        """A battery reading of this car (Port Test, Auto-Scan), with when it was taken. Below 9 V the interface
        lost the car rather than read its battery, so that says nothing about it."""
        if isinstance(vbat, (int, float)) and vbat >= NO_POWER_V:
            self.vehicle = {**self.vehicle, "vbat_v": float(vbat), "vbat_at": time.monotonic()}

    def battery(self) -> float | None:
        """The last battery reading of this car, if it is recent enough to go by; else None."""
        v, at = self.vehicle.get("vbat_v"), self.vehicle.get("vbat_at")
        return v if at is not None and time.monotonic() - at <= BATTERY_FRESH_S else None

    def raise_if_read_only(self) -> None:
        if self.access == "read_only":
            raise BridgeError("read_only", "this session is read-only: nothing that can change the car is sent")

    def _journal_write(self, action: str, s: Screen, c: Control, args: dict) -> None:
        """Every press that can change the car, by a flow or by the agent through vcds_act, is on disk with what
        the screen showed before it goes out. A record that cannot be written stops the press: nothing is sent."""
        shown = [[f.label, f.text] for f in s.controls if f.kind in ("edit", "static", "combobox") and f.visible][:40]
        typed = args.get("text")
        if action == "set_text" and (s.screen_id in ("security_access", "unknown") or "security" in s.title.lower()):
            typed = "<not logged: may be a Security Access code>"  # the code is only known as a secret after it is sent
        err = self.journal({"stage": "press", "action": action, "screen": s.screen_id, "title": s.title,
                            "control": c.label, "text": typed, "screen_before": shown})
        if err:
            raise BridgeError("journal_failed", f"{err}; nothing was sent to the car", committed=False)

    def journal(self, entry: dict) -> str | None:
        """Append one line to changes.jsonl and force it to disk. Returns the error instead of raising, so each
        caller decides; a write to the car never goes ahead without its record."""
        line = json.dumps(self.scrub({"t": round(time.time(), 3), "session": self.id, **entry}), default=str,
                          ensure_ascii=False)
        try:
            with open(self.run_dir / "changes.jsonl", "a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
                os.fsync(f.fileno())
        except OSError as e:
            self.log("journal_failed", error=str(e))
            return f"the change journal could not be written: {e.strerror or e}"
        return None

    def _send(self, action: str, s: Screen, c: Control, cmd_id: int | None, args: dict) -> dict:
        if action == "click":
            if c.kind not in CLICKABLE:
                raise BridgeError("unsupported", f"click is for buttons; {c.ref} is {c.kind}")
            return self.call("click", hwnd=c.hwnd)
        if action == "set_text":
            if s.screen_id == "security_access" and str(args.get("text", "")).strip():
                self.secrets.add(str(args["text"]).strip())
            return self.call("set_text", hwnd=c.hwnd, text=str(args.get("text", "")))
        if action == "check":  # tick/untick one row of a checkbox list view (AMV channel selector)
            if c.kind != "listview":
                raise BridgeError("unsupported", f"check is for list views; {c.ref} is {c.kind}")
            want = int(bool(args.get("checked", True)))
            r = self.call("check", hwnd=c.hwnd, index=int(args.get("index", -1)), checked=want)
            if r.get("checked") != want:
                raise BridgeError("unknown_outcome", "the row's checkbox did not take the new state", readback=r)
            return r
        if action == "select":
            want = int(args.get("index", 0))
            r = self.call("select", hwnd=c.hwnd, index=want)
            got = r.get("selected")
            # The helper reads the selection back. A list or combo box has one; a list view may hold others
            # too, so there only "nothing selected" says the pick did not take.
            if isinstance(got, int) and (got != want if c.kind in ("combobox", "listbox") else got < 0):
                raise BridgeError("unknown_outcome", f"VCDS shows item {got} selected, not {want}", readback=r)
            return {**r, "readback": {"selected": got}} if isinstance(got, int) else r
        if action == "key":
            return self.call("key", hwnd=c.hwnd, vk=int(args.get("vk", 13)))
        if action == "mouse":
            return self.call("mouse", hwnd=c.hwnd, x=int(args.get("x", 0)), y=int(args.get("y", 0)),
                          double=int(bool(args.get("double"))))
        if action == "close":
            return self.call("close", hwnd=s.hwnd)
        if action == "command":
            return self.call("command", hwnd=s.hwnd, id=cmd_id)
        raise BridgeError("bad_request", f"unknown action {action}")

    def _quick_window_signature(self) -> tuple:
        """Cheap top-level window signature via helper 'windows' op (no child control enumeration)."""
        wins = self.call("windows")["windows"]
        return tuple((w["hwnd"], w["title"], w["enabled"]) for w in wins
                     if w.get("visible", True) and w["class"].lower() not in IGNORED_CLASSES)

    def _settle(self, limit: float, start: tuple | None = None, expect_change: float = 0.0) -> None:
        """Wait for VCDS to finish reacting to an action, then take one full snapshot.

        Done once the top-level windows changed from `start` (taken before the action), held still for one poll
        and at least one of them can be used. With no change, done after `limit` s. While every VCDS window is
        greyed out, the next screen is on its way: wait for it up to TRANSITION_S past the limit."""
        if limit <= 0:
            self.snapshot()
            return
        if start is None:
            start = self._quick_window_signature()
        prev = None
        deadline = time.monotonic() + limit * config.PACE
        quiet = deadline + expect_change * config.PACE  # how long a click that must open something may show nothing
        hard = quiet + TRANSITION_S * config.PACE
        while True:
            pause(SETTLE_POLL_S)
            sig = self._quick_window_signature()
            now = time.monotonic()
            usable = any(enabled for _, _, enabled in sig)
            if sig != start and sig == prev and usable:
                break
            if not sig or now >= hard:
                break  # no windows at all: VCDS closed, which the snapshot reports
            if now >= deadline and ((usable and sig != start) or (sig == start and now >= quiet)):
                break
            prev = sig
        self.snapshot()

    def press(self, text: str, screen: str | None = None, kind: str = "push", approved: bool = False,
              context: str | None = None, settle: float = 0.4, fresh: bool = False) -> dict:
        if not fresh or not self.screens:
            self.snapshot()
        try:
            c = resolve(self.screens, text=text, kind=kind, screen=screen, context=context)
        except BridgeError as e:
            if e.code == "not_found":
                self.raise_if_closing()
            if e.code != "not_found" or not any(w.screen_id == "busy" for w in self.screens):
                raise
            # A busy VCDS shows no control texts (it does not answer WM_GETTEXT): wait for it to answer again
            # instead of calling the button missing (odd-user case C16: busy during a log).
            def answers(s: "Session"):
                try:
                    return resolve(s.screens, text=text, kind=kind, screen=screen, context=context)
                except BridgeError as e2:
                    if e2.code == "not_found" and any(w.screen_id == "busy" for w in s.screens):
                        return None
                    raise
            c = self.wait_for(answers, BUSY_PRESS_WAIT_S, interval=0.3, what=f"VCDS to answer before '{text}'")
        if not c.enabled:
            # Live 26.9.0: after Options closes, VCDS greys out the main buttons for a moment while it
            # reopens the interface. Wait for the button like a person would, instead of failing.
            def ready(s: "Session"):
                try:
                    x = resolve(s.screens, text=text, kind=kind, screen=screen, context=context)
                except BridgeError as e:
                    if e.code == "not_found" and any(w.screen_id == "busy" for w in s.screens):
                        return None
                    raise
                return x if x.enabled else None
            try:
                c = self.wait_for(ready, PRESS_ENABLE_WAIT_S, interval=0.2, what=f"'{text}' to become enabled")
            except BridgeError as e:
                if e.code == "timeout" and screen == "main":
                    # Live 26.9.0, first start after an update: Select, Auto-Scan, SRI, OBD-II and Applications
                    # stay grey until the port is tested and saved once (Options > Test > Save).
                    raise BridgeError(
                        "not_actionable", f"VCDS keeps '{text}' greyed out on the main screen",
                        likely_cause="VCDS has not confirmed the interface since it was installed or updated",
                        fix="Run vcds_port_test; then open Options, press Test and, once Save is enabled, press Save "
                            "(a local VCDS setting, asks like any write).") from None
                raise
        return self.act("click", c.ref, snapshot_id=self.generation, approved=approved, settle=settle, fresh=True)

    def set_progress(self, text: str) -> None:
        self._progress = (text, time.monotonic())

    def progress_now(self) -> str | None:
        """What the running call says it is doing, if it said so in the last few seconds (status shows it)."""
        p = self._progress
        return p[0] if p and time.monotonic() - p[1] < PROGRESS_FRESH_S else None

    def wait_for(self, pred, timeout: float, interval: float = 0.5, what: str = "screen",
                 check_current: bool = False):
        if check_current and self.screens:
            if hit := pred(self):
                return hit
        # Time VCDS spends blocked on the car (screen "busy") shares one BUSY_GRACE budget per top-level op.
        # Full snapshots back off from 50 ms to `interval`; in between, the top-level windows are checked every
        # QUICK_POLL_S (no messages to VCDS), and a new or closed window gets a full snapshot at once.
        start = last = time.monotonic()
        busy_for = 0.0
        deadline = start + timeout
        step = min(0.05, interval)
        due, windows = start, None
        while (now := time.monotonic()) < deadline:
            if now >= due:
                self.snapshot()
                now = time.monotonic()  # a snapshot that hung on a busy VCDS counts as busy time
                self.set_progress(f"waiting for {what}, {round(now - start)} s")
                if hit := pred(self):
                    return hit
                act = self.active()
                if act and act.screen_id == "busy" and self._busy_budget > 0:
                    used = min(max(0.0, now - last), self._busy_budget)
                    self._busy_budget -= used
                    busy_for += used
                    deadline += used
                last, due = now, now + step * config.PACE
                step = min(step * 1.5, interval)
            pause(min(QUICK_POLL_S, max(0.0, due - time.monotonic()) / max(config.PACE, 1e-9)))
            seen = self._quick_window_signature()
            if windows is not None and seen != windows:
                due = time.monotonic()
            windows = seen
        act = self.active()
        waited = round(time.monotonic() - start)
        if act and act.screen_id == "busy" and busy_for >= UNRESPONSIVE_S:  # it never answered: say so plainly
            raise BridgeError("vcds_unresponsive", f"VCDS has not answered for {waited}s (waiting for {what})")
        raise BridgeError("timeout", f"waited {waited}s for {what}", active=act.summary() if act else None)

    # -------------------------------------------------------------- capture
    def capture(self, hwnd: int | None = None, name: str | None = None) -> dict:
        if hwnd is None:
            self.snapshot()
            act = self.active()
            hwnd = act.hwnd if act else None
        if not hwnd:
            self.raise_if_closing()  # live (pc-chaos): VCDS killed just before a screenshot
            raise BridgeError("no_session", "no VCDS window to capture")
        stem = name or f"cap-{int(time.time() * 1000)}"
        bmp = self.run_dir / f"{stem}.bmp"
        r = self.call("capture", hwnd=hwnd, path=self.cfg.unix_path_to_wine(bmp), timeout=15)
        png = self.run_dir / f"{stem}.png"
        if bmp.exists():
            bmp_to_png(bmp, png)
            bmp.unlink()
        return {"path": str(png), "width": r.get("width"), "height": r.get("height"), "method": r.get("method"),
                "window": hwnd}

    def read_control(self, ref: str, offset: int = 0, limit: int = 200) -> dict:
        hwnd = parse_ref(ref)
        kind = None
        for s in self.screens:
            for c in s.controls:
                if c.hwnd == hwnd:
                    kind = c.kind
                    break
            if kind is not None:
                break
        if kind is None:
            raw = self.call("describe", hwnd=hwnd)["control"]
            kind = control_from_raw(raw, raw.get("parent", 0)).kind
            described_text = raw.get("text", "")
        else:
            described_text = None
        if kind in ("listview", "listbox", "combobox"):
            r = self.call("items", hwnd=hwnd, offset=offset, limit=limit, timeout=30)
            rows = r.get("rows", [])
            total = r.get("total", 0)
            return {"ref": ref, "source": r.get("source"), "owner_data": r.get("owner_data", False),
                    "columns": r.get("columns"), "total": total, "offset": offset, "rows": rows,
                    **({"checked": r["checked"]} if "checked" in r else {}),
                    "returned": len(rows), "complete": offset + len(rows) >= total,
                    "next_offset": offset + len(rows) if offset + len(rows) < total else None}
        text = described_text if described_text is not None else self.call("describe", hwnd=hwnd)["control"]["text"]
        lines = text.splitlines()
        page = lines[offset: offset + limit]
        return {"ref": ref, "source": "WM_GETTEXT", "total": len(lines), "offset": offset, "rows": page,
                "returned": len(page), "complete": offset + len(page) >= len(lines),
                "next_offset": offset + len(page) if offset + len(page) < len(lines) else None}
