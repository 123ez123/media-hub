"""生成本地 hub/inbox.html，给手机浏览器看。"""

from __future__ import annotations

from html import escape

from media_hub.cards import TYPE_LABELS
from media_hub.context import App


def render_inbox(app: App, cards: list[dict]) -> None:
    open_cards = [card for card in cards if card["status"] == "open"]
    recent = [card for card in cards if card["status"] != "open"][-8:]
    parts = [
        "<!DOCTYPE html>",
        '<html lang="zh-CN">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<title>媒体中台 · 待拍板</title>",
        "<style>",
        "body{margin:0;background:#f6f1e8;color:#1d1a17;font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Noto Sans CJK SC','Noto Sans SC','WenQuanYi Micro Hei',sans-serif;font-size:18px;line-height:1.55;}",
        "main{max-width:720px;margin:0 auto;padding:20px 16px 48px;}",
        "h1{font-size:28px;margin:0 0 8px;}",
        "h2{font-size:22px;margin:28px 0 12px;}",
        ".lead{color:#5c534c;margin-top:0;}",
        ".card{background:#fffdf8;border:1px solid #e4d8c8;border-radius:16px;padding:16px;margin:0 0 16px;}",
        ".tag{display:inline-block;background:#1d1a17;color:#fffdf8;border-radius:999px;padding:2px 10px;font-size:14px;}",
        ".item{border-top:1px solid #efe4d6;margin-top:14px;padding-top:14px;}",
        ".ver{background:#f7f1e7;border-radius:12px;padding:10px 12px;margin:8px 0;white-space:pre-wrap;}",
        ".risk{color:#8a3b12;}",
        "a{color:#8a3b12;}",
        "code{font-size:16px;}",
        "img.cover{width:100%;border-radius:12px;margin-top:8px;}",
        "</style>",
        "</head>",
        "<body><main>",
        "<h1>待你拍板</h1>",
        '<p class="lead">系统不发帖。选中以后，命令行会给你一条 X 的 intent 链接，你自己点出去发。</p>',
    ]
    if not open_cards:
        parts.append('<p class="card">现在没有待处理的卡片。</p>')
    for card in open_cards:
        parts.append(_render_card(card))
    if recent:
        parts.append("<h2>最近已经处理的</h2>")
        for card in reversed(recent):
            decision = escape(card.get("decision") or "")
            title = escape(card["title"])
            parts.append(f'<p class="card">{title} · 已选 {decision}</p>')
    parts.append("</main></body></html>")
    target = app.home / "hub" / "inbox.html"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(parts), encoding="utf-8")


def _render_card(card: dict) -> str:
    label = escape(TYPE_LABELS.get(card["type"], card["type"]))
    chunks = ['<article class="card">', f'<span class="tag">{label}</span>', f"<h2>{escape(card['title'])}</h2>"]
    body = card.get("body") or {}
    if card["type"] == "take_select":
        chunks.append(f"<p>{escape(body.get('intro') or '')}</p>")
        for item in body.get("items") or []:
            chunks.append('<section class="item">')
            chunks.append(f"<h3>{item['index']}. {escape(item.get('title') or '')}</h3>")
            if item.get("url"):
                url = escape(item["url"])
                chunks.append(f'<p><a href="{url}">{url}</a></p>')
            for version in item.get("versions") or []:
                chunks.append(
                    f"<div class=\"ver\"><strong>版本 {escape(str(version.get('id') or ''))}</strong><br>"
                    f"{escape(version.get('text') or '')}</div>"
                )
            prompts = item.get("cover_prompts") or []
            if prompts:
                chunks.append("<p><strong>封面提示词</strong><br>" + "<br>".join(escape(p) for p in prompts) + "</p>")
            if item.get("cover_image"):
                chunks.append(f'<img class="cover" alt="占位封面" src="{escape(item["cover_image"])}">')
            chunks.append(f"<p class=\"risk\">风险：{escape(item.get('risk') or '')}</p>")
            if item.get("choice"):
                chunks.append(f"<p>已选：{escape(str(item['choice']))}</p>")
            chunks.append("</section>")
    else:
        detail = body.get("detail") or body.get("reason") or ""
        if detail:
            chunks.append(f"<p>{escape(str(detail))}</p>")
        issues = body.get("issues") or []
        if issues:
            chunks.append("<ul>")
            for issue in issues:
                chunks.append(f"<li>{escape(issue.get('message') or '')}</li>")
            chunks.append("</ul>")
    chunks.append("<p><strong>怎么拍板</strong></p><ul>")
    for option in card.get("options") or []:
        command = f"python hub.py decide {card['id']} {option['id']}"
        chunks.append(f"<li>{escape(option.get('label') or option['id'])}<br><code>{escape(command)}</code></li>")
    chunks.append("</ul></article>")
    return "\n".join(chunks)
