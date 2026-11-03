"""X 热点源。本轮只读 fixture，不接线上接口。"""

from __future__ import annotations

import json

from media_hub.context import App
from media_hub.errors import HubError
from media_hub.sources.mode import read_mode


class XTrendsSource:
    name = "x_trends"

    def load(self, app: App, *, live: bool = False) -> list[dict]:
        mode = read_mode(app, live)
        if mode == "skip":
            return []
        if mode == "live":
            # 故意不提供 URL。接上之前不能发任何 X 的读写请求。
            raise HubError(
                "TODO: X 热点源未接入。只允许读取 fixtures/x_trends，"
                "禁止调用 X 的时间线、发帖、点赞、关注、回复和私信接口。"
            )
        cfg = (app.settings().get("sources") or {}).get("x_trends") or {}
        items = []
        for relative in cfg.get("fixtures") or []:
            data = json.loads((app.home / relative).read_text(encoding="utf-8"))
            for row in data.get("items") or []:
                items.append(
                    {
                        "source": self.name,
                        "type": "trend",
                        "title": row.get("title") or "未命名热点",
                        "url": row.get("url") or "",
                        "summary": row.get("summary") or "",
                        "published_at": row.get("published_at") or "",
                        "payload": {"todo": True},
                    }
                )
        return items
