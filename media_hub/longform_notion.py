"""长文页。一篇一页：大纲，然后每个平台一个折叠标题。图片优先走 Notion 文件上传。"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from pathlib import Path

from media_hub.context import App
from media_hub.errors import HubError
from media_hub.notion_sync import NOTION_VERSION, NotionClient, default_transport

API_ROOT = "https://api.notion.com"
CHILD_LIMIT = 100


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
    errors: list[str] = []
    children = _children(app, record, client, uploads, errors)
    children, overflow = _detach_overflow(children)
    _save_uploads(_upload_path(app, lf_id), uploads)
    existing = _find_page(client, lf_id)
    owned = _owned_path(app, lf_id)
    if existing:
        page_id = existing["id"]
        client.update_page(page_id, props)
        _sync_children(client, page_id, children, owned)
    else:
        page_id = _create_page(client, props, children, owned)
    if page_id and overflow:
        _append_overflows(client, page_id, overflow)
    set_notion_page(app, lf_id, page_id)
    if errors:
        raise HubError("图片上传失败：" + "；".join(errors))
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
    first = children[:CHILD_LIMIT]
    rest = children[CHILD_LIMIT:]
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
    for start in range(0, len(children), CHILD_LIMIT):
        client._call("PATCH", f"/v1/blocks/{page_id}/children", {"children": children[start : start + CHILD_LIMIT]})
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


def _children(app: App, record: dict, client: NotionClient, uploads: dict, errors: list[str] | None = None) -> list[dict]:
    errors = errors if errors is not None else []
    folder = app.home / "hub" / "longform" / record["id"]
    images = folder / "images"
    pack = json.loads(record.get("pack_json") or "{}")
    blocks: list[dict] = []
    cover = images / "cover.png"
    if cover.exists():
        blocks.append(_image_block(client, cover, uploads, errors))
        blocks.append(_caption("封面"))
    else:
        prompt_path = images / "cover-prompt.txt"
        if prompt_path.exists():
            blocks.extend(markdown_to_blocks("封面\n\n" + prompt_path.read_text(encoding="utf-8")))
    blocks.append(_toggle("大纲", markdown_to_blocks(record.get("outline") or "大纲还没写。")))
    if (record.get("master") or "").strip():
        blocks.append(_toggle("母稿", markdown_to_blocks(record.get("master") or "")))
    flow = images / "flow.png"
    if flow.exists():
        blocks.append(
            _toggle(
                "流程",
                [_image_block(client, flow, uploads, errors), _caption(_flow_caption(pack))],
            )
        )
    data_chunks = []
    source = _figure_source(pack)
    for name in ("table.png", "chart.png"):
        path = images / name
        if not path.exists():
            continue
        data_chunks.append(_image_block(client, path, uploads, errors))
        data_chunks.append(_caption(source))
    if data_chunks:
        blocks.append(_toggle("数据", data_chunks))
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
            slides = body.get("slides") or []
            xhs_dir = images / "xhs"
            if xhs_dir.exists():
                for index, image in enumerate(sorted(xhs_dir.glob("*.png"))):
                    chunks.append(_image_block(client, image, uploads, errors))
                    caption = slides[index] if index < len(slides) else image.stem
                    chunks.append(_caption(str(caption)))
        else:
            chunks = markdown_to_blocks(body.get("markdown") or "还没写")
        blocks.append(_toggle(label, chunks))
    for section, chunks in _extra_image_sections(folder, pack).items():
        built = []
        for path, caption in chunks:
            if not path.exists():
                continue
            built.append(_image_block(client, path, uploads, errors))
            built.append(_caption(caption))
        if built:
            blocks.append(_toggle(section, built))
    return blocks


def _flow_caption(pack: dict) -> str:
    steps = [str(step).strip() for step in (pack.get("steps") or []) if str(step).strip()]
    if steps:
        return "流程：" + " → ".join(steps)
    return "流程"


def _figure_source(pack: dict) -> str:
    found = []
    for item in pack.get("figures") or []:
        if not isinstance(item, dict):
            continue
        origin = str(item.get("source") or item.get("source_url") or "").strip()
        if origin and origin not in found:
            found.append(origin)
    return "来源：" + "；".join(found) if found else "来源：见原文"


def _extra_image_sections(folder: Path, pack: dict) -> dict[str, list[tuple[Path, str]]]:
    grouped: dict[str, list[tuple[Path, str]]] = {}
    for item in pack.get("extra_images") or []:
        if isinstance(item, str):
            item = {"file": item}
        if not isinstance(item, dict):
            continue
        name = str(item.get("file") or "").strip()
        if not name:
            continue
        path = folder / "images" / name
        if not path.exists():
            path = folder / name
        section = str(item.get("section") or "附图").strip() or "附图"
        caption = str(item.get("caption") or "").strip() or path.stem
        grouped.setdefault(section, []).append((path, caption))
    return grouped


def _caption(text: str) -> dict:
    return _rich_block("paragraph", text or " ")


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
        elif re.match(r"\d+[.、．]\s+", line):
            blocks.append(_rich_block("numbered_list_item", re.sub(r"^\d+[.、．]\s+", "", line).strip()))
        else:
            blocks.append(_rich_block("paragraph", line.strip()))
    return blocks or _paragraphs("（空）")


def _heading(kind: str, text: str) -> dict:
    return {"object": "block", "type": kind, kind: {"rich_text": _rich_text(text)}}


def _rich_block(kind: str, text: str) -> dict:
    return {"object": "block", "type": kind, kind: {"rich_text": _rich_text(text)}}


def _rich_text(text: str) -> list[dict]:
    pattern = re.compile(
        r"\*\*(.+?)\*\*|\[([^\]]+)\]\((https?://[^)\s]+)\)|(https?://[^\s<>\]\)\"']+)"
    )
    pieces = []
    cursor = 0
    for match in pattern.finditer(text or ""):
        if match.start() > cursor:
            pieces.extend(_plain_chunks(text[cursor : match.start()]))
        if match.group(1) is not None:
            pieces.extend(_plain_chunks(match.group(1), bold=True))
        elif match.group(2) is not None:
            pieces.extend(_plain_chunks(match.group(2), url=match.group(3)))
        else:
            pieces.extend(_plain_chunks(match.group(4), url=match.group(4)))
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


def content_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _image_block(client: NotionClient, path: Path, uploads: dict, errors: list[str] | None = None) -> dict:
    errors = errors if errors is not None else []
    key = content_hash(path)
    file_id = str(uploads.get(key) or "")
    if not file_id:
        try:
            file_id = _try_upload(client, path)
        except HubError as exc:
            errors.append(f"{path.name}：{exc}")
            file_id = ""
        if not file_id:
            if not any(path.name in item for item in errors):
                errors.append(f"{path.name}：没有返回文件编号")
            return _paragraphs(f"图片文件：{path}（上传失败。不使用别人的图。）")[0]
        uploads[key] = file_id
    return {
        "object": "block",
        "type": "image",
        "image": {"type": "file_upload", "file_upload": {"id": file_id}},
    }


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
    created = client._call(
        "POST",
        "/v1/file_uploads",
        {"mode": "single_part", "filename": path.name, "content_type": "image/png"},
    )
    file_id = str(created.get("id") or "")
    if not file_id:
        raise HubError(f"{path.name} 没有返回文件编号")
    payload = {
        "_multipart": True,
        "filename": path.name,
        "content_type": "image/png",
        "content_base64": base64.b64encode(path.read_bytes()).decode("ascii"),
    }
    client._call("POST", f"/v1/file_uploads/{file_id}/send", payload)
    return file_id


def _toggle(title: str, children: list[dict]) -> dict:
    body = children or _paragraphs("（空）")
    block = {
        "object": "block",
        "type": "heading_2",
        "heading_2": {
            "rich_text": [{"type": "text", "text": {"content": title}}],
            "is_toggleable": True,
            "children": body[:CHILD_LIMIT],
        },
    }
    if len(body) > CHILD_LIMIT:
        block["_overflow"] = body[CHILD_LIMIT:]
    return block


def _detach_overflow(blocks: list[dict]) -> tuple[list[dict], list[tuple[str, list[dict]]]]:
    clean = []
    pending = []
    for block in blocks:
        extra = block.pop("_overflow", None)
        if extra:
            title = block["heading_2"]["rich_text"][0]["text"]["content"]
            pending.append((title, extra))
        clean.append(block)
    return clean, pending


def _append_overflows(client: NotionClient, page_id: str, pending: list[tuple[str, list[dict]]]) -> None:
    listed = _list_children(client, page_id)
    for title, extra in pending:
        block_id = ""
        for block in listed:
            if _heading_text(block) == title and block.get("id"):
                block_id = block["id"]
                break
        if not block_id:
            continue
        for start in range(0, len(extra), CHILD_LIMIT):
            client._call(
                "PATCH",
                f"/v1/blocks/{block_id}/children",
                {"children": extra[start : start + CHILD_LIMIT]},
            )


def _heading_text(block: dict) -> str:
    for kind in ("heading_1", "heading_2", "heading_3"):
        rich = ((block.get(kind) or {}).get("rich_text")) or []
        if rich:
            return rich[0].get("plain_text") or ((rich[0].get("text") or {}).get("content") or "")
    return ""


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
