#!/usr/bin/env python3
"""Print the redacted summary of the last live MCP Auto-Scan (perf/autoscan-live-body.json)."""
import json
from pathlib import Path

b = json.loads((Path.home() / ".local/state/vcds-bridge/perf/autoscan-live-body.json").read_text())
keys = ("ok", "source", "complete", "module_count", "fault_total", "export_matches_screen", "first_difference_line",
        "screen_lines", "export_scan_lines", "export_header_lines", "chassis")
print(json.dumps({k: b.get(k) for k in keys}, indent=1))
print("faults per module:", {a: m["fault_count"] for a, m in b["modules"].items() if m["fault_count"]})
print("unreachable:", [u.get("address") for u in b["unreachable"]])
