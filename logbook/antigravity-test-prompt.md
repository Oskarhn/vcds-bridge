# Prompt for Antigravity: test the whole vcds-bridge skill

Paste everything below the line into Antigravity, in a fresh session with this repo as the workspace.

---

You are reviewing and testing **vcds-bridge**, a skill and local bridge that lets an AI agent (Claude, Codex, you) drive Ross-Tech VCDS on a Windows PC to diagnose a car. The repo is private. Your job is to find what is wrong, not to fix it: **change no file in the repo**. Write your report to `antigravity-report.md` outside the repo (your scratch folder), and tell me the path.

## What this is (read first)

- `skill/vcds-bridge/SKILL.md` + `install.ps1`: the skill an agent loads. It installs the bridge and tells the agent how to use it safely.
- `bridge/vcds_bridge/`: the Python package (CLI `vcds-bridge`, MCP server `vcds-bridge-mcp`, a daemon, a simulator `sim.py`/`sim_screens.py`).
- `hands/vcdshelper.c`: the Win32 helper that drives VCDS from the outside.
- `proving-ground/`: pytest suite against the built-in simulator. `garage/`: runnable scripts. `logbook/`: build log; `logbook/what-is-proven.md` separates live-car proof from simulator proof.
- `toolbox/make-release.py` builds `dist/vcds-bridge-skill-<version>.zip`, the file that is sent to another PC.
- `AGENTS.md` has the project's non-negotiable rules. Read it.

Design goals, in priority order: **every VCDS function works; fast and without misclicks; few tokens (lean MCP instructions and tool replies); code no more complex than it must be; user-friendly for someone who is not a mechanic or programmer.** Writes to the car must fail closed until the user says yes in chat.

## Hard limits for you

- **No car, no VCDS, no interface is connected.** Never start VCDS or touch a real adapter. Use only the simulator (`VCDS_BRIDGE_BACKEND=sim`), and stop any sim daemon you start (`VCDS_BRIDGE_BACKEND=sim vcds-bridge stop`, then `... daemon stop`).
- Do not commit, push, or edit repo files. Do not publish anything. Do not install anything outside a temp folder; for the install test use a temp home (`USERPROFILE`, `UV_TOOL_DIR`, `UV_TOOL_BIN_DIR` set to temp folders).
- Never write a real VIN, licence key, serial or owner name into your report. The simulator VIN `WAUZZZ8K0AA000000` is a placeholder. If you find anything that looks real in the repo or git history, report the file and line, not the value.
- Do not decompile or patch `VCDS.EXE` (Ross-Tech licence).

## What to do

1. **Read every source file**, line by line: `bridge/vcds_bridge/*.py`, `hands/vcdshelper.c`, `skill/`, `toolbox/`, `garage/`, the tests. Note bugs, unsafe paths, dead code, needless complexity, and anything over 800 lines per file.
2. **Run the checks** (Windows, from the repo root):
   - `uv run pytest -q -p no:cacheprovider` (expect all pass, a few skipped)
   - `uvx ruff check bridge proving-ground garage toolbox --select F,E9,B`
   Report any failure with the full output. Run the suite twice and report flaky tests.
3. **Test the release as another PC would get it:** run `uv run python toolbox/make-release.py`, unzip `dist/vcds-bridge-skill-*.zip` into a temp folder, check `SHA256SUMS`, then run `install.ps1 -Yes -Agent codex` with the temp home in **both** Windows PowerShell 5.1 (`powershell.exe`) and `pwsh`. Confirm: the bridge installs, the codex config gets one `[mcp_servers.vcds-bridge]` table (and not two on a second run), the skill is copied, `vcds-bridge doctor` runs. Try the failure paths: no wheel next to the script, `uv` missing, an answer of "n".
4. **Read `SKILL.md` as the agent that will follow it.** Is every command in it real (`vcds-bridge --help`, each subcommand)? Is anything missing that a first-time agent needs? Is anything wrong or unsafe? Would a weaker model follow it correctly?
5. **Exercise the bridge on the simulator** through the CLI and the MCP server (stdio; `garage/` and `toolbox/mcp_probe.py` show how): start, autoscan, module faults/read, measure, port-test, the quiet-bus pause (`bus_quiet`), the long-call job flow (`still_running` then `vcds_status(job=...)`), `stop`. Try bad input and odd order of calls.
6. **Try to break the write gate.** Every write or commit (coding, adaptation, Basic Settings, Output Tests, clear codes, Do It!/Go!/Start/Save) must be refused unless `user_confirmed=true` or session `full_access`. Look for any path, argument shape, alias, race, retry, or error recovery that sends a write without it, or that claims a verified outcome that was not read back. Also check: battery under 11.8 V, an unsettled earlier change, a read-only mode.
7. **Token efficiency.** Measure the size of the MCP `instructions`, the tool schemas, and typical tool replies (autoscan, module faults, measure log). Find replies that carry data the agent does not need, and say what could be cut without losing meaning or safety.
8. **Privacy.** Search the repo and `git log -p` for real VINs (17 characters, not the placeholder), `H..-......` style serials, "WSC 0015", owner names, absolute personal paths.
9. **Docs vs code.** `README.md`, `KOM-I-GANG.md` (Norwegian), `GETTING-STARTED.md`: do the commands and claims match the code? Are the Norwegian and English guides in step?

## Report format

A markdown file, in English, with:

- A one-paragraph verdict: is this ready to hand to a friend who is not technical? What is the single worst risk?
- A table of findings, most severe first: `ID | severity (critical/high/medium/low) | file:line | what is wrong | how to reproduce | suggested fix`. Critical means: a write without consent, a wrong value reported as true, data loss, a leaked identifier, or an install that breaks the user's other settings.
- What you checked and found clean (so I know what was covered), with the commands you ran and their results.
- What you could not test and why (everything that needs the real car or the real VCDS).

Be specific and reproducible. Do not pad. If you are unsure whether something is a bug, say so and say what would settle it.
