"""RSS 与 Atom。YouTube 和 B 站频道只用公开 feed，不读 cookie。"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from html import unescape

from media_hub import net
from media_hub.context import App
from media_hub.errors import HubError
from media_hub.sources.mode import read_mode
from media_hub.util import parse_loose_datetime

ATOM = "{http://www.w3.org/2005/Atom}"


def strip_html(value: str | None) -> str:
    text = unescape(value or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _text(node: ET.Element | None) -> str:
    if node is None or node.text is None:
        return ""
    return node.text.strip()


def parse_feed_xml(xml_text: str, *, event_type: str, source: str, tz: str) -> list[dict]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise HubError(f"{source} 的 feed 不是合法 XML") from exc
    if root.tag == "rss" or root.find("channel") is not None:
        return _parse_rss(root, event_type=event_type, source=source, tz=tz)
    if root.tag.endswith("feed"):
        return _parse_atom(root, event_type=event_type, source=source, tz=tz)
    raise HubError(f"{source} 的 feed 既不是 RSS 也不是 Atom")


def _parse_rss(root: ET.Element, *, event_type: str, source: str, tz: str) -> list[dict]:
    channel = root.find("channel")
    if channel is None:
        return []
    items = []
    for node in channel.findall("item"):
        title = _text(node.find("title")) or "未命名条目"
        url = _text(node.find("link"))
        summary = strip_html(_text(node.find("description")))
        published = parse_loose_datetime(_text(node.find("pubDate")), tz)
        items.append(
            {
                "source": source,
                "type": event_type,
                "title": title,
                "url": url,
                "summary": summary,
                "published_at": published,
                "payload": {},
            }
        )
    return items


def _parse_atom(root: ET.Element, *, event_type: str, source: str, tz: str) -> list[dict]:
    items = []
    for node in root.findall(f"{ATOM}entry"):
        title = _text(node.find(f"{ATOM}title")) or "未命名条目"
        url = ""
        for link in node.findall(f"{ATOM}link"):
            href = link.attrib.get("href") or ""
            rel = link.attrib.get("rel") or "alternate"
            if href and rel in {"alternate", ""}:
                url = href
                break
            if href and not url:
                url = href
        summary = strip_html(_text(node.find(f"{ATOM}summary")) or _text(node.find(f"{ATOM}content")))
        published = parse_loose_datetime(
            _text(node.find(f"{ATOM}published")) or _text(node.find(f"{ATOM}updated")),
            tz,
        )
        items.append(
            {
                "source": source,
                "type": event_type,
                "title": title,
                "url": url,
                "summary": summary,
                "published_at": published,
                "payload": {},
            }
        )
    return items


class FeedSource:
    def __init__(self, name: str, event_type: str):
        self.name = name
        self.event_type = event_type

    def load(self, app: App, *, live: bool = False) -> list[dict]:
        mode = read_mode(app, live)
        if mode == "skip":
            return []
        cfg = (app.settings().get("sources") or {}).get(self.name) or {}
        tz = app.tz()
        chunks: list[str] = []
        if mode == "live":
            urls = cfg.get("live_urls") or []
            if not urls:
                raise HubError(f"{self.name} 没有配置 live_urls")
            for url in urls:
                chunks.append(net.http_get(url))
        else:
            for relative in cfg.get("fixtures") or []:
                chunks.append((app.home / relative).read_text(encoding="utf-8"))
        items: list[dict] = []
        for chunk in chunks:
            items.extend(parse_feed_xml(chunk, event_type=self.event_type, source=self.name, tz=tz))
        return items
