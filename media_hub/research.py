"""长文资料包。主原文复用 articles.py，再跟原文里的相关链接，搜索默认关闭。"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from media_hub.articles import fetch_article
from media_hub.context import App
from media_hub.numbers import NUM_RE, mask_urls, quantity_at

LINK_RE = re.compile(r"https?://[^\s<>\]\)\"']+")
PREFERRED = ("github.com", "arxiv.org", "huggingface.co")


def collect_pack(app: App, *, url: str, title: str, summary: str = "") -> dict:
    main = fetch_article(app, url, summary=summary)
    related_urls = _related_urls(main.get("text") or "", url)
    extra = _search(app, title)
    for item in extra:
        if item not in related_urls and item != url:
            related_urls.append(item)
    related = []
    for link in related_urls[:4]:
        loaded = fetch_article(app, link, summary="")
        related.append(
            {
                "url": link,
                "title": link,
                "status": loaded.get("status"),
                "text": loaded.get("text") or "",
                "key_facts": loaded.get("key_facts") or [],
            }
        )
    claims = []
    claims.extend(_claims(main.get("text") or "", url))
    for item in related:
        if item["status"] == "ok":
            claims.extend(_claims(item["text"], item["url"]))
    return {
        "title": title,
        "summary": summary,
        "main": {
            "url": url,
            "title": (main.get("title") or "").strip(),
            "status": main.get("status"),
            "text": main.get("text") or "",
            "key_facts": main.get("key_facts") or [],
        },
        "related": related[:4],
        "claims": claims[:12],
        "figures": (
            _figures(main.get("text") or "", url)
            + [
                figure
                for item in related
                if item["status"] == "ok"
                for figure in _figures(item["text"], item["url"])
            ]
        )[:6],
    }


def source_blob(pack: dict) -> str:
    parts = [pack.get("summary") or "", pack.get("main", {}).get("text") or ""]
    parts.extend(pack.get("main", {}).get("key_facts") or [])
    for item in pack.get("related") or []:
        if item.get("status") == "ok":
            parts.append(item.get("text") or "")
            parts.extend(item.get("key_facts") or [])
    return "\n".join(str(part) for part in parts if part)


def _figures(text: str, source: str) -> list[dict]:
    found = []
    masked = mask_urls(text)
    for sentence in re.split(r"[。！？\n]", masked):
        sentence = sentence.strip()
        if not sentence:
            continue
        for match in NUM_RE.finditer(sentence):
            label = _label_before(sentence, match.start())
            if not label:
                continue
            qty = quantity_at(sentence, match)
            found.append(
                {
                    "label": label,
                    "value": qty.raw,
                    "unit": qty.unit,
                    "source": source,
                    "claim": sentence[:160],
                    "source_url": source,
                }
            )
            if len(found) >= 6:
                return found
    return found


def _label_before(sentence: str, index: int) -> str:
    before = re.sub(r"\s+", "", sentence[:index])
    before = before.strip("，,、：:；;（(）)")
    if not before:
        return ""
    label = before[-12:]
    label = label.strip("，,、：:；;（(）)")
    if not label or label.lower().startswith("http"):
        return ""
    return label


def _claims(text: str, url: str) -> list[dict]:
    found = []
    for part in re.split(r"[。！？\n]", text or ""):
        sentence = part.strip()
        if len(sentence) < 8 or not re.search(r"\d", sentence):
            continue
        found.append({"claim": sentence[:160], "source_url": url, "excerpt": sentence[:160]})
    return found


def _related_urls(text: str, main_url: str) -> list[str]:
    found = []
    for link in LINK_RE.findall(text or ""):
        link = link.rstrip(".,)")
        if link == main_url or "aihot.news" in link:
            continue
        if link not in found:
            found.append(link)
    preferred = [link for link in found if _preferred(link)]
    others = [link for link in found if link not in preferred]
    return (preferred + others)[:4]


def _preferred(url: str) -> bool:
    host = urlsplit(url).netloc.lower()
    if any(name in host for name in PREFERRED):
        return True
    return url.lower().endswith(".pdf")


def _search(app: App, title: str) -> list[str]:
    name = ((app.settings().get("longform") or {}).get("search_provider")) or "none"
    if name in {"", "none", "off"}:
        return []
    if name == "fixture":
        rows = ((app.settings().get("longform") or {}).get("search_fixtures")) or {}
        return list(rows.get(title) or [])
    return []
