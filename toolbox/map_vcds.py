"""Map every VCDS screen that opens without a car: each window, button, field, tab and menu item, with what
the bridge thinks it does, plus a screenshot. Uses VCDS the normal way through the helper; nothing in
VCDS.EXE is read or changed.

Run with no car connected:  uv run python toolbox/map_vcds.py [OUT_DIR]   (default ~/.local/state/vcds-bridge/vcds-map)
The output stays on this PC: VINs and the license holder are redacted from the JSON, and the About screen
(serial number, owner) gets no screenshot.
Only buttons the bridge classes as read or navigate are pressed. Module buttons (they would try to reach a
car) and Exit are recorded but not pressed.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from vcds_bridge import flows
from vcds_bridge.bridge import Bridge
from vcds_bridge.config import state_dir
from vcds_bridge.errors import BridgeError
from vcds_bridge.parsers import redact_vins
from vcds_bridge.screens import control_risk

SKIP = re.compile(r"^(exit|quit|[0-9A-F]{2}[ -].+)$", re.I)  # leaving VCDS, or a module button
MAX_DEPTH = 3


def describe(sess, scr) -> dict:
    controls = []
    for c in scr.controls:
        if not c.visible or c.kind == "static" and not c.text.strip():
            continue
        controls.append({"kind": c.kind, "label": c.label, "id": c.id, "enabled": c.enabled,
                         "risk": control_risk(scr, c), **({"context": c.context} if c.context else {})})
    try:
        menu = sess.call("menu", hwnd=scr.hwnd).get("items", [])
    except BridgeError:
        menu = []
    return {"title": scr.title, "screen": scr.screen_id, "risk": scr.risk, "controls": controls, "menu": menu}


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else state_dir() / "vcds-map"
    out.mkdir(parents=True, exist_ok=True)
    b = Bridge()
    b.handle("start", {})
    sess = b.session
    seen: dict[str, dict] = {}

    def record(scr, path: list[str]) -> bool:
        key = f"{scr.screen_id}|{scr.title}|{path[-1] if path and path[-1].startswith('tab ') else ''}"
        if key in seen:
            return False
        n = len(seen)
        d = redact_vins(describe(sess, scr) | {"reached_by": path})
        shot = sess.capture(scr.hwnd, name=f"map-{n:02d}") if scr.screen_id != "about" else {}
        if shot.get("path"):
            png = out / f"{n:02d}-{scr.screen_id}.png"
            png.write_bytes(Path(shot["path"]).read_bytes())
            d["image"] = png.name
        (out / f"{n:02d}-{scr.screen_id}.json").write_text(json.dumps(d, indent=1, ensure_ascii=False))
        seen[key] = d
        print(f"{n:02d} {scr.screen_id:<18} {len(d['controls']):3} controls  {' > '.join(path) or 'start'}")
        return True

    def explore(path: list[str]) -> None:
        sess.snapshot()
        scr = sess.active()
        if scr is None or not record(scr, path) or len(path) >= MAX_DEPTH:
            return
        tabs = [c for c in scr.controls if c.kind == "tab" and c.visible]
        for tab in tabs:  # each tab shows its own set of buttons
            for i, name in enumerate(tab.extra.get("tabs") or []):
                try:
                    sess.act("select", tab.ref, index=i, fresh=True)
                    sess.snapshot()
                    record(sess.active(), [*path, f"tab {name}"])
                except BridgeError as e:
                    print("   tab", name, e.code)
        pressable = [c.label for c in scr.controls if c.kind == "push" and c.visible and c.enabled
                     and control_risk(scr, c) in ("read", "navigate") and c.label and not SKIP.match(c.label)]
        for label in pressable:
            try:
                flows.go_main(sess, fresh=True)
                for step in path:  # walk back to this screen
                    if not step.startswith("tab "):
                        sess.press(step, fresh=False)
                sess.snapshot()
                if sess.active() is None or sess.active().title != scr.title:
                    continue
                sess.press(label, fresh=True, settle=1.0)
                explore([*path, label])
            except BridgeError as e:
                print(f"   {' > '.join([*path, label])}: {e.code}")
    try:
        flows.go_main(sess, fresh=True)
        explore([])
    finally:
        try:
            flows.go_main(sess, fresh=True)
        finally:
            b.handle("stop", {})
    (out / "index.json").write_text(json.dumps(list(seen.values()), indent=1, ensure_ascii=False))
    print(f"{len(seen)} screens -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
