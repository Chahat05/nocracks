"""Render docs/demo.gif from REAL output: runs each command in docs/demo.sh from the repo root against a fresh
synthetic world, captures what it prints, and draws terminal frames with Pillow. Nothing in the GIF is typed by hand.

    python docs/make_gif.py            # needs: pip install pillow
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).parent
ROOT = HERE.parent
COLS, ROWS = 118, 22
FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
SIZE, LH, PAD, CAP = 15, 19, 14, 34
BG, FG, DIM = (13, 17, 23), (201, 209, 217), (139, 148, 158)
GREEN, BLUE, RED, YELLOW, WHITE = (63, 185, 80), (121, 192, 255), (255, 123, 114), (210, 168, 92), (240, 246, 252)

font = ImageFont.truetype(FONT_PATH, SIZE)
bold = ImageFont.truetype(FONT_PATH.replace("SansMono.ttf", "SansMono-Bold.ttf"), SIZE)
CW = font.getbbox("M")[2]
W, H = PAD * 2 + CW * COLS, 22 + CAP + PAD * 2 + LH * ROWS

TOKEN = re.compile(r"(stale_feed|tz_shift|schema_drift|volume_drop|duplicate_batch|careful:|never_scheduled|"
                   r"unknown_feed_issue|cancelled_not_rebooked|blocks:|<- app still says scheduled|R\d{7}|\bseen\b|\bbooked\b)")


def colorize(line: str):
    if line.startswith("$ "):
        return [("$ ", GREEN, bold), (line[2:], WHITE, bold)]
    base = WHITE if line and not line.startswith(" ") else FG
    out, pos = [], 0
    for m in TOKEN.finditer(line):
        if m.start() > pos:
            out.append((line[pos:m.start()], base, font))
        t = m.group(0)
        color = (BLUE if t.startswith("R0") else
                 RED if t in ("stale_feed", "tz_shift", "schema_drift", "volume_drop", "duplicate_batch", "careful:", "never_scheduled") else
                 YELLOW if t in ("unknown_feed_issue", "cancelled_not_rebooked", "blocks:") or t.startswith("<-") else
                 GREEN if t in ("seen", "booked") else WHITE)
        out.append((t, color, font if color == BLUE else bold))
        pos = m.end()
    out.append((line[pos:], base, font))
    return out


def frame(caption: str, lines: list[str], cursor: bool = False) -> Image.Image:
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, W, 22], fill=(22, 27, 34))
    for i, c in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        d.ellipse([10 + i * 18, 6, 20 + i * 18, 16], fill=c)
    d.text((W // 2 - 70, 3), "nocracks demo", fill=DIM, font=font)
    d.rectangle([0, 22, W, 22 + CAP], fill=(31, 41, 55))
    d.text((PAD, 22 + 8), caption, fill=YELLOW, font=bold)
    view = lines[:ROWS]
    for r, line in enumerate(view):
        x, y = PAD, 22 + CAP + PAD + r * LH
        for text, color, f in colorize(line[:COLS]):
            d.text((x, y), text, fill=color, font=f)
            x += CW * len(text)
        if cursor and r == len(view) - 1:
            d.rectangle([x, y + 2, x + CW - 1, y + LH - 2], fill=FG)
    return img


def run(cmd: str, home: str) -> list[str]:
    env = {**os.environ, "COLUMNS": str(COLS), "PYTHONPATH": str(ROOT / "src")}
    cmd = cmd.replace("worlds/demo", home)
    p = subprocess.run([sys.executable, "-m", "nocracks.cli", *shlex.split(cmd)[1:]], cwd=ROOT, capture_output=True, text=True, env=env)
    return (p.stdout + p.stderr).rstrip("\n").splitlines()


def main(out: Path = HERE / "demo.gif") -> None:
    steps = [l.split(" | ", 1) for l in (HERE / "demo.sh").read_text().splitlines() if l.strip() and not l.startswith("#")]
    hold = {"demo": 2500, "run": 6000, "feeds": 9000, "lost": 8000, "why": 9000}
    frames, durations = [], []
    with tempfile.TemporaryDirectory() as tmp:
        for cap, cmd in steps:
            for i in range(0, len(cmd) + 1, 4):
                frames.append(frame(cap, ["$ " + cmd[:i]], cursor=True))
                durations.append(40)
            output = run(cmd, tmp)
            frames.append(frame(cap, ["$ " + cmd, ""] + output))
            key = cmd.split()[1] + ("-" + cmd.split()[-1] if cmd.split()[1] == "why" else "")
            durations.append(hold.get(cmd.split()[1], 3000))
            frames[-1].save(HERE / f"frame-{key}.png")
    pal = [f.convert("P", palette=Image.ADAPTIVE, colors=32) for f in frames]
    pal[0].save(out, save_all=True, append_images=pal[1:], duration=durations, loop=0, optimize=True, disposal=1)
    print(f"wrote {out} ({out.stat().st_size // 1024} KB, {len(frames)} frames)")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "demo.gif")
