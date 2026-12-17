"""Error codes shared by CLI and MCP. Each carries a concrete next step."""
from __future__ import annotations

NEXT_STEPS = {
    "no_session": "Start or attach a session first: vcds_session(action='start').",
    "no_vehicle": "The interface answers but no control module does. Walk the user through, one step at a time: 1) ignition on (engine may stay off); 2) press the interface firmly into the OBD port under the dashboard; 3) battery above ~11.5 V (vcds_port_test shows VBat). Then retry. If it still fails: unplug the interface, ignition fully off for 10 s, then on again.",
    "no_adapter": "VCDS cannot find the interface (HEX-V2). Walk the user through, one step at a time: 1) USB cable firmly in at both ends, straight into the PC (no hub), or another USB port; 2) the interface in the OBD port with the ignition on, so its light is on; 3) then run vcds_port_test (VCDS Options > Test). On Windows, Device Manager should list it once plugged in; on Linux check the udev rule.",
    "no_communication": "This control module did not answer. It may not be installed, or the bus may be asleep. Compare with the Auto-Scan module list before concluding.",
    "bus_quiet": "The car's bus stopped answering diagnostics, so nothing is tried for a minute. Do not retry now: ask the user to lock the car, wait 2-3 minutes, unlock and switch the ignition on (or unplug the HEX-V2 and plug it in again), then try after retry_after seconds. If the user has already done that, vcds_session(action='stop') and then 'start' skip the wait.",
    "cooldown": "This module just failed to respond. Wait retry_after seconds before retrying so repeated CAN init attempts do not congest the gateway.",
    "stale_view": "The screen changed since your snapshot. Call vcds_inspect again and use the new refs.",
    "ambiguous_control": "Several controls match. Pick one of the listed candidates by ref, or add class/context to the selector.",
    "modal_blocked": "A dialog is blocking the window. Read it with vcds_inspect and answer it (or close it) before continuing.",
    "incomplete_data": "Only part of the data was captured. See 'coverage' for what is missing; retry or read the raw artifact.",
    "unknown_outcome": "A command timed out with unknown effect. Do NOT repeat it blindly. Inspect the current screen to learn what happened.",
    "approval_required": "This can change the car. Tell the user in plain words what you are about to do and why, and ask. If they say yes, call again with user_confirmed=true. With full access (vcds_session action='full_access') you need not ask.",
    "approval_denied": "The user said no. Do not try again unless they ask for it.",
    "approval_invalidated": "Vehicle, module, parameters or preconditions changed after the plan was made. Prepare it again and show the user the new plan.",
    "session_busy": "Another client holds the VCDS session. Wait, or ask the user which client should own it.",
    "not_actionable": "The control is hidden or disabled on the current screen.",
    "not_found": "No control matched. Inspect the screen to see what is available.",
    "unsupported": "This operation is not supported for this control or screen.",
    "scan_running": "VCDS is running an Auto-Scan this call did not start (one left by a stopped bridge, or started by the user). Wait 1-2 minutes, then call again; vcds_session(action='stop') aborts it instead.",
    "daemon_lost": "The bridge's background process stopped mid-call (closed, crashed or killed); VCDS may still be doing what was asked, an Auto-Scan for example. vcds_session(action='start') takes over that VCDS and refuses to break into a running Auto-Scan. The outcome is unknown: read before you change.",
    "helper_failed": "The Win32 helper stopped. The session will restart it on the next call; inspect before acting.",
    "adapter_busy": "The HEX-V2 stayed busy talking to VCDS-Cloud (Ross-Tech's online service) for 20 s; the bridge already retried. Wait a minute, then call again. If 'VCDS Interface Config' is open on the screen, ask the user to close it.",
    "vcds_busy": "VCDS is busy talking to the car and its window does not answer. Wait a few seconds, then inspect again.",
    "vcds_unresponsive": "VCDS has not answered for minutes. If a scan or read is still running in it, wait. Otherwise it is hung: vcds_session(action='stop') closes it (nothing is committed), then start.",
    "timeout": "VCDS did not reach the expected screen in time. Inspect the screen to see where it stopped.",
    "rejected": "VCDS or the control module rejected the change. Read the dialog text before trying anything else.",
    "access_denied": "VCDS runs as Administrator and the bridge cannot touch it. Ask the user to close the VCDS window (see user_action), then call vcds_session(action='start') again. Do not run the agent as Administrator to get around it.",
    "vcds_exited": "VCDS is no longer running (closed by the user, crashed or killed). Call vcds_session(action='start'); it opens VCDS again or attaches to one the user opened. Anything that was in progress has an unknown outcome: read before you change.",
    "internal_error":"Unexpected error inside vcds-bridge. Inspect the current screen before retrying.",
    "bad_request": "Check the arguments.",
    "identity_unknown": "Nothing on screen names the car or the module. Run an Auto-Scan (it shows the VIN), then prepare the plan again and show it to the user.",
    "battery_low": "Tell the user the battery is too low for a write. Connect a charger that is actually charging (or start the engine), run vcds_port_test to read the battery again, then retry.",
    "battery_unknown": "Run vcds_port_test (it reads the battery; it leaves the open module, so redo any Security Access), then prepare the plan again.",
    "original_unknown": "VCDS did not show the value the module has now, so the change could not be undone. Read the channel or coding yourself (vcds_module) and tell the user before trying again.",
    "unsettled_change": "Read the module (vcds_module), tell the user what it holds now, then vcds_change(action='resolve', plan_id=...) and prepare again.",
    "journal_failed": "The bridge could not save its record of this change (full disk, or a folder it cannot write), so nothing was sent to the car. Tell the user; free space or fix the folder, then try again.",
    "read_only": "This session is read-only: nothing that can change the car is sent. Only the user can lift it, by a yes in the desktop dialog that vcds_session(action='ask') opens.",
    "window_hidden": "VCDS still runs, but another program hid its window from the user's screen. Ask the user which tool hides windows and to close it; vcds_session(action='show') opens VCDS on screen again.",
    "window_minimized": "The user minimised VCDS. Everything except the picture still works (vcds_inspect gives the screen's text). If they want a screenshot, ask them to restore the VCDS window; do not do it for them.",
    "helper_missing": "vcdshelper.exe, the bridge's own small program, is gone; antivirus often moves it to quarantine. Show the user user_action. Nothing was started.",
    "job_running": "An earlier call has not been handed over yet (job). Collect it with vcds_status(job=...) first; it may hold a change's outcome. vcds_session(action='stop') drops it; if that hangs, the user runs vcds-bridge daemon stop --force.",
    "daemon_failed":"The bridge's background process stopped while starting. log_tail says why; fix that (often a VCDS_BRIDGE_* variable or config.json) and try again. If it is not clear, show the user log_tail.",
}


class BridgeError(Exception):
    def __init__(self, code: str, message: str = "", **details):
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.details = details

    def to_dict(self) -> dict:
        d = {"ok": False, "error": self.code, "message": self.message,
             "next_step": NEXT_STEPS.get(self.code, "")}
        d.update(self.details)
        return d


def daemon_lost() -> BridgeError:
    """The connection to the daemon broke during a call (live 2026-12-08: the daemon was killed mid Auto-Scan)."""
    return BridgeError("daemon_lost", "lost connection to the bridge daemon mid-call; the outcome is unknown, "
                                      "check status before repeating")
