"""决定远程源读 fixture、读线上，还是先跳过。"""

from __future__ import annotations

from media_hub.context import App


def read_mode(app: App, live: bool) -> str:
    """live 走公开接口，offline 走 fixture。关掉 offline 又不加 --live 时，远程源先空着。"""
    if live:
        return "live"
    if app.settings().get("offline", True):
        return "fixture"
    return "skip"
