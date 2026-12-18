"""The single implementation behind both the CLI and the MCP server.

Owns one VCDS session, serializes operations, enforces one controlling
client at a time (lease), and holds change plans and approvals.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from . import cars, flows, notify, report
from .approval import ApprovalBook, GuiApprover, ScriptedApprover
from .config import Config, load_config, pause
from .errors import BridgeError
from .parsers import redact_vins
from .paths import page_file as _page, state_dir
from .screens import parse_ref, resolve
from .session import Session, TESTED_VCDS_VERSION
from .updates import check_update

READ_ONLY_OPS = {"status", "inspect", "read", "screenshot", "events", "artifact", "lease",
                 "accessibility", "check_update", "cars"}
LEASE_TTL = 120.0
STALE_RECHECK_S = 0.8  # before a stale_view goes out: time for a closing VCDS to take its last window down
FULL_ACCESS_TEXT = (
    "Give the AI agent full access to VCDS for this session?\n\n"
    "It will be able to code modules, change adaptations, run Basic Settings and Output Tests, and clear fault "
    "codes without asking you first. Reading is always allowed.\n\n"
    "This lasts until the session stops. You can take it back at any time by telling the agent to ask again.")
WATCH_TEXT = {True: "\n\nVCDS stays on your screen, so you can watch every click it makes. Tell the agent to hide it "
                    "whenever you like.",
              False: "\n\nVCDS runs out of sight now. Tell the agent to show it if you want to watch every click."}
READ_ONLY_OFF_TEXT = ("The agent asks to leave read-only mode. Yes lets it change your car again (it still asks "
                      "you in chat before each change, unless you give it full access). No keeps it read-only.")
RECENT_S = 20.0  # an agent that acted this recently is mid-task, even if it holds no lease (CLI agents)
LONG_OP_S = 30.0  # a job this long, with VCDS out of sight, ends with a desktop notice
LONG_OP_NAMES = {"autoscan": "Auto-Scan", "measure": "Measuring", "module": "Module read",
                 "change": "Change", "clear_codes": "Clearing fault codes", "port_test": "Port test"}


def _real_path(p: str | None) -> str | None:
    """The path as Windows reports a running program's (long names, links resolved), for the open-VCDS watcher;
    a configured 8.3 name or a junction would otherwise never match."""
    if not p:
        return None
    try:
        return os.path.realpath(p) if os.path.exists(p) else os.path.abspath(p)
    except (OSError, ValueError):
        return p


class Bridge:
    def __init__(self, cfg: Config | None = None, approver=None, helper_factory=None):
        self.cfg = cfg or load_config()
        self.lock = threading.RLock()
        self._lease_lock = threading.Lock()
        self._in_flight_client: str | None = None
        self._stop_epoch = 0
        self._starting_session: Session | None = None
        self._notice: dict | None = None  # something the user did, for the agent's next reply
        self._last_act = float("-inf")  # time.monotonic() when the last mutating op ended
        self.session: Session | None = None
        self.lease: dict | None = None
        self.helper_factory = helper_factory
        # Read-only outlives sessions: a stop/start, a hand-over to the user or a VCDS that died must not lift it.
        # Only a yes in the desktop dialog does (op_access).
        # A file keeps it across a restart of the daemon itself (a crash, a reboot, `daemon stop`).
        self._read_only_file = state_dir() / "read-only"  # not the runs folder: config can move that
        self.read_only = bool(self.cfg.read_only) or self._read_only_file.is_file()
        self.sim = None
        if self.cfg.backend == "sim" and helper_factory is None:
            from .sim import FakeHelper, FakeVcds, load_scenario
            vdir = Path(self.cfg.runs_dir) / "sim-vcds"
            self.cfg.vcds_exe = str(vdir / "VCDS.EXE")
            self.helper_factory = lambda: FakeHelper(self._new_sim(FakeVcds, load_scenario(), vdir))
        if approver is None:
            if self.cfg.backend == "sim":
                answers = [a.strip().lower() in ("yes", "y", "1", "true")
                           for a in os.environ.get("VCDS_BRIDGE_SIM_APPROVALS", "").split(",") if a.strip()]
                approver = ScriptedApprover(answers)
            else:
                approver = GuiApprover()
        self.book = ApprovalBook(approver, self.cfg.backend)

    def _new_sim(self, cls, scenario, vdir):
        self.sim = cls(scenario, vdir)
        return self.sim

    # ------------------------------------------------------------ dispatch
    def handle(self, op: str, args: dict | None = None, client: str = "anon") -> dict:
        args = dict(args or {})
        if op == "lease":
            args["client"] = client  # the caller's own id, never one named in the arguments
        fn = getattr(self, f"op_{op}", None)
        if fn is None:
            return BridgeError("bad_request", f"unknown op {op}").to_dict()
        t0 = time.perf_counter()
        sess0 = self.session
        calls0 = sess0.helper_calls if sess0 else 0
        try:
            lock_timeout = 5 if op in ("status", "stop", "lease", "events", "check_update") else 30
            if not self.lock.acquire(timeout=lock_timeout):
                if op == "stop":
                    # Emergency stop: only the lease owner (or anyone if no active lease/mutating op) may force-stop.
                    with self._lease_lock:
                        now = time.monotonic()
                        owner_ok = (
                            (self._in_flight_client is not None and self._in_flight_client == client)
                            or (self._in_flight_client is None
                                and (not self.lease or self.lease["client"] == client or self.lease["expires"] <= now))
                        )
                        if owner_ok:
                            self._stop_epoch += 1
                            s = self.session
                            s_start = self._starting_session
                            self.session = None
                            self._starting_session = None
                            self.lease = None
                    if owner_ok:
                        for target in (s, s_start):
                            if target is not None:
                                try:
                                    target.stop(force=True)
                                except Exception:
                                    pass
                        self.book.plans.clear()
                        return {"ok": True, "stopped": True, "forced": True}
                said = self.session.progress_now() if self.session else None
                raise BridgeError("session_busy", "another operation is running", lease=self._lease_view(),
                                  **({"progress": said} if said else {}))
            mutating = op not in READ_ONLY_OPS
            with self._lease_lock:
                epoch0 = self._stop_epoch
            try:
                if mutating:
                    self._take_lease(client)
                    with self._lease_lock:
                        self._in_flight_client = client
                if self.session:
                    self.session.reset_busy_budget()
                res = fn(**args)
                sess = self.session  # read once: an emergency stop may clear it from another thread
                if sess and isinstance(res, dict):
                    try:
                        res.update(report.attach(op, args, res, sess.run_dir, {
                            "vcds_version": sess.vcds_version, "redact_vin": sess.redact_vin}))
                    except Exception as e:  # noqa: BLE001 - the overview is a courtesy; it must never cost the read
                        sess.log("report_failed", op=op, error=f"{type(e).__name__}: {e}")
                    try:
                        res.update(cars.file_result(self.cfg, op, args, res, sess.vehicle,
                                                    {"vcds_version": sess.vcds_version, "session": sess.id}))
                    except Exception as e:  # noqa: BLE001 - the car book is a courtesy; it must never cost the read
                        sess.log("car_book_failed", op=op, error=f"{type(e).__name__}: {e}")
                        res["car_book_error"] = (f"not filed in the car book ({type(e).__name__}); the run "
                                                 "folder still has it")  # the user must hear history was not kept
                    res = report.for_agent(op, res)
                if mutating and sess and isinstance(res, dict):
                    if seen := sess.user_activity():
                        res["user_activity"] = seen
                with self._lease_lock:
                    stopped_mid = (self._stop_epoch != epoch0)
                if op == "start" and stopped_mid:
                    raise BridgeError("no_session", "session was stopped during start")
                if op != "stop" and stopped_mid:
                    raise BridgeError("unknown_outcome", "session was stopped mid-operation")
            except BridgeError as e:
                with self._lease_lock:
                    stopped_mid = (self._stop_epoch != epoch0)
                if op not in ("stop", "start") and mutating and stopped_mid and e.code != "unknown_outcome":
                    raise BridgeError("unknown_outcome", "session was stopped mid-operation",
                                      original_error=e.code) from None
                self._unless_vcds_closed(op, e)
                raise
            finally:
                if op not in ("status", "events", "lease", "check_update"):  # the user's own checks do not count
                    self._last_act = time.monotonic()
                with self._lease_lock:
                    if mutating and self._in_flight_client == client:
                        self._in_flight_client = None
                    if mutating and self.lease and self.lease["client"] == client:
                        self.lease["expires"] = time.monotonic() + LEASE_TTL
                self.lock.release()
            if isinstance(res, dict) and "ok" not in res:
                res = {"ok": True, **res}
        except BridgeError as e:
            if sess := self.session:
                sess.log("error", op=op, code=e.code, message=e.message)
                if op == "clear_codes" or (op == "change" and args.get("action") == "execute"):
                    try:  # a write that failed is part of the car's history too
                        plan = self.book.plans.get(str(args.get("plan_id")))
                        failed = {"ok": False, "error_code": e.code, "committed": e.details.get("committed"),
                                  "address": args.get("address") or (plan.module if plan else None)}
                        cars.file_result(self.cfg, op, args, failed, sess.vehicle,
                                         {"vcds_version": sess.vcds_version, "session": sess.id})
                    except Exception as fe:  # noqa: BLE001 - never hide the write's own error behind this one
                        sess.log("car_book_failed", op=op, error=f"{type(fe).__name__}: {fe}")
            res = e.to_dict()
        except ValueError as e:
            res = BridgeError("bad_request", str(e)).to_dict()
        except TypeError as e:
            # Distinguish bad op arguments from internal bugs inside flow code.
            code = "bad_request" if f"op_{op}()" in str(e) else "internal_error"
            res = BridgeError(code, str(e)).to_dict()
        except Exception as e:
            if self.session:
                self.session.log("error", op=op, code="internal_error", message=str(e))
            res = BridgeError("internal_error", f"{type(e).__name__}: {e}").to_dict()
        if sess := self.session:  # per-op cost, read back with the events op
            # start/show/hide may replace the session: its calls then count from zero (they came out negative)
            calls = sess.helper_calls - (calls0 if sess is sess0 else 0)
            sess.log("op", op=op, ms=round((time.perf_counter() - t0) * 1000, 1), helper_calls=calls,
                     ok=res.get("ok", True))
        self._tell_when_done(op, time.perf_counter() - t0, res)
        if self._notice and op not in ("events", "lease"):
            notice, self._notice = self._notice, None
            res["user_activity"] = {**(res.get("user_activity") or {}), **notice}
        return res

    def _tell_when_done(self, op: str, seconds: float, res: dict) -> None:
        """The user may be away from a VCDS they cannot see: tell them when a long job ends."""
        s = self.session
        if seconds < LONG_OP_S or op not in LONG_OP_NAMES or not s or s.visible:
            return
        ok = res.get("ok", True)
        target = res.get("report_file") or res.get("car_folder") if ok else None
        if not notify.can_open(target):
            target = None  # no "click to open" where a click does nothing (Linux notify-send, a missing file)
        notify.notify(f"{LONG_OP_NAMES[op]} {'done' if ok else 'stopped'}",
                      ("Click to open the report." if target and target == res.get("report_file") else
                       "Click to open the car's folder." if target else "Your AI agent has the result.")
                      if ok else "Your AI agent will tell you what happened.", open_path=target)

    # ------------------------------------------------------ the user and VCDS
    def _watch_for_user_opens(self, s: Session) -> None:
        if not (self.cfg.native_windows and self.cfg.backend != "sim" and not s.visible and s.pid):
            return
        from . import winproc
        from .watch import OpenWatcher
        s.watcher = OpenWatcher(s.pid, lambda _pid: self.user_opened_vcds(s), all_pids=winproc.all_pids,
                                exe_name=winproc.exe_path, exe=_real_path(self.cfg.vcds_exe) or "VCDS.EXE").start()

    def _idle(self) -> bool:
        if time.monotonic() - self._last_act < RECENT_S:
            return False
        with self._lease_lock:
            return self._in_flight_client is None and (not self.lease or self.lease["expires"] <= time.monotonic())

    def user_opened_vcds(self, s: Session) -> bool:
        """The user started VCDS while the bridge runs it out of sight. VCDS allows one copy, so theirs closed
        at once without a word. If no agent is busy, show VCDS and hand it to them; otherwise tell them why
        nothing opened, and tell the agent. Returns True when VCDS was shown."""
        shown = None
        if self.lock.acquire(blocking=False):
            try:
                if self.session is s and s.started_by_us and not s.visible and self._idle():
                    shown = self._hand_vcds_to_user(s)
            finally:
                self.lock.release()
        if shown == "closed":
            notify.notify("Open VCDS again", "Your AI agent's hidden VCDS is closed now, so yours can start.")
            self._notice = {"user_opened_vcds": True, "shown": False, "note": (
                "The user opened VCDS while it was hidden for you. The bridge closed its hidden copy for them but "
                "could not reopen it; they will start VCDS themselves. Call vcds_session start to attach to it.")}
        elif shown:
            notify.notify("VCDS is on your screen",
                          "Your AI agent had it open out of sight. It stays open for you when the agent is done.")
            self._notice = {"user_opened_vcds": True, "shown": True, "note": (
                "The user opened VCDS themselves. It was idle, so the bridge put it on their screen and will leave "
                "it open when the session stops. Inspect before acting: they may be using it.")}
        else:
            notify.notify("VCDS is busy with your AI agent",
                          "It runs out of sight while the agent works. Ask the agent to show it, or wait until it is done.")
            self._notice = {"user_opened_vcds": True, "shown": False, "note": (
                "The user just tried to open VCDS. It runs only once and is hidden for you, so nothing opened for "
                "them. Tell them what you are doing, and offer to show it (vcds_session start visible=true) when "
                "you reach a stopping point.")}
        if self.session:
            self.session.log("user_opened_vcds", shown=shown is True)
        return shown is True

    def _hand_vcds_to_user(self, s: Session) -> bool | str:
        """True when VCDS is now on the user's screen; False if it was left hidden (not on the main screen);
        'closed' if the hidden copy was closed but a shown one did not start."""
        try:
            self._require_main_screen(s, "show VCDS")
        except BridgeError:
            return False
        s.stop()
        self.session = None
        self.lease = None
        new = self._make_session()
        new.focus_back = False  # they asked for VCDS: let it come to the front
        try:
            new.start(visible=True)
        except Exception:  # noqa: BLE001 - reported to the user and the agent instead
            return "closed"
        new.started_by_us = False  # theirs now: stop leaves it open
        self.session = new
        return True

    def _make_session(self) -> Session:
        s = Session(self.cfg, helper=self.helper_factory() if self.helper_factory else None)
        if self.read_only:
            s.access = "read_only"
        return s

    def _open_session(self, begin, *, focus_back: bool = True) -> tuple[Session, dict]:
        """Make a new session and run `begin(session)`. Registered while it starts, so an emergency stop in that
        time stops it too; it becomes self.session only if no stop came in between."""
        s = self._make_session()
        s.focus_back = focus_back
        with self._lease_lock:
            epoch0 = self._stop_epoch
            self._starting_session = s
        try:
            info = begin(s)
        except BridgeError:
            with self._lease_lock:
                if self._stop_epoch != epoch0:
                    raise BridgeError("no_session", "session was stopped during start") from None
            raise
        finally:
            with self._lease_lock:
                if self._starting_session is s:
                    self._starting_session = None
        with self._lease_lock:
            aborted = (self._stop_epoch != epoch0) or s.stopped
            if not aborted:
                self.session = s
        if aborted:
            s.stop(force=True)
            raise BridgeError("no_session", "session was stopped during start")
        return s, info

    @staticmethod
    def _require_main_screen(s: Session, what: str) -> None:
        s.snapshot(bump=False)
        act = s.active()
        if not act or act.screen_id != "main":
            raise BridgeError("not_actionable", f"cannot {what} while VCDS shows '{act.title if act else '?'}'",
                              next_step="Finish or close what is open (vcds_session back), then try again.")

    def _lease_view(self) -> dict | None:
        """The lease as clients see it. Kept on the monotonic clock inside, so a clock change cannot lock anyone out."""
        lease = self.lease  # read once: status calls this without the lease lock
        left = lease["expires"] - time.monotonic() if lease else 0
        return {"client": lease["client"], "seconds_left": round(left)} if lease and left > 0 else None

    def _take_lease(self, client: str) -> None:
        with self._lease_lock:
            now = time.monotonic()
            if self.lease and self.lease["client"] != client and self.lease["expires"] > now:
                raise BridgeError("session_busy", f"session is controlled by {self.lease['client']}",
                                  lease=self._lease_view())
            self.lease = {"client": client, "expires": now + LEASE_TTL}

    def _sess(self) -> Session:
        if not self.session:
            raise BridgeError("no_session", "no VCDS session")
        return self.session

    # ---------------------------------------------------------- session ops
    def op_status(self) -> dict:
        s = self.session
        if not s:
            return {"session": None, "backend": self.cfg.backend, "lease": self._lease_view(),
                    "vehicle": {"state": "unknown"}, "adapter": None}
        alive = bool(s.helper and s.helper.alive)
        running = alive and s.vcds_running()
        active = None
        if running:
            try:
                s.snapshot(bump=False)
                a = s.active()
                active = a.summary() if a else None
            except BridgeError as e:
                active = {"error": e.code}
        veh = dict(s.vehicle) if not s.redact_vin else {k: v for k, v in s.vehicle.items() if k != "vin"}
        if not running and veh.get("state") == "connected":
            veh["state"] = "unknown"  # live 2026-12-08: VCDS closed, yet the car still read as connected
        out = {"session": s.id, "backend": self.cfg.backend, "vcds_pid": s.pid, "helper_alive": alive,
               "vcds_running": running, "display": s.display.name if s.display else None, "visible": s.visible,
               "active_screen": active,
               "adapter": s.adapter, "vehicle": veh, "access": s.access, "redact_vin": s.redact_vin,
               "vcds_version": s.vcds_version, "tested_vcds_version": TESTED_VCDS_VERSION,
               "lease": self._lease_view(), "run_dir": str(s.run_dir)}
        if s.vcds_version and s.vcds_version != TESTED_VCDS_VERSION:
            out["version_notice"] = (
                f"VCDS {s.vcds_version} differs from tested {TESTED_VCDS_VERSION}. Call check_update to see if a "
                f"newer bridge release supports it; if not, adapt via inspect + act.")
        if s.non_english_ui:
            out["language_notice"] = (
                "Non-English VCDS UI detected: using language-independent Win32 Control ID matching. "
                "Standard screens work across all VCDS languages; use vcds_inspect + vcds_act if a localized dialog differs.")
        if self.cfg.warnings:
            out["config_warnings"] = list(self.cfg.warnings)
        return out

    def _use_vcds_exe(self, vcds_exe: str) -> str:
        """Take a VCDS.EXE path from the agent (found on this PC or given by the user) and remember it."""
        from pathlib import Path
        from .config import save_setting
        p = Path(vcds_exe).expanduser()
        if not (p.is_file() and p.name.upper().startswith("VCDS") and p.suffix.upper() == ".EXE"):
            raise BridgeError("bad_request", f"not a VCDS program: {vcds_exe}",
                              next_step="Pass the full path of VCDS.EXE (e.g. D:\\Ross-Tech\\VCDS\\VCDS.EXE).")
        self.cfg.vcds_exe = str(p)
        return str(save_setting("vcds_exe", str(p)))

    def op_start(self, visible: bool | None = None, attach: bool = False, pid: int | None = None,
                 vcds_exe: str | None = None) -> dict:
        saved_to = self._use_vcds_exe(vcds_exe) if vcds_exe else None
        if self.session:
            s = self.session
            if visible is None:  # live (garage/pc-chaos.py): a plain start on a VCDS the user watched reopened it
                visible = s.visible  # out of sight; start is called freely, so it keeps what was chosen
            if s.helper and s.helper.alive and s.vcds_running():
                if visible == s.visible or not s.started_by_us:
                    return {"already_running": True, **self.op_status()}
                self._require_main_screen(s, "switch between showing and hiding VCDS")
                s.stop()  # the user wants to watch (or stop watching): reopen VCDS that way
            else:
                s.stop()  # VCDS or the helper died: replace the dead session
            self.session = None
        if visible is None:
            visible = bool(self.cfg.visible)
        s, info = self._open_session(lambda s: s.attach(pid) if attach else s.start(visible=visible))
        if s.vcds_version is None:  # attaching skips the first snapshot that normally reads the version
            try:
                s.snapshot(bump=False)
            except BridgeError:
                pass
        info.setdefault("visible", s.visible)
        if self.cfg.warnings:
            info["config_warnings"] = list(self.cfg.warnings)
        self._watch_for_user_opens(s)
        if saved_to:
            info["vcds_exe_saved_to"] = saved_to
        if s.runs_fallback:
            info["runs_notice"] = s.runs_fallback
        if left := flows.unfinished_changes(self.cfg):  # the bridge stopped mid-change: the car may hold it
            info["unfinished_changes"] = {"changes": left, "next_step": flows.UNFINISHED_NEXT}
        out = {"started": not attach and not info.get("attached_existing"), "redact_vin": s.redact_vin, "vcds_version": s.vcds_version,
               "tested_vcds_version": TESTED_VCDS_VERSION, **info}
        if s.vcds_version and s.vcds_version != TESTED_VCDS_VERSION:
            out["version_notice"] = (
                f"VCDS {s.vcds_version} differs from tested {TESTED_VCDS_VERSION}. Call check_update to see if a "
                f"newer bridge release supports it; if not, adapt via inspect + act.")
        if s.non_english_ui:
            out["language_notice"] = (
                "Non-English VCDS UI detected: using language-independent Win32 Control ID matching. "
                "Standard screens work across all VCDS languages; use vcds_inspect + vcds_act if a localized dialog differs.")
        return out

    def _unless_vcds_closed(self, op: str, e: BridgeError) -> None:
        """Live 2026-12-10 (garage/pc-chaos.py, P0805): Alt+F4 closed VCDS during a gateway list. The answer was
        stale_view while VCDS's main window was still on screen as it closed. Before a stale_view goes out, look
        once more a moment later: a VCDS that has closed is said plainly."""
        s = self.session
        if e.code != "stale_view" or op in ("act", "read") or not s or not s.pid:
            return  # act/read: a stale ref is the agent's own, and VCDS is fine
        pause(STALE_RECHECK_S)
        try:
            s.raise_if_closing()
        except BridgeError as closed:
            if closed.code == "vcds_exited":
                raise closed from None

    def op_vin(self, mode: str) -> dict:
        """'show': include the real VIN in MCP replies for this session. 'hide': mask it again (default)."""
        s = self._sess()
        if mode not in ("show", "hide"):
            raise BridgeError("bad_request", "mode must be show or hide")
        s.redact_vin = (mode == "hide")
        s.log("vin", mode=mode)
        return {"redact_vin": s.redact_vin}

    def op_cars(self, open_folder: bool = False, name: str | None = None) -> dict:
        """The car book: one folder per car with its reports. open_folder shows it (or one car) in the file manager."""
        root = cars.library_root(self.cfg)
        listed = cars.list_cars(self.cfg)
        out = {"library": str(root), "cars": listed}
        if open_folder:
            target = root
            if name:
                want = name.strip().lower()  # an agent sees the VIN in a folder name masked
                hit = next((c for c in listed if want in (c["name"].lower(), redact_vins(c["name"]).lower())), None)
                if hit is None:
                    raise BridgeError("not_found", f"no car folder named {name!r}",
                                      cars=[c["name"] for c in listed])
                target = Path(hit["folder"])
            target.mkdir(parents=True, exist_ok=True)
            out["opened"] = _open_in_file_manager(target)
        return out

    def op_check_update(self) -> dict:
        """Check GitHub Releases for a newer bridge release; degrades cleanly when offline."""
        return check_update(self.session.vcds_version if self.session else None)

    def op_access(self, mode: str) -> dict:
        """'full': the agent writes without asking, after one yes in a dialog on the user's desktop.
        'ask': back to asking in chat before every write (no dialog needed to give rights back).
        'read_only': nothing that can change the car is sent. The agent can turn it on; only the user, in the
        desktop dialog, can turn it off again, so it holds even against an agent that passes user_confirmed."""
        s = self._sess()
        if mode not in ("full", "ask", "read_only"):
            raise BridgeError("bad_request", "mode must be full, ask or read_only")
        # Every yes comes before any state changes: a no at any step leaves the access exactly as it was.
        if self.read_only and mode != "read_only":
            if not self.book.approver.ask("VCDS bridge: allow changes", READ_ONLY_OFF_TEXT,
                                          ok="Allow changes", cancel="Stay read-only"):
                raise BridgeError("approval_denied", "the user kept the session read-only")
        if mode == "full" and s.access != "full":
            if not self.book.approver.ask("VCDS bridge: full access", FULL_ACCESS_TEXT + WATCH_TEXT[bool(s.visible)]):
                raise BridgeError("approval_denied", "the user did not give full access; keep asking before writes"
                                  if not self.read_only else "the user did not give full access; still read-only")
        warning = self._keep_read_only(mode == "read_only")
        s.log("access", mode=mode, from_mode=s.access)
        s.access = mode
        return {"access": mode, **({"warning": warning} if warning else {})}

    def _keep_read_only(self, on: bool) -> str | None:
        """Set read-only on the bridge and in its file. Turning it on holds even if the file cannot be written
        (then only until the bridge stops: the warning says so); turning it off fails while the file stays."""
        f = self._read_only_file
        try:
            if on:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(f"read-only since {time.strftime('%Y-%m-%d %H:%M:%S')}\n", encoding="utf-8")
            else:
                f.unlink(missing_ok=True)
        except OSError as e:
            if not on:
                raise BridgeError("internal_error", f"read-only stays on: its file could not be removed "
                                  f"({e.strerror or e}): {f}") from None
            self.read_only = True
            return f"read-only holds only until the bridge stops: {f} could not be written ({e.strerror or e})"
        self.read_only = on
        return None

    def _consent(self, user_confirmed: bool) -> bool:
        """A write may go ahead with full access, or when the agent asked the user in chat and passed bool True."""
        return (user_confirmed is True) or (self.session is not None and self.session.access == "full")

    def op_stop(self) -> dict:
        with self._lease_lock:
            self._stop_epoch += 1
        if self.session:
            self.session.stop()
        self.session = None
        with self._lease_lock:
            self.lease = None
        self.book.plans.clear()
        return {"stopped": True}

    def op_lease(self, action: str = "status", *, client: str) -> dict:
        if action not in ("status", "release"):
            raise BridgeError("bad_request", "action must be status or release")
        if action == "release":
            self.release_lease(client)
        with self._lease_lock:
            return {"lease": self._lease_view()}

    def release_lease(self, client: str) -> None:
        with self._lease_lock:
            if self.lease and self.lease["client"] == client:
                self.lease = None

    # ------------------------------------------------------------- UI ops
    def op_inspect(self, screen: str | None = None, include_static: bool = True) -> dict:
        s = self._sess()
        s.snapshot()
        return s.view(include_static=include_static, screen_filter=screen)

    def op_act(self, action: str, ref: str | None = None, snapshot_id: int | None = None, text: str | None = None,
               index: int | None = None, vk: int | None = None, x: int | None = None, y: int | None = None,
               double: bool = False, selector: dict | None = None, id: int | None = None,
               checked: bool | None = None, user_confirmed: bool = False) -> dict:
        s = self._sess()
        fresh = False
        if ref is None:
            if not selector or not isinstance(selector, dict):
                raise BridgeError("bad_request", "give ref (from inspect) or selector dict")
            allowed_keys = {"text", "kind", "screen", "context", "id", "include_hidden"}
            bad_keys = sorted(set(selector) - allowed_keys)
            if bad_keys:
                raise BridgeError("bad_request", f"unknown selector key(s): {', '.join(bad_keys)}")
            if "include_hidden" in selector and not isinstance(selector["include_hidden"], bool):
                raise BridgeError("bad_request", "selector.include_hidden must be a boolean")
            s.snapshot()
            try:
                ref = resolve(s.screens, **selector).ref
            except BridgeError as e:
                busy = next((w for w in s.screens if w.screen_id == "busy"), None)
                if e.code == "not_found" and busy:  # a hung window lists no controls: say so, not "not found"
                    raise BridgeError("vcds_busy", f"'{busy.title}' does not answer window messages") from e
                if e.code == "not_found":
                    s.raise_if_closing()
                raise
            snapshot_id = s.generation
            fresh = True
        extra = {k: v for k, v in dict(text=text, index=index, vk=vk, x=x, y=y, double=double, id=id,
                                       checked=checked).items()
                 if v is not None}
        return s.act(action, ref, snapshot_id=snapshot_id, fresh=fresh, approved=self._consent(user_confirmed),
                     allow_clear_codes=False, **extra)

    def op_read(self, ref: str, offset: int = 0, limit: int = 200) -> dict:
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise BridgeError("bad_request", "offset must be a non-negative integer")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 2000:
            raise BridgeError("bad_request", "limit must be an integer between 1 and 2000")
        return self._sess().read_control(ref, offset, limit)

    def op_screenshot(self, ref: str | None = None) -> dict:
        s = self._sess()
        hwnd = parse_ref(ref) if ref else None
        r = s.capture(hwnd)
        if self.cfg.native_windows and self.cfg.backend != "sim" and r.get("window"):
            from . import winproc
            if winproc.is_minimized(r["window"]):
                # Seen live: a minimised VCDS gives a 199x34 picture of its title bar. Restoring it would pop it
                # up in front of the user, so say what happened instead.
                Path(r["path"]).unlink(missing_ok=True)
                raise BridgeError("window_minimized", "the user minimised VCDS, so there is nothing to capture")
        return r

    def op_events(self, last: int = 50) -> dict:
        if not isinstance(last, int) or isinstance(last, bool) or not 1 <= last <= 5000:
            raise BridgeError("bad_request", "last must be an integer between 1 and 5000")
        return {"events": list(self._sess().events)[-last:]}

    def op_accessibility(self, ref: str | None = None) -> dict:
        """Compare Win32, MSAA and UIA coverage for a window."""
        s = self._sess()
        if ref:
            hwnd = parse_ref(ref)
        else:
            s.snapshot()
            act = s.active()
            if not act:
                raise BridgeError("no_session", "no active VCDS window")
            hwnd = act.hwnd
        win32 = s.call("tree", hwnd=hwnd)
        out = {"win32_controls": win32["count"]}
        for op in ("msaa_controls", "uia"):
            try:
                r = s.call(op, hwnd=hwnd, timeout=20)
                nodes = r.get("nodes", [])
                out[op] = {"count": r.get("count"), "named": sum(1 for n in nodes if n.get("name")),
                           "with_role_or_type": sum(1 for n in nodes if n.get("role", -1) not in (-1, 10) or
                                                    n.get("control_type", 0) not in (0,)),
                           "sample": nodes[:5]}
            except BridgeError as e:
                out[op] = {"error": e.code}
        return out

    def op_back(self) -> dict:
        return flows.go_main(self._sess())

    def op_show(self, address: str | None = None, visible: bool = True) -> dict:
        """Put VCDS on the user's screen, on one module's fault codes if an address is given; or hide it again.
        Windows cannot move a window to another desktop, so VCDS is reopened (from the main screen; nothing is
        committed on the way back)."""
        if not isinstance(visible, bool):
            raise BridgeError("bad_request", "visible must be true or false")
        if address is not None and not visible:
            raise BridgeError("bad_request", "address goes with show, not hide")
        s = self._sess()
        if s.visible != visible:
            if not s.started_by_us:
                raise BridgeError("not_actionable", "this VCDS was opened by the user and is theirs to show or hide",
                                  next_step="Tell the user where VCDS is; it is already a normal window.")
            s.snapshot(bump=False)
            if (act := s.active()) and act.screen_id in ("message", "session_log_close"):
                # Never answer a dialog the user may be reading; plain screens are left with their own back buttons.
                raise BridgeError("not_actionable", f"VCDS shows a dialog: '{act.title}'", dialog=act.summary(),
                                  next_step="Tell the user what the dialog says and let them answer it, then try again.")
            flows.go_main(s, fresh=True)
            s.stop()
            self.session = None
            # They asked to see it: let it come to the front.
            s, _ = self._open_session(lambda n: n.start(visible=visible), focus_back=not visible)
            self._watch_for_user_opens(s)
        if address is not None and visible:
            flows.read_faults(s, address, freeze_frame=True)  # leaves the fault list open on screen
        act = s.active()
        out = {"visible": s.visible, "screen": act.summary() if act else None}
        if visible:
            out["note"] = ("VCDS is on the user's screen now. Tell them what it shows. Before you click anything "
                           "else in it, say so: they are watching.")
        return out

    # ------------------------------------------------------ diagnostics ops
    def op_port_test(self) -> dict:
        return flows.port_test(self._sess())

    def op_autoscan(self, chassis: str | None = None, timeout: float = 900, gateway_only: bool = False) -> dict:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= float(timeout) <= 3600:
            raise BridgeError("bad_request", "timeout must be a number between 1 and 3600 seconds")
        return flows.autoscan(self._sess(), chassis=chassis, timeout=float(timeout), gateway_only=gateway_only)

    def op_module(self, action: str, address: str | None = None, freeze_frame: bool = True,
                  function: str | None = None, channel: str | None = None) -> dict:
        s = self._sess()
        if action == "read" and function == "adaptation":
            return flows.adaptation_read(s, address, channel)
        if action == "read":
            return flows.module_read(s, address, function or "")
        if action == "open":
            return flows.open_module(s, address)
        if action == "close":
            return flows.close_module(s)
        if action == "faults":
            return flows.read_faults(s, address, freeze_frame=freeze_frame)
        raise BridgeError("bad_request", "action must be open|close|faults|read")

    def op_measure(self, action: str, address: str | None = None, search: str | None = None,
                   seconds: float = 10.0, channels: list[str] | None = None, groups: list | None = None) -> dict:
        s = self._sess()
        if action == "blocks":
            return flows.measuring_blocks(s, address, groups or [])
        if action == "channels":
            return flows.amv_channels(s, address, search)
        if action == "log":
            flows.check_log_seconds(seconds)  # live 2026-12-08: a bad length opened the module first
        if address and action in ("select", "snapshot", "log"):
            flows.amv_open(s, address)  # no-op when AMV is already open on this module
        if action == "select":
            return flows.amv_select(s, channels or [])
        if action == "snapshot":
            return flows.amv_snapshot(s)
        if action == "log":
            if channels:  # the channels to log, picked first (they were ignored before: an empty log came back)
                flows.amv_select(s, channels)
            return flows.measure_log(s, seconds)
        raise BridgeError("bad_request", "action must be blocks|channels|select|snapshot|log")

    def op_clear_codes(self, address: str, user_confirmed: bool = False) -> dict:
        self._sess().raise_if_read_only()
        return flows.clear_codes(self._sess(), address, self._consent(user_confirmed))

    def op_change(self, action: str, kind: str | None = None, module: str | None = None,
                  params: dict | None = None, expected_effect: str = "", preconditions: list[str] | None = None,
                  plan_id: str | None = None, user_confirmed: bool = False) -> dict:
        if action == "resolve":  # bookkeeping only: needs no VCDS
            return flows.resolve_change(plan_id)
        s = self._sess()
        if action == "prepare":
            plan = self.book.add(flows.prepare_plan(s, kind, module, params or {}, expected_effect,
                                                    preconditions or []))
            ask = s.access != "full"
            return {"plan": plan.public(), "access": s.access,
                    "next_step": ("Show this plan to the user in chat and ask; if they say yes, call execute with "
                                  "plan_id and user_confirmed=true." if ask else
                                  "Full access: call execute with plan_id.")}
        if action == "execute":
            if not plan_id:
                raise BridgeError("bad_request", "plan_id is required for action='execute'")
            return flows.execute_plan(s, self.book, self.book.get(plan_id), self._consent(user_confirmed))
        raise BridgeError("bad_request", "action must be prepare|execute|resolve")

    def op_artifact(self, path: str, offset: int = 0, limit: int = 200) -> dict:
        if (not isinstance(path, str) or not path.strip()
                or isinstance(offset, bool) or not isinstance(offset, int) or offset < 0
                or isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000):
            raise BridgeError("bad_request", "path must be a string, offset >= 0, and limit 1..1000")
        if (book := cars.doc_path(self.cfg, path)) is not None:  # "book:<car id>/<file>": the car book
            return _page(book, path, offset, limit)
        p = Path(path).resolve()
        roots = [Path(self.cfg.runs_dir).resolve()]
        if self.cfg.vcds_dir():
            vd = self.cfg.vcds_dir().resolve()
            roots.extend((vd / "Logs", vd / "Scans"))
        if not any(p.is_relative_to(r) for r in roots):
            raise BridgeError("bad_request", "artifacts are limited to the runs folder and VCDS Logs/Scans")
        if not p.is_file():
            raise BridgeError("not_found", f"artifact not found: {p}")
        return _page(p, str(p), offset, limit)


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _open_in_file_manager(path: Path) -> bool:
    """Show a folder to the user: Explorer on Windows, the desktop's file manager on Linux."""
    import subprocess
    try:
        if os.name == "nt":
            os.startfile(str(path))  # noqa: S606 - a folder the bridge made, opened for the user who asked
        else:
            subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        return True
    except OSError:
        return False
