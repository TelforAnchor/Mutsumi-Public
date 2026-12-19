"""Render a local article card using the stored reading excerpt."""

from __future__ import annotations

import base64
import os
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageFont

from clients.sync.pictures import store_picture

_CJK_FONTS = (
    "msyh.ttc", "simhei.ttf", "simsun.ttc", "NotoSansCJK-Regular.ttc",
    "wqy-zenhei.ttc", "NotoSansSC-Regular.ttf",
)


@lru_cache(maxsize=1)
def _font_candidates() -> tuple[str, ...]:
    roots = (
        Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts",
        Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), Path.home() / ".local/share/fonts",
    )
    wanted = {name.casefold() for name in _CJK_FONTS}
    discovered = {}
    for root in roots:
        if root.is_dir():
            for path in root.rglob("*"):
                if path.name.casefold() in wanted:
                    discovered.setdefault(path.name.casefold(), str(path))
    return tuple(discovered.get(name.casefold(), name) for name in _CJK_FONTS) + ("DejaVuSans.ttf",)


def _font(size: int):
    for candidate in _font_candidates():
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _wrap(text: str, font, width: int, max_lines: int, *, paragraph_gap: bool = False) -> list[str]:
    lines = []
    for paragraph in text.splitlines():
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        if lines and paragraph_gap:
            lines.append("")
        line = ""
        for char in paragraph:
            if line and font.getlength(line + char) > width:
                lines.append(line.rstrip())
                line = ""
            if line or not char.isspace():
                line += char
        lines.append(line.rstrip())
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        if not lines[-1]:
            lines.pop()
        last = lines[-1]
        while last and font.getlength(last + "…") > width:
            last = last[:-1]
        lines[-1] = last.rstrip() + "…"
    return lines


def _reading_text(reading: dict, *keys: str, limit: int) -> str:
    for key in keys:
        value = reading.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:limit]
    return ""


def render_reading_snapshot(data_dir: Path, reading: dict) -> str:
    """Store a 900px-wide browser-style PNG and return its picture key."""
    url = _reading_text(reading, "url", limit=2048)
    try:
        domain = (urlsplit(url).hostname or "").removeprefix("www.")
    except ValueError:
        domain = ""
    source = _reading_text(reading, "source_label", limit=110) or domain or "阅读记录"
    date = _reading_text(reading, "at", "date", limit=10)

    title_font, body_font, small_font = _font(46), _font(26), _font(20)
    title = _wrap(_reading_text(reading, "title", "query", limit=250) or "阅读笔记", title_font, 702, 3)
    note = _wrap(_reading_text(reading, "mutsumi_note", "mutsumi_feeling", limit=580), body_font, 644, 4)
    excerpt = _wrap(_reading_text(reading, "original_text", "extract", limit=3200),
                    body_font, 702, 13, paragraph_gap=True)
    excerpt_top = 233 + 64 * len(title) + (94 + 39 * len(note) if note else 0)
    height = max(900, excerpt_top + 41 * len(excerpt) + 140)
    image = Image.new("RGB", (900, height), "#dce8df")
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((36, 39, 864, height - 31), radius=25, fill="#c5d7cc")
    draw.rounded_rectangle((36, 31, 864, height - 39), radius=25, fill="#fffdf8")
    draw.rounded_rectangle((36, 31, 864, 118), radius=25, fill="#eff4ee")
    draw.rectangle((36, 89, 864, 118), fill="#eff4ee")
    draw.line((36, 118, 864, 118), fill="#e1e8df", width=2)
    for x, color in zip((68, 91, 114), ("#dd9d94", "#e7c588", "#a1bc9a"), strict=True):
        draw.ellipse((x - 6, 68, x + 6, 80), fill=color)
    draw.rounded_rectangle((151, 52, 826, 98), radius=20, fill="#fffdf8")
    address = _wrap(domain or url or "本地阅读", small_font, 624, 1)[0]
    draw.text((175, 64), address, font=small_font, fill="#52665c")

    draw.text((99, 167), "若叶睦 · 阅读摘录", font=small_font, fill="#47725d")
    y = 213
    for line in title:
        draw.text((99, y), line, font=title_font, fill="#21392e")
        y += 64
    y += 20
    if note:
        bottom = y + 65 + 39 * len(note)
        draw.rounded_rectangle((99, y, 801, bottom), radius=16, fill="#edf4ea")
        draw.rounded_rectangle((99, y + 14, 104, bottom - 14), radius=2, fill="#87a88d")
        draw.text((126, y + 15), "小睦的笔记", font=small_font, fill="#47725d")
        y += 49
        for line in note:
            draw.text((126, y), line, font=body_font, fill="#304c3d")
            y += 39
        y = bottom + 29
    for line in excerpt:
        draw.text((99, y), line, font=body_font, fill="#435249")
        y += 41

    draw.line((99, height - 116, 801, height - 116), fill="#dce6dc", width=2)
    footer = _wrap(f"来源 · {source}", small_font, 510, 1)[0]
    draw.text((99, height - 92), footer, font=small_font, fill="#52665c")
    if date:
        draw.text((801 - small_font.getlength(date), height - 92), date, font=small_font, fill="#52665c")
    output = BytesIO()
    image.save(output, "PNG", optimize=True)
    return store_picture(data_dir, base64.b64encode(output.getvalue()).decode("ascii"))
