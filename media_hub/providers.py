"""写稿和审查走哪条通道：外部工人、DeepSeek，或本地 mock。"""

from __future__ import annotations

import os
import re

from media_hub.context import App

DEEPSEEK_BASE = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-chat"
DEEPSEEK_KEY_ENV = "DEEPSEEK_API_KEY"


def provider_for(app: App, model_profile: str) -> str:
    block = app.settings().get(model_profile) or {}
    if isinstance(block, dict):
        name = str(block.get("provider") or "external").strip().lower()
        if name in {"external", "deepseek", "mock"}:
            return name
    return "external"


def deepseek_key() -> str:
    return os.environ.get(DEEPSEEK_KEY_ENV, "").strip()


def mock_completion(skill: str, incoming: dict) -> dict:
    """离线占位。文案规矩以 skills/x_post_writer/SKILL.md 为准，这里不另写一套。"""
    if skill == "topic_score":
        title = incoming.get("title") or ""
        political = any(word in title for word in ("政治", "选举", "总统"))
        low = "【低分】" in title
        return {
            "score": 0.2 if low or political else 0.9,
            "heat": 0.3 if low else 0.8,
            "relevance": 0.2 if low or political else 0.9,
            "engagement": 0.4 if low else 0.7,
            "already_covered": False,
            "is_political": political,
            "tags": ["mock"],
            "topic_class": "离线占位",
            "hook_type": "工具对比",
            "reason": "离线 mock，没有调用模型",
        }
    if skill == "x_post_writer":
        text_a = _mock_post(incoming, punchy=True)
        text_b = _mock_post(incoming, punchy=False)
        return {
            "versions": [
                {"id": "A", "text": text_a, "hook": "钩子", "judgment": "判断", "question": "问题"},
                {"id": "B", "text": text_b, "hook": "钩子", "judgment": "判断", "question": "问题"},
            ],
            "claims": [],
            "tags": incoming.get("tags") or ["mock"],
            "topic_class": incoming.get("topic_class") or "离线占位",
            "hook_type": incoming.get("hook_type") or "工具对比",
        }
    if skill == "cover_prompt":
        return {
            "aspect": "16:9",
            "title_zh": "今晚少排一版",
            "style": "日式3D动画，真实光照和材质",
            "prompts": ["16:9，日式 3D 动画电影静帧，真实光照和材质，不要画面内文字"],
        }
    if skill in {"fact_check", "reviewer"}:
        return {"verdict": "pass", "issues": []}
    return {"note": "mock 没有这条技能的模板"}


def _mock_post(incoming: dict, *, punchy: bool) -> str:
    title = incoming.get("title") or "这件事"
    url = incoming.get("url") or ""
    status = incoming.get("source_text_status") or ""
    source = incoming.get("source_text") or ""
    if status != "ok":
        title = re.sub(r"\d+(?:\.\d+)?", "", title)
        judgment = "摘要就几句，我不敢编数字。以我们组的排期，这种事得先看原文再决定动不动流程。"
    else:
        title = _keep_sourced_numbers(title, source)
        judgment = "我按原文对了一遍，跟我们片子的排期是一件事。"
    lead = "卧槽" if punchy else "哈哈"
    question = "你们是先改流程，还是先观望一轮？"
    ending = f"原文 {url}" if url else ""
    return " ".join(part for part in (f"{lead}，{title}这事真的离谱。", judgment, question, ending) if part)


def _keep_sourced_numbers(text: str, source: str) -> str:
    def repl(match: re.Match) -> str:
        token = match.group(0)
        return token if token in source else ""

    return re.sub(r"\d+(?:\.\d+)?", repl, text)
