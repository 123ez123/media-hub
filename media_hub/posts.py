"""帖子只生成 intent 链接。这里没有任何发帖、点赞、关注、回复或私信调用。"""

from __future__ import annotations

from urllib.parse import quote


def intent_url(text: str) -> str:
    return "https://x.com/intent/post?text=" + quote(text, safe="")
