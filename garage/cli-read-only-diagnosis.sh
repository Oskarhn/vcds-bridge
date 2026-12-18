#!/usr/bin/env bash
# Read-only diagnosis from a shell: port test, Auto-Scan, then faults in one module.
# Usage: garage/cli-read-only-diagnosis.sh [ADDRESS]   (default 53, Parking Brake)
set -euo pipefail
addr="${1:-53}"
vcds-bridge start >/dev/null
vcds-bridge port-test | python3 -c 'import json,sys; d=json.load(sys.stdin); print("interface found:", d.get("interface_found"), "| OBD power:", d.get("obd_power"), "| ignition:", d.get("ignition_on"))'
vcds-bridge autoscan > autoscan.json || { cat autoscan.json; exit 1; }
python3 - <<'PY'
import json
d = json.load(open("autoscan.json"))
print("modules:", d.get("module_count"), "| faults:", d.get("fault_total"), "| report:", d.get("report_file"))
for a, m in sorted(d["modules"].items()):
    print(f"  {a} {m.get('name', ''):<24} faults={m.get('fault_count')} reachable={m.get('reachable', True)}")
PY
vcds-bridge module faults "$addr"
