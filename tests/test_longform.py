"""深度长文。离线资料、假 Notion、不打付费接口。"""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

from media_hub.articles import article_hash
from media_hub.context import App
from media_hub.db import insert_event, session
from media_hub.events import build_external_event, build_internal_event
from media_hub.image.runninghub import RunningHubProvider
from media_hub.longform import review_longform, suggest_longforms
from media_hub.notion_sync import NotionClient, ensure_choice_option, pull_choices
from media_hub.research import collect_pack

from tests.support import events, posts, rows, run, tasks

SOURCE = "https://example.com/pipeline-note"
GITHUB = "https://github.com/studio/pipeline"
BLOG = "https://example.com/official-blog"
ARTICLE = (
    "这套绑定流程比上一版多花了 12 小时，灯光队列也跟着动。 "
    f"说明见 {BLOG} 和 {GITHUB} 。"
    " 汇总页不要抓 https://aihot.news/story/abc 。"
)


def _config(home: Path, **changes) -> None:
    path = home / "config" / "settings.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(data.get(key), dict):
            data[key].update(value)
        else:
            data[key] = value
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _article(home: Path, url: str, text: str) -> None:
    folder = home / "fixtures" / "articles"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{article_hash(url)}.txt").write_text(text, encoding="utf-8")


def _scored(home: Path, title: str, url: str, score: float) -> None:
    app = App(home)
    ext = build_external_event(
        app,
        {"source": "manual", "type": "link", "title": title, "url": url, "summary": "", "payload": {}},
    )
    with session(app) as conn:
        insert_event(conn, ext)
        scored = build_internal_event(
            app,
            ext,
            type_="scored_topic",
            payload={"score": score, "bundle_id": ext["id"]},
        )
        insert_event(conn, scored)


class _LongformNotion:
    def __init__(self):
        self.pages = []
        self.uploads = []
        self.deleted = []
        self.children = {}

    def transport(self, method, path, body, token):
        assert token == "secret-test"
        blob = json.dumps(body or {}, ensure_ascii=False)
        assert "secret-test" not in blob
        if method == "GET" and path.startswith("/v1/databases/"):
            return {"data_sources": [{"id": "ds-lf"}]}
        if method == "GET" and "/data_sources/" in path:
            return {"properties": {}}
        if method == "GET" and path.endswith("/children"):
            page_id = path.split("/")[3]
            return {"results": [{"id": item["id"]} for item in self.children.get(page_id, []) if item.get("id")]}
        if method == "POST" and path == "/v1/file_uploads":
            upload_id = f"upl-{len(self.uploads) + 1}"
            self.uploads.append({"create": upload_id, "filename": (body or {}).get("filename")})
            return {"id": upload_id}
        if method == "POST" and path.endswith("/send"):
            assert (body or {}).get("_multipart")
            assert (body or {}).get("content_base64")
            self.uploads.append({"send": path, "size": len(body["content_base64"])})
            return {"id": path.split("/")[-2]}
        if path.endswith("/query"):
            return {"results": self.pages, "has_more": False}
        if method == "POST" and path == "/v1/pages":
            page_id = f"pg-{len(self.pages) + 1}"
            page = {"id": page_id, "properties": body["properties"], "children": body.get("children")}
            self.pages.append(page)
            self.children[page_id] = self._with_ids(page_id, body.get("children") or [])
            return {"id": page_id}
        if method == "PATCH" and path.startswith("/v1/pages/"):
            return {"id": path.rsplit("/", 1)[-1]}
        if method == "DELETE" and "/blocks/" in path:
            self.deleted.append(path)
            return {}
        if method == "PATCH" and path.endswith("/children"):
            page_id = path.split("/")[3]
            self.children[page_id] = self._with_ids(page_id, body.get("children") or [])
            return {}
        raise AssertionError((method, path))

    def _with_ids(self, page_id, children):
        stored = []
        for index, block in enumerate(children):
            item = dict(block)
            item["id"] = f"{page_id}-b{index}"
            stored.append(item)
        return stored


def _walk(blocks):
    for block in blocks or []:
        yield block
        for value in block.values():
            if isinstance(value, dict) and isinstance(value.get("children"), list):
                yield from _walk(value["children"])


def test_research_pack_follows_original_links_and_skips_search(home: Path):
    _article(home, SOURCE, ARTICLE)
    _article(home, GITHUB, "仓库说明这份流程耗了 12 小时。")
    app = App(home)
    pack = collect_pack(app, url=SOURCE, title="绑定流程", summary="")
    assert pack["main"]["status"] == "ok"
    assert "12" in pack["main"]["text"]
    urls = [item["url"] for item in pack["related"]]
    assert urls[0] == GITHUB
    assert BLOG in urls
    assert all("aihot.news" not in url for url in urls)
    assert 2 <= len(urls) <= 4
    assert pack["related"][0]["status"] == "ok"
    assert all(item["source_url"] for item in pack["claims"])
    assert any(item["source_url"] == SOURCE and "12" in item["claim"] for item in pack["claims"])
    _config(home, longform={"search_provider": "fixture", "search_fixtures": {"绑定流程": ["https://example.com/search-hit"]}})
    extra = collect_pack(App(home), url=SOURCE, title="绑定流程", summary="")
    assert "https://example.com/search-hit" in [item["url"] for item in extra["related"]]


def test_suggest_caps_at_two_and_skips_politics(home: Path):
    _scored(home, "选举新闻", "https://example.com/election", 0.99)
    _scored(home, "绑定流程", "https://example.com/a", 0.97)
    _scored(home, "灯光队列", "https://example.com/b", 0.93)
    _scored(home, "渲染农场", "https://example.com/c", 0.9)
    _scored(home, "低分杂讯", "https://example.com/d", 0.4)
    found = suggest_longforms(App(home))
    assert [item["title"] for item in found] == ["绑定流程", "灯光队列"]
    code, out, err = run(home, "longform", "--suggest")
    assert code == 0, err
    assert "绑定流程" in out and "灯光队列" in out
    assert "选举" not in out and "渲染农场" not in out
    code, out, err = run(home, "weekly")
    assert code == 0, err
    report = next((home / "hub" / "reports").glob("weekly-*.md")).read_text(encoding="utf-8")
    assert "长文候选" in report and "绑定流程" in report
    code, _out, err = run(home, "longform", "https://example.com/选举")
    assert code == 2
    assert "wont_do" in err


def test_mock_longform_review_images_and_notion(home: Path, monkeypatch):
    _config(home, writer={"provider": "mock"}, reviewer={"provider": "deepseek"})
    _article(home, SOURCE, ARTICLE)
    _article(home, GITHUB, "仓库说明这份流程耗了 12 小时。")
    fake = _LongformNotion()
    client = NotionClient("secret-test", "db-lf", transport=fake.transport)
    monkeypatch.setattr("media_hub.longform_notion.client_from_env", lambda: client)
    code, out, err = run(home, "longform", SOURCE)
    assert code == 0, err
    assert "待审大纲" in out
    assert "secret-test" not in out
    lf_id = out.split()[1]
    code, out, err = run(home, "longform", SOURCE)
    assert code == 0, err
    assert lf_id in out
    assert len(rows(home, "SELECT id FROM longforms")) == 1
    fake.pages[0]["properties"]["状态"] = {"select": {"name": "大纲通过"}}
    from media_hub.longform_notion import pull_longform

    pulled = pull_longform(App(home), client=client)
    assert pulled["applied"][0]["status"] == "大纲通过"
    stored = rows(home, "SELECT * FROM longforms")[0]
    master = stored["master"]
    assert 2000 <= len(master) <= 4000
    for phrase in ("首先", "其次", "值得注意的是"):
        assert phrase not in master
    assert "12" in master
    review = json.loads(stored["review_json"])
    assert review["ok"] is True
    assert review["model_called"] is False
    assert any("没有调用接口" in item["message"] for item in review["issues"])
    assert stored["status"] == "待发"
    folder = home / "hub" / "longform" / lf_id
    assert (folder / "wechat.md").exists()
    html = (folder / "wechat.html").read_text(encoding="utf-8")
    assert "<h2>" in html
    assert (folder / "x_article.md").exists()
    assert (folder / "zhihu.md").read_text(encoding="utf-8").startswith("先说结论")
    xhs = list((folder / "images" / "xhs").glob("*.png"))
    assert 6 <= len(xhs) <= 9
    with Image.open(xhs[0]) as image:
        assert image.size == (1080, 1440)
    assert (folder / "images" / "flow.png").exists()
    assert (folder / "images" / "chart.png").exists()
    prompt = (folder / "images" / "cover-prompt.txt").read_text(encoding="utf-8")
    assert "日式" in prompt and "中文" in prompt
    assert not (folder / "images" / "cover.png").exists()
    rendered = json.loads(stored["platforms_json"])
    assert rendered["x_article"]["aspect"] == "16:9"
    assert len(rendered["xiaohongshu"]["caption"]) <= 300
    assert len(fake.pages) == 1
    images = [block for block in _walk(fake.children[fake.pages[0]["id"]]) if block.get("type") == "image"]
    assert images
    assert images[0]["image"]["file_upload"]["id"].startswith("upl-")
    assert any(item.get("send") for item in fake.uploads)
    from media_hub.longform_notion import push_longform

    again = push_longform(App(home), lf_id, client=client)
    assert again["created"] is False
    assert len(fake.pages) == 1
    assert fake.deleted
    fake.pages[0]["properties"]["状态"] = {"select": {"name": "已发"}}
    marked = pull_longform(App(home), client=client)
    assert marked["applied"][0]["status"] == "已发"
    assert rows(home, "SELECT status FROM longforms")[0]["status"] == "已发"
    assert posts(home) == []


def test_external_worker_outline_then_master(home: Path):
    _article(home, SOURCE, ARTICLE)
    code, out, err = run(home, "longform", SOURCE)
    assert code == 0, err
    assert "写作中" in out
    pending = list((home / "jobs" / "pending").glob("*.json"))
    assert len(pending) == 1
    job = json.loads(pending[0].read_text(encoding="utf-8"))
    assert job["skill"] == "longform_outline"
    lf_id = job["input"]["longform_id"]
    done = home / "jobs" / "done" / f"{job['job_id']}.json"
    done.parent.mkdir(parents=True, exist_ok=True)
    done.write_text(
        json.dumps({"output": {"outline": "# 绑定\n\n先看原文里的 12 小时。"}}, ensure_ascii=False),
        encoding="utf-8",
    )
    code, out, err = run(home, "complete-job", job["job_id"])
    assert code == 0, err
    assert rows(home, "SELECT status FROM longforms")[0]["status"] == "待审大纲"
    code, out, err = run(home, "longform", "--approve", "大纲通过", lf_id)
    assert code == 0, err
    assert "写作中" in out
    pending = list((home / "jobs" / "pending").glob("*.json"))
    assert len(pending) == 1
    master_job = json.loads(pending[0].read_text(encoding="utf-8"))
    assert master_job["skill"] == "longform_master"
    filler = "以我们片子的排期，绑定、灯光、渲染队列哪一环先动，得对着原文看。"
    parts = ["卧槽，这事值得拆开讲。原文写了 12 小时，我做三维动画长片，先看流程和成本。"]
    while sum(len(part) for part in parts) < 2200:
        parts.append(filler)
    master = "\n\n".join(parts)[:4000]
    done = home / "jobs" / "done" / f"{master_job['job_id']}.json"
    done.write_text(json.dumps({"output": {"master": master}}, ensure_ascii=False), encoding="utf-8")
    code, out, err = run(home, "complete-job", master_job["job_id"])
    assert code == 0, err
    stored = rows(home, "SELECT status, review_json FROM longforms")[0]
    assert stored["status"] == "待发"
    assert json.loads(stored["review_json"])["ok"] is True


def test_unsourced_number_blocks_review(home: Path):
    pack = {"main": {"url": SOURCE, "status": "ok", "text": "只写了 12 小时。", "key_facts": []}, "related": [], "claims": []}
    rendered = {
        "wechat": {"markdown": "字" * 2100},
        "xiaohongshu": {"caption": "先看原文", "slides": ["要点"] * 6},
    }
    bad = review_longform(App(home), "字" * 2100 + "这里写了 99。", rendered, pack)
    assert bad["ok"] is False
    assert any("99" in item["message"] for item in bad["issues"])
    banned = review_longform(App(home), "首先" + "字" * 2100, rendered, pack)
    assert any("首先" in item["message"] for item in banned["issues"])


def test_rewrite_returns_to_outline(home: Path):
    _config(home, writer={"provider": "mock"})
    _article(home, SOURCE, ARTICLE)
    code, out, err = run(home, "longform", SOURCE)
    assert code == 0, err
    lf_id = out.split()[1]
    code, out, err = run(home, "longform", "--approve", "重写", lf_id)
    assert code == 0, err
    assert "待审大纲" in out
    assert (home / "hub" / "longform" / lf_id / "outline.md").exists()


def test_runninghub_refuses_without_transport(home: Path, monkeypatch, tmp_path: Path):
    _config(home, writer={"provider": "mock"}, longform={"image_provider": "runninghub"})
    _article(home, SOURCE, ARTICLE)
    monkeypatch.setenv("RUNNINGHUB_API_KEY", "rh-test-key")
    code, out, err = run(home, "longform", SOURCE)
    assert code == 0, err
    lf_id = out.split()[1]
    code, out, err = run(home, "longform", "--approve", "大纲通过", lf_id)
    assert code == 0, err
    assert "rh-test-key" not in out and "rh-test-key" not in err
    note = (home / "hub" / "longform" / lf_id / "images" / "cover-error.txt").read_text(encoding="utf-8")
    assert "拒绝外呼" in note
    dest = tmp_path / "cover.png"
    seen = {}

    def transport(payload, target, key):
        seen["prompt"] = payload["prompt"]
        seen["key"] = key
        target.write_bytes(b"png")
        return target

    RunningHubProvider().generate("日式 3D 标题", dest, transport=transport)
    assert seen["key"] == "rh-test-key"
    assert "日式" in seen["prompt"]
    assert dest.exists()
    try:
        RunningHubProvider().generate("日式 3D 标题", dest)
        raised = False
    except Exception as exc:
        raised = True
        assert "拒绝外呼" in str(exc)
    assert raised


def test_deepseek_outline_does_not_leak_key(home: Path, monkeypatch):
    seen = {}

    def fake_chat(**kwargs):
        seen["base"] = kwargs["base_url"]
        seen["key"] = kwargs["api_key"]
        return {"content": json.dumps({"outline": "# 大纲\n\n先看绑定，不写新的数字。"}, ensure_ascii=False)}

    monkeypatch.setattr("media_hub.llm.chat_complete", fake_chat)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-not-printed")
    _config(home, writer={"provider": "deepseek"})
    _article(home, SOURCE, ARTICLE)
    code, out, err = run(home, "longform", SOURCE)
    assert code == 0, err
    assert "待审大纲" in out
    assert seen["base"] == "https://api.deepseek.com"
    assert seen["key"] == "sk-test-not-printed"
    assert "sk-test-not-printed" not in out and "sk-test-not-printed" not in err
    folder = next((home / "hub" / "longform").iterdir())
    blob = "\n".join(
        path.read_text(encoding="utf-8")
        for path in folder.rglob("*")
        if path.is_file() and path.suffix in {".md", ".json", ".txt", ".html"}
    )
    assert "sk-test-not-printed" not in blob


def test_notion_schema_and_choice_option(home: Path):
    code, out, err = run(home, "notion-schema", "--longform")
    assert code == 0, err
    assert "长文ID" in out and "待审大纲" in out and "NOTION_LONGFORM_DATABASE_ID" in out
    assert "标题" in out and "multi_select" in out
    calls = []

    def transport(method, path, body, token):
        calls.append((method, path, body))
        if method == "GET" and path.startswith("/v1/databases/"):
            return {"data_sources": [{"id": "ds-1"}]}
        if method == "GET" and "/data_sources/" in path:
            return {"properties": {"选择": {"select": {"options": [{"name": "待定"}, {"name": "发A"}]}}}}
        if method == "PATCH":
            return {"ok": True}
        raise AssertionError((method, path))

    client = NotionClient("secret-test", "db-1", transport=transport)
    assert ensure_choice_option(client, "写长文") is True
    patched = [body for method, _path, body in calls if method == "PATCH"][0]
    names = [item["name"] for item in patched["properties"]["选择"]["select"]["options"]]
    assert names[-1] == "写长文"
    assert "secret-test" not in json.dumps(patched, ensure_ascii=False)


def test_pull_xie_changwen_starts_longform(home: Path, monkeypatch):
    _article(home, SOURCE, ARTICLE)
    fake = _ChoiceNotion()
    monkeypatch.setattr("media_hub.notion_sync.default_transport", fake.transport)
    monkeypatch.setenv("NOTION_TOKEN", "secret-test")
    monkeypatch.setenv("NOTION_DATABASE_ID", "db-1")
    fake.pages.append(
        {
            "id": "pg-choice",
            "properties": {
                "状态": {"select": {"name": "待选"}},
                "选择": {"select": {"name": "写长文"}},
                "卡片ID": {"rich_text": [{"text": {"content": "card_demo"}}]},
                "序号": {"number": 1},
                "来源": {"url": SOURCE},
            },
        }
    )
    applied = pull_choices(App(home))
    assert applied["applied"][0]["option"] == "longform"
    assert rows(home, "SELECT status FROM longforms")[0]["status"] == "写作中"
    assert any(task["skill"] == "longform_outline" for task in tasks(home))
    again = pull_choices(App(home))
    assert again["applied"] == []
    assert len(rows(home, "SELECT id FROM longforms")) == 1


class _ChoiceNotion:
    def __init__(self):
        self.pages = []
        self.updates = []

    def transport(self, method, path, body, token):
        assert token == "secret-test"
        if method == "GET" and path.startswith("/v1/databases/"):
            return {"data_sources": [{"id": "ds-1"}]}
        if method == "GET" and "/data_sources/" in path:
            return {"properties": {"标题": {"type": "title"}}}
        if path.endswith("/query"):
            rows = [
                page
                for page in self.pages
                if page["properties"]["状态"]["select"]["name"] == "待选"
                and page["properties"]["选择"]["select"]["name"] != "待定"
            ]
            return {"results": rows, "has_more": False}
        if method == "PATCH":
            self.updates.append(body)
            page_id = path.rsplit("/", 1)[-1]
            for page in self.pages:
                if page["id"] == page_id and (body or {}).get("properties", {}).get("状态"):
                    page["properties"]["状态"] = body["properties"]["状态"]
            return {"id": page_id}
        raise AssertionError((method, path))


def test_redraft_next_round_and_cover(home: Path):
    app = App(home)
    ext = build_external_event(
        app,
        {
            "source": "manual",
            "type": "link",
            "title": "绑定流程",
            "url": SOURCE,
            "summary": "先看排期",
            "payload": {},
        },
    )
    with session(app) as conn:
        insert_event(conn, ext)
        draft = build_internal_event(
            app,
            ext,
            type_="draft",
            payload={
                "round": 1,
                "score": 0.8,
                "versions": [{"id": "A", "text": "甲，你们呢？"}],
                "bundle_id": ext["id"],
            },
        )
        insert_event(conn, draft)
    from media_hub.cards import create_card

    card = create_card(
        app,
        type_="take_select",
        title="今日待发",
        body={
            "day": app.today(),
            "items": [
                {
                    "index": 1,
                    "title": "绑定流程",
                    "bundle_id": ext["bundle_id"],
                    "versions": [{"id": "A", "text": "甲，你们呢？"}],
                    "choice": None,
                }
            ],
        },
        options=[{"id": "1A", "label": "发第1条·版本A"}],
    )
    code, out, err = run(home, "redraft", card["id"])
    assert code == 0, err
    assert "新开写稿 1" in out
    cover = home / "hub" / "covers" / f"{card['id']}-1-redraft.png"
    assert cover.exists()
    with Image.open(cover) as image:
        assert image.size == (1920, 1080)
    revisions = [event for event in events(home) if event["type"] == "revision_needed"]
    assert len(revisions) == 1
    assert any(task["skill"] == "x_post_writer" and task["round"] == 2 for task in tasks(home))
    code, out, err = run(home, "redraft", card["id"])
    assert code == 0, err
    assert "新开写稿 0" in out
    assert len([event for event in events(home) if event["type"] == "revision_needed"]) == 1
