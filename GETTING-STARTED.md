# Getting started

This guide is for letting Claude read your car through VCDS, without knowing VCDS or programming. The technical description is in [README.md](README.md). [Norsk versjon](KOM-I-GANG.md).

## Fastest way: the release

Open PowerShell and paste this one line. It installs the bridge, connects it to Claude Desktop, Claude Code and Codex (whichever you have) and the skill, and asks before each step. Restart your agent app afterwards.

```powershell
iwr https://github.com/Oskarhn/vcds-bridge/releases/latest/download/install.ps1 -OutFile install.ps1; powershell -ExecutionPolicy Bypass -File .\install.ps1
```

Or, by hand, with the zip:

Got `vcds-bridge-skill-<version>.zip`? Unzip it into `C:\Users\<your name>\.claude\skills` (Claude Code) or `.codex\skills` (Codex), so you get a folder `vcds-bridge`. Tell your agent: **"Read SKILL.md in the vcds-bridge folder and set up the bridge."** It explains what it will do, asks first, then installs and connects everything. You only need VCDS, the interface and a car. The rest of this guide is the same path by hand.

## What you need

- A Windows PC with Ross-Tech VCDS installed.
- The VCDS interface (HEX-V2) and its USB cable.
- Claude Desktop, signed in.
- The `vcds-bridge` folder, from whoever gave you the bridge.

## First time: install the bridge

1. **VCDS:** Install VCDS as usual. On its last page the installer offers to start VCDS. Leave that unticked, or close that VCDS straight away: it runs as Administrator, and then the bridge cannot drive it.
2. **The bridge:** Open PowerShell and type one line at a time. Replace `C:\vcds-bridge` with where the folder is:

   ```powershell
   winget install --id astral-sh.uv -e
   ```

   Close PowerShell and open a new window, so it finds `uv`:

   ```powershell
   uv tool install C:\vcds-bridge
   ```

   (If you only have the zip and not the whole folder, skip this and the next two steps: run `install.ps1` from the unzipped folder, or let your agent do it.) Close PowerShell again and open a new window.
3. **Connect Claude:** Quit Claude Desktop completely first, from the icon by the clock as well. Then:

   ```powershell
   vcds-bridge setup-claude
   ```

   Answer `y`. The bridge keeps a copy of your Claude settings before it changes anything. Start Claude Desktop again.
4. **Check:**

   ```powershell
   vcds-bridge doctor
   ```

   Every line with `"ok": false` has a `fix` that says what to do.

## Every time

1. Engine off, ignition on. For long sessions, keep the car on a charger: the battery must be above 11.5 V before the bridge changes anything.
2. Plug the interface into the OBD port under the steering wheel. Plug the USB cable straight into the PC, with no hub.
3. Write to Claude: **"Check my car"**. The first time, Claude asks to use vcds-bridge's tools; say yes.

VCDS opens on your screen so you can follow along, but you do not need to click in it. An Auto-Scan takes 1–3 minutes.

The answer comes in the chat, in plain words. The full report goes to **Documents\VCDS Bridge\\<car model and year>**. That folder holds everything done to the car, newest first. Open the reports in a browser or print them; Claude can open the folder for you.

Other things to ask:

- "What do the fault codes mean?"
- "Show me live engine values."
- "Only look, don't change anything today." Nothing that changes the car can be sent until you click yes in a box on your screen.

## Changes to the car

Unless you gave it full access for the session in a box on your screen, Claude asks you every time before anything that can change the car: clearing fault codes, coding, adaptation and part tests. If you are unsure, say no or ask what it means. Reading never changes anything.

For part tests (Output Tests and Basic Settings), keep the car in P or neutral with the handbrake on, and keep hands out of the engine bay.

## Emergency stop

The surest way is to **turn the ignition off**. Everything talking to the car stops.

Other ways:

- Write **"stop"** to Claude. It ends the session and closes VCDS.
- Type `vcds-bridge daemon stop --force` in PowerShell. It does the same without Claude, even while Claude is busy. If VCDS is still open afterwards, close it yourself.

If a change was cut off halfway, the bridge remembers it. At the next start Claude says the change is unsettled, and that module is read before it can be changed again.

## When something does not work

| Claude says | Do this, in order |
|---|---|
| The interface is not found | 1) Push the USB cable firmly in at both ends, or try another USB port, with no hub. 2) Plug the interface into the OBD port with the ignition on, so its light is on. 3) Ask Claude to run the port test again. |
| The car does not answer | 1) Turn the ignition on. 2) Press the interface firmly into the OBD port. 3) Check the battery. 4) Unplug the interface, turn the ignition fully off for 10 seconds, then on again. |
| VCDS runs as Administrator | Close VCDS and let Claude start it. |
| Anything else | Run `vcds-bridge doctor` and do what its `fix` says. |

If you are stuck, run this in PowerShell:

```powershell
vcds-bridge support-bundle
```

It makes one zip file and prints where it is; send it to whoever helps you. VINs, serial numbers and your user name are masked, and there are no screenshots. Have a look inside before you send it. The bridge never sends anything itself.

## VIN and privacy

The reports in Documents show the car's VIN, because they are yours. In the chat with Claude the VIN is hidden unless you ask to see it.
