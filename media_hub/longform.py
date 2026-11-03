"""深度长文：一份母稿，再拆到各个平台。不自动发到任何平台。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from media_hub.checks import wont_do_hit
from media_hub.context import App
from media_hub.db import insert_event, insert_task, list_events, session
from media_hub.errors import HubError, InvalidOutput
from media_hub.events import build_external_event
from media_hub.explain_images import cited_numbers, draw_bars, draw_flow, draw_table, draw_xhs_cards
from media_hub.jobs import write_pending
from media_hub.providers import provider_for
from media_hub.research import collect_pack, source_blob
from media_hub.skills import load_skill
from media_hub.util import new_id

PLATFORMS = ("x_article", "wechat", "zhihu", "xiaohongshu")
FORBIDDEN = ("首先", "其次", "值得注意的是", "综上所述", "总而言之")


def start_longform(app: App, ref: str) -> dict:
    event = _resolve(app, ref)
    if wont_do_hit(app, event):
        raise HubError("这条碰到了 wont_do，不写长文")
    url = event.get("url") or ref
    existing = _find_open(app, url)
    if existing:
        return {"id": existing["id"], "status": existing["status"], "title": existing["title"], "existing": True}
    pack = collect_pack(app, url=url, title=event.get("title") or ref, summary=event.get("summary") or "")
    lf_id = new_id("lf")
    now = app.now()
    record = {
        "id": lf_id,
        "event_id": event["id"],
        "title": event.get("title") or ref,
        "url": event.get("url") or ref,
        "status": "写作中",
        "platforms": json.dumps(list(_platforms(app)), ensure_ascii=False),
        "outline": "",
        "master": "",
        "pack_json": json.dumps(pack, ensure_ascii=False),
        "platforms_json": "{}",
        "review_json": "{}",
        "notion_page_id": "",
        "created_at": now,
        "updated_at": now,
    }
    with session(app) as conn:
        _insert(conn, record)
    folder = _folder(app, lf_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "pack.json").write_text(json.dumps(pack, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    provider = provider_for(app, "writer")
    if provider == "mock":
        outline = _mock_outline(record["title"], pack)
        _save_outline(app, lf_id, outline)
        record["status"] = "待审大纲"
    elif provider == "deepseek":
        outline = _deepseek_text(app, "longform_outline", record, pack)
        _save_outline(app, lf_id, outline)
        record["status"] = "待审大纲"
    else:
        _enqueue(app, lf_id, "longform_outline", pack)
        record["status"] = "写作中"
    _update_status(app, lf_id, record["status"])
    _push_notion(app, lf_id)
    return {"id": lf_id, "status": record["status"], "title": record["title"], "existing": False}


def continue_longform(app: App, lf_id: str) -> dict:
    record = _get(app, lf_id)
    if record["status"] == "重写":
        pack = json.loads(record["pack_json"] or "{}")
        provider = provider_for(app, "writer")
        if provider == "external":
            _enqueue(app, lf_id, "longform_outline", pack)
            _update_status(app, lf_id, "写作中")
            _push_notion(app, lf_id)
            return {"id": lf_id, "status": "写作中"}
        if provider == "deepseek":
            outline = _deepseek_text(app, "longform_outline", record, pack)
        else:
            outline = _mock_outline(record["title"], pack)
        _save_outline(app, lf_id, outline)
        _push_notion(app, lf_id)
        return {"id": lf_id, "status": "待审大纲"}
    if record["status"] != "大纲通过":
        raise HubError("大纲还没通过，不能写全文")
    pack = json.loads(record["pack_json"] or "{}")
    provider = provider_for(app, "writer")
    if provider == "external":
        _enqueue(app, lf_id, "longform_master", pack)
        _update_status(app, lf_id, "写作中")
        return {"id": lf_id, "status": "写作中"}
    if provider == "deepseek":
        master = _deepseek_text(app, "longform_master", record, pack)
    else:
        master = _mock_master(record["title"], pack)
    return _finish_master(app, lf_id, master)


def approve_outline(app: App, lf_id: str, decision: str) -> dict:
    if decision not in {"大纲通过", "重写"}:
        raise HubError("大纲决定只能是大纲通过或重写")
    _update_status(app, lf_id, decision)
    if decision == "大纲通过":
        return continue_longform(app, lf_id)
    return continue_longform(app, lf_id)


def suggest_longforms(app: App, limit: int | None = None) -> list[dict]:
    cap = limit if limit is not None else int((app.settings().get("longform") or {}).get("weekly_suggest") or 2)
    cap = max(0, min(cap, 2))
    taken = {row["url"] for row in _list(app)}
    found = []
    with session(app) as conn:
        rows = list_events(conn, type_="scored_topic")
    rows.sort(key=lambda item: float((item.get("payload") or {}).get("score") or 0), reverse=True)
    for event in rows:
        score = float((event.get("payload") or {}).get("score") or 0)
        url = event.get("url") or ""
        if score < 0.75 or not url or url in taken:
            continue
        if wont_do_hit(app, event):
            continue
        found.append({"title": event.get("title") or "", "url": url, "score": score, "event_id": event["id"]})
        if len(found) >= cap:
            break
    return found


def apply_worker_output(conn, app: App, task: dict, output: dict) -> None:
    lf_id = (task.get("input_json") or {}).get("longform_id")
    if not lf_id:
        raise InvalidOutput("长文任务缺少 longform_id")
    if task["skill"] == "longform_outline":
        outline = (output.get("outline") or output.get("text") or "").strip()
        if not outline:
            raise InvalidOutput("大纲是空的")
        conn.execute(
            "UPDATE longforms SET outline = ?, status = ?, updated_at = ? WHERE id = ?",
            (outline, "待审大纲", app.now(), lf_id),
        )
        (_folder(app, lf_id) / "outline.md").write_text(outline + "\n", encoding="utf-8")
        return
    if task["skill"] == "longform_master":
        master = (output.get("master") or output.get("text") or "").strip()
        if not master:
            raise InvalidOutput("母稿是空的")
        # 平台稿和出图放到事务外面做，避免套着另一条数据库连接。
        conn.execute(
            "UPDATE longforms SET master = ?, status = ?, updated_at = ? WHERE id = ?",
            (master, "写作中", app.now(), lf_id),
        )
        return
    raise HubError(f"不认识的长文技能 {task['skill']}")


def finish_saved_master(app: App, lf_id: str) -> dict | None:
    """工人回写母稿并提交之后，再拆平台、画图、审查。已经拆过的不重复做。"""
    if not lf_id:
        return None
    record = _get(app, lf_id)
    master = (record.get("master") or "").strip()
    if not master:
        return None
    existing = json.loads(record.get("platforms_json") or "{}")
    if existing:
        return {"id": lf_id, "status": record["status"]}
    return _finish_master(app, lf_id, master)


def _finish_master(app: App, lf_id: str, master: str) -> dict:
    record = _get(app, lf_id)
    pack = json.loads(record["pack_json"] or "{}")
    folder = _folder(app, lf_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "master.md").write_text(master + "\n", encoding="utf-8")
    rendered = render_platforms(app, record["title"], master, pack, folder)
    images = render_images(app, lf_id, pack, rendered)
    review = review_longform(app, master, rendered, pack)
    status = "待发" if review["ok"] else "写作中"
    with session(app) as conn:
        conn.execute(
            """
            UPDATE longforms
            SET master = ?, platforms_json = ?, review_json = ?, status = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                master,
                json.dumps(rendered, ensure_ascii=False),
                json.dumps(review, ensure_ascii=False),
                status,
                app.now(),
                lf_id,
            ),
        )
    _push_notion(app, lf_id)
    return {"id": lf_id, "status": status, "review": review, "images": images}


def render_platforms(app: App, title: str, master: str, pack: dict, folder: Path) -> dict:
    del app
    url = (pack.get("main") or {}).get("url") or ""
    claims = pack.get("claims") or []
    cite = claims[0]["source_url"] if claims else url
    x_body = _clip(master, 1500)
    wechat = _with_subheads(title, master)
    zhihu = "先说结论：" + _clip(master, 500) + "\n\n" + "\n".join(
        f"- {item['claim']}（原文 {item['source_url']}）" for item in claims[:6]
    )
    points = [item["claim"][:40] for item in claims[:9]] or ["先看原文再改流程"]
    while len(points) < 6:
        points.append("先看原文，再决定改哪一环")
    points = points[:9]
    caption = _clip(" ".join(points), 300)
    tags = "#AI3D #动画流程 #AIGC"
    rendered = {
        "x_article": {"markdown": f"# {title}\n\n{x_body}\n\n原文 {url}\n", "aspect": "16:9"},
        "wechat": {"markdown": wechat, "html": _html(title, wechat), "aspect": "16:9"},
        "zhihu": {"markdown": zhihu + f"\n\n原文 {cite}\n"},
        "xiaohongshu": {"caption": caption, "hashtags": tags, "slides": points},
    }
    (folder / "x_article.md").write_text(rendered["x_article"]["markdown"], encoding="utf-8")
    (folder / "wechat.md").write_text(rendered["wechat"]["markdown"], encoding="utf-8")
    (folder / "wechat.html").write_text(rendered["wechat"]["html"], encoding="utf-8")
    (folder / "zhihu.md").write_text(rendered["zhihu"]["markdown"], encoding="utf-8")
    (folder / "xiaohongshu.md").write_text(caption + "\n" + tags + "\n", encoding="utf-8")
    return rendered


def render_images(app: App, lf_id: str, pack: dict, rendered: dict) -> dict:
    folder = _folder(app, lf_id) / "images"
    folder.mkdir(parents=True, exist_ok=True)
    draw_flow(folder / "flow.png", ["选题", "原文", "母稿", "分发"])
    rows = [(item["source_url"].split("/")[-1][:12], item["claim"][:18]) for item in (pack.get("claims") or [])[:4]]
    if rows:
        draw_table(folder / "table.png", rows)
    numbers = cited_numbers(source_blob(pack))
    chart = draw_bars(folder / "chart.png", numbers[:4]) if numbers else None
    slides = rendered.get("xiaohongshu", {}).get("slides") or ["先看原文"]
    cards = draw_xhs_cards(folder / "xhs", slides)
    prompt = (
        "16:9，日式 3D 动画电影静帧，真实光照和材质，画面上方留白给粗体中文标题，不要画面内小字。"
        f"标题意思：{pack.get('title') or ''}"
    )
    (folder / "cover-prompt.txt").write_text(prompt + "\n", encoding="utf-8")
    provider = ((app.settings().get("longform") or {}).get("image_provider")) or "none"
    uploaded = None
    if provider == "runninghub":
        from media_hub.image.runninghub import RunningHubProvider

        try:
            uploaded = RunningHubProvider().generate(prompt, folder / "cover.png")
        except HubError as exc:
            (folder / "cover-error.txt").write_text(str(exc) + "\n", encoding="utf-8")
            uploaded = None
    return {
        "flow": str(folder / "flow.png"),
        "chart": str(chart) if chart else "",
        "xhs": [str(path) for path in cards],
        "prompt": prompt,
        "runninghub": bool(uploaded),
    }


def review_longform(app: App, master: str, rendered: dict, pack: dict) -> dict:
    blob = source_blob(pack)
    issues = []
    for phrase in FORBIDDEN:
        if phrase in master:
            issues.append({"severity": "block", "message": f"母稿出现「{phrase}」"})
    if not (2000 <= len(master) <= 4000):
        issues.append({"severity": "block", "message": f"母稿长度 {len(master)}，需要 2000 到 4000 字"})
    for token in re.findall(r"\d+(?:\.\d+)?", master):
        if token not in blob:
            issues.append({"severity": "block", "message": f"数字「{token}」不在资料包里"})
    wechat = (rendered.get("wechat") or {}).get("markdown") or ""
    if wechat and not (2000 <= len(wechat) <= 4000):
        issues.append({"severity": "block", "message": "公众号正文长度不在 2000 到 4000 字"})
    caption = (rendered.get("xiaohongshu") or {}).get("caption") or ""
    if len(caption) > 350:
        issues.append({"severity": "block", "message": "小红书配文超过 350 字"})
    slides = (rendered.get("xiaohongshu") or {}).get("slides") or []
    if not 6 <= len(slides) <= 9:
        issues.append({"severity": "block", "message": "小红书卡片需要 6 到 9 张"})
    for claim in pack.get("claims") or []:
        if not claim.get("source_url"):
            issues.append({"severity": "block", "message": "有断言没有出处"})
    reviewer = provider_for(app, "reviewer")
    model_called = False
    if reviewer == "deepseek":
        from media_hub.providers import deepseek_key

        if not deepseek_key():
            issues.append({"severity": "suggestion", "message": "未配置 DEEPSEEK_API_KEY，没有调用接口"})
        else:
            model_called = True
            issues.extend(_deepseek_review(app, master, pack))
    return {
        "ok": not any(item["severity"] == "block" for item in issues),
        "issues": issues,
        "reviewer": reviewer,
        "model_called": model_called,
    }


def _mock_outline(title: str, pack: dict) -> str:
    facts = (pack.get("main") or {}).get("key_facts") or ["先看原文"]
    lines = [f"# {title}", "", "这篇按原文来写，不另起数字。", ""]
    for fact in facts[:4]:
        lines.append(f"- {fact}")
    return "\n".join(lines)


def _mock_master(title: str, pack: dict) -> str:
    parts = [f"卧槽，{title}这事真的值得拆开讲。我做三维动画长片，先看流程和成本，不看口号。"]
    claims = pack.get("claims") or []
    if claims:
        for claim in claims:
            parts.append(f"{claim['claim']}。出处在原文 {claim['source_url']}。")
    else:
        summary = (pack.get("summary") or "").strip()
        summary = re.sub(r"\d+(?:\.\d+)?", "", summary)
        parts.append(summary or "原文没给出能核对的数字，这里就不编。")
    filler = "以我们片子的排期，绑定、灯光、渲染队列哪一环先动，得对着原文看，而不是先改发言稿。"
    while sum(len(part) for part in parts) < 2100:
        parts.append(filler)
    text = "\n\n".join(parts)
    return text[:4000]


def _deepseek_review(app: App, master: str, pack: dict) -> list[dict]:
    from media_hub import llm
    from media_hub.providers import DEEPSEEK_BASE, DEEPSEEK_MODEL, deepseek_key

    skill_doc = load_skill(app, "longform_review")
    result = llm.chat_complete(
        base_url=DEEPSEEK_BASE,
        api_key=deepseek_key(),
        model=DEEPSEEK_MODEL,
        messages=[
            {"role": "system", "content": skill_doc["body"]},
            {
                "role": "user",
                "content": json.dumps({"master": master[:4000], "pack": pack}, ensure_ascii=False)[:8000],
            },
        ],
    )
    data = llm.parse_model_json(result["content"])
    found = []
    for issue in data.get("issues") or []:
        if not isinstance(issue, dict):
            continue
        message = str(issue.get("message") or "").strip()
        if not message:
            continue
        severity = str(issue.get("severity") or "suggestion")
        if severity not in {"block", "important", "suggestion"}:
            severity = "suggestion"
        found.append({"severity": severity, "message": message})
    return found


def _deepseek_text(app: App, skill: str, record: dict, pack: dict) -> str:
    from media_hub import llm
    from media_hub.providers import DEEPSEEK_BASE, DEEPSEEK_MODEL, deepseek_key

    key = deepseek_key()
    if not key:
        raise HubError("未配置 DEEPSEEK_API_KEY，没有调用接口")
    skill_doc = load_skill(app, skill)
    result = llm.chat_complete(
        base_url=DEEPSEEK_BASE,
        api_key=key,
        model=DEEPSEEK_MODEL,
        messages=[
            {"role": "system", "content": skill_doc["body"]},
            {"role": "user", "content": json.dumps({"title": record["title"], "pack": pack}, ensure_ascii=False)[:8000]},
        ],
    )
    data = llm.parse_model_json(result["content"])
    return (data.get("outline") or data.get("master") or data.get("text") or "").strip()


def _enqueue(app: App, lf_id: str, skill: str, pack: dict) -> None:
    from media_hub.skills import load_skill as load

    job_id = new_id("job")
    task_id = new_id("task")
    record = _get(app, lf_id)
    now = app.now()
    skill_doc = load(app, skill)
    incoming = {
        "longform_id": lf_id,
        "title": record["title"],
        "url": record["url"],
        "pack": pack,
        "skill_markdown": skill_doc["body"],
    }
    with session(app) as conn:
        insert_task(
            conn,
            {
                "id": task_id,
                "event_id": record["event_id"],
                "rule_name": "长文",
                "skill": skill,
                "model_profile": "writer",
                "status": "waiting_worker",
                "attempt": 1,
                "max_attempts": 2,
                "round": 1,
                "group_name": "longform",
                "parallel": True,
                "tell": "needed",
                "dedupe_key": lf_id,
                "bundle_id": lf_id,
                "job_id": job_id,
                "input_json": incoming,
                "output_json": {},
                "created_at": now,
                "updated_at": now,
            },
        )
    write_pending(
        app,
        {
            "job_id": job_id,
            "task_id": task_id,
            "skill": skill,
            "model_profile": "writer",
            "bundle_id": lf_id,
            "round": 1,
            "instructions_zh": "按 skill_markdown 写。数字必须来自 pack 里的原文。不要发帖。",
            "skill_markdown": skill_doc["body"],
            "input": incoming,
            "created_at": now,
        },
    )


def _save_outline(app: App, lf_id: str, outline: str) -> None:
    folder = _folder(app, lf_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "outline.md").write_text(outline + "\n", encoding="utf-8")
    with session(app) as conn:
        conn.execute(
            "UPDATE longforms SET outline = ?, status = ?, updated_at = ? WHERE id = ?",
            (outline, "待审大纲", app.now(), lf_id),
        )


def publish_notion(app: App, lf_id: str) -> None:
    _push_notion(app, lf_id)


def get_longform(app: App, lf_id: str) -> dict:
    return _get(app, lf_id)


def list_longforms(app: App) -> list[dict]:
    return _list(app)


def set_status(app: App, lf_id: str, status: str) -> None:
    _update_status(app, lf_id, status)


def set_notion_page(app: App, lf_id: str, page_id: str) -> None:
    with session(app) as conn:
        conn.execute(
            "UPDATE longforms SET notion_page_id = ?, updated_at = ? WHERE id = ?",
            (page_id, app.now(), lf_id),
        )


def _push_notion(app: App, lf_id: str) -> None:
    try:
        from media_hub.longform_notion import push_longform

        push_longform(app, lf_id)
    except HubError:
        return


def _platforms(app: App) -> list[str]:
    configured = (app.settings().get("longform") or {}).get("platforms")
    if isinstance(configured, list) and configured:
        return [name for name in configured if name in PLATFORMS]
    return list(PLATFORMS)


def _resolve(app: App, ref: str) -> dict:
    with session(app) as conn:
        rows = list_events(conn)
    for event in rows:
        if event["id"] == ref or event.get("url") == ref:
            return event
    item = {"source": "manual", "type": "link", "title": ref, "url": ref, "summary": "", "payload": {}}
    event = build_external_event(app, item)
    with session(app) as conn:
        insert_event(conn, event)
    return event


def _folder(app: App, lf_id: str) -> Path:
    return app.home / "hub" / "longform" / lf_id


def _insert(conn, record: dict) -> None:
    conn.execute(
        """
        INSERT INTO longforms (
          id, event_id, title, url, status, platforms, outline, master,
          pack_json, platforms_json, review_json, notion_page_id, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            record["id"],
            record["event_id"],
            record["title"],
            record["url"],
            record["status"],
            record["platforms"],
            record["outline"],
            record["master"],
            record["pack_json"],
            record["platforms_json"],
            record["review_json"],
            record["notion_page_id"],
            record["created_at"],
            record["updated_at"],
        ),
    )


def _update_status(app: App, lf_id: str, status: str) -> None:
    with session(app) as conn:
        conn.execute("UPDATE longforms SET status = ?, updated_at = ? WHERE id = ?", (status, app.now(), lf_id))


def _get(app: App, lf_id: str) -> dict:
    with session(app) as conn:
        row = conn.execute("SELECT * FROM longforms WHERE id = ?", (lf_id,)).fetchone()
    if row is None:
        raise HubError(f"没有这篇长文：{lf_id}")
    return dict(row)


def _find_open(app: App, url: str) -> dict | None:
    if not url:
        return None
    for row in _list(app):
        if row.get("url") == url and row.get("status") != "已发":
            return row
    return None


def _list(app: App) -> list[dict]:
    with session(app) as conn:
        rows = conn.execute("SELECT * FROM longforms ORDER BY rowid").fetchall()
    return [dict(row) for row in rows]


def _clip(text: str, limit: int) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[:limit]


def _with_subheads(title: str, master: str) -> str:
    body = master.strip()
    cut_a = max(len(body) // 3, 1)
    cut_b = max((len(body) * 2) // 3, cut_a)
    text = (
        f"# {title}\n\n"
        f"## 先看结论\n\n{body[:cut_a]}\n\n"
        f"## 流程和成本\n\n{body[cut_a:cut_b]}\n\n"
        f"## 我们组会怎么用\n\n{body[cut_b:]}\n"
    )
    if len(text) > 4000:
        text = text[:4000]
    return text


def _html(title: str, markdown: str) -> str:
    parts = ["<article>", f"<h1>{_escape(title)}</h1>"]
    for line in markdown.splitlines():
        if line.startswith("## "):
            parts.append(f"<h2>{_escape(line[3:])}</h2>")
        elif line.startswith("# "):
            continue
        elif line.strip():
            parts.append(f"<p>{_escape(line)}</p>")
    parts.append("</article>")
    return "\n".join(parts)


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
