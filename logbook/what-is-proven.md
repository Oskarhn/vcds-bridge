# Coverage matrix

Scope: **VCDS 26.9.0 (x64), Wine 11.22, Fedora 45, HEX-V2 (CB 0.4713.4, FW 0.258)** on:
- **Audi A6 C6 (4F) 3.2 FSI** (TP2.0/KWP2000)
- **2012 VW Passat B7 (3C/7N0) 2.0 TDI (CFFB)** (mixed UDS + TP2.0, 19 modules)

Native Windows 11 has its own table below. Other versions and cars are not covered.

Status words:

- **live**: the bridge did it against real VCDS and the car (ignition on, engine running, parked). Evidence is named.
- **live, no car**: real VCDS, but no ECU was involved.
- **simulated**: run against `sim.py`. That proves the bridge's logic, not VCDS or a car.
- **fixture**: parser checked against a redacted real file or a hand-written one.
- **not verified**: code exists, but nothing has exercised it.
- **gap**: no working path yet.

No row claims 100 %. Evidence: `logbook/in-the-car.md` (sections §1–§13, cited as *a3 §N*) and `logbook/img/40-52`.

## Read functions

| Function                                   | Status                                                      | Evidence                                                | Limits                                                             |
| ------------------------------------------ | ----------------------------------------------------------- | ------------------------------------------------------- | ------------------------------------------------------------------ |
| Port test (adapter vs. car power)          | live                                                        | a3 §1, §11; `test_port_test_separates_adapter_from_car` | –                                                                  |
| Auto-Scan, saved export equals the screen  | live (27 modules, 33 faults, 102 s)                         | a3 §2, `img/41`                                         | export appended per VIN+km; only this run's scan is used           |
| Fault codes with status and freeze frame   | live (53, 01, 03, 61, 76)                                   | a3 §3; counts equal Auto-Scan                           | waits for enabled functions and finished CAN init                  |
| Unreachable module, VCDS busy, bus down    | live                                                        | a3 §3–§4, `img/40`                                      | `vcds_busy`, `no_communication`, `no_vehicle`                      |
| AMV: channel list longer than the screen   | live (36 rows, 23 visible, complete, no duplicates)         | a3 §5.1, `img/44`                                       | –                                                                  |
| AMV: select 1–12 channels                  | live (7 on 53, 3.2 s)                                       | a3 §5.1                                                 | checkbox state read back                                           |
| AMV: snapshot of values                    | live                                                        | a3 §5.2, `img/43`, `img/45`                             | list-view text, no OCR                                             |
| AMV: CSV log, compared with VCDS's own CSV | live (44 samples in 10 s, first row equals snapshot)        | a3 §5.2–§5.5; fixture `amv_log_4f_epb_advmb.csv`        | appended files are cut at this run's offset                        |
| Measuring Blocks, 1–3 groups               | live (53, groups 1–3 equal AMV)                             | a3 §6, `img/46-47`                                      | presses only with read-mode proof; reopens per call                |
| Advanced Identification                    | live (53, 21 lines)                                         | a3 §9                                                   | –                                                                  |
| Readiness (VAG)                            | live (01, 9 pairs)                                          | a3 §9, `img/48-49`                                      | _Set Readiness_ gated                                              |
| Supported Codes                            | live: _Function Not Available_ on 53 and 01 → `unsupported` | a3 §9                                                   | no module on this car offers it                                    |
| Generic OBD-II, modes 3 and 1-01           | live (7E8)                                                  | a3 §9                                                   | other read modes allowed but not run; via `vcds_act` + `vcds_read` |
| Gateway Installation List                  | live (29 modules, consistent with Auto-Scan)                | a3 §9                                                   | via `vcds_act` + `vcds_read`                                       |
| SRI values (17)                            | live (10 channels read)                                     | a3 §10, `img/51`                                        | –                                                                  |
| Controller Channel Map                     | not run                                                     | a3 §9                                                   | _Maps_ window is fully gated (holds _Restore Adaptations_)         |
| Adaptation values (read only) | live (Passat 01 UDS 9 channels + IDE00263; Passat 09 classic 8 channels + ch 31; Audi 53) | Passat B7 live + a3 §10 | `vcds_module read function=adaptation` supports both UDS and classic 0..255 |
| Long Coding Helper (`LCode.EXE`) | live (Passat 09, 30-byte coding window enumerated & closed) | Passat B7 live (`vcdshelper.c` `is_lcode_pid`) | read/inspect/close proven; bit-edit write flow not run live yet |

## Write screens (gate)

Every screen below was opened, inspected and closed without a commit. One commit click without the user's yes was made on each, and refused. Since step 10 of the build log, the same click goes through once the user says yes or gives full access; that has run on the simulator only.

| Screen                                     | Commit tried    | Result                           | Evidence                                    |
| ------------------------------------------ | --------------- | -------------------------------- | ------------------------------------------- |
| Coding (53), plus label-file help window   | _Do It!_        | `approval_required`              | a3 §10                                      |
| Adaptation (53) | _Save_ | `approval_required` | a3 §10, `img/53` |
| Output Tests (53)                          | _Start_         | `approval_required`              | a3 §10                                      |
| Basic Settings (53), after the EPB warning | _Go!_, Enter    | `approval_required`              | a3 §10, `img/50`                            |
| Security Access (53)                       | _Do it!_        | `approval_required`              | a3 §10                                      |
| SRI Reset (17)                             | _Perform SRI_   | `approval_required`              | a3 §10, `img/51`                            |
| Readiness (01)                             | _Set Readiness_ | `approval_required`              | a3 §8, `img/48`                             |
| Applications, Maps, Options                | none clicked    | classified `write` where unknown | a3 §8–§10                                   |
| Change with the user's yes, end to end     | Adaptation (`09` ch 31 `3→4→3`), Coding (`53` `0022167`), Security Access (`01` `27971`), Output Tests (`17` `IDE00286`) | **live** (Passat B7) + simulated | confirmed `"Are you SURE?"`, `"Coding accepted"`, `"Security access 27971 accepted!"`; read-back verified |
| Full access: one desktop yes, lasts the session | –          | simulated only                   | `test_full_access_takes_one_yes_on_the_desktop_and_lasts_the_session` |
| Clear codes                                | `09-Cent. Elect.` (`1 → 0`) | **live** (Passat B7) + simulated | cleared intermittent 2021 DRL fault `02746`; read before (`1`) and after (`0`) |
| Read-only mode, kept across daemon restarts; a no in either dialog keeps it | – | simulated only (live: on/off on VCDS 26.9.0 without a car) | `test_write_safety.py` |
| Records before writes (journal, original value in the car book, crash marker); no record or no original value, no write | – | simulated only | `test_write_safety.py`, `test_change_flows.py` |
| Battery gate (reading under an hour old, taken by `prepare`; any write press held below 11.5 V) | – | simulated only | `test_write_safety.py`; car plan N21–N22 |
| Unsettled change listed at every start and blocks its module until `resolve` | – | simulated only | `test_write_safety.py`; car plan N23 |
| UDS adaptation fresh read-back (close, reopen, pick again) | – | simulated only, on a UDS window that is **guessed** | car plan N19–N20 |
| Only the asked adaptation channel is read | – | simulated only | car plan N24 |

## Windows 11 (native)

Scope: **Windows 11 Pro 10.0.26200 (Norwegian display language), VCDS 26.9.0 (x64), HEX-V2 CB 0.4713.4 / FW 0.258, 2012 Passat B7 2.0 TDI**. Evidence: [`windows-live.md`](windows-live.md), `img/60-64`, `proving-ground/test_windows_live_findings.py`. On VCDS 26.3.0 only the port test and the screens without a car ran; no ECU answered (see `windows-live.md` for why), so 26.3.0 has no live car row.

| Function | Status | Evidence | Limits |
| --- | --- | --- | --- |
| Start, attach, stop (graceful WM_CLOSE), no console windows | live | `windows-live.md` | an Administrator VCDS cannot be attached or closed: `access_denied` with a `user_action` |
| Port test | live (1.5 s) | `img/60` | the first run after an update must not click VCDS's firmware notice |
| Module open, faults, Advanced ID, Readiness, adaptation list and channel read (01, 02, 17, 19) | live | `img/61`, `img/63` | Supported Codes and Meas. Blocks are greyed on the UDS engine: `unsupported` |
| AMV channels, select, snapshot, CSV log | live (687 channels, 15 samples in 5 s) | `img/63` | – |
| Gateway Installation List | live (4.5 s, 24 modules) | `img/63` | – |
| Auto-Scan, export equals the screen | live (90 s, 19 modules, 7 faults) | `img/63` | an unknown `--chassis` returns the 15 closest names |
| Clear Codes with the user's yes | live (09: 1 → 0, 14.7 s) | `img/64` | OS-translated Yes/No buttons are read by id |
| Adaptation write with read-back | live (09 ch 31: 3 → 4 → 3, `read_back_matches` true) | `img/63` | read-back only for numbered classic channels |
| Full-access dialog (yes, no, 180 s timeout) | live | `windows-live.md` | – |
| OBD-II, SRI Reset, Applications screens classed | live, no commit | `img/63` | – |
| Recovery after the daemon, the helper or VCDS is killed; attach to a VCDS the user opened | live | `windows-live.md` | `vcds_exited` tells the agent to start again |
| MCP over stdio and a second CLI client at once | live (8 of 8 calls) | `windows-live.md` | the second client gets `session_busy` until the first lets go |
| HEX-V2 unplugged: does Windows see it on USB | live (unplugged) | `windows-live.md`; `test_no_adapter_hint_says_whether_windows_sees_the_hex_v2` | plugged-in-but-VCDS-blind case only simulated |
| Battery warning from VBat | fixture + live VBat 11.4–11.9 V | `test_port_test_warns_about_a_low_battery_in_plain_words` | thresholds 12.0 V and 11.5 V |
| VCDS found through the registry | live (C:) + simulated (other drive) | `test_vcds_is_found_through_the_installer_registry_entry_on_any_drive` | – |
| Coding and Output Tests on Windows | live (coding 53 rewritten, `verified`; output test 17 run and stopped) | `windows-live.md` (8 December) | Security Access and Basic Settings not run on Windows; proven live on Linux/Wine |
| VCDS out of sight on its own desktop: the user's window keeps the keyboard, no mouse moves | live (no car) | `windows-live.md`; `test_a_program_on_the_hidden_desktop_runs_without_a_window_on_the_users_screen` | Windows only |
| Shown VCDS opens behind the user's window (`focus_returned`) | live (no car) | `windows-live.md` | not checked under Wine |
| User clicking in VCDS reported as `user_activity` | live, input sent by a script | `windows-live.md`; `test_user_activity_is_only_watched_on_a_visible_windows_vcds` | Windows only |
| Pipe name held by another program: the bridge moves, clients time out instead of hanging | simulated (real processes) | `test_daemon_moves_to_a_new_endpoint_when_another_program_holds_the_name` | – |
| VCDS path given once by the agent is remembered | simulated | `test_agent_can_point_the_bridge_at_vcds_and_it_is_remembered` | – |
| User opens VCDS during a hidden session: shown if idle, notice if busy | live (no car) | `windows-live.md`; `test_user_and_vcds.py` | Windows only; the same single-copy clash under Wine is not handled |
| Silent notice when a long job ends with VCDS hidden | live toast + simulated | `test_a_long_job_with_vcds_hidden_ends_with_a_notice` | Linux uses notify-send, not run |
| Wrong settings, broken `config.json`, deleted key/pid files: the bridge mends them and says so | live + simulated | `windows-live.md`; `test_clumsy_user.py` | – |
| A silent program on the pipe does not hold up other clients | live + simulated (real processes) | `test_a_silent_program_on_the_pipe_does_not_hold_up_other_clients` | Unix socket path not run |
| Light CLI client (`wire.py`) | live (Windows pipe) + WSL Ubuntu (Unix socket against a real `multiprocessing` Listener: key check both ways, 70 kB message, hang-up) | full test suite | the whole daemon not yet run on Linux with it |
| Wine audio drivers off, so the PC's sound is not touched | not verified | `Config.wine_env` | needs a Fedora run with music playing |
| MCP takes small-model mistakes (case, a number for an address, one string for a list) without loosening consent | live (MCP stdio, Windows) + unit tested | `test_small_models.py` | not tried with a real local model |
| Compact JSON answers (14–46 % shorter) | live + unit tested | `test_answers_are_compact_json_and_keep_the_letters` | – |
| Runs folder made again if deleted; quarantined helper named as `helper_missing` | live (Windows) + unit tested | `test_runs_folder_deleted_mid_session_is_made_again`, `test_quarantined_helper_is_named_and_nothing_is_started` | not run under Wine |
| Lease survives a clock change | unit tested | `test_a_clock_change_cannot_lock_other_clients_out` | – |
| A click's result names the screen it opened, not the grey moment before it | live (Select: wrong → right) + virtual clock | `test_a_click_is_settled_on_the_next_screen_not_on_the_grey_moment_before_it` | not timed under Wine |
| A window that opens during a wait is seen within 40 ms | live + virtual clock | `test_a_new_window_is_seen_within_a_poll_not_after_the_backoff` | not timed in the car |
| Screenshots and reads only of the bound VCDS | helper (`owned()`) + simulator | `test_a_ref_that_is_not_vcds_is_neither_captured_nor_read` | – |
| Scans and fault reads come with a plain overview and an HTML report; VCDS's text is escaped | live (Passat B7) + unit tested | `windows-live.md` (8 December), `test_reports.py` | – |
| `show ADDR` / `hide` put VCDS on the user's screen at a module's faults and away again | live (no car) + simulated | `test_show_puts_vcds_on_screen_at_the_faults_and_hide_puts_it_away` | the fault list itself not shown live without a car |
| Random user and agent (monkey): no `internal_error`, no write without a yes, back to main at the end | simulated, 400 seeds × 80 steps (40 in the suite) | `test_monkey.py` | simulator only |
| VCDS suspended: `vcds_busy` for clicks, `vcds_unresponsive` after the busy budget, `stop` still works | live (NtSuspendProcess) + virtual clock | `test_a_selector_on_a_frozen_vcds_says_busy_not_missing`, `test_a_vcds_that_never_answers_is_named_and_stop_still_works` | not under Wine |
| A second bridge install does not attach to a VCDS another drives out of sight | live (two LOCALAPPDATA folders) | `windows-live.md` | Windows only; two bridges on one visible VCDS still both drive it |
| Change outcome: `verified` / `unverified`; an adaptation read back different is an error, as coding was | live (adaptation and coding `verified`) + simulated | `windows-live.md` (8 December), `test_change_flows.py` | a read-back that differs not seen live |
| Daemon pipe carries JSON only; a pickle from a client with the key is refused, never loaded | simulated (real processes) + live CLI | `test_the_daemon_takes_json_only_and_never_unpickles` | – |
| A Unix socket file in use, a plain file or a link at the socket path is never deleted | WSL Ubuntu | `test_a_socket_file_in_use_or_a_plain_file_is_never_deleted` (skipped on Windows) | not on Fedora |
| Shipped `vcdshelper.exe` matches its checksum and its source's version; CI rebuilds the source | unit tested + CI | `test_helper_binary.py`, `.github/workflows/ci.yml` | not a byte-for-byte reproducible build |
| Runs folder that cannot be written: files go to the temp folder | unit tested | `test_a_runs_folder_that_cannot_be_written_moves_the_files_not_the_session` | – |
| Car book: one folder per car named by model, year and VIN, found again after a rename or a move; VIN learned from the module list | live (Passat B7) + simulated | `windows-live.md` (8 December), `test_car_book.py` | – |
| A scan or fault list that was not read in full is never called fault-free | unit tested | `test_reports.py` | – |
| A saved Auto-Scan that differs from the screen is not used | simulated | `test_a_saved_scan_that_differs_from_the_screen_is_not_used` | – |
| Change plan journalled to disk before the commit | simulated | `test_change_flows.py` | – |
| Output test stop is checked; a test that will not stop is left on screen with what to do | live (stopped by the bridge) + simulated | `test_change_flows.py` | the user pressing Stop first not yet live |
| Lost answer after adaptation Test only is `temporary` | simulated | `test_change_flows.py` | – |
| Daemon: at most 32 connections, a silent client dropped after 5 s | unit tested; live: 40 `status` calls at once all answered | `test_a_flood_of_silent_connections_is_dropped_and_clients_get_back_in` | – |
| An Auto-Scan running in VCDS that the bridge did not start is left alone (`scan_running`) | live (19 calls refused, scan ran 90 s) + simulated | `test_an_auto_scan_between_modules_or_on_fault_codes_is_not_backed_out_of` | – |
| A lost first Select is clicked once more | live + simulated | `test_a_lost_select_click_is_clicked_once_more` | – |
| A quiet bus (slow module list, then no answer) is named `bus_quiet` | seen live, simulated | `test_a_silent_module_after_a_slow_module_list_is_called_a_quiet_bus` | waking the car is the user's job |
| HEX-V2 pulled (USB or OBD), ignition off, VCDS closed or frozen, the user clicking: 75 cases at exact points, each checked for honest answers, writes only as asked, and a way back to work | simulated (VCDS's dialogs and scan end line on a lost link are assumed) | `test_odd_users.py`, `odd_user_cases.py` | live: `garage/odd-users-live.py`, plan in `testplan-bil-2026-12.md` (S1–S10 first) |
| 25 cases only a car can answer (cranking, sleep, lid, USB port, charger out) | not verified | `odd_user_cases.CAR_ONLY` | next car session |
| 1000 odd things on the PC while the bridge drives VCDS (62 disturbances: other programs, CPU/memory/disk load, keys and clicks, the clipboard held, VCDS's window hidden, moved, closed, hung or killed, the helper killed, other agents), each checked for an honest answer in time, no write, hidden VCDS never in front, and a way back | live, Windows 11, VCDS 26.9.0, no car and no adapter (2026-12-10: first run 1000 of 1000 passed on the loose judge; after the fixes, 999 of 1000 on a stricter judge that also fails vague answers when VCDS really closed. The one left: Alt+F4 twice during a gateway list, answered `stale_view` while VCDS's main window was still on screen as it closed; the next call says `vcds_exited`. Findings fixed: a plain `start` hid a VCDS the user watched, a hidden window gave `not_found`, a closing VCDS gave `not_found`/`stale_view`/`no_session`, Esc during start waited 60 s, no adapter gave `no_vehicle` on the gateway list) | `garage/pc-chaos.py`, `garage/pc_chaos.py`; fixes in `test_windows_live_findings.py`, `test_user_and_vcds.py` | with a car: K-cases in `testplan-bil-2026-12.md` |
| HEX-V2 busy talking to VCDS-Cloud: the bridge waits and retries up to 20 s, answers `adapter_busy` (never `no_vehicle` with power on), and closes the "VCDS Interface Config" window VCDS opens only when it offers no update; going back answers the busy box OK, so a scan it held goes on | live, HEX-V2 on USB without a car (2026-12-11: pc-chaos 781–1000 all passed after the fixes; P0850 found that an OK-only box over a key-started Auto-Scan held it still, so going back now presses any OK-only box) | `test_a_busy_adapter_is_retried_and_its_interface_config_closed`, `test_interface_config_is_closed_only_when_it_offers_no_update`, `test_the_vcds_cloud_busy_box_is_answered_ok_on_the_way_back` | with a car: N3 in `testplan-bil-2026-12.md` |

## Cross-cutting behaviour

| Behaviour                                                           | Status                     | Evidence                                                         |
| ------------------------------------------------------------------- | -------------------------- | ---------------------------------------------------------------- |
| Unknown button on a read screen is `write` (fail closed)            | live + simulated           | a3 §8; `test_unknown_button_on_a_read_screen_fails_closed`       |
| Read mode of the shared MB/BS window proven only by its toggle      | live                       | a3 §6, §10                                                       |
| Optional VIN redaction in MCP (`VCDS_BRIDGE_REDACT_VIN=1`, **on by default**, toggleable per session via `show_vin`/`hide_vin`) | live + unit tested         | a3 §2; `test_parsers.py`, `test_sim_flows.py`                    |
| Busy VCDS: helper probe, busy-aware waits                           | live                       | a3 §3; helper 0.5.0+                                             |
| Modeless windows (Session Log, AMV selector) never block navigation | live + simulated           | a3 §2, §5.1                                                      |
| Adopted VCDS/Xvfb signalled through pidfd                           | simulated (real processes) | a3 §7; `test_orphans.py`                                         |
| Lease, approvals, stale refs, `unknown_outcome`                     | simulated                  | `test_approvals.py`, `test_gate_attacks.py`, `test_sim_flows.py` |
| MCP over stdio from a real agent (Claude Code, `claude -p`)         | live                       | a3 §11                                                           |
| Auto-Scan save dialog (*Enter Vehicle Data*) recognised by exact shape | live | a3 §11; `test_live_autoscan_save_dialog_is_recognised_only_by_its_exact_shape` |
| MCP screenshots return the local path only (pixels can show the VIN) | simulated + live E2E | a3 §11; `test_mcp_screenshot_never_sends_pixels` |
| `inspect` omits controls of windows blocked under the active one | live (15.8k → 2.3k chars) | a3 §11; `test_inspect_lists_blocked_windows_without_their_controls` |
| `measure` with an address opens that module's AMV, never another's | live + simulated | a3 §11; `test_measure_select_and_snapshot_open_the_named_module` |
| Repeat reads on the open module do not reconnect | live A/B (35.0 s → 16.3 s, 133 → 70 calls) | a3 §13; `test_repeat_reads_on_the_open_module_do_not_reconnect` |
| Parking-brake diagnosis by a real agent, read-only | live (4 runs) | a3 §11, `img/52` |
| Reads wait on VCDS's content, not on fixed pauses (bridge-added time 15.9 s → 6.2 s; Measuring Blocks, AMV select/log and Adaptation in a second pass) | simulated (virtual clock) | build log step 9; `test_pacing.py`; not yet timed in the car |
| Agent asks in chat before each write, or works freely after full access | MCP instructions | build log step 10; `test_instructions_ask_before_writes_by_default_and_explain_full_access` |
| MCP registered in Claude Code, Codex, Antigravity                   | live config                | build log step 6                                                 |

## Known and not yet done

- **`hands/vcdshelper.c` hardening (audit F23).** Three small fixes are written down but not shipped, because the helper can only be proven against a real VCDS and the car was paused: list-box text buffers of at least 64 characters with an upper cap, `RECT` initialised and `GetWindowRect`/`GetDC`/`CreateCompatibleDC` checked in `op_capture`, and no `rmem` calls into a VCDS of the other bitness. A rebuild also needs the same MinGW as the recorded `vcdshelper.exe` (the one in `C:\Program Files\CodeBlocks` lacks `QueryFullProcessImageNameW` in its headers). Do it with a live smoke test (`vcds-bridge start`, `status`, a `module faults` read) before it ships.
