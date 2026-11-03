"""人工卡片。只有五类能打断人，其余事情自己处理。"""

from __future__ import annotations

import os

from media_hub.context import App
from media_hub.db import get_card, insert_card, list_cards, session, update_card
from media_hub.errors import HubError
from media_hub.util import new_id, write_json

CARD_TYPES = ("spend", "creative_direction", "delete_data", "external_delivery", "take_select")
TYPE_LABELS = {
    "spend": "花钱",
    "creative_direction": "改方向",
    "delete_data": "删数据",
    "external_delivery": "对外发布",
    "take_select": "今日待发",
}


def ensure_whitelist(type_: str) -> None:
    if type_ not in CARD_TYPES:
        raise HubError(f"卡片类型不在白名单：{type_}")


def make_card(
    app: App,
    *,
    type_: str,
    title: str,
    body: dict,
    options: list[dict],
    task_id: str | None = None,
) -> dict:
    ensure_whitelist(type_)
    return {
        "id": new_id("card"),
        "type": type_,
        "task_id": task_id,
        "title": title,
        "body": body,
        "options": options,
        "status": "open",
        "decision": None,
        "note": None,
        "created_at": app.now(),
        "decided_at": None,
    }


def create_card(app: App, **kwargs) -> dict:
    card = make_card(app, **kwargs)
    with session(app) as conn:
        insert_card(conn, card)
    publish(app, [card])
    return card


def publish(app: App, new_cards: list[dict] | None = None) -> None:
    from media_hub.feishu import push_summary
    from media_hub.inbox_html import render_inbox

    with session(app) as conn:
        cards = list_cards(conn)
    outbox = app.home / "hub" / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    keep = set()
    for card in cards:
        filename = f"{card['id']}.json"
        keep.add(filename)
        write_json(outbox / filename, card)
    for path in outbox.glob("*.json"):
        if path.name not in keep and path.name != ".gitkeep":
            path.unlink()
    render_inbox(app, cards)
    webhook = os.environ.get("FEISHU_BOT_WEBHOOK", "").strip()
    if webhook and new_cards:
        for card in new_cards:
            try:
                push_summary(webhook, card)
            except Exception:
                # 推送失败不挡住台账。人仍然可以看本地收件页。
                continue


def option_ids(card: dict) -> set[str]:
    return {item["id"] for item in card.get("options") or []}


def load_card(app: App, card_id: str) -> dict:
    with session(app) as conn:
        card = get_card(conn, card_id)
    if card is None:
        raise HubError(f"没有这张卡片：{card_id}")
    return card


def save_card_fields(app: App, card_id: str, **fields) -> None:
    with session(app) as conn:
        update_card(conn, card_id, **fields)
