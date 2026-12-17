"""Render ``docs/demo.gif`` from the live output of ``python -m bench.demo``.

The script actually executes the deterministic gateway demo, captures its
stdout, and draws a terminal-style animated GIF. Requires Pillow, which is
kept out of runtime dependencies:

    uv run --with pillow python scripts/render_demo.py
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "demo.gif"

WIDTH, HEIGHT = 1000, 660
FONT_SIZE = 15
LINE_HEIGHT = 23
MAX_LINES = 24
PAD_X = 20
TOP_Y = 64
FONT_PATH = "/System/Library/Fonts/Menlo.ttc"

BG = (11, 16, 32)
TITLE_BG = (22, 27, 45)
FG = (230, 237, 243)
DIM = (139, 148, 158)
GREEN = (63, 185, 80)
CYAN = (88, 166, 255)
YELLOW = (210, 153, 34)
RED = (248, 81, 73)
PURPLE = (188, 140, 255)

COMMAND = "uv run python -m bench.demo"


def _run_demo() -> list[str]:
    completed = subprocess.run(
        [sys.executable, "-m", "bench.demo"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.splitlines()


def _wrap(line: str, width: int = 104) -> list[str]:
    if len(line) <= width:
        return [line]
    indent = len(line) - len(line.lstrip())
    subsequent = " " * min(indent + 4, 12)
    return textwrap.wrap(
        line,
        width=width,
        subsequent_indent=subsequent,
        replace_whitespace=False,
        drop_whitespace=False,
    ) or [""]


def _style(line: str) -> tuple[int, int, int]:
    stripped = line.strip()
    if line.startswith("codemode-mcp |"):
        return CYAN
    if stripped.startswith("Turn "):
        return YELLOW
    if stripped.startswith("Verifier: PASS") or stripped.startswith("Result:"):
        return GREEN
    if stripped.startswith("Verifier: FAIL"):
        return RED
    if stripped.startswith("def "):
        return CYAN
    if stripped.startswith('"""'):
        return DIM
    if stripped in {"{", "}", "},", "],"} or stripped.startswith('"'):
        return FG
    if stripped.startswith(("Task:", "Upstream", "Gateway")):
        return PURPLE
    return FG


def _draw_frame(lines: list[str], cursor: bool = False) -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(FONT_PATH, FONT_SIZE)

    # Title bar
    draw.rectangle([0, 0, WIDTH, 38], fill=TITLE_BG)
    for offset, color in enumerate((RED, YELLOW, GREEN)):
        cx = 22 + offset * 22
        draw.ellipse([cx - 6, 13, cx + 6, 25], fill=color)
    draw.text((96, 10), "codemode-mcp — deterministic gateway demo", font=font, fill=DIM)

    visible = lines[-MAX_LINES:]
    for index, (text, color) in enumerate(visible):
        y = TOP_Y + index * LINE_HEIGHT
        draw.text((PAD_X, y), text, font=font, fill=color)

    if cursor:
        y = TOP_Y + len(visible) * LINE_HEIGHT
        last = visible[-1][0] if visible else ""
        draw.rectangle([PAD_X + len(last) * 9, y + 2, PAD_X + len(last) * 9 + 9, y + 19], fill=FG)

    # Footer hint
    draw.text(
        (PAD_X, HEIGHT - 26),
        "Real Docker sandbox execution, 40 upstream tools indexed, zero API keys required.",
        font=font,
        fill=DIM,
    )
    return image


def render(output_lines: list[str]) -> None:
    frames: list[Image.Image] = []
    durations: list[int] = []
    visible: list[tuple[str, int, int, int]] = []

    def push(lines: list[str], delay_ms: int) -> None:
        for line in lines:
            visible.append((line, _style(line), 0, 0))
        frames.append(_draw_frame([(text, color) for text, color, _, _ in visible]))
        durations.append(delay_ms)

    # Opening prompt and typing animation
    visible.append(("$ ", GREEN, 0, 0))
    frames.append(_draw_frame([("$ ", GREEN)]))
    durations.append(350)
    for end in range(1, len(COMMAND) + 1):
        visible[-1] = (f"$ {COMMAND[:end]}", FG, 0, 0)
        frames.append(_draw_frame([(text, color) for text, color, _, _ in visible]))
        durations.append(28)
    # Hold before output starts
    frames.append(_draw_frame([(text, color) for text, color, _, _ in visible]))
    durations.append(500)

    wrapped = [sub for line in output_lines for sub in _wrap(line)]
    for index, line in enumerate(wrapped):
        if index < 2:
            delay = 1000
        elif line.startswith("Turn "):
            delay = 1450
        elif line.strip().startswith("def "):
            delay = 1150
        elif line.strip().startswith('"""'):
            delay = 180
        elif line.strip().startswith('"WS-') or line.strip().startswith(('"count"', "]", "}")):
            delay = 300
        else:
            delay = 840
        push([line], delay)

    # Closing hold
    frames.append(_draw_frame([(text, color) for text, color, _, _ in visible]))
    durations.append(12000)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(
        OUT,
        save_all=True,
        append_images=frames[1:],
        duration=durations,
        loop=0,
        optimize=True,
    )
    print(f"Wrote {OUT} ({len(frames)} frames, {sum(durations) / 1000:.1f}s)")


def main() -> None:
    render(_run_demo())


if __name__ == "__main__":
    main()
