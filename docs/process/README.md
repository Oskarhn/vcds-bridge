# Build log

This is how the bridge was built on a Fedora 45 laptop running VCDS 26.9.0 under Wine 11.22, in order, with what worked and what did not. Images in `img/` that look like a terminal were rendered from captured command output by `docs/tools/termshot.py`, because Wayland does not let a program screenshot another window silently. The unedited output sits next to each image as a `.txt` file. Images of VCDS windows were captured by the bridge's own helper (`PrintWindow`) from a private Xvfb display.

## 0. Starting point

![environment](img/00-environment.png)

- VCDS.EXE is a 64-bit PE (`PE32+ ... x86-64`). That decides the helper's bitness: list-view rows are read by writing an `LVITEMW` into VCDS's own memory, and the pointer sizes must match.
- The GNOME launcher runs VCDS with its own Wine 11.22 runtime and prefix. The bridge reads the `Exec=` line from that launcher, so these paths are not hard-coded anywhere.
- There was no MinGW compiler and no Xvfb installed system-wide. Both were unpacked from Fedora RPMs into user-owned folders (`scripts/fetch-toolchain.sh`, `scripts/fetch-xvfb.sh`), so nothing was installed system-wide.
- All development ran against a copy of the prefix (`~/.local/share/vcds-bridge/testprefix`). The working install, the launcher and the udev rule were not touched.

## 1. Reproducing the earlier probe

An earlier probe had listed the main screen and the Options dialog with `EnumChildWindows` and `WM_GETTEXT`. The new helper (`helper/vcdshelper.c`) does the same, plus control types, IDs, enabled/visible/checked state and screen rectangles, and it talks JSON lines over stdin/stdout.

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

Every control gets a risk from its screen and label: `read`, `navigate`, `staging`, `clear_codes` or `write`. Push buttons on Basic Settings, Coding, Adaptation, Output Tests, Security Access, SRI and Applications count as commits. So do key presses and window clicks on those screens. A low-level `click` on any of them returns `approval_required`.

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
