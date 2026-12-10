# Windows 11, live in the car

Two nights, 6 and 7 December 2026. Windows 11 Pro (Norwegian display language), the bridge installed with `uv tool install --editable .`, a HEX-V2 on USB and the 2012 Passat B7 2.0 TDI on a battery charger. VCDS 26.3.0 first, then 26.9.0.

The short version: on 26.9.0 every read function, Auto-Scan, Clear Codes and an adaptation write with read-back ran against the car. On 26.3.0 nothing past the port test reached an ECU. Eleven bridge bugs that only Windows or this car could show were found and fixed; each has a regression test in `proving-ground/test_windows_live_findings.py`.

## What ran, and how long it took (26.9.0)

![The run, as timed](img/63-win-car-sweep.png)

The picture shows the times the CLI measured, not a raw transcript. Raw replies stay in the run folders on the PC, because they carry the VIN.

| Function | Time | Result |
| --- | --- | --- |
| `start` (VCDS opens as a normal window; the bridge opens no console window) | 1.5 s | main screen ready |
| `port-test` | 1.5 s | HEX-V2 CB 0.4713.4 / FW 0.258, CAN/K1/K2 OK, VBat 11.43–11.66 V |
| `module open 01` | 9.7 s | UDS, 03L 906 018 PA |
| `module faults 01` / `02` / `17` / `19` | 0.9 / 4.8 / 4.2 / 5.4 s | 19 holds 00469 with its freeze frame |
| `module read 01`: Advanced ID, Readiness, adaptation list | 4.8 / 0.6 / 0.5 s | 49 lines; MIL off; 9 UDS channels |
| `module read 01 --function supported_codes` | 0.4 s | `unsupported`: VCDS greys the button on this ECU |
| `measure channels / select / snapshot / log 5 s` on 01 | 0.5 / 0.8 / 0.3 / 6.1 s | 687 channels; 15 samples in the CSV |
| `measure blocks 01` | 9.9 s | `unsupported` (UDS ECU; use Adv. Meas. Values) |
| `autoscan --gateway-only` | 4.5 s | 24 modules, 4 with a malfunction |
| `autoscan --chassis "36 - VW Passat B7"` | 90 s | 19 modules, 7 faults, saved export equals the screen |
| `clear-codes 09 --user-confirmed` | 14.7 s | 1 fault before, 0 after |
| `change` adaptation 09 channel 31, 3 → 4 → 3 | 10.6 s each | read back 4, then 3 |
| OBD-II, SRI Reset, Applications screens | 1.6–1.7 s each | every button classed; commits stay gated |

![Port test on 26.9.0](img/60-win-port-test.png) ![Engine 01 open over UDS](img/61-win-engine-01-uds-open.png)

## Why the car did not answer at first

On 26.3.0, opening engine 01 or Generic OBD-II ended after 100–124 s in _Too Many Communications Errors to Continue!_ In the first hour on 26.9.0, engine 01 sat on `CAN init... UDS` for over four minutes, now and then reaching _Retrieving Slaves_ before falling back. The port test passed the whole time.

It was not the bridge. With the bridge doing nothing but two clicks and one look every 30 seconds, VCDS still spent over 250 s on `CAN init`.

It began to work after all of these, in this order, and we cannot say which one did it:

1. VCDS 26.9.0 was installed, and its port setting was saved once (Options → Test → Save). Before that Save, `VCDS.CFG` said `LastCB=4671`, an older interface firmware than the HEX-V2 actually runs (CB 0.4713.4), and VCDS 26.9.0 said _Firmware update recommended_. After the Save it said `LastCB=4713`, and the notice stopped. The Interface Config tool (V2.307) offered no update, so the HEX-V2 firmware was already current.
2. The HEX-V2 was unplugged from both the PC and the car.
3. The ignition was switched fully off and on again.

When the port test passes but no module answers, check these, roughly in order:

- **Battery voltage.** VBat fell from 11.88 V to 11.43 V during the session; the charger was connected but not charging. Below about 12 V, control modules can answer slowly or not at all.
- **Interface firmware against the VCDS version.** If VCDS shows _Firmware update recommended_, or `LastCB` in `VCDS.CFG` does not match the CB the port test shows, run Options → Test → Save once in the current VCDS. An older VCDS (26.3.0 here) paired with firmware that a newer VCDS installed is a possible mismatch.
- **A stuck interface or bus.** Unplug the HEX-V2, switch the ignition fully off, wait, and start again.

![First start after the update](img/62-win-first-start-after-update.png)

## Bugs found on Windows, and what changed

| What happened | Fix |
| --- | --- |
| The full-access dialog never appeared. Antigravity ran the bridge on a separate desktop. | It is now topmost and system-modal, with a 180 s timeout that counts as no (`MessageBoxTimeoutW`). |
| _Session Unreliable_ has one OK with id 2 (IDCANCEL). Its text says "Continue", so it was gated as a write and the agent had to ask to close an error. | An OK with IDCANCEL alone on a box is a way out, not a commit. The error is `no_communication`. |
| `back` gave up while VCDS was busy talking to the car. | It waits for VCDS to answer. |
| `stop` killed VCDS in the middle of a conversation with the HEX-V2. | It closes VCDS the way a user does (WM_CLOSE on the main screen, 0.8 s) and only then falls back to terminating it. |
| The CLI crashed on `→` and Polish letters in a cp1252 pipe. | JSON on a pipe escapes non-ASCII unless the pipe is UTF-8. |
| The port test clicked away VCDS's own _Firmware update recommended_ box as if it were the result, then left a Port Test window open. | Only the port test's own text counts; other boxes are noted, never clicked; every Port Test window is closed. |
| After an update VCDS greys out Select, Auto-Scan, SRI, OBD-II and Applications until the port is saved. The bridge failed at once with `not_actionable`. | Flows wait up to 8 s for a greyed button, then say what is wrong and how to fix it (Test, then Save). |
| On a UDS ECU a greyed _Meas. Blocks_ looked ready, because the button id from the KWP layout belongs to another button there. | The label wins over the id. |
| On a Norwegian Windows, _Erase DTCs_ offers "Ja"/"Nei". The OS draws those buttons, not VCDS, so clear-codes stopped as `modal_blocked`. | Plain message boxes get English labels from their fixed ids (6 = Yes, 7 = No); the shown text is kept in `shown_text`. |
| `autoscan --chassis` with an unknown name listed the first 60 of 312 chassis, alphabetically. The Passat was not among them. | It returns the closest 15 by shared words and codes. |
| After _Save_, classic Adaptation blanks every field, so `after_values` proved nothing. | The bridge reads the channel again on the same screen and returns `read_back` and `read_back_matches`. |

![Erase DTCs on a Norwegian Windows](img/64-win-erase-dtcs-ja-nei.png)

## A VCDS the user already opened

`start` attaches to a VCDS that is already running, as before. The exception is a VCDS running as Administrator. The VCDS installer's last page starts VCDS with the installer's Administrator rights, and Windows then stops the bridge from reading, clicking or even closing that window (`Stop-Process` got _Access denied_). The bridge now says so with `access_denied`, the pid and a `user_action` for the agent to pass on: close the VCDS window, then let the agent start VCDS again. Running the agent as Administrator would also work, but it gives the agent more power over the PC than it needs, so the bridge does not suggest it.

## When things go wrong around the bridge

A third pass, on 7 December, broke things on purpose to see whether an agent gets a straight answer. Everything below ran on the same PC with VCDS 26.9.0.

| What was done | What the bridge said before | What it says now |
| --- | --- | --- |
| The bridge's background process was killed while VCDS stayed open | – | `status` says the daemon is gone (0.4 s); `start` attaches to the open VCDS in 1.1 s |
| The Win32 helper was killed | – | the next `inspect` restarts it and answers (0.5 s) |
| VCDS was killed (or closed by the user) | `inspect` answered `ok` with no screens, which tells an agent nothing | `vcds_exited`, with the advice to call `start` and to read before changing anything |
| VCDS was opened by hand, then `start` | attached, but `vcds_version` was null and `started` was true | attached in 0.6 s, `vcds_version` 26.9.0, `started` false |
| An MCP agent over stdio and the CLI at the same time | – | the MCP run passed 8 of 8 calls; the CLI got `session_busy` while the agent held the session and went through once the agent exited |
| The HEX-V2 was unplugged | `adapter not found` | the same, plus `usb_seen_by_windows: false` and the likely cause (cable, port or the adapter), found in 16 ms without a subprocess |
| VBat at 11.4–11.9 V | numbers only | `battery: low` or `very_low` with a plain note, in the port test and in Auto-Scan |

![Stop, VCDS closed, VCDS reopened, HEX-V2 unplugged](img/65-win-recovery.png)

Two bugs came out of the test suite itself:

- **Background processes piled up.** 13 test daemons (26 processes) were still running. A Windows virtual-env `python.exe` is a launcher that starts the real Python as a child, so terminating the launcher left the daemon alive. And `daemon stop` was refused with `session_busy` whenever a client that the test still held open owned the session. Now an idle daemon with no VCDS session and no client exits after 30 minutes, `daemon stop --force` ends a session whoever holds it, and the tests stop their daemons that way. `--force` only kills by process id while the daemon's lock is still held, so a stale id that Windows has given to another program is never touched.
- **VCDS was only looked for on C:.** The bridge now reads the installer's Uninstall entry in the registry (`DisplayIcon` points at `VCDS.exe`) and takes the newest version, then falls back to the usual folders on the system drive.

## Out of sight, or shown without getting in the way

A fourth pass, on 7 December, with the HEX-V2 plugged in and no car, checked that the bridge leaves the rest of the PC alone. Notepad was the window in front for every step. A script polled the window in front, the mouse position and any VCDS window above Notepad.

What was wrong before: clicks were already fine (window messages only, no mouse moves), but starting VCDS put the VCDS window in front and took the keyboard. VCDS ignores the "show without activating" flags Windows passes at launch.

What changed: by default VCDS now starts on a separate Windows desktop. The helper joins that desktop, so it reads, clicks and screenshots VCDS there as before. With `visible=true` VCDS starts on the user's desktop, and the bridge hands the keyboard straight back to the window that had it and puts VCDS behind it.

| Step (hidden unless noted) | Time | Notepad still in front | Mouse moved | VCDS window above Notepad |
| --- | --- | --- | --- | --- |
| `start` | 1.9–2.3 s | yes | no | none (no window on the user's desktop) |
| `port-test` (HEX-V2 found) | 2.8–3.4 s | yes | no | none |
| clicks, `inspect`, `screenshot` | – | yes | no | none; the screenshot is the right image |
| `back` from Applications | 0.4 s | yes | no | none |
| daemon killed, then `start` | – | yes | no | none; it took over the hidden VCDS |
| `start --visible` (switch from hidden) | 1.8 s | yes, `focus_returned` true | no | none; VCDS sits behind |
| `stop` | 0.4 s | yes | no | no VCDS left |

Clicking inside the shown VCDS while the agent worked came back as `user_activity` on the next action, with a request to pause after three times in a row, and was gone again after 4 s without input. The input was sent by a script, not a hand.

No-car MCP run in hidden mode: start 1.6 s; `module open 01` gave `no_communication` in 1.5 s; the gateway Auto-Scan gave `no_communication` in 3.5 s; `clear_codes` gave `approval_required`; `check_update` worked. `act close` on Applications is refused, as it should be, because that window's only way out could be a commit; the refusal now points the agent to `back`, which MCP agents can now call too (`vcds_session(action="back")`).

There is no network port. MCP runs over stdio, and the CLI and MCP reach the background process over a named pipe. When a test program held the pipe name and never answered, the CLI used to hang; it now gives up after 5 s, and a new background process moves to another name and writes it down for its clients.

Opening VCDS by hand during a hidden session first showed nothing at all. VCDS runs one copy at a time: the second copy found the hidden one, exited after 0.47 s with code 0, and left no window and no message. The bridge now polls the process list four times a second (0.1 ms each, no subprocess) and catches that short-lived copy:

| Case | What happened |
| --- | --- |
| Bridge idle (no command for 20 s, no lease), VCDS on the main screen | VCDS on the user's screen 1.6 s after the click, in front; `stop` left it open for the user |
| Agent busy (a command a moment ago) | VCDS stayed hidden; a silent notice said _VCDS is busy with your AI agent_; the agent's next reply carried `user_opened_vcds` with a note to tell the user and offer `visible=true` |

The first run of the busy case went wrong: the CLI lets go of its lease when each command exits, so between two commands the bridge looked idle and handed VCDS over mid-task. Any command in the last 20 seconds now counts as busy. The notice is a Windows toast sent through the built-in Windows PowerShell, so it is labelled _Windows PowerShell_.

Not covered on this PC: the same focus checks under Wine on Linux, and the Wine audio change, which only Fedora can confirm. The helper in this commit was built with MinGW 8.1, whose headers lack UI Automation; `uia` replies `uia_unavailable` until it is rebuilt with a newer MinGW.

## A user who has never used a PC

A fifth pass, on 8 December, did what a confused user might: typos in settings, files deleted or edited by hand, windows dragged about, and other programs poking at the bridge. HEX-V2 plugged in, no car.

| What was done | Before | Now |
| --- | --- | --- |
| `VCDS_BRIDGE_PACE=abc` | the background process died; 20.7 s wait, then a wrong "helper" error | default used; start in 3.0 s |
| `config.json` with a syntax error | same as above | moved to `config.broken.json`, defaults used, said in `config_warnings`; 3.0 s |
| `config.json` saved with a BOM (Notepad) | same as above | read as normal |
| A number where a path belongs, `"yes please"` for `visible` | `internal_error` | skipped, with a warning each |
| `runs_dir` on a drive that does not exist | the background process died | runs saved in the default folder, with a warning |
| `vcds_exe` pointing at `notepad.exe` | Notepad started, 62 s wait, then `timeout` | the installed VCDS is used instead, with a warning |
| `VCDS_BRIDGE_VCDS_EXE` pointing at nothing | `VCDS.EXE not found` | the installed VCDS is used, with a warning |
| The key file deleted while VCDS ran | the next command started a second background process that failed; `stop` went nowhere and VCDS was left running | the background process writes the key back within 2 s; the command went through in 0.7 s |
| The key file overwritten with `hello`, the pid file deleted | – | both written back |
| A program connected to the pipe and stayed silent | every other client waited, then got `daemon_failed` after 11.7 s | other clients answered in 0.66 s |
| Ten CLI commands at once | – | all answered, 2 s in total |
| VCDS minimised (shown mode) | `inspect`, port test and `back` worked; the screenshot was a 199×34 picture of the title bar | the same, but the screenshot says `window_minimized` and asks the agent not to restore it for the user |
| VCDS dragged off screen and shrunk | – | everything worked, screenshot included |
| Options left open by the user, then the agent opens a module | – | the bridge went back to the main screen by itself |
| VCDS closed with its X mid-session | – | `vcds_exited`, then `start` in 1.8 s |
| `vcds-bridge make-coffee`, `read --ref x` | argparse usage text, not JSON | JSON with `bad_request` and the usage; `--ref` and `--address` accepted |

`daemon.log` had grown to 1.08 MB over a few days; it is now moved to `daemon.log.1` once it passes 1 MB.

Each CLI call also got faster. Importing Python's `multiprocessing.connection` took about 300 ms of each call. The client now uses a small module of its own (`wire.py`) that frames messages the same way, and both ends use the same key check. `status` went from about 540 to 490 ms, `inspect` from about 650 to 480 ms.

One `module open` timed out once right after a minimise and restore; it did not happen again in three tries.

## Small local models, and files that vanish

A sixth pass, the same day, called the MCP server the way a small, slow local model does, and took away files the bridge needs. Real VCDS 26.9.0 out of sight, HEX-V2 plugged in, no car.

| What was done | Before | Now |
| --- | --- | --- |
| `action: "Start"`, `"Faults"`, `"BACK"`, `"Advanced ID"` | refused: a pydantic error ending in a web link | taken as `start`, `faults`, `back`, `advanced_id` |
| `address: 17` (a number) | refused | taken as `"17"` |
| `channels: "rpm"`, `selector: "Options"`, `snapshot_id: "latest"` | refused | taken as `["rpm"]`, `{"text": "Options"}` and no snapshot |
| `address: "Engine"`, `ref: "w1.c999"` | `bad_request`, "Check the arguments." | the same error, now saying where a real address or ref comes from |
| `user_confirmed: "maybe"` | refused | still refused; nothing reaches VCDS. `"false"` stays false |
| Any answer | indented JSON: `inspect` 2983 characters, Auto-Scan 3284 | one compact line: 1623 and 2289 (14–46 % less), Norwegian letters kept as they are |
| The runs folder deleted mid-session | port test and screenshot: `io could not write bitmap` | the folder is made again; both worked |
| `vcdshelper.exe` moved away, as antivirus quarantine does | `internal_error FileNotFoundError` | `helper_missing`, with what to tell the user; VCDS is not opened |
| Started with almost no environment, from `C:\Windows\System32`, or from a user folder named `Øyvind Ærø Ås` | – | all worked |

The tool list the model reads is unchanged, byte for byte, so the leniency costs no tokens. The lease now runs on the monotonic clock: if Windows set the clock an hour back, another agent was locked out for that hour.

## Clicks: fast, and right about where they land

A seventh pass timed clicks on real VCDS 26.9.0 out of sight (HEX-V2 plugged in, no car), through the background process as an agent sees them.

Clicking **Select** was reported as landing on the main screen, twice out of two. A trace every 10 ms showed why: VCDS greys out the main window 254 ms after the click and shows the module list 122 ms later. The bridge stopped waiting at the first change that held still for one check, which was the grey moment in between. It now waits until the windows changed, held still, and one of them can be used again. While every VCDS window is greyed out, it waits for the next one for up to 2 s.

| Step | Before | Now |
| --- | --- | --- |
| Click Options | 128 ms, right | 136–178 ms, right |
| Click Select | 387–416 ms, **wrong screen** | 470–496 ms (VCDS itself takes ~420 ms), right |
| Options, then back, 25 times in a row | – | 187 ms per round (median), right every time, no window left behind |
| A screen that opens while the bridge waits for it | seen at the next full look, up to 0.5 s later | seen within 40 ms |
| VCDS closes during a click | – | the wait ends at once; `vcds_exited` |

Between full looks at the screen, the bridge checks only the list of VCDS's top-level windows (2.3 ms; it sends VCDS no messages). A full look at the module list costs VCDS 32 ms, so those still back off to 0.5 s. A click that opens nothing still waits 0.4 s, because VCDS can take 250 ms before it reacts at all.

Other things tried the same day:
- A second agent clicking: `session_busy` in 1 ms.
- VCDS killed 0.8 s into a port test: `vcds_exited` after 1.1 s, and `start` brought it back in 0.6 s.
- The agent pressing Exit: `vcds_exited`, then `start` brought it back.
- A made-up ref for a screenshot or read: the helper refuses any window that is not the bound VCDS. The simulator did not, so it now does the same, and the tests can see it.
- A ref too large for a window handle, or a 5000-digit channel number: a plain `bad_request` instead of a Python error.

## Results a person can read, and a monkey

An eighth pass changed how results come back, and then tried a new way to break the bridge.

**Results.** Before, a scan came back as JSON with every module, and the agent had to make sense of it. Now a scan, a fault read, a port test and a readiness read also carry an `overview`, written for a person: the verdict first ("9 modules, 2 faults in 1 module, 1 not reachable, 98765 km"), a table of the faulty modules, and each fault as VCDS wrote it, with how often and when it was seen. Status bits such as `[00101111]` stay out of it. The HTML page in `report_file` holds the rest: every module, freeze frames and identification. Everything VCDS wrote is escaped, so a module description cannot put script on the page. If the disk is full, the page is skipped and the read still comes back.

The agent is told to answer from the overview, mention the page once, and then ask once whether the user wants to see it in VCDS. `show 53` reopens VCDS on the user's screen at module 53's faults (0.9 s on real VCDS, no car); `hide` puts it back out of sight (1.0 s). A VCDS the user opened is never closed to do this.

**A monkey.** Earlier passes tried one odd thing at a time. This one is a seeded random run on the simulator: a user who has never used a PC clicks any button, closes windows, types nonsense, closes VCDS and freezes it, while an agent sends random and often absurd calls, sometimes with a careless `user_confirmed`. After each step, every answer must be valid JSON with a known error code (never `internal_error`), nothing may be written unless that call said yes, and at the end the agent must get back to the main screen. Waits run on a virtual clock, so 400 runs of 80 steps take minutes. The first runs found two faults, both in the simulator, not the bridge: an emoji typed into a field could not be saved to a cp1252 log file, and a busy countdown hung on a window the user then closed. After those, 400 runs passed with 11 892 calls that worked and no broken promise. 40 of them run in the test suite.

**Frozen, and doubled, on real VCDS** (26.9.0 out of sight, HEX-V2 plugged in, no car):

| What was done | Before | Now |
| --- | --- | --- |
| VCDS suspended, then `status` and `inspect` | 1.5 s each, screen `busy` | the same |
| VCDS suspended, click Options by its text | `not_found`, "no control matches Options" | `vcds_busy`: the button is there, VCDS does not answer |
| VCDS suspended for good, then `back` | 151 s, then a bare `timeout` | 151 s (VCDS may be talking to the car), then `vcds_unresponsive`, which says that `stop` closes it |
| VCDS suspended, then killed | – | `start` brought it back in 1.2 s |
| A second bridge install starts while the first drives VCDS out of sight | attached to a VCDS it could not see, and said the user had opened it | `session_busy` in 4.9 s; the first bridge carried on |
| The runs folder is a file, or cannot be written | `internal_error` on every `start` | files go to the temp folder; `start` says so in `runs_notice` |

Two bridges on one VCDS the user can see is still possible: both see the same windows. It is rare, and the second one's clicks show up to the first as user activity.

## The second session in the car (8 December)

Everything from the six commits since the first car session, run against the Passat B7 on the charger: ignition on, engine running for phases 2–3, then off. The car stood still, so driving is still to come. The full Norwegian plan and running notes are in [`testplan-bil-2026-12.md`](testplan-bil-2026-12.md).

| What | Result |
| --- | --- |
| Full Auto-Scan | 89.4 s, 24 modules, 6 faults, `export_matches_screen` true; a later one 91.8 s |
| Fault codes 01, 03, 09, 17, 19, 37, 42 | all read; overview and report filed in the car book |
| Readiness (UDS), Advanced ID | after a fix (F1 below): readiness 3/5, Advanced ID 49 lines |
| Gateway Installation List | 4.7 s, 24 modules, 3 malfunctions; not filed as a full scan |
| Live data, engine running | select 0.9 s, snapshot 0.3–0.4 s; 265 of 266 snapshots over 15 min (median 59 ms); logs of 30 s (65 samples) and 2 × 2 min (364, 361) |
| Adaptation 09 ch 31: 3 → 4 → 3 | `verified` in 4.8 s; the journal has the intent before and the result after; replaying a used plan: `approval_invalidated` |
| Coding 53, same value written | "Coding accepted", `verified` |
| Output test 17 (segment test) | ran, stopped, back on the main screen; 90 s run with VCDS shown: 111 s in all |
| `show 19` / `hide` | VCDS on screen at 19's faults, and away again |

**Found and fixed, each with a regression test:**

| # | In the car | Now |
| --- | --- | --- |
| F1 | The UDS Readiness dialog has Save / Set Readiness / Go Back. Its button ids (1–3) made the bridge read it as a message box with OK/Cancel/Abort, and it could not get out | a real message box is known by its label ids 65535/20; other dialogs keep their own button names |
| F2 | With a car, VCDS takes ~1.5 s to read the gateway before the module list opens; a raw `act click Select` said "main" | a click on the main screen waits up to 4 s for the window it opens |
| F3 | `measure log` ignored `--channel`, and a log of no channels came back `ok` with 0 samples | the channels are picked first; an empty log is `incomplete_data` |
| F4 | After a restart the car was unknown until an Auto-Scan, so its files went to *Car not identified yet* | the VIN is read from the module list's title; files saved before it was known move into the car's folder in the same session |
| F5 | (the owner's wish) two cars of the same model must be told apart | folder `VW Passat 2012 - <VIN>`; the VIN shows in the car book's pages, masked for the agent |
| F6 | Clicking a notification did nothing | it opens the report, or the car's folder |
| F7 | VCDS was busy for 1.5 s after a channel pick; the bridge said live data was not open and opened the module again (25 s). This was also why live data seemed to close by itself while driving | live data waits up to 10 s while VCDS is busy |
| F8 | A stopped output test came back `unverified` with a misleading note | stopped is `verified` |
| F9 | The first Select on a VCDS just started on the user's screen was lost; a change waited 35 s and failed | after 10 s with no module list, Select is clicked once more (seen again live: the retry saved the next run) |
| F10 | An Auto-Scan running in VCDS without the bridge (its daemon killed, or started by the user) was cut short at 53 s: the bridge pressed Done, Go Back on a module's fault list and then Close | `scan_running`: nothing is touched until it ends. Live: 19 calls refused during a scan, which ran its full 90 s |
| F11 | `measure log --seconds -5` opened module 01 and live data before refusing the length | checked before VCDS is touched |
| F12 | A daemon killed mid-call was reported as "the Win32 helper stopped" | `daemon_lost`, which says VCDS may still be at work |
| F13 | When the car went quiet, the gateway list's "Function not supported by the gateway." came back as `unsupported` | `no_vehicle`, with a note |
| F14 | Same quiet car: every module took 61 s and said only "No Response from Controller!", as if that one module were missing | when the module list itself took 20 s or more, the answer carries `bus_quiet: true` and says to let the car sleep and wake it |
| F15 | `status` still called the car connected after VCDS had closed | `unknown` once VCDS is gone |
| F16 | The test suite's dummy `VCDS.EXE` in a temp folder was taken for the user opening VCDS (nine times today) | the watcher matches the configured VCDS path, not just the file name |
| F17 | `act click` on "Auto-Scan" was ambiguous: the button sits in a frame of the same name | a frame never wins over a control of the same name |
| F18 | The per-call helper count came out negative (down to −3670) when `start`, `show` or `hide` replaced the session | a new session counts from zero |

**Disturbances, done on purpose:**

- VCDS closed with X: `vcds_exited` in 0.2 s, with the right next step.
- VCDS suspended during a read: `vcds_unresponsive` after 151 s; 4 s after it was resumed, the next read worked.
- Daemon killed during an Auto-Scan: the client got an error at once, VCDS went on scanning alone, and `start` took that VCDS over (then F10).
- 40 `status` calls at once: all 40 answered in 3.2 s.
- Two clients at once: the second got `session_busy`; nothing ran twice.
- Nonsense arguments (address `ZZ` and `999`, −5 s, broken JSON, unknown plan): all `bad_request` (then F11).
- Car folder moved into `Kunder\` and renamed: found again, the new name kept.
- Broken `config.json`: moved aside to `config.broken.json`, defaults used, a warning in `start`.

**The car went quiet.** About 15:36, after several hours with the ignition on and the battery at 12.0 V on a maintainer, no module answered any more: the module list took 33 s, every module said "No Response from Controller!", and the gateway list said "Function not supported by the gateway.". The port test still read ignition on and 12.05 V, and neither an ignition cycle, a VCDS restart nor a short unplug brought the bus back. The tests that need the car awake (VCDS minimised, the HEX-V2 pulled during reads and writes, ignition off mid-scan, an agent over MCP) moved to the next session's list in the plan.

## Versions

`start` reports `vcds_version` and the version the bridge was tested on. `check-update` now also reads Ross-Tech's download page and reports the newest VCDS release (`vcds_latest_release`, `vcds_update_available`) next to the newest bridge release. It only reports: installing VCDS needs Administrator rights and the user's acceptance of Ross-Tech's license, so the user does that step. On 7 December 2026 the newest release was 26.9.0 (installer 87,639,664 bytes, signed by Ross-Tech, LLC); a 26.11.0.1 beta existed and was not used.
