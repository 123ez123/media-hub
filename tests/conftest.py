"""测试夹具。所有网络和模型调用默认直接失败。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from media_hub.cli import main


@pytest.fixture(autouse=True)
def _block_network(monkeypatch):
    monkeypatch.delenv("FEISHU_BOT_WEBHOOK", raising=False)
    monkeypatch.delenv("WRITER_API_KEY", raising=False)
    monkeypatch.delenv("REVIEWER_API_KEY", raising=False)
    monkeypatch.delenv("NOTION_TOKEN", raising=False)
    monkeypatch.delenv("NOTION_DATABASE_ID", raising=False)
    monkeypatch.delenv("NOTION_LONGFORM_DATABASE_ID", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("RUNNINGHUB_API_KEY", raising=False)

    def boom(*args, **kwargs):
        target = args[0] if args else kwargs
        raise AssertionError(f"测试不应访问网络或真实模型：{target}")

    monkeypatch.setattr("media_hub.net.http_get", boom)
    monkeypatch.setattr("media_hub.net.http_post_json", boom)
    monkeypatch.setattr("media_hub.net.http_exchange", boom)
    monkeypatch.setattr("media_hub.llm.chat_complete", boom)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    assert main(["--home", str(tmp_path), "init"]) == 0
    path = tmp_path / "config" / "settings.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["offline"] = True
    data["writer"] = {"provider": "external"}
    data["reviewer"] = {"provider": "external"}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return tmp_path
