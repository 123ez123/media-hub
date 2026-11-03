"""中台里会抛给命令行的错误。"""

from __future__ import annotations


class HubError(Exception):
    """人能看懂的失败，命令行会把它印出来并以状态码 2 退出。"""


class InvalidOutput(HubError):
    """外部工人或模型交回来的 JSON 不符合技能约定。"""


class SpendRequired(HubError):
    """花钱的后端还没经过 spend 卡片。"""
