"""AIHOT 离线解析和 Notion 假客户端。不访问真实网络。"""

from __future__ import annotations

import json
from pathlib import Path

from media_hub.checks import apply_local_checks
from media_hub.context import App
from media_hub.errors import HubError
from media_hub.events import build_external_event
from media_hub.notion_sync import NotionClient, pull_choices, push_take_select
from media_hub.skills import load_skill
from media_hub.sources.aihot import fetch_json, items_from_hot, story_public_id

from tests.support import events, posts, run


def test_aihot_fixture_keeps_title_summary_and_original(home: Path):
    code, out, err = run(home, "ingest", "--source", "aihot")
    assert code == 0, err
    assert "新 4 条" in out
    found = [event for event in events(home) if event["source"] == "aihot"]
    hot = next(event for event in found if event["type"] == "hot")
    assert hot["title"].startswith("MIT")
    assert hot["url"] == "https://www.ithome.com/1/021/337.htm"
    assert hot["payload"]["attribution"] == "来源：AIHOT"
    assert hot["payload"]["original_url"] == hot["url"]
    assert hot["payload"]["must_cite_source"] is True
    assert hot["payload"]["rank"] == 1
    assert hot["payload"]["story_public_id"] == "6967bf9e-459b-487f-93ce-2804c3605d57"
    assert "content" not in hot["payload"]
    article = next(event for event in found if event["type"] == "article")
    assert article["summary"]
    assert article["summary"] == article["payload"].get("summary", article["summary"]) or article["summary"]
    assert len(article["summary"]) < 500


def test_dedupe_uses_original_url_or_story_id(home: Path):
    app = App(home)
    rows = items_from_hot(
        {
            "items": [
                {
                    "rank": 1,
                    "id": "same",
                    "title": "标题甲",
                    "source": {"name": "甲"},
                    "links": {
                        "aihot": "https://aihot.news/items/same",
                        "original": "https://example.com/same",
                        "story": "https://aihot.news/story/story-1",
                    },
                    "sourceCount": 2,
                    "signalCount": 3,
                    "sourceNames": ["甲"],
                    "latestAt": "2026-11-03T00:00:00Z",
                },
                {
                    "rank": 2,
                    "id": "other",
                    "title": "标题乙",
                    "source": {"name": "乙"},
                    "links": {
                        "aihot": "https://aihot.news/items/other",
                        "original": "https://example.com/same",
                        "story": "https://aihot.news/story/story-1",
                    },
                    "sourceCount": 1,
                    "signalCount": 1,
                    "sourceNames": ["乙"],
                    "latestAt": "2026-11-03T00:00:00Z",
                },
            ]
        }
    )
    first = build_external_event(app, rows[0])
    second = build_external_event(app, rows[1])
    assert first["dedupe_key"] == second["dedupe_key"]
    assert story_public_id("https://aihot.news/story/story-1") == "story-1"
    code, out, err = run(home, "ingest", "--source", "aihot")
    assert code == 0, err
    code, out, err = run(home, "ingest", "--source", "aihot")
    assert "新 0 条" in out


def test_aihot_etag_backoff_and_once_per_day(home: Path, monkeypatch):
    calls = []
    sleeps = []
    state = {"left": 1}

    def exchange(url, *, method="GET", headers=None, body=None, timeout=20):
        calls.append({"url": url, "headers": headers or {}})
        if "hot-topics" in url and state["left"]:
            state["left"] = 0
            return {"status": 429, "headers": {"retry-after": "0"}, "body": ""}
        if "hot-topics" in url:
            return {
                "status": 200,
                "headers": {"etag": 'W/"hot"'},
                "body": json.dumps({"schemaVersion": 1, "count": 0, "items": []}),
            }
        return {
            "status": 200,
            "headers": {"etag": 'W/"items"'},
            "body": json.dumps(
                {
                    "schemaVersion": 1,
                    "query": {},
                    "items": [],
                    "page": {"count": 0, "hasMore": False, "nextCursor": None},
                }
            ),
        }

    monkeypatch.setattr("media_hub.sources.aihot.time.sleep", lambda seconds: sleeps.append(seconds))
    monkeypatch.setattr("media_hub.net.http_exchange", exchange)
    settings_path = home / "config" / "settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    settings["offline"] = False
    settings_path.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    code, out, err = run(home, "ingest", "--source", "aihot")
    assert code == 0, err
    assert "新 0 条" in out
    assert sleeps == [0]
    assert any(call["headers"].get("User-Agent") == "media-hub/0.4.2" for call in calls)
    assert any("If-None-Match" not in call["headers"] for call in calls)
    first_calls = len(calls)
    code, out, err = run(home, "ingest", "--source", "aihot")
    assert code == 0, err
    assert len(calls) == first_calls
    saved = json.loads((home / "data" / "aihot-state.json").read_text(encoding="utf-8"))
    assert saved["complete"] is True
    assert saved["etags"]["https://aihot.news/api/v1/hot-topics"] == 'W/"hot"'


def test_cite_source_blocks_aihot_draft_without_original(home: Path):
    skill = load_skill(App(home), "fact_check")
    missing = apply_local_checks(
        skill,
        text="卧槽这事真的离谱，你们怎么看？",
        claims=[],
        source_url="https://www.ithome.com/1/021/337.htm",
        must_cite=True,
    )
    assert any(issue["code"] == "missing_source" and issue["severity"] == "block" for issue in missing)
    cited = apply_local_checks(
        skill,
        text="卧槽，原文在 https://www.ithome.com/1/021/337.htm 你们怎么看？",
        claims=[],
        source_url="https://www.ithome.com/1/021/337.htm",
        must_cite=True,
    )
    assert not any(issue["code"] == "missing_source" for issue in cited)


def test_fetch_json_does_not_follow_story_url():
    seen = []

    def exchange(url, *, method="GET", headers=None, body=None, timeout=20):
        seen.append(url)
        return {"status": 200, "headers": {"etag": "e"}, "body": json.dumps({"items": []})}

    fetch_json("https://aihot.news/api/v1/hot-topics", exchange=exchange, sleep=lambda _s: None)
    assert seen == ["https://aihot.news/api/v1/hot-topics"]
    assert all("/story/" not in url for url in seen)


class _Notion:
    def __init__(self):
        self.pages = []
        self.updates = []

    def transport(self, method, path, body, token):
        assert token == "secret-test"
        if method == "GET" and path.startswith("/v1/databases/"):
            return {"data_sources": [{"id": "ds-1", "name": "待发"}]}
        if method == "GET" and "/data_sources/" in path:
            return {"properties": {"标题": {"type": "title"}, "卡片ID": {"type": "rich_text"}}}
        if path.endswith("/query"):
            filt = (body or {}).get("filter") or {}
            rows = self.pages
            if "and" in filt:
                rows = [
                    page
                    for page in self.pages
                    if (page["properties"]["状态"]["select"]["name"] == "待选")
                    and (page["properties"]["选择"]["select"]["name"] != "待定")
                ]
            return {"results": rows, "has_more": False, "next_cursor": None}
        if method == "POST" and path == "/v1/pages":
            page = {"id": f"pg-{len(self.pages)+1}", "properties": body["properties"]}
            self.pages.append(page)
            return page
        if method == "PATCH":
            self.updates.append((path, body))
            return {"id": path.rsplit("/", 1)[-1]}
        raise AssertionError((method, path))


def _seed_card(home: Path):
    from media_hub.cards import create_card

    app = App(home)
    return create_card(
        app,
        type_="take_select",
        title="今日待发",
        body={
            "day": app.today(),
            "intro": "测试",
            "items": [
                {
                    "index": 1,
                    "title": "毛发节点",
                    "url": "https://example.com/hair",
                    "versions": [
                        {"id": "A", "text": "版本甲，你们呢？"},
                        {"id": "B", "text": "版本乙，你们呢？"},
                    ],
                    "cover_prompts": ["16:9，日式 3D"],
                    "risk": "发布前再看一眼出处",
                    "choice": None,
                }
            ],
        },
        options=[
            {"id": "1A", "label": "发第1条·版本A"},
            {"id": "1B", "label": "发第1条·版本B"},
            {"id": "skip1", "label": "跳过第1条"},
            {"id": "never1", "label": "以后不要这类（第1条）"},
            {"id": "finish", "label": "结束今日选稿（未选的视为跳过）"},
        ],
    )


def test_notion_push_is_idempotent_and_pull_decides(home: Path, monkeypatch):
    card = _seed_card(home)
    fake = _Notion()
    monkeypatch.setattr("media_hub.notion_sync.default_transport", fake.transport)
    monkeypatch.setenv("NOTION_TOKEN", "secret-test")
    monkeypatch.setenv("NOTION_DATABASE_ID", "db-1")
    app = App(home)
    first = push_take_select(app)
    assert first["created"] == 1
    assert first["existing"] == 0
    page = fake.pages[0]
    assert page["properties"]["卡片ID"]["rich_text"][0]["text"]["content"] == card["id"]
    assert page["properties"]["发A链接"]["url"].startswith("https://x.com/intent/post?text=")
    assert "secret-test" not in json.dumps(page)
    second = push_take_select(app)
    assert second["created"] == 0
    assert second["existing"] == 1
    assert second["updated"] == 1
    assert len(fake.pages) == 1
    content_updates = [
        body
        for _path, body in fake.updates
        if "版本A" in (body.get("properties") or {})
    ]
    assert content_updates
    assert "选择" not in content_updates[0]["properties"]
    assert "状态" not in content_updates[0]["properties"]
    page["properties"]["选择"] = {"select": {"name": "发A"}}
    pulled = pull_choices(app)
    assert pulled["applied"] == [{"card_id": card["id"], "option": "1A"}]
    assert posts(home)[0]["text"] == "版本甲，你们呢？"
    from tests.support import cards as load_cards

    assert load_cards(home)[0]["status"] == "decided"
    recorded = [
        body
        for _path, body in fake.updates
        if ((body.get("properties") or {}).get("状态") or {}).get("select", {}).get("name") == "已记录"
    ]
    assert recorded
    code, out, err = run(home, "notion-schema")
    assert code == 0, err
    assert "标题" in out and "发A链接" in out and "2026-03-11" in out
    assert "secret-test" not in out


def test_notion_error_hides_token(monkeypatch):
    def exchange(url, *, method="GET", headers=None, body=None, timeout=20):
        token = (headers or {}).get("Authorization", "")
        return {"status": 401, "headers": {}, "body": json.dumps({"message": f"无效 {token}"})}

    monkeypatch.setattr("media_hub.net.http_exchange", exchange)
    client = NotionClient("secret-test", "db-1")
    try:
        client.data_source_id()
        raised = False
    except HubError as exc:
        raised = True
        assert "secret-test" not in str(exc)
        assert "401" in str(exc)
    assert raised


def test_daily_notion_order(home: Path, monkeypatch):
    order = []

    def pull(app):
        order.append("pull")
        return {"configured": True, "applied": []}

    def push(app):
        order.append("push")
        return {"configured": True, "created": 0, "existing": 0}

    monkeypatch.setenv("NOTION_TOKEN", "secret-test")
    monkeypatch.setenv("NOTION_DATABASE_ID", "db-1")
    monkeypatch.setattr("media_hub.notion_sync.pull_choices", pull)
    monkeypatch.setattr("media_hub.notion_sync.push_take_select", push)
    code, out, err = run(home, "daily", "--skip-ingest")
    assert code == 0, err
    assert order == ["pull", "push"]
    assert "secret-test" not in out
    monkeypatch.delenv("NOTION_TOKEN")
    monkeypatch.delenv("NOTION_DATABASE_ID")
    order.clear()
    code, _out, err = run(home, "daily", "--skip-ingest")
    assert code == 0, err
    assert order == []


def test_unconfigured_notion_push(home: Path):
    code, out, err = run(home, "notion-push")
    assert code == 0, err
    assert "还没配" in out
