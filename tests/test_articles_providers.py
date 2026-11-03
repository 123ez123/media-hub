"""原文抓取、数字必须来自原文，以及 mock / DeepSeek 通道。"""

from __future__ import annotations

import json
from pathlib import Path

from media_hub.articles import article_hash, extract_html, fetch_article
from media_hub.checks import apply_local_checks
from media_hub.context import App
from media_hub.notion_sync import _properties
from media_hub.skills import load_skill

from tests.support import events, run, tasks


def test_offline_fixture_article_is_cached(home: Path):
    url = "https://example.com/piece"
    digest = article_hash(url)
    folder = home / "fixtures" / "articles"
    folder.mkdir(parents=True)
    (folder / f"{digest}.txt").write_text("渲染时长从 12 小时降到 9 小时。工作室可以少排一夜。", encoding="utf-8")
    loaded = fetch_article(App(home), url, summary="摘要")
    assert loaded["status"] == "ok"
    assert "12" in loaded["text"]
    assert loaded["key_facts"]
    assert (home / "data" / "articles" / f"{digest}.txt").exists()
    again = fetch_article(App(home), url)
    assert again["text"] == loaded["text"]


def test_html_extract_and_x_fallback(home: Path, monkeypatch):
    html = "<html><body><article><p>角色毛发结算从 40 分钟变成 18 分钟。</p></article><script>ignore()</script></body></html>"
    assert "40" in extract_html(html)
    assert "ignore" not in extract_html(html)
    seen = []

    def exchange(url, *, method="GET", headers=None, body=None, timeout=20):
        seen.append(url)
        if "fxtwitter" in url:
            return {"status": 200, "headers": {}, "body": json.dumps({"tweet": {"text": "推文里写了 2000 名工程师。"}})}
        return {"status": 404, "headers": {}, "body": ""}

    monkeypatch.setattr("media_hub.net.http_exchange", exchange)
    settings = json.loads((home / "config" / "settings.json").read_text(encoding="utf-8"))
    settings["offline"] = False
    (home / "config" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    tweet = fetch_article(App(home), "https://x.com/someone/status/2117379073785696395", summary="摘要")
    assert tweet["status"] == "ok"
    assert "2000" in tweet["text"]
    assert seen[0].startswith("https://api.fxtwitter.com/")
    assert all("x.com/someone" not in url for url in seen)
    broken = fetch_article(App(home), "https://example.com/missing", summary="只有摘要")
    assert broken["status"] == "missing"
    assert broken["text"] == ""


def test_tweet_quote_and_html_title(home: Path, monkeypatch):
    def exchange(url, *, method="GET", headers=None, body=None, timeout=20):
        if "fxtwitter" in url:
            return {
                "status": 200,
                "headers": {},
                "body": json.dumps(
                    {"tweet": {"text": "主贴说了 12 小时。", "quote": {"text": "被引用的原文写了灯光队列。"}}}
                ),
            }
        if url.startswith("https://example.com/titled"):
            return {
                "status": 200,
                "headers": {},
                "body": "<html><title>绑定要加一天</title><p>排期多了 12 小时。</p></html>",
            }
        return {"status": 404, "headers": {}, "body": ""}

    monkeypatch.setattr("media_hub.net.http_exchange", exchange)
    settings = json.loads((home / "config" / "settings.json").read_text(encoding="utf-8"))
    settings["offline"] = False
    (home / "config" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    tweet = fetch_article(App(home), "https://x.com/someone/status/20", summary="")
    assert "12" in tweet["text"]
    assert "被引用的原文写了灯光队列" in tweet["text"]
    page = fetch_article(App(home), "https://example.com/titled", summary="")
    assert page["title"] == "绑定要加一天"
    assert "12" in page["text"]


def test_numbers_must_come_from_source_text(home: Path):
    skill = load_skill(App(home), "fact_check")
    blocked = apply_local_checks(
        skill,
        text="成本砍了 40%，原文 https://example.com/a 你们信吗？",
        claims=[],
        source_url="https://example.com/a",
        must_cite=True,
        source_text="",
        source_text_status="missing",
    )
    assert any(issue["code"] == "number_without_source_text" for issue in blocked)
    grounded = apply_local_checks(
        skill,
        text="原文说结算变成 18 分钟。原文 https://example.com/a 你们呢？",
        claims=[],
        source_url="https://example.com/a",
        must_cite=True,
        source_text="结算变成 18 分钟。",
        source_text_status="ok",
    )
    assert not any(issue["code"] == "number_not_in_source" for issue in grounded)
    invented = apply_local_checks(
        skill,
        text="结算变成 3 分钟。原文 https://example.com/a",
        claims=[],
        source_text="结算变成 18 分钟。",
        source_text_status="ok",
    )
    assert any(issue["span"] == "3" for issue in invented)


def test_writer_job_includes_article_and_rules(home: Path):
    digest = article_hash("https://example.com/hair")
    folder = home / "fixtures" / "articles"
    folder.mkdir(parents=True)
    (folder / f"{digest}.txt").write_text("官方对比里结算时间少了 12 分钟。", encoding="utf-8")
    (home / "inbox_drop" / "one.md").write_text(
        "## 毛发节点\nhttps://example.com/hair\n适合聊排期。\n",
        encoding="utf-8",
    )
    assert run(home, "ingest", "--source", "inbox_drop")[0] == 0
    assert run(home, "run-once")[0] == 0
    job = json.loads(next((home / "jobs" / "pending").glob("*.json")).read_text(encoding="utf-8"))
    from tests.support import scripted_worker

    done = home / "jobs" / "done" / f"{job['job_id']}.json"
    done.write_text(
        json.dumps({"job_id": job["job_id"], "output": scripted_worker(job), "usage": {"input_tokens": 1, "output_tokens": 1}}),
        encoding="utf-8",
    )
    assert run(home, "complete-job", job["job_id"])[0] == 0
    assert run(home, "run-once")[0] == 0
    writer = json.loads(next((home / "jobs" / "pending").glob("*.json")).read_text(encoding="utf-8"))
    assert writer["skill"] == "x_post_writer"
    assert "12" in writer["input"]["source_text"]
    assert writer["input"]["key_facts"]
    assert writer["input"]["url"] == "https://example.com/hair"
    assert "原文" in writer["skill_markdown"]
    assert "卧槽" in writer["skill_markdown"]


def test_mock_provider_passes_review_without_jobs(home: Path):
    settings_path = home / "config" / "settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    settings["writer"] = {"provider": "mock"}
    settings["reviewer"] = {"provider": "mock"}
    settings_path.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (home / "inbox_drop" / "one.md").write_text(
        "## 毛发节点\nhttps://example.com/hair\n适合聊排期。\n",
        encoding="utf-8",
    )
    assert run(home, "ingest", "--source", "inbox_drop")[0] == 0
    for _ in range(8):
        code, _out, err = run(home, "run-once")
        assert code == 0, err
    assert not list((home / "jobs" / "pending").glob("*.json"))
    ready = [event for event in events(home) if event["type"] == "ready_for_daily"]
    assert ready
    text = ready[0]["payload"]["versions"][0]["text"]
    assert "原文 https://example.com/hair" in text
    assert not any(task["status"] == "waiting_human" for task in tasks(home))


def test_deepseek_uses_env_key_and_does_not_print_it(home: Path, monkeypatch, capsys):
    captured = {}

    def fake_chat(**kwargs):
        captured.update(kwargs)
        return {
            "content": json.dumps(
                {
                    "score": 0.8,
                    "heat": 0.5,
                    "relevance": 0.8,
                    "engagement": 0.6,
                    "already_covered": False,
                    "is_political": False,
                    "tags": ["t"],
                    "topic_class": "t",
                    "hook_type": "提问",
                    "reason": "ok",
                }
            ),
            "usage": {"input_tokens": 3, "output_tokens": 4},
        }

    monkeypatch.setattr("media_hub.llm.chat_complete", fake_chat)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-do-not-print")
    settings_path = home / "config" / "settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    settings["writer"] = {"provider": "deepseek"}
    settings_path.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (home / "inbox_drop" / "one.md").write_text("## 毛发\nhttps://example.com/hair\n聊。\n", encoding="utf-8")
    assert run(home, "ingest", "--source", "inbox_drop")[0] == 0
    code, out, err = run(home, "run-once")
    assert code == 0, err
    assert captured["base_url"] == "https://api.deepseek.com"
    assert captured["model"] == "deepseek-chat"
    assert captured["api_key"] == "sk-test-do-not-print"
    assert "sk-test-do-not-print" not in out
    assert "sk-test-do-not-print" not in err
    capsys.readouterr()


def test_notion_optional_source_points(home: Path):
    app = App(home)
    card = {"id": "card_x", "title": "今日", "body": {"day": app.today()}}
    item = {"index": 1, "title": "毛发", "url": "https://example.com/a", "versions": [{"id": "A", "text": "甲"}], "key_facts": ["结算少了 12 分钟"]}
    skipped = _properties(app, card, item, {"标题", "卡片ID"})
    assert "原文要点" not in skipped
    filled = _properties(app, card, item, {"原文要点"})
    assert "12" in filled["原文要点"]["rich_text"][0]["text"]["content"]


def test_settings_fixture_forces_offline(home: Path):
    data = json.loads((home / "config" / "settings.json").read_text(encoding="utf-8"))
    assert data["offline"] is True
