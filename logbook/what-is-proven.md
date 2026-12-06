# Coverage matrix

Scope: **VCDS 26.9.0 (x64), Wine 11.22, Fedora 45, HEX-V2 (CB 0.4713.4, FW 0.258), Audi A6 C6 (4F) 3.2 FSI**. Other versions and cars are not covered.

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
| Adaptation values (read only) | live by hand (53: channel 01 not available, 20 and 21 read); read tool simulated | a3 §10, `img/53`; `test_adaptation_read_lists_and_reads_channels_without_writing` | `vcds_module read function=adaptation`; value *Up/Dn*, *Test*, *Save* gated; meaning of 20/21 open |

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
| Change with the user's yes, end to end     | –               | simulated only                   | `test_approvals.py`; no car change was made |
| Full access: one desktop yes, lasts the session | –          | simulated only                   | `test_full_access_takes_one_yes_on_the_desktop_and_lasts_the_session` |
| Clear codes                                | –               | simulated only (never run live)  | `test_clear_codes_needs_user_confirmation`; a3 §12 |

## Cross-cutting behaviour

| Behaviour                                                           | Status                     | Evidence                                                         |
| ------------------------------------------------------------------- | -------------------------- | ---------------------------------------------------------------- |
| Unknown button on a read screen is `write` (fail closed)            | live + simulated           | a3 §8; `test_unknown_button_on_a_read_screen_fails_closed`       |
| Read mode of the shared MB/BS window proven only by its toggle      | live                       | a3 §6, §10                                                       |
| Optional VIN redaction in MCP (`VCDS_BRIDGE_REDACT_VIN=1`, off by default) | live + unit tested         | a3 §2; `test_parsers.py`                                         |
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
