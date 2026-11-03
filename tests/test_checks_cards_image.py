"""确定性检查、卡片白名单、封面和花钱后端。"""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from media_hub.cards import create_card
from media_hub.checks import apply_local_checks
from media_hub.context import App
from media_hub.errors import HubError, SpendRequired
from media_hub.image.backend import PaidImageBackend
from media_hub.image.composite import render_cover
from media_hub.profiles import assert_review_independent
from media_hub.skills import load_skill

from tests.support import cards, run


def test_fact_and_voice_rules_come_from_skill(home: Path):
    app = App(home)
    fact = load_skill(app, "fact_check")
    bare = apply_local_checks(fact, text="这个节点把渲染成本直接砍掉 40%，卧槽你们信吗？", claims=[])
    assert any(issue["code"] == "unsourced_number" and issue["severity"] == "block" for issue in bare)
    sourced = apply_local_checks(
        fact,
        text="这个节点把渲染成本直接砍掉 40%，出处 https://example.com/a 你们信吗？",
        claims=[],
    )
    assert not any(issue["code"] == "unsourced_number" for issue in sourced)
    claimed = apply_local_checks(
        fact,
        text="这个节点把渲染成本直接砍掉 40%，你们信吗？",
        claims=[{"number": "40%", "source_url": "https://example.com/a"}],
    )
    assert not any(issue["code"] == "unsourced_number" for issue in claimed)
    split = apply_local_checks(
        fact,
        text="成本砍掉 40%。链接在下一句 https://example.com/a",
        claims=[],
    )
    assert any(issue["code"] == "unsourced_number" for issue in split)

    reviewer = load_skill(app, "reviewer")
    blocked = apply_local_checks(reviewer, text="首先我觉得这事真的离谱，你们呢？", claims=[])
    assert any(issue["span"] == "首先" and issue["severity"] == "block" for issue in blocked)
    clean = apply_local_checks(reviewer, text="卧槽这事真的离谱，你们呢？", claims=[])
    assert not any(issue["code"] == "forbidden_phrase" for issue in clean)

    skill_path = home / "skills" / "reviewer" / "SKILL.md"
    skill_path.write_text(skill_path.read_text(encoding="utf-8").replace("      - 首先\n", "      - 本机禁词\n"), encoding="utf-8")
    edited = load_skill(app, "reviewer")
    after = apply_local_checks(edited, text="首先我觉得这事真的离谱，你们呢？", claims=[])
    assert not any(issue["span"] == "首先" for issue in after)
    hit = apply_local_checks(edited, text="这里出现本机禁词了，你们看到没？", claims=[])
    assert any(issue["span"] == "本机禁词" for issue in hit)


def test_feishu_is_one_way_summary(home: Path, monkeypatch):
    calls = []

    def fake_post(url, payload, timeout=15):
        calls.append({"url": url, "payload": payload, "timeout": timeout})
        return "ok"

    monkeypatch.setattr("media_hub.net.http_post_json", fake_post)
    app = App(home)
    create_card(
        app,
        type_="spend",
        title="先别推",
        body={"detail": "没配 webhook"},
        options=[{"id": "approve", "label": "批准"}],
    )
    assert calls == []
    monkeypatch.setenv("FEISHU_BOT_WEBHOOK", "https://example.invalid/hook")
    create_card(
        app,
        type_="take_select",
        title="今日待发",
        body={"items": [], "intro": "测试摘要"},
        options=[{"id": "finish", "label": "结束"}],
    )
    assert len(calls) == 1
    assert calls[0]["url"] == "https://example.invalid/hook"
    text = calls[0]["payload"]["content"]["text"]
    assert calls[0]["payload"]["msg_type"] == "text"
    assert "没有按钮" in text
    assert "今日待发" in text
    from media_hub.cards import publish

    publish(app, [])
    assert len(calls) == 1


def test_card_whitelist_and_html_escape(home: Path):
    app = App(home)
    nasty = '<img src=x onerror=alert(1)>'
    create_card(
        app,
        type_="delete_data",
        title=nasty,
        body={"detail": "只是证明这类卡片能开"},
        options=[{"id": "approve", "label": "知道了"}],
    )
    create_card(
        app,
        type_="external_delivery",
        title="对外发布预留",
        body={"detail": "本轮不会真的发出去"},
        options=[{"id": "approve", "label": "记下"}],
    )
    try:
        create_card(app, type_="chitchat", title="不该出现", body={}, options=[])
        raised = False
    except HubError as exc:
        raised = True
        assert "白名单" in str(exc)
    assert raised
    html = (home / "hub" / "inbox.html").read_text(encoding="utf-8")
    assert "viewport" in html
    assert 'lang="zh-CN"' in html
    assert "&lt;img" in html
    assert "<img src=x" not in html
    assert list((home / "hub" / "outbox").glob("card_*.json"))


def test_cover_placeholder_and_paid_backend(home: Path):
    dest = home / "hub" / "covers" / "demo.png"
    render_cover("今晚少排一版", dest, font_path="", aspect="16:9")
    with Image.open(dest) as image:
        assert image.size == (1920, 1080)
    assert dest.with_suffix(".txt").read_text(encoding="utf-8") == "今晚少排一版"
    assert dest.stat().st_size > 10_000

    app = App(home)
    called = {"n": 0}

    def transport(prompt, path):
        called["n"] += 1
        path.write_text(prompt, encoding="utf-8")
        return path

    try:
        PaidImageBackend().generate(app, prompt="不要打出去", title="标题", dest=home / "paid.png", transport=transport)
        blocked = False
    except SpendRequired:
        blocked = True
    assert blocked
    assert called["n"] == 0
    spend = [card for card in cards(home) if card["type"] == "spend"]
    assert spend and spend[0]["body"]["purpose"] == "image"
    code, _out, err = run(home, "decide", spend[0]["id"], "approve", "--note", "今天可以出一张")
    assert code == 0, err
    try:
        PaidImageBackend().generate(app, prompt="提示词", title="标题", dest=home / "paid.png")
        refused = False
    except HubError as exc:
        refused = True
        assert "拒绝外呼" in str(exc)
    assert refused
    PaidImageBackend().generate(
        app,
        prompt="提示词",
        title="标题",
        dest=home / "paid.txt",
        transport=transport,
    )
    assert called["n"] == 1


def test_review_profiles_must_differ():
    same = {
        "writer": {"model": "same-model", "base_url": "https://example.com/v1"},
        "auditor": {"model": "same-model", "base_url": "https://example.com/v1"},
    }
    try:
        assert_review_independent(same, "writer", "auditor")
        raised = False
    except HubError as exc:
        raised = True
        assert "审查模型" in str(exc)
    assert raised
    try:
        assert_review_independent(same, "writer", "writer")
        raised = False
    except HubError as exc:
        raised = True
        assert "profile" in str(exc)
    assert raised


def test_reviewer_profile_mismatch_fails_task(home: Path):
    rules_path = home / "config" / "rules.json"
    import json

    rules = json.loads(rules_path.read_text(encoding="utf-8"))
    for rule in rules:
        if rule["skill"] == "reviewer":
            rule["model_profile"] = "writer"
    rules_path.write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8")
    app = App(home)
    from media_hub.db import insert_event, session
    from media_hub.util import new_id

    event_id = new_id("evt")
    with session(app) as conn:
        insert_event(
            conn,
            {
                "id": event_id,
                "source": "inbox_drop",
                "type": "facts_ok",
                "title": "独立审查测试",
                "url": "https://example.com/review",
                "summary": "已经过了事实核查",
                "published_at": app.now(),
                "payload": {
                    "bundle_id": event_id,
                    "score": 1,
                    "round": 1,
                    "writer_profile": "writer",
                    "versions": [
                        {"id": "A", "text": "卧槽真的离谱，你们觉得呢？"},
                        {"id": "B", "text": "哈哈真的，你们站哪边？"},
                    ],
                    "claims": [],
                    "tags": [],
                },
                "dedupe_key": "review-test",
                "origin": "internal",
                "status": "new",
                "bundle_id": event_id,
                "created_at": app.now(),
            },
        )
    code, _out, err = run(home, "run-once")
    assert code == 0, err
    from tests.support import tasks

    reviewer = [task for task in tasks(home) if task["skill"] == "reviewer"]
    assert len(reviewer) == 1
    assert reviewer[0]["status"] == "failed"
    assert "审查" in (reviewer[0]["error"] or "")
    assert not list((home / "jobs" / "pending").glob("*.json"))
