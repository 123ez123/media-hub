"""深度长文：一份母稿，再拆到各个平台。不自动发到任何平台。"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from media_hub.checks import wont_do_hit
from media_hub.context import App
from media_hub.db import insert_event, insert_task, list_events, session
from media_hub.errors import HubError, InvalidOutput
from media_hub.events import build_external_event
from media_hub.explain_images import (
    draw_bars,
    draw_flow,
    draw_table,
    draw_xhs_cards,
    series_from_figures,
    source_line,
    table_rows,
)
from media_hub.jobs import write_pending
from media_hub.numbers import number_issues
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
    title = _display_title(event.get("title") or "", ref, pack)
    if title and title != (event.get("title") or ""):
        with session(app) as conn:
            conn.execute("UPDATE events SET title = ? WHERE id = ?", (title, event["id"]))
        event["title"] = title
    lf_id = new_id("lf")
    now = app.now()
    record = {
        "id": lf_id,
        "event_id": event["id"],
        "title": title or ref,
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
        payload = _deepseek_json(app, "longform_master", record, pack, record.get("outline") or "")
        master = str(payload.get("master") or payload.get("text") or "").strip()
        if not master:
            raise InvalidOutput("母稿是空的")
        return _finish_master(app, lf_id, master, assets=payload)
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
        # 平台稿放到事务外面做，避免套着另一条数据库连接。
        row = conn.execute("SELECT pack_json, title FROM longforms WHERE id = ?", (lf_id,)).fetchone()
        pack = json.loads(row["pack_json"] or "{}") if row else {}
        _apply_writer_assets(pack, output)
        title = (row["title"] if row else "") or ""
        if not _title_locked(app, lf_id):
            heading = master_title(master)
            if heading:
                title = heading
        conn.execute(
            """
            UPDATE longforms
            SET master = ?, pack_json = ?, title = ?, status = ?, updated_at = ?
            WHERE id = ?
            """,
            (master, json.dumps(pack, ensure_ascii=False), title, "写作中", app.now(), lf_id),
        )
        (_folder(app, lf_id) / "master.md").write_text(master + "\n", encoding="utf-8")
        return
    if task["skill"] in PLATFORMS:
        _store_platform(conn, app, lf_id, task["skill"], output)
        return
    raise HubError(f"不认识的长文技能 {task['skill']}")


def finish_saved_master(app: App, lf_id: str) -> dict | None:
    """工人回写母稿并提交之后，再按平台派写稿。平台齐了才画图和审查。"""
    if not lf_id:
        return None
    record = _get(app, lf_id)
    master = (record.get("master") or "").strip()
    if not master:
        return None
    if _platforms_ready(record):
        return finalize_longform(app, lf_id)
    return _adapt_platforms(app, lf_id, master)


def finalize_after_platform(app: App, lf_id: str) -> dict | None:
    if not lf_id:
        return None
    record = _get(app, lf_id)
    if not (record.get("master") or "").strip() or not _platforms_ready(record):
        return {"id": lf_id, "status": record.get("status") or "写作中"}
    return finalize_longform(app, lf_id)


def _finish_master(app: App, lf_id: str, master: str, assets: dict | None = None) -> dict:
    folder = _folder(app, lf_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "master.md").write_text(master + "\n", encoding="utf-8")
    record = _get(app, lf_id)
    pack = json.loads(record["pack_json"] or "{}")
    if assets:
        _apply_writer_assets(pack, assets)
    elif provider_for(app, "writer") == "mock":
        _apply_writer_assets(pack, _mock_writer_assets(pack))
    title = record["title"]
    if not _title_locked(app, lf_id):
        heading = master_title(master)
        if heading:
            title = heading
    with session(app) as conn:
        conn.execute(
            "UPDATE longforms SET master = ?, pack_json = ?, title = ?, updated_at = ? WHERE id = ?",
            (master, json.dumps(pack, ensure_ascii=False), title, app.now(), lf_id),
        )
    return _adapt_platforms(app, lf_id, master)


def _adapt_platforms(app: App, lf_id: str, master: str) -> dict:
    record = _get(app, lf_id)
    pack = json.loads(record["pack_json"] or "{}")
    provider = provider_for(app, "writer")
    wanted = _platforms(app)
    if provider == "external":
        for name in wanted:
            _enqueue(app, lf_id, name, pack, master=master)
        _update_status(app, lf_id, "写作中")
        _push_notion(app, lf_id)
        return {"id": lf_id, "status": "写作中"}
    rendered = {}
    for name in wanted:
        if provider == "deepseek":
            payload = _deepseek_json(app, name, record, pack, master)
        else:
            payload = _mock_platform(name, record["title"], master, pack)
        rendered[name] = normalize_platform(name, payload)
    _write_platform_files(_folder(app, lf_id), rendered)
    with session(app) as conn:
        conn.execute(
            "UPDATE longforms SET platforms_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(rendered, ensure_ascii=False), app.now(), lf_id),
        )
    return finalize_longform(app, lf_id)


def finalize_longform(app: App, lf_id: str) -> dict:
    record = _get(app, lf_id)
    master = (record.get("master") or "").strip()
    pack = json.loads(record["pack_json"] or "{}")
    rendered = json.loads(record.get("platforms_json") or "{}")
    folder = _folder(app, lf_id)
    _write_platform_files(folder, rendered)
    images = render_images(app, lf_id, pack, rendered, master)
    review = review_longform(app, master, rendered, pack)
    status = "待发" if review["ok"] else "写作中"
    with session(app) as conn:
        conn.execute(
            """
            UPDATE longforms
            SET review_json = ?, status = ?, updated_at = ?
            WHERE id = ?
            """,
            (json.dumps(review, ensure_ascii=False), status, app.now(), lf_id),
        )
    _push_notion(app, lf_id)
    return {"id": lf_id, "status": status, "review": review, "images": images}


def normalize_platform(skill: str, output: dict) -> dict:
    if skill == "xiaohongshu":
        slides = output.get("slides") or output.get("cards") or []
        if isinstance(slides, str):
            slides = [line.strip() for line in slides.splitlines() if line.strip()]
        slides = [str(item).strip() for item in slides if str(item).strip()][:9]
        if not slides:
            raise InvalidOutput("小红书卡片是空的")
        caption = str(output.get("caption") or "").strip()
        tags = str(output.get("hashtags") or "#AI3D #动画流程 #AIGC").strip()
        return {"caption": caption, "hashtags": tags, "slides": slides}
    markdown = str(output.get("markdown") or output.get("text") or "").strip()
    if not markdown:
        raise InvalidOutput("平台稿是空的")
    result = {"markdown": markdown}
    if skill == "x_article":
        result["aspect"] = str(output.get("aspect") or "16:9")
    if skill == "wechat":
        result["html"] = str(output.get("html") or "").strip() or _html(markdown)
        result["aspect"] = "16:9"
    return result


def _store_platform(conn, app: App, lf_id: str, skill: str, output: dict) -> None:
    row = conn.execute("SELECT platforms_json FROM longforms WHERE id = ?", (lf_id,)).fetchone()
    if row is None:
        raise HubError(f"没有这篇长文：{lf_id}")
    rendered = json.loads(row["platforms_json"] or "{}")
    rendered[skill] = normalize_platform(skill, output)
    conn.execute(
        "UPDATE longforms SET platforms_json = ?, updated_at = ? WHERE id = ?",
        (json.dumps(rendered, ensure_ascii=False), app.now(), lf_id),
    )
    _write_platform_files(_folder(app, lf_id), rendered)


def _write_platform_files(folder: Path, rendered: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    if rendered.get("x_article", {}).get("markdown"):
        (folder / "x_article.md").write_text(rendered["x_article"]["markdown"], encoding="utf-8")
    if rendered.get("wechat", {}).get("markdown"):
        (folder / "wechat.md").write_text(rendered["wechat"]["markdown"], encoding="utf-8")
        (folder / "wechat.html").write_text(rendered["wechat"].get("html") or _html(rendered["wechat"]["markdown"]), encoding="utf-8")
    if rendered.get("zhihu", {}).get("markdown"):
        (folder / "zhihu.md").write_text(rendered["zhihu"]["markdown"], encoding="utf-8")
    xhs = rendered.get("xiaohongshu") or {}
    if xhs:
        (folder / "xiaohongshu.md").write_text(
            (xhs.get("caption") or "") + "\n" + (xhs.get("hashtags") or "") + "\n",
            encoding="utf-8",
        )


def _platforms_ready(record: dict) -> bool:
    rendered = json.loads(record.get("platforms_json") or "{}")
    wanted = json.loads(record.get("platforms") or "[]") or list(PLATFORMS)
    return all(rendered.get(name) for name in wanted)


def render_images(app: App, lf_id: str, pack: dict, rendered: dict, master: str) -> dict:
    folder = _folder(app, lf_id) / "images"
    folder.mkdir(parents=True, exist_ok=True)
    provenance = _load_provenance(folder / "provenance.json")
    steps = [str(step).strip() for step in (pack.get("steps") or []) if str(step).strip()]
    figures = clean_figures(pack.get("figures"))
    origin = source_line(figures)
    flow_path = folder / "flow.png"
    if steps and _allow_hub_write(flow_path, provenance, "flow.png"):
        draw_flow(flow_path, steps, source=origin)
        _mark_written(provenance, "flow.png", flow_path)
    else:
        _keep_existing(provenance, "flow.png", flow_path)
    table_path = folder / "table.png"
    chart_path = folder / "chart.png"
    if figures:
        if _allow_hub_write(table_path, provenance, "table.png"):
            draw_table(table_path, table_rows(figures), source=origin)
            _mark_written(provenance, "table.png", table_path)
        else:
            _keep_existing(provenance, "table.png", table_path)
        pairs = series_from_figures(figures)
        if pairs and _allow_hub_write(chart_path, provenance, "chart.png"):
            draw_bars(chart_path, pairs, source=origin)
            _mark_written(provenance, "chart.png", chart_path)
        else:
            _keep_existing(provenance, "chart.png", chart_path)
    else:
        _keep_existing(provenance, "table.png", table_path)
        _keep_existing(provenance, "chart.png", chart_path)
    slides = (rendered.get("xiaohongshu") or {}).get("slides") or []

    def allow_card(path: Path) -> bool:
        return _allow_hub_write(path, provenance, f"xhs/{path.name}")

    fresh_cards: list[Path] = []
    cards = draw_xhs_cards(folder / "xhs", slides, allow=allow_card, written=fresh_cards)
    for path in cards:
        key = f"xhs/{path.name}"
        if path in fresh_cards:
            _mark_written(provenance, key, path)
        else:
            _keep_existing(provenance, key, path)
    angle = article_angle(master)
    prompt = (
        "16:9，日式 3D 动画电影静帧，真实光照和材质，画面上方留白给粗体中文标题，不要画面内小字。"
        f"标题意思：{angle}"
    )
    prompt_path = folder / "cover-prompt.txt"
    if _allow_hub_write(prompt_path, provenance, "cover-prompt.txt"):
        prompt_path.write_text(prompt + "\n", encoding="utf-8")
        _mark_written(provenance, "cover-prompt.txt", prompt_path)
    else:
        _keep_existing(provenance, "cover-prompt.txt", prompt_path)
        if prompt_path.exists():
            prompt = prompt_path.read_text(encoding="utf-8").strip()
    provider = ((app.settings().get("longform") or {}).get("image_provider")) or "none"
    uploaded = None
    cover_path = folder / "cover.png"
    if provider == "runninghub" and _allow_hub_write(cover_path, provenance, "cover.png"):
        from media_hub.image.runninghub import RunningHubProvider

        try:
            uploaded = RunningHubProvider().generate(prompt, cover_path)
            if cover_path.exists():
                _mark_written(provenance, "cover.png", cover_path)
        except HubError as exc:
            (folder / "cover-error.txt").write_text(str(exc) + "\n", encoding="utf-8")
            uploaded = None
    else:
        _keep_existing(provenance, "cover.png", cover_path)
    _save_provenance(folder / "provenance.json", provenance)
    return {
        "flow": str(flow_path) if flow_path.exists() else "",
        "chart": str(chart_path) if chart_path.exists() else "",
        "table": str(table_path) if table_path.exists() else "",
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
    for token in _bad_numbers(master, blob):
        issues.append({"severity": "block", "message": f"数字「{token}」不在资料包里"})
    for name, body in rendered.items():
        if not isinstance(body, dict):
            continue
        sample = "\n".join(str(body.get(key) or "") for key in ("markdown", "caption"))
        sample += "\n" + "\n".join(str(item) for item in (body.get("slides") or []))
        for token in _bad_numbers(sample, blob):
            issues.append({"severity": "block", "message": f"{name} 里的数字「{token}」不在资料包里"})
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


def clean_figures(items) -> list[dict]:
    found = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        origin = str(item.get("source") or item.get("source_url") or "").strip()
        if not label or item.get("value") is None or not origin:
            continue
        try:
            value = float(item["value"])
        except (TypeError, ValueError):
            continue
        found.append(
            {
                "label": label,
                "value": value,
                "unit": str(item.get("unit") or "").strip(),
                "source": origin,
            }
        )
    return found


def master_title(master: str) -> str:
    for line in (master or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped[2:].strip()[:80]
    return ""


def set_longform_title(app: App, lf_id: str, title: str) -> dict:
    cleaned = (title or "").strip()
    if not cleaned:
        raise HubError("标题是空的")
    _get(app, lf_id)
    folder = _folder(app, lf_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "title.lock").write_text(cleaned + "\n", encoding="utf-8")
    with session(app) as conn:
        conn.execute(
            "UPDATE longforms SET title = ?, updated_at = ? WHERE id = ?",
            (cleaned, app.now(), lf_id),
        )
    _push_notion(app, lf_id)
    return {"id": lf_id, "title": cleaned}


def _title_locked(app: App, lf_id: str) -> bool:
    return (_folder(app, lf_id) / "title.lock").exists()


def _apply_writer_assets(pack: dict, output: dict) -> None:
    figures = clean_figures(output.get("figures"))
    if figures:
        pack["figures"] = figures
    steps = [str(step).strip() for step in (output.get("steps") or []) if str(step).strip()]
    if steps:
        pack["steps"] = steps
    images = output.get("extra_images") or output.get("images") or []
    cleaned = []
    for item in images:
        if isinstance(item, str) and item.strip():
            cleaned.append({"file": item.strip(), "caption": "", "section": "附图"})
        elif isinstance(item, dict) and str(item.get("file") or "").strip():
            cleaned.append(
                {
                    "file": str(item["file"]).strip(),
                    "caption": str(item.get("caption") or "").strip(),
                    "section": str(item.get("section") or "附图").strip() or "附图",
                }
            )
    if cleaned:
        pack["extra_images"] = cleaned


def _mock_writer_assets(pack: dict) -> dict:
    """mock 写手给的步骤和标注，不用原文数字前 12 个字当标签。"""
    url = (pack.get("main") or {}).get("url") or ""
    text = (pack.get("main") or {}).get("text") or ""
    steps = []
    for fact in (pack.get("main") or {}).get("key_facts") or []:
        clause = re.split(r"[，。！？]", re.sub(r"\d+(?:\.\d+)?", "", str(fact)))[0].strip()
        if clause and clause not in steps:
            steps.append(clause[:18])
        if len(steps) >= 4:
            break
    figures = []
    matched = re.search(r"(\d+(?:\.\d+)?)\s*小时", text)
    if matched and url:
        figures.append({"label": "耗时", "value": float(matched.group(1)), "unit": "小时", "source": url})
    return {"steps": steps, "figures": figures}


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_provenance(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _save_provenance(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _allow_hub_write(path: Path, provenance: dict, name: str) -> bool:
    """已有文件如果不是我们上次写的，就留着。"""
    if not path.exists():
        return True
    info = provenance.get(name) or {}
    if info.get("origin") != "hub":
        return False
    return info.get("sha256") == _file_sha256(path)


def _mark_written(provenance: dict, name: str, path: Path) -> None:
    if path.exists():
        provenance[name] = {"origin": "hub", "sha256": _file_sha256(path)}


def _keep_existing(provenance: dict, name: str, path: Path) -> None:
    if path.exists() and name not in provenance:
        provenance[name] = {"origin": "worker", "sha256": _file_sha256(path)}


def _mock_outline(title: str, pack: dict) -> str:
    facts = (pack.get("main") or {}).get("key_facts") or ["先看原文"]
    lines = [f"# {title}", "", "这篇按原文来写，不另起数字。", ""]
    for fact in facts[:4]:
        lines.append(f"- {fact}")
    return "\n".join(lines)


def _mock_master(title: str, pack: dict) -> str:
    angle = title if title and not _looks_like_url(title) else _angle_from_pack(pack, title)
    parts = [
        f"# {angle}",
        f"卧槽，{angle}这事真的值得拆开讲。我做三维动画长片，先看流程和成本，不看口号。",
    ]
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


def _bad_numbers(text: str, corpus: str) -> list[str]:
    return number_issues(text or "", corpus or "")


def _deepseek_json(app: App, skill: str, record: dict, pack: dict, master: str) -> dict:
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
            {
                "role": "user",
                "content": json.dumps(
                    {"title": record["title"], "master": master, "pack": pack},
                    ensure_ascii=False,
                )[:8000],
            },
        ],
    )
    return llm.parse_model_json(result["content"])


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


def _enqueue(app: App, lf_id: str, skill: str, pack: dict, master: str = "") -> None:
    from media_hub.skills import load_skill as load

    record = _get(app, lf_id)
    with session(app) as conn:
        existing = conn.execute(
            """
            SELECT id FROM tasks
            WHERE bundle_id = ? AND skill = ? AND status = 'waiting_worker'
            LIMIT 1
            """,
            (lf_id, skill),
        ).fetchone()
    if existing:
        return
    job_id = new_id("job")
    task_id = new_id("task")
    now = app.now()
    skill_doc = load(app, skill)
    incoming = {
        "longform_id": lf_id,
        "title": record["title"],
        "url": record["url"],
        "pack": pack,
        "master": master,
        "angle": article_angle(master) if master else record["title"],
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
    from media_hub.longform_notion import push_longform

    push_longform(app, lf_id)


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


def _display_title(title: str, ref: str, pack: dict) -> str:
    page_title = ((pack.get("main") or {}).get("title") or "").strip()
    if page_title:
        return page_title
    if title and not _looks_like_url(title) and title != ref:
        return title
    if title and not _looks_like_url(title):
        return title
    return _angle_from_pack(pack, title) or title or ref


def _looks_like_url(text: str) -> bool:
    stripped = (text or "").strip()
    return stripped.startswith("http://") or stripped.startswith("https://")


def _angle_from_pack(pack: dict, title: str) -> str:
    if title and not _looks_like_url(title):
        return title
    for fact in (pack.get("main") or {}).get("key_facts") or []:
        cleaned = re.sub(r"https?://\S+", "", str(fact)).strip()
        clause = re.split(r"[，。！？]", cleaned)[0].strip()
        if clause:
            return clause[:24]
    return "先看流程和成本"


def article_angle(master: str) -> str:
    """封面用母稿里的判断，不用资料标题原句。"""
    for line in (master or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped[2:].strip()
    for line in (master or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        return re.split(r"[。！？]", stripped)[0].strip()[:40]
    return ""


def _mock_platform(skill: str, title: str, master: str, pack: dict) -> dict:
    paragraphs = _chinese_paragraphs(master)
    url = (pack.get("main") or {}).get("url") or ""
    if skill == "x_article":
        body = "\n\n".join(paragraphs[:3]) or article_angle(master)
        return {"markdown": f"{body}\n\n原文 {url}\n", "aspect": "16:9"}
    if skill == "wechat":
        return {"markdown": _mock_wechat(title, paragraphs), "aspect": "16:9"}
    if skill == "zhihu":
        lead = paragraphs[0] if paragraphs else article_angle(master)
        lines = ["先说结论：" + lead, ""]
        for item in (pack.get("claims") or [])[:6]:
            if item.get("source_url"):
                lines.append(f"- {item['claim']}（原文 {item['source_url']}）")
        if url:
            lines.append(f"\n原文 {url}")
        return {"markdown": "\n".join(lines).strip() + "\n"}
    cards = _mock_cards(pack, paragraphs)
    caption = _clip_sentence("。".join(cards), 300)
    return {"caption": caption, "hashtags": "#AI3D #动画流程 #AIGC", "slides": cards}


def _chinese_paragraphs(master: str) -> list[str]:
    found = []
    for part in re.split(r"\n\s*\n", master or ""):
        text = part.strip()
        if not text or text.startswith("#"):
            continue
        if _mostly_english(text):
            continue
        found.append(text)
    return found


def _mostly_english(text: str) -> bool:
    letters = [char for char in text if char.isalpha()]
    if len(letters) < 12:
        return False
    latin = [char for char in letters if ord(char) < 128]
    return len(latin) / len(letters) > 0.7


def _mock_wechat(title: str, paragraphs: list[str]) -> str:
    heads = []
    for paragraph in paragraphs:
        clause = re.split(r"[，。！？]", paragraph)[0].strip()
        if clause and clause not in heads and not clause.startswith("卧槽"):
            heads.append(clause[:18])
        if len(heads) == 3:
            break
    while len(heads) < 3:
        heads.append(["排期怎么动", "成本落在哪一环", "组里会怎么用"][len(heads)])
    buckets: list[list[str]] = [[], [], []]
    usable = paragraphs or ["先看原文里的流程，再决定动哪一环。"]
    for index, paragraph in enumerate(usable):
        buckets[min(index * 3 // max(len(usable), 1), 2)].append(paragraph)
    for index, bucket in enumerate(buckets):
        if not bucket:
            bucket.append(usable[index % len(usable)])

    def render() -> str:
        lines = [f"# {title}", ""]
        for head, bucket in zip(heads, buckets):
            lines.append(f"## {head}")
            lines.append("")
            for paragraph in bucket:
                lines.append(paragraph)
                lines.append("")
        return "\n".join(lines).strip() + "\n"

    text = render()
    guard = 0
    while len(text) > 4000 and guard < 40:
        guard += 1
        for bucket in reversed(buckets):
            if len(bucket) > 1:
                bucket.pop()
                break
        else:
            break
        text = render()
    return text


def _mock_cards(pack: dict, paragraphs: list[str]) -> list[str]:
    cards = []
    for fact in (pack.get("main") or {}).get("key_facts") or []:
        clause = re.split(r"[，。！？]", re.sub(r"https?://\S+", "", str(fact)))[0].strip()
        if clause and clause not in cards:
            cards.append(clause[:28])
    for paragraph in paragraphs:
        clause = re.split(r"[，。！？]", paragraph)[0].strip()
        if clause and clause not in cards and not clause.startswith("卧槽"):
            cards.append(clause[:28])
        if len(cards) >= 6:
            break
    extras = ["绑定先动", "灯光队列会跟着变", "成本落在排期上", "先核对原文", "别先改发言稿", "渲染按队列走"]
    for extra in extras:
        if len(cards) >= 6:
            break
        if extra not in cards:
            cards.append(extra)
    return cards[:9]


def _clip_sentence(text: str, limit: int) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in ("。", "！", "？", "；"):
        index = cut.rfind(sep)
        if index >= 20:
            return cut[: index + 1]
    return cut


def _html(markdown: str) -> str:
    parts = ["<article>"]
    for line in markdown.splitlines():
        if line.startswith("### "):
            parts.append(f"<h3>{_escape(line[4:])}</h3>")
        elif line.startswith("## "):
            parts.append(f"<h2>{_escape(line[3:])}</h2>")
        elif line.startswith("# "):
            parts.append(f"<h1>{_escape(line[2:])}</h1>")
        elif line.strip():
            parts.append(f"<p>{_escape(line)}</p>")
    parts.append("</article>")
    return "\n".join(parts)


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
