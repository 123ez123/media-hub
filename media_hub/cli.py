"""命令行。人每天用的就是这些子命令。"""

from __future__ import annotations

import argparse
import sys
import time

from media_hub.context import App, ensure_ready, init_home
from media_hub.db import count_by_status, list_cards, list_posts, list_tasks, session, sum_costs
from media_hub.decisions import extra_budget, load_entries
from media_hub.engine import build_daily_card, complete_job, decide, ingest, run_once
from media_hub.errors import HubError
from media_hub.jobs import list_pending
from media_hub.profiles import pricing_for
from media_hub.weekly import build_weekly_report, import_metrics

CARD_LABEL = {
    "spend": "花钱",
    "creative_direction": "改方向",
    "delete_data": "删数据",
    "external_delivery": "对外发布",
    "take_select": "今日待发",
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hub.py", description="自媒体自动化中台")
    parser.add_argument("--home", default=None, help="家目录，默认是仓库根或 MEDIA_HUB_HOME")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="准备目录和数据库")

    ingest_cmd = sub.add_parser("ingest", help="从事件源入库")
    ingest_cmd.add_argument("--source", default="", help="只跑一个源")
    ingest_cmd.add_argument("--live", action="store_true", help="抓取线上公开源；默认只用 fixture")

    sub.add_parser("run-once", help="路由并派发一轮")

    watch_cmd = sub.add_parser("watch", help="按间隔反复 run-once")
    watch_cmd.add_argument("--interval", type=float, default=5)
    watch_cmd.add_argument("--max-loops", type=int, default=0, help="0 表示一直跑")

    sub.add_parser("status", help="看台账概况")
    sub.add_parser("tasks", help="列出任务")
    sub.add_parser("cards", help="列出卡片")

    decide_cmd = sub.add_parser("decide", help="给卡片拍板")
    decide_cmd.add_argument("card_id")
    decide_cmd.add_argument("option")
    decide_cmd.add_argument("--note", default="")

    sub.add_parser("jobs", help="列出待领取的外部任务")

    complete_cmd = sub.add_parser("complete-job", help="读 jobs/done 并继续流水线")
    complete_cmd.add_argument("job_id")

    daily_cmd = sub.add_parser("daily", help="跑一轮当日流程，并生成今日待发")
    daily_cmd.add_argument("--source", default="")
    daily_cmd.add_argument("--live", action="store_true")
    daily_cmd.add_argument("--skip-ingest", action="store_true")
    daily_cmd.add_argument("--max-passes", type=int, default=20)

    sub.add_parser("weekly", help="根据台账写周报")

    metrics_cmd = sub.add_parser("import-metrics", help="从 CSV 导入帖子互动")
    metrics_cmd.add_argument("csv_path")

    schema_cmd = sub.add_parser("notion-schema", help="打印 Notion 数据库字段")
    schema_cmd.add_argument("--longform", action="store_true", help="打印长文库字段")
    sub.add_parser("notion-push", help="把今日待发写到 Notion")
    sub.add_parser("notion-pull", help="把 Notion 里的选择写回台账")

    longform_cmd = sub.add_parser("longform", help="从一条选题写深度长文，不自动发布")
    longform_cmd.add_argument("ref", nargs="?", default="", help="事件 id 或原文链接")
    longform_cmd.add_argument("--suggest", action="store_true", help="列出本周 1 到 2 条长文候选")
    longform_cmd.add_argument("--approve", default="", choices=["", "大纲通过", "重写"], help="审完大纲后继续")
    longform_cmd.add_argument("--title", nargs=2, metavar=("ID", "TITLE"), help="改一篇长文的标题，之后母稿标题不会盖掉它")

    redraft_cmd = sub.add_parser("redraft", help="把一张卡片再写一轮，并重画封面")
    redraft_cmd.add_argument("card_id")

    try:
        args = parser.parse_args(argv)
        if args.cmd == "notion-schema":
            from media_hub.notion_sync import print_longform_schema, print_schema

            if args.longform:
                print_longform_schema()
            else:
                print_schema()
            return 0
        app = App(args.home)
        if args.cmd == "init":
            init_home(app)
            print(f"已初始化 {app.home}")
            return 0
        ensure_ready(app)
        handlers = {
            "ingest": cmd_ingest,
            "run-once": cmd_run_once,
            "watch": cmd_watch,
            "status": cmd_status,
            "tasks": cmd_tasks,
            "cards": cmd_cards,
            "decide": cmd_decide,
            "jobs": cmd_jobs,
            "complete-job": cmd_complete,
            "daily": cmd_daily,
            "weekly": cmd_weekly,
            "import-metrics": cmd_metrics,
            "notion-push": cmd_notion_push,
            "notion-pull": cmd_notion_pull,
            "longform": cmd_longform,
            "redraft": cmd_redraft,
        }
        return handlers[args.cmd](app, args)
    except HubError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2


def cmd_ingest(app: App, args) -> int:
    result = ingest(app, args.source or None, live=args.live)
    source = args.source or "全部"
    print(f"入库 {source}：新 {result['inserted']} 条，重复丢弃 {result['discarded']} 条，看到 {result['seen']} 条。")
    return 0


def cmd_run_once(app: App, args) -> int:
    del args
    result = run_once(app)
    print(
        "跑了一轮："
        f"收回工人 {result['harvested']}，路由 {result['routed']}，派发 {result['dispatched']}。"
        f" 排队 {result['queued']}，等工人 {result['waiting_worker']}，等人 {result['waiting_human']}，"
        f"完成 {result['done']}，失败 {result['failed']}。"
    )
    return 0


def cmd_watch(app: App, args) -> int:
    loops = 0
    while True:
        cmd_run_once(app, args)
        loops += 1
        if args.max_loops and loops >= args.max_loops:
            return 0
        time.sleep(args.interval)


def cmd_status(app: App, args) -> int:
    del args
    with session(app) as conn:
        events = count_by_status(conn, "events")
        tasks = count_by_status(conn, "tasks")
        cards = count_by_status(conn, "cards")
        spent = sum_costs(conn, app.today())
        posts = len(list_posts(conn))
    budget = pricing_for(app, "writer")["daily_budget_cny"] + extra_budget(load_entries(app), app.today())
    print(f"事件：{sum(events.values())} {_format_counts(events)}")
    print(f"任务：{_format_counts(tasks) or '无'}")
    print(f"卡片：{_format_counts(cards) or '无'}")
    print(f"今日成本：{spent:.4f} / {budget:.4f} 元")
    print(f"帖子：{posts}")
    return 0


def cmd_tasks(app: App, args) -> int:
    del args
    with session(app) as conn:
        tasks = list_tasks(conn)
        events = {event["id"]: event for event in get_all_events(conn)}
    if not tasks:
        print("还没有任务。")
        return 0
    for task in tasks:
        event = events.get(task["event_id"]) or {}
        title = event.get("title") or ""
        print(f"{task['id']}  {task['skill']}  {task['status']}  第{task['round']}轮  {title}")
    return 0


def cmd_cards(app: App, args) -> int:
    del args
    with session(app) as conn:
        cards = list_cards(conn)
    if not cards:
        print("还没有卡片。")
        return 0
    for card in cards:
        label = CARD_LABEL.get(card["type"], card["type"])
        print(f"{card['id']}  {label}  {card['status']}  {card['title']}")
    print(f"收件页：{app.home / 'hub' / 'inbox.html'}")
    return 0


def cmd_decide(app: App, args) -> int:
    result = decide(app, args.card_id, args.option, args.note)
    if result["intents"]:
        print("已记下选择。把下面的链接打开，在 X 里自己发出去。系统不会替你发。")
        for link in result["intents"]:
            print(link)
    elif result["message"]:
        print(result["message"])
    else:
        print(f"已记下 {args.card_id} → {args.option}")
    return 0


def cmd_jobs(app: App, args) -> int:
    del args
    jobs = list_pending(app)
    if not jobs:
        print("没有待领取任务。")
        return 0
    for job in jobs:
        title = (job.get("input") or {}).get("title") or ""
        print(f"{job['job_id']}  {job['skill']}  第{job.get('round')}轮  {title}")
    return 0


def cmd_complete(app: App, args) -> int:
    result = complete_job(app, args.job_id)
    print(f"工单 {result['job_id']}（{result['skill']}）现在是 {result['status']}。")
    if result["cards"]:
        print("新卡片：" + "，".join(result["cards"]))
    return 0


def cmd_daily(app: App, args) -> int:
    from media_hub.notion_sync import notion_configured, pull_choices, push_take_select

    if notion_configured():
        pulled = pull_choices(app)
        if pulled["applied"]:
            print("从 Notion 收回选择：" + "，".join(item["option"] for item in pulled["applied"]))
    if not args.skip_ingest:
        result = ingest(app, args.source or None, live=args.live)
        print(f"入库：新 {result['inserted']} 条，重复丢弃 {result['discarded']} 条。")
    for _ in range(max(args.max_passes, 1)):
        summary = run_once(app)
        if summary["harvested"] == 0 and summary["dispatched"] == 0:
            break
    card = build_daily_card(app)
    with session(app) as conn:
        waiting = [task for task in list_tasks(conn) if task["status"] == "waiting_worker"]
    if waiting:
        print(f"还有 {len(waiting)} 个任务等外部工人。写回 jobs/done 后运行 python hub.py complete-job <id>，或再跑一次 daily。")
    if notion_configured():
        pushed = push_take_select(app)
        print(f"Notion：新建 {pushed['created']} 行，已有 {pushed['existing']} 行。")
    if card is None:
        print("今日没有待发成稿。")
        return 0
    print(f"今日待发卡片 {card['id']}，收件页 {app.home / 'hub' / 'inbox.html'}")
    return 0


def cmd_weekly(app: App, args) -> int:
    del args
    path = build_weekly_report(app)
    print(f"周报已写好：{path}")
    _print_longform_suggestions(app)
    return 0


def cmd_longform(app: App, args) -> int:
    from media_hub.longform import approve_outline, set_longform_title, start_longform

    if args.title:
        lf_id, title = args.title
        result = set_longform_title(app, lf_id, title)
        print(f"长文 {result['id']} 的标题已改为 {result['title']}。")
        return 0
    if args.approve and not args.ref:
        raise HubError("审大纲需要长文 id")
    if args.suggest or not args.ref:
        _print_longform_suggestions(app)
        if not args.ref:
            return 0
    if args.approve:
        result = approve_outline(app, args.ref, args.approve)
    else:
        result = start_longform(app, args.ref)
    print(f"长文 {result['id']} 现在是 {result['status']}。")
    print(f"目录：{app.home / 'hub' / 'longform' / result['id']}")
    if result["status"] == "写作中":
        print("大纲或母稿在等外部工人。写回 jobs/done 后运行 python hub.py complete-job <job_id>。")
    elif result["status"] == "待审大纲":
        print(f"看完大纲后运行 python hub.py longform --approve 大纲通过 {result['id']}")
        print(f"要重写大纲：python hub.py longform --approve 重写 {result['id']}")
    return 0


def cmd_redraft(app: App, args) -> int:
    from media_hub.engine import redraft_card

    result = redraft_card(app, args.card_id)
    print(f"已重画封面 {len(result['covers'])} 张，新开写稿 {result['queued']} 条，跳过 {result['skipped']} 条。")
    for path in result["covers"]:
        print(path)
    return 0


def _print_longform_suggestions(app: App) -> None:
    from media_hub.longform import suggest_longforms

    found = suggest_longforms(app)
    if not found:
        print("本周没有够格的长文选题。")
        return
    print("长文候选（不会自动开写，每周最多 2 条）：")
    for item in found:
        print(f"{item['score']:.2f}  {item['event_id']}  {item['title']}  {item['url']}")


def cmd_notion_push(app: App, args) -> int:
    del args
    from media_hub.longform_notion import push_all_longforms
    from media_hub.notion_sync import push_take_select

    result = push_take_select(app)
    longform = push_all_longforms(app)
    if not result["configured"] and not longform["configured"]:
        print("还没配 NOTION_TOKEN 或 NOTION_DATABASE_ID，也没有 NOTION_LONGFORM_DATABASE_ID，没有写入。")
        return 0
    if result["configured"]:
        print(f"Notion：新建 {result['created']} 行，已有 {result['existing']} 行。")
    if longform["configured"]:
        print(f"长文库：写入 {longform['pushed']} 篇。")
    elif result["configured"]:
        print("还没配 NOTION_LONGFORM_DATABASE_ID，长文没有写入 Notion。")
    return 0


def cmd_notion_pull(app: App, args) -> int:
    del args
    from media_hub.longform_notion import pull_longform
    from media_hub.notion_sync import pull_choices

    result = pull_choices(app)
    longform = pull_longform(app)
    if not result["configured"] and not longform["configured"]:
        print("还没配 NOTION_TOKEN 或 NOTION_DATABASE_ID，也没有 NOTION_LONGFORM_DATABASE_ID，没有读取。")
        return 0
    if result["configured"]:
        if result["applied"]:
            print("已写回：" + "，".join(item["option"] for item in result["applied"]))
        else:
            print("发帖库里没有新的选择。")
    if longform["configured"]:
        if longform["applied"]:
            print("长文状态已写回：" + "，".join(item["status"] for item in longform["applied"]))
        else:
            print("长文库里没有新的审稿决定。")
    return 0


def cmd_metrics(app: App, args) -> int:
    result = import_metrics(app, args.csv_path)
    print(f"更新 {len(result['updated'])} 条。")
    if result["missing"]:
        print("没找到这些帖子：" + "，".join(result["missing"]))
    return 0


def _format_counts(counts: dict) -> str:
    if not counts:
        return ""
    return " ".join(f"{key} {value}" for key, value in sorted(counts.items()))


def get_all_events(conn):
    from media_hub.db import list_events

    return list_events(conn)
