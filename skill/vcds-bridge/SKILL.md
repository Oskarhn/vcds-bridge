---
name: vcds-bridge
description: Diagnose a VW/Audi/Seat/Skoda car with the user's Ross-Tech VCDS on this Windows PC. Use when the user wants fault codes read, an Auto-Scan, live data, or help understanding a warning light, and VCDS plus a HEX-V2/HEX-NET interface are available. Installs and connects the vcds-bridge MCP server first if it is missing.
---

# vcds-bridge

vcds-bridge lets you drive the real Ross-Tech VCDS on this PC through its own windows, so the user never has to click in VCDS. Reading never changes the car. Anything that changes the car needs the user's yes in chat.

Answer in the user's language. Keep it plain: the user is probably not a mechanic.

## 1. Is it installed?

Run `vcds-bridge doctor` in a shell. If the command is not found, install from this folder (it holds the wheel and the installer):

```powershell
powershell -ExecutionPolicy Bypass -File "<this folder>\install.ps1" -Yes
```

With no wheel in the folder (the skill was copied straight from GitHub) it downloads the bridge from GitHub instead (`-Source <zip url>` to change that). Without the skill folder at all, fetch the latest release's installer: `iwr https://github.com/Oskarhn/vcds-bridge/releases/latest/download/install.ps1 -OutFile install.ps1`. Never register the MCP server by hand and never set `read_only`: the installer does the first, and the bridge asks the user before every change by itself. First tell the user in chat what it does: installs `uv` if missing, installs the bridge, registers the MCP server with this agent app (and Claude Desktop/Codex if found), checks everything. Run the command above only after their yes: `-Yes` is there because your shell cannot answer its prompts. Then run `vcds-bridge doctor` again, and tell the user to restart this agent app. Every line with `"ok": false` has a `fix`; do what it says, or tell the user the one thing they must do. Common ones:

- VCDS missing: the user installs it from ross-tech.com (the installer's last page offers to start VCDS: decline it, VCDS must not run as Administrator).
- "Agent app set up" false: this agent app is not registered. Run `vcds-bridge setup-claude --app desktop|claude-code|codex` (add `--yes` after the user's yes), then restart this agent app so the `vcds_*` tools show up. Do not ignore it.

If `vcds-bridge` is not found right after installing (the shell's PATH is older than the install), call it by full path: `& "$(uv tool dir --bin)\vcds-bridge.exe"`. If the `vcds_*` tools are not available after a restart, you can still use the CLI the same way: `vcds-bridge start`, `vcds-bridge autoscan`, `vcds-bridge module faults 01`. Every command prints JSON.

## 2. Check the car

1. Ask the user to put the interface in the OBD port (under the steering wheel), the USB cable straight into the PC (no hub), and the ignition on. Engine off is fine for reading; a charger is wise for long sessions.
2. `vcds_session(action="start")`, then `vcds_autoscan`. It takes 1-3 minutes; if a call is still running you get a `job` back: collect it with `vcds_status(job=...)` and do not start anything else meanwhile.
3. Explain the result: verdict first, then each fault with its exact code, what the part does, likely causes in order, and what needs a physical check. Do not invent causes or certainty. Say plainly that you do not know when you do not.
4. The full report is saved in the user's `Documents\VCDS Bridge` folder; tell them where.

The MCP server's own instructions cover the rest (live data, per-module reads, the VIN is masked by default). Follow them.

## 3. Rules that matter

- **Tell the user once, early:** "I ask before every change to your car. Say 'full access' and I will work without asking until you stop me." Do not wait for them to find out.

- **Never write to the car without a yes in chat.** Coding, adaptations, Basic Settings, Output Tests and clearing codes are writes. Say what, which module, why, and what it undoes; only then pass `user_confirmed=true`. Never claim a yes the user did not give.
- **Do not write while the car moves.** The bridge refuses writes below 11.5 V and clearing codes too; it warns under 12.0 V. A charger is wise.
- **Writes go in two steps:** `vcds_change(action="prepare", ...)` returns a plan, you show it to the user in plain words, and after their yes `vcds_change(action="execute", plan_id=..., user_confirmed=true)`. If a change ends `unknown_outcome` or `unsettled_change`: read the module, tell the user what it holds now, then `vcds_change(action="resolve", plan_id=...)`.
- **A call still running** returns `{still_running, job}`: wait, then `vcds_status(job=...)`. Do not start another call meanwhile.
- The CLI fallback has none of the MCP instructions and does not mask the VIN for you: mask it before you show or write it anywhere.
- **If the car stops answering** (`bus_quiet`, `no_vehicle` right after it worked, `vcds_unresponsive`): stop. Do not retry in a loop; every retry loads the car's bus. Tell the user to switch the ignition off, unplug and replug the interface, wait 2-3 minutes with the car locked, then try once. If it stays silent, the car (gateway/bus) needs a workshop, not more tries.
- **ABS (03) and the parking brake (53) often do not answer while the car is moving.** Ask the user to stop, or use the Auto-Scan result.
- **Emergency stop:** switching the ignition off stops everything. Or `vcds-bridge daemon stop --force`.
- Never post a VIN, licence number or owner name anywhere. Never try to decompile or patch VCDS.

## 4. If something is wrong with the bridge itself

`vcds-bridge support-bundle` makes one zip of versions and recent logs (VINs and serials removed). Ask the user to send that to whoever gave them the bridge.
