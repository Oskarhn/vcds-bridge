# Build log

This is how the bridge was built on a Fedora 45 laptop running VCDS 26.9.0 under Wine 11.22, in order, with what worked and what did not. Images in `img/` that look like a terminal were rendered from captured command output by `toolbox/termshot.py`, because Wayland does not let a program screenshot another window silently. The unedited output sits next to each image as a `.txt` file. Images of VCDS windows were captured by the bridge's own helper (`PrintWindow`) from a private Xvfb display.

## 0. Starting point

![environment](img/00-environment.png)

- VCDS.EXE is a 64-bit PE (`PE32+ ... x86-64`). That decides the helper's bitness: list-view rows are read by writing an `LVITEMW` into VCDS's own memory, and the pointer sizes must match.
- The GNOME launcher runs VCDS with its own Wine 11.22 runtime and prefix. The bridge reads the `Exec=` line from that launcher, so these paths are not hard-coded anywhere.
- There was no MinGW compiler and no Xvfb installed system-wide. Both were unpacked from Fedora RPMs into user-owned folders (`toolbox/fetch-toolchain.sh`, `toolbox/fetch-xvfb.sh`), so nothing was installed system-wide.
- All development ran against a copy of the prefix (`~/.local/share/vcds-bridge/testprefix`). The working install, the launcher and the udev rule were not touched.

## 1. Reproducing the earlier probe

An earlier probe had listed the main screen and the Options dialog with `EnumChildWindows` and `WM_GETTEXT`. The new helper (`hands/vcdshelper.c`) does the same, plus control types, IDs, enabled/visible/checked state and screen rectangles, and it talks JSON lines over stdin/stdout.

![build](img/02-build-helper.png)

![main screen captured by the helper](img/01-main-screen-xvfb.png)

First live result: 23 controls on the main screen. Two of them carry the text "Auto-Scan": the push button and the group box around it. Selectors therefore match on kind and screen as well as text, and an ambiguous selector returns `ambiguous_control` with both candidates.

## 2. Win32 vs. MSAA vs. UI Automation

| Source                                                       | Main screen nodes | Useful extra                                                                      |
| ------------------------------------------------------------ | ----------------- | --------------------------------------------------------------------------------- |
| Win32 (`EnumChildWindows`, `WM_GETTEXT`, `BM_GETCHECK`, ...) | 23                | class, control ID, style, enabled, visible, checked, rect                         |
| MSAA per control (`AccessibleObjectFromWindow`)              | 23                | names without `&`, but every role is `CLIENT` (10) and there is no default action |
| UIA (`IUIAutomation::FindAll`)                               | 0                 | none under Wine 11.22                                                             |

![accessibility comparison](img/13-live-accessibility.png)

Win32 is the primary source. MSAA adds nothing Win32 lacks, and UIA sees nothing. The comparison stays available as `vcds-bridge accessibility` so it can be re-run on other Wine or Windows versions.

## 3. Architecture

```
Claude Code ─┐                    ┌─ vcdshelper.exe (Win32, same prefix + wineserver + display as VCDS)
Codex ───────┼─ vcds-bridge-mcp ─┐│      │ JSON lines
Antigravity ─┘                   ├┤  vcds-bridge daemon (one VCDS session, lease, approvals)
terminal ──── vcds-bridge (CLI) ─┘│      │
                                   └─ VCDS.EXE on a private Xvfb (or the visible desktop)
```

Each agent client starts its own MCP process over stdio, so a shared daemon owns the one VCDS window and the one HEX-V2. The CLI and MCP processes are thin clients of the daemon (Unix socket or Windows named pipe, authenticated with a 0600 key file). One client at a time holds a lease for actions. Reads (`status`, `inspect`) stay open to everyone.

## 4. Safety model

Every control gets a risk from its screen and label: `read`, `navigate`, `staging`, `clear_codes` or `write`. Push buttons on Basic Settings, Coding, Adaptation, Output Tests, Security Access, SRI and Applications count as commits. So do key presses and window clicks on those screens. A low-level `click` on any of them returns `approval_required`. The one exception is Adaptation's *Read* and channel *Up/Dn*, which only choose and read a channel ([in-the-car.md](in-the-car.md) §10).

State changes go through `vcds_change`:

1. `prepare` builds a plan: vehicle session, redacted VIN, module, part number, exact VCDS function, parameters, expected effect, preconditions. Its digest is frozen at this point.
2. The agent shows the plan in chat.
3. `execute` rebuilds the plan from the live state. If anything differs, it returns `approval_invalidated` and lists what changed. Otherwise it opens a zenity dialog on the user's desktop. Only a click there approves, and the approval is consumed by this one execution.

Clearing fault codes follows the user's own rule: the agent asks in chat, and `vcds_clear_codes` needs `user_confirmed=true`. The codes are read before and after.

The tests found a real hole here. `execute` first compared the plan with a copy rebuilt from the plan's own mutable parameters, so a change after `prepare` went unnoticed. Freezing the digest at `prepare` fixed it (`test_changed_parameters_need_new_plan`).

## 5. First live runs without a car

![start](img/10-live-start.png)

![inspect](img/11-live-inspect-main.png)

Port test with the HEX-V2 unplugged. The whole flow ran in real VCDS: Options, read the selected port (USB), Test, read the modal, OK, Cancel, back to the main screen.

![port test without adapter](img/12-live-port-test-no-adapter.png)
![dialog](img/12-live-port-test-no-adapter-dialog.png)

Mapping the other main-screen functions changed several assumptions (raw dumps in `screens/`):

- Function screens are modal windows over a disabled main screen, titled `VCDS Release 26.9.0:  <name>`.
- Auto-Scan has two combo boxes: brand ("All brands") and chassis ("Auto-detect (CAN only)", 312 entries). The flow first picked the wrong one, and "Auto Detect" did not match "Auto-detect".
- Without an adapter, SRI Reset shows `VCDS: Interface Check` / `Failure to communicate (-99)`. That is now reported as `no_adapter`.
- Applications mixes read tools (Gateway Installation List, Controller Channel Map, History Data) with commits (Transport Mode, Erase All DTCs) and with uploads of debug files to Ross-Tech. The uploads stay behind approval, because they send data off the machine.

## 6. Client registration

All three clients on this PC were registered at user scope and list the server as enabled. Backups of the previous configs are under `~/.local/state/vcds-bridge/config-backups/`.

- Claude Code 2.1.336: `claude mcp add-json --scope user vcds-bridge '{"type":"stdio","command":"…/vcds-bridge-mcp","timeout":1200000}'`
- Codex 0.147.0: `codex mcp add vcds-bridge -- …/vcds-bridge-mcp`, plus `tool_timeout_sec = 1200`, because the 60 s default is shorter than an Auto-Scan
- Antigravity: `~/.gemini/config/mcp_config.json` with `"timeoutSeconds": 1200` (the default is 180 s per call)

## 7. Live HEX-V2 check, font fix and efficiency pass

![port test with HEX-V2 attached](img/14-live-port-test-adapter-dialog.png)

A full line-by-line review before the first car test caught and fixed several issues that the simulator tests could not see:

- **Long text truncation:** `vcdshelper.c` previously read control text into a fixed 4096-character buffer, which would clip real multi-module Auto-Scans before the `End---` footer. `get_text_dyn()` now queries `WM_GETTEXTLENGTH` and dynamically allocates up to 512K UTF-16 code units.
- **Titled message boxes:** real VCDS dialogs like `VCDS: Interface Check` carry a non-empty title. `classify_window()` now recognizes standard Win32 message boxes (only statics and standard dialog buttons) while keeping unknown dialogs with inputs fail-closed.
- **Wine fonts and capture reliability:** unpacking Fedora's Wine font packages (including `marlett.ttf` and `tahoma.ttf`) into the local runtime and enabling ClearType (`toolbox/fix-wine-fonts.sh`) fixed jagged text and missing window buttons. Checking `/proc` on Linux before probing avoids starting Wine's desktop on `:0`, which previously caused black Xvfb captures.
- **Single-round-trip snapshots and flow efficiency:** adding a `snapshot` op to `vcdshelper.exe` (v0.4.0) and removing duplicate snapshots/re-opens cut helper IPC round-trips by 72–85% across all diagnostic flows without altering any safety gate.

## 8. In the car (A3), and the optimisation pass (Part B)

The full log of the in-car work is in [in-the-car.md](in-the-car.md), with screenshots `img/40`–`img/52`. All of it was read-only. The car stood in Park with the engine running, and nothing on it was changed. [what-is-proven.md](what-is-proven.md) lists every function with its status and evidence.

What it covers:

- Port test, Auto-Scan, fault codes on five modules, AMV with the long-list proof and VCDS's own CSV as reference, Measuring Blocks, Advanced ID, Readiness, OBD-II, Gateway list and SRI values.
- Seven write screens opened, read and closed. A commit click was refused on each one.
- A real agent diagnosing the parking brake through MCP, four times. Each run turned up something to fix.

Bugs found in the car and fixed with a regression test first:

| Found by | Problem | Fix |
|---|---|---|
| AMV live | The channel selector is a separate modeless window, so `back` looped on it | modeless windows are skipped when looking for the active screen |
| AMV log | VCDS appends to the same CSV, so a second log mixed in the first run's samples | only the bytes after this run's start offset are parsed |
| Readiness | *Set Readiness* was clickable as navigation | read screens fail closed: only allowlisted buttons count as navigation |
| E2E run 1 | The Port Test *OK* was gated after that change | exact-shape information windows only (`plain_box`) |
| E2E run 2 | The agent read the VIN off a screenshot | MCP screenshots return the local path only |
| Simulator check | `clear_codes` would have taken its own Fault Codes window for a strange dialog | the owned window is excluded; the simulator now keeps the controller window open |
| E2E run 4 | `measure snapshot` naming 03 could read the AMV still open on 53 | `measure` with an address opens that module's AMV |
| Adaptation live | *Read* and channel *Up/Dn* were gated although they only read; the channel description window could not be closed | geometry rule for the channel row; exact-shape `channel_help` window |

Part B measured where the time and tokens go and cut the two biggest costs:

| Measure | Before | After |
|---|---:|---:|
| Five reads on module 53 (2× faults, 2× channels, 1× blocks), time | 35.0 s | 16.3 s |
| Same, helper round-trips | 133 | 70 |
| Second `measure channels` on 53 | 6 983 ms | 85 ms |
| `vcds_inspect` with a function screen open | 15 760 chars | 2 276 chars |

From the agent's side the four E2E runs took 29–129 s, 4–12 tool calls and $0.07–0.21. Tool results were 2.3k–4.7k tokens. Most of the cost is the agent's own context (34k–38k tokens of cache writes for the system prompt and tool list) and its answer (1.8k–3.6k tokens).

## 9. Review pass: waiting on the car, not on the bridge

Every line of code was read again with one question in mind: when a read is slow, is the car slow, or is the bridge? To measure only the bridge, the simulator ran with real pacing (`VCDS_BRIDGE_PACE=1`). The simulator answers at once, so whatever time a sequence still takes is time the bridge adds. The sequence was start, port test, Auto-Scan, faults on 53 twice, Advanced ID, AMV channels, Measuring Blocks and an adaptation read. It took 15.9 s, and a profile of every sleep showed where:

| Where | Before | Why |
| --- | --- | --- |
| Reading a screen VCDS fills (faults, Advanced ID) | 6.3 s | three equal reads 0.7 s apart, so at least 2.1 s after the text was done |
| Port test result | 1.5 s | three equal reads 0.5 s apart |
| Settling after clicks | 7.5 s | at least 0.2 s per click; up to 1.5 s when a click opens no new window (Auto-Scan *Start*, *Go!*), even though a wait for the next screen follows anyway |
| Waits for a screen | 0.5 s | first look only after the full interval |

The changes:

- A screen VCDS fills is read every 0.2 s until it holds still. When the content proves it is whole, 0.4 s of quiet is enough. For faults, that means the "N Faults Found" count matches the faults listed and each has a status line. For the port test, it means CAN and VBat are tested. For Advanced ID, it means VCDS's closing *VCDS Info* block is there; the order comes from a live read on 53. Content that proves nothing still gets 2 s.
- A click that a wait for the next screen follows no longer settles first. A click that does change the windows settles in two 0.05 s polls.
- `wait_for` polls after 0.1 s and backs off to its interval, so a screen that appears fast is seen fast. The Auto-Scan end check runs every second instead of every 2 s.

The same sequence now takes 6.2 s. `proving-ground/test_pacing.py` keeps it there on a virtual clock. It also checks that text which keeps changing is never cut short, and that a fault list without status lines waits the full 2 s.

A second pass covered the reads the first sequence left out. Some clicks leave the set of windows as it was: *Go!* in Measuring Blocks, a channel tick in AMV, *Read* or a channel pick in Adaptation, *Stop* in the log dialog. Their settle had nothing to end it early, so it always ran its full length. On the simulator:

| Read | Before | After |
| --- | --- | --- |
| Adaptation channel by number | 1.1 s | 0.4 s |
| Measuring Blocks, two groups | 1.5 s | 0.3 s |
| AMV, select 7 channels | 0.8 s | 0.2 s |
| AMV log, on top of its 2 s | 2.7 s | 0.8 s |

The helper posts clicks, so they return before VCDS has acted on them. Measuring Blocks therefore waits for each row's *Go!* to turn grey, VCDS's own sign that it took the group, before it types the next one. AMV ticks needed no pause: the helper sends them synchronously and reads each row back. The log is ready once the CSV file's size has held still for 0.5 s, not after two fixed 1 s pauses. Write flows kept their pauses; none of them has run against the car yet.

Not yet checked in the car: whether 0.4 s is enough after a complete fault list on a module that sends its freeze frames late. If it is not, the reads will be incomplete, and `complete` in the fault result is the first place to look. This is on the list for the next car session.

Other findings from the review, all fixed:

- `ApprovalBook` kept every approved digest for good, so the same change could never be approved again, not even with a new plan and a new click in the dialog. Each plan is now single-use on its own.
- The agent instructions now ask the user once, at the start, whether the agent may clear fault codes and prepare changes for the whole session, or must ask every time. The desktop dialog stays per change.
- `vcds_change` no longer offers `long_coding` and `service_reset`, which had no flow behind them and only returned `unsupported`.
- Dead code removed: the `windows`/`tree` snapshot fallback (helper 0.4 and later always has `snapshot`), the unreachable `plan_get` op, a loose rule for untitled message boxes that no caller could reach, and an unused stop event in the daemon.
- `measure` without an address and with no AMV open now returns `bad_request` with the fix ("give address="), not `stale_view`.

## 10. From a gate to a pair of hands

Until here, every write stopped at a dialog on the desktop, one click per change, and `vcds_act` refused commit buttons outright. That kept the car safe while the bridge learned to read. It also made the bridge a viewer with a permission slip. The aim was always a tool that does what a VCDS user does: code a module, run a Basic Setting, start an Output Test, clear codes and read again.

The rules now:

- Reading needs no permission. It never changes the car.
- A write (`write` or `clear_codes` risk, which includes every *Do It!*, *Go!*, *Start* and *Save*) needs consent. By default the agent asks in the chat and passes `user_confirmed=true` after a yes. `vcds_act` then presses the button itself.
- Full access is one yes in a dialog on the desktop (`vcds_session(action="full_access")`, CLI `vcds-bridge access full`). After that the agent writes without asking, until the session stops or the user asks it to ask again.
- Change plans for coding, adaptation, Basic Settings and Output Tests stay. They save the value before, run once, refuse if the car or the values changed since the user saw them, and read back. `raw_click` is gone, because `vcds_act` covers it.

The trade-off is stated in the README: in the default mode the bridge takes the agent's word that the user said yes. Full access cannot be taken that way, because the dialog is on the user's screen and outside the agent's reach.

## 11. Mapping VCDS from the outside

The goal is a bridge that knows every button in VCDS. The first idea was to read the program's own resources. VCDS's license forbids decompiling and reverse engineering it, so that idea was dropped, and the copy made for it was deleted unread. The bridge learns VCDS the way a user does: by opening screens and looking at them.

`toolbox/map_vcds.py` does that without a car. On the first run it found 10 screens and missed most of them. The *Select* screen has seven tabs (Common, Drivetrain, Chassis and so on), and every tab showed the same buttons. The helper switched tabs with `TCM_SETCURFOCUS`. The tab control's selection moved, from 0 to 2, but VCDS never noticed and kept the Common page's buttons. A click on the tab strip switched the page at once. Helper 0.6.1 therefore looks up the tab's own rectangle with `TCM_GETITEMRECT` and clicks its middle, synchronously. After that the map holds 19 views, 475 controls and 130 module buttons across the seven tabs.

The About screen shows the VCDS serial number and who it is registered to. Both are now masked in everything sent to an agent, like the VIN, and the map is kept on the PC.

What needs a car: every module's own screen (Coding, Adaptation, Basic Settings and the rest), Controller Channel Map and History Data. Those last two are classed `unknown` for now, which the guard treats as a write.

