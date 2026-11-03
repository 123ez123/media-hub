"""唯一的网络出口。测试会替换这些函数，业务代码不要直接用 urllib。"""

from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.request
from http.client import HTTPMessage

from media_hub import USER_AGENT


def http_exchange(
    url: str,
    *,
    method: str = "GET",
    headers: dict | None = None,
    body: bytes | None = None,
    timeout: int = 20,
) -> dict:
    """返回 status、小写头和正文。304 和 4xx/5xx 也返回，不往外抛 HTTP 错。"""
    merged = {"User-Agent": USER_AGENT}
    if headers:
        merged.update(headers)
    request = urllib.request.Request(url, data=body, headers=merged, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            header_map = {key.lower(): value for key, value in response.headers.items()}
            raw = response.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        header_map = {key.lower(): value for key, value in exc.headers.items()} if exc.headers else {}
        raw = exc.read()
    if "gzip" in header_map.get("content-encoding", "") or raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except OSError:
            pass
    return {
        "status": status,
        "headers": header_map,
        "body": raw.decode("utf-8", errors="replace"),
    }


def http_get(url: str, headers: dict | None = None, timeout: int = 20) -> str:
    response = http_exchange(url, headers=headers, timeout=timeout)
    if response["status"] >= 400:
        raise urllib.error.HTTPError(url, response["status"], "HTTP error", HTTPMessage(), None)
    return response["body"]


def http_post_json(url: str, payload: dict, timeout: int = 15) -> str:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    response = http_exchange(
        url,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
        body=data,
        timeout=timeout,
    )
    if response["status"] >= 400:
        raise urllib.error.HTTPError(url, response["status"], "HTTP error", HTTPMessage(), None)
    return response["body"]
