"""从 skills/<名字>/SKILL.md 读取 SOP。改流程就改这里的文件，不改引擎。"""

from __future__ import annotations

from media_hub.context import App
from media_hub.errors import HubError

try:
    import yaml
except ImportError as exc:  # pragma: no cover
    raise HubError("缺少 PyYAML，请先 pip install -r requirements.txt") from exc


def load_skill(app: App, name: str) -> dict:
    path = app.home / "skills" / name / "SKILL.md"
    if not path.exists():
        raise HubError(f"找不到技能 {name}：{path}")
    raw = path.read_text(encoding="utf-8")
    meta: dict = {}
    body = raw
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) < 3:
            raise HubError(f"技能 {name} 的文首信息没写完")
        loaded = yaml.safe_load(parts[1]) or {}
        if not isinstance(loaded, dict):
            raise HubError(f"技能 {name} 的文首必须是映射")
        meta = loaded
        body = parts[2]
    meta["name"] = meta.get("name") or name
    meta["execution"] = meta.get("execution") or "model"
    meta["readonly"] = bool(meta.get("readonly", False))
    meta["dedupe_on"] = meta.get("dedupe_on") or "round"
    meta["local_checks"] = meta.get("local_checks") or []
    meta["pre_checks"] = meta.get("pre_checks") or []
    meta["body"] = body.strip()
    meta["path"] = str(path.relative_to(app.home))
    return meta
