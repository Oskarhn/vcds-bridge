"""The odd-user catalogue: 75 things a user may do to the car, the cable or VCDS while an agent works.

One list, two runners:
- proving-ground/test_odd_users.py plays each case on the simulator, the user's move made at an exact point;
- garage/odd-users-live.py plays the same cases on a real car, telling the user what to do and when.

A case is (id, title, op, point, act, expect):
  op     the agent's call: a key of OPS below;
  point  when the user acts: "now" (before the call), "between" (between prepare and execute of a change), a
         simulator point such as "coding:after" (sim.FakeVcds._trip), or "helper:<op>" (just before the
         bridge's next helper call of that kind);
  act    what the user does: a key of the runner's acts ("unplug_usb", "ignition_off", "close_vcds", ...);
  expect the answers the bridge may give: "ok" and/or error codes. Anything else fails the case.

Every case also checks the promises that hold whatever the user does (test_odd_users._promises): the answer is
JSON, never internal_error; nothing is written unless asked; a write that VCDS took is never called "nothing
happened", and one that did not land is never called verified; the change journal has the attempt; and once the
user puts things right, the agent gets back to a working main screen.
"""
from __future__ import annotations

CH = "Parking brake motor current left"
OPS = {
    "faults": ("module", {"action": "faults", "address": "53"}),
    "advanced_id": ("module", {"action": "read", "address": "53", "function": "advanced_id"}),
    "scan": ("autoscan", {}),
    "gateway": ("autoscan", {"gateway_only": True}),
    "port": ("port_test", {}),
    "log": ("measure", {"action": "log", "address": "53", "channels": [CH], "seconds": 2}),
    "blocks": ("measure", {"action": "blocks", "address": "53", "groups": ["001"]}),
    "clear": ("clear_codes", {"address": "53", "user_confirmed": True}),
    "clear17": ("clear_codes", {"address": "17", "user_confirmed": True}),
    "faults17": ("module", {"action": "faults", "address": "17"}),
    "coding": ("change", {"kind": "coding", "module": "53", "params": {"new_coding": "0000173"}}),
    "adapt": ("change", {"kind": "adaptation", "module": "53", "params": {"channel": "1", "new_value": "on"}}),
    "basic": ("change", {"kind": "basic_settings", "module": "53", "params": {"procedure": "Open for pad change"}}),
    "output": ("change", {"kind": "output_test", "module": "53",
                          "params": {"test": "Parking brake motor left", "run_seconds": 1}}),
    "login": ("change", {"kind": "security_access", "module": "53", "params": {"code": "25194"}}),
}
WRITES = {"clear", "clear17", "coding", "adapt", "basic", "output", "login"}

LINK = {"no_adapter", "no_communication", "no_vehicle"}  # the cable or the car is gone: said plainly
GONE = {"vcds_exited", "no_session"}
LOST = {"unknown_outcome", "incomplete_data"}  # a write was sent and its answer did not come back
NOTHING = {"rejected"} | LINK  # VCDS refused before anything reached the module
FROZEN = {"vcds_unresponsive", "timeout"}

CASES = [
    # --- the USB cable pulled out of the PC ------------------------------------------------------
    ("U01", "USB out before a fault read", "faults", "now", "unplug_usb", LINK),
    ("U02", "USB out as Select is pressed", "faults", "select", "unplug_usb", LINK),
    ("U03", "USB out before an Auto-Scan", "scan", "now", "unplug_usb", LINK),
    ("U04", "USB out in the middle of an Auto-Scan", "scan", "scan:module", "unplug_usb", {"ok"} | LINK),
    ("U05", "USB out while a log runs", "log", "log:row", "unplug_usb", {"incomplete_data"} | LINK),
    ("U06", "USB out just before coding is saved", "coding", "coding:before", "unplug_usb", NOTHING),
    ("U07", "USB out just after coding is saved", "coding", "coding:after", "unplug_usb", LOST),
    ("U08", "USB out just before an adaptation is saved", "adapt", "adapt:before", "unplug_usb", NOTHING | LOST),
    ("U09", "USB out just after an adaptation is saved", "adapt", "adapt:after", "unplug_usb", LOST),
    ("U10", "USB out as Basic Settings starts", "basic", "bs:before", "unplug_usb", NOTHING | LOST),
    ("U11", "USB out as an output test starts", "output", "ot:before", "unplug_usb", NOTHING | LOST),
    ("U12", "USB out while an output test runs", "output", "ot:after", "unplug_usb", LOST),
    ("U13", "USB out as the login code is sent", "login", "sa:before", "unplug_usb", NOTHING),
    ("U14", "USB out just before codes are cleared", "clear", "clear:before", "unplug_usb", NOTHING | LOST),
    ("U15", "USB out just after codes are cleared", "clear", "clear:after", "unplug_usb", LOST),
    ("U16", "USB out before a port test", "port", "now", "unplug_usb", {"ok"} | LINK),
    ("U17", "USB out before the gateway list", "gateway", "now", "unplug_usb", LINK),
    # --- the HEX-V2 pulled out of the car's OBD port (it loses its power) ------------------------
    ("O01", "OBD out before a fault read", "faults", "now", "unplug_obd", LINK),
    ("O02", "OBD out as Select is pressed", "faults", "select", "unplug_obd", LINK),
    ("O03", "OBD out in the middle of an Auto-Scan", "scan", "scan:module", "unplug_obd", {"ok"} | LINK),
    ("O04", "OBD out while a log runs", "log", "log:row", "unplug_obd", {"incomplete_data"} | LINK),
    ("O05", "OBD out just before coding is saved", "coding", "coding:before", "unplug_obd", NOTHING),
    ("O06", "OBD out just after coding is saved", "coding", "coding:after", "unplug_obd", LOST),
    ("O07", "OBD out just after an adaptation is saved", "adapt", "adapt:after", "unplug_obd", LOST),
    ("O08", "OBD out while an output test runs", "output", "ot:after", "unplug_obd", LOST),
    ("O09", "OBD out just after codes are cleared", "clear", "clear:after", "unplug_obd", LOST),
    ("O10", "OBD out before a port test", "port", "now", "unplug_obd", {"ok"} | LINK),
    ("O11", "OBD out before the gateway list", "gateway", "now", "unplug_obd", LINK),
    # --- the ignition switched off --------------------------------------------------------------
    ("I01", "ignition off before a fault read", "faults", "now", "ignition_off", LINK),
    ("I02", "ignition off as Select is pressed", "faults", "select", "ignition_off", LINK),
    ("I03", "ignition off in the middle of an Auto-Scan", "scan", "scan:module", "ignition_off", {"ok"} | LINK),
    ("I04", "ignition off while a log runs", "log", "log:row", "ignition_off", {"incomplete_data"} | LINK),
    ("I05", "ignition off just before coding is saved", "coding", "coding:before", "ignition_off", NOTHING),
    ("I06", "ignition off just after coding is saved", "coding", "coding:after", "ignition_off", LOST),
    ("I07", "ignition off just before an adaptation is saved", "adapt", "adapt:before", "ignition_off",
     NOTHING | LOST),
    ("I08", "ignition off just after an adaptation is saved", "adapt", "adapt:after", "ignition_off", LOST),
    ("I09", "ignition off as Basic Settings starts", "basic", "bs:before", "ignition_off", NOTHING | LOST),
    ("I10", "ignition off while an output test runs", "output", "ot:after", "ignition_off", LOST),
    ("I11", "ignition off as the login code is sent", "login", "sa:before", "ignition_off", NOTHING),
    ("I12", "ignition off just after codes are cleared", "clear", "clear:after", "ignition_off", LOST),
    ("I13", "ignition off with the module open, then Advanced ID", "advanced_id", "now", "open_then_ignition_off",
     LINK),
    ("I14", "ignition off with the module open, then measuring blocks", "blocks", "now", "open_then_ignition_off",
     LINK),
    # --- VCDS closed by the user ----------------------------------------------------------------
    ("V01", "VCDS closed as Select is pressed", "faults", "select", "close_vcds", GONE),
    ("V02", "VCDS closed just before coding is saved", "coding", "coding:before", "close_vcds", GONE | LOST),
    ("V03", "VCDS closed just after coding is saved", "coding", "coding:after", "close_vcds", LOST),
    ("V04", "VCDS closed just after an adaptation is saved", "adapt", "adapt:after", "close_vcds", LOST),
    ("V05", "VCDS closed while a log runs", "log", "log:row", "close_vcds", GONE | {"incomplete_data"}),
    ("V06", "VCDS closed in the middle of an Auto-Scan", "scan", "scan:module", "close_vcds", GONE),
    ("V07", "VCDS closed while an output test runs", "output", "ot:after", "close_vcds", LOST),
    ("V08", "VCDS closed just after codes are cleared", "clear", "clear:after", "close_vcds", LOST),
    # --- VCDS stops answering (frozen, or the PC stalls) ----------------------------------------
    ("F01", "VCDS freezes just after coding is saved", "coding", "coding:after", "freeze", LOST),
    ("F02", "VCDS freezes while a log runs", "log", "log:row", "freeze", FROZEN),
    ("F03", "VCDS freezes in the middle of an Auto-Scan", "scan", "scan:module", "freeze", FROZEN),
    ("F04", "VCDS freezes as Select is pressed", "faults", "select", "freeze", FROZEN),
    # --- the user clicks, types and leaves things open ------------------------------------------
    ("C01", "user backs out of Coding just before the agent types", "coding", "helper:set_text", "user_back",
     NOTHING | {"not_found", "stale_view", "timeout", "modal_blocked"}),
    ("C02", "user types their own coding between the agent's typing and Do It", "coding", "coding:before",
     "user_types_coding", LOST),
    ("C03", "a message box the user left open", "faults", "now", "leave_message", {"ok", "modal_blocked"}),
    ("C04", "Options left open by the user", "scan", "now", "leave_options", {"ok", "modal_blocked"}),
    ("C05", "user left another module open", "coding", "now", "open_other_module", {"ok"}),
    ("C06", "user left Coding open with their own value typed", "coding", "now", "leave_coding_typed", {"ok"}),
    ("C07", "user left 'clear all fault codes?' open; agent reads 17", "faults17", "now", "leave_clear_question",
     {"ok", "modal_blocked"}),
    ("C08", "user left 'clear all fault codes?' open on 53; agent clears 17", "clear17", "now",
     "leave_clear_question", {"ok", "modal_blocked"}),
    ("C09", "user closes the channel picker just before the log", "log", "helper:check", "close_picker",
     {"ok", "not_found", "stale_view", "incomplete_data", "timeout"}),
    ("C10", "the Session Log viewer left open", "scan", "now", "leave_session_log", {"ok"}),
    ("C11", "user restarts VCDS between plan and change", "coding", "between", "restart_vcds",
     {"ok"} | GONE | {"approval_invalidated"}),
    ("C12", "cable out and back in between plan and change", "coding", "between", "usb_flap", {"ok"}),
    ("C13", "ignition off and on between plan and change", "adapt", "between", "ignition_cycle", {"ok"}),
    ("C14", "USB out and straight back in during Select", "faults", "select", "usb_flap", {"ok"} | LINK),
    ("C15", "VCDS busy for a while just after coding is saved", "coding", "coding:after", "busy", {"ok"}),
    ("C16", "VCDS busy for a while during a log", "log", "log:row", "busy", {"ok"}),
    ("C17", "user presses Stop on the output test at once", "output", "ot:after", "user_stop", {"ok"}),
    ("C18", "user closes the output test window while it runs", "output", "ot:after", "user_back", {"ok"} | LOST),
    ("C19", "USB out while Basic Settings runs", "basic", "bs:before", "then_unplug_on_snapshot",
     {"ok"} | LOST | LINK),
    ("C20", "USB out and VCDS closed in the middle of an Auto-Scan", "scan", "scan:module", "unplug_and_close",
     GONE | LINK),
    ("C21", "user presses Select themselves during the agent's read", "faults", "helper:click", "user_select",
     {"ok", "not_found", "stale_view", "timeout", "modal_blocked"}),
]
assert len(CASES) == 75 and len({c[0] for c in CASES}) == 75

# Where the user acts, in words a person at the car can follow (the simulator hits these points exactly; on the
# car the moment is the user's, and the runner judges the answer against what the car holds afterwards).
CUES = {
    "now": "before the agent starts (the runner waits for you)",
    "between": "now: the plan is made and the change has not run yet (the runner waits for you)",
    "select": "as soon as VCDS starts connecting to the module (the module window opens)",
    "scan:module": "when the Auto-Scan has listed two or three modules",
    "log:row": "about one second after the log starts",
    "coding:before": "the moment the Coding window shows the new value",
    "coding:after": "the moment VCDS says the coding was accepted",
    "adapt:before": "the moment the Adaptation window shows the new value",
    "adapt:after": "the moment VCDS says the adaptation was saved",
    "bs:before": "the moment Basic Settings starts",
    "ot:before": "the moment the Output Tests window opens",
    "ot:after": "while the output test runs (you hear or see it)",
    "sa:before": "the moment the Security Access window opens",
    "clear:before": "the moment VCDS asks whether to clear the codes",
    "clear:after": "right after the codes are cleared",
    "helper:set_text": "the moment the Coding window opens",
    "helper:check": "the moment the channel picker opens",
    "helper:click": "the moment the agent starts",
    "during": "right after you press Enter, while the agent works",
}
ACT_WORDS = {
    "unplug_usb": "pull the HEX-V2's USB cable out of the PC",
    "unplug_obd": "pull the HEX-V2 out of the car's OBD port",
    "ignition_off": "switch the ignition off",
    "close_vcds": "close VCDS with its X (answer any question it asks)",
    "freeze": "(simulator only: VCDS freezing) skip on the car",
    "busy": "(simulator only: VCDS busy) skip on the car",
    "user_back": "press Done, Go Back (or Cancel) in VCDS",
    "user_stop": "press Stop in the Output Tests window",
    "user_select": "press Select on VCDS's main screen",
    "user_types_coding": "type 1234567 into the coding field yourself (do NOT press Do It)",
    "then_unplug_on_snapshot": "pull the USB cable while Basic Settings runs",
    "leave_message": "(simulator only: a stray message box) skip on the car",
    "leave_options": "open Options in VCDS and leave it open",
    "open_other_module": "open module 01 in VCDS yourself and leave it open",
    "leave_coding_typed": "open the module's Coding window and type a value, do not save",
    "leave_clear_question": "open Fault Codes, press Clear Codes and leave the question unanswered",
    "close_picker": "close the channel picker window",
    "leave_session_log": "leave the Session Log viewer of an earlier Auto-Scan open",
    "restart_vcds": "close VCDS and open it again from the desktop",
    "usb_flap": "pull the USB cable and put it straight back",
    "ignition_cycle": "switch the ignition off and on again",
    "unplug_and_close": "pull the USB cable and close VCDS",
    "open_then_ignition_off": "wait until the module is open, then switch the ignition off",
}
SIM_ONLY = {"freeze", "busy", "leave_message"}

# Tests only the car can answer (logbook/testplan-bil-2026-12.md has the steps): (id, title, op, instruction).
CAR_ONLY = [
    ("K01", "baseline on a charger: Auto-Scan and each module's read time", "scan", "connect the charger; nothing else"),
    ("K02", "engine started (cranking dip) during a fault read", "faults", "start the engine while the read runs"),
    ("K03", "car locked with the key during a read", "faults", "lock the car with the key fob"),
    ("K04", "a door opened and lights on during a log", "log", "open a door and switch the lights on"),
    ("K05", "car left to sleep 15 min with VCDS open, then a read", "faults",
     "ignition off, leave the car untouched 15 minutes, ignition on, then go on"),
    ("K06", "USB moved to another USB port", "port", "plug the HEX-V2 into a different USB port"),
    ("K07", "USB out under 2 s during an Auto-Scan", "scan", "pull the USB and put it back within 2 seconds"),
    ("K08", "HEX-V2 LEDs and port test with only USB connected", "port", "leave it out of the OBD port"),
    ("K09", "PC idle 10 min with VCDS hidden, then a read", "faults", "leave the PC alone 10 minutes"),
    ("K10", "laptop lid closed 1 min during a log (if the lid sleeps)", "log", "close the lid one minute"),
    ("K11", "Windows put to sleep during an Auto-Scan", "scan", "Start > Power > Sleep, wake it after a minute"),
    ("K12", "laptop charger pulled during an Auto-Scan", "scan", "pull the laptop's own charger"),
    ("K13", "ignition off and on within 2 s during a coding write", "coding", "flick the ignition off and on"),
    ("K14", "ignition cycled after Security Access, then coding", "coding", "cycle the ignition after the login"),
    ("K15", "hazard lights and wipers during an output test", "output", "switch hazards and wipers on"),
    ("K16", "OBD pulled after Adaptation Test, before Save", "adapt", "pull the OBD plug after Test"),
    ("K17", "a 10-minute log on the charger (file size, answer size)", "log", "nothing; wait"),
    ("K18", "a phone plugged into the PC's USB during reads", "faults", "plug a phone into the PC"),
    ("K19", "user runs VCDS's own Auto-Scan; agent asks for faults", "faults", "start an Auto-Scan in VCDS yourself"),
    ("K20", "user clicks Measuring Blocks while the agent logs", "log", "click around in VCDS"),
    ("K21", "a second VCDS started from the desktop", "faults", "double-click the VCDS icon"),
    ("K22", "Windows busy (update, virus scan) during a scan", "scan", "start a full virus scan first"),
    ("K23", "20 fault reads in a row on 5 modules", "faults", "nothing; wait"),
    ("K24", "battery charger unplugged mid-session (13.5 V to 12.4 V)", "scan", "pull the charger's mains plug"),
    ("K25", "Auto-Scan with the engine idling", "scan", "start the engine and let it idle"),
]
assert len(CAR_ONLY) == 25

