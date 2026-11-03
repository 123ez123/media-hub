"""飞书自定义机器人，只推一条摘要。没有回调按钮。"""

from __future__ import annotations

from media_hub import net
from media_hub.cards import TYPE_LABELS


def summary_text(card: dict) -> str:
    label = TYPE_LABELS.get(card["type"], card["type"])
    lines = [
        f"【媒体中台·{label}】{card['title']}",
        "打开本地 hub/inbox.html 看全文。飞书这里只有摘要，没有按钮。",
    ]
    options = card.get("options") or []
    if options:
        shown = "、".join(item["id"] for item in options[:8])
        lines.append(f"可选：{shown}")
        lines.append(f"拍板命令：python hub.py decide {card['id']} <选项>")
    text = "\n".join(lines)
    return text[:1800]


def push_summary(webhook: str, card: dict) -> str:
    return net.http_post_json(
        webhook,
        {"msg_type": "text", "content": {"text": summary_text(card)}},
    )
