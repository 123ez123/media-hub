"""唯一的网络出口。测试会替换这两个函数，业务代码不要直接用 urllib。"""

from __future__ import annotations

import json
import urllib.request


def http_get(url: str, headers: dict | None = None, timeout: int = 20) -> str:
    request = urllib.request.Request(
        url,
        headers=headers or {"User-Agent": "media-hub/0.1"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def http_post_json(url: str, payload: dict, timeout: int = 15) -> str:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "media-hub/0.1"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")
