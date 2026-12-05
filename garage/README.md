# garage

Things to run, with a car or without one.

| File | What it does |
| --- | --- |
| `car-check.py` | A whole read-only car session in one go, no agent needed. Port test, Auto-Scan, faults on 53, 01 and 03 read twice and compared with the Auto-Scan, Advanced ID, the adaptation channels on 53, and channels 20 and 21 before and after you operate the parking brake once. Every step is timed. The report, VIN-redacted, stays in `~/.local/state/vcds-bridge/`. |
| `cli-read-only-diagnosis.sh` | Port test, Auto-Scan and one module's faults from the shell. |
| `mcp_client.py` | The smallest MCP client: start the server over stdio, list the tools, read the status. |
| `agent-e2e-sim.sh` | A real Claude Code agent diagnosing a simulated car through MCP, with every write tool forbidden. |
| `simulated-cars/` | Four cars for the simulator: an A3 8V (MQB, parking brake on 03 with a fault), and an A4 B8 with a parking-brake fault, with no answer from 53, and with no faults at all. |

Try any of them without a car by setting `VCDS_BRIDGE_BACKEND=sim`, and pick a car with `VCDS_BRIDGE_SIM_SCENARIO=garage/simulated-cars/<car>.json`.

```bash
uv run python garage/car-check.py                  # in the car, ignition on
VCDS_BRIDGE_BACKEND=sim uv run python garage/car-check.py --no-brake   # at the desk
```
