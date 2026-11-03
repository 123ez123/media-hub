#!/usr/bin/env python3
"""在占位底图上叠粗体中文标题。这不是图像模型出的封面。"""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ASPECTS = {
    "16:9": (1920, 1080),
    "1:1": (1080, 1080),
}

FONT_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
)


def resolve_font(configured: str | None = None) -> str | None:
    candidates = []
    if configured:
        candidates.append(configured)
    candidates.extend(FONT_CANDIDATES)
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return None


def _load_font(path: str | None, size: int) -> ImageFont.ImageFont:
    if not path:
        return ImageFont.load_default()
    try:
        return ImageFont.truetype(path, size=size)
    except OSError:
        return ImageFont.load_default()


def _wrap(text: str, font: ImageFont.ImageFont, draw: ImageDraw.ImageDraw, max_width: int) -> list[str]:
    lines: list[str] = []
    current = ""
    for char in text:
        trial = current + char
        box = draw.textbbox((0, 0), trial, font=font)
        if box[2] - box[0] <= max_width or not current:
            current = trial
        else:
            lines.append(current)
            current = char
    if current:
        lines.append(current)
    return lines or [text]


def render_cover(
    title: str,
    dest: Path,
    *,
    font_path: str | None = None,
    aspect: str = "16:9",
) -> Path:
    """画一张黄昏色的占位底，中间压标题。返回图片路径。"""
    width, height = ASPECTS.get(aspect, ASPECTS["16:9"])
    image = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(image)
    for y in range(height):
        ratio = y / max(height - 1, 1)
        color = (
            int(27 + (196 - 27) * ratio),
            int(42 + (120 - 42) * ratio),
            int(74 + (64 - 74) * ratio),
        )
        draw.line([(0, y), (width, y)], fill=color)
    light = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    light_draw = ImageDraw.Draw(light)
    light_draw.ellipse(
        [int(width * 0.45), int(-height * 0.15), int(width * 1.15), int(height * 0.55)],
        fill=(255, 214, 170, 110),
    )
    image = Image.alpha_composite(image.convert("RGBA"), light).convert("RGB")
    draw = ImageDraw.Draw(image)
    resolved = resolve_font(font_path)
    size = 140 if aspect == "16:9" else 120
    font = _load_font(resolved, size)
    max_width = int(width * 0.78)
    lines = _wrap(title, font, draw, max_width)
    while len(lines) > 3 and size > 48:
        size -= 8
        font = _load_font(resolved, size)
        lines = _wrap(title, font, draw, max_width)
    line_gap = int(size * 1.25)
    block_h = line_gap * len(lines)
    top = (height - block_h) // 2
    for index, line in enumerate(lines):
        box = draw.textbbox((0, 0), line, font=font)
        line_w = box[2] - box[0]
        x = (width - line_w) // 2
        y = top + index * line_gap
        draw.text((x + 4, y + 4), line, font=font, fill=(20, 16, 28))
        draw.text((x, y), line, font=font, fill=(255, 248, 231))
    footer_font = _load_font(resolved, 32)
    footer = "占位封面，不是生成图"
    draw.text((48, height - 72), footer, font=footer_font, fill=(255, 248, 231))
    dest.parent.mkdir(parents=True, exist_ok=True)
    image.save(dest, format="PNG")
    sidecar = dest.with_suffix(".txt")
    sidecar.write_text(title, encoding="utf-8")
    return dest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="在占位底图上叠加中文标题")
    parser.add_argument("--title", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--font", default="")
    parser.add_argument("--aspect", default="16:9", choices=sorted(ASPECTS))
    args = parser.parse_args(argv)
    render_cover(args.title, Path(args.out), font_path=args.font or None, aspect=args.aspect)
    print(args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
