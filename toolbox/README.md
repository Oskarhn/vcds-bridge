# toolbox

Setup that needs no root, and the tools the logbook was made with.

| Tool | What it does |
| --- | --- |
| `fetch-xvfb.sh` | Unpacks Fedora's Xvfb into a user folder, so VCDS can run on a private, invisible display. |
| `fetch-toolchain.sh` | Unpacks MinGW-w64 into `.toolchain/` for building the helper in [`../hands/`](../hands/). |
| `fix-wine-fonts.sh` | Backs up the Wine registry, adds Fedora's Wine fonts to a local Wine runtime and turns on ClearType. Fixes jagged text and `0`/`1`/`[]` in place of window buttons. |
| `termshot.py` | Renders a command and its output as a terminal-style PNG, with the raw text saved beside it. Wayland does not let a program screenshot another window silently. |
| `mcp_probe.py` | Drives `vcds-bridge-mcp` over real stdio from a JSON script and logs time and response size per call. |
| `show_autoscan_perf.py` | Prints the redacted summary of the last live MCP Auto-Scan. |
