# bridge

The Python side: one package, `vcds_bridge`, behind both commands (`vcds-bridge` and `vcds-bridge-mcp`).

A request travels down this list and the answer comes back up:

| Module | Its job |
| --- | --- |
| `mcp_server.py` | The MCP tools and the instructions an agent reads first. Redacts the VIN from every result. |
| `cli.py` | The JSON command line. |
| `daemon.py` | The one process that owns VCDS and the adapter. CLI and MCP processes are its clients. |
| `bridge.py` | One handler per operation, the lease, the access mode (ask or full), and which operations count as read-only. |
| `flows.py` | What a person would click, screen by screen: port test, Auto-Scan, fault codes, measuring values, adaptation, clearing codes, approved changes. Reads wait on what VCDS shows, not on fixed pauses. |
| `session.py` | One VCDS session: Wine or Xvfb, the VCDS process, snapshots of its windows, and the guard that stops a write without consent. |
| `screens.py` | Which screen a window is, and what each control on it does (`read` … `write`). An unknown button counts as a write. |
| `approval.py` | Change plans, and the desktop dialog that gives an agent full access for one session. |
| `parsers.py` | VCDS text and CSV into data: port test, fault blocks, Auto-Scan, logs. VIN redaction. |
| `helper.py` | Talks JSON lines to `vcdshelper.exe` (see [`../hands/`](../hands/)). |
| `config.py` | Finds Wine, the prefix and `VCDS.EXE`, and holds `VCDS_BRIDGE_PACE`. |
| `errors.py` | Error codes, each with a next step an agent can act on. |
| `imaging.py` | The helper's bitmaps to PNG, standard library only. |
| `sim.py` | A simulated VCDS shaped after live 26.9.0 windows, for [`../proving-ground/`](../proving-ground/) and the [`../garage/`](../garage/) dry runs. Proves the bridge, not a car. |

`bin/vcdshelper.exe` is the built helper, shipped inside the package.
