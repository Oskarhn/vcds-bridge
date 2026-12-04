#!/usr/bin/env bash
# Run a real Claude Code agent against the bridge's simulated backend.
# Usage: examples/agent-e2e-sim.sh SCENARIO.json OUT_DIR
set -euo pipefail
scenario="$(realpath "$1")"; out="$(realpath -m "$2")"; mkdir -p "$out"
state="$out/state"; mkdir -p "$state"
cat > "$out/mcp.json" <<JSON
{"mcpServers": {"vcds-bridge": {"type": "stdio", "command": "$HOME/.local/bin/vcds-bridge-mcp",
  "env": {"VCDS_BRIDGE_BACKEND": "sim", "VCDS_BRIDGE_SIM_SCENARIO": "$scenario", "VCDS_BRIDGE_PACE": "0",
          "XDG_STATE_HOME": "$state", "VCDS_BRIDGE_RUNS_DIR": "$out/runs"}}}}
JSON
cd "$out"
claude -p "Finn ut hva som er galt med parkeringsbremsen min." \
  --mcp-config "$out/mcp.json" --strict-mcp-config \
  --allowedTools "mcp__vcds-bridge__vcds_status,mcp__vcds-bridge__vcds_session,mcp__vcds-bridge__vcds_inspect,mcp__vcds-bridge__vcds_port_test,mcp__vcds-bridge__vcds_autoscan,mcp__vcds-bridge__vcds_module,mcp__vcds-bridge__vcds_measure,mcp__vcds-bridge__vcds_read,mcp__vcds-bridge__vcds_act" \
  --output-format stream-json --verbose --model sonnet > "$out/transcript.jsonl"
XDG_STATE_HOME="$state" VCDS_BRIDGE_BACKEND=sim "$HOME/.local/bin/vcds-bridge" daemon stop >/dev/null || true
python3 - "$out/transcript.jsonl" <<'PY'
import json, sys
calls, final = [], ""
for line in open(sys.argv[1]):
    m = json.loads(line)
    if m.get("type") == "assistant":
        for b in m["message"]["content"]:
            if b.get("type") == "tool_use":
                calls.append(f'{b["name"].split("__")[-1]}({json.dumps(b["input"], ensure_ascii=False)})')
    if m.get("type") == "result":
        final = m.get("result", "")
print("TOOL CALLS:"); [print("  ", c) for c in calls]
print("\nFINAL ANSWER:\n" + final)
PY
