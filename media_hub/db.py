"""SQLite 台账。表：events、tasks、cards、decisions、posts、costs。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator

from media_hub.context import App

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY,
  source TEXT NOT NULL,
  type TEXT NOT NULL,
  title TEXT NOT NULL,
  url TEXT,
  summary TEXT,
  published_at TEXT,
  payload TEXT NOT NULL DEFAULT '{}',
  dedupe_key TEXT NOT NULL,
  origin TEXT NOT NULL DEFAULT 'external',
  status TEXT NOT NULL DEFAULT 'new',
  bundle_id TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_dedupe ON events(dedupe_key);
CREATE INDEX IF NOT EXISTS idx_events_status ON events(status);
CREATE INDEX IF NOT EXISTS idx_events_bundle ON events(bundle_id, type);

CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  event_id TEXT NOT NULL,
  rule_name TEXT,
  skill TEXT NOT NULL,
  model_profile TEXT,
  status TEXT NOT NULL,
  attempt INTEGER NOT NULL DEFAULT 1,
  max_attempts INTEGER NOT NULL DEFAULT 1,
  round INTEGER NOT NULL DEFAULT 1,
  group_name TEXT,
  parallel INTEGER NOT NULL DEFAULT 1,
  tell TEXT,
  dedupe_key TEXT,
  bundle_id TEXT,
  job_id TEXT,
  cost_id TEXT,
  card_id TEXT,
  input_json TEXT,
  output_json TEXT,
  error TEXT,
  block_reason TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_bundle ON tasks(bundle_id, skill);

CREATE TABLE IF NOT EXISTS cards (
  id TEXT PRIMARY KEY,
  type TEXT NOT NULL,
  task_id TEXT,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  options TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open',
  decision TEXT,
  note TEXT,
  created_at TEXT NOT NULL,
  decided_at TEXT
);

CREATE TABLE IF NOT EXISTS decisions (
  id TEXT PRIMARY KEY,
  status TEXT NOT NULL,
  scope TEXT,
  summary TEXT,
  match_json TEXT,
  applies_to TEXT,
  source_card_id TEXT,
  payload TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS posts (
  id TEXT PRIMARY KEY,
  event_id TEXT,
  bundle_id TEXT,
  card_id TEXT,
  version TEXT,
  text TEXT NOT NULL,
  cover_prompt TEXT,
  intent_url TEXT NOT NULL,
  status TEXT NOT NULL,
  likes INTEGER NOT NULL DEFAULT 0,
  replies INTEGER NOT NULL DEFAULT 0,
  reposts INTEGER NOT NULL DEFAULT 0,
  impressions INTEGER NOT NULL DEFAULT 0,
  topic_tags TEXT,
  hook_type TEXT,
  topic_class TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS costs (
  id TEXT PRIMARY KEY,
  task_id TEXT,
  profile TEXT,
  model TEXT,
  kind TEXT NOT NULL,
  amount_cny REAL NOT NULL,
  input_tokens INTEGER,
  output_tokens INTEGER,
  verified INTEGER NOT NULL DEFAULT 0,
  day TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_costs_day ON costs(day);

CREATE TABLE IF NOT EXISTS longforms (
  id TEXT PRIMARY KEY,
  event_id TEXT,
  title TEXT NOT NULL,
  url TEXT,
  status TEXT NOT NULL,
  platforms TEXT,
  outline TEXT,
  master TEXT,
  pack_json TEXT,
  platforms_json TEXT,
  review_json TEXT,
  notion_page_id TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
"""

JSON_EVENT = ("payload",)
JSON_TASK = ("input_json", "output_json")
JSON_CARD = ("body", "options")


def connect(app: App) -> sqlite3.Connection:
    path = app.home / "data" / "hub.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    # 老库没有长文表时补上。executescript 会先提交，所以只放在事务开始前。
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'longforms'"
    ).fetchone()
    if row is None:
        conn.executescript(SCHEMA)
    return conn


@contextmanager
def session(app: App) -> Iterator[sqlite3.Connection]:
    conn = connect(app)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(app: App) -> None:
    with session(app) as conn:
        conn.executescript(SCHEMA)


def _loads(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    return json.loads(value)


def _dump(value: Any) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False)


def event_from_row(row: sqlite3.Row) -> dict:
    data = dict(row)
    data["payload"] = _loads(data.get("payload"), {})
    return data


def task_from_row(row: sqlite3.Row) -> dict:
    data = dict(row)
    data["input_json"] = _loads(data.get("input_json"), {})
    data["output_json"] = _loads(data.get("output_json"), {})
    data["parallel"] = bool(data.get("parallel"))
    return data


def card_from_row(row: sqlite3.Row) -> dict:
    data = dict(row)
    data["body"] = _loads(data.get("body"), {})
    data["options"] = _loads(data.get("options"), [])
    return data


def decision_from_row(row: sqlite3.Row) -> dict:
    data = dict(row)
    data["match"] = _loads(data.get("match_json"), [])
    data["applies_to"] = _loads(data.get("applies_to"), [])
    data["payload"] = _loads(data.get("payload"), {})
    return data


def post_from_row(row: sqlite3.Row) -> dict:
    return dict(row)


def cost_from_row(row: sqlite3.Row) -> dict:
    data = dict(row)
    data["verified"] = bool(data.get("verified"))
    return data


def insert_event(conn: sqlite3.Connection, event: dict) -> None:
    conn.execute(
        """
        INSERT INTO events (
          id, source, type, title, url, summary, published_at, payload,
          dedupe_key, origin, status, bundle_id, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event["id"],
            event["source"],
            event["type"],
            event["title"],
            event.get("url") or "",
            event.get("summary") or "",
            event.get("published_at") or "",
            _dump(event.get("payload") or {}),
            event["dedupe_key"],
            event.get("origin") or "external",
            event.get("status") or "new",
            event.get("bundle_id") or "",
            event["created_at"],
        ),
    )


def external_dedupe_exists(conn: sqlite3.Connection, key: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM events WHERE dedupe_key = ? AND origin = 'external' LIMIT 1",
        (key,),
    ).fetchone()
    return row is not None


def list_events(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    type_: str | None = None,
    bundle_id: str | None = None,
) -> list[dict]:
    sql = "SELECT rowid AS rowid, * FROM events WHERE 1=1"
    args: list[Any] = []
    if status is not None:
        sql += " AND status = ?"
        args.append(status)
    if type_ is not None:
        sql += " AND type = ?"
        args.append(type_)
    if bundle_id is not None:
        sql += " AND bundle_id = ?"
        args.append(bundle_id)
    sql += " ORDER BY rowid"
    return [event_from_row(row) for row in conn.execute(sql, args)]


def get_event(conn: sqlite3.Connection, event_id: str) -> dict | None:
    row = conn.execute(
        "SELECT rowid AS rowid, * FROM events WHERE id = ?",
        (event_id,),
    ).fetchone()
    return event_from_row(row) if row else None


def update_event_status(conn: sqlite3.Connection, event_id: str, status: str) -> None:
    conn.execute("UPDATE events SET status = ? WHERE id = ?", (status, event_id))


def update_event_payload(conn: sqlite3.Connection, event_id: str, payload: dict) -> None:
    conn.execute("UPDATE events SET payload = ? WHERE id = ?", (_dump(payload), event_id))


def insert_task(conn: sqlite3.Connection, task: dict) -> None:
    conn.execute(
        """
        INSERT INTO tasks (
          id, event_id, rule_name, skill, model_profile, status, attempt, max_attempts,
          round, group_name, parallel, tell, dedupe_key, bundle_id, job_id, cost_id,
          card_id, input_json, output_json, error, block_reason, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            task["id"],
            task["event_id"],
            task.get("rule_name") or "",
            task["skill"],
            task.get("model_profile") or "",
            task["status"],
            task.get("attempt") or 1,
            task.get("max_attempts") or 1,
            task.get("round") or 1,
            task.get("group_name") or "",
            1 if task.get("parallel", True) else 0,
            task.get("tell") or "never",
            task.get("dedupe_key") or "",
            task.get("bundle_id") or "",
            task.get("job_id"),
            task.get("cost_id"),
            task.get("card_id"),
            _dump(task.get("input_json") or {}),
            _dump(task.get("output_json") or {}),
            task.get("error"),
            task.get("block_reason"),
            task["created_at"],
            task["updated_at"],
        ),
    )


def update_task(conn: sqlite3.Connection, task_id: str, **fields: Any) -> None:
    if not fields:
        return
    allowed = {
        "status",
        "attempt",
        "job_id",
        "cost_id",
        "card_id",
        "input_json",
        "output_json",
        "error",
        "block_reason",
        "updated_at",
        "round",
    }
    columns = []
    values: list[Any] = []
    for key, value in fields.items():
        if key not in allowed:
            raise KeyError(key)
        if key in ("input_json", "output_json") and not isinstance(value, str):
            value = _dump(value)
        columns.append(f"{key} = ?")
        values.append(value)
    values.append(task_id)
    conn.execute(f"UPDATE tasks SET {', '.join(columns)} WHERE id = ?", values)


def get_task(conn: sqlite3.Connection, task_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return task_from_row(row) if row else None


def get_task_by_job(conn: sqlite3.Connection, job_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM tasks WHERE job_id = ?", (job_id,)).fetchone()
    return task_from_row(row) if row else None


def list_tasks(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    skill: str | None = None,
    bundle_id: str | None = None,
) -> list[dict]:
    sql = "SELECT * FROM tasks WHERE 1=1"
    args: list[Any] = []
    if status is not None:
        sql += " AND status = ?"
        args.append(status)
    if skill is not None:
        sql += " AND skill = ?"
        args.append(skill)
    if bundle_id is not None:
        sql += " AND bundle_id = ?"
        args.append(bundle_id)
    sql += " ORDER BY rowid"
    return [task_from_row(row) for row in conn.execute(sql, args)]


def exists_task(
    conn: sqlite3.Connection,
    *,
    skill: str,
    bundle_id: str | None = None,
    dedupe_key: str | None = None,
    round_: int | None = None,
    exclude_status: tuple[str, ...] = (),
) -> bool:
    sql = "SELECT 1 FROM tasks WHERE skill = ?"
    args: list[Any] = [skill]
    if bundle_id is not None:
        sql += " AND bundle_id = ?"
        args.append(bundle_id)
    if dedupe_key is not None:
        sql += " AND dedupe_key = ?"
        args.append(dedupe_key)
    if round_ is not None:
        sql += " AND round = ?"
        args.append(round_)
    if exclude_status:
        marks = ",".join("?" for _ in exclude_status)
        sql += f" AND status NOT IN ({marks})"
        args.extend(exclude_status)
    sql += " LIMIT 1"
    return conn.execute(sql, args).fetchone() is not None


def insert_card(conn: sqlite3.Connection, card: dict) -> None:
    conn.execute(
        """
        INSERT INTO cards (
          id, type, task_id, title, body, options, status, decision, note, created_at, decided_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            card["id"],
            card["type"],
            card.get("task_id"),
            card["title"],
            _dump(card.get("body") or {}),
            _dump(card.get("options") or []),
            card.get("status") or "open",
            card.get("decision"),
            card.get("note"),
            card["created_at"],
            card.get("decided_at"),
        ),
    )


def update_card(conn: sqlite3.Connection, card_id: str, **fields: Any) -> None:
    allowed = {"body", "options", "status", "decision", "note", "decided_at", "task_id"}
    columns = []
    values: list[Any] = []
    for key, value in fields.items():
        if key not in allowed:
            raise KeyError(key)
        if key in ("body", "options") and not isinstance(value, str):
            value = _dump(value)
        columns.append(f"{key} = ?")
        values.append(value)
    values.append(card_id)
    conn.execute(f"UPDATE cards SET {', '.join(columns)} WHERE id = ?", values)


def get_card(conn: sqlite3.Connection, card_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
    return card_from_row(row) if row else None


def list_cards(conn: sqlite3.Connection, *, status: str | None = None, type_: str | None = None) -> list[dict]:
    sql = "SELECT * FROM cards WHERE 1=1"
    args: list[Any] = []
    if status is not None:
        sql += " AND status = ?"
        args.append(status)
    if type_ is not None:
        sql += " AND type = ?"
        args.append(type_)
    sql += " ORDER BY rowid"
    return [card_from_row(row) for row in conn.execute(sql, args)]


def replace_decisions(conn: sqlite3.Connection, entries: list[dict]) -> None:
    conn.execute("DELETE FROM decisions")
    for entry in entries:
        conn.execute(
            """
            INSERT INTO decisions (
              id, status, scope, summary, match_json, applies_to, source_card_id, payload,
              created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry["id"],
                entry["status"],
                entry.get("scope") or "",
                entry.get("summary") or "",
                _dump(entry.get("match") or []),
                _dump(entry.get("applies_to") or []),
                entry.get("source_card_id"),
                _dump({k: v for k, v in entry.items() if k in {"day", "amount_cny", "purpose", "note"}}),
                entry.get("created_at") or "",
                entry.get("updated_at") or entry.get("created_at") or "",
            ),
        )


def list_decisions(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT * FROM decisions ORDER BY rowid").fetchall()
    return [decision_from_row(row) for row in rows]


def insert_post(conn: sqlite3.Connection, post: dict) -> None:
    conn.execute(
        """
        INSERT INTO posts (
          id, event_id, bundle_id, card_id, version, text, cover_prompt, intent_url, status,
          likes, replies, reposts, impressions, topic_tags, hook_type, topic_class, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            post["id"],
            post.get("event_id"),
            post.get("bundle_id"),
            post.get("card_id"),
            post.get("version") or "",
            post["text"],
            post.get("cover_prompt") or "",
            post["intent_url"],
            post.get("status") or "ready",
            post.get("likes") or 0,
            post.get("replies") or 0,
            post.get("reposts") or 0,
            post.get("impressions") or 0,
            post.get("topic_tags") or "",
            post.get("hook_type") or "",
            post.get("topic_class") or "",
            post["created_at"],
        ),
    )


def get_post(conn: sqlite3.Connection, post_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    return post_from_row(row) if row else None


def update_post_metrics(
    conn: sqlite3.Connection,
    post_id: str,
    *,
    likes: int,
    replies: int,
    reposts: int,
    impressions: int,
) -> None:
    conn.execute(
        """
        UPDATE posts
        SET likes = ?, replies = ?, reposts = ?, impressions = ?
        WHERE id = ?
        """,
        (likes, replies, reposts, impressions, post_id),
    )


def list_posts(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT * FROM posts ORDER BY rowid").fetchall()
    return [post_from_row(row) for row in rows]


def insert_cost(conn: sqlite3.Connection, cost: dict) -> None:
    conn.execute(
        """
        INSERT INTO costs (
          id, task_id, profile, model, kind, amount_cny, input_tokens, output_tokens,
          verified, day, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            cost["id"],
            cost.get("task_id"),
            cost.get("profile") or "",
            cost.get("model") or "",
            cost["kind"],
            float(cost["amount_cny"]),
            cost.get("input_tokens"),
            cost.get("output_tokens"),
            1 if cost.get("verified") else 0,
            cost["day"],
            cost["created_at"],
        ),
    )


def update_cost(conn: sqlite3.Connection, cost_id: str, **fields: Any) -> None:
    allowed = {"kind", "amount_cny", "input_tokens", "output_tokens", "model", "verified"}
    columns = []
    values: list[Any] = []
    for key, value in fields.items():
        if key not in allowed:
            raise KeyError(key)
        if key == "verified":
            value = 1 if value else 0
        columns.append(f"{key} = ?")
        values.append(value)
    values.append(cost_id)
    conn.execute(f"UPDATE costs SET {', '.join(columns)} WHERE id = ?", values)


def sum_costs(conn: sqlite3.Connection, day: str) -> float:
    row = conn.execute(
        "SELECT COALESCE(SUM(amount_cny), 0) AS total FROM costs WHERE day = ?",
        (day,),
    ).fetchone()
    return float(row["total"] if row else 0)


def list_costs(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT * FROM costs ORDER BY rowid").fetchall()
    return [cost_from_row(row) for row in rows]


def count_by_status(conn: sqlite3.Connection, table: str, column: str = "status") -> dict[str, int]:
    if table not in {"events", "tasks", "cards"}:
        raise KeyError(table)
    rows = conn.execute(f"SELECT {column} AS key, COUNT(*) AS n FROM {table} GROUP BY {column}")
    return {row["key"]: row["n"] for row in rows}
