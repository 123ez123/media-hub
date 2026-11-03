"""裁决表。config/decisions.json 是源头，库只是给查询用的快照。"""

from __future__ import annotations

import sqlite3

from media_hub.context import App
from media_hub.db import replace_decisions, session
from media_hub.errors import HubError
from media_hub.util import new_id, read_json, write_json

SKIP_SCOPES = {"budget", "budget_stop", "image_spend"}


def path_of(app: App):
    return app.home / "config" / "decisions.json"


def load_entries(app: App) -> list[dict]:
    path = path_of(app)
    if not path.exists():
        raise HubError("缺少 config/decisions.json")
    data = read_json(path)
    entries = data.get("entries") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise HubError("decisions.json 的 entries 必须是数组")
    return entries


def save_entries(app: App, entries: list[dict]) -> None:
    write_json(path_of(app), {"entries": entries})


def sync_decisions(app: App, conn: sqlite3.Connection | None = None) -> list[dict]:
    entries = load_entries(app)
    if conn is None:
        with session(app) as owned:
            replace_decisions(owned, entries)
    else:
        replace_decisions(conn, entries)
    return entries


def relevant_decisions(entries: list[dict], skill_name: str, event: dict) -> list[dict]:
    """每个技能调用都带上全局规矩、点名了这个技能的规矩，以及和这条内容撞上的关键词。"""
    payload = event.get("payload") or {}
    blob = "\n".join(
        [
            event.get("title") or "",
            event.get("summary") or "",
            event.get("url") or "",
            " ".join(payload.get("tags") or []),
            payload.get("topic_class") or "",
        ]
    ).lower()
    picked: list[dict] = []
    seen: set[str] = set()
    for entry in entries:
        if entry.get("scope") in SKIP_SCOPES:
            continue
        take = False
        if entry.get("scope") == "global":
            take = True
        elif skill_name in (entry.get("applies_to") or []):
            take = True
        else:
            for keyword in entry.get("match") or []:
                if keyword and str(keyword).lower() in blob:
                    take = True
                    break
        if not take or entry.get("id") in seen:
            continue
        seen.add(entry["id"])
        picked.append(
            {
                "id": entry.get("id"),
                "status": entry.get("status"),
                "scope": entry.get("scope"),
                "summary": entry.get("summary"),
                "match": entry.get("match") or [],
            }
        )
    return picked


def add_entry(app: App, entry: dict) -> dict:
    entries = load_entries(app)
    entries.append(entry)
    save_entries(app, entries)
    sync_decisions(app)
    return entry


def add_wont_do(
    app: App,
    *,
    match: list[str],
    summary: str,
    source_card_id: str,
    note: str = "",
) -> dict:
    cleaned: list[str] = []
    for item in match:
        text = str(item).strip()
        if text and text not in cleaned:
            cleaned.append(text)
    if not cleaned:
        raise HubError("以后不要这类必须带上可匹配的话题词")
    entries = load_entries(app)
    for existing in entries:
        if existing.get("status") != "wont_do":
            continue
        if set(existing.get("match") or []) == set(cleaned):
            return existing
    entry = {
        "id": new_id("wont"),
        "status": "wont_do",
        "scope": "topic",
        "summary": summary,
        "match": cleaned,
        "applies_to": ["topic_score", "x_post_writer", "reviewer"],
        "source_card_id": source_card_id,
        "note": note,
        "created_at": app.now(),
        "updated_at": app.now(),
    }
    return add_entry(app, entry)


def add_budget_grant(app: App, *, amount_cny: float, source_card_id: str, note: str = "") -> dict:
    entry = {
        "id": new_id("budget"),
        "status": "provisional",
        "scope": "budget",
        "summary": "用户批准今日追加模型预算",
        "match": [],
        "applies_to": [],
        "day": app.today(),
        "amount_cny": amount_cny,
        "source_card_id": source_card_id,
        "note": note,
        "created_at": app.now(),
        "updated_at": app.now(),
    }
    return add_entry(app, entry)


def add_budget_stop(app: App, *, source_card_id: str, note: str = "") -> dict:
    entry = {
        "id": new_id("stop"),
        "status": "decided",
        "scope": "budget_stop",
        "summary": "用户叫停今日超预算调用",
        "match": [],
        "applies_to": [],
        "day": app.today(),
        "source_card_id": source_card_id,
        "note": note,
        "created_at": app.now(),
        "updated_at": app.now(),
    }
    return add_entry(app, entry)


def add_image_spend(app: App, *, source_card_id: str, note: str = "") -> dict:
    entry = {
        "id": new_id("imgspend"),
        "status": "provisional",
        "scope": "image_spend",
        "summary": "用户批准今日使用要花钱的封面后端",
        "match": [],
        "applies_to": [],
        "day": app.today(),
        "purpose": "image",
        "source_card_id": source_card_id,
        "note": note,
        "created_at": app.now(),
        "updated_at": app.now(),
    }
    return add_entry(app, entry)


def extra_budget(entries: list[dict], day: str) -> float:
    total = 0.0
    for entry in entries:
        if entry.get("scope") == "budget" and entry.get("status") == "provisional" and entry.get("day") == day:
            total += float(entry.get("amount_cny") or 0)
    return total


def budget_stopped(entries: list[dict], day: str) -> bool:
    return any(
        entry.get("scope") == "budget_stop" and entry.get("status") == "decided" and entry.get("day") == day
        for entry in entries
    )


def image_spend_approved(entries: list[dict], day: str) -> bool:
    return any(
        entry.get("scope") == "image_spend" and entry.get("status") == "provisional" and entry.get("day") == day
        for entry in entries
    )
