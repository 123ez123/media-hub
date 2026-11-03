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
    titles = []
    for block in _walk(fake.children[fake.pages[0]["id"]]):
        for key in ("heading_1", "heading_2", "heading_3"):
            rich = ((block.get(key) or {}).get("rich_text")) or []
            if rich:
                titles.append(rich[0]["text"]["content"])
        if block.get("type") == "paragraph":
            content = block["paragraph"]["rich_text"][0]["text"]["content"]
            assert not content.startswith("# ")
            assert not content.startswith("## ")
    assert "母稿" in titles and "大纲" in titles
    assert len([item for item in fake.uploads if item.get("filename") == "flow.png"]) == 1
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
    assert rows(home, "SELECT status FROM longforms")[0]["status"] == "写作中"
    pending = list((home / "jobs" / "pending").glob("*.json"))
    assert {json.loads(path.read_text(encoding="utf-8"))["skill"] for path in pending} == {
        "x_article",
        "wechat",
        "zhihu",
        "xiaohongshu",
    }
    slides = ["绑定先动", "灯光队列会跟着变", "成本落在排期上", "先核对原文", "别先改发言稿", "渲染按队列走"]
    for path in pending:
        job = json.loads(path.read_text(encoding="utf-8"))
        assert "skill_markdown" in job
        if job["skill"] == "xiaohongshu":
            output = {"slides": slides, "caption": "先看排期，再决定动哪一环。", "hashtags": "#AI3D"}
        elif job["skill"] == "wechat":
            output = {"markdown": "# 排期\n\n" + master}
        elif job["skill"] == "zhihu":
            output = {"markdown": "先说结论：原文写了 12 小时。\n\n原文 https://example.com/pipeline-note\n"}
        else:
            output = {"markdown": "原文写了 12 小时。先看流程。\n\n原文 https://example.com/pipeline-note\n", "aspect": "16:9"}
        done = home / "jobs" / "done" / f"{job['job_id']}.json"
        done.write_text(json.dumps({"output": output}, ensure_ascii=False), encoding="utf-8")
        code, out, err = run(home, "complete-job", job["job_id"])
        assert code == 0, err
    stored = rows(home, "SELECT status, review_json, platforms_json FROM longforms")[0]
    assert stored["status"] == "待发"
    assert json.loads(stored["review_json"])["ok"] is True
    assert json.loads(stored["platforms_json"])["xiaohongshu"]["slides"] == slides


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


def test_numbers_units_urls_and_whole_tokens():
    from media_hub.numbers import number_issues
    from media_hub.research import source_blob

    assert number_issues("估值到了 170 亿。", "公司给出 17B 的估值。") == []
    assert number_issues("报价是 $17.5B。", "term sheet 写了 17.5B。") == []
    assert number_issues("这是 twelvefold。", "大约 12 倍。") == []
    assert number_issues("这里只写 17。", "原文是 17.5。") == ["17"]
    assert number_issues("链接在 https://example.com/a17 就好。", "正文没有数字") == []
    pack = {"summary": "预算是 9。", "main": {"text": "正文不写数字。", "status": "ok", "key_facts": []}, "related": []}
    assert number_issues("预算是 9。", source_blob(pack)) == []
    assert number_issues("预算是 8。", source_blob(pack)) == ["8"]


def test_page_title_and_cover_angle(home: Path):
    from media_hub.articles import article_hash
    from media_hub.longform import article_angle, render_images

    url = "https://example.com/titled-piece"
    folder = home / "fixtures" / "articles"
    folder.mkdir(parents=True, exist_ok=True)
    payload = {"title": "绑定要加一天", "text": "排期多了 12 小时。灯光也要改。", "status": "ok"}
    (folder / f"{article_hash(url)}.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    code, out, err = run(home, "longform", url)
    assert code == 0, err
    stored = rows(home, "SELECT title FROM longforms")[0]
    assert stored["title"] == "绑定要加一天"
    assert url not in stored["title"]
    master = "# 排期才是成本\n\n正文不引用资料标题。"
    render_images(
        App(home),
        "lf_angle",
        {"title": "资料原标题不能上封面", "figures": []},
        {"xiaohongshu": {"slides": ["绑定先动"]}},
        master,
    )
    prompt = (home / "hub" / "longform" / "lf_angle" / "images" / "cover-prompt.txt").read_text(encoding="utf-8")
    assert article_angle(master) == "排期才是成本"
    assert "排期才是成本" in prompt
    assert "资料原标题" not in prompt
    assert not (home / "hub" / "longform" / "lf_angle" / "images" / "chart.png").exists()


def test_labeled_figures_and_pixel_wrap(home: Path):
    from media_hub.explain_images import series_from_figures, wrap_by_width, _font
    from media_hub.longform import _mock_wechat, _chinese_paragraphs
    from media_hub.research import collect_pack

    _article(home, SOURCE, ARTICLE)
    _article(home, GITHUB, "仓库说明这份流程耗了 12 小时。")
    pack = collect_pack(App(home), url=SOURCE, title="绑定流程", summary="预算是 9。")
    assert pack["figures"] == []
    english = collect_pack(
        App(home),
        url="https://example.com/english-note",
        title="Revenue grew after the long announcement",
        summary="Revenue grew 12 percent after the announcement of the new pipeline today.",
    )
    assert english["figures"] == []
    explicit = [{"label": "耗时", "value": 12, "unit": "小时", "source": SOURCE}]
    assert series_from_figures([]) == []
    assert series_from_figures(explicit)[0][0].endswith("（小时）")
    from media_hub.explain_images import table_rows

    assert table_rows(explicit)[0][2] == SOURCE
    sentence = "绑定先加一天，灯光队列跟着动，这句必须整句留下。"
    text = _mock_wechat("排期", _chinese_paragraphs("# 排期\n\n" + sentence + "\n\n另一句也要完整留下。"))
    assert sentence in text
    assert "先看结论" not in text
    font = _font(72)
    wide = wrap_by_width("绑定流程先看排期灯光队列跟着动", font, 4000)
    assert wide == ["绑定流程先看排期灯光队列跟着动"]
    from media_hub.longform_notion import markdown_to_blocks

    blocks = markdown_to_blocks("## 小标题\n\n- 要点 **成本**\n\n> 原话\n\n见 [原文](https://example.com/a)\n")
    assert [block["type"] for block in blocks] == ["heading_2", "bulleted_list_item", "quote", "paragraph"]
    linked = blocks[-1]["paragraph"]["rich_text"][-1]["text"]
    assert linked["content"] == "原文"
    assert linked["link"]["url"] == "https://example.com/a"
    assert blocks[1]["bulleted_list_item"]["rich_text"][1]["annotations"]["bold"] is True


def test_notion_404_and_user_blocks(home: Path, monkeypatch):
    def exchange(url, *, method="GET", headers=None, body=None, timeout=20):
        return {"status": 404, "headers": {}, "body": json.dumps({"message": "Could not find database secret-test"})}

    monkeypatch.setattr("media_hub.net.http_exchange", exchange)
    monkeypatch.setenv("NOTION_TOKEN", "secret-test")
    monkeypatch.setenv("NOTION_LONGFORM_DATABASE_ID", "db-lf")
    code, out, err = run(home, "longform", "https://example.com/not-shared")
    assert code == 2
    assert "数据库未共享给集成" in err
    assert "Connections" in err
    assert "secret-test" not in err
    assert "secret-test" not in out


def test_republish_keeps_user_blocks(home: Path, monkeypatch):
    from media_hub.longform_notion import push_longform
    from media_hub.notion_sync import NotionClient

    _config(home, writer={"provider": "mock"})
    _article(home, SOURCE, ARTICLE)
    fake = _LongformNotion()
    client = NotionClient("secret-test", "db-lf", transport=fake.transport)
    monkeypatch.setattr("media_hub.longform_notion.client_from_env", lambda: client)
    code, out, err = run(home, "longform", SOURCE)
    assert code == 0, err
    lf_id = out.split()[1]
    page_id = fake.pages[0]["id"]
    fake.children[page_id].append({"id": "user-block", "type": "paragraph"})
    before = len(fake.deleted)
    push_longform(App(home), lf_id, client=client)
    removed = fake.deleted[before:]
    assert removed
    assert all("user-block" not in path for path in removed)
    uploads = [item for item in fake.uploads if item.get("filename") == "flow.png"]
    assert len(uploads) <= 1


def test_list_markers_dates_and_image_provenance(home: Path):
    from media_hub.numbers import number_issues

    listed = "4. 先看排期\n6. 再看灯光\n## 2. 成本\n引自 2024 年的说明，见 2024-11-03。"
    assert number_issues(listed, "") == []
    assert number_issues("这里写了 99。", "只写了 12 小时。") == ["99"]
    from media_hub.longform import render_images

    custom = home / "hub" / "longform" / "lf_keep" / "images"
    custom.mkdir(parents=True)
    (custom / "flow.png").write_bytes(b"custom-flow")
    (custom / "chart.png").write_bytes(b"custom-chart")
    (custom / "table.png").write_bytes(b"custom-table")
    (custom / "cover-prompt.txt").write_text("工人改过的封面提示\n", encoding="utf-8")
    render_images(
        App(home),
        "lf_keep",
        {"steps": ["绑定", "灯光"], "figures": [{"label": "耗时", "value": 12, "unit": "小时", "source": SOURCE}]},
        {"xiaohongshu": {"slides": ["绑定先动"]}},
        "# 排期才是成本\n\n正文",
    )
    assert (custom / "flow.png").read_bytes() == b"custom-flow"
    assert (custom / "chart.png").read_bytes() == b"custom-chart"
    assert (custom / "table.png").read_bytes() == b"custom-table"
    assert "工人改过" in (custom / "cover-prompt.txt").read_text(encoding="utf-8")
    generated = home / "hub" / "longform" / "lf_draw" / "images"
    render_images(
        App(home),
        "lf_draw",
        {"steps": ["绑定", "灯光", "渲染"], "figures": [{"label": "耗时", "value": 12, "unit": "小时", "source": SOURCE}]},
        {"xiaohongshu": {"slides": ["绑定先动"]}},
        "# 排期才是成本\n\n正文",
    )
    assert (generated / "flow.png").stat().st_size > 100
    assert (generated / "chart.png").read_bytes() != (generated / "table.png").read_bytes()
    assert "排期才是成本" in (generated / "cover-prompt.txt").read_text(encoding="utf-8")


def test_title_links_uploads_and_toggle_chunks(home: Path, monkeypatch):
    from media_hub.errors import HubError
    from media_hub.longform import _finish_master, set_longform_title
    from media_hub.longform_notion import _detach_overflow, _toggle, content_hash, markdown_to_blocks

    _article(home, SOURCE, ARTICLE)
    code, out, err = run(home, "longform", SOURCE)
    assert code == 0, err
    lf_id = out.split()[1]
    code, out, err = run(home, "longform", "--title", lf_id, "改成这个题")
    assert code == 0, err
    assert rows(home, "SELECT title FROM longforms")[0]["title"] == "改成这个题"
    _finish_master(App(home), lf_id, "# 母稿标题\n\n" + ("绑定先看排期，不要改掉手工标题。" * 80))
    assert rows(home, "SELECT title FROM longforms")[0]["title"] == "改成这个题"
    other = home / "hub" / "longform" / "lf_heading"
    code, out, err = run(home, "longform", "https://example.com/another-note")
    assert code == 0, err
    other_id = out.split()[1]
    set_longform_title(App(home), other_id, "先放着")
    lock = home / "hub" / "longform" / other_id / "title.lock"
    lock.unlink()
    _finish_master(App(home), other_id, "# 母稿标题\n\n" + ("这句没有新的数字，只是把标题换成母稿。" * 80))
    assert rows(home, "SELECT title FROM longforms WHERE id = ?", (other_id,))[0]["title"] == "母稿标题"
    blocks = markdown_to_blocks("1. 先看排期\n\n说明在 https://example.com/pipeline-note 这里。")
    assert blocks[0]["type"] == "numbered_list_item"
    linked = [part["text"] for part in blocks[1]["paragraph"]["rich_text"] if part["text"].get("link")]
    assert linked[0]["link"]["url"] == "https://example.com/pipeline-note"
    many = markdown_to_blocks("\n".join(f"{index}. 第{index}条" for index in range(1, 130)))
    toggle = _toggle("母稿", many)
    assert len(toggle["heading_2"]["children"]) <= 100
    _clean, overflow = _detach_overflow([toggle])
    assert overflow and len(overflow[0][1]) == len(many) - 100
    image = home / "hub" / "longform" / lf_id / "images" / "growth.png"
    image.parent.mkdir(parents=True, exist_ok=True)
    image.write_bytes(b"png-a")
    assert content_hash(image) != "growth.png"
    first = content_hash(image)
    image.write_bytes(b"png-c")
    assert content_hash(image) != first


def test_upload_failure_exits_nonzero(home: Path, monkeypatch):
    from media_hub.errors import HubError
    from media_hub.notion_sync import NotionClient

    class _Boom(_LongformNotion):
        def transport(self, method, path, body, token):
            if path == "/v1/file_uploads":
                raise HubError("Notion 返回 HTTP 500")
            return super().transport(method, path, body, token)

    _config(home, writer={"provider": "mock"})
    _article(home, SOURCE, ARTICLE)
    _article(home, GITHUB, "仓库说明这份流程耗了 12 小时。")
    fake = _Boom()
    client = NotionClient("secret-test", "db-lf", transport=fake.transport)
    monkeypatch.setattr("media_hub.longform_notion.client_from_env", lambda: client)
    monkeypatch.setenv("NOTION_TOKEN", "secret-test")
    monkeypatch.setenv("NOTION_LONGFORM_DATABASE_ID", "db-lf")
    code, out, err = run(home, "longform", SOURCE)
    assert code == 0, err
    lf_id = out.split()[1]
    code, out, err = run(home, "longform", "--approve", "大纲通过", lf_id)
    assert code == 2
    assert "图片上传失败" in err
    assert "secret-test" not in err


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
