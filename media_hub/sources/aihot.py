"""AIHOT 公开只读源。只留标题、摘要和链接，不抓全文，也不把事件页当接口打。"""

from __future__ import annotations

import json
import time
from urllib.parse import urlsplit

from media_hub import USER_AGENT
from media_hub import net
from media_hub.context import App
from media_hub.errors import HubError
from media_hub.sources.feed import parse_feed_xml
from media_hub.util import read_json, write_json

HOT_URL = "https://aihot.news/api/v1/hot-topics"
ITEMS_URL = "https://aihot.news/api/v1/items?mode=selected&window=24h&limit=20"
FEED_URL = "https://aihot.news/feed.xml"
RETRY_STATUS = {429, 500, 502, 503, 504}


def story_public_id(story_url: str | None) -> str:
    """links.story 是给人看的 HTML。只取最后一段 publicId，绝不请求这个地址。"""
    if not story_url:
        return ""
    path = urlsplit(story_url).path.rstrip("/")
    if not path:
        return ""
    return path.split("/")[-1]


def _headers(etag: str | None) -> dict:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
    }
    if etag:
        headers["If-None-Match"] = etag
    return headers


def fetch_json(
    url: str,
    *,
    etag: str | None = None,
    exchange=None,
    sleep=time.sleep,
    attempts: int = 3,
    timeout: int = 20,
) -> dict:
    """带 ETag。429 和 5xx 按 Retry-After 退避，最多试 attempts 次。"""
    exchange = exchange or net.http_exchange
    delay = 1
    last_status = 0
    for attempt in range(attempts):
        response = exchange(url, method="GET", headers=_headers(etag), body=None, timeout=timeout)
        status = int(response.get("status") or 0)
        last_status = status
        headers = {key.lower(): value for key, value in (response.get("headers") or {}).items()}
        if status == 304:
            return {"status": 304, "etag": headers.get("etag") or etag, "data": None}
        if status == 200:
            body = response.get("body") or ""
            try:
                data = json.loads(body) if body else {}
            except json.JSONDecodeError as exc:
                raise HubError("AIHOT 返回的不是 JSON") from exc
            return {"status": 200, "etag": headers.get("etag"), "data": data}
        if status in RETRY_STATUS and attempt + 1 < attempts:
            retry_after = headers.get("retry-after") or ""
            wait = int(retry_after) if str(retry_after).isdigit() else delay
            sleep(min(wait, 30))
            delay = min(delay * 2, 30)
            continue
        raise HubError(f"AIHOT 返回 HTTP {status}")
    raise HubError(f"AIHOT 返回 HTTP {last_status}")


def items_from_hot(data: dict) -> list[dict]:
    rows = []
    for topic in data.get("items") or []:
        links = topic.get("links") or {}
        original = links.get("original") or ""
        public_id = story_public_id(links.get("story"))
        rows.append(
            _event_item(
                title=topic.get("title") or "",
                summary="",
                original=original,
                aihot_url=links.get("aihot") or "",
                published_at=topic.get("latestAt") or "",
                kind="hot",
                extra={
                    "aihot_id": topic.get("id") or "",
                    "rank": topic.get("rank"),
                    "story_public_id": public_id,
                    "source_name": (topic.get("source") or {}).get("name") or "",
                    "source_count": topic.get("sourceCount"),
                },
            )
        )
    return rows


def items_from_selected(data: dict) -> list[dict]:
    rows = []
    for item in data.get("items") or []:
        links = item.get("links") or {}
        rows.append(
            _event_item(
                title=item.get("title") or "",
                summary=item.get("summary") or "",
                original=links.get("original") or "",
                aihot_url=links.get("aihot") or "",
                published_at=item.get("publishedAt") or item.get("discoveredAt") or "",
                kind="article",
                extra={
                    "aihot_id": item.get("id") or "",
                    "category": item.get("category") or "",
                    "aihot_score": item.get("score"),
                    "source_name": (item.get("source") or {}).get("name") or "",
                    "reason": item.get("reason") or "",
                },
            )
        )
    return rows


def _event_item(*, title, summary, original, aihot_url, published_at, kind, extra) -> dict:
    public_id = extra.get("story_public_id") or ""
    basis = original or public_id or extra.get("aihot_id") or title
    payload = {
        "attribution": "来源：AIHOT",
        "original_url": original,
        "aihot_url": aihot_url,
        "must_cite_source": True,
    }
    payload.update(extra)
    return {
        "source": "aihot",
        "type": kind,
        "title": title,
        "url": original or aihot_url,
        "summary": summary or "",
        "published_at": published_at or "",
        "payload": payload,
        "dedupe_url": basis,
    }


class AihotSource:
    name = "aihot"

    def load(self, app: App, *, live: bool = False) -> list[dict]:
        cfg = (app.settings().get("sources") or {}).get("aihot") or {}
        if not cfg.get("enabled", True):
            return []
        offline = bool(app.settings().get("offline", True))
        if live or not offline:
            return self._live(app, cfg)
        return self._fixtures(app, cfg)

    def _fixtures(self, app: App, cfg: dict) -> list[dict]:
        rows: list[dict] = []
        for relative in cfg.get("hot_fixtures") or []:
            rows.extend(items_from_hot(read_json(app.home / relative)))
        for relative in cfg.get("item_fixtures") or []:
            rows.extend(items_from_selected(read_json(app.home / relative)))
        return rows

    def _live(self, app: App, cfg: dict) -> list[dict]:
        state_path = app.home / "data" / "aihot-state.json"
        state = read_json(state_path) if state_path.exists() else {}
        today = app.today()
        if cfg.get("once_per_day", True) and state.get("day") == today and state.get("complete"):
            return []
        etags = dict(state.get("etags") or {})
        sleep = cfg.get("_sleep") or time.sleep
        exchange = cfg.get("_exchange") or net.http_exchange
        rows: list[dict] = []
        changed = False
        try:
            hot = fetch_json(HOT_URL, etag=etags.get(HOT_URL), exchange=exchange, sleep=sleep)
            if hot.get("etag"):
                etags[HOT_URL] = hot["etag"]
            if hot["status"] == 200 and hot.get("data"):
                rows.extend(items_from_hot(hot["data"]))
                changed = True
            selected = fetch_json(ITEMS_URL, etag=etags.get(ITEMS_URL), exchange=exchange, sleep=sleep)
            if selected.get("etag"):
                etags[ITEMS_URL] = selected["etag"]
            if selected["status"] == 200 and selected.get("data"):
                rows.extend(items_from_selected(selected["data"]))
                changed = True
        except HubError:
            if rows:
                self._save_state(state_path, today, etags, complete=False)
                return rows
            return self._feed_fallback(app, cfg, exchange, sleep)
        self._save_state(state_path, today, etags, complete=True)
        if not changed and not rows:
            return []
        return rows

    def _feed_fallback(self, app: App, cfg: dict, exchange, sleep) -> list[dict]:
        del sleep
        try:
            response = exchange(
                FEED_URL,
                method="GET",
                headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/xml, text/xml"},
                body=None,
                timeout=20,
            )
        except Exception as exc:
            raise HubError(f"AIHOT 接口失败，备用 RSS 也没读到：{exc}") from exc
        if int(response.get("status") or 0) != 200:
            raise HubError(f"AIHOT 备用 RSS 返回 HTTP {response.get('status')}")
        parsed = parse_feed_xml(response.get("body") or "", event_type="article", source="aihot", tz=app.tz())
        for item in parsed:
            item["payload"] = {
                "attribution": "来源：AIHOT",
                "original_url": item.get("url") or "",
                "aihot_url": item.get("url") or "",
                "must_cite_source": True,
                "via": "feed.xml",
            }
            item["dedupe_url"] = item.get("url") or item.get("title")
        return parsed

    def _save_state(self, path, day: str, etags: dict, *, complete: bool) -> None:
        write_json(path, {"day": day, "complete": complete, "etags": etags})
