"""用代码画解释图和小红书卡片。不拿别人的图当自己的图。"""

from __future__ import annotations

import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from media_hub.image.composite import resolve_font

XHS_SIZE = (1080, 1440)


def _font(size: int) -> ImageFont.ImageFont:
    path = resolve_font("")
    if not path:
        return ImageFont.load_default()
    try:
        return ImageFont.truetype(path, size=size)
    except OSError:
        return ImageFont.load_default()


def draw_flow(dest: Path, steps: list[str]) -> Path:
    width, height = 1600, 900
    image = Image.new("RGB", (width, height), "#f6f1e8")
    draw = ImageDraw.Draw(image)
    font = _font(42)
    count = max(len(steps), 1)
    gap = 40
    box_w = (width - gap * (count + 1)) // count
    for index, step in enumerate(steps):
        x = gap + index * (box_w + gap)
        draw.rounded_rectangle([x, 320, x + box_w, 580], radius=24, fill="#1d1a17")
        draw.text((x + 24, 420), step[:12], font=font, fill="#fff8e7")
    dest.parent.mkdir(parents=True, exist_ok=True)
    image.save(dest, format="PNG")
    return dest


def draw_table(dest: Path, rows: list[tuple[str, str]]) -> Path:
    width, height = 1600, 200 + 80 * max(len(rows), 1)
    image = Image.new("RGB", (width, height), "#fffdf8")
    draw = ImageDraw.Draw(image)
    font = _font(36)
    draw.text((48, 36), "对照", font=font, fill="#1d1a17")
    for index, (left, right) in enumerate(rows):
        y = 140 + index * 80
        draw.text((48, y), left[:18], font=font, fill="#1d1a17")
        draw.text((780, y), right[:24], font=font, fill="#8a3b12")
    dest.parent.mkdir(parents=True, exist_ok=True)
    image.save(dest, format="PNG")
    return dest


def draw_bars(dest: Path, pairs: list[tuple[str, float]]) -> Path | None:
    if not pairs:
        return None
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager

    font_path = resolve_font("")
    prop = font_manager.FontProperties(fname=font_path) if font_path else None
    labels = [name[:10] for name, _value in pairs]
    values = [value for _name, value in pairs]
    fig, ax = plt.subplots(figsize=(10, 5.6), dpi=120)
    ax.bar(labels, values, color="#c4844a")
    if prop is not None:
        ax.set_title("原文里的数字", fontproperties=prop)
        for label in ax.get_xticklabels():
            label.set_fontproperties(prop)
    else:
        ax.set_title("原文里的数字")
    fig.tight_layout()
    dest.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(dest)
    plt.close(fig)
    return dest


def cited_numbers(text: str) -> list[tuple[str, float]]:
    found = []
    for match in re.finditer(r"(\d+(?:\.\d+)?)", text or ""):
        token = match.group(1)
        try:
            value = float(token)
        except ValueError:
            continue
        if value <= 0 or value > 1_000_000:
            continue
        found.append((token, value))
        if len(found) >= 6:
            break
    return found


def draw_xhs_cards(folder: Path, points: list[str]) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    slides = [point for point in points if point][:9]
    while len(slides) < 6:
        slides.append("先看原文，再决定改哪一环")
    paths = []
    font = _font(72)
    for index, point in enumerate(slides, start=1):
        image = Image.new("RGB", XHS_SIZE, "#1b2a4a" if index % 2 else "#c4844a")
        draw = ImageDraw.Draw(image)
        draw.text((80, 180), f"{index}", font=_font(48), fill="#fff8e7")
        y = 360
        chunk = point[:40]
        for line in _wrap(chunk, 8):
            draw.text((80, y), line, font=font, fill="#fff8e7")
            y += 100
        path = folder / f"xhs-{index:02d}.png"
        image.save(path, format="PNG")
        paths.append(path)
    return paths


def _wrap(text: str, size: int) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)] or [text]
