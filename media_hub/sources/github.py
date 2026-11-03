"""GitHub 公开仓库搜索。只读，不带登录态。"""

from __future__ import annotations

import json
from urllib.parse import quote

from media_hub import net
from media_hub.context import App
from media_hub.errors import HubError
from media_hub.sources.mode import read_mode
from media_hub.util import parse_loose_datetime


class GitHubSource:
    name = "github"

    def load(self, app: App, *, live: bool = False) -> list[dict]:
        mode = read_mode(app, live)
        if mode == "skip":
            return []
        cfg = (app.settings().get("sources") or {}).get("github") or {}
        if mode == "live":
            keywords = cfg.get("keywords") or []
            if not keywords:
                raise HubError("GitHub 源没有配置关键词")
            query = " OR ".join(keywords)
            per_page = int(cfg.get("live_per_page") or 10)
            url = (
                "https://api.github.com/search/repositories?q="
                + quote(query)
                + f"&sort=updated&order=desc&per_page={per_page}"
            )
            raw = net.http_get(
                url,
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": "media-hub/0.1",
                },
            )
            data = json.loads(raw)
        else:
            fixtures = cfg.get("fixtures") or []
            if not fixtures:
                return []
            data = json.loads((app.home / fixtures[0]).read_text(encoding="utf-8"))
        return items_from_search(data, tz=app.tz())


def items_from_search(data: dict, *, tz: str) -> list[dict]:
    items = []
    for repo in data.get("items") or []:
        title = repo.get("full_name") or repo.get("name") or "未命名仓库"
        url = repo.get("html_url") or ""
        description = repo.get("description") or ""
        items.append(
            {
                "source": "github",
                "type": "repo",
                "title": title,
                "url": url,
                "summary": description,
                "published_at": parse_loose_datetime(repo.get("created_at"), tz),
                "payload": {"stars": repo.get("stargazers_count") or 0},
            }
        )
    return items
