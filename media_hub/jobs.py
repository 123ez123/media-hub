"""外部工人的任务包。pending 里待领，done 里回写。"""

from __future__ import annotations

import json

from media_hub.context import App
from media_hub.errors import HubError
from media_hub.util import read_json, write_json


def pending_dir(app: App):
    path = app.home / "jobs" / "pending"
    path.mkdir(parents=True, exist_ok=True)
    return path


def done_dir(app: App):
    path = app.home / "jobs" / "done"
    path.mkdir(parents=True, exist_ok=True)
    return path


def archive_dir(app: App):
    path = app.home / "jobs" / "archive"
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_pending(app: App, job: dict) -> None:
    write_json(pending_dir(app) / f"{job['job_id']}.json", job)


def list_pending(app: App) -> list[dict]:
    jobs = []
    for path in sorted(pending_dir(app).glob("*.json")):
        jobs.append(read_json(path))
    return jobs


def read_done(app: App, job_id: str) -> dict:
    path = done_dir(app) / f"{job_id}.json"
    if not path.exists():
        raise HubError(f"未找到回写文件 jobs/done/{job_id}.json")
    data = read_json(path)
    if not isinstance(data, dict):
        raise HubError("回写文件必须是 JSON 对象")
    return data


def unwrap_done(data: dict) -> tuple[dict, dict | None, str | None]:
    if isinstance(data.get("output"), dict):
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else None
        model = data.get("model")
        return data["output"], usage, model
    output = dict(data)
    usage = output.pop("usage", None)
    model = output.pop("model", None)
    output.pop("job_id", None)
    if not isinstance(usage, dict):
        usage = None
    return output, usage, model


def archive_job(app: App, job_id: str) -> None:
    archive = archive_dir(app)
    for folder in ("pending", "done"):
        src = app.home / "jobs" / folder / f"{job_id}.json"
        if src.exists():
            src.replace(archive / f"{folder}-{job_id}.json")


def dump_text(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False)
