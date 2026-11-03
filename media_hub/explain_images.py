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


def series_from_figures(figures: list[dict]) -> list[tuple[str, float]]:
    pairs = []
    for item in figures or []:
        label = str(item.get("label") or "").strip()
        if not label or item.get("value") is None:
            continue
        unit = str(item.get("unit") or "").strip()
        if unit:
            label = f"{label}（{unit}）"
        try:
            value = float(item["value"])
        except (TypeError, ValueError):
            continue
        pairs.append((label[:18], value))
        if len(pairs) >= 6:
            break
    return pairs


def table_rows(figures: list[dict]) -> list[tuple[str, str]]:
    rows = []
    for label, value in series_from_figures(figures):
        rows.append((label, f"{value:g}"))
    return rows


def draw_bars(dest: Path, pairs: list[tuple[str, float]]) -> Path | None:
    if not pairs:
        return None
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager

    font_path = resolve_font("")
    prop = font_manager.FontProperties(fname=font_path) if font_path else None
    labels = [name for name, _value in pairs]
    values = [value for _name, value in pairs]
    fig, ax = plt.subplots(figsize=(10, 5.6), dpi=120)
    ax.bar(labels, values, color="#c4844a")
    if prop is not None:
        ax.set_title("资料里标出来的数字", fontproperties=prop)
        ax.set_xticks(range(len(labels)))
        ax.set_xticklabels(labels, fontproperties=prop, rotation=18, ha="right")
    else:
        ax.set_title("资料里标出来的数字")
        ax.set_xticks(range(len(labels)))
        ax.set_xticklabels(labels, rotation=18, ha="right")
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
    slides = [point.strip() for point in points if point and point.strip()][:9]
    paths = []
    font = _font(72)
    max_width = XHS_SIZE[0] - 160
    for index, point in enumerate(slides, start=1):
        image = Image.new("RGB", XHS_SIZE, "#1b2a4a" if index % 2 else "#c4844a")
        draw = ImageDraw.Draw(image)
        draw.text((80, 180), f"{index}", font=_font(48), fill="#fff8e7")
        y = 360
        for line in wrap_by_width(point, font, max_width):
            if y > XHS_SIZE[1] - 120:
                break
            draw.text((80, y), line, font=font, fill="#fff8e7")
            y += 100
        path = folder / f"xhs-{index:02d}.png"
        image.save(path, format="PNG")
        paths.append(path)
    return paths


def wrap_by_width(text: str, font: ImageFont.ImageFont, max_width: float) -> list[str]:
    """按画出来的像素宽度换行，不按固定字数切断。"""
    if not text:
        return []
    lines: list[str] = []
    current = ""
    for char in text:
        trial = current + char
        if current and _text_width(font, trial) > max_width:
            lines.append(current)
            current = char
        else:
            current = trial
    if current:
        lines.append(current)
    return lines


def _text_width(font: ImageFont.ImageFont, text: str) -> float:
    if hasattr(font, "getlength"):
        return float(font.getlength(text))
    box = font.getbbox(text)
    return float(box[2] - box[0])
