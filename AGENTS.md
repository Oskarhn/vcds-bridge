# vcds-bridge — Agent Guide

Local CLI + MCP bridge that lets AI agents drive Ross-Tech VCDS (Windows / Linux via Wine) through its Win32 UI and log files.

## Layout

- `bridge/vcds_bridge/` — Python package (`mcp_server.py`, `cli.py`, `daemon.py`, `bridge.py`, `session.py` (with `lifecycle.py` for start/stop and `procs.py` for processes), `flows.py` (facade over `nav.py`, `scan.py`, `measure.py`, `changes.py`), `report.py`, `screens.py`, `parsers.py`, `approval.py`, `updates.py`, `sim.py` + `sim_screens.py`).
- `hands/` — `vcdshelper.c` (Win32 helper compiled with `./hands/build.sh` to `bridge/vcds_bridge/bin/vcdshelper.exe`).
- `proving-ground/` — `pytest` suite (`uv run pytest -q`) against the built-in VCDS simulator (`sim.py`).
- `garage/` — Runnable scripts (`car-check.py`, CLI/MCP examples, simulated car scenarios).
- `logbook/` — Build log, live car test notes, and `what-is-proven.md` (strictly separates live car proof from simulator proof).
- `toolbox/` — Rootless setup scripts (`fetch-xvfb.sh`, `fix-wine-fonts.sh`, `map_vcds.py`).

## Commands

```bash
uv run pytest -q                                            # proving-ground tests on simulator
uvx ruff check bridge proving-ground garage toolbox --select F,E9,B
./hands/build.sh                                            # rebuild vcdshelper.exe after editing hands/vcdshelper.c
vcds-bridge start && vcds-bridge status && vcds-bridge stop # live smoke test (no car needed)
```

## Non-negotiable rules

- Never decompile, disassemble, or patch `VCDS.EXE` (Ross-Tech `License.rtf`). Drive VCDS strictly from the outside via Win32 controls and log files.
- Never commit real VINs, license serials, or owner names to Git (`test_no_real_vins_in_repo_fixtures_and_logbook` enforces this on `proving-ground/fixtures/` and `logbook/`).
- Every write/commit control fails closed until the user approves in chat (`user_confirmed=true`) or grants session-scoped `full_access` via the local desktop dialog (`zenity` on Linux, `MessageBoxW` on Windows).
- Keep MCP instructions and tool responses lean to minimize per-turn token usage.
