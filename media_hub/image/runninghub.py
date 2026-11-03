"""氛围图供应商。默认不外呼。没有注入传输函数时，即使有密钥也拒绝打接口。"""

from __future__ import annotations

import os
from pathlib import Path

from media_hub.errors import HubError

KEY_ENV = "RUNNINGHUB_API_KEY"


class RunningHubProvider:
    name = "runninghub"

    def generate(self, prompt: str, dest: Path, transport=None):
        key = os.environ.get(KEY_ENV, "").strip()
        if not key:
            raise HubError("未配置 RUNNINGHUB_API_KEY，没有调用接口")
        payload = {
            "prompt": prompt,
            "aspect": "16:9",
            "style": "日式 3D 动画，真实光照和材质，画面上方留白给粗体中文标题",
        }
        if transport is None:
            raise HubError("RunningHub 没有注入传输函数，拒绝外呼")
        dest.parent.mkdir(parents=True, exist_ok=True)
        return transport(payload, dest, key)
