# vcds-bridge

Let an AI agent drive the real Ross-Tech VCDS. The bridge reads the program's own windows and export files and hands the results back as structured data. It ships as a JSON CLI and as an MCP server over stdio, and both go through the same local daemon. It runs with Claude Code, Codex and Google Antigravity.

With the car connected and the ignition on, you type "find out what's wrong with my parking brake" in a normal agent chat. The agent starts VCDS, checks the adapter and the car, runs an Auto-Scan, picks the modules that matter for that chassis, reads fault codes with freeze frames and live values, and reports what the data supports and what it cannot decide. It asks you for physical help when a test needs it. Anything that can change the car goes through an approval dialog on your desktop.

> **Status:** tested on Fedora 45 with VCDS 26.9.0 under Wine 11.22, a HEX-V2 adapter and an Audi A6 (4F). Every read function in the table below has run against the car, and a real agent diagnosed the parking brake on its own. Nothing has been written to the car yet: vehicle changes and clearing fault codes are tested on the simulator only. [`docs/COVERAGE.md`](docs/COVERAGE.md) has the exact matrix, and [`docs/process/`](docs/process/README.md) has the build log with screenshots.

![VCDS Main Screen captured by vcds-bridge](docs/process/img/01-main-screen-xvfb.png)

This project does not decompile, patch, inject into or redistribute VCDS. It uses documented Win32 messages and the files VCDS writes itself. You need your own licensed VCDS and interface.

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

- **Helper (`helper/vcdshelper.c`):** a small Windows program running next to VCDS. It lists windows and controls with class, ID, text, state and position. It presses buttons, sets text, selects tabs and list items, reads list views and combo boxes page by page, and captures one window to PNG. It only binds to a `VCDS.EXE` process.
- **Daemon:** owns the single VCDS window and the HEX-V2. Agent clients each start their own MCP process, so without one owner they would fight over the adapter. One client at a time holds a lease for actions, and everyone can read.
- **Pacing:** the bridge waits for what VCDS shows, not for fixed delays. A screen that VCDS fills while it talks to the car is read until it holds still, and once its content proves it is complete (the fault count matches the faults listed, for example) a short check is enough. Most of the time a read takes is the time the car needs to answer.
- **Results:** come from VCDS's own exports where they exist. The Auto-Scan text is saved to `Logs\` and checked against the run, and measuring-value logs come from VCDS's CSV export. Otherwise the values come from control text. Screenshots are for looking only. No value is ever read off an image.

## Install

### Fedora / Linux with Wine (tested)

```bash
git clone <this repo> && cd vcds-bridge
uv tool install --editable --python 3.13 .     # puts vcds-bridge and vcds-bridge-mcp in ~/.local/bin
scripts/fetch-xvfb.sh                          # private display for hidden runs (no root)
scripts/fix-wine-fonts.sh                      # optional: installs Wine TrueType/Marlett fonts & ClearType
vcds-bridge start && vcds-bridge status
```

The bridge reads Wine, prefix and `VCDS.EXE` paths from `~/.local/share/applications/ross-tech-vcds.desktop`. Without that launcher, set `VCDS_BRIDGE_WINE`, `VCDS_BRIDGE_WINEPREFIX`, `VCDS_BRIDGE_WINESERVER` and `VCDS_BRIDGE_VCDS_EXE`, or put the same keys in `~/.config/vcds-bridge/config.json`.

If VCDS shows jagged text or `0`/`1`/`[]` instead of window buttons under a local Wine runtime, run `scripts/fix-wine-fonts.sh`. It backs up the Wine registry, unpacks Fedora's Wine font packages (including Marlett and Tahoma) into the local runtime without root, and enables ClearType smoothing.

The repo includes a prebuilt `vcdshelper.exe`. To rebuild it, use `scripts/fetch-toolchain.sh` (MinGW-w64 unpacked into `.toolchain/`, no root), then `helper/build.sh`.

### Windows

The helper runs natively. Install Python 3.11+ and `uv`, then `uv tool install .`. The config defaults to `C:\Ross-Tech\VCDS\VCDS.EXE` and uses a named pipe instead of a Unix socket. **Not yet tested on Windows.**

### macOS

VCDS needs Wine or CrossOver there. Point the four `VCDS_BRIDGE_*` paths at that setup. **Not tested.**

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

## How to use it

### In an AI agent chat

Plug the HEX-V2 into the car's OBD port and turn the ignition on (engine off), then ask in plain language. At the start the agent asks you once what it may do on its own this session: clear fault codes when it helps, and prepare changes, or ask you each time. Your answer never replaces the desktop dialog for a change.

- *"Check that VCDS sees the adapter and the car."* → the agent runs `vcds_session(action="start")` and `vcds_port_test`, separating adapter detection from OBD power (`VBat`/`Vign`).
- *"Find out what is wrong with my parking brake."* → the agent runs `vcds_autoscan`, checks whether this platform puts EPB in address `53` or `03` (MQB), reads detailed faults with freeze frames (`vcds_module`), and inspects live measuring values (`vcds_measure`).
- *"Clear the fault codes in module 53."* → unless you gave it standing permission, the agent asks you in chat first. It reads and reports the codes, calls `vcds_clear_codes(address="53", user_confirmed=true)` and reads them again.
- *"Put the rear brakes into service mode for pad change."* → the agent calls `vcds_change(action="prepare", ...)`, shows you the exact plan in chat, and only executes after you click **Approve** in the local desktop dialog.

### From the terminal (JSON CLI)

```bash
vcds-bridge start                  # starts VCDS hidden on Xvfb (add --visible to show it)
vcds-bridge port-test              # checks adapter vs. car power
vcds-bridge autoscan               # runs, saves and parses a full Auto-Scan
vcds-bridge module faults 53       # reads fault codes + freeze frames for module 53
vcds-bridge inspect --no-static    # lists every window and control with refs and risk
vcds-bridge stop                   # closes VCDS and the session
```

See [`examples/cli-read-only-diagnosis.sh`](examples/cli-read-only-diagnosis.sh) and [`examples/mcp_client.py`](examples/mcp_client.py) for complete scripts.

[`examples/car-check.py`](examples/car-check.py) runs a whole read-only car session without an agent. It runs the port test and Auto-Scan, then reads faults on 53, 01 and 03 twice, comparing each read with the Auto-Scan count. It reads Advanced ID, lists the adaptation channels on 53, and reads channels 20 and 21 before and after you operate the parking brake once. Each step is timed, and the VIN-redacted report stays in the bridge's state directory.

## Tools

| MCP tool           | CLI                                                 | What it does                                                                            |
| ------------------ | --------------------------------------------------- | --------------------------------------------------------------------------------------- |
| `vcds_status`      | `status`                                            | session, adapter (last port test), vehicle state, lease                                 |
| `vcds_session`     | `start [--visible] [--attach]`, `stop`              | start VCDS hidden (or visible, or attach to one you opened)                             |
| `vcds_inspect`     | `inspect`                                           | every window and control with `ref`, kind, text, state, context and risk                |
| `vcds_act`         | `act click/set_text/select/check/key/mouse/close/command` | any button, field, tab or list on the current screen                                    |
| `vcds_read`        | `read REF`, `artifact PATH`                         | page through lists, tables, text and saved exports                                      |
| `vcds_screenshot`  | `screenshot`                                        | PNG of one VCDS window, saved locally; the agent gets the path, not the picture          |
| `vcds_port_test`   | `port-test`                                         | adapter found vs. car power (VBat, Vign, K-line, CAN)                                   |
| `vcds_autoscan`    | `autoscan`                                          | full scan, saved and parsed                                                             |
| `vcds_module`      | `module open/close/faults/read ADDR`                 | faults with status and freeze frame; read Advanced ID, Readiness, Supported Codes or adaptation channel values |
| `vcds_measure`     | `measure channels/select/snapshot/log/blocks`       | Advanced Measuring Values (channel list, 1–12 shown, values, CSV log) and classic Measuring Blocks |
| `vcds_clear_codes` | `clear-codes ADDR --user-confirmed`                 | clear codes once the user agreed in chat, or gave standing permission for the session   |
| `vcds_change`      | `change prepare/execute`                            | Basic Settings, Coding, Adaptation, Output Tests and other commits, with local approval |

Errors carry a code and a concrete next step: `no_vehicle`, `no_adapter`, `no_communication`, `stale_view`, `ambiguous_control`, `modal_blocked`, `incomplete_data`, `unknown_outcome`, `approval_required`, `approval_denied`, `approval_invalidated`, `session_busy`. A command that timed out with an unknown effect is never repeated automatically.

## Safety

- Every control is classed as `read`, `navigate`, `staging`, `clear_codes` or `write`, from its screen and label. A commit button (`Do It!`, `Go!` in Basic Settings, `Start` in Output Tests, Transport Mode, ...) cannot be pressed through `vcds_act`. Neither can the keystroke or `WM_COMMAND` that would trigger it. Enter in a dialog presses its default button, so a key counts as the riskiest button on that screen.
- `vcds_change prepare` returns the plan: vehicle session, redacted VIN, module, part number, exact VCDS function, parameters, expected effect and preconditions. `execute` checks that nothing changed, then shows a **zenity dialog on your desktop**. Only a click there approves, once. It saves the "before" data and verifies by reading back.
- Fault codes: `vcds_clear_codes` requires `user_confirmed=true`, which the agent may pass only after you agreed in chat, either to this clear or once for the whole session. It reads the codes before and after.
- Changes need the desktop dialog every time. A standing permission in chat lets the agent prepare a change without asking first; it cannot approve one.
- Limits: this protects against an agent that only has the MCP tools, and against mistakes. An agent that can also run arbitrary shell commands on your machine can do anything you can. Do not give such an agent unattended access to a car.
- VIN, measurements and logs stay local in `~/.local/state/vcds-bridge/runs/`. Test fixtures in this repo are sanitized.

## Tests

```bash
uv run pytest            # parsers, safety gate, simulator flows, pacing, approvals, daemon, installed CLI, MCP stdio
examples/agent-e2e-sim.sh examples/scenarios/a3-8v-mqb-epb03-fault.json /tmp/run   # real agent, simulated car
```

Simulator results prove the bridge's logic, not a car. [`docs/COVERAGE.md`](docs/COVERAGE.md) labels every row.

## License

MIT for this repository. VCDS is proprietary software by Ross-Tech, LLC, and its license and [terms](https://www.ross-tech.com/vcds/download/current.php) apply to it.
