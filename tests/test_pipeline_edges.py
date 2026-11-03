"""建议不打回，重要问题打回一轮，命令行能看状态。"""

from __future__ import annotations

from pathlib import Path

from tests.support import cards, drain, events, run, tasks, write_brief


def test_suggestion_does_not_revise(home: Path):
    write_brief(home, "one.md", "## 毛发节点省一晚\nhttps://example.com/hair\n官方对比。\n")
    assert run(home, "ingest", "--source", "inbox_drop")[0] == 0
    drain(home)
    writers = [task for task in tasks(home) if task["skill"] == "x_post_writer"]
    assert len(writers) == 1
    assert not [card for card in cards(home) if card["type"] == "creative_direction"]
    ready = [event for event in events(home) if event["type"] == "ready_for_daily"]
    assert len(ready) == 1
    assert "可以再短一点" in ready[0]["payload"]["risk"]


def test_important_issue_revises_once(home: Path):
    write_brief(home, "one.md", "## 【重要】灯光报价\nhttps://example.com/light\n先别写数字。\n")
    assert run(home, "ingest", "--source", "inbox_drop")[0] == 0
    drain(home)
    bundle = next(event["id"] for event in events(home) if event["origin"] == "external")
    writers = [task for task in tasks(home) if task["skill"] == "x_post_writer" and task["bundle_id"] == bundle]
    assert len(writers) == 2
    assert any(event["type"] == "ready_for_daily" and event["bundle_id"] == bundle for event in events(home))
    assert not [card for card in cards(home) if card["type"] == "creative_direction"]


def test_cli_status_watch_and_weekly_empty(home: Path):
    code, out, err = run(home, "status")
    assert code == 0, err
    assert "今日成本" in out
    code, out, err = run(home, "tasks")
    assert code == 0, err
    assert "还没有任务" in out
    code, out, err = run(home, "cards")
    assert "还没有卡片" in out
    code, _out, err = run(home, "watch", "--max-loops", "1", "--interval", "0.01")
    assert code == 0, err
    code, out, err = run(home, "weekly")
    assert code == 0, err
    report = next((home / "hub" / "reports").glob("weekly-*.md"))
    text = report.read_text(encoding="utf-8")
    assert "没有调用模型" in text
    assert "这周还没有选中的帖子" in text
    bad = home / "bad.csv"
    bad.write_text("name,value\n", encoding="utf-8")
    code, _out, err = run(home, "import-metrics", str(bad))
    assert code == 2
    assert "post_id" in err
