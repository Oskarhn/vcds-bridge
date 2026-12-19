# vcds-bridge

**Your VCDS, driven by an AI agent. It reads everything, and it changes the car when you say so.**

New to VCDS? Start with [Getting started](GETTING-STARTED.md) ([Kom i gang](KOM-I-GANG.md) på norsk).

You own VCDS and a Ross-Tech interface. You may not know every module in your car, or which of forty fault codes matters, or what _Basic Settings_ on channel 010 actually does. An AI agent can search that out far faster than you can click through it. vcds-bridge lets an AI agent operate VCDS for you: Claude Code, Codex, Antigravity, a local model, or anything else that speaks MCP or can run a command and read JSON. It uses every screen, button and field the same way you would, just faster.

You plug in the interface, turn the ignition on, and write what you want in plain language: _"find out what's wrong with my parking brake"_. The agent runs the port test and an Auto-Scan, then digs into every module that matters: fault codes with freeze frames, live sensor values, adaptation channels. You can also take it for a drive and have it watch live readings in real time, swapping in new channels on the fly if something looks off. When a test would settle the question, it runs Output Tests or Basic Settings. Then it tells you what it found in plain language you can act on, not a raw wall of fault codes.

Reading never changes the car, so the agent reads freely. Writing is your call. By default the agent tells you what it wants to change and why, and waits for your yes. If you would rather let it work, give it full access with one click, and it codes, adapts and clears codes on its own until the session ends.

> **Status:** tested live on Fedora 45 with VCDS 26.9.0 (English + German `VCDS DRV`) under Wine 11.22, a HEX-V2, an **Audi A6 C6 (4F) 3.2 FSI** (TP2.0/KWP2000) and a **2012 VW Passat B7 (3C/7N0) 2.0 TDI CFFB** (both UDS and TP2.0). Full read coverage (Auto-Scan, 4 s Gateway Installation List, 687-channel UDS AMV with live on-the-fly channel swaps, Measuring Blocks, UDS & classic Adaptation, Readiness, Advanced ID, OBD-II Mode 9, Long Coding Helper `LCode.EXE`) and live writes (reversible Adaptation write + read-back + restore, Coding + read-back, Security Access, Clear Codes, and Output Tests) have all run against a real car. Localized VCDS builds (German, French, Spanish, Polish, etc.) are supported via language-independent Win32 Control IDs. On **native Windows 11** with VCDS 26.9.0, the Passat has had port test, every module read, AMV, Auto-Scan (90 s), Clear Codes and an adaptation write with read-back ([`logbook/windows-live.md`](logbook/windows-live.md)). [`logbook/what-is-proven.md`](logbook/what-is-proven.md) tracks every row with evidence.

![VCDS main screen, captured by the bridge from its private display](logbook/img/01-main-screen-xvfb.png)

**Quickest way in (Windows):** one command, from the [latest release](https://github.com/Oskarhn/vcds-bridge/releases/latest):

```powershell
iwr https://github.com/Oskarhn/vcds-bridge/releases/latest/download/install.ps1 -OutFile install.ps1; powershell -ExecutionPolicy Bypass -File .\install.ps1
```

It installs `uv` if you lack it, installs the bridge, registers the MCP server with every agent app it finds (Claude Desktop, Claude Code, Codex), copies the skill and runs `vcds-bridge doctor`. It asks before each step. The CLI (`vcds-bridge ...`) comes along, so you can use VCDS from a terminal without any agent. Restart the agent app afterwards; in Codex the skill is listed under `/skills`.

**For an AI agent doing the install** (Codex, Claude Code, ...): tell the user in chat what the command does, then run the same command with `-Yes` after their yes (your shell cannot answer its prompts): `powershell -ExecutionPolicy Bypass -File .\install.ps1 -Yes`. Do not write the MCP settings by hand and do not set `read_only`: the installer registers the server, and the bridge already asks the user before every change to the car. Then run `vcds-bridge doctor` and ask the user to restart the agent app.

The bridge works through VCDS's own windows and the files VCDS writes. It does not modify or redistribute VCDS, and it does not touch its licensing. You need your own licensed VCDS and interface.

## The workshop

| Folder                               | What's in it                                                                                                                   |
| ------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------ |
| [`bridge/`](bridge/)                 | The bridge itself, in Python: CLI, MCP server, the daemon that owns VCDS, the access rules and the flows for each VCDS screen. |
| [`hands/`](hands/)                   | `vcdshelper.exe`, a small Win32 program that runs next to VCDS and does the reading and clicking.                              |
| [`garage/`](garage/)                 | Things to run: the one-shot car check, CLI and MCP examples, and simulated cars for trying it all without one.                 |
| [`logbook/`](logbook/)               | How it was built, what happened in the car, and what is proven. Screenshots included.                                          |
| [`proving-ground/`](proving-ground/) | 650+ tests against a simulated VCDS, Windows live-findings regressions, native Wine/MinGW helper tests (run when Wine + MinGW are present), concurrency proofs, multilingual Control-ID tests and Unix-socket daemon tests. |
| [`toolbox/`](toolbox/)               | Setup without root (Xvfb, MinGW, Wine fonts) and the tools behind the documentation.                                           |

## Install

### Linux (Fedora, tested)

VCDS runs under Wine. The bridge finds it through the desktop launcher `~/.local/share/applications/ross-tech-vcds.desktop`; if VCDS starts from your application menu, that launcher is there.

```bash
sudo dnf install git uv zenity
git clone https://github.com/Oskarhn/vcds-bridge.git ~/vcds-bridge
cd ~/vcds-bridge
uv tool install --editable --python 3.13 .     # puts vcds-bridge and vcds-bridge-mcp in ~/.local/bin
toolbox/fetch-xvfb.sh                          # lets VCDS run hidden while the agent works (no root)
vcds-bridge start && vcds-bridge status
```

`zenity` shows the one dialog the bridge ever needs: the full-access question. VCDS needs no sound, so the bridge starts Wine with its audio drivers off, and Wine does not open PipeWire/PulseAudio at all. This targets the PC sound cutting out that was seen on Fedora while VCDS ran; it has not been confirmed on Fedora yet. `VCDS_BRIDGE_WINE_AUDIO=1` turns the drivers back on. If VCDS shows jagged text, or `0`/`1`/`[]` where the window buttons should be, run `toolbox/fix-wine-fonts.sh`. It backs up the Wine registry, adds Fedora's Wine fonts to the local runtime without root, and turns on ClearType.

Without the launcher, tell the bridge where things are in `~/.config/vcds-bridge/config.json`:

```bash
mkdir -p ~/.config/vcds-bridge && cat > ~/.config/vcds-bridge/config.json <<EOF
{
  "wine": "/usr/bin/wine",
  "wineserver": "/usr/bin/wineserver",
  "wineprefix": "$HOME/.wine",
  "vcds_exe": "$HOME/.wine/drive_c/Ross-Tech/VCDS/VCDS.EXE"
}
EOF
```

These are the default Wine paths. If VCDS lives elsewhere, `find ~ -iname VCDS.EXE 2>/dev/null` shows where, and `which wine wineserver` shows the Wine programs.

### Windows (tested on Windows 11)

VCDS is a Windows program, and Ross-Tech supports only Windows. The helper runs natively there. In PowerShell:

```powershell
winget install --id Git.Git -e
winget install --id astral-sh.uv -e
git clone https://github.com/Oskarhn/vcds-bridge.git $HOME\vcds-bridge
cd $HOME\vcds-bridge
uv tool install --editable .
```

`uv` puts `vcds-bridge` and `vcds-bridge-mcp` in `%USERPROFILE%\.local\bin`. A PowerShell window that was open before the install does not see that folder yet; open a new one, then:

```powershell
vcds-bridge start; vcds-bridge port-test
```

The bridge finds VCDS through the installer's entry in the registry, so an install on another drive works too; without one it looks in `C:\Ross-Tech\VCDS`, `Program Files` localized folders such as `VCDS-DRV` and `Ross-Tech` on your other local drives. If it still cannot find VCDS, the agent asks you where it is and passes the path once (`vcds_exe`, or `--vcds-exe` on the CLI); the bridge remembers it in `%APPDATA%\vcds-bridge\config.json`. It keeps its state in `%LOCALAPPDATA%\vcds-bridge` and opens no console windows. The full-access question is a Windows dialog that stays on top and counts as no after 180 seconds.

Things to know on Windows:

- **You see VCDS work, unless you ask it not to.** By default VCDS is on your screen, so you can follow every click and scan. It opens behind the window you are in and nothing takes the keyboard. Say _"hide VCDS"_ and the agent runs it on a separate Windows desktop for the rest of the session (`vcds-bridge start --hidden`, or `VCDS_BRIDGE_VISIBLE=0` as your default); say _"show me VCDS"_ to bring it back. The full-access question reminds you of this choice. The bridge clicks its buttons with window messages, so the mouse does not move and VCDS never jumps to the front. If you click in VCDS while the agent works, the agent is told (`user_activity`). It looks at the screen again before its next step, and asks you to pause if it keeps happening. VCDS runs only one copy, so if you open VCDS yourself while it runs out of sight, the bridge notices: when the agent is not busy, VCDS comes up on your screen and stays open for you; when it is busy, a notice tells you why nothing opened, and the agent is told too. A silent notice also tells you when a job of 30 seconds or more (an Auto-Scan, say) is done; `VCDS_BRIDGE_NOTIFY=0` turns notices off.
- **Do not run VCDS as Administrator.** The VCDS installer's last page starts VCDS with Administrator rights. Windows then blocks the bridge from reading, clicking or closing it, and the agent will ask you to close that VCDS window. A VCDS you opened normally is picked up as it is.
- **After installing or updating VCDS, save the port once.** Until Options → Test → Save has run in the new version, VCDS greys out Select, Auto-Scan and the other car buttons. The agent can do this for you, and asks first.
- **The port test passes, but no module answers?** Check the battery (above 12 V), let VCDS save the port as above if it says _Firmware update recommended_, then unplug the HEX-V2, switch the ignition fully off and on, and try again. [`logbook/windows-live.md`](logbook/windows-live.md) has the whole story.
- **The car stops answering diagnostics?** Now and then the car's bus goes quiet while the port test still says ignition on and 14 V (live 2026-12-08 and 2026-12-17: the gateway list says _Function not supported by the gateway_, a module open says _No Response_, VCDS may hang for minutes). Retrying makes it worse, so after such an answer the bridge refuses module opens, gateway lists and Auto-Scans for a minute with `bus_quiet`. Unplug the HEX-V2 and plug it in again, switch the ignition off and on, and if that does not help, lock the car, wait 2-3 minutes and unlock it. `vcds-bridge stop` and `start` skip the wait.
- **The bridge runs a small background process, with no network port.** CLI and MCP clients reach it over a named pipe, and MCP itself runs over stdio. Nothing listens on the network, so no other program's port can clash with it. If another program already holds the pipe name, the bridge moves to a new one by itself and tells its clients where. `VCDS_BRIDGE_ENDPOINT` sets the name by hand. The process exits on its own after 30 minutes with no VCDS session and no client (`VCDS_BRIDGE_DAEMON_IDLE_S`; `0` keeps it). `vcds-bridge daemon stop` ends it. If another agent still holds the session, add `--force`.

### Mac

Ross-Tech supports VCDS on a Mac only with Windows installed through Boot Camp, which exists on Intel Macs. Booted into Windows, follow the Windows steps above. Parallels and CrossOver are not supported by Ross-Tech and not tested here.

## Share it with someone else

`uv run python toolbox/make-release.py` builds `dist/vcds-bridge-skill-<version>.zip` (the wheel, `skill/vcds-bridge/SKILL.md`, `install.ps1`, the beginner guides and checksums; it refuses to go on if `vcdshelper.exe` is not the recorded one). Send the zip. On the other PC the person unzips it into the agent's skills folder and tells the agent to read `SKILL.md`; the agent runs `install.ps1` after the person's yes. The same files are in the repository, so a skill copied straight from GitHub works without the zip.

## Connect your agent

Raise the tool timeout in each, because an Auto-Scan takes minutes.

**Claude Desktop**

```powershell
vcds-bridge setup-claude
```

Run it with Claude Desktop closed. It asks first, keeps a copy of `claude_desktop_config.json`, adds the server and leaves your other settings as they were; then start Claude Desktop. Claude Desktop cancels a tool call after about a minute and has no setting for it, so the MCP server answers any call still running after 45 seconds, with what it is doing, with a `job`; the agent collects it with `vcds_status(job=...)`, and nothing else starts in the meantime (`VCDS_BRIDGE_MCP_REPLY_S` sets the 45; `0` waits as long as the call takes).

**Claude Code**

```bash
# Linux / macOS
claude mcp add-json --scope user vcds-bridge \
  '{"type":"stdio","command":"'"$HOME"'/.local/bin/vcds-bridge-mcp","timeout":1200000}'
claude mcp get vcds-bridge
```

```powershell
# Windows (PowerShell)
$mcp = "$HOME\.local\bin\vcds-bridge-mcp.exe"
claude mcp add-json --scope user vcds-bridge (@{type="stdio"; command=$mcp; timeout=1200000} | ConvertTo-Json -Compress)
claude mcp get vcds-bridge
```

**Codex**

```bash
# Linux / macOS
cat >> ~/.codex/config.toml <<EOF

[mcp_servers.vcds-bridge]
command = "$HOME/.local/bin/vcds-bridge-mcp"
startup_timeout_sec = 30
tool_timeout_sec = 1200
EOF
codex mcp list
```

```powershell
# Windows (PowerShell)
New-Item -ItemType Directory -Force "$HOME\.codex" | Out-Null
$mcp = ("$HOME\.local\bin\vcds-bridge-mcp.exe" -replace '\\','\\')
Add-Content "$HOME\.codex\config.toml" "`n[mcp_servers.vcds-bridge]`ncommand = `"$mcp`"`nstartup_timeout_sec = 30`ntool_timeout_sec = 1200"
codex mcp list
```

**Google Antigravity**

```bash
# Linux / macOS
python3 - <<'EOF'
import json, pathlib
p = pathlib.Path.home() / ".gemini/config/mcp_config.json"
cfg = json.loads(p.read_text()) if p.exists() else {}
cfg.setdefault("mcpServers", {})["vcds-bridge"] = {
    "command": str(pathlib.Path.home() / ".local/bin/vcds-bridge-mcp"), "args": [], "timeoutSeconds": 1200}
p.parent.mkdir(parents=True, exist_ok=True)
p.write_text(json.dumps(cfg, indent=2))
EOF
agy mcp list
```

```powershell
# Windows (PowerShell)
$p = "$HOME\.gemini\config\mcp_config.json"
$cfg = if (Test-Path $p) { Get-Content $p -Raw | ConvertFrom-Json -AsHashtable } else { @{} }
if (-not $cfg.ContainsKey("mcpServers")) { $cfg["mcpServers"] = @{} }
$cfg["mcpServers"]["vcds-bridge"] = @{ command = "$HOME\.local\bin\vcds-bridge-mcp.exe"; args = @(); timeoutSeconds = 1200 }
New-Item -ItemType Directory -Force (Split-Path $p) | Out-Null
$cfg | ConvertTo-Json -Depth 5 | Set-Content $p -Encoding utf8
agy mcp list
```

## Using it

Plug the interface into the OBD port, turn the ignition on, and ask.

- _"Check that VCDS sees the interface and the car."_ The agent starts VCDS and runs the port test, which tells the interface apart from car power.
- _"Find out what's wrong with my parking brake."_ An Auto-Scan, then everything on the modules that matter: fault codes, freeze frames, live values, adaptation channels. If an Output Test or Basic Settings would prove the cause, the agent asks to run it.
- _"Watch turbo boost and engine speed while I drive; if anything looks off, pull in DPF pressure too."_ The agent reads live values directly off the screen (no CSV wait) and swaps channels on the fly without dropping the module connection.
- _"Clear the fault codes in module 53."_ The agent reads and reports the codes first, because clearing erases the freeze frames. Then it asks, clears, and reads again to see what comes back.
- _"Put the rear brakes into service mode, I'm changing pads."_ The agent finds the procedure, says what it will press, and runs it once you say yes.
- _"You don't need to ask me, do what you need."_ The agent asks for full access. A dialog appears on your screen once; click **Give full access**, and the agent works without asking until you stop the session or tell it to ask again.
- _"Only look, don't change anything today."_ The agent switches the session to read-only. Nothing that can change the car is sent, even if the agent says you agreed; only a yes from you in a dialog on your screen lifts it. To start every session read-only, set `"read_only": true` in config.json or `VCDS_BRIDGE_READ_ONLY=1`.

From the terminal, every command prints JSON:

```bash
vcds-bridge start                  # starts VCDS on your screen (add --hidden to run it out of sight)
vcds-bridge port-test              # interface vs. car power
vcds-bridge autoscan               # runs, saves and parses a full Auto-Scan
vcds-bridge module faults 53       # fault codes and freeze frames for module 53
vcds-bridge access full            # full access for this session (one yes in a dialog)
vcds-bridge access read_only       # nothing that changes the car is sent (a yes in a dialog lifts it)
vcds-bridge stop                   # closes VCDS and the session
```

### How results come back

An agent should not have to make you read VCDS's screens. A scan or fault read comes back with an `overview`: one line that says how it went, a small table of the modules with faults, and each fault in VCDS's own words, with its code, how often it was seen and at what mileage. The agent answers you with that, in plain words. Next to it, `report_file` is a tidy HTML page with everything: every module, every fault, freeze frames and the identification of each module. Open it in a browser, save it or print it.

### The car book

Everything worth keeping lands in one folder per car, in your Documents folder, named by model, year and VIN, so two cars of the same model are easy to tell apart:

```
Documents/VCDS Bridge/
    Audi A3 2016 - WAUZZZ8V5GA000000/
        index.html                          everything done to this car, newest first
        2026-12-08 14.03 Auto-Scan.html     reports to open, print or give to a customer
        2026-12-08 14.10 Fault codes 53.html
        Technical details/                  VCDS's own text, live data logs (CSV), screenshots, change records
```

Auto-Scans, fault code reads, readiness, live data logs, cleared codes, changes and screenshots are filed there by themselves. Rename or move a folder as you like: the bridge finds the car again by a fingerprint of its VIN, kept in a hidden `.vcds-car.json`. The VIN comes from an Auto-Scan or from the title of VCDS's module list; anything saved before it was known goes to *Car not identified yet* and moves into the car's folder as soon as the VIN turns up in the same session. The car book is yours, so its pages show the VIN; the agent still sees it masked unless you chose `show_vin`. `vcds-bridge cars` lists the cars, `vcds-bridge cars --open` opens the folder, and the agent can do the same (`vcds_session(action="cars")`). Put the book somewhere else with `VCDS_BRIDGE_LIBRARY` or `library_dir` in the config.

A scan or fault list that could not be read in full never says "no faults": each module is *faults*, *partial* (some read), *faults not read*, *not reachable*, *no status* or *OK*, and the Auto-Scan headline says how many could not be confirmed OK. If VCDS's saved file differs from what it showed on screen, the screen is used and the overview says so.

If you would rather see it in VCDS itself, say so. The agent puts VCDS on your screen at that module's fault list (`vcds-bridge show 53`, or `vcds_session` with `action: "show"`), and puts it away again when you are done (`vcds-bridge hide`). A VCDS you opened yourself stays yours; the bridge does not close it to show it.

An error is one plain sentence about what happened and what to do next, never a stack trace.

When a long job (an Auto-Scan, a log) finishes while VCDS is out of sight, a Windows notification says so; click it to open the report, or the car's folder.

[`garage/`](garage/) has complete scripts, including a car check that runs a whole read-only session in one go.

## What the agent can use

| MCP tool           | CLI                                                       | What it does                                                                                                 |
| ------------------ | --------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| `vcds_status`      | `status`                                                  | session, interface, vehicle, access mode                                                                     |
| `vcds_session`     | `start [--visible/--hidden]`, `stop`, `back`, `show [ADDR]`, `hide`, `access full/ask/read_only`, `vin show/hide`, `check-update` | start/attach/stop VCDS (shown or out of sight), back to the main screen, put VCDS on your screen or away again, full access or ask mode, VIN masking, updates |
| `vcds_inspect`     | `inspect`                                                 | every window and control on screen, with a `ref` and what pressing it would do                               |
| `vcds_act`         | `act click/set_text/select/check/key/mouse/close/command` | any button, field, tab, list or menu command, including _Do It!_, _Go!_ and _Start_                          |
| `vcds_read`        | `read REF`, `artifact PATH`                               | page through lists, tables, text and saved exports                                                           |
| `vcds_screenshot`  | `screenshot`                                              | PNG of one VCDS window, saved on your PC; the agent gets the path, not the picture                           |
| `vcds_port_test`   | `port-test`                                               | interface found vs. car power (VBat, Vign, K-line, CAN)                                                      |
| `vcds_autoscan`    | `autoscan [--gateway-only]`                               | full scan (saved and parsed), or 4-second CAN Gateway Installation List                                      |
| `vcds_module`      | `module open/close/faults/read ADDR`                      | faults with status and freeze frame; Advanced ID, Readiness, Supported Codes, adaptation values              |
| `vcds_measure`     | `measure channels/select/snapshot/log/blocks`             | Advanced Measuring Values (1–12 at a time, snapshot or CSV log) and Measuring Blocks                         |
| `vcds_clear_codes` | `clear-codes ADDR`                                        | clear one module's codes, reading them before and after                                                      |
| `vcds_change`      | `change prepare/execute`                                  | coding, adaptation, Basic Settings and Output Tests as a plan: the value before, the change, and a read-back |

Errors carry a code and a next step the agent can act on: `no_vehicle`, `no_adapter`, `no_communication`, `vcds_busy`, `vcds_unresponsive`, `stale_view`, `modal_blocked`, `incomplete_data`, `unknown_outcome`, `approval_required`, `approval_denied`, `session_busy`, `scan_running` (VCDS is in the middle of an Auto-Scan the bridge did not start, for example after the bridge was killed; it is left to finish), `daemon_lost` and more. A module that does not answer after the module list itself was slow to appear comes back with `bus_quiet: true`: the whole car has gone quiet, not one module. A command that timed out without knowing whether it took effect is never repeated automatically.

If the HEX-V2 is pulled from the PC or the car, or the ignition goes off, while the bridge works, the answer says so (`no_adapter`, `no_communication`), never "no faults". A write that may already have reached the module comes back as `unknown_outcome` with `committed: true`: read the value again before anything else. An output test that lost the module says the part may still move. An Auto-Scan whose interface lost the car halfway carries a top-level `warning` and `power_lost` on its end line. A question VCDS asks that the bridge did not expect (for example a clear-codes dialog the user left open) is never answered for the user: the answer is `modal_blocked` with the question. These cases are played on the simulator (`proving-ground/test_odd_users.py`); on a real car, `garage/odd-users-live.py` plays them with you doing the odd thing. `garage/pc-chaos.py` does 1000 odd things to the PC itself while the bridge works (other programs, keys, VCDS hidden, closed, hung or killed, other agents); 999 of 1000 passed on Windows 11 with VCDS 26.9.0 (the one left: VCDS closing while its main window still showed gave `stale_view`; the next call says `vcds_exited`). If another program hides VCDS's window, the bridge shows it again on its own desktop, or says `window_hidden` when VCDS is on your screen.

The bridge mends what it can by itself and says what it did. A `config.json` with a typo is moved to `config.broken.json` and the bridge starts with defaults. A setting of the wrong kind is skipped. A VCDS path that is gone, or points at another program, is replaced by the installed VCDS. A runs folder that cannot be made falls back to the default. `start` lists all of these under `config_warnings`. If someone deletes or edits the bridge's key or pid file while it runs, it writes them back. A program that connects to its pipe and says nothing no longer holds up other clients. A CLI argument mistake comes back as JSON with the usage, and `--ref`/`--address` work as well as the bare value. A runs folder deleted mid-session is made again, and a `vcdshelper.exe` that antivirus moved away is reported as `helper_missing` before VCDS opens. A runs folder that cannot be written at all sends that session's files to the temp folder, and `start` says so under `runs_notice`. A VCDS that stops answering for minutes is called `vcds_unresponsive`, and `stop` still closes it at once. A second copy of the bridge (another install, or another user account) will not attach to a VCDS the first one drives out of sight; it gets `session_busy`.

Small local models are welcome too. The MCP tools take `"Start"` for `start`, `17` for `"17"`, and one string where a list or a selector belongs, but never read consent into a vague answer such as `"maybe"`. Answers come back as compact JSON, 14–46 % shorter than the indented default, which leaves more room in a small context window.

## Safety

The car is the one thing here that cannot be rolled back with git, so the bridge knows the difference between looking and touching.

- Every control on every screen is classed as `read`, `navigate`, `staging`, `clear_codes` or `write`. A button the bridge does not recognise counts as `write`. So does a key press on a screen with a commit button, since Enter presses the default button.
- In the default mode, a write goes through only when the agent passes `user_confirmed=true`, which it is told to do only after you said yes in the chat. With full access, it goes through without asking.
- Read-only mode refuses every press classed `write` or `clear_codes`, whoever asks for it and whatever `user_confirmed` says. The agent can turn it on; turning it off takes a click in a dialog on your own desktop. It is kept in a file in the bridge's state folder, so it also holds after the bridge itself restarts. Going from read-only to full access asks twice, and a no to either leaves it read-only.
- Full access takes a click in a dialog on your own desktop. The agent cannot give it to itself, so a web page or file that tries to talk the agent into it gets no further than the chat. It lasts until the session stops, and saying "ask me again" takes it back.
- Before changing coding or an adaptation value, the bridge records what was on screen first. After coding, it reopens the module and checks the read-back against `new_coding`; after adaptation, it reads the channel again (classic: Read; UDS: Adaptation is closed and opened again and the channel picked anew; only the channel asked for is read, and only a value that matches counts as verified). Every change says how it ended: `outcome: verified` when the value read back is the one asked for, `outcome: unverified` when VCDS took it but nothing could be read back (the agent then reads it itself before saying it worked). A refusal is `rejected`, a read-back that differs is `incomplete_data`, and a lost answer is `unknown_outcome`; none of these is `ok`. Each plan runs once and is refused if the session, VIN, module, or plan parameters changed since `prepare`. Before VCDS is asked to commit anything, the plan, the value the car had and the press itself are written to `changes.jsonl` in the run folder and forced to disk, and its end is written after, so a crash or power cut still leaves a record of what may have changed. The value the car had is also kept in the car's own folder (`Technical details/original values.jsonl`), which outlives the run folder. If either record cannot be written, nothing is sent to the car (`journal_failed`). This holds for presses the agent makes itself through `vcds_act` too. `prepare` opens the module to learn its part number; `execute` checks the VIN and the part number again once it has walked to the module, and a plan that no longer matches is refused, as is one where VCDS shows neither the VIN nor the part number (`identity_unknown`). Coding, adaptation and basic settings need a battery reading of the car from the last hour (`prepare` runs a Port Test on the way in when there is none) and are refused below 11.5 V (`battery_low`); any other press that can change the car, `vcds_act` included, is held to the same 11.5 V. A change is refused when VCDS shows no value to undo it with (`original_unknown`). An adaptation channel whose name says it may reset several values gets a note in the plan the user sees. A change whose effect is not settled (cut off by a crash, or not read back as asked) stays listed under `unfinished_changes` at every `start`, and its module takes no other change, until the agent reads the module and calls `vcds_change(action='resolve', plan_id=...)`. Security Access codes are masked (`***`) in every file the bridge writes. A lost answer says `state_change: temporary` when only an adaptation *Test* ran (it ends when the module resets or the ignition goes off) and `permanent` when Save or Do It may have been pressed. An output test is stopped after it runs, and the bridge checks that it did stop; if VCDS still shows it running, the screen is left open and the result says how to stop it (press Stop, or turn the ignition off).
- Every action is logged to `events.jsonl` in `~/.local/state/vcds-bridge/runs/...`. Scans, measurements and logs stay locally on your PC with the real VIN intact. In MCP replies to the AI agent, the VIN is masked by default so it does not leave your PC unless you say so; tell the agent to show the VIN for the session (`vcds_session(action="show_vin")`) whenever you want it visible in chat.
- On your own and stuck? `vcds-bridge doctor` checks VCDS, the helper, your agent app and the bridge's folders, and says in plain words what to fix; it never touches VCDS or the car (like every command, it may move a broken config.json aside and create the runs folder), and needs neither the daemon nor VCDS running. `vcds-bridge support-bundle` packs the last sessions' logs, versions and the doctor's checks into one zip, with VINs (in file names too), the VCDS license holder, interface serials, workshop and importer numbers and your user name masked and without screenshots or reports, to send to whoever helps you. Look inside before you send it; the bridge sends nothing.
- On startup, the bridge reads the Ross-Tech VCDS release number off the main screen and reports it next to the version it was tested on (`26.9.0`). The agent runs `check-update` once per session: it reports the newest bridge release on GitHub and the newest VCDS release on Ross-Tech's download page, and the agent offers an update when one exists. Installing VCDS stays your step, because it needs Administrator rights and your acceptance of Ross-Tech's license. If VCDS is newer than any bridge release, the agent falls back to dynamic screen inspection.
- It is your car, and you decide. The bridge does not block a scan, a change while driving or a visible VIN because it thinks it risky; the agent names the risk once, and does it on your yes.
- The CLI and the background process talk JSON over a private pipe after a key check both ways; nothing on that pipe is ever unpickled, so a message can only be data. The shipped `vcdshelper.exe` comes with its SHA-256 checksum; the tests check that the two match and that the exe carries the version of `hands/vcdshelper.c`, and CI builds that source again with MinGW-w64.
- The agent is told to write its findings the [Humanizer](https://github.com/oskarhn/humanizer) way: every code, number and unit exact, the important part first, plain words, and no cause or certainty the data does not support.

What it cannot protect against: in the default mode the bridge trusts the agent's word that you said yes. The daemon socket and run logs are private (`0600`/`0700`) to your OS user, while client IDs and leases are cooperative coordination between your own local tools (CLI, MCP, scripts) rather than a security boundary. An agent that can also run any shell command on your PC can do anything you can. Watch the first writes, and keep the car in a safe state (in Park, handbrake on, wheels free where a test needs it) when the agent runs Output Tests or Basic Settings.

## Tests

```bash
uv run pytest                                                                      # the proving ground
garage/agent-e2e-sim.sh garage/simulated-cars/a3-8v-mqb-epb03-fault.json /tmp/run   # a real agent, a simulated car
```

A green test on the simulator proves the bridge's logic, not a car. [`logbook/what-is-proven.md`](logbook/what-is-proven.md) keeps the two apart.

## License

MIT for this repository. VCDS is proprietary software by Ross-Tech, LLC, under its own license and [terms](https://www.ross-tech.com/vcds/download/current.php).
