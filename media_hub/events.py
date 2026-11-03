"""统一事件。外部源和流水线内部都用这一个形状。"""

from __future__ import annotations

from media_hub.context import App
from media_hub.util import dedupe_key, new_id


def build_external_event(app: App, item: dict) -> dict:
    title = (item.get("title") or "").strip() or "未命名"
    url = (item.get("url") or "").strip()
    source = item["source"]
    event_id = new_id("evt")
    payload = dict(item.get("payload") or {})
    payload["bundle_id"] = event_id
    return {
        "id": event_id,
        "source": source,
        "type": item["type"],
        "title": title,
        "url": url,
        "summary": (item.get("summary") or "").strip(),
        "published_at": item.get("published_at") or app.now(),
        "payload": payload,
        "dedupe_key": dedupe_key(source, item.get("dedupe_url") or url, title),
        "origin": "external",
        "status": "new",
        "bundle_id": event_id,
        "created_at": app.now(),
    }


def build_internal_event(app: App, parent: dict, *, type_: str, payload: dict, title: str | None = None) -> dict:
    event_id = new_id("evt")
    body = dict(payload)
    body.setdefault("bundle_id", parent.get("bundle_id") or parent["id"])
    return {
        "id": event_id,
        "source": parent.get("source") or "pipeline",
        "type": type_,
        "title": title or parent.get("title") or "",
        "url": body.get("source_url") or parent.get("url") or "",
        "summary": body.get("summary") if body.get("summary") is not None else (parent.get("summary") or ""),
        "published_at": parent.get("published_at") or app.now(),
        "payload": body,
        "dedupe_key": parent.get("dedupe_key") or "",
        "origin": "internal",
        "status": "new",
        "bundle_id": body["bundle_id"],
        "created_at": app.now(),
    }
