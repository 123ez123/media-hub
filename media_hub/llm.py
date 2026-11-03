"""OpenAI 兼容的对话接口。没配密钥时引擎不会走到这里。"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from media_hub import USER_AGENT
from media_hub.errors import HubError, InvalidOutput


class LLMError(HubError):
    pass


def chat_complete(
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict],
    temperature: float = 0.2,
    timeout: int = 60,
) -> dict:
    url = base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "response_format": {"type": "json_object"},
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        # 不把密钥写进错误信息。
        raise LLMError(f"模型接口返回 HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise LLMError(f"模型接口连不上：{exc.reason}") from exc
    data = json.loads(raw)
    content = data["choices"][0]["message"]["content"]
    usage = data.get("usage") or {}
    return {
        "content": content,
        "usage": {
            "input_tokens": usage.get("prompt_tokens") or 0,
            "output_tokens": usage.get("completion_tokens") or 0,
        },
    }


def parse_model_json(content: str) -> dict:
    text = (content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?", "", text).strip()
        text = re.sub(r"```$", "", text).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InvalidOutput("模型输出不是合法 JSON") from exc
    if not isinstance(data, dict):
        raise InvalidOutput("模型输出必须是 JSON 对象")
    return data
