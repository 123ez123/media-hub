"""流水线：入库、按规则路由、派发模型或外部工人、回写、拍板。"""

from __future__ import annotations

import json
import os
import re

from media_hub import llm
from media_hub.cards import make_card, option_ids, publish
from media_hub.checks import apply_local_checks, blocking, merge_issues, normalize_severity, wont_do_hit
from media_hub.context import App
from media_hub.costs import record_estimate, settle_actual, would_exceed
from media_hub.db import (
    exists_task,
    external_dedupe_exists,
    get_card,
    get_event,
    get_task,
    get_task_by_job,
    insert_card,
    insert_event,
    insert_post,
    list_cards,
    list_events,
    list_tasks,
    session,
    update_card,
    update_event_payload,
    update_event_status,
    update_task,
)
from media_hub.decisions import (
    add_budget_grant,
    add_budget_stop,
    add_image_spend,
    add_wont_do,
    budget_stopped,
    load_entries,
    relevant_decisions,
    sync_decisions,
)
from media_hub.errors import HubError, InvalidOutput
from media_hub.events import build_external_event, build_internal_event
from media_hub.image.backend import MockImageBackend
from media_hub.jobs import archive_job, list_pending, read_done, unwrap_done, write_pending
from media_hub.articles import fetch_article
from media_hub.posts import intent_url
from media_hub.providers import DEEPSEEK_BASE, DEEPSEEK_MODEL, deepseek_key, mock_completion, provider_for
from media_hub.profiles import (
    actual_call_cny,
    assert_review_independent,
    estimate_call_cny,
    get_profile,
    load_profiles,
    pricing_for,
)
from media_hub.rules import load_rules, rule_matches
from media_hub.skills import load_skill
from media_hub.sources import load_items
from media_hub.util import new_id

ACTIVE_OR_DONE = ("failed",)


def ingest(app: App, source: str | None = None, *, live: bool = False) -> dict:
    items = load_items(app, source, live=live)
    inserted = 0
    discarded = 0
    with session(app) as conn:
        for item in items:
            event = build_external_event(app, item)
            if external_dedupe_exists(conn, event["dedupe_key"]):
                discarded += 1
                continue
            insert_event(conn, event)
            inserted += 1
    return {"inserted": inserted, "discarded": discarded, "seen": len(items)}


def run_once(app: App) -> dict:
    with session(app) as conn:
        sync_decisions(app, conn)
    harvested = harvest_done_jobs(app)
    routed, notices = route_events(app)
    _append_notices(app, notices)
    dispatched = dispatch_queued(app)
    with session(app) as conn:
        tasks = list_tasks(conn)
    counts: dict[str, int] = {}
    for task in tasks:
        counts[task["status"]] = counts.get(task["status"], 0) + 1
    return {
        "harvested": harvested,
        "routed": routed,
        "dispatched": dispatched,
        "queued": counts.get("queued", 0),
        "waiting_worker": counts.get("waiting_worker", 0),
        "waiting_human": counts.get("waiting_human", 0),
        "done": counts.get("done", 0),
        "failed": counts.get("failed", 0),
    }


def harvest_done_jobs(app: App) -> int:
    found = 0
    for job in list_pending(app):
        done_path = app.home / "jobs" / "done" / f"{job['job_id']}.json"
        if not done_path.exists():
            continue
        complete_job(app, job["job_id"])
        found += 1
    return found


def route_events(app: App) -> tuple[int, list[dict]]:
    total = 0
    notices: list[dict] = []
    for _ in range(20):
        count, notes = _route_pass(app)
        total += count
        notices.extend(notes)
        if count == 0:
            break
    return total, notices


def _route_pass(app: App) -> tuple[int, list[dict]]:
    rules = load_rules(app)
    notices: list[dict] = []
    skills: dict[str, dict] = {}
    with session(app) as conn:
        pending = list_events(conn, status="new")
        if not pending:
            return 0, []
        for event in pending:
            hits = 0
            held = False
            for rule in rules:
                if not rule_matches(rule, event):
                    continue
                hits += 1
                if rule["action"] == "hold_for_daily":
                    held = True
                    if rule["tell"] == "always":
                        notices.append(
                            {
                                "at": app.now(),
                                "rule": rule["name"],
                                "event_id": event["id"],
                                "title": event["title"],
                                "situation": "held",
                            }
                        )
                    continue
                if not rule["skill"]:
                    raise HubError(f"规则 {rule['name']} 没有技能")
                if rule["skill"] not in skills:
                    skills[rule["skill"]] = load_skill(app, rule["skill"])
                skill = skills[rule["skill"]]
                if rule.get("dedupe") and _duplicate_work(conn, event, rule, skill):
                    continue
                if _filtered_before_model(conn, app, event, rule, skill):
                    continue
                _enqueue(conn, app, event, rule)
            if held:
                update_event_status(conn, event["id"], "held")
            elif hits:
                update_event_status(conn, event["id"], "routed")
            else:
                update_event_status(conn, event["id"], "ignored")
    return len(pending), notices


def _duplicate_work(conn, event: dict, rule: dict, skill: dict) -> bool:
    bundle_id = event.get("bundle_id") or event["id"]
    rnd = int((event.get("payload") or {}).get("round") or 1)
    if skill.get("dedupe_on") == "bundle":
        return exists_task(
            conn,
            skill=rule["skill"],
            bundle_id=bundle_id,
            exclude_status=ACTIVE_OR_DONE,
        )
    return exists_task(
        conn,
        skill=rule["skill"],
        dedupe_key=event.get("dedupe_key") or "",
        round_=rnd,
        exclude_status=ACTIVE_OR_DONE,
    )


def _filtered_before_model(conn, app: App, event: dict, rule: dict, skill: dict) -> bool:
    checks = skill.get("pre_checks") or []
    if not any(item.get("type") == "wont_do_filter" for item in checks):
        return False
    hit = wont_do_hit(app, event)
    if not hit:
        return False
    now = app.now()
    bundle_id = event.get("bundle_id") or event["id"]
    task = {
        "id": new_id("task"),
        "event_id": event["id"],
        "rule_name": rule["name"],
        "skill": rule["skill"],
        "model_profile": rule.get("model_profile") or "",
        "status": "done",
        "attempt": 1,
        "max_attempts": rule["max_attempts"],
        "round": 1,
        "group_name": rule["group"],
        "parallel": bool(rule["parallel"]),
        "tell": rule["tell"],
        "dedupe_key": event.get("dedupe_key") or "",
        "bundle_id": bundle_id,
        "input_json": {"title": event["title"], "summary": event.get("summary"), "url": event.get("url")},
        "output_json": {
            "filtered": True,
            "model_called": False,
            "decision_id": hit.get("id"),
            "reason": hit.get("summary") or "",
            "keyword": _matched_keyword(hit, event),
        },
        "created_at": now,
        "updated_at": now,
    }
    from media_hub.db import insert_task

    insert_task(conn, task)
    _emit(
        conn,
        app,
        event,
        "topic_filtered",
        score=0,
        round=1,
        reason=hit.get("summary") or "",
        decision_id=hit.get("id"),
        filtered=True,
        versions=[],
        claims=[],
        tags=[],
    )
    return True


def _matched_keyword(entry: dict, event: dict) -> str:
    blob = f"{event.get('title') or ''}\n{event.get('summary') or ''}"
    for keyword in entry.get("match") or []:
        if keyword and str(keyword) in blob:
            return str(keyword)
    return ""


def _enqueue(conn, app: App, event: dict, rule: dict) -> None:
    from media_hub.db import insert_task

    now = app.now()
    payload = event.get("payload") or {}
    insert_task(
        conn,
        {
            "id": new_id("task"),
            "event_id": event["id"],
            "rule_name": rule["name"],
            "skill": rule["skill"],
            "model_profile": rule.get("model_profile") or "",
            "status": "queued",
            "attempt": 1,
            "max_attempts": int(rule["max_attempts"]),
            "round": int(payload.get("round") or 1),
            "group_name": rule["group"],
            "parallel": bool(rule["parallel"]),
            "tell": rule["tell"],
            "dedupe_key": event.get("dedupe_key") or "",
            "bundle_id": event.get("bundle_id") or payload.get("bundle_id") or event["id"],
            "input_json": {},
            "output_json": {},
            "created_at": now,
            "updated_at": now,
        },
    )


def dispatch_queued(app: App) -> int:
    with session(app) as conn:
        queued = list_tasks(conn, status="queued")
        inflight = [
            task
            for task in list_tasks(conn)
            if task["status"] in {"running", "waiting_worker", "waiting_human"} and not task["parallel"]
        ]
    blocked = {task["group_name"] for task in inflight}
    dispatched = 0
    for task in queued:
        if not task["parallel"] and task["group_name"] in blocked:
            continue
        dispatch_one(app, task["id"])
        dispatched += 1
        if not task["parallel"]:
            blocked.add(task["group_name"])
    return dispatched


def dispatch_one(app: App, task_id: str) -> None:
    new_cards: list[dict] = []
    job = None
    with session(app) as conn:
        task = get_task(conn, task_id)
        if task is None or task["status"] != "queued":
            return
        event = get_event(conn, task["event_id"])
        if event is None:
            update_task(conn, task_id, status="failed", error="事件不存在", updated_at=app.now())
            return
        skill = load_skill(app, task["skill"])
        incoming = _build_input(app, task, event)
        if task["skill"] == "reviewer":
            try:
                assert_review_independent(
                    load_profiles(app),
                    incoming.get("writer_profile") or "writer",
                    task["model_profile"],
                )
            except HubError as exc:
                update_task(conn, task_id, status="failed", error=str(exc), input_json=incoming, updated_at=app.now())
                return
        if skill.get("execution") == "local":
            update_task(
                conn,
                task_id,
                status="done",
                input_json=incoming,
                output_json={"model_called": False, "note": "本地技能不在这条派发路径里执行"},
                updated_at=app.now(),
            )
            return
        provider = provider_for(app, task["model_profile"])
        if provider == "mock":
            try:
                new_cards.extend(
                    _apply_output(
                        conn,
                        app,
                        task,
                        mock_completion(task["skill"], incoming),
                        model_called=False,
                        model_name="mock",
                    )
                )
            except InvalidOutput as exc:
                _retry_or_fail(conn, app, task, str(exc))
        else:
            estimate = estimate_call_cny(app, task["model_profile"])
            entries = load_entries(app)
            if budget_stopped(entries, app.today()):
                update_task(
                    conn,
                    task_id,
                    status="failed",
                    error="今日预算已被叫停",
                    input_json=incoming,
                    updated_at=app.now(),
                )
            elif would_exceed(conn, app, estimate):
                card, created = _park_for_budget(conn, app, task, incoming, estimate)
                if created and card is not None:
                    new_cards.append(card)
            else:
                profile = get_profile(app, task["model_profile"])
                messages = _messages(skill, incoming)
                if provider == "deepseek":
                    key = deepseek_key()
                    if not key:
                        update_task(
                            conn,
                            task_id,
                            status="failed",
                            error="未配置 DEEPSEEK_API_KEY，没有调用接口",
                            input_json=incoming,
                            updated_at=app.now(),
                        )
                        key = ""
                    profile = {
                        **profile,
                        "base_url": DEEPSEEK_BASE,
                        "model": DEEPSEEK_MODEL,
                        "mode": "openai",
                    }
                else:
                    key = ""
                    if profile.get("mode") != "external_worker":
                        key = os.environ.get(profile.get("api_key_env") or "", "").strip()
                if key:
                    update_task(conn, task_id, status="running", input_json=incoming, updated_at=app.now())
                    try:
                        result = llm.chat_complete(
                            base_url=profile["base_url"],
                            api_key=key,
                            model=profile["model"],
                            messages=messages,
                            temperature=float(profile.get("temperature") or 0.2),
                        )
                        output = llm.parse_model_json(result["content"])
                    except (HubError, InvalidOutput, KeyError, IndexError, TypeError) as exc:
                        _retry_or_fail(conn, app, task, "模型调用失败")
                    else:
                        usage = result.get("usage") or {}
                        cost_id = record_estimate(
                            conn,
                            app,
                            task_id=task_id,
                            profile_name=profile["name"],
                            model=profile.get("model") or "",
                        )
                        amount = actual_call_cny(
                            app,
                            profile["name"],
                            int(usage.get("input_tokens") or 0),
                            int(usage.get("output_tokens") or 0),
                        )
                        settle_actual(
                            conn,
                            app,
                            cost_id=cost_id,
                            task_id=task_id,
                            profile_name=profile["name"],
                            model=profile.get("model") or "",
                            amount_cny=amount,
                            input_tokens=int(usage.get("input_tokens") or 0),
                            output_tokens=int(usage.get("output_tokens") or 0),
                        )
                        update_task(conn, task_id, cost_id=cost_id)
                        task = get_task(conn, task_id)
                        try:
                            new_cards.extend(
                                _apply_output(
                                    conn,
                                    app,
                                    task,
                                    output,
                                    model_called=True,
                                    model_name=profile.get("model") or "",
                                )
                            )
                        except InvalidOutput as exc:
                            _retry_or_fail(conn, app, task, str(exc))
                elif provider != "deepseek":
                    job_id = new_id("job")
                    cost_id = record_estimate(
                        conn,
                        app,
                        task_id=task_id,
                        profile_name=profile["name"],
                        model=profile.get("model") or "",
                    )
                    job = _job_package(app, task, skill, incoming, messages, job_id)
                    update_task(
                        conn,
                        task_id,
                        status="waiting_worker",
                        job_id=job_id,
                        cost_id=cost_id,
                        input_json=incoming,
                        error=None,
                        updated_at=app.now(),
                    )
    if job is not None:
        write_pending(app, job)
    if new_cards:
        publish(app, new_cards)


def complete_job(app: App, job_id: str) -> dict:
    new_cards: list[dict] = []
    with session(app) as conn:
        task = get_task_by_job(conn, job_id)
        if task is None:
            raise HubError(f"没有这张工单：{job_id}")
        if task["status"] == "waiting_worker":
            data = read_done(app, job_id)
            output, usage, model_name = unwrap_done(data)
            if _worker_error(output):
                _retry_or_fail(conn, app, task, str(output.get("error") or "外部工人报告失败"))
            else:
                if usage:
                    amount = actual_call_cny(
                        app,
                        task["model_profile"],
                        int(usage.get("input_tokens") or 0),
                        int(usage.get("output_tokens") or 0),
                    )
                    settle_actual(
                        conn,
                        app,
                        cost_id=task.get("cost_id"),
                        task_id=task["id"],
                        profile_name=task["model_profile"],
                        model=model_name or task["model_profile"],
                        amount_cny=amount,
                        input_tokens=usage.get("input_tokens"),
                        output_tokens=usage.get("output_tokens"),
                    )
                task = get_task(conn, task["id"])
                try:
                    new_cards.extend(
                        _apply_output(
                            conn,
                            app,
                            task,
                            output,
                            model_called=True,
                            model_name=model_name or "",
                        )
                    )
                except InvalidOutput as exc:
                    _retry_or_fail(conn, app, task, str(exc))
        elif task["status"] not in {"done", "waiting_human", "failed"}:
            raise HubError(f"任务不在 waiting_worker：{task['status']}")
        final = get_task(conn, task["id"])
    archive_job(app, job_id)
    if new_cards:
        publish(app, new_cards)
    if final and final["status"] == "done" and final["skill"] in {
        "longform_outline",
        "longform_master",
        "x_article",
        "wechat",
        "zhihu",
        "xiaohongshu",
    }:
        from media_hub.longform import finalize_after_platform, finish_saved_master, publish_notion

        lf_id = (final.get("input_json") or {}).get("longform_id") or ""
        if final["skill"] == "longform_master":
            finish_saved_master(app, lf_id)
        elif final["skill"] == "longform_outline":
            publish_notion(app, lf_id)
        else:
            finalize_after_platform(app, lf_id)
    return {
        "job_id": job_id,
        "task_id": final["id"] if final else "",
        "skill": final["skill"] if final else "",
        "status": final["status"] if final else "",
        "cards": [card["id"] for card in new_cards],
    }


def _worker_error(output: dict) -> bool:
    if "error" not in output:
        return False
    return not any(
        key in output
        for key in ("versions", "score", "issues", "prompts", "verdict", "outline", "master", "markdown", "slides", "caption")
    )


def _retry_or_fail(conn, app: App, task: dict, message: str) -> None:
    attempt = int(task["attempt"])
    if attempt < int(task["max_attempts"]):
        update_task(
            conn,
            task["id"],
            status="queued",
            attempt=attempt + 1,
            error=message,
            job_id=None,
            updated_at=app.now(),
        )
        return
    update_task(conn, task["id"], status="failed", error=message, updated_at=app.now())


def _park_for_budget(conn, app: App, task: dict, incoming: dict, estimate: float) -> tuple[dict | None, bool]:
    from media_hub.db import sum_costs

    spent = sum_costs(conn, app.today())
    budget = pricing_for(app, task["model_profile"])["daily_budget_cny"]
    existing = None
    for card in list_cards(conn, status="open", type_="spend"):
        if (card.get("body") or {}).get("purpose") == "model_budget":
            existing = card
            break
    if existing:
        body = existing["body"]
        body.setdefault("task_ids", []).append(task["id"])
        update_card(conn, existing["id"], body=body)
        update_task(
            conn,
            task["id"],
            status="waiting_human",
            block_reason="budget",
            card_id=existing["id"],
            input_json=incoming,
            updated_at=app.now(),
        )
        return existing, False
    card = make_card(
        app,
        type_="spend",
        title="今日模型预算不够了",
        task_id=task["id"],
        body={
            "purpose": "model_budget",
            "detail": f"今天已记 {spent:.4f} 元，下一次预计 {estimate:.4f} 元，日预算 {budget:.4f} 元。不批准就不会调用模型。",
            "estimate_cny": estimate,
            "spent_cny": spent,
            "budget_cny": budget,
            "task_ids": [task["id"]],
        },
        options=[
            {"id": "approve", "label": "批准今天追加一笔预算"},
            {"id": "stop", "label": "今天停止继续调用"},
        ],
    )
    insert_card(conn, card)
    update_task(
        conn,
        task["id"],
        status="waiting_human",
        block_reason="budget",
        card_id=card["id"],
        input_json=incoming,
        updated_at=app.now(),
    )
    return card, True


def _build_input(app: App, task: dict, event: dict) -> dict:
    payload = event.get("payload") or {}
    return {
        "title": event.get("title") or "",
        "url": event.get("url") or "",
        "summary": event.get("summary") or "",
        "source": event.get("source") or "",
        "event_type": event.get("type") or "",
        "round": task["round"],
        "bundle_id": task["bundle_id"],
        "score": payload.get("score"),
        "tags": list(payload.get("tags") or []),
        "topic_class": payload.get("topic_class") or "",
        "hook_type": payload.get("hook_type") or "",
        "feedback": payload.get("feedback") or [],
        "human_note": payload.get("human_note") or "",
        "versions": payload.get("versions") or [],
        "claims": payload.get("claims") or [],
        "writer_profile": payload.get("writer_profile") or "",
        "previous_versions": payload.get("previous_versions") or [],
        "must_cite_source": bool(payload.get("must_cite_source")),
        "attribution": payload.get("attribution") or "",
        "rank": payload.get("rank"),
        "source_text": payload.get("source_text") or "",
        "source_text_status": payload.get("source_text_status") or "",
        "key_facts": list(payload.get("key_facts") or []),
        "decisions": relevant_decisions(load_entries(app), task["skill"], event),
    }


def _messages(skill: dict, incoming: dict) -> list[dict]:
    system = skill["body"] + "\n\n只输出一个 JSON 对象，不要 Markdown，不要解释。"
    user = json.dumps({"任务输入": incoming}, ensure_ascii=False, indent=2)
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def _job_package(app: App, task: dict, skill: dict, incoming: dict, messages: list[dict], job_id: str) -> dict:
    return {
        "job_id": job_id,
        "task_id": task["id"],
        "skill": task["skill"],
        "model_profile": task["model_profile"],
        "bundle_id": task["bundle_id"],
        "round": task["round"],
        "instructions_zh": (
            "阅读 skill_markdown 和 input。把结果写成 JSON 放到 jobs/done/"
            f"{job_id}.json 的 output 字段。不要发帖，不要点赞，不要关注，不要回复，不要私信，"
            "也不要假装任务已经完成。用量写在 usage.input_tokens 和 usage.output_tokens。"
        ),
        "skill_path": skill.get("path") or "",
        "skill_markdown": skill.get("body") or "",
        "output_hint": skill.get("output_hint") or "",
        "input": incoming,
        "messages": messages,
        "created_at": app.now(),
    }


def _apply_output(
    conn,
    app: App,
    task: dict,
    output: dict,
    *,
    model_called: bool,
    model_name: str,
) -> list[dict]:
    if task["skill"] in {"longform_outline", "longform_master", "x_article", "wechat", "zhihu", "xiaohongshu"}:
        from media_hub.longform import apply_worker_output

        apply_worker_output(conn, app, task, output)
        _done(conn, app, task, output)
        return []
    skill = load_skill(app, task["skill"])
    event = get_event(conn, task["event_id"])
    if event is None:
        raise HubError("任务对应的事件不见了")
    normalized = _normalize(task["skill"], output, skill)
    normalized["_model_called"] = model_called
    normalized["_model_name"] = model_name
    incoming = task.get("input_json") or {}
    cards: list[dict] = []
    if task["skill"] == "topic_score":
        _finish_score(conn, app, task, event, normalized)
    elif task["skill"] == "x_post_writer":
        _finish_writer(conn, app, task, event, incoming, normalized)
    elif task["skill"] == "cover_prompt":
        _finish_cover(conn, app, task, event, incoming, normalized)
    elif task["skill"] in {"fact_check", "reviewer"}:
        _finish_check(conn, app, task, event, incoming, skill, normalized, cards)
    else:
        raise HubError(f"不认识的技能 {task['skill']}")
    return [card for card in cards if card]


def _normalize(skill_name: str, output: dict, skill: dict) -> dict:
    data = dict(output)
    if skill.get("readonly"):
        if any(key in data for key in ("rewrite", "revised_text", "versions")):
            data.pop("rewrite", None)
            data.pop("revised_text", None)
            data.pop("versions", None)
            data["_ignored_rewrite"] = True
    if skill_name == "topic_score":
        if "score" not in data:
            raise InvalidOutput("选题结果缺少 score")
        score = float(data["score"])
        if not 0 <= score <= 1:
            raise InvalidOutput("score 必须在 0 到 1 之间")
        data["score"] = score
        data["is_political"] = bool(data.get("is_political"))
        data["already_covered"] = bool(data.get("already_covered"))
        data["tags"] = [str(tag) for tag in (data.get("tags") or [])]
        data["hook_type"] = str(data.get("hook_type") or "")
        data["topic_class"] = str(data.get("topic_class") or "")
        data["reason"] = str(data.get("reason") or "")
        return data
    if skill_name == "x_post_writer":
        versions = data.get("versions")
        if not isinstance(versions, list) or len(versions) < 2:
            raise InvalidOutput("文案至少要两个版本")
        cleaned = []
        for index, version in enumerate(versions):
            if isinstance(version, str):
                version = {"text": version}
            if not isinstance(version, dict):
                raise InvalidOutput("文案版本必须是对象")
            text = str(version.get("text") or "").strip()
            if not text:
                raise InvalidOutput("文案版本是空的")
            cleaned.append(
                {
                    "id": str(version.get("id") or chr(ord("A") + index)),
                    "text": text,
                    "hook": str(version.get("hook") or ""),
                    "judgment": str(version.get("judgment") or ""),
                    "question": str(version.get("question") or ""),
                }
            )
        data["versions"] = cleaned
        claims = data.get("claims") or []
        data["claims"] = [claim for claim in claims if isinstance(claim, dict)]
        data["tags"] = [str(tag) for tag in (data.get("tags") or [])]
        data["topic_class"] = str(data.get("topic_class") or "")
        data["hook_type"] = str(data.get("hook_type") or "")
        return data
    if skill_name == "cover_prompt":
        prompts = data.get("prompts")
        if not isinstance(prompts, list) or not prompts:
            raise InvalidOutput("封面结果缺少 prompts")
        title = str(data.get("title_zh") or "").strip()
        if not title:
            raise InvalidOutput("封面结果缺少 title_zh")
        aspect = str(data.get("aspect") or "16:9")
        if aspect not in {"16:9", "1:1"}:
            aspect = "16:9"
        data["prompts"] = [str(item) for item in prompts]
        data["title_zh"] = title
        data["aspect"] = aspect
        data["style"] = str(data.get("style") or "")
        return data
    if skill_name in {"fact_check", "reviewer"}:
        issues = data.get("issues") or []
        if not isinstance(issues, list):
            raise InvalidOutput("issues 必须是数组")
        cleaned = []
        for issue in issues:
            if not isinstance(issue, dict):
                raise InvalidOutput("issue 必须是对象")
            try:
                severity = normalize_severity(str(issue.get("severity") or ""))
            except ValueError as exc:
                raise InvalidOutput("issue.severity 只能是 block、important 或 suggestion") from exc
            message = str(issue.get("message") or "").strip()
            if not message:
                raise InvalidOutput("issue 缺少 message")
            cleaned.append(
                {
                    "severity": severity,
                    "code": str(issue.get("code") or ""),
                    "message": message,
                    "span": str(issue.get("span") or ""),
                }
            )
        data["issues"] = cleaned
        data["verdict"] = data.get("verdict") or ("revise" if blocking(cleaned) else "pass")
        return data
    raise HubError(f"不认识的技能 {skill_name}")


def _finish_score(conn, app: App, task: dict, event: dict, output: dict) -> None:
    filtered = output.get("is_political") or output.get("already_covered")
    article = {"text": "", "key_facts": [], "status": ""}
    if not filtered:
        article = fetch_article(app, event.get("url") or "", summary=event.get("summary") or "")
    _emit(
        conn,
        app,
        event,
        "topic_filtered" if filtered else "scored_topic",
        score=0 if filtered else output["score"],
        tags=output.get("tags") or [],
        topic_class=output.get("topic_class") or "",
        hook_type=output.get("hook_type") or "",
        writer_profile=task["model_profile"],
        round=1,
        reason=output.get("reason") or "",
        filtered=bool(filtered),
        versions=[],
        claims=[],
        source_text=article.get("text") or "",
        source_text_status=article.get("status") or "",
        key_facts=article.get("key_facts") or [],
    )
    _done(conn, app, task, output)


def _finish_writer(conn, app: App, task: dict, event: dict, incoming: dict, output: dict) -> None:
    _emit(
        conn,
        app,
        event,
        "draft",
        score=incoming.get("score") if incoming.get("score") is not None else 0,
        tags=output.get("tags") or incoming.get("tags") or [],
        topic_class=output.get("topic_class") or incoming.get("topic_class") or "",
        hook_type=output.get("hook_type") or incoming.get("hook_type") or "",
        writer_profile=task["model_profile"],
        versions=output["versions"],
        claims=output.get("claims") or [],
        round=int(task["round"]),
        summary=incoming.get("summary") or event.get("summary") or "",
        source_url=incoming.get("url") or event.get("url") or "",
        feedback=[],
        human_note=incoming.get("human_note") or "",
        must_cite_source=bool(incoming.get("must_cite_source")),
        attribution=incoming.get("attribution") or "",
        rank=incoming.get("rank"),
        source_text=incoming.get("source_text") or "",
        source_text_status=incoming.get("source_text_status") or "",
        key_facts=list(incoming.get("key_facts") or []),
    )
    _done(conn, app, task, output)


def _finish_cover(conn, app: App, task: dict, event: dict, incoming: dict, output: dict) -> None:
    image_rel = ""
    image_kind = "placeholder"
    image_error = ""
    try:
        dest = app.home / "hub" / "covers" / f"{task['bundle_id']}.png"
        MockImageBackend().generate(
            app,
            prompt="\n".join(output["prompts"]),
            title=output["title_zh"],
            dest=dest,
            aspect=output["aspect"],
        )
        image_rel = f"covers/{dest.name}"
    except Exception as exc:  # 占位图失败不挡提示词
        image_kind = "placeholder_failed"
        image_error = str(exc)
    payload_extra = {
        "prompts": output["prompts"],
        "title_zh": output["title_zh"],
        "aspect": output["aspect"],
        "style": output.get("style") or "",
        "image_rel": image_rel,
        "image_kind": image_kind,
        "round": int(task["round"]),
        "score": incoming.get("score") if incoming.get("score") is not None else 0,
        "writer_profile": incoming.get("writer_profile") or task["model_profile"],
    }
    if image_error:
        payload_extra["image_error"] = image_error
    _emit(conn, app, event, "cover_ready", **payload_extra)
    stored = dict(output)
    stored["image_rel"] = image_rel
    stored["image_kind"] = image_kind
    _done(conn, app, task, stored)
    _maybe_ready(conn, app, task["bundle_id"])


def _finish_check(conn, app, task, event, incoming, skill, output, cards: list[dict]) -> None:
    versions = incoming.get("versions") or []
    text = "\n".join(version.get("text") or "" for version in versions)
    claims = [claim for claim in (incoming.get("claims") or []) if isinstance(claim, dict)]
    local_issues = apply_local_checks(
        skill,
        text=text,
        claims=claims,
        source_url=incoming.get("url") or "",
        must_cite=bool(incoming.get("must_cite_source")),
        source_text=incoming.get("source_text") or "",
        source_text_status=incoming.get("source_text_status") or "",
    )
    model_issues = output.get("issues") or []
    issues = merge_issues(model_issues, local_issues)
    stored = dict(output)
    stored["issues"] = issues
    stored["local_issues"] = local_issues
    stored["model_issues"] = model_issues
    hard = blocking(issues)
    suggestions = [issue for issue in issues if issue.get("severity") == "suggestion"]
    if hard:
        if int(task["round"]) >= 3:
            card = make_card(
                app,
                type_="creative_direction",
                title=f"文案三次审查未通过：{event.get('title') or ''}",
                task_id=task["id"],
                body={
                    "reason": "同一稿已满 3 轮，仍有阻断或重要问题",
                    "issues": hard,
                    "versions": versions,
                    "bundle_id": task["bundle_id"],
                    "round": int(task["round"]),
                    "detail": "；".join(issue["message"] for issue in hard),
                },
                options=[
                    {"id": "force_pass", "label": "放行，进入今日待选"},
                    {"id": "drop", "label": "放弃这条"},
                    {"id": "retry", "label": "按备注再写一轮"},
                ],
            )
            insert_card(conn, card)
            cards.append(card)
            update_task(
                conn,
                task["id"],
                status="waiting_human",
                block_reason="review",
                card_id=card["id"],
                output_json=stored,
                updated_at=app.now(),
            )
            _emit(
                conn,
                app,
                event,
                "review_blocked",
                round=int(task["round"]),
                score=incoming.get("score") if incoming.get("score") is not None else 0,
                issues=hard,
                versions=versions,
                claims=claims,
            )
            return
        _emit(
            conn,
            app,
            event,
            "revision_needed",
            round=int(task["round"]) + 1,
            score=incoming.get("score") if incoming.get("score") is not None else 0,
            tags=incoming.get("tags") or [],
            topic_class=incoming.get("topic_class") or "",
            hook_type=incoming.get("hook_type") or "",
            writer_profile=incoming.get("writer_profile") or "",
            feedback=hard,
            previous_versions=versions,
            versions=[],
            claims=claims,
            summary=incoming.get("summary") or "",
            source_url=incoming.get("url") or event.get("url") or "",
            human_note=incoming.get("human_note") or "",
        )
        _done(conn, app, task, stored)
        return
    kind = "facts_ok" if task["skill"] == "fact_check" else "review_passed"
    _emit(
        conn,
        app,
        event,
        kind,
        round=int(task["round"]),
        score=incoming.get("score") if incoming.get("score") is not None else 0,
        tags=incoming.get("tags") or [],
        topic_class=incoming.get("topic_class") or "",
        hook_type=incoming.get("hook_type") or "",
        writer_profile=incoming.get("writer_profile") or "",
        versions=versions,
        claims=claims,
        issues=suggestions,
        summary=incoming.get("summary") or "",
        source_url=incoming.get("url") or event.get("url") or "",
    )
    _done(conn, app, task, stored)
    if kind == "review_passed":
        _maybe_ready(conn, app, task["bundle_id"])


def _maybe_ready(conn, app: App, bundle_id: str) -> None:
    if _latest(conn, bundle_id, "ready_for_daily"):
        return
    draft = _latest(conn, bundle_id, "draft")
    review = _latest(conn, bundle_id, "review_passed")
    cover = _latest(conn, bundle_id, "cover_ready")
    fact = _latest(conn, bundle_id, "facts_ok")
    if not draft or not review or not cover:
        return
    if int((draft["payload"] or {}).get("round") or 0) != int((review["payload"] or {}).get("round") or 0):
        return
    issues = []
    for item in (fact, review):
        if item:
            issues.extend((item["payload"] or {}).get("issues") or [])
    cover_payload = cover["payload"] or {}
    _emit(
        conn,
        app,
        draft,
        "ready_for_daily",
        score=draft["payload"].get("score") if draft["payload"].get("score") is not None else 0,
        round=draft["payload"].get("round") or 1,
        versions=draft["payload"].get("versions") or [],
        claims=draft["payload"].get("claims") or [],
        tags=draft["payload"].get("tags") or [],
        topic_class=draft["payload"].get("topic_class") or "",
        hook_type=draft["payload"].get("hook_type") or "",
        writer_profile=draft["payload"].get("writer_profile") or "",
        source_url=draft.get("url") or "",
        summary=draft.get("summary") or "",
        cover={
            "prompts": cover_payload.get("prompts") or [],
            "title_zh": cover_payload.get("title_zh") or "",
            "aspect": cover_payload.get("aspect") or "",
            "image_rel": cover_payload.get("image_rel") or "",
            "image_kind": cover_payload.get("image_kind") or "",
        },
        issues=issues,
        risk=_risk_text(issues),
    )


def _risk_text(issues: list[dict]) -> str:
    suggestions = [issue["message"] for issue in issues if issue.get("severity") == "suggestion" and issue.get("message")]
    parts = []
    if suggestions:
        parts.append("建议：" + "；".join(suggestions))
    parts.append("本地核查未发现无出处数字或 AI 腔禁词。发布前请再看一眼出处链接。")
    return " ".join(parts)


def _latest(conn, bundle_id: str, type_: str) -> dict | None:
    rows = list_events(conn, type_=type_, bundle_id=bundle_id)
    if not rows:
        return None
    return max(rows, key=lambda item: (int((item["payload"] or {}).get("round") or 0), item.get("rowid") or 0))


def _emit(conn, app: App, parent: dict, type_: str, **updates) -> dict:
    payload = parent.get("payload") or {}
    body = {
        "bundle_id": parent.get("bundle_id") or payload.get("bundle_id") or parent["id"],
        "score": payload.get("score"),
        "tags": list(payload.get("tags") or []),
        "topic_class": payload.get("topic_class") or "",
        "hook_type": payload.get("hook_type") or "",
        "writer_profile": payload.get("writer_profile") or "",
        "versions": payload.get("versions") or [],
        "claims": payload.get("claims") or [],
        "round": payload.get("round") or 1,
        "summary": parent.get("summary") or "",
        "source_url": parent.get("url") or "",
        "must_cite_source": bool(payload.get("must_cite_source")),
        "attribution": payload.get("attribution") or "",
        "rank": payload.get("rank"),
        "source_text": payload.get("source_text") or "",
        "source_text_status": payload.get("source_text_status") or "",
        "key_facts": list(payload.get("key_facts") or []),
    }
    body.update(updates)
    event = build_internal_event(app, parent, type_=type_, payload=body)
    insert_event(conn, event)
    return event


def _done(conn, app: App, task: dict, output: dict) -> None:
    update_task(conn, task["id"], status="done", output_json=output, error=None, updated_at=app.now())


def build_daily_card(app: App) -> dict | None:
    created = None
    with session(app) as conn:
        ready = [
            event
            for event in list_events(conn, type_="ready_for_daily")
            if event["status"] in {"held", "routed", "new"}
        ]
        ready.sort(key=lambda event: (-float((event["payload"] or {}).get("score") or 0), event["title"]))
        limit = int(app.settings()["daily_post_count"])
        today = app.today()
        existing = None
        for card in list_cards(conn, status="open", type_="take_select"):
            if (card.get("body") or {}).get("day") == today:
                existing = card
                break
        used = set()
        items: list[dict] = []
        if existing:
            items = list((existing["body"] or {}).get("items") or [])
            used = {item["bundle_id"] for item in items}
        slots = limit - len(items)
        picked = []
        for event in ready:
            if slots <= 0:
                break
            if event["bundle_id"] in used:
                continue
            picked.append(event)
            slots -= 1
        if not picked and not existing:
            return None
        for event in picked:
            items.append(_card_item(event, len(items) + 1))
        for index, item in enumerate(items, start=1):
            item["index"] = index
        intro = f"今日就绪 {len(items)} 条，配置上限 {limit} 条。"
        options = _take_options(items)
        if existing:
            body = existing["body"]
            body["items"] = items
            body["intro"] = intro
            update_card(conn, existing["id"], body=body, options=options)
            card = existing
            card["body"] = body
            card["options"] = options
        else:
            card = make_card(
                app,
                type_="take_select",
                title="今日待发",
                body={"day": today, "intro": intro, "items": items, "limit": limit},
                options=options,
            )
            insert_card(conn, card)
            created = card
        for event in picked:
            payload = dict(event["payload"] or {})
            payload["card_id"] = card["id"]
            update_event_payload(conn, event["id"], payload)
            update_event_status(conn, event["id"], "carded")
    publish(app, [created] if created else [])
    return created or card


def _card_item(event: dict, index: int) -> dict:
    payload = event["payload"] or {}
    cover = payload.get("cover") or {}
    return {
        "index": index,
        "bundle_id": event["bundle_id"],
        "event_id": event["id"],
        "title": event["title"],
        "url": payload.get("source_url") or event.get("url") or "",
        "score": payload.get("score"),
        "versions": payload.get("versions") or [],
        "cover_prompts": cover.get("prompts") or [],
        "cover_title": cover.get("title_zh") or "",
        "cover_aspect": cover.get("aspect") or "",
        "cover_image": cover.get("image_rel") or "",
        "risk": payload.get("risk") or "",
        "tags": payload.get("tags") or [],
        "topic_class": payload.get("topic_class") or "",
        "hook_type": payload.get("hook_type") or "",
        "key_facts": list(payload.get("key_facts") or []),
        "choice": None,
    }


def _take_options(items: list[dict]) -> list[dict]:
    options = []
    for item in items:
        if item.get("choice"):
            continue
        index = item["index"]
        options.extend(
            [
                {"id": f"{index}A", "label": f"发第{index}条·版本A"},
                {"id": f"{index}B", "label": f"发第{index}条·版本B"},
                {"id": f"skip{index}", "label": f"跳过第{index}条"},
                {"id": f"never{index}", "label": f"以后不要这类（第{index}条）"},
            ]
        )
    options.append({"id": "finish", "label": "结束今日选稿（未选的视为跳过）"})
    return options


def decide(app: App, card_id: str, option: str, note: str = "") -> dict:
    follow: dict = {}
    intents: list[str] = []
    with session(app) as conn:
        from media_hub.db import get_card

        card = get_card(conn, card_id)
        if card is None:
            raise HubError(f"没有这张卡片：{card_id}")
        if card["status"] == "decided":
            raise HubError("卡片已经裁决过了")
        if option not in option_ids(card):
            raise HubError(f"没有这个选项：{option}")
        if card["type"] == "take_select":
            intents = _decide_take(conn, app, card, option, note, follow)
        elif card["type"] == "spend":
            _decide_spend(conn, app, card, option, note, follow)
        elif card["type"] == "creative_direction":
            _decide_creative(conn, app, card, option, note)
        elif card["type"] in {"delete_data", "external_delivery"}:
            update_card(
                conn,
                card["id"],
                status="decided",
                decision=option,
                note=note,
                decided_at=app.now(),
            )
            follow["message"] = "已记下。这一轮不会真的删数据，也不会对外发送。"
        else:
            raise HubError(f"卡片类型不在白名单：{card['type']}")
    if follow.get("wont"):
        add_wont_do(app, **follow["wont"])
    if follow.get("grant") is not None:
        add_budget_grant(app, amount_cny=follow["grant"], source_card_id=card_id, note=note)
    if follow.get("stop"):
        add_budget_stop(app, source_card_id=card_id, note=note)
    if follow.get("image"):
        add_image_spend(app, source_card_id=card_id, note=note)
    publish(app, [])
    return {"card_id": card_id, "option": option, "intents": intents, "message": follow.get("message") or ""}


def _decide_take(conn, app: App, card: dict, option: str, note: str, follow: dict) -> list[str]:
    body = card["body"]
    items = body.get("items") or []
    intents: list[str] = []
    if option == "finish":
        for item in items:
            if not item.get("choice"):
                item["choice"] = "skip"
    else:
        post_match = re.fullmatch(r"(\d+)([ABab])", option)
        skip_match = re.fullmatch(r"skip(\d+)", option)
        never_match = re.fullmatch(r"never(\d+)", option)
        if post_match:
            item = _item_at(items, int(post_match.group(1)))
            _ensure_open_choice(item)
            version = _version_of(item, post_match.group(2).upper())
            post_id = new_id("post")
            link = intent_url(version["text"])
            insert_post(
                conn,
                {
                    "id": post_id,
                    "event_id": item.get("event_id"),
                    "bundle_id": item.get("bundle_id"),
                    "card_id": card["id"],
                    "version": version["id"],
                    "text": version["text"],
                    "cover_prompt": "\n".join(item.get("cover_prompts") or []),
                    "intent_url": link,
                    "status": "ready",
                    "topic_tags": ",".join(item.get("tags") or []),
                    "hook_type": item.get("hook_type") or "",
                    "topic_class": item.get("topic_class") or "",
                    "created_at": app.now(),
                },
            )
            item["choice"] = option
            item["post_id"] = post_id
            item["intent_url"] = link
            intents.append(link)
        elif skip_match:
            item = _item_at(items, int(skip_match.group(1)))
            _ensure_open_choice(item)
            item["choice"] = option
        elif never_match:
            item = _item_at(items, int(never_match.group(1)))
            _ensure_open_choice(item)
            item["choice"] = option
            match = list(item.get("tags") or [])
            if item.get("topic_class"):
                match.append(item["topic_class"])
            follow["wont"] = {
                "match": match,
                "summary": "用户在今日待发里选择了以后不要这类",
                "source_card_id": card["id"],
                "note": note,
            }
        else:
            raise HubError(f"没有这个选项：{option}")
    decided = all(item.get("choice") for item in items)
    update_card(
        conn,
        card["id"],
        body=body,
        options=_take_options(items),
        status="decided" if decided else "open",
        decision=option if decided else card.get("decision"),
        note=note or card.get("note"),
        decided_at=app.now() if decided else None,
    )
    return intents


def _item_at(items: list[dict], index: int) -> dict:
    for item in items:
        if int(item["index"]) == index:
            return item
    raise HubError(f"没有第 {index} 条")


def _ensure_open_choice(item: dict) -> None:
    if item.get("choice"):
        raise HubError("这一条已经选过了")


def _version_of(item: dict, version_id: str) -> dict:
    for version in item.get("versions") or []:
        if str(version.get("id")) == version_id:
            return version
    if version_id == "A" and item.get("versions"):
        return item["versions"][0]
    if version_id == "B" and len(item.get("versions") or []) > 1:
        return item["versions"][1]
    raise HubError(f"没有版本 {version_id}")


def _decide_spend(conn, app: App, card: dict, option: str, note: str, follow: dict) -> None:
    body = card["body"] or {}
    task_ids = list(body.get("task_ids") or [])
    if card.get("task_id") and card["task_id"] not in task_ids:
        task_ids.append(card["task_id"])
    if option == "approve":
        if body.get("purpose") == "image":
            follow["image"] = True
        else:
            follow["grant"] = float(app.settings().get("budget_grant_cny") or 20)
            for task_id in task_ids:
                task = get_task(conn, task_id)
                if task and task["status"] == "waiting_human" and task.get("block_reason") == "budget":
                    update_task(
                        conn,
                        task_id,
                        status="queued",
                        block_reason=None,
                        card_id=None,
                        error=None,
                        updated_at=app.now(),
                    )
        follow["message"] = "已批准这笔花费。模型任务会回到队列，仍然不会伪造完成。"
    elif option == "stop":
        follow["stop"] = True
        for task_id in task_ids:
            task = get_task(conn, task_id)
            if task and task["status"] == "waiting_human":
                update_task(
                    conn,
                    task_id,
                    status="failed",
                    error="用户停止今日超预算调用",
                    updated_at=app.now(),
                )
        follow["message"] = "已停止今天的超预算调用。"
    else:
        raise HubError(f"没有这个选项：{option}")
    update_card(
        conn,
        card["id"],
        status="decided",
        decision=option,
        note=note,
        decided_at=app.now(),
    )


def _decide_creative(conn, app: App, card: dict, option: str, note: str) -> None:
    task = get_task(conn, card["task_id"]) if card.get("task_id") else None
    bundle_id = (card.get("body") or {}).get("bundle_id")
    if option == "drop":
        if task:
            update_task(
                conn,
                task["id"],
                status="done",
                block_reason=None,
                output_json={"dropped": True, "note": note},
                updated_at=app.now(),
            )
    elif option == "force_pass":
        draft = _latest(conn, bundle_id, "draft") if bundle_id else None
        if draft is None:
            raise HubError("找不到要放行的稿子")
        _emit(
            conn,
            app,
            draft,
            "review_passed",
            round=int((draft["payload"] or {}).get("round") or 1),
            score=(draft["payload"] or {}).get("score") or 0,
            versions=(draft["payload"] or {}).get("versions") or [],
            claims=(draft["payload"] or {}).get("claims") or [],
            tags=(draft["payload"] or {}).get("tags") or [],
            topic_class=(draft["payload"] or {}).get("topic_class") or "",
            hook_type=(draft["payload"] or {}).get("hook_type") or "",
            writer_profile=(draft["payload"] or {}).get("writer_profile") or "",
            issues=[],
            human_override=True,
        )
        _maybe_ready(conn, app, bundle_id)
        if not _latest(conn, bundle_id, "ready_for_daily"):
            _emit_ready_without_cover(conn, app, draft)
        if task:
            update_task(conn, task["id"], status="done", block_reason=None, updated_at=app.now())
    elif option == "retry":
        draft = _latest(conn, bundle_id, "draft") if bundle_id else None
        if draft is None:
            raise HubError("找不到要返修的稿子")
        payload = draft["payload"] or {}
        _emit(
            conn,
            app,
            draft,
            "revision_needed",
            round=int(payload.get("round") or 1) + 1,
            score=payload.get("score") if payload.get("score") is not None else 0,
            tags=payload.get("tags") or [],
            topic_class=payload.get("topic_class") or "",
            hook_type=payload.get("hook_type") or "",
            writer_profile=payload.get("writer_profile") or "",
            feedback=[{"severity": "important", "message": note or "按人的备注再写一轮"}],
            previous_versions=payload.get("versions") or [],
            versions=[],
            claims=payload.get("claims") or [],
            human_note=note,
        )
        if task:
            update_task(conn, task["id"], status="done", block_reason=None, updated_at=app.now())
    else:
        raise HubError(f"没有这个选项：{option}")
    update_card(
        conn,
        card["id"],
        status="decided",
        decision=option,
        note=note,
        decided_at=app.now(),
    )


def _emit_ready_without_cover(conn, app: App, draft: dict) -> None:
    payload = draft["payload"] or {}
    _emit(
        conn,
        app,
        draft,
        "ready_for_daily",
        score=payload.get("score") or 0,
        round=payload.get("round") or 1,
        versions=payload.get("versions") or [],
        claims=payload.get("claims") or [],
        tags=payload.get("tags") or [],
        topic_class=payload.get("topic_class") or "",
        hook_type=payload.get("hook_type") or "",
        writer_profile=payload.get("writer_profile") or "",
        cover={"prompts": [], "title_zh": "", "aspect": "", "image_rel": "", "image_kind": "missing"},
        issues=[],
        risk="封面提示词还没回来。这是人工放行。",
    )


def redraft_card(app: App, card_id: str) -> dict:
    """把卡片里的条目再开一轮写稿，并重画封面。已经排进下一轮的不再排。"""
    from media_hub.image.composite import render_cover

    covers: list[str] = []
    queued = 0
    skipped = 0
    font = app.settings().get("font_path") or ""
    with session(app) as conn:
        card = get_card(conn, card_id)
        if card is None:
            raise HubError(f"没有这张卡片：{card_id}")
        items = list((card.get("body") or {}).get("items") or [])
        if not items:
            bundle = ""
            task = get_task(conn, card["task_id"]) if card.get("task_id") else None
            if task:
                bundle = task.get("bundle_id") or ""
            items = [{"index": 1, "title": card["title"], "bundle_id": bundle}]
        for item in items:
            title = item.get("title") or card["title"]
            index = int(item.get("index") or 1)
            dest = app.home / "hub" / "covers" / f"{card_id}-{index}-redraft.png"
            render_cover(title, dest, font_path=font, aspect="16:9")
            covers.append(str(dest))
            bundle = item.get("bundle_id") or ""
            if not bundle:
                skipped += 1
                continue
            events = list_events(conn, bundle_id=bundle)
            if not events:
                skipped += 1
                continue
            drafts = [event for event in events if event["type"] == "draft"]
            parent = max(drafts, key=lambda event: int((event.get("payload") or {}).get("round") or 0)) if drafts else events[-1]
            payload = parent.get("payload") or {}
            current = int(payload.get("round") or 1)
            next_round = current + 1
            if exists_task(
                conn,
                skill="x_post_writer",
                bundle_id=bundle,
                round_=next_round,
                exclude_status=("failed",),
            ):
                skipped += 1
                continue
            pending_revision = [
                event
                for event in events
                if event["type"] == "revision_needed"
                and int((event.get("payload") or {}).get("round") or 0) == next_round
                and event["status"] in {"new", "routed", "held"}
            ]
            if pending_revision:
                skipped += 1
                continue
            score = payload.get("score")
            try:
                score_value = float(score) if score is not None else 0.6
            except (TypeError, ValueError):
                score_value = 0.6
            if score_value < 0.6:
                score_value = 0.6
            _emit(
                conn,
                app,
                parent,
                "revision_needed",
                round=next_round,
                score=score_value,
                tags=payload.get("tags") or [],
                topic_class=payload.get("topic_class") or "",
                hook_type=payload.get("hook_type") or "",
                writer_profile=payload.get("writer_profile") or "",
                feedback=[{"severity": "important", "message": "重写这一条"}],
                previous_versions=payload.get("versions") or [],
                versions=[],
                claims=payload.get("claims") or [],
                human_note="重写这一条",
                summary=parent.get("summary") or payload.get("summary") or "",
            )
            queued += 1
    if queued:
        run_once(app)
    return {"card_id": card_id, "queued": queued, "skipped": skipped, "covers": covers}


def _append_notices(app: App, notices: list[dict]) -> None:
    if not notices:
        return
    path = app.home / "hub" / "notices.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for item in notices:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")
