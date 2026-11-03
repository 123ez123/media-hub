"""可插拔事件源。离线时读 fixture，线上抓取必须显式加 --live。"""

from __future__ import annotations

from media_hub.context import App
from media_hub.sources.aihot import AihotSource
from media_hub.sources.feed import FeedSource
from media_hub.sources.github import GitHubSource
from media_hub.sources.inbox_drop import InboxDropSource
from media_hub.sources.x_trends import XTrendsSource

SOURCE_NAMES = ("inbox_drop", "rss", "github", "youtube", "bilibili", "x_trends", "aihot")


def build_source(name: str):
    if name == "inbox_drop":
        return InboxDropSource()
    if name == "rss":
        return FeedSource("rss", "article")
    if name == "github":
        return GitHubSource()
    if name == "youtube":
        return FeedSource("youtube", "video")
    if name == "bilibili":
        return FeedSource("bilibili", "video")
    if name == "x_trends":
        return XTrendsSource()
    if name == "aihot":
        return AihotSource()
    raise KeyError(name)


def load_items(app: App, source_name: str | None = None, *, live: bool = False) -> list[dict]:
    names = (source_name,) if source_name else SOURCE_NAMES
    items: list[dict] = []
    for name in names:
        if name not in SOURCE_NAMES:
            from media_hub.errors import HubError

            raise HubError(f"未知事件源 {name}")
        items.extend(build_source(name).load(app, live=live))
    return items
