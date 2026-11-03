"""互动数据回流和周报。周报按 weekly_review 技能里的权重和分组来算。"""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from media_hub.context import App
from media_hub.db import get_post, list_costs, list_posts, session, update_post_metrics
from media_hub.errors import HubError
from media_hub.skills import load_skill

REQUIRED_COLUMNS = ("post_id", "likes", "replies", "reposts", "impressions")


def import_metrics(app: App, csv_path: str) -> dict:
    path = Path(csv_path)
    if not path.exists():
        raise HubError(f"找不到指标文件 {path}")
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = set(reader.fieldnames or [])
        if not set(REQUIRED_COLUMNS) <= fields:
            raise HubError("指标 CSV 需要列：post_id,likes,replies,reposts,impressions")
        rows = list(reader)
    updated: list[str] = []
    missing: list[str] = []
    with session(app) as conn:
        for row in rows:
            post_id = (row.get("post_id") or "").strip()
            if not post_id or get_post(conn, post_id) is None:
                missing.append(post_id)
                continue
            update_post_metrics(
                conn,
                post_id,
                likes=_as_int(row.get("likes")),
                replies=_as_int(row.get("replies")),
                reposts=_as_int(row.get("reposts")),
                impressions=_as_int(row.get("impressions")),
            )
            updated.append(post_id)
    return {"updated": updated, "missing": missing}


def build_weekly_report(app: App) -> Path:
    skill = load_skill(app, "weekly_review")
    weights = skill.get("weights") or {}
    group_by = skill.get("group_by") or ["topic_class", "hook_type"]
    sections = skill.get("sections") or []
    with session(app) as conn:
        posts = list_posts(conn)
        costs = list_costs(conn)
    zone = ZoneInfo(app.tz())
    now = datetime.now(zone)
    year, week, _ = now.isocalendar()
    week_posts = [post for post in posts if _in_week(post["created_at"], year, week, zone)]
    week_costs = [cost for cost in costs if _in_week(cost["created_at"], year, week, zone)]
    lines = [
        f"# 周报 {year} 年第 {week} 周",
        "",
        "统计来自台账。这一份没有调用模型，也没有编一段看起来像点评的话。",
        "",
        f"本周帖子 {len(week_posts)} 条，模型成本合计 {_money(week_costs)} 元（人民币，单价 verified 见 pricing.json）。",
        "",
    ]
    for section in sections:
        lines.append(f"## {section}")
        lines.append("")
        if "话题" in section:
            lines.extend(_group_table(week_posts, "topic_class", weights))
        elif "钩子" in section:
            lines.extend(_group_table(week_posts, "hook_type", weights))
        elif "成本" in section:
            lines.append(f"本周成本合计：{_money(week_costs)} 元。")
            lines.append("")
            if week_costs:
                lines.append("| 任务 | profile | 类型 | 金额（元） | 单价已核实 |")
                lines.append("| --- | --- | --- | --- | --- |")
                for cost in week_costs:
                    verified = "是" if cost["verified"] else "否"
                    lines.append(
                        f"| {cost['task_id']} | {cost['profile']} | {cost['kind']} | {cost['amount_cny']:.4f} | {verified} |"
                    )
                lines.append("")
        elif "发了" in section:
            if not week_posts:
                lines.append("这周还没有选中的帖子。")
                lines.append("")
            else:
                lines.append("| 帖子 | 话题 | 钩子 | 赞 | 回复 | 转发 | 曝光 | 互动分 |")
                lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
                for post in week_posts:
                    score = _engagement(post, weights)
                    lines.append(
                        "| {pid} | {topic} | {hook} | {likes} | {replies} | {reposts} | {impressions} | {score:.2f} |".format(
                            pid=post["id"],
                            topic=post.get("topic_class") or "未分类",
                            hook=post.get("hook_type") or "未分类",
                            likes=post["likes"],
                            replies=post["replies"],
                            reposts=post["reposts"],
                            impressions=post["impressions"],
                            score=score,
                        )
                    )
                lines.append("")
        else:
            best = _best_group(week_posts, group_by, weights)
            if best:
                lines.append(f"下周优先沿着「{best}」这种继续写。平均互动分低的少写，不要平均用力。")
            else:
                lines.append("这周没有互动数据，先把帖发出去，再导回 CSV。")
            lines.append("")
    from media_hub.longform import suggest_longforms

    found = suggest_longforms(app)
    lines.append("## 长文候选")
    lines.append("")
    if not found:
        lines.append("本周没有够格的长文选题。高分条目才会出现在这里，不会自动开写。")
    else:
        lines.append("下面最多两条。确认后再运行 `python hub.py longform <链接>`。")
        lines.append("")
        for item in found:
            lines.append(f"- {item['score']:.2f} {item['title']} {item['url']}")
    lines.append("")
    target = app.home / "hub" / "reports" / f"weekly-{year}-W{week:02d}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return target


def _as_int(value: str | None) -> int:
    text = (value or "0").strip()
    if not text:
        return 0
    return int(float(text))


def _in_week(timestamp: str, year: int, week: int, zone: ZoneInfo) -> bool:
    if not timestamp:
        return False
    try:
        moment = datetime.fromisoformat(timestamp)
    except ValueError:
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone)
    iso = moment.astimezone(zone).isocalendar()
    return (iso[0], iso[1]) == (year, week)


def _engagement(post: dict, weights: dict) -> float:
    return (
        post["likes"] * float(weights.get("likes", 1))
        + post["replies"] * float(weights.get("replies", 3))
        + post["reposts"] * float(weights.get("reposts", 3))
        + post["impressions"] * float(weights.get("impressions", 0))
    )


def _group_table(posts: list[dict], field: str, weights: dict) -> list[str]:
    buckets: dict[str, list[float]] = {}
    for post in posts:
        key = post.get(field) or "未分类"
        buckets.setdefault(key, []).append(_engagement(post, weights))
    if not buckets:
        return ["这周没有可以分组的帖子。", ""]
    rows = []
    for key, scores in buckets.items():
        rows.append((sum(scores) / len(scores), key, len(scores), sum(scores)))
    rows.sort(reverse=True)
    lines = ["| 分组 | 条数 | 平均互动分 | 互动分合计 |", "| --- | --- | --- | --- |"]
    for average, key, count, total in rows:
        lines.append(f"| {key} | {count} | {average:.2f} | {total:.2f} |")
    lines.append("")
    return lines


def _best_group(posts: list[dict], fields: list[str], weights: dict) -> str:
    best_name = ""
    best_score = -1.0
    for field in fields:
        buckets: dict[str, list[float]] = {}
        for post in posts:
            key = post.get(field) or ""
            if not key:
                continue
            buckets.setdefault(key, []).append(_engagement(post, weights))
        for key, scores in buckets.items():
            average = sum(scores) / len(scores)
            if average > best_score:
                best_score = average
                best_name = key
    return best_name


def _money(costs: list[dict]) -> str:
    return f"{sum(cost['amount_cny'] for cost in costs):.4f}"
