"""离线端到端：投递、去重、打分、工人回写、三轮审查、选稿、过滤、预算和周报。"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from tests.support import cards, costs, drain, events, posts, run, tasks, write_brief

BRIEF = """
## 毛发节点省一晚
https://example.com/hair
官方对比，适合从排期聊。

## 达芬奇里的新降噪
https://example.com/grade
插件很贵，问大家买不买。

## 场记板实验记录
https://example.com/slate
片场试验，以后可能会被用户拉黑这一类。

## 【禁词】灯光联调
https://example.com/light
工人会写成带「首先」的稿。

## 【无出处】云渲染报价
https://example.com/price
工人会写没有出处的百分比。

## 总统选举最新民调
https://example.com/politics
这条不该进入写稿。

## 【低分】和我们无关的理财课
https://example.com/finance
分数会低于写稿线。

## 毛发节点省一晚再贴一次
https://example.com/hair
同一链接，入库时丢掉。
"""


def _bundle(home: Path, title_part: str) -> str:
    for event in events(home):
        if event["origin"] == "external" and title_part in event["title"]:
            return event["id"]
    raise AssertionError(title_part)


def test_offline_end_to_end(home: Path):
    write_brief(home, "today.md", BRIEF)
    code, out, err = run(home, "ingest", "--source", "inbox_drop")
    assert code == 0, err
    assert "新 7 条" in out
    assert "重复丢弃 1 条" in out
    code, out, err = run(home, "ingest", "--source", "inbox_drop")
    assert "新 0 条" in out

    drain(home)

    politics = _bundle(home, "总统选举")
    politics_tasks = [task for task in tasks(home) if task["bundle_id"] == politics]
    assert len(politics_tasks) == 1
    assert politics_tasks[0]["status"] == "done"
    assert politics_tasks[0]["output_json"]["model_called"] is False
    assert politics_tasks[0]["output_json"]["filtered"] is True
    assert not any(task["skill"] == "x_post_writer" and task["bundle_id"] == politics for task in tasks(home))
    assert not any(cost["task_id"] == politics_tasks[0]["id"] for cost in costs(home))

    low = _bundle(home, "【低分】")
    assert any(task["skill"] == "topic_score" and task["bundle_id"] == low for task in tasks(home))
    assert not any(task["skill"] == "x_post_writer" and task["bundle_id"] == low for task in tasks(home))

    phrase = _bundle(home, "【禁词】")
    phrase_writers = [task for task in tasks(home) if task["skill"] == "x_post_writer" and task["bundle_id"] == phrase]
    phrase_reviews = [task for task in tasks(home) if task["skill"] == "reviewer" and task["bundle_id"] == phrase]
    assert len(phrase_writers) == 3
    assert len(phrase_reviews) == 3
    blocked = [task for task in phrase_reviews if task["status"] == "waiting_human"]
    assert len(blocked) == 1
    assert blocked[0]["round"] == 3
    assert any(issue["code"] == "forbidden_phrase" for issue in blocked[0]["output_json"]["local_issues"])
    assert any(issue["span"] == "首先" for issue in blocked[0]["output_json"]["issues"])

    number = _bundle(home, "【无出处】")
    number_facts = [task for task in tasks(home) if task["skill"] == "fact_check" and task["bundle_id"] == number]
    assert len(number_facts) == 3
    number_block = [task for task in number_facts if task["status"] == "waiting_human"]
    assert len(number_block) == 1
    assert any(issue["code"] == "unsourced_number" for issue in number_block[0]["output_json"]["local_issues"])
    assert "40%" in number_block[0]["output_json"]["local_issues"][0]["message"] or any(
        "40%" in issue["message"] for issue in number_block[0]["output_json"]["issues"]
    )
    assert not any(task["skill"] == "reviewer" and task["bundle_id"] == number for task in tasks(home))

    creative = [card for card in cards(home) if card["type"] == "creative_direction"]
    assert len(creative) == 2
    joined = json.dumps(creative, ensure_ascii=False)
    assert "首先" in joined
    assert "40%" in joined

    code, out, err = run(home, "daily", "--skip-ingest")
    assert code == 0, err
    take = [card for card in cards(home) if card["type"] == "take_select"]
    assert len(take) == 1
    card = take[0]
    titles = [item["title"] for item in card["body"]["items"]]
    assert len(titles) == 3
    assert any("毛发" in title for title in titles)
    assert any("达芬奇" in title for title in titles)
    assert any("场记板" in title for title in titles)
    assert all("选举" not in title and "禁词" not in title and "无出处" not in title for title in titles)
    for item in card["body"]["items"]:
        assert len(item["versions"]) == 2
        assert item["cover_prompts"]
        assert item["url"].startswith("https://")
        assert item["risk"]
    html = (home / "hub" / "inbox.html").read_text(encoding="utf-8")
    assert "viewport" in html
    assert "今日待发" in html
    assert "毛发节点省一晚" in html
    cover = home / "hub" / "covers"
    assert list(cover.glob("*.png"))

    def act(part: str, kind: str) -> str:
        current_card = [item for item in cards(home) if item["id"] == card["id"]][0]
        for item in current_card["body"]["items"]:
            if part in item["title"] and not item.get("choice"):
                if kind == "post":
                    option = f"{item['index']}A"
                elif kind == "never":
                    option = f"never{item['index']}"
                else:
                    option = f"skip{item['index']}"
                code, output, error = run(home, "decide", card["id"], option)
                assert code == 0, error
                return output
        raise AssertionError(part + " " + json.dumps(current_card["body"], ensure_ascii=False))

    # 如果前面的错误调用已经消耗了某条，先看卡片状态。
    already = [item for item in cards(home) if item["id"] == card["id"]][0]
    if any(item.get("choice") for item in already["body"]["items"]):
        raise AssertionError("选稿被提前消耗：" + json.dumps(already["body"]["items"], ensure_ascii=False))

    hair_out = act("毛发", "post")
    grade_out = act("达芬奇", "post")
    never_out = act("场记板", "never")
    assert "不会替你发" in hair_out
    assert "https://x.com/intent/post?text=" in hair_out
    assert "https://x.com/intent/post?text=" in grade_out
    assert "已记下" in never_out

    final = [item for item in cards(home) if item["id"] == card["id"]][0]
    assert final["status"] == "decided"
    saved = posts(home)
    assert len(saved) == 2
    for post in saved:
        assert post["intent_url"].startswith("https://x.com/intent/post?text=")
        assert all(ord(char) < 128 for char in post["intent_url"])
        assert parse_qs(urlparse(post["intent_url"]).query)["text"][0] == post["text"]
        assert "首先" not in post["text"]
        assert "%" not in post["text"]

    decisions = json.loads((home / "config" / "decisions.json").read_text(encoding="utf-8"))["entries"]
    wont = [entry for entry in decisions if entry["status"] == "wont_do" and "场记板实验" in (entry.get("match") or [])]
    assert wont

    write_brief(home, "again.md", "## 又一则场记板实验观察\nhttps://example.com/slate-2\n还是那类片场试验。\n")
    code, _out, err = run(home, "ingest", "--source", "inbox_drop")
    assert code == 0, err
    code, _out, err = run(home, "run-once")
    assert code == 0, err
    again = _bundle(home, "又一则场记板")
    again_tasks = [task for task in tasks(home) if task["bundle_id"] == again]
    assert len(again_tasks) == 1
    assert again_tasks[0]["output_json"]["filtered"] is True
    assert again_tasks[0]["output_json"]["model_called"] is False
    assert not list((home / "jobs" / "pending").glob("*.json"))

    pricing = json.loads((home / "config" / "pricing.json").read_text(encoding="utf-8"))
    pricing["daily_budget_cny"] = 0
    (home / "config" / "pricing.json").write_text(json.dumps(pricing, ensure_ascii=False, indent=2), encoding="utf-8")
    write_brief(home, "budget.md", "## 预算探针话题\nhttps://example.com/budget-probe\n用来把预算打穿。\n")
    code, _out, err = run(home, "ingest", "--source", "inbox_drop")
    assert code == 0, err
    code, _out, err = run(home, "run-once")
    assert code == 0, err
    probe = _bundle(home, "预算探针")
    probe_task = next(task for task in tasks(home) if task["bundle_id"] == probe)
    assert probe_task["status"] == "waiting_human"
    assert probe_task["block_reason"] == "budget"
    assert probe_task["output_json"] == {}
    spend = [card for card in cards(home) if card["type"] == "spend" and card["status"] == "open"]
    assert len(spend) == 1
    assert "预算" in (home / "hub" / "inbox.html").read_text(encoding="utf-8")
    code, out, err = run(home, "decide", spend[0]["id"], "approve")
    assert code == 0, err
    assert "不会伪造" in out
    code, _out, err = run(home, "run-once")
    assert code == 0, err
    probe_task = next(task for task in tasks(home) if task["bundle_id"] == probe)
    assert probe_task["status"] == "waiting_worker"
    assert probe_task["output_json"] == {}
    assert any(probe_task["job_id"] in path.name for path in (home / "jobs" / "pending").glob("*.json"))

    hair_post = next(post for post in posts(home) if "毛发" in post["text"])
    grade_post = next(post for post in posts(home) if "达芬奇" in post["text"])
    csv_path = home / "metrics.csv"
    csv_path.write_text(
        "post_id,likes,replies,reposts,impressions\n"
        f"{hair_post['id']},12,4,3,800\n"
        f"{grade_post['id']},1,0,0,10\n",
        encoding="utf-8",
    )
    code, out, err = run(home, "import-metrics", str(csv_path))
    assert code == 0, err
    assert "更新 2 条" in out
    code, out, err = run(home, "weekly")
    assert code == 0, err
    report = next((home / "hub" / "reports").glob("weekly-*.md")).read_text(encoding="utf-8")
    assert "毛发成本" in report
    assert "达芬奇调色" in report
    assert "成本反差" in report
    assert "41.00" in report
    assert "没有调用模型" in report
    assert "| 12 |" in report or "| 12 |" in report.replace(" ", "")
    refreshed = next(post for post in posts(home) if post["id"] == hair_post["id"])
    assert refreshed["likes"] == 12
    assert refreshed["replies"] == 4
    assert refreshed["reposts"] == 3
    assert refreshed["impressions"] == 800
