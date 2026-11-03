"""Notion 数据库双向同步。令牌只从环境变量读，不写进日志。"""

from __future__ import annotations

import json
import os

from media_hub import USER_AGENT
from media_hub import net
from media_hub.context import App
from media_hub.db import list_cards, session
from media_hub.engine import decide
from media_hub.errors import HubError
from media_hub.posts import intent_url

NOTION_VERSION = "2026-03-11"
API_ROOT = "https://api.notion.com"

# 用户在 Notion 里要建的字段。notion-schema 按这张表打印。
SCHEMA = (
    ("标题", "title", "这一条的标题"),
    ("卡片ID", "rich_text", "本地 take_select 卡片 id，和序号一起用来幂等"),
    ("序号", "number", "卡片里的序号，从 1 开始"),
    ("版本A", "rich_text", "第一版口语文案"),
    ("版本B", "rich_text", "第二版口语文案"),
    ("封面提示词", "rich_text", "封面提示词，不是图片"),
    ("风险", "rich_text", "审查留下的风险提示"),
    ("原文要点", "rich_text", "可选。原文里抽出的短要点；库里没有这一列时推送会跳过"),
    ("来源", "url", "原始出处链接"),
    ("发A链接", "url", "版本 A 的 x.com/intent/post 链接，手机点开自己发"),
    ("发B链接", "url", "版本 B 的 x.com/intent/post 链接，手机点开自己发"),
    ("选择", "select", "待定 / 发A / 发B / 跳过 / 以后别出这类 / 写长文"),
    ("状态", "select", "待选 / 已记录"),
    ("日期", "date", "卡片日期，YYYY-MM-DD"),
)

CHOICE_TO_KIND = {
    "发A": "postA",
    "发B": "postB",
    "跳过": "skip",
    "以后别出这类": "never",
    "写长文": "longform",
}

LONGFORM_SCHEMA = (
    ("标题", "title", "长文标题"),
    ("长文ID", "rich_text", "本地 longform id，用来幂等"),
    ("状态", "select", "待审大纲 / 大纲通过 / 重写 / 写作中 / 待发 / 已发"),
    ("平台", "multi_select", "x_article / wechat / zhihu / xiaohongshu"),
    ("来源", "url", "主原文链接"),
    ("日期", "date", "立项日期"),
)


def notion_configured() -> bool:
    return bool(os.environ.get("NOTION_TOKEN", "").strip() and os.environ.get("NOTION_DATABASE_ID", "").strip())


def print_longform_schema() -> None:
    print("Notion 长文库字段（属性名必须一致）")
    print("环境变量 NOTION_LONGFORM_DATABASE_ID。Notion-Version：2026-03-11。")
    for name, kind, note in LONGFORM_SCHEMA:
        print(f"{name}\t{kind}\t{note}")
    print("状态选项：待审大纲、大纲通过、重写、写作中、待发、已发。")
    print("发帖库的「选择」若要触发长文，请加上选项「写长文」。notion-push 会在读得到现有选项时补上这一项。")


def notion_error_message(status: int, detail: str = "") -> str:
    """404 多半是库没共享给集成。令牌不要出现在这句话里。"""
    text = detail or ""
    if status == 404 or "object_not_found" in text.lower() or "could not find" in text.lower():
        return "数据库未共享给集成：在 Notion 里 ••• → Connections 加上你的集成"
    return f"Notion 返回 HTTP {status} {text}".strip()


def print_schema() -> None:
    print("Notion 数据库字段（属性名必须一致）")
    print("类型按 Notion 官方属性：title、rich_text、number、url、select、date。")
    print("选择的选项：待定、发A、发B、跳过、以后别出这类、写长文。")
    print("状态的选项：待选、已记录。")
    print("Notion-Version：2026-03-11。父级用 data_source_id，先从数据库读出 data source。")
    for name, kind, note in SCHEMA:
        print(f"{name}\t{kind}\t{note}")


def default_transport(method: str, path: str, body: dict | None, token: str) -> dict:
    payload = None if body is None else json.dumps(body).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {token}",
        "Notion-Version": NOTION_VERSION,
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    response = net.http_exchange(
        API_ROOT + path,
        method=method,
        headers=headers,
        body=payload,
        timeout=30,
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
        raise HubError(notion_error_message(status, detail))
    if not response.get("body"):
        return {}
    return json.loads(response["body"])


class NotionClient:
    def __init__(self, token: str, database_id: str, transport=None):
        self.token = token
        self.database_id = database_id
        self.transport = transport or default_transport
        self._data_source_id = ""

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        return self.transport(method, path, body, self.token)

    def property_names(self) -> set[str] | None:
        try:
            data = self._call("GET", f"/v1/data_sources/{self.data_source_id()}")
        except HubError:
            return None
        props = data.get("properties")
        if not isinstance(props, dict):
            return None
        return set(props)

    def data_source_id(self) -> str:
        if self._data_source_id:
            return self._data_source_id
        data = self._call("GET", f"/v1/databases/{self.database_id}")
        sources = data.get("data_sources") or []
        if not sources or not sources[0].get("id"):
            raise HubError("这个 Notion 数据库没有 data source，无法按 2026-03-11 写入")
        self._data_source_id = sources[0]["id"]
        return self._data_source_id

    def query(self, body: dict) -> list[dict]:
        source_id = self.data_source_id()
        rows: list[dict] = []
        cursor = None
        for _ in range(5):
            payload = dict(body)
            if cursor:
                payload["start_cursor"] = cursor
            page = self._call("POST", f"/v1/data_sources/{source_id}/query", payload)
            rows.extend(page.get("results") or [])
            if not page.get("has_more"):
                break
            cursor = page.get("next_cursor")
            if not cursor:
                break
        return rows

    def create_page(self, properties: dict) -> dict:
        return self._call(
            "POST",
            "/v1/pages",
            {
                "parent": {"type": "data_source_id", "data_source_id": self.data_source_id()},
                "properties": properties,
            },
        )

    def update_page(self, page_id: str, properties: dict) -> dict:
        return self._call("PATCH", f"/v1/pages/{page_id}", {"properties": properties})


def client_from_env() -> NotionClient | None:
    token = os.environ.get("NOTION_TOKEN", "").strip()
    database_id = os.environ.get("NOTION_DATABASE_ID", "").strip()
    if not token or not database_id:
        return None
    return NotionClient(token, database_id)


def push_take_select(app: App, client: NotionClient | None = None) -> dict:
    client = client or client_from_env()
    if client is None:
        return {"configured": False, "created": 0, "existing": 0}
    card = _today_card(app)
    if card is None:
        return {"configured": True, "created": 0, "existing": 0}
    existing = _index_rows(client.query({"filter": {"property": "日期", "date": {"equals": app.today()}}}))
    ensure_choice_option(client, "写长文")
    created = 0
    kept = 0
    updated = 0
    names = client.property_names()
    for item in (card.get("body") or {}).get("items") or []:
        key = (card["id"], int(item["index"]))
        if key in existing:
            row = existing[key]
            if _select_name(row, "状态") in {"", "待选"} and _select_name(row, "选择") in {"", "待定"}:
                props = _properties(app, card, item, names)
                props.pop("选择", None)
                props.pop("状态", None)
                client.update_page(row["id"], props)
                updated += 1
            else:
                kept += 1
            continue
        client.create_page(_properties(app, card, item, names))
        created += 1
    return {
        "configured": True,
        "created": created,
        "existing": kept + updated,
        "updated": updated,
        "card_id": card["id"],
    }


def pull_choices(app: App, client: NotionClient | None = None) -> dict:
    client = client or client_from_env()
    if client is None:
        return {"configured": False, "applied": []}
    rows = client.query(
        {
            "filter": {
                "and": [
                    {"property": "状态", "select": {"equals": "待选"}},
                    {"property": "选择", "select": {"does_not_equal": "待定"}},
                ]
            }
        }
    )
    applied = []
    for row in rows:
        choice = _select_name(row, "选择")
        kind = CHOICE_TO_KIND.get(choice)
        if not kind:
            continue
        card_id = _rich(row, "卡片ID")
        index = _number(row, "序号")
        if not card_id or index is None:
            continue
        if kind == "longform":
            source = (_prop(row, "来源") or {}).get("url") or ""
            if not source:
                continue
            from media_hub.longform import start_longform

            started = start_longform(app, source)
            client.update_page(row["id"], {"状态": {"select": {"name": "已记录"}}})
            applied.append({"card_id": card_id, "option": "longform", "longform_id": started["id"]})
            continue
        option = _option_for(kind, int(index))
        decide(app, card_id, option, note="来自 Notion")
        client.update_page(row["id"], {"状态": {"select": {"name": "已记录"}}})
        applied.append({"card_id": card_id, "option": option})
    _close_cards_when_complete(app, {item["card_id"] for item in applied})
    return {"configured": True, "applied": applied}


def _close_cards_when_complete(app: App, card_ids: set[str]) -> None:
    """每一行都选完就关掉本地卡片，不用再跑 finish。"""
    if not card_ids:
        return
    from media_hub.db import get_card, update_card

    with session(app) as conn:
        for card_id in card_ids:
            card = get_card(conn, card_id)
            if not card or card["type"] != "take_select" or card["status"] == "decided":
                continue
            items = (card.get("body") or {}).get("items") or []
            if items and all(item.get("choice") for item in items):
                update_card(
                    conn,
                    card_id,
                    status="decided",
                    decision=card.get("decision") or "notion",
                    decided_at=app.now(),
                )


def _option_for(kind: str, index: int) -> str:
    if kind == "postA":
        return f"{index}A"
    if kind == "postB":
        return f"{index}B"
    if kind == "skip":
        return f"skip{index}"
    return f"never{index}"


def _today_card(app: App) -> dict | None:
    today = app.today()
    with session(app) as conn:
        cards = list_cards(conn, status="open", type_="take_select")
    for card in cards:
        if (card.get("body") or {}).get("day") == today:
            return card
    return None


def _properties(app: App, card: dict, item: dict, names: set[str] | None = None) -> dict:
    versions = {str(version.get("id")): version.get("text") or "" for version in item.get("versions") or []}
    text_a = versions.get("A") or (item.get("versions") or [{}])[0].get("text", "")
    text_b = versions.get("B") or ""
    props = {
        "标题": {"title": [{"type": "text", "text": {"content": _clip(item.get("title") or card.get("title") or "未命名")}}]},
        "卡片ID": _rich_prop(card["id"]),
        "序号": {"number": int(item["index"])},
        "版本A": _rich_prop(text_a),
        "版本B": _rich_prop(text_b),
        "封面提示词": _rich_prop("\n".join(item.get("cover_prompts") or [])),
        "风险": _rich_prop(item.get("risk") or ""),
        "选择": {"select": {"name": "待定"}},
        "状态": {"select": {"name": "待选"}},
        "日期": {"date": {"start": (card.get("body") or {}).get("day") or app.today()}},
    }
    if item.get("url"):
        props["来源"] = {"url": item["url"]}
    if text_a:
        props["发A链接"] = {"url": intent_url(text_a)}
    if text_b:
        props["发B链接"] = {"url": intent_url(text_b)}
    facts = [str(fact) for fact in (item.get("key_facts") or []) if fact]
    if facts and names is not None and "原文要点" in names:
        props["原文要点"] = _rich_prop("\n".join(facts))
    return props


def ensure_choice_option(client: NotionClient, name: str) -> bool:
    """读得到「选择」的现有选项时，补上新选项。读不到就留给人在 Notion 里加。"""
    try:
        data = client._call("GET", f"/v1/data_sources/{client.data_source_id()}")
    except HubError:
        return False
    prop = ((data.get("properties") or {}).get("选择") or {}).get("select") or {}
    options = prop.get("options")
    if not isinstance(options, list):
        return False
    if any((item or {}).get("name") == name for item in options):
        return False
    merged = [{"name": item.get("name")} for item in options if item.get("name")]
    merged.append({"name": name})
    client._call(
        "PATCH",
        f"/v1/data_sources/{client.data_source_id()}",
        {"properties": {"选择": {"select": {"options": merged}}}},
    )
    return True


def _rich_prop(text: str) -> dict:
    return {"rich_text": [{"type": "text", "text": {"content": _clip(text)}}]}


def _clip(text: str, limit: int = 1800) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _index_rows(rows: list[dict]) -> dict[tuple[str, int], dict]:
    found = {}
    for row in rows:
        card_id = _rich(row, "卡片ID")
        index = _number(row, "序号")
        if card_id and index is not None:
            found[(card_id, int(index))] = row
    return found


def _prop(row: dict, name: str) -> dict:
    return ((row.get("properties") or {}).get(name)) or {}


def _rich(row: dict, name: str) -> str:
    chunks = []
    for part in _prop(row, name).get("rich_text") or []:
        chunks.append(part.get("plain_text") or (part.get("text") or {}).get("content") or "")
    return "".join(chunks)


def _select_name(row: dict, name: str) -> str:
    selected = _prop(row, name).get("select") or {}
    return selected.get("name") or ""


def _number(row: dict, name: str):
    return _prop(row, name).get("number")
