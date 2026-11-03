"""测试里用的离线工人和台账读取。"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from media_hub.cli import main


def connect(home: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(home / "data" / "hub.db")
    conn.row_factory = sqlite3.Row
    return conn


def rows(home: Path, sql: str, args: tuple = ()) -> list[dict]:
    conn = connect(home)
    try:
        return [dict(row) for row in conn.execute(sql, args)]
    finally:
        conn.close()


def load_json_field(value: str | None):
    if not value:
        return {}
    return json.loads(value)


def tasks(home: Path) -> list[dict]:
    found = rows(home, "SELECT * FROM tasks ORDER BY rowid")
    for task in found:
        task["input_json"] = load_json_field(task.get("input_json"))
        task["output_json"] = load_json_field(task.get("output_json"))
    return found


def events(home: Path) -> list[dict]:
    found = rows(home, "SELECT * FROM events ORDER BY rowid")
    for event in found:
        event["payload"] = load_json_field(event.get("payload"))
    return found


def cards(home: Path) -> list[dict]:
    found = rows(home, "SELECT * FROM cards ORDER BY rowid")
    for card in found:
        card["body"] = load_json_field(card.get("body"))
        card["options"] = json.loads(card["options"]) if card.get("options") else []
    return found


def posts(home: Path) -> list[dict]:
    return rows(home, "SELECT * FROM posts ORDER BY rowid")


def costs(home: Path) -> list[dict]:
    return rows(home, "SELECT * FROM costs ORDER BY rowid")


def dump_state(home: Path) -> str:
    lines = []
    for task in tasks(home):
        lines.append(
            f"task {task['skill']} {task['status']} round={task['round']} "
            f"bundle={task['bundle_id']} err={task['error']}"
        )
    for event in events(home):
        if event["origin"] == "external" or event["type"] in {"ready_for_daily", "revision_needed", "review_blocked"}:
            lines.append(f"event {event['type']} {event['status']} {event['title']}")
    pending = list((home / "jobs" / "pending").glob("*.json"))
    lines.append("pending " + ", ".join(path.stem for path in pending))
    return "\n".join(lines)


def run(home: Path, *args: str) -> tuple[int, str, str]:
    import io
    from contextlib import redirect_stderr, redirect_stdout

    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(["--home", str(home), *args])
    return code, out.getvalue(), err.getvalue()


def meta_for(title: str) -> tuple[list[str], str, str]:
    if "场记板" in title:
        return ["场记板实验"], "场记板实验", "制作教训"
    if "毛发" in title:
        return ["comfyui-hair"], "毛发成本", "成本反差"
    if "达芬奇" in title:
        return ["davinci-grade"], "达芬奇调色", "工具对比"
    if "【重要】" in title:
        return ["cost-gap"], "成本依据", "制作教训"
    return ["misc"], "其他", "行业八卦"


def versions_for(title: str) -> tuple[str, str]:
    if "【禁词】" in title:
        return (
            "首先我觉得这个功能真的离谱，哈哈你们用过吗？",
            "首先这事真的离谱，你们试过没有？",
        )
    if "【无出处】" in title:
        return (
            "这个节点把渲染成本直接砍掉 40%，卧槽，你们工作室还在用手K吗？",
            "渲染报价写着 40%，真的离谱，你们信这个数吗？",
        )
    if "【重要】" in title:
        return (
            "卧槽，这个报价我看了三眼还是觉得悬。以我们组的夜班，机器比人先累。你们是先砍镜头，还是先加人？",
            "真的，这种工具我不会先吹效果。先问它省不省夜班。你们工作室会为它改流程吗？",
        )
    text_a = (
        f"卧槽，{title}这事我看完真的离谱。以我们组的排期，这会直接改晚上的渲染队列。"
        "你们是先改流程，还是先观望一轮？"
    )
    text_b = (
        f"哈哈，{title}我第一反应不是效果，是排期。达芬奇里我有把握，渲染队列是按小时烧的。"
        "你站省时间，还是站手修？"
    )
    return text_a, text_b


def _ground_draft(text: str, job: dict) -> str:
    """演示工人：数字必须来自原文，文末带原文链接。特殊坏稿不走这里。"""
    incoming = job.get("input") or {}
    source = incoming.get("source_text") or ""
    status = incoming.get("source_text_status") or ""
    if status != "ok":
        text = re.sub(r"\d+(?:\.\d+)?", "", text)
    else:

        def keep(match: re.Match) -> str:
            token = match.group(0)
            return token if token in source else ""

        text = re.sub(r"\d+(?:\.\d+)?", keep, text)
    url = incoming.get("url") or ""
    if url and "原文" not in text:
        text = text.rstrip() + f"\n原文 {url}"
    return text


def scripted_worker(job: dict) -> dict:
    """按标题回固定 JSON。禁词和无出处会一直犯，用来把审查打满三轮。"""
    skill = job["skill"]
    title = (job.get("input") or {}).get("title") or ""
    rnd = int(job.get("round") or 1)
    tags, topic_class, hook = meta_for(title)
    if skill == "topic_score":
        score = 0.2 if "【低分】" in title else 0.91
        return {
            "score": score,
            "heat": 0.7,
            "relevance": 0.4 if score < 0.6 else 0.9,
            "engagement": 0.6,
            "already_covered": False,
            "is_political": False,
            "tags": tags,
            "topic_class": topic_class,
            "hook_type": hook,
            "reason": "离线工人按标题给的分",
        }
    if skill == "x_post_writer":
        text_a, text_b = versions_for(title)
        if "【" not in title:
            text_a = _ground_draft(text_a, job)
            text_b = _ground_draft(text_b, job)
        return {
            "versions": [
                {"id": "A", "text": text_a, "hook": "钩子", "judgment": "判断", "question": "问题"},
                {"id": "B", "text": text_b, "hook": "钩子", "judgment": "判断", "question": "问题"},
            ],
            "claims": [],
            "tags": tags,
            "topic_class": topic_class,
            "hook_type": hook,
        }
    if skill == "cover_prompt":
        return {
            "aspect": "16:9",
            "title_zh": "今晚少排一版",
            "style": "日式3D动画，真实光照和材质",
            "prompts": ["16:9，日式 3D 动画电影静帧，真实光照和材质，不要画面内文字"],
        }
    if skill == "fact_check":
        return {"verdict": "pass", "issues": []}
    if skill == "reviewer":
        if "【重要】" in title and rnd == 1:
            return {
                "verdict": "revise",
                "issues": [{"severity": "important", "code": "thin", "message": "判断缺了成本依据"}],
            }
        return {
            "verdict": "pass",
            "issues": [{"severity": "suggestion", "code": "tone", "message": "可以再短一点"}],
        }
    raise AssertionError(f"测试工人不认识技能 {skill}")


def drain(home: Path, responder=scripted_worker, max_cycles: int = 40) -> None:
    last_queued = None
    for _ in range(max_cycles):
        code, _out, err = run(home, "run-once")
        if code != 0:
            raise AssertionError(err + "\n" + dump_state(home))
        pending = sorted((home / "jobs" / "pending").glob("*.json"))
        queued = [task for task in tasks(home) if task["status"] == "queued"]
        if not pending:
            if not queued:
                return
            if last_queued == len(queued):
                raise AssertionError("有任务停在排队，没有派发出去\n" + dump_state(home))
            last_queued = len(queued)
            continue
        for path in pending:
            job = json.loads(path.read_text(encoding="utf-8"))
            done = {
                "job_id": job["job_id"],
                "output": responder(job),
                "usage": {"input_tokens": 50, "output_tokens": 80},
                "model": "test-worker",
            }
            target = home / "jobs" / "done" / f"{job['job_id']}.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
            code, _out, err = run(home, "complete-job", job["job_id"])
            if code != 0:
                raise AssertionError(err + "\n" + dump_state(home))
    raise AssertionError("流水线在限定轮数内没有停下来\n" + dump_state(home))


def write_brief(home: Path, name: str, body: str) -> None:
    folder = home / "inbox_drop"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(body, encoding="utf-8")
