"""读取 config/rules.json，判断一条事件该进哪个技能。"""

from __future__ import annotations

from media_hub.context import App
from media_hub.errors import HubError
from media_hub.util import read_json

REQUIRED = (
    "name",
    "when",
    "action",
    "skill",
    "model_profile",
    "group",
    "parallel",
    "dedupe",
    "max_attempts",
    "tell",
)


def load_rules(app: App) -> list[dict]:
    raw = read_json(app.home / "config" / "rules.json")
    if not isinstance(raw, list):
        raise HubError("rules.json 必须是数组")
    rules = []
    for rule in raw:
        for key in REQUIRED:
            if key not in rule:
                raise HubError(f"规则缺少字段 {key}")
        when = rule["when"]
        if "source" not in when or "types" not in when or "min_score" not in when:
            raise HubError(f"规则 {rule['name']} 的 when 不完整")
        if rule["action"] not in {"run_skill", "hold_for_daily"}:
            raise HubError(f"规则 {rule['name']} 的 action 不认识")
        if rule["tell"] not in {"never", "needed", "always"}:
            raise HubError(f"规则 {rule['name']} 的 tell 只能是 never、needed、always")
        rules.append(rule)
    return rules


def event_score(event: dict) -> float:
    payload = event.get("payload") or {}
    if "score" not in payload or payload["score"] is None:
        return 0.0
    return float(payload["score"])


def rule_matches(rule: dict, event: dict) -> bool:
    when = rule["when"]
    if when["source"] not in {"*", event.get("source")}:
        return False
    if event.get("type") not in when["types"]:
        return False
    if event_score(event) < float(when["min_score"]):
        return False
    return True
