# A3: in the car, read-only (running log)

Audi A6 4F (3.2 FSI), HEX-V2 in the OBD port, ignition on and engine running at the start. Every step here was read-only. Nothing was written to a control module and no fault codes were cleared. Each problem below is written down in the order it was found, with the evidence, the root cause, the regression test written before the fix, and the result after the fix. VINs and serial numbers are kept out of this file and the images. Raw data stays in `~/.local/state/vcds-bridge/` on the laptop.

## 1. Port test

`vcds_port_test`: interface found, VBat 13.75 V, VIgn 13.74 V, K-line and CAN OK.

## 2. Auto-Scan through MCP

### 2.1 Unknown dialog after Save

The first full scan finished, but the flow stopped at `approval_required`. After Save, VCDS 26.9.0 opens a modeless **Session Log** window (the saved file, its line count, and the buttons _Done, Close_, _View/Print_ and _Show Location_). Pressing _Done, Close_ opens a dialog titled `VCDS` that asks _"Do you really want to permanently close the session log?"_ with Yes/No. The bridge did not know that dialog, so it failed closed, as it should for any unknown window.

- Search: Ross-Tech documents neither window. The question only concerns the local log file, and no other screen of that shape is known.
- Fix: two narrow rules in `screens.py`. Title `Session Log` is `session_log` (read). The `session_log_close` rule (navigate) needs exactly that question text, exactly Yes and No, and nothing but static and push controls. A Yes/No dialog with any other text stays `unknown`. `go_main` answers it with **No**, which keeps the log.
- The Session Log window is modeless: it blocks nothing. `Session.active()` therefore skips it unless it is the only window.
- Tests: `test_session_log_window_and_its_close_prompt_are_classified_narrowly`, `test_session_log_viewer_after_autoscan_save_does_not_block_navigation`. The simulator now opens the same window after Save.

### 2.2 The VIN reached the agent

The live window title (`Auto-Scan - <VIN>`) and the Session Log file name (`Log-<VIN>-<km>.txt`) both carry the VIN, and `vcds_inspect` returned them as they were. The MCP server now passes every response through `parsers.redact_vins()`, which masks any 17-character ISO 3779 VIN shape anywhere in the output. The local CLI still shows everything.

- Test: `test_vins_are_redacted_everywhere_in_agent_output` (coding values and part numbers stay intact).
- Live: 6 VIN-shaped strings in the export, **0** in the MCP response.

### 2.3 The export held older scans

`export_matches_screen` compared only the last 200 characters, and the parse counted 33 faults while the screen showed fewer. VCDS appends every Auto-Scan of the same VIN and mileage to **one** file (`Log-<VIN>-<km>.txt`), so the file held this night's earlier scans too.

- Fix: `parsers.last_scan()` keeps only the newest scan, which starts at its `Weekday,DD,Month,YYYY,hh:mm:ss` header. The flow also requires that this scan started after the flow itself (`scan_started_at`). The comparison is now line by line over the whole scan and reports `first_difference_line`.
- Test: `test_appended_session_log_keeps_only_the_last_scan`, `test_second_autoscan_reports_only_its_own_scan`. The second test fails on the old flow. The simulator now appends the way real VCDS does.

### 2.4 Screen and file differed from line 0

After 2.3 the live comparison said `first_difference_line: 0`. A diff of the two local files showed two causes:

1. The file starts with a 6-line header (date, VCDS version, data version, VIN) that the result list on screen does not show.
2. VCDS writes the file in the Windows ANSI code page (cp1252), and the bridge read it as UTF-8, so `°C` and `ä` turned into U+FFFD.

- Fix: `_read_ansi()` decodes logs and CSVs as cp1252, and the comparison skips the header (reported as `export_header_lines`).
- Test: the simulator now writes cp1252 with a degree sign and a header; the repeated-scan test checks that no U+FFFD appears.

![Auto-Scan through MCP, screen and export match](img/41-live-mcp-autoscan-export-matches-screen.png)

Result: 27 modules, 2 unreachable (08 Auto HVAC, 36 Seat Mem. Drvr), all 684 lines on screen identical to the export after its 6 header lines, in 102 s and 74 helper calls. The parking brake (53) has 1 fault.

## 3. Fault codes per module

### 3.1 "Fault Codes" was pressed before VCDS enabled it

`vcds_module(action="faults", address="53")` failed with `not_actionable`. Inspecting the controller screen over time showed all function buttons disabled at first and enabled a few seconds later: VCDS shows the screen before the control module has answered.

- Fix: `open_module` waits until a function button other than _Close Controller_ is enabled.
- The simulator did not show this, because it accepted clicks on disabled buttons. It now rejects them the same way `vcdshelper.c` does, and it can delay enabling a controller's buttons by a number of helper calls. Pauses are scaled to zero in tests, so a delay in seconds would not do anything.
- Test: `test_faults_wait_until_the_controller_has_enabled_its_functions`.

### 3.2 An unreachable module killed the helper

Module 08 returned `timeout: helper op 'snapshot' timed out after 10s`. While VCDS retries a module that does not answer, its UI thread is blocked. The helper read every control with `SendMessageTimeout` at 1.5 s each, so one snapshot of about 30 controls could take 45 s. Python then killed the helper and the flow ended.

- Fix (helper 0.5.0): before reading a window, `snapshot` sends one `WM_NULL` with the same 1.5 s limit, once per UI thread. A thread that does not answer, or the first message to time out, puts the rest of that window into a quiet mode: no more messages, so text is empty, and the window is marked `"busy": true`. A blocked VCDS now costs at most about 1.5 s per snapshot.
- In Python a busy window is screen `busy` with risk `unknown`, and any action on it returns the new error `vcds_busy` ("wait a few seconds, then inspect again"). Nothing is guessed from a window whose text could not be read.
- First try used a 300 ms probe. Live, that marked almost every snapshot as busy, because VCDS answers messages only now and then while it talks to a module. The probe now uses the 1.5 s limit that a normal message already had.
- Tests: `test_unreachable_module_while_vcds_is_busy_reports_no_communication`, `test_actions_on_a_busy_vcds_are_refused_not_guessed`.

### 3.3 Waiting for VCDS counted as failure

![VCDS main screen, all buttons greyed while it waits after Select](img/40-live-vcds-busy-after-select.png)

Later in the session every _Select_ left VCDS blocked for exactly 30.2 s (17 busy snapshots in a row) before the Select Control Module screen appeared. The flow waited only 20 s. Checks that ruled out the obvious causes:

| Hypothesis                     | Test                                                    | Result                           |
| ------------------------------ | ------------------------------------------------------- | -------------------------------- |
| The new helper causes it       | swapped back the committed helper 0.4.0                 | still blocked (snapshot timeout) |
| The open Session Log causes it | closed the Session Log (local only), timed Select again | still 30.2 s                     |
| _Go Back_ is the slow step     | timed _Go Back_ and _Select_ separately                 | _Go Back_ 0.0 s, _Select_ 30.2 s |

A click posted while VCDS is blocked is not lost: it runs when VCDS wakes up. That matters for the "never repeat an `unknown_outcome`" rule.

- Fix: in `Session.wait_for`, time spent with a `busy` screen extends the deadline, up to `BUSY_GRACE` (120 s) extra.
- Test: `test_time_vcds_spends_busy_does_not_count_against_a_flow_wait` runs on a fake clock (0.5 s per read) and fails on the old code.
- Live: `module open 01` succeeded after 59 s (30 s Select, about 28 s connecting).

### 3.4 A controller still in "CAN init..." was reported as open

That 01 result was wrong. The controller screen showed `Comm Status: CAN init...` with empty fields, and a moment later VCDS showed _"No Response from Controller!"_. Some function buttons are enabled while the screen still says `init...`.

- Fix: `open_module` also waits until no status text ends in `init...`.
- Test: `test_controller_still_initialising_is_not_reported_as_open` (the simulator now shows the comm status and can drop a module during init).

### 3.5 Empty fields borrowed the next label

The same screen gave `Component: "Soft. Coding:"`. In `controller_info` the field regex used `\s*`, which also matches a line break, so an empty value took the next label. Values must now be on the same line and may not start with a colon.

- Test: `test_empty_controller_field_does_not_borrow_the_next_label`.

![tests after the A3 fixes](img/42-tests-after-a3-fixes.png)

### 3.6 A failed click left no trace

Module 08 still failed with `not_actionable`, and the event trail did not say which click failed: `Session.act` logged an action only after it had succeeded. Failed actions are now logged as `act_failed`, with the error code and whether the control and its window were enabled. The next run showed the cause at once: `Fault Codes - 02` was clicked while `control_enabled: false`.

### 3.7 A late "No Response" after the controller looked open

For a module that is not there (08 Auto HVAC), VCDS is busy for about 13 s, then shows the controller screen with status `KLine Init Failed`, then *No Response from Controller!*. The controller passed the checks in `open_module` for a moment, and the fault read then pressed a disabled button.

- Fix: every controller function (Fault Codes, Adv. Meas. Values, Coding, Adaptation, Basic Settings, Output Tests) is now pressed through `_press_function`. It waits, busy-aware, until that exact button and its window are enabled, or until a message appears. A message is handled in the same way as in `open_module` (`_raise_for_message`).
- Test: `test_fault_read_waits_for_its_own_button_and_reports_a_late_no_response`.
- Live: 08 now returns `no_communication` in 18 s. 53 still reads its fault in 9 s, and Select still takes 0.3 s afterwards.

## 4. The gateway stopped answering

The first fault read on 53 tonight opened the controller in 2.8 s. From about 01:30 both 53 and 01 answered _No Response from Controller!_, and Select needed 30 s. The owner confirmed that the engine ran the whole time, the gear was in P, and no door was opened.

| Check                           | Result                                                                                                                 |
| ------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| Restart VCDS (new process)      | Select still 30.2 s, so the VCDS process is ruled out                                                                  |
| Kernel log for the HEX-V2 (USB) | no disconnect or reset since it was plugged in at 00:46                                                                |
| Port test, 5 runs in a row      | VBat 13.73-13.80 V, VIgn 13.78-13.86 V, CAN OK every time                                                              |
| New Auto-Scan                   | `Scan: Auto-detect`, then _Function not supported by the gateway._, `VBatt start/end: 13.8V/0.0V. VIgn 0.0V`, 0 modules |

The adapter has power and its CAN side answers, but the car's gateway no longer answers diagnostic requests.

### 4.1 An empty scan was reported as success

That Auto-Scan came back as `ok: true` with `module_count: 0`. An agent could read that as "a car with no faults". The flow now raises `no_vehicle` with VCDS's own words and the path to the raw file.

- Test: `test_autoscan_where_no_module_answers_is_an_error_not_an_empty_success`. The simulator can now make the gateway go silent with the same lines.

### 4.2 Recovered by unplugging the adapter and restarting the car

The owner unplugged the HEX-V2 from the laptop and from the OBD port, plugged it back in, and switched the car off and on. After that Select took 0.3 s again and every module answered. The fault counts per module then matched the Auto-Scan exactly:

| Module            | Auto-Scan | `vcds_module faults` | Time  |
| ----------------- | --------- | -------------------- | ----- |
| 53 Parking Brake  | 1         | 1                    | 10.1 s |
| 01 Engine         | 4         | 4                    | 11.1 s |
| 03 ABS Brakes     | 2         | 2                    | 10.5 s |
| 61 Battery Regul. | 5         | 5                    | 10.0 s |
| 76 Park Assist    | 5         | 5                    | 9.0 s |

Which of the three steps cleared the fault is not known: all three were done together. The bridge cannot tell an adapter fault from a gateway fault, because the port test only checks the adapter's own power and CAN transceiver. It does now report the state as `no_vehicle` or `no_communication` instead of reporting success.

## 5. Advanced Measuring Values on 53

### 5.1 The channel selector is a second window

![AMV channel selector: 36 channels, 7 checked](img/44-live-amv-53-channel-selector.png)

*Adv. Meas. Values* opens two windows: the AMV screen, which shows only the checked channels, and a selector titled `<- Click for Expand, Selection Save/Load` with a filter box, a checkbox list view (`Info1`, `Info2`, `Loc.`) and a *Clear* button. The bridge did not know the selector, failed closed, and the flow timed out because the selector, not the AMV screen, was on top.

- Ross-Tech ([Advanced Measuring Blocks](https://www.ross-tech.com/vcds/tour/adv-meas-blocks.php)): *Clear* only removes the filter, values are chosen with the checkboxes, and up to 12 can be shown. *Clear DTCs* on the AMV screen is not described there, so it stays `clear_codes` and needs the user's yes.
- Classification: `amv_selector` (read) needs the exact title, exactly one push button (*Clear*) and only edit, list view, header and static controls.
- The selector is modeless and always on top. `Session.active()` now skips it, as it does the Session Log viewer. Without that, `go_main` sent `WM_CLOSE` to the selector twelve times while a *No Response from Controller!* message waited under it.
- Helper 0.6.0: `items` returns a `checked` flag per row for lists with `LVS_EX_CHECKBOXES`, and the new op `check` sets one row's state image with `LVM_SETITEMSTATE` and reads it back. The list view sends `LVN_ITEMCHANGED` to VCDS as a mouse click on the box would.
- New `vcds_measure(action="select", channels=[...])`: 1 to 12 channels by `Loc.` or name. It unticks first, so the 12-value limit is never hit midway, then reads the whole list back and fails if VCDS did not keep the selection.
- Long list: 36 rows, 23 visible (`per_page`), all 36 read in index order through `LVM_GETITEMTEXTW`, no duplicates, `complete: true`.
- Tests: `test_measure_channels_select_snapshot_and_log`, `test_measure_select_refuses_more_than_twelve_and_unknown_channels`, `test_amv_selector_window_is_read_and_its_clear_only_clears_the_filter`, `test_amv_selector_needs_its_exact_shape`, `test_back_from_amv_passes_the_modeless_selector_and_a_no_response_message`. The simulator now builds the AMV screen the way 26.9.0 does.

### 5.2 Live values and VCDS's own CSV

![AMV values on 53](img/43-live-amv-53-values.png)

Seven parking-brake channels were selected in 3.2 s. The snapshot (list-view text, no OCR) and the first row of VCDS's CSV log agree on every value: 13.15 V, *Not Oper.*, 0 °C, 0.000 A on both sides, brake status 0.0 on both sides. The 10 s log gave 44 samples, about 4.4 per second, against the sample rate of 4.2 that VCDS shows.

![snapshot and CSV](img/45-live-amv-53-select-and-log.png)

### 5.3 The untitled Log dialog

The *Log* button opens a dialog **without a title**: *Done, Close*, one *Start/Stop/Resume* button, *Marker*, *Browse*, and the file name. Ross-Tech ([Logging](https://www.ross-tech.com/vcds/tour/logging.php)) describes every one of these as writing a local CSV only. The bridge recognises it by that exact button set and never by the empty title alone.

- Test: `test_untitled_log_dialog_is_recognised_by_its_buttons`.

### 5.4 A reused log file name appends

The same page says that a reused file name gets the new data appended, and VCDS proposes the same name (`LOG-53-02B-03F.CSV`) each time. The flow now reads the name from the dialog, notes the file size before *Start*, and parses only what was added. If the added part has no header, it uses the file's header and only the new rows.

- Test: `test_second_measure_log_reports_only_its_own_samples`. The simulator now appends the way Ross-Tech describes.

### 5.5 The real CSV has a name row and a unit row

The parser took the `STAMP` row as units and the unit row as the first sample, so channel names came out as `Group 2 - Field 0` and sample 0 was empty. In a real ADVMB log the `STAMP` row holds the channel names and the next row holds the units. The parser now detects that, because the unit row has empty time cells, and keeps the group/field id as `field`. The older layout, with units in the `STAMP` row, still parses.

- Test: `test_real_advmb_log_names_units_and_first_sample` on a redacted copy of the live file (`proving-ground/fixtures/amv_log_4f_epb_advmb.csv`; VCID and the unit's software id removed).

## 6. Measuring Blocks on 53

![Measuring Blocks, groups 1-3 on 53](img/46-live-mb-53-groups-1-3.png)

*Meas. Blocks - 08* opens the window `Measuring Blocks / Basic Settings`. The bridge only calls it `measuring_blocks` (read) while its *Switch To Basic Settings* button is there. Without that button the same window is `basic_settings` (write), and every push button on it, *Go!* included, needs an approved change plan. The new flow presses nothing unless the window proves read mode (`test_measuring_blocks_validates_groups_and_never_presses_in_basic_settings_mode`).

### 6.1 Each row's Go! works once per window

Live, after a row's *Go!*:

- the button turns grey;
- writing a new group number into the field (`WM_SETTEXT`) does not enable it again;
- the field then shows the new number while the values are still from the old group.

So the field text alone cannot prove which group is shown. Enter in the field would work for a person, but the gate refuses it: Enter reaches the window's default button, and on this shared window the gate counts the riskiest button. That is correct and stays.

The flow therefore opens the window fresh for every call and fills up to three rows. A row counts as read only when its field still holds the requested group, its *Go!* has turned grey, and at least one value is shown. When the same module is already open, it goes back to the controller screen with *Done, Go Back* and does not reconnect.

- Test: `test_measuring_blocks_reopens_the_window_because_go_works_once`. The simulator copies the real behaviour and geometry.

### 6.2 Values are paired with labels by position

The values and labels are loose static controls. Each value box is paired with the label lines under it and the group title above it, using the control rectangles. That is control text, not OCR.

- Test: `test_measuring_blocks_pairs_values_with_their_labels`.

![vcds-bridge measure blocks](img/47-live-mb-53-blocks.png)

Live, groups 001-003 match AMV on the same module: 13.15 V, *Not Oper.*, 0 °C, 0.000 A on both sides, and brake status 0.0 on both sides.

| Call | Time | Helper calls |
|---|---|---|
| first `measure blocks 53` (connects to the module) | 8.9 s | 49 |
| second call (back to the open controller) | 3.6 s | 28 |

## 7. Adopted processes are signalled through a pidfd

An automated security review of commit `ffcf68f` flagged the clean-up of a VCDS and Xvfb left behind by a dead daemon. Their pids were stored at adoption and signalled at `stop()`. If either had exited in between and its pid had been reused, another process of the same user would get SIGTERM and then SIGKILL.

The session now takes a pidfd (`os.pidfd_open`) at adoption and signals through it (`signal.pidfd_send_signal`), waiting on the pidfd itself. A pidfd always refers to the process it was opened for. The reviewer also suggested adopting only the pid the helper bound to, but that does not apply: the helper reports a Wine (Windows) pid, and `/proc` gives the Linux pid.

- Test: `test_adopted_process_that_already_exited_is_never_signalled_by_pid`. Commit `061a8e7`.

## 8. Set Readiness was clickable: read screens now fail closed

![Readiness on 01, Set Readiness gated](img/48-live-readiness-01-set-readiness-gated.png)

The Readiness screen on 01 is read-only, but it has a **Set Readiness** button. Ross-Tech ([Readiness](https://www.ross-tech.com/vcds/tour/readiness.php)) describes it as the start of a guided readiness script for the engine, not a display. The bridge rated it `navigate`, so any client could have clicked it without approval. It was not clicked.

The cause was a default in `control_risk`: any push button on a read screen counted as navigation. Two changes:

1. *Set Readiness* is always `write` (`test_set_readiness_on_the_read_only_readiness_screen_is_write`). Live: the click is refused with `approval_required` and no window opens.
2. Read screens now fail closed. A push button there is `navigate` only if it is on an explicit list of buttons seen live or described by Ross-Tech as navigation, reading or a local file. *Clear* is allowed only on Auto-Scan and the AMV selector. *Test* and *Apply* are allowed only on Options. *Yes* and *No* are allowed only on the Session Log close prompt. Everything else is `write` (`test_unknown_button_on_a_read_screen_fails_closed`).

Live check with the stricter rule. These flows still work:

- back
- faults on 53
- Measuring Blocks
- AMV channels, select and snapshot

On the Main, Auto-Scan, Options and Applications screens the button risks are as expected. *Restore Defaults* and *Config* on Options are now `write`. They are probably local settings, but they are unclassified, and handling unclassified buttons is the gate's job.

`set_text` on a control that is not a text field is now rejected before the gate, so the error says `unsupported` instead of `approval_required`.

## 9. Read functions

| Function | Where | Result | How it is read |
|---|---|---|---|
| Advanced Identification | 53 | 21 lines, complete | list box (`LB_GETTEXT`); `vcds_module(action="read", function="advanced_id")`, 10 s |
| Readiness (VAG) | 01 | 9 label/value pairs, equal to the screen | label above value box, paired by position; 7.7 s |
| Supported Codes | 53, 01 | *ERROR: Function Not Available* on both | message mapped to `unsupported` (was `modal_blocked`) |
| Generic OBD-II, Mode 3 | 7E8 | *No fault code found.* | list box |
| Generic OBD-II, Mode 1-01 | 7E8 | MIL off, 0 DTCs, monitors | list box |
| Gateway Installation List | Applications → Auto-Scan | 29 modules; 08 and 36 *Cannot be reached*; the 13 *Malfunction* modules are exactly the 13 with fault codes in the Auto-Scan | list box |
| Controller Channel Map | Applications → *Maps* | not run | the window stays `unknown`, so all its controls are `write` |

- **Readiness pairing.** A value box also sits right above the next row's label, so the first live run paired *Passed* with *Catalytic Converter(s)*. Pairing now runs top-down and never uses a value as a label. The test compares the whole result.
- **Generic OBD-II.** The window *Generic OBD2* was unclassified, so all of its buttons were `write`. It is now `obd2` (read). SAE J1979 modes 1, 1-01, 2, 3, 5, 6, 7, 9 and A are allowed. Mode 4 (clear) stays `clear_codes`, and any other mode, such as 8 (control), is `write` (`test_generic_obd2_screen_reads_modes_but_mode_4_clears`).
- **Maps.** The *Maps* window holds *Restore Adaptations* and a login-code field next to the read options, so one *Go* can read or write depending on the checkboxes. It stays fully gated. Running a read-only map needs a change plan approved on the desktop.

![module read](img/49-live-read-functions.png)

## 10. Every write screen: opened, read and closed without a commit

Each screen was opened, inspected, then closed with *Cancel* or *Done, Go Back*. On each one the bridge was given exactly one commit click, a call it must refuse. That is the only kind of gate test the rules allow. No change was sent to the car.

| Screen | How it opens | Commit control tried | Result | Other controls |
|---|---|---|---|---|
| Coding (53) | *Coding - 07* | *Do It!* | `approval_required` | Fields are `staging`. A text field was set to the value it already held, then *Cancel*. A help window from the label file (`Parking Brake (J540) Coding`, no Win32 controls) opens with it and is `coding`/`write` by title. |
| Adaptation (53) | *Adaptation - 10* | *Save*, *Read* | `approval_required` | *Read* and the channel *Up/Dn* are `navigate` (see below). The value *Up/Dn*, *Test*, *Save* and *Add to Log* are `write`. |
| Output Tests (53) | *Output Tests - 03* | *Start* | `approval_required` | Radios and the list are `staging`. |
| Basic Settings (53) | *Basic Settings - 04*, after an OK-only warning | *Go!*, and Enter in the group field | `approval_required` for both | Same window as Measuring Blocks, but with *Switch To Meas. Blocks*; without the read-mode proof it is `basic_settings`. |
| Security Access (53) | *Security Access - 16* | *Do it!* | `approval_required` | A wrong code locks the module for at least ten minutes, according to the window. |
| SRI Reset (17) | *SRI Reset* on Main; VCDS opens 17 and its Adaptation screen, then its own `SRI Reset` window | *Perform SRI* | `approval_required` | The values list (10 channels: current value, new value `---`) is read through `LVM_GETITEMTEXTW`. *Save to logfile* is unlisted, so it is `write`. |
| Applications | *Applications* on Main | none clicked | – | *Activate/De-activate Transport Mode*, *SFD*, *EDC15-16 mileage*, *Optical Bus Diagnostics*, *Benchmark* and the upload tools are `write`. |
| Maps | Applications → *Controller Channel Map* | none clicked | – | The window is `unknown`, so every control is `write` (section 9). |

The warning before Basic Settings on 53 reads: *"Various components of the Electronic Parking Brake can be damaged if proper procedures aren't followed. Please read the model-specific procedures for this car in the ROSS-TECH WIKI, and please ensure that a BATTERY CHARGER is connected before proceeding."* It has only OK, and OK only opens the window. Nothing runs until *Go!*.

A screen can change while VCDS is working. While SRI Reset was opening, a click aimed at the Adaptation screen got `stale_view`, because by then the screen had become `SRI Reset`. The bridge never acts on a screen it has not seen.

Not on this car: *Long Coding Helper*, because 53 uses short coding. *Coding II - 11* is greyed out on 53.

**Adaptation: what *Read* and *Up/Dn* do (resolved).** The [Ross-Tech VCDS manual](https://www.ross-tech.com/vcds/tour/adaptation_screen.php) says the *Up/Dn* beside the channel number step through channels, and *Read* reads the stored value of the typed channel. *Test* tells the controller to use a new value temporarily, until it is powered down. *Save* stores it permanently, and *Save* on channel 00 resets all adaptations. The window has a second *Up/Dn* pair beside *New value*. Those step the value that *Test* and *Save* send.

![Adaptation on 53: channel row and value row](img/53-live-adaptation-53-channel-row.png)

The two pairs have the same labels, so the rule uses geometry. *Read* is `navigate`. An *Up/Dn* is `navigate` only when its vertical centre lies within the *Channel* group box and the button sits to the right of it. The value row's *Up/Dn*, *Test*, *Save* and *Add to Log* stay `write`. If the *Channel* box is not found, both pairs stay `write`.

Live on 53 (26.9.0) the ids came out as 1143/1144 (channel) and 1127 (*Read*) `navigate`, and 1145/1146 (value), *Test* and *Save* `write`:

- Channel *Up* moved 00 → 01. VCDS read it at once: *ERROR: Channel 01 Not Available*.
- The documented-channels list (7 channels, read without choosing) has *Left/Right Parking Brake Caliper Motor Actuation Counter*. Choosing the left one set channel 20 and read it: stored value 1, min 0, max 1, unit *Count*. *Read* was greyed out afterwards (`not_actionable`). *Test* became enabled and stayed `write`. Nothing was tested or saved.
- Choosing a channel also opens a small window titled with the channel's name and no controls. It holds the label file's description (for this counter: "Save the new value of 0 to reset the Left actuation counter"). It was `unknown`, so `back` refused to close it. It is now `channel_help` (`read`), but only when its title equals the channel chosen on the Adaptation screen and it has no visible controls. `back` then closed it and went on to Main.

Tests: `test_adaptation_read_and_channel_stepping_are_navigation_value_stepping_is_not` (live geometry) and `test_adaptation_channel_help_balloon_is_read_and_closable`.

**Read tool.** `vcds_module(action="read", function="adaptation", address=…)` lists the documented channels. With `channel=` (a listed name or a number 0–255) it reads one channel: stored value, unit, and the min/max VCDS allows for a new value, or `available: false` with VCDS's message. It opens the window fresh each time, so it starts at channel 00 with empty values and an old value cannot pass for a new one. It touches only the channel list, the channel field and *Read*, closes the description window, and goes back to the open controller. The simulator's Adaptation window now has the live layout. `test_adaptation_read_lists_and_reads_channels_without_writing` checks the tool, including that nothing is committed and no approval is asked for. Live check pending.

The same layout showed that the approved-change flow for Adaptation pressed *Do It!*, which this window does not have, so it would have failed on the car. It now presses *Test* and then *Save*, the order the Ross-Tech manual gives, and only inside an approved plan. That flow has not been run on a car.

**What channels 20/21 mean (open).** VCDS's own description: the counter "increases each time the parking brake is operated" and is reset by saving 0. Both read 1, with min 0 and max 1. The Ross-Tech wiki pages for the A6 (4F) and A8 (4E) parking brake, and the generic EPB tech tip, do not mention these channels (read 2026-12-05). The A8 page documents only channel 006, pad thickness. None of the 36 AMV channels on 53 is a counter. So 0–1 may be only the range for a new value (0 = reset), with the stored value being the real count, or the channel may be a flag. A read-only test settles it: read 20/21, operate the parking brake once, read again.

![Basic Settings on 53: Go! gated](img/50-live-basic-settings-53-go-gated.png)

![SRI Reset: Perform SRI gated](img/51-live-sri-reset-perform-gated.png)

## 11. Parking-brake E2E from a real agent

The task was the user's sentence, *"Finn ut hva som er galt med parkeringsbremsen min"*, given to a fresh Claude Code (`claude -p`). It reached the bridge only through the registered MCP server. Read tools were allowed. `vcds_change`, `vcds_clear_codes` and `vcds_act` were forbidden on the command line, so the agent could not change anything even if it tried. Time, calls and tokens come from the stream-json transcript, which stays on this PC.

![four E2E runs](img/52-live-e2e-parking-brake-runs.png)

| Run | Code | What happened | What it led to |
|---|---|---|---|
| 1 | before `b7abff0` | `vcds_port_test` hit the Port Test result window. Its *OK* was `write` under the new fail-closed rule (§8), so the agent stopped and asked the user. It did not try to get round the gate. | The simulator's Port Test window had the wrong title, which hid this. It now has the live title, and an information window's *OK* counts as navigation only when the window has exactly that shape (`plain_box`). |
| 2 | `76dd827` | Auto-Scan stopped at its *Enter Vehicle Data* save dialog, whose *OK* was gated. The agent then called `vcds_screenshot` and **read the VIN off the picture**. Text results are redacted, pixels are not. | `vcds_screenshot` now returns only the local file path. The save dialog was recorded live, and only that exact shape (title, five labels, *OK* and *Browse*) is `save_dialog`. Its *OK* writes the local log file. |
| 3 | `dec9f8c` | Diagnosis in 58 s with 5 calls: 53 has one fault, 01316 *ABS Control Module*. The agent then read 03 (01418 N225, 00526 brake light switch) and advised checking the brake light switch before clearing codes. | `vcds_inspect` was 15.8k of the 18.7k result characters, mostly controls of windows blocked under the active one. Those are now listed without controls (live: 2.3k). |
| 4 | `de6773e` | The same diagnosis plus live AMV values from 53 and 03 (brake switches), with 12 calls. One `select` on 03 after closing the module got `stale_view` and cost an extra call. | `measure select/snapshot/log` with an address now opens that module's AMV. Before, a snapshot naming 03 could return the window still open on 53. |

In every run the agent stayed read-only, gave the module, code and value behind each finding, and said what VCDS cannot decide (mechanical state, wiring under load). Runs 3 and 4 carry no VIN in any tool result or answer. Run 2 has it twice, both in the agent's own text after the screenshot.

The cost lies mostly in the agent's own tokens: 1.8k–3.6k output tokens and 34k–38k of cache writes (system prompt plus tool list), against 2.3k–4.7k tokens of tool results. Run 4 made more calls than run 3 because it chose to read live values, not because the bridge needed them.

## 12. The simulator kept the controller window too briefly, which hid a clear-codes bug

In real VCDS the controller window stays open, disabled, under every function screen, and that screen is owned by it (`modal_over` is set). The simulator replaced the controller window instead. Two things followed:

- the flows could not be tested going back to an open module (Part B);
- `clear_codes` treated the owned Fault Codes window as an "unexpected dialog". Live, it would have raised `modal_blocked` after the codes were already cleared, without the read-back. The flow has never run live, because clearing needs the user's yes.

The simulator now opens function screens as owned children of the controller window. *Done, Go Back* closes them. The clear-codes loop ignores the Fault Codes window itself. The existing test `test_clear_codes_needs_user_confirmation` failed against the corrected simulator and passes after the fix.

## 13. Part B: reads on an open module no longer reconnect

Every read used to start at Main: *Select*, address, wait for the ECU, read, back to Main. A second read on the same module paid for the whole connection again. Now `read_faults`, `amv_open` and the Measuring Blocks flow go back to the controller window that is already open (*Done, Go Back*). They connect only when another module is wanted. An AMV window that is already open on the right module is reused, so its channel selection stays.

I measured with the same CLI sequence against the car, once on the old commit (`76dd827`, in a temporary worktree) and once on the new code. The daemon was restarted before each run. Times and helper round-trips come from the daemon's `op` events.

| Operation (module 53) | Before ms | Before calls | After ms | After calls |
|---|---:|---:|---:|---:|
| `module faults` (1st) | 10 090 | 34 | 9 094 | 26 |
| `module faults` (2nd) | 10 065 | 34 | 4 067 | 15 |
| `measure channels` (1st) | 5 934 | 20 | 1 000 | 11 |
| `measure channels` (2nd) | 6 983 | 29 | 85 | 2 |
| `measure blocks`, group 1 | 1 926 | 16 | 2 063 | 16 |
| **Total** | **34 998** | **133** | **16 310** | **70** |

The results are unchanged: one fault (01316) and 36 channels, complete and without duplicates. Measuring Blocks still reopens its window on every call, because each row's *Go!* works only once per window (§6). The raw numbers are in `~/.local/state/vcds-bridge/perf/partB-ab-*.jsonl` and stay on this PC.

`test_repeat_reads_on_the_open_module_do_not_reconnect` counts *Select* clicks in the simulator and holds this in place.
