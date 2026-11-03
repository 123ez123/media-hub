"""模型 profile。审查必须和生成不是同一条 profile，也不是同一个模型。"""

from __future__ import annotations

from media_hub.context import App
from media_hub.errors import HubError
from media_hub.util import read_json


def load_profiles(app: App) -> dict:
    data = read_json(app.home / "config" / "models.json")
    profiles = data.get("profiles") or {}
    if "writer" not in profiles or "reviewer" not in profiles:
        raise HubError("models.json 至少要有 writer 和 reviewer 两个 profile")
    return profiles


def load_pricing(app: App) -> dict:
    return read_json(app.home / "config" / "pricing.json")


def get_profile(app: App, name: str) -> dict:
    profiles = load_profiles(app)
    if name not in profiles:
        raise HubError(f"没有名为 {name} 的 model_profile")
    profile = dict(profiles[name])
    profile["name"] = name
    return profile


def assert_review_independent(profiles: dict, writer_profile: str, reviewer_profile: str) -> None:
    if not writer_profile or not reviewer_profile:
        raise HubError("审查任务缺少生成 profile 或审查 profile")
    if writer_profile == reviewer_profile:
        raise HubError("审查 profile 与生成 profile 相同，已拒绝")
    writer = profiles[writer_profile]
    reviewer = profiles[reviewer_profile]
    if writer.get("model") == reviewer.get("model") and (writer.get("base_url") or "") == (reviewer.get("base_url") or ""):
        raise HubError("审查模型与生成模型相同，已拒绝")


def pricing_for(app: App, profile_name: str) -> dict:
    pricing = load_pricing(app)
    found = (pricing.get("profiles") or {}).get(profile_name) or {}
    return {
        "input_per_1k": float(found.get("input_per_1k") or 0),
        "output_per_1k": float(found.get("output_per_1k") or 0),
        "default_call_cny": float(found.get("default_call_cny") or 0.05),
        "verified": bool(found.get("verified", False)),
        "currency": pricing.get("currency") or "CNY",
        "daily_budget_cny": float(pricing.get("daily_budget_cny") or 0),
    }


def estimate_call_cny(app: App, profile_name: str) -> float:
    return pricing_for(app, profile_name)["default_call_cny"]


def actual_call_cny(app: App, profile_name: str, input_tokens: int, output_tokens: int) -> float:
    price = pricing_for(app, profile_name)
    return (input_tokens / 1000.0) * price["input_per_1k"] + (output_tokens / 1000.0) * price["output_per_1k"]
