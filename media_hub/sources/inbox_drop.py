"""本地投递目录。用户把每日简报或链接清单丢进来，按条拆成事件。"""

from __future__ import annotations

import re
from pathlib import Path

from media_hub.context import App

URL_RE = re.compile(r"https?://[^\s<>\]\)\"']+")


def parse_link_list(text: str) -> list[dict]:
    items = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        urls = URL_RE.findall(stripped)
        if not urls:
            continue
        title = stripped.replace(urls[0], "").strip(" -|\t") or urls[0]
        items.append(
            {
                "type": "link",
                "title": title,
                "url": urls[0],
                "summary": stripped,
                "published_at": "",
                "payload": {},
            }
        )
    return items


def parse_markdown(text: str, fallback_title: str) -> list[dict]:
    if re.search(r"(?m)^##\s+", text):
        parts = re.split(r"(?m)^##\s+", text)
        items = []
        for part in parts[1:]:
            lines = part.strip().splitlines()
            if not lines:
                continue
            title = lines[0].strip()
            body = "\n".join(lines[1:]).strip()
            urls = URL_RE.findall(part)
            items.append(
                {
                    "type": "brief",
                    "title": title,
                    "url": urls[0] if urls else "",
                    "summary": body,
                    "published_at": "",
                    "payload": {},
                }
            )
        return items
    if text.strip().startswith("http"):
        return parse_link_list(text)
    title = fallback_title
    heading = re.search(r"(?m)^#\s+(.+)$", text)
    if heading:
        title = heading.group(1).strip()
    urls = URL_RE.findall(text)
    return [
        {
            "type": "brief",
            "title": title,
            "url": urls[0] if urls else "",
            "summary": text.strip(),
            "published_at": "",
            "payload": {},
        }
    ]


def parse_drop_file(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in {".txt", ".url"}:
        return parse_link_list(text)
    return parse_markdown(text, path.stem)


class InboxDropSource:
    name = "inbox_drop"

    def load(self, app: App, *, live: bool = False) -> list[dict]:
        # 投递目录本来就在本地，live 对它没有额外含义。
        del live
        settings = app.settings()
        relative = (settings.get("sources") or {}).get("inbox_drop", {}).get("path") or "inbox_drop"
        folder = app.home / relative
        folder.mkdir(parents=True, exist_ok=True)
        items: list[dict] = []
        for path in sorted(folder.iterdir()):
            if not path.is_file():
                continue
            if path.name.startswith("."):
                continue
            if path.suffix.lower() not in {".md", ".txt", ".url"}:
                continue
            for item in parse_drop_file(path):
                item["source"] = self.name
                item["payload"] = {"file": path.name}
                items.append(item)
        return items
