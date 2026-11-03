"""长文页。一篇一页：大纲，然后每个平台一个折叠标题。图片优先走 Notion 文件上传。"""

from __future__ import annotations

import base64
import json
import os
import re
from pathlib import Path

from media_hub.context import App
from media_hub.errors import HubError
from media_hub.notion_sync import NOTION_VERSION, NotionClient, default_transport

API_ROOT = "https://api.notion.com"


def longform_configured() -> bool:
    return bool(os.environ.get("NOTION_TOKEN", "").strip() and os.environ.get("NOTION_LONGFORM_DATABASE_ID", "").strip())


def client_from_env() -> NotionClient | None:
    token = os.environ.get("NOTION_TOKEN", "").strip()
    database_id = os.environ.get("NOTION_LONGFORM_DATABASE_ID", "").strip()
    if not token or not database_id:
        return None
    return NotionClient(token, database_id, transport=_transport)


def _transport(method: str, path: str, body: dict | None, token: str) -> dict:
    if body and body.get("_multipart"):
        return _send_multipart(path, body, token)
    return default_transport(method, path, body, token)


def _send_multipart(path: str, body: dict, token: str) -> dict:
    from media_hub import USER_AGENT
    from media_hub import net

    raw = base64.b64decode(body.get("content_base64") or "")
    boundary = "mediahublongform"
    filename = body.get("filename") or "image.png"
    content_type = body.get("content_type") or "image/png"
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    response = net.http_exchange(
        API_ROOT + path,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Notion-Version": NOTION_VERSION,
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": USER_AGENT,
        },
        body=head + raw + tail,
        timeout=60,
    )
    status = int(response.get("status") or 0)
    if status >= 400:
        detail = ""
        try:
            detail = str((json.loads(response.get("body") or "{}")).get("message") or "")
        except json.JSONDecodeError:
            detail = ""
        if token and token in detail:
            detail = detail.replace(token, "***")
        from media_hub.notion_sync import notion_error_message

        raise HubError(notion_error_message(status, detail))
    if not response.get("body"):
        return {"id": path.split("/")[-2] if path.endswith("/send") else ""}
    return json.loads(response["body"])


def push_all_longforms(app: App, client: NotionClient | None = None) -> dict:
    client = client or client_from_env()
    if client is None:
        return {"configured": False, "pushed": 0}
    from media_hub.longform import list_longforms

    pushed = 0
    for row in list_longforms(app):
        push_longform(app, row["id"], client=client)
        pushed += 1
    return {"configured": True, "pushed": pushed}


def push_longform(app: App, lf_id: str, client: NotionClient | None = None) -> dict:
    client = client or client_from_env()
    if client is None:
        return {"configured": False, "page_id": ""}
    from media_hub.longform import get_longform, set_notion_page

    record = get_longform(app, lf_id)
    props = _properties(app, record)
    uploads = _load_uploads(_upload_path(app, lf_id))
    children = _children(app, record, client, uploads)
    _save_uploads(_upload_path(app, lf_id), uploads)
    existing = _find_page(client, lf_id)
    owned = _owned_path(app, lf_id)
    if existing:
        page_id = existing["id"]
        client.update_page(page_id, props)
        _sync_children(client, page_id, children, owned)
    else:
        page_id = _create_page(client, props, children, owned)
    set_notion_page(app, lf_id, page_id)
    return {"configured": True, "page_id": page_id, "created": existing is None}


def pull_longform(app: App, client: NotionClient | None = None) -> dict:
    client = client or client_from_env()
    if client is None:
        return {"configured": False, "applied": []}
    from media_hub.longform import approve_outline, get_longform, set_status

    applied = []
    for row in client.query({}):
        lf_id = _rich(row, "长文ID")
        remote = _select_name(row, "状态")
        if not lf_id or not remote:
            continue
        try:
            local = get_longform(app, lf_id)
        except HubError:
            continue
        if remote == "大纲通过" and local["status"] == "待审大纲":
            approve_outline(app, lf_id, "大纲通过")
            applied.append({"id": lf_id, "status": "大纲通过"})
        elif remote == "重写" and local["status"] == "待审大纲":
            approve_outline(app, lf_id, "重写")
            applied.append({"id": lf_id, "status": "重写"})
        elif remote == "已发" and local["status"] != "已发":
            set_status(app, lf_id, "已发")
            applied.append({"id": lf_id, "status": "已发"})
    return {"configured": True, "applied": applied}


def _create_page(client: NotionClient, properties: dict, children: list[dict], owned_path: Path) -> str:
    first = children[:80]
    rest = children[80:]
    created = client._call(
        "POST",
        "/v1/pages",
        {
            "parent": {"type": "data_source_id", "data_source_id": client.data_source_id()},
            "properties": properties,
            "children": first,
        },
    )
    page_id = created.get("id") or ""
    if page_id and rest:
        client._call("PATCH", f"/v1/blocks/{page_id}/children", {"children": rest})
    if page_id:
        _save_owned(owned_path, [block.get("id") for block in _list_children(client, page_id) if block.get("id")])
    return page_id


def _sync_children(client: NotionClient, page_id: str, children: list[dict], owned_path: Path) -> None:
    """只改中台自己写过的块。用户后来加在页面上的块留着。"""
    owned = set(_load_owned(owned_path))
    listed = _list_children(client, page_id)
    user_ids = {block.get("id") for block in listed if block.get("id") and block.get("id") not in owned}
    for block in listed:
        block_id = block.get("id")
        if block_id and block_id in owned:
            client._call("DELETE", f"/v1/blocks/{block_id}", None)
    for start in range(0, len(children), 50):
        client._call("PATCH", f"/v1/blocks/{page_id}/children", {"children": children[start : start + 50]})
    refreshed = _list_children(client, page_id)
    _save_owned(owned_path, [block.get("id") for block in refreshed if block.get("id") and block.get("id") not in user_ids])


def _list_children(client: NotionClient, page_id: str) -> list[dict]:
    found = []
    cursor = None
    for _ in range(5):
        path = f"/v1/blocks/{page_id}/children"
        if cursor:
            path += f"?start_cursor={cursor}"
        listed = client._call("GET", path, None)
        found.extend(listed.get("results") or [])
        if not listed.get("has_more") or not listed.get("next_cursor"):
            break
        cursor = listed.get("next_cursor")
    return found


def _owned_path(app: App, lf_id: str) -> Path:
    return app.home / "hub" / "longform" / lf_id / "notion-owned.json"


def _upload_path(app: App, lf_id: str) -> Path:
    return app.home / "hub" / "longform" / lf_id / "notion-uploads.json"


def _load_owned(path: Path) -> list[str]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    return [str(item) for item in data] if isinstance(data, list) else []


def _save_owned(path: Path, ids: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ids, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _find_page(client: NotionClient, lf_id: str) -> dict | None:
    rows = client.query({"filter": {"property": "长文ID", "rich_text": {"equals": lf_id}}})
    for row in rows:
        if _rich(row, "长文ID") == lf_id:
            return row
    return None


def _properties(app: App, record: dict) -> dict:
    platforms = json.loads(record.get("platforms") or "[]")
    props = {
        "标题": {"title": [{"type": "text", "text": {"content": _clip(record.get("title") or "未命名")}}]},
        "长文ID": {"rich_text": [{"type": "text", "text": {"content": record["id"]}}]},
        "状态": {"select": {"name": record.get("status") or "写作中"}},
        "日期": {"date": {"start": (record.get("created_at") or app.today())[:10]}},
    }
    if platforms:
        props["平台"] = {"multi_select": [{"name": name} for name in platforms]}
    url = record.get("url") or ""
    if url.startswith("http://") or url.startswith("https://"):
        props["来源"] = {"url": url}
    return props


def _children(app: App, record: dict, client: NotionClient, uploads: dict) -> list[dict]:
    folder = app.home / "hub" / "longform" / record["id"]
    blocks: list[dict] = []
    cover = folder / "images" / "cover.png"
    if cover.exists():
        blocks.append(_image_block(client, cover, uploads))
    else:
        prompt_path = folder / "images" / "cover-prompt.txt"
        if prompt_path.exists():
            blocks.extend(markdown_to_blocks("封面\n\n" + prompt_path.read_text(encoding="utf-8")))
    blocks.append(_toggle("大纲", markdown_to_blocks(record.get("outline") or "大纲还没写。")))
    if (record.get("master") or "").strip():
        blocks.append(_toggle("母稿", markdown_to_blocks(record.get("master") or "")))
    images = folder / "images"
    for name in ("flow.png", "table.png", "chart.png"):
        path = images / name
        if path.exists():
            blocks.append(_image_block(client, path, uploads))
    rendered = json.loads(record.get("platforms_json") or "{}")
    labels = {
        "x_article": "X Articles",
        "wechat": "微信公众号",
        "zhihu": "知乎",
        "xiaohongshu": "小红书",
    }
    for key, label in labels.items():
        body = rendered.get(key) or {}
        if key == "xiaohongshu":
            text = "\n\n".join(part for part in (body.get("caption"), body.get("hashtags")) if part)
            chunks = markdown_to_blocks(text or "还没写")
            xhs_dir = images / "xhs"
            if xhs_dir.exists():
                for image in sorted(xhs_dir.glob("*.png")):
                    chunks.append(_image_block(client, image, uploads))
        else:
            chunks = markdown_to_blocks(body.get("markdown") or "还没写")
        blocks.append(_toggle(label, chunks))
    return blocks


def markdown_to_blocks(markdown: str) -> list[dict]:
    """把 Markdown 收成 Notion 块，不再把 # 和 ** 原样塞进段落。"""
    blocks = []
    for raw in (markdown or "").splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        if line.startswith("### "):
            blocks.append(_heading("heading_3", line[4:].strip()))
        elif line.startswith("## "):
            blocks.append(_heading("heading_2", line[3:].strip()))
        elif line.startswith("# "):
            blocks.append(_heading("heading_1", line[2:].strip()))
        elif line.startswith("> "):
            blocks.append(_rich_block("quote", line[2:].strip()))
        elif line.startswith("- ") or line.startswith("* "):
            blocks.append(_rich_block("bulleted_list_item", line[2:].strip()))
        else:
            blocks.append(_rich_block("paragraph", line.strip()))
    return blocks or _paragraphs("（空）")


def _heading(kind: str, text: str) -> dict:
    return {"object": "block", "type": kind, kind: {"rich_text": _rich_text(text)}}


def _rich_block(kind: str, text: str) -> dict:
    return {"object": "block", "type": kind, kind: {"rich_text": _rich_text(text)}}


def _rich_text(text: str) -> list[dict]:
    pattern = re.compile(r"\*\*(.+?)\*\*|\[([^\]]+)\]\((https?://[^)\s]+)\)")
    pieces = []
    cursor = 0
    for match in pattern.finditer(text or ""):
        if match.start() > cursor:
            pieces.extend(_plain_chunks(text[cursor : match.start()]))
        if match.group(1) is not None:
            pieces.extend(_plain_chunks(match.group(1), bold=True))
        else:
            pieces.extend(_plain_chunks(match.group(2), url=match.group(3)))
        cursor = match.end()
    if cursor < len(text or ""):
        pieces.extend(_plain_chunks((text or "")[cursor:]))
    return pieces or [{"type": "text", "text": {"content": " "}}]


def _plain_chunks(text: str, bold: bool = False, url: str = "") -> list[dict]:
    chunks = []
    for index in range(0, len(text), 1800):
        piece = text[index : index + 1800]
        if not piece:
            continue
        item = {"type": "text", "text": {"content": piece}}
        if url:
            item["text"]["link"] = {"url": url}
        if bold:
            item["annotations"] = {"bold": True}
        chunks.append(item)
    return chunks


def _image_block(client: NotionClient, path: Path, uploads: dict) -> dict:
    file_id = uploads.get(path.name) or _try_upload(client, path)
    if file_id:
        uploads[path.name] = file_id
        return {
            "object": "block",
            "type": "image",
            "image": {"type": "file_upload", "file_upload": {"id": file_id}},
        }
    return _paragraphs(f"图片文件：{path}（代码绘制，未上传。不使用别人的图。）")[0]


def _load_uploads(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _save_uploads(path: Path, uploads: dict) -> None:
    if not uploads:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(uploads, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _try_upload(client: NotionClient, path: Path) -> str:
    try:
        created = client._call(
            "POST",
            "/v1/file_uploads",
            {"mode": "single_part", "filename": path.name, "content_type": "image/png"},
        )
    except HubError:
        return ""
    file_id = str(created.get("id") or "")
    if not file_id:
        return ""
    payload = {
        "_multipart": True,
        "filename": path.name,
        "content_type": "image/png",
        "content_base64": base64.b64encode(path.read_bytes()).decode("ascii"),
    }
    try:
        client._call("POST", f"/v1/file_uploads/{file_id}/send", payload)
    except HubError:
        return ""
    return file_id


def _toggle(title: str, children: list[dict]) -> dict:
    return {
        "object": "block",
        "type": "heading_2",
        "heading_2": {
            "rich_text": [{"type": "text", "text": {"content": title}}],
            "is_toggleable": True,
            "children": children or _paragraphs("（空）"),
        },
    }


def _paragraphs(text: str) -> list[dict]:
    text = (text or "").strip() or "（空）"
    blocks = []
    for chunk in _chunks(text):
        blocks.append(
            {
                "object": "block",
                "type": "paragraph",
                "paragraph": {"rich_text": [{"type": "text", "text": {"content": chunk}}]},
            }
        )
    return blocks


def _chunks(text: str, size: int = 1800) -> list[str]:
    return [text[index : index + size] for index in range(0, len(text), size)] or ["（空）"]


def _clip(text: str, limit: int = 1800) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _rich(row: dict, name: str) -> str:
    chunks = []
    prop = ((row.get("properties") or {}).get(name)) or {}
    for part in prop.get("rich_text") or []:
        chunks.append(part.get("plain_text") or (part.get("text") or {}).get("content") or "")
    return "".join(chunks)


def _select_name(row: dict, name: str) -> str:
    selected = (((row.get("properties") or {}).get(name)) or {}).get("select") or {}
    return selected.get("name") or ""
