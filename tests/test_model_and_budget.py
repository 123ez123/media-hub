"""没配密钥不能伪造完成；配了密钥才走兼容接口；预算不够出花钱卡片。"""

from __future__ import annotations

import json
from pathlib import Path

from media_hub.context import App
from media_hub.posts import intent_url
from urllib.parse import parse_qs, urlparse

from tests.support import costs, run, tasks, write_brief


def test_intent_url_roundtrip():
    text = "真的离谱 😂\n你们呢？"
    url = intent_url(text)
    assert url.startswith("https://x.com/intent/post?text=")
    assert all(ord(char) < 128 for char in url)
    assert parse_qs(urlparse(url).query)["text"][0] == text


def test_no_key_waits_for_worker(home: Path):
    write_brief(home, "one.md", "## 毛发节点\nhttps://example.com/hair\n聊排期。\n")
    assert run(home, "ingest", "--source", "inbox_drop")[0] == 0
    code, _out, err = run(home, "run-once")
    assert code == 0, err
    found = tasks(home)
    assert len(found) == 1
    assert found[0]["status"] == "waiting_worker"
    assert found[0]["output_json"] == {}
    pending = list((home / "jobs" / "pending").glob("*.json"))
    assert len(pending) == 1
    job = json.loads(pending[0].read_text(encoding="utf-8"))
    decision_ids = [item["id"] for item in job["input"]["decisions"]]
    assert "voice-colloquial" in decision_ids
    assert "no-politics" in decision_ids
    assert "口语" in job["skill_markdown"] or "口语" in json.dumps(job["input"], ensure_ascii=False)
    code, out, err = run(home, "jobs")
    assert code == 0, err
    assert job["job_id"] in out


def test_openai_path_is_real_call(home: Path, monkeypatch):
    captured = {}

    def fake_chat(**kwargs):
        captured.update(kwargs)
        return {
            "content": json.dumps(
                {
                    "score": 0.91,
                    "heat": 0.5,
                    "relevance": 0.8,
                    "engagement": 0.6,
                    "already_covered": False,
                    "is_political": False,
                    "tags": ["comfyui-hair"],
                    "topic_class": "毛发成本",
                    "hook_type": "成本反差",
                    "reason": "相关",
                },
                ensure_ascii=False,
            ),
            "usage": {"input_tokens": 10, "output_tokens": 20},
        }

    monkeypatch.setattr("media_hub.llm.chat_complete", fake_chat)
    monkeypatch.setenv("WRITER_API_KEY", "test-key")
    write_brief(home, "one.md", "## 毛发节点\nhttps://example.com/hair\n聊排期。\n")
    assert run(home, "ingest", "--source", "inbox_drop")[0] == 0
    code, _out, err = run(home, "run-once")
    assert code == 0, err
    assert captured["base_url"] == "https://api.openai.com/v1"
    assert captured["model"] == "gpt-4.1-mini"
    assert captured["api_key"] == "test-key"
    blob = json.dumps(captured["messages"], ensure_ascii=False)
    assert "voice-colloquial" in blob or "口语" in blob
    found = [task for task in tasks(home) if task["skill"] == "topic_score"]
    assert found[0]["status"] == "done"
    assert found[0]["output_json"]["score"] == 0.91
    assert not list((home / "jobs" / "pending").glob("*.json"))
    cost = costs(home)[0]
    assert cost["kind"] == "actual"
    assert cost["verified"] == 0
    assert abs(cost["amount_cny"] - (0.01 * 0.002 + 0.02 * 0.008)) < 1e-9


def test_budget_spend_card_then_resume(home: Path):
    pricing = json.loads((home / "config" / "pricing.json").read_text(encoding="utf-8"))
    pricing["daily_budget_cny"] = 0
    (home / "config" / "pricing.json").write_text(json.dumps(pricing, ensure_ascii=False, indent=2), encoding="utf-8")
    write_brief(home, "one.md", "## 预算探针话题\nhttps://example.com/budget\n只为触发花钱卡片。\n")
    assert run(home, "ingest", "--source", "inbox_drop")[0] == 0
    code, _out, err = run(home, "run-once")
    assert code == 0, err
    task = tasks(home)[0]
    assert task["status"] == "waiting_human"
    assert task["block_reason"] == "budget"
    assert task["output_json"] == {}
    assert not list((home / "jobs" / "pending").glob("*.json"))
    from tests.support import cards as load_cards

    spend = [card for card in load_cards(home) if card["type"] == "spend" and card["status"] == "open"]
    assert len(spend) == 1
    html = (home / "hub" / "inbox.html").read_text(encoding="utf-8")
    assert "花钱" in html
    code, out, err = run(home, "decide", spend[0]["id"], "approve")
    assert code == 0, err
    assert "不会伪造" in out
    code, _out, err = run(home, "run-once")
    assert code == 0, err
    task = tasks(home)[0]
    assert task["status"] == "waiting_worker"
    assert task["output_json"] == {}
    assert list((home / "jobs" / "pending").glob("*.json"))


def test_worker_cost_updates_estimate(home: Path):
    write_brief(home, "one.md", "## 毛发节点\nhttps://example.com/hair\n聊排期。\n")
    assert run(home, "ingest", "--source", "inbox_drop")[0] == 0
    run(home, "run-once")
    job_path = next((home / "jobs" / "pending").glob("*.json"))
    job = json.loads(job_path.read_text(encoding="utf-8"))
    estimate = costs(home)[0]
    assert estimate["kind"] == "estimate"
    assert estimate["verified"] == 0
    done = {
        "job_id": job["job_id"],
        "output": {
            "score": 0.8,
            "tags": ["comfyui-hair"],
            "topic_class": "毛发成本",
            "hook_type": "成本反差",
            "reason": "可以写",
        },
        "usage": {"input_tokens": 50, "output_tokens": 80},
        "model": "test-worker",
    }
    (home / "jobs" / "done" / f"{job['job_id']}.json").write_text(json.dumps(done), encoding="utf-8")
    code, _out, err = run(home, "complete-job", job["job_id"])
    assert code == 0, err
    cost = costs(home)[0]
    assert cost["kind"] == "actual"
    assert cost["verified"] == 0
    expected = (50 / 1000) * 0.002 + (80 / 1000) * 0.008
    assert abs(cost["amount_cny"] - expected) < 1e-9
    assert tasks(home)[0]["status"] == "done"


def test_max_attempts_then_failed(home: Path):
    write_brief(home, "one.md", "## 毛发节点\nhttps://example.com/hair\n聊排期。\n")
    assert run(home, "ingest", "--source", "inbox_drop")[0] == 0
    for _ in range(2):
        code, _out, err = run(home, "run-once")
        assert code == 0, err
        pending = list((home / "jobs" / "pending").glob("*.json"))
        assert len(pending) == 1
        job = json.loads(pending[0].read_text(encoding="utf-8"))
        done = {"job_id": job["job_id"], "output": {}}
        (home / "jobs" / "done" / f"{job['job_id']}.json").write_text(json.dumps(done), encoding="utf-8")
        code, _out, err = run(home, "complete-job", job["job_id"])
        assert code == 0, err
    found = tasks(home)
    assert len(found) == 1
    assert found[0]["status"] == "failed"
    assert "score" in (found[0]["error"] or "")
    code, _out, err = run(home, "run-once")
    assert code == 0, err
    assert not list((home / "jobs" / "pending").glob("*.json"))


def test_stop_budget(home: Path):
    pricing = json.loads((home / "config" / "pricing.json").read_text(encoding="utf-8"))
    pricing["daily_budget_cny"] = 0
    (home / "config" / "pricing.json").write_text(json.dumps(pricing, ensure_ascii=False, indent=2), encoding="utf-8")
    write_brief(home, "one.md", "## 预算探针话题\nhttps://example.com/budget\n停掉。\n")
    assert run(home, "ingest", "--source", "inbox_drop")[0] == 0
    run(home, "run-once")
    from tests.support import cards as load_cards

    spend = load_cards(home)[0]
    code, out, err = run(home, "decide", spend["id"], "stop")
    assert code == 0, err
    assert "停止" in out
    assert tasks(home)[0]["status"] == "failed"
    app = App(home)
    entries = json.loads((home / "config" / "decisions.json").read_text(encoding="utf-8"))["entries"]
    assert any(entry["scope"] == "budget_stop" and entry["day"] == app.today() for entry in entries)


def test_source_has_no_x_write_api():
    root = Path(__file__).resolve().parents[1] / "media_hub"
    blob = "\n".join(path.read_text(encoding="utf-8") for path in root.rglob("*.py"))
    for banned in ("statuses/update", "friendships/create", "favorites/create", "direct_messages"):
        assert banned not in blob
    assert "https://x.com/intent/post?text=" in blob
