# vcds-bridge

**An AI agent at the wheel of Ross-Tech VCDS, with your hand still on the switch.**

VCDS is how you talk to a VW or Audi beyond what a generic OBD reader shows: fault codes with freeze frames, measuring values, adaptation channels. It is also a Windows program made of dialogs and buttons, and under Wine on Linux it is one more step removed. Finding out why a parking brake complains takes a long chain of clicks: open the module, read, go back, open the next one.

vcds-bridge hands those clicks to an AI agent. You plug the HEX-V2 into the car, turn the ignition on, and write _"find out what's wrong with my parking brake"_ in Claude Code, Codex or Antigravity. The agent starts VCDS and checks the adapter and the car. It runs an Auto-Scan and reads the modules that matter, with fault codes, freeze frames and live values. Then it tells you what the data shows and what it cannot decide.

Reading is free. Changing the car is not: anything that can write to a control module stops at a dialog on your desktop, and only your click lets it through.

> **Status:** tested on Fedora 45 with VCDS 26.9.0 under Wine 11.22, a HEX-V2 and an Audi A6 3.2 FSI (4F). Every read function has run against the car, and a real agent diagnosed the parking brake on its own, through MCP only. Nothing has been written to the car yet. Changes and clearing fault codes have run on the simulator only. [`logbook/what-is-proven.md`](logbook/what-is-proven.md) shows, row by row, what is proven live and what is not.

![VCDS main screen, captured by the bridge from its private display](logbook/img/01-main-screen-xvfb.png)

The bridge does not decompile, patch, inject into or redistribute VCDS. It uses documented Win32 messages and the files VCDS writes itself. You need your own licensed VCDS and interface.

## The workshop

| Folder                               | What's in it                                                                                                                         |
| ------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------ |
| [`bridge/`](bridge/)                 | The bridge itself, in Python: CLI, MCP server, the daemon that owns VCDS, the safety gate and the flows that drive each VCDS screen. |
| [`hands/`](hands/)                   | `vcdshelper.exe`, a small Win32 program that runs next to VCDS and does the reading and clicking.                                    |
| [`garage/`](garage/)                 | Things to run: the one-shot car check, CLI and MCP examples, and simulated cars for trying it all without one.                       |
| [`logbook/`](logbook/)               | How it was built, what happened in the car, and what is proven. Screenshots included.                                                |
| [`proving-ground/`](proving-ground/) | 128 tests against a simulated VCDS, including attacks on the safety gate.                                                            |
| [`toolbox/`](toolbox/)               | Setup without root (Xvfb, MinGW, Wine fonts) and the tools behind the documentation.                                                 |

## How it works

```
agent (Claude Code / Codex / Antigravity) ──stdio──> vcds-bridge-mcp ─┐
terminal ───────────────────────────────────────────> vcds-bridge ─────┤
                                                                       v
                                         vcds-bridge daemon: one VCDS session, lease, approvals
                                                                       │ JSON lines
                                         vcdshelper.exe (Win32, same Wine prefix/wineserver/display)
                                                                       │ EnumChildWindows, WM_GETTEXT,
                                                                       │ BM_CLICK, LVM_GETITEMTEXTW ...
                                                           VCDS.EXE  (private Xvfb or your desktop)
```

- **One owner.** Each agent starts its own MCP process, and without one owner they would fight over the adapter. The daemon holds the single VCDS window and the HEX-V2. One client at a time holds a lease for actions, and everyone can read.
- **Waits on the car, not on itself.** A screen VCDS fills while it talks to the car is read until it holds still. Once the content shows it is complete, for example when the fault count matches the faults listed, a short check is enough. Most of the time a read takes is the car answering.
- **Real data, never pixels.** Results come from VCDS's own exports where they exist: the Auto-Scan text in `Logs\`, checked against the run, and the CSV of a measuring-value log. Otherwise they come from control text. Screenshots are for looking. No value is ever read off an image.

## Install

### Fedora / Linux with Wine (tested)

```bash
git clone <this repo> && cd vcds-bridge
uv tool install --editable --python 3.13 .     # puts vcds-bridge and vcds-bridge-mcp in ~/.local/bin
toolbox/fetch-xvfb.sh                          # private display for hidden runs (no root)
toolbox/fix-wine-fonts.sh                      # optional: Wine TrueType/Marlett fonts and ClearType
vcds-bridge start && vcds-bridge status
```

The bridge reads the Wine, prefix and `VCDS.EXE` paths from `~/.local/share/applications/ross-tech-vcds.desktop`. Without that launcher, set `VCDS_BRIDGE_WINE`, `VCDS_BRIDGE_WINEPREFIX`, `VCDS_BRIDGE_WINESERVER` and `VCDS_BRIDGE_VCDS_EXE`, or put the same keys in `~/.config/vcds-bridge/config.json`.

VCDS may show jagged text, or `0`/`1`/`[]` where the window buttons should be, under a local Wine runtime. If so, run `toolbox/fix-wine-fonts.sh`. It backs up the Wine registry, unpacks Fedora's Wine fonts into the local runtime without root, and turns on ClearType.

A prebuilt `vcdshelper.exe` is included. To rebuild it, see [`hands/`](hands/).

### Windows and macOS

On Windows the helper runs natively: install Python 3.11+ and `uv`, then `uv tool install .`. The config defaults to `C:\Ross-Tech\VCDS\VCDS.EXE` and uses a named pipe instead of a Unix socket. On macOS, VCDS needs Wine or CrossOver; point the four `VCDS_BRIDGE_*` paths at it. **Neither is tested.**

## Register with your agent

All three take a local stdio command. Raise the tool timeout, because an Auto-Scan takes minutes.

**Claude Code**

```bash
claude mcp add-json --scope user vcds-bridge \
  '{"type":"stdio","command":"'"$HOME"'/.local/bin/vcds-bridge-mcp","timeout":1200000}'
```

**Codex** (the default tool timeout is 60 s)

```bash
codex mcp add vcds-bridge -- "$HOME/.local/bin/vcds-bridge-mcp"
# then in ~/.codex/config.toml under [mcp_servers.vcds-bridge]:
#   startup_timeout_sec = 30
#   tool_timeout_sec = 1200
```

**Google Antigravity**: `~/.gemini/config/mcp_config.json` (the default is 180 s per call)

```json
{
  "mcpServers": {
    "vcds-bridge": {
      "command": "/home/you/.local/bin/vcds-bridge-mcp",
      "args": [],
      "timeoutSeconds": 1200
    }
  }
}
```

Check with `claude mcp get vcds-bridge`, `codex mcp list` or `agy mcp list`.

## Using it

### In an agent chat

Plug the HEX-V2 into the OBD port and turn the ignition on, then ask in plain language. At the start, the agent asks you once what it may do on its own this session: clear fault codes when that helps and prepare changes, or ask you each time. Your answer never replaces the desktop dialog for a change.

- _"Check that VCDS sees the adapter and the car."_ The agent starts a session and runs the port test, which tells the adapter apart from car power (`VBat`/`Vign`).
- _"Find out what is wrong with my parking brake."_ The agent runs an Auto-Scan and checks whether this platform puts the parking brake at address `53` or `03` (MQB). Then it reads the faults with freeze frames and looks at live values.
- _"Clear the fault codes in module 53."_ Unless you gave standing permission, the agent asks in chat first. It reads and reports the codes, clears them, and reads again.
- _"Put the rear brakes into service mode for a pad change."_ The agent prepares a plan, shows it to you in chat, and runs it only after you click **Approve** in the dialog on your desktop.

### From the terminal

```bash
vcds-bridge start                  # starts VCDS hidden on Xvfb (add --visible to show it)
vcds-bridge port-test              # adapter vs. car power
vcds-bridge autoscan               # runs, saves and parses a full Auto-Scan
vcds-bridge module faults 53       # fault codes and freeze frames for module 53
vcds-bridge inspect --no-static    # every window and control, with refs and risk
vcds-bridge stop                   # closes VCDS and the session
```

Every command prints JSON. [`garage/`](garage/) has complete scripts, including the car check that runs a whole read-only session in one go.

## Tools

| MCP tool           | CLI                                                       | What it does                                                                                    |
| ------------------ | --------------------------------------------------------- | ----------------------------------------------------------------------------------------------- |
| `vcds_status`      | `status`                                                  | session, adapter (last port test), vehicle state, lease                                         |
| `vcds_session`     | `start [--visible] [--attach]`, `stop`                    | start VCDS hidden (or visible, or attach to one you opened)                                     |
| `vcds_inspect`     | `inspect`                                                 | every window and control with `ref`, kind, text, state, context and risk                        |
| `vcds_act`         | `act click/set_text/select/check/key/mouse/close/command` | any button, field, tab or list on the current screen                                            |
| `vcds_read`        | `read REF`, `artifact PATH`                               | page through lists, tables, text and saved exports                                              |
| `vcds_screenshot`  | `screenshot`                                              | PNG of one VCDS window, saved locally; the agent gets the path, not the picture                 |
| `vcds_port_test`   | `port-test`                                               | adapter found vs. car power (VBat, Vign, K-line, CAN)                                           |
| `vcds_autoscan`    | `autoscan`                                                | full scan, saved and parsed                                                                     |
| `vcds_module`      | `module open/close/faults/read ADDR`                      | faults with status and freeze frame; Advanced ID, Readiness, Supported Codes, adaptation values |
| `vcds_measure`     | `measure channels/select/snapshot/log/blocks`             | Advanced Measuring Values (channel list, 1–12 shown, values, CSV log) and Measuring Blocks      |
| `vcds_clear_codes` | `clear-codes ADDR --user-confirmed`                       | clear codes once you agreed in chat, or gave standing permission for the session                |
| `vcds_change`      | `change prepare/execute`                                  | Basic Settings, Coding, Adaptation, Output Tests and other commits, with local approval         |

Errors carry a code and a concrete next step: `no_vehicle`, `no_adapter`, `no_communication`, `stale_view`, `ambiguous_control`, `modal_blocked`, `incomplete_data`, `unknown_outcome`, `approval_required`, `approval_denied`, `approval_invalidated`, `session_busy`. A command that timed out with an unknown effect is never repeated automatically.

## Safety

The car is the one thing here that cannot be rolled back with git.

- Every control is classed as `read`, `navigate`, `staging`, `clear_codes` or `write`, from its screen and label. A commit button (`Do It!`, `Go!` in Basic Settings, `Start` in Output Tests, Transport Mode, ...) cannot be pressed through `vcds_act`, and neither can the keystroke or `WM_COMMAND` that would trigger it. Enter in a dialog presses its default button, so a key counts as the riskiest button on that screen. A button the bridge does not know on a read screen counts as `write`.
- `vcds_change prepare` returns the plan: vehicle session, redacted VIN, module, part number, exact VCDS function, parameters, expected effect and preconditions. `execute` checks that nothing changed since, then shows a **zenity dialog on your desktop**. Only a click there approves, and only once. The bridge saves the "before" data and verifies by reading back.
- `vcds_clear_codes` needs `user_confirmed=true`, which the agent may pass only after you agreed in chat, to this clear or once for the session. It reads the codes before and after.
- A standing permission lets the agent prepare a change without asking first. It cannot approve one: that takes the desktop dialog, every time.
- The limit: this protects against an agent that only has the MCP tools, and against mistakes. An agent that can also run shell commands on your machine can do anything you can. Do not give such an agent unattended access to a car.
- The VIN, measurements and logs stay on your machine in `~/.local/state/vcds-bridge/`. MCP results have the VIN redacted, and the test data in this repo is sanitized.

## Tests

```bash
uv run pytest                                                                     # the proving ground
garage/agent-e2e-sim.sh garage/simulated-cars/a3-8v-mqb-epb03-fault.json /tmp/run  # a real agent, a simulated car
```

A green test on the simulator proves the bridge's logic, not a car. [`logbook/what-is-proven.md`](logbook/what-is-proven.md) keeps the two apart.

## License

MIT for this repository. VCDS is proprietary software by Ross-Tech, LLC, under its own license and [terms](https://www.ross-tech.com/vcds/download/current.php).
