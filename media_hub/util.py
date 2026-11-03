"""小工具：编号、去重键、时间、JSON。"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def now_iso(tz: str = "Asia/Shanghai") -> str:
    return datetime.now(ZoneInfo(tz)).isoformat(timespec="microseconds")


def today_str(tz: str = "Asia/Shanghai") -> str:
    return datetime.now(ZoneInfo(tz)).date().isoformat()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def canonical_url(url: str) -> str:
    """去掉追踪参数和末尾斜杠，避免同一条链接被当成两条。"""
    raw = (url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_")
    ]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(query), ""))


def dedupe_key(source: str, url: str, title: str) -> str:
    if url:
        basis = canonical_url(url)
    else:
        basis = re.sub(r"\s+", "", title or "").lower()
    digest = hashlib.sha256(f"{source}|{basis}".encode("utf-8")).hexdigest()
    return digest[:32]


def parse_loose_datetime(value: str | None, tz: str) -> str:
    if not value:
        return now_iso(tz)
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).isoformat(timespec="seconds")
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime

        return parsedate_to_datetime(value).isoformat(timespec="seconds")
    except (TypeError, ValueError, IndexError):
        return now_iso(tz)


def load_dotenv(path: Path) -> None:
    """把 .env 读进环境变量，不覆盖已经存在的值，也不把密钥写进日志。"""
    if not path.exists():
        return
    import os

    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
