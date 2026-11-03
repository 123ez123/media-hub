"""可插拔封面后端。流水线默认只走 mock，并调用 Pillow 合成占位图。"""

from __future__ import annotations

from pathlib import Path

from media_hub.context import App
from media_hub.decisions import image_spend_approved, load_entries
from media_hub.errors import HubError, SpendRequired
from media_hub.image.composite import render_cover


class MockImageBackend:
    name = "mock"
    costs_money = False

    def generate(self, app: App, *, prompt: str, title: str, dest: Path, aspect: str = "16:9") -> Path:
        del prompt
        font = app.settings().get("font_path") or ""
        return render_cover(title, dest, font_path=font, aspect=aspect)


class PaidImageBackend:
    """要花钱。没批准就发 spend 卡片并拒绝；批准了也不主动外呼。"""

    name = "paid"
    costs_money = True

    def generate(self, app: App, *, prompt: str, title: str, dest: Path, aspect: str = "16:9", transport=None):
        del title, aspect
        if not image_spend_approved(load_entries(app), app.today()):
            from media_hub.cards import create_card

            create_card(
                app,
                type_="spend",
                title="封面图像后端要花钱",
                body={
                    "purpose": "image",
                    "prompt": prompt,
                    "detail": "付费出图还没批准。批准前不会访问任何图像服务。",
                },
                options=[
                    {"id": "approve", "label": "批准今天使用付费出图"},
                    {"id": "stop", "label": "今天不要花钱出图"},
                ],
            )
            raise SpendRequired("花钱的图像后端必须先通过 spend 卡片")
        if transport is None:
            raise HubError("付费图像后端没有配置传输函数，拒绝外呼")
        return transport(prompt, dest)


def get_backend(name: str):
    if name == "mock":
        return MockImageBackend()
    if name == "paid":
        return PaidImageBackend()
    raise HubError(f"未知图像后端 {name}")
