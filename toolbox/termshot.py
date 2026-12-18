#!/usr/bin/env python3
"""Run a shell command, keep its exact output, and render it as a terminal-style PNG.

Wayland blocks silent screen grabs of other windows, so process screenshots
of the terminal are rendered from the captured output instead. The .txt next
to each .png is the unedited transcript.

usage: termshot.py OUT_STEM -- COMMAND...      (runs COMMAND via bash -c)
       termshot.py OUT_STEM --from FILE TITLE  (renders an existing transcript)
"""
import subprocess
import sys
import textwrap
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONTS = ("/usr/share/fonts/google-noto-vf/NotoSansMono[wght].ttf", r"C:\Windows\Fonts\consola.ttf",
         r"C:\Windows\Fonts\cour.ttf")
SHELL = __import__("os").environ.get("TERMSHOT_SHELL") or ("PowerShell, Windows 11" if sys.platform == "win32" else "bash, Fedora 45")
BG, FG, PROMPT, DIM = (30, 32, 36), (220, 223, 228), (120, 200, 120), (130, 135, 145)
MAX_LINES, WIDTH_CHARS = 60, 120


def render(title: str, body: str, png: Path) -> None:
    font = ImageFont.truetype(next(f for f in FONTS if Path(f).exists()), 15)
    lines = []
    for raw in body.splitlines():
        lines.extend(textwrap.wrap(raw, WIDTH_CHARS, replace_whitespace=False, drop_whitespace=False) or [""])
    if len(lines) > MAX_LINES:
        cut = len(lines) - MAX_LINES
        lines = lines[: MAX_LINES - 8] + [f"... ({cut} lines omitted, see .txt) ..."] + lines[-7:]
    ch_w = font.getlength("M")
    line_h = 20
    w = int(ch_w * WIDTH_CHARS) + 40
    h = line_h * (len(lines) + 3) + 50
    img = Image.new("RGB", (w, h), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w, 30], fill=(48, 50, 56))
    for i, col in enumerate([(237, 106, 94), (245, 191, 79), (98, 197, 84)]):
        d.ellipse([12 + i * 20, 9, 24 + i * 20, 21], fill=col)
    d.text((80, 6), title, font=font, fill=DIM)
    y = 42
    for ln in lines:
        d.text((20, y), ln, font=font, fill=PROMPT if ln.startswith("$ ") else FG)
        y += line_h
    d.text((20, h - 28), f"captured {time.strftime('%Y-%m-%d %H:%M')} - {SHELL}", font=font, fill=DIM)
    img.save(png)


def main() -> None:
    stem = Path(sys.argv[1])
    stem.parent.mkdir(parents=True, exist_ok=True)
    if sys.argv[2] == "--from":
        body = Path(sys.argv[3]).read_text(encoding="utf-8")
        title = sys.argv[4] if len(sys.argv) > 4 else stem.name
    else:
        cmd = " ".join(sys.argv[3:])
        r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True)
        body = f"$ {cmd}\n{r.stdout}{r.stderr}"
        if r.returncode:
            body += f"[exit {r.returncode}]\n"
        title = "bash - vcds-bridge"
        print(r.stdout, end="")
        print(r.stderr, end="", file=sys.stderr)
    stem.with_suffix(".txt").write_text(body, encoding="utf-8")
    render(title, body, stem.with_suffix(".png"))


if __name__ == "__main__":
    main()
