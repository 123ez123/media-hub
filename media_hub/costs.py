"""人民币成本。单价来自 config/pricing.json，verified 默认是 false。"""

from __future__ import annotations

import sqlite3

from media_hub.context import App
from media_hub.db import insert_cost, sum_costs, update_cost
from media_hub.decisions import extra_budget, load_entries
from media_hub.profiles import estimate_call_cny, pricing_for
from media_hub.util import new_id


def record_estimate(conn: sqlite3.Connection, app: App, *, task_id: str, profile_name: str, model: str) -> str:
    price = pricing_for(app, profile_name)
    cost_id = new_id("cost")
    insert_cost(
        conn,
        {
            "id": cost_id,
            "task_id": task_id,
            "profile": profile_name,
            "model": model,
            "kind": "estimate",
            "amount_cny": estimate_call_cny(app, profile_name),
            "input_tokens": None,
            "output_tokens": None,
            "verified": price["verified"],
            "day": app.today(),
            "created_at": app.now(),
        },
    )
    return cost_id


def settle_actual(
    conn: sqlite3.Connection,
    app: App,
    *,
    cost_id: str | None,
    task_id: str,
    profile_name: str,
    model: str,
    amount_cny: float,
    input_tokens: int | None,
    output_tokens: int | None,
) -> None:
    price = pricing_for(app, profile_name)
    if cost_id:
        update_cost(
            conn,
            cost_id,
            kind="actual",
            amount_cny=amount_cny,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            model=model,
            verified=price["verified"],
        )
        return
    insert_cost(
        conn,
        {
            "id": new_id("cost"),
            "task_id": task_id,
            "profile": profile_name,
            "model": model,
            "kind": "actual",
            "amount_cny": amount_cny,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "verified": price["verified"],
            "day": app.today(),
            "created_at": app.now(),
        },
    )


def would_exceed(conn: sqlite3.Connection, app: App, upcoming_cny: float) -> bool:
    spent = sum_costs(conn, app.today())
    price = pricing_for(app, "writer")
    budget = price["daily_budget_cny"] + extra_budget(load_entries(app), app.today())
    return spent + upcoming_cny > budget + 1e-9
