"""家目录：配置、数据、技能都放在这里。"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from media_hub.errors import HubError
from media_hub.util import load_dotenv, now_iso, read_json, today_str

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_DIRS = ("config", "skills", "fixtures")
RUNTIME_DIRS = (
    "data",
    "inbox_drop",
    "jobs/pending",
    "jobs/done",
    "jobs/archive",
    "hub/outbox",
    "hub/covers",
    "hub/reports",
)


class App:
    def __init__(self, home: str | Path | None = None):
        if home:
            self.home = Path(home).resolve()
        else:
            env = os.environ.get("MEDIA_HUB_HOME")
            self.home = Path(env).resolve() if env else PROJECT_ROOT
        self.root = PROJECT_ROOT

    def settings(self) -> dict:
        path = self.home / "config" / "settings.json"
        if not path.exists():
            raise HubError("还没有配置。请先运行 python hub.py init")
        data = read_json(path)
        count = data.get("daily_post_count")
        if count not in (3, 4, 5):
            raise HubError("daily_post_count 必须是 3、4 或 5")
        return data

    def tz(self) -> str:
        return self.settings().get("timezone") or "Asia/Shanghai"

    def now(self) -> str:
        return now_iso(self.tz())

    def today(self) -> str:
        return today_str(self.tz())


def init_home(app: App) -> None:
    """准备目录、数据库和裁决快照。已有配置不会被覆盖。"""
    app.home.mkdir(parents=True, exist_ok=True)
    for name in TEMPLATE_DIRS:
        dest = app.home / name
        src = app.root / name
        if not dest.exists():
            if not src.exists():
                raise HubError(f"缺少模板目录 {src}")
            shutil.copytree(src, dest)
    for rel in RUNTIME_DIRS:
        (app.home / rel).mkdir(parents=True, exist_ok=True)
    load_dotenv(app.home / ".env")
    load_dotenv(app.root / ".env")
    from media_hub.db import init_db, session
    from media_hub.decisions import sync_decisions

    init_db(app)
    with session(app) as conn:
        sync_decisions(app, conn)


def ensure_ready(app: App) -> None:
    load_dotenv(app.home / ".env")
    load_dotenv(app.root / ".env")
    if not (app.home / "data" / "hub.db").exists():
        raise HubError("还没有初始化，请先运行 python hub.py init")
