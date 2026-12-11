# garage

Things to run, with a car or without one.

| File | What it does |
| --- | --- |
| `car-check.py` | A whole read-only car session in one go, no agent needed. Port test, Auto-Scan, faults on 53, 01 and 03 read twice and compared with the Auto-Scan, Advanced ID, the adaptation channels on 53, and channels 20 and 21 before and after you operate the parking brake once. Every step is timed. The report, VIN-redacted, stays in `~/.local/state/vcds-bridge/`. |
| `car-stress.py` | Read-only stress loops for a car on a charger: 100 module opens, 50 fault reads, 10 Auto-Scans, 30 minutes of live data and show/hide, each answer compared with the first and every call timed. Stops a loop at its first wrong answer. Report under `car-stress/` in the state folder. |
| `cli-read-only-diagnosis.sh` | Port test, Auto-Scan and one module's faults from the shell. |
| `mcp_client.py` | The smallest MCP client: start the server over stdio, list the tools, read the status. |
| `agent-e2e-sim.sh` | A real Claude Code agent diagnosing a simulated car through MCP, with every write tool forbidden. |
| `odd-users-live.py` | The 100 odd-user cases (cable out, ignition off, clicks) in a real car: it says when to do the odd thing and judges the answer by what the car holds afterwards. |
| `pc-chaos.py` | 1000 odd things on the PC while the bridge drives the real VCDS (no car needed): other programs, keys, clicks, the clipboard, VCDS hidden, closed, hung or killed, other agents. Disturbances in `pc_chaos.py`. It kills and hangs VCDS, so it needs `--yes`. |
| `simulated-cars/` | Four cars for the simulator: an A3 8V (MQB, parking brake on 03 with a fault), and an A4 B8 with a parking-brake fault, with no answer from 53, and with no faults at all. |

Try any of them without a car by setting `VCDS_BRIDGE_BACKEND=sim`, and pick a car with `VCDS_BRIDGE_SIM_SCENARIO=garage/simulated-cars/<car>.json`.

```bash
uv run python garage/car-check.py                  # in the car, ignition on
VCDS_BRIDGE_BACKEND=sim uv run python garage/car-check.py --no-brake   # at the desk
```
