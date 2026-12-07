"""Drive vcds-bridge-mcp over real stdio with a JSON script of tool calls and log cost per call.

Usage: uv run python toolbox/mcp_probe.py script.json [label]
script.json: [{"tool": "vcds_inspect", "args": {...}, "expect": "ok" | "<error code>" | null, "repeat": 1}]
Each call is logged to ~/.local/state/vcds-bridge/perf/<label>-<time>.jsonl with wall time, response
chars and an approximate token count (chars/4; no local tokenizer). Exit code 1 if any expectation failed.
"""
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

import anyio
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

PERF = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "vcds-bridge" / "perf"


def _payload(res) -> tuple[dict | None, int]:
    if res.structured_content is not None:
        body = res.structured_content.get("result", res.structured_content)
        text = json.dumps(body, ensure_ascii=False)
        return (body if isinstance(body, dict) else None), len(text)
    text = "".join(getattr(c, "text", "") or getattr(c, "data", "") for c in res.content)
    try:
        return json.loads(text), len(text)
    except json.JSONDecodeError:
        return None, len(text)


REF = re.compile(r"^@(ref|id|win)\((.*)\)$")


async def _resolve(session, args: dict) -> dict:
    """Replace "@ref(screen=..,text=..)", "@id(..)" and "@win(screen)" with values from a fresh inspect."""
    if not any(isinstance(v, str) and REF.match(v) for v in args.values()):
        return args
    view, _ = _payload(await session.call_tool("vcds_inspect", {}))
    out = dict(args)
    for k, v in args.items():
        m = isinstance(v, str) and REF.match(v)
        if not m:
            continue
        what, spec = m.groups()
        want = dict(x.split("=", 1) for x in re.split(r",(?=\w+=)", spec) if "=" in x) or {"screen": spec}
        scr = next(s for s in view["screens"] if s["screen"] == want["screen"])
        if what == "win":
            out[k] = f"c{scr['hwnd']}"
            continue
        c = next(c for c in scr["controls"] if all(c.get(f) == want[f] for f in want if f != "screen"))
        out[k] = c["ref"] if what == "ref" else c["id"]
    return out


async def main(script: list[dict], label: str) -> int:
    PERF.mkdir(parents=True, exist_ok=True)
    out = PERF / f"{label}-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
    server = StdioServerParameters(command=shutil.which("vcds-bridge-mcp") or "vcds-bridge-mcp",
                                   env={**os.environ, "VCDS_BRIDGE_CLIENT": os.environ.get("VCDS_BRIDGE_CLIENT",
                                                                                             f"probe-{label}")})
    failed = 0
    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        t = time.perf_counter()
        init = await session.initialize()
        tools = await session.list_tools()
        schema = json.dumps([t.model_dump(exclude_none=True) for t in tools.tools])
        meta = {"event": "init", "ms": round((time.perf_counter() - t) * 1000, 1), "tools": len(tools.tools),
                "tools_chars": len(schema), "instructions_chars": len(init.instructions or "")}
        with out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(meta) + "\n")
        print(json.dumps(meta))
        for step in script:
            for _ in range(step.get("repeat", 1)):
                try:
                    args = await _resolve(session, step.get("args", {}))
                except (StopIteration, RuntimeError, KeyError, TypeError) as e:
                    failed += 1
                    print(f"FAIL could not resolve {step.get('args')}: {e!r}")
                    continue
                t = time.perf_counter()
                res = await session.call_tool(step["tool"], args)
                ms = round((time.perf_counter() - t) * 1000, 1)
                body, chars = _payload(res)
                if res.is_error:
                    got = "tool_error"
                elif body is None:  # image or plain text content
                    got = "ok"
                else:
                    got = "ok" if body.get("ok", True) else body.get("error", "error")
                exp = step.get("expect", "ok")
                passed = exp is None or exp == got
                failed += not passed
                rec = {"tool": step["tool"], "args": step.get("args", {}), "ms": ms, "chars": chars,
                       "tokens_est": chars // 4, "got": got, "expect": exp, "pass": passed,
                       "note": step.get("note"), "active": ((body or {}).get("now_active") or
                                                            (body or {}).get("active_screen") or {}).get("screen")}
                with out.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                print(("PASS " if passed else "FAIL ") + json.dumps({k: rec[k] for k in
                      ("tool", "got", "expect", "ms", "chars", "active", "note")}, ensure_ascii=False))
                if not passed and body:
                    print("     ", json.dumps(body, ensure_ascii=False)[:400])
    print(f"log: {out}  failed: {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    steps = json.loads(Path(sys.argv[1]).read_text())
    sys.exit(anyio.run(main, steps, sys.argv[2] if len(sys.argv) > 2 else "probe"))
