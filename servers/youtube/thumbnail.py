"""A plain title card for the video: passage, sermon title, preacher. 1280 x 720 PNG."""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

SIZE = (1280, 720)
NAVY, CREAM, GOLD = (20, 30, 48), (244, 239, 228), (201, 162, 95)


def _font(size: int, path: str | None):
    return ImageFont.truetype(path, size) if path else ImageFont.load_default(size)


def _wrap(draw, text: str, font, width: int) -> list[str]:
    lines: list[str] = []
    for word in text.split():
        trial = f"{lines[-1]} {word}" if lines else word
        if lines and draw.textlength(trial, font=font) <= width:
            lines[-1] = trial
        else:
            lines.append(word)
    return lines


def render(facts: dict, *, church: str, background: Path | None = None, font: str | None = None) -> bytes:
    if background and background.is_file():
        image = Image.open(background).convert("RGB").resize(SIZE)
        image = Image.blend(image, Image.new("RGB", SIZE, NAVY), 0.6)
    else:
        image = Image.new("RGB", SIZE, NAVY)
    draw = ImageDraw.Draw(image)
    draw.text((90, 70), church.upper(), font=_font(34, font), fill=GOLD)
    draw.text((90, 170), facts["passage"], font=_font(52, font), fill=GOLD)
    for size in (104, 88, 72, 60, 48):
        title_font = _font(size, font)
        lines = _wrap(draw, facts["title"], title_font, SIZE[0] - 180)
        if len(lines) <= 3 and all(draw.textlength(line, font=title_font) <= SIZE[0] - 180 for line in lines):
            break
    for number, line in enumerate(lines[:3]):
        draw.text((90, 260 + number * int(size * 1.15)), line, font=title_font, fill=CREAM)
    draw.text((90, 620), facts["preacher"], font=_font(44, font), fill=CREAM)
    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    return out.getvalue()
