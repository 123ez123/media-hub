"""事件源、去重和规则匹配。"""

from __future__ import annotations

import json
from pathlib import Path

from media_hub.context import App
from media_hub.db import insert_event, session
from media_hub.events import build_external_event
from media_hub.rules import rule_matches
from media_hub.sources.feed import parse_feed_xml
from media_hub.sources.inbox_drop import parse_drop_file, parse_link_list, parse_markdown

from tests.support import events, rows, run, tasks, write_brief


def test_markdown_and_link_list(tmp_path: Path):
    text = "# 简报\n\n## 毛发节点\nhttps://example.com/a?utm_source=x\n适合聊排期。\n\n## 达芬奇\nhttps://example.com/b\n问一句买不买。\n"
    items = parse_markdown(text, "fallback")
    assert [item["title"] for item in items] == ["毛发节点", "达芬奇"]
    assert items[0]["url"] == "https://example.com/a?utm_source=x"
    links = parse_link_list("https://example.com/c 渲染农场\n\n# 注释\nhttps://example.com/d\n")
    assert links[0]["title"] == "渲染农场"
    assert links[1]["title"] == "https://example.com/d"
    path = tmp_path / "links.txt"
    path.write_text("https://example.com/e 场记\n", encoding="utf-8")
    assert parse_drop_file(path)[0]["type"] == "link"


def test_feeds_parse_fixtures():
    root = Path(__file__).resolve().parents[1]
    rss = parse_feed_xml(
        (root / "fixtures/rss/feeds.xml").read_text(encoding="utf-8"),
        event_type="article",
        source="rss",
        tz="Asia/Shanghai",
    )
    assert {item["title"] for item in rss} == {"开源视频模型一周速递", "渲染农场又涨价了"}
    atom = parse_feed_xml(
        (root / "fixtures/youtube/channel.xml").read_text(encoding="utf-8"),
        event_type="video",
        source="youtube",
        tz="Asia/Shanghai",
    )
    assert atom[0]["url"] == "https://www.youtube.com/watch?v=aaaaaaaaaaa"
    bili = parse_feed_xml(
        (root / "fixtures/bilibili/channel.xml").read_text(encoding="utf-8"),
        event_type="video",
        source="bilibili",
        tz="Asia/Shanghai",
    )
    assert "达芬奇" in bili[0]["title"]


def test_rule_score_gate():
    brief = {"source": "inbox_drop", "type": "brief", "payload": {}}
    assert rule_matches({"when": {"source": "*", "types": ["brief"], "min_score": 0}}, brief)
    low = {"source": "rss", "type": "scored_topic", "payload": {"score": 0.2}}
    high = {"source": "rss", "type": "scored_topic", "payload": {"score": 0.6}}
    rule = {"when": {"source": "*", "types": ["scored_topic", "revision_needed"], "min_score": 0.6}}
    assert not rule_matches(rule, low)
    assert rule_matches(rule, high)
    assert not rule_matches(rule, brief)


def test_offline_ingest_all_sources(home: Path):
    sample = Path(__file__).resolve().parents[1] / "fixtures" / "inbox" / "sample.md"
    (home / "inbox_drop" / "sample.md").write_text(sample.read_text(encoding="utf-8"), encoding="utf-8")
    code, out, err = run(home, "ingest")
    assert code == 0, err
    assert "新 13 条" in out
    titles = {event["title"] for event in events(home)}
    assert "开源视频模型一周速递" in titles
    assert "studio/ComfyUI-Hair" in titles
    assert "Blender AI 绑定演示" in titles
    assert "达芬奇节点树怎么接到 AIGC 镜头" in titles
    assert "AI 动画管线上热搜了" in titles
    assert "ComfyUI 毛发节点更新" in titles
    assert "MIT 称 GPT-6 Astra 可直接改写模型权重" in titles
    kinds = {event["type"] for event in events(home)}
    assert {"brief", "article", "repo", "video", "trend", "hot"} <= kinds


def test_ingest_dedupe_same_url(home: Path):
    write_brief(
        home,
        "day.md",
        "## 毛发节点\nhttps://example.com/hair\n第一遍。\n\n## 再贴一次\nhttps://example.com/hair?utm_source=ig\n同一条。\n",
    )
    code, out, err = run(home, "ingest", "--source", "inbox_drop")
    assert code == 0, err
    assert "新 1 条" in out
    assert "重复丢弃 1 条" in out
    code, out, err = run(home, "ingest", "--source", "inbox_drop")
    assert code == 0, err
    assert "新 0 条" in out
    assert len([event for event in events(home) if event["origin"] == "external"]) == 1


def test_router_drops_same_dedupe_key(home: Path):
    app = App(home)
    item = {
        "source": "inbox_drop",
        "type": "brief",
        "title": "同一件事",
        "url": "https://example.com/same",
        "summary": "两次投递",
        "published_at": "",
        "payload": {},
    }
    first = build_external_event(app, item)
    second = build_external_event(app, item)
    assert first["dedupe_key"] == second["dedupe_key"]
    assert first["id"] != second["id"]
    with session(app) as conn:
        insert_event(conn, first)
        insert_event(conn, second)
    code, _out, err = run(home, "run-once")
    assert code == 0, err
    scoring = [task for task in tasks(home) if task["skill"] == "topic_score"]
    assert len(scoring) == 1
    assert scoring[0]["status"] == "waiting_worker"


def test_offline_false_skips_fixtures(home: Path):
    settings_path = home / "config" / "settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    settings["offline"] = False
    settings.setdefault("sources", {}).setdefault("aihot", {})["enabled"] = False
    settings_path.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    code, out, err = run(home, "ingest")
    assert code == 0, err
    assert "新 0 条" in out
    assert events(home) == []


def test_x_trends_live_is_todo(home: Path):
    code, _out, err = run(home, "ingest", "--source", "x_trends", "--live")
    assert code == 2
    assert "TODO" in err
    assert "禁止" in err


def test_github_live_uses_injected_http(home: Path, monkeypatch):
    fixture = json.loads((home / "fixtures" / "github" / "search.json").read_text(encoding="utf-8"))
    seen = {}

    def fake_get(url, headers=None, timeout=20):
        seen["url"] = url
        seen["headers"] = headers
        return json.dumps(fixture)

    monkeypatch.setattr("media_hub.net.http_get", fake_get)
    code, out, err = run(home, "ingest", "--source", "github", "--live")
    assert code == 0, err
    assert "api.github.com/search/repositories" in seen["url"]
    assert "ComfyUI" in seen["url"]
    assert "新 2 条" in out
    assert rows(home, "SELECT COUNT(*) AS n FROM events")[0]["n"] == 2
