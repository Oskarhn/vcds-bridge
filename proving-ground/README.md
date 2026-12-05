# proving-ground

130 tests, run with `uv run pytest`. They drive the bridge against a simulated VCDS (`bridge/vcds_bridge/sim.py`) whose windows copy live 26.9.0: titles, control IDs, button labels, the order text arrives in. A pass proves the bridge's logic. It does not prove a car; [`../logbook/what-is-proven.md`](../logbook/what-is-proven.md) keeps those apart.

| File | What it puts the bridge through |
| --- | --- |
| `test_sim_flows.py` | Every flow end to end: port test, Auto-Scan, faults, measuring values, Measuring Blocks, adaptation, busy and unreachable modules. |
| `test_gate_attacks.py` | Attempts to reach a commit by other routes: a keystroke, a `WM_COMMAND`, closing a confirmation box, `set_text` on a button, acting on a window behind a modal, staging on a window nobody has classified. |
| `test_approvals.py` | Consent: no write without the user's yes, the agent pressing *Go!* itself after one, full access after one desktop yes and only for that session. Change plans run once, are void once the car or the values change, and read back. |
| `test_pacing.py` | The bridge's own waiting, on a virtual clock. Reads must wait on VCDS, not on fixed pauses, and must never cut a screen short. |
| `test_daemon_mcp.py` | The daemon with two clients, a dropped connection, the installed CLI, and MCP over real stdio. |
| `test_orphans.py` | A VCDS left behind by a dead daemon is found and cleaned up; one on your desktop is left alone. |
| `test_parsers.py` | VCDS text and CSV into data, against the files in `fixtures/`. |
