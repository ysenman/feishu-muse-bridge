"""在飞书创建任务（含截止时间与提醒）。

用法：
    .venv/bin/python create_task.py --summary "标题" [--description "描述"]
        [--due "2026-12-04 15:00" | "2026-12-04"] [--remind-minutes-before 30]
        [--assignee <open_id>]

- due 按 Asia/Shanghai 解析成毫秒时间戳；只给日期时为全天任务。
- 提醒（remind-minutes-before）表示在截止前多少分钟提醒；飞书规定一个任务
  最多 1 个提醒，且必须先设 due，不传 due 时传提醒会直接报错退出。
- 默认执行者为用户本人（open_id），用 members 字段指定，role=assignee。
  字段名已按 lark-oapi task v2 SDK（InputTask/Member/Due/Reminder）确认：
  members=[{"id","type":"user","role":"assignee"}]，
  due={"timestamp": ms, "is_all_day": bool}，
  reminders=[{"relative_fire_minute": int}]。

凭证只从 .env 读（FEISHU_APP_ID / FEISHU_APP_SECRET），不打印。
失败时打印飞书返回的 code/msg 并以非零退出。
"""
import argparse
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

load_dotenv()

BASE = "https://open.feishu.cn/open-apis"
TZ = ZoneInfo("Asia/Shanghai")
DEFAULT_ASSIGNEE = os.environ.get("FEISHU_OWNER_OPEN_ID", "").strip()  # 未设置时任务不设默认处理人


def get_tenant_access_token() -> str:
    resp = requests.post(
        f"{BASE}/auth/v3/tenant_access_token/internal",
        json={
            "app_id": os.environ["FEISHU_APP_ID"],
            "app_secret": os.environ["FEISHU_APP_SECRET"],
        },
        timeout=30,
    )
    data = resp.json()
    if data.get("code") != 0:
        print(f"get tenant_access_token failed: code={data.get('code')} msg={data.get('msg')}", file=sys.stderr)
        sys.exit(1)
    return data["tenant_access_token"]


def parse_due(due_str: str) -> dict:
    """返回 {"timestamp": ms, "is_all_day": bool}。"""
    for fmt, all_day in (("%Y-%m-%d %H:%M", False), ("%Y-%m-%d", True)):
        try:
            dt = datetime.strptime(due_str, fmt).replace(tzinfo=TZ)
            return {"timestamp": int(dt.timestamp() * 1000), "is_all_day": all_day}
        except ValueError:
            continue
    print(f"invalid --due format: {due_str!r}, expected 'YYYY-MM-DD HH:MM' or 'YYYY-MM-DD'", file=sys.stderr)
    sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description="在飞书创建任务")
    parser.add_argument("--summary", required=True)
    parser.add_argument("--description", default="")
    parser.add_argument("--due", default="")
    parser.add_argument("--remind-minutes-before", type=int, default=None)
    parser.add_argument("--assignee", default=DEFAULT_ASSIGNEE)
    args = parser.parse_args()

    if args.remind_minutes_before is not None and not args.due:
        print("error: --remind-minutes-before requires --due (飞书要求先设截止时间才能设提醒)", file=sys.stderr)
        sys.exit(1)

    body = {"summary": args.summary}
    if args.description:
        body["description"] = args.description
    if args.due:
        body["due"] = parse_due(args.due)
    if args.assignee:
        body["members"] = [{"id": args.assignee, "type": "user", "role": "assignee"}]
    if args.remind_minutes_before is not None:
        body["reminders"] = [{"relative_fire_minute": args.remind_minutes_before}]

    token = get_tenant_access_token()
    resp = requests.post(
        f"{BASE}/task/v2/tasks",
        params={"user_id_type": "open_id"},
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        },
        json=body,
        timeout=30,
    )
    data = resp.json()
    if data.get("code") != 0:
        print(f"create task failed: code={data.get('code')} msg={data.get('msg')}", file=sys.stderr)
        sys.exit(1)
    task = data["data"]["task"]
    print(f"task_guid={task.get('guid')}")
    print(f"summary={task.get('summary')}")
    if task.get("due"):
        print(f"due={task['due']}")
    if task.get("reminders"):
        print(f"reminders={task['reminders']}")
    if task.get("url"):
        print(f"url={task['url']}")


if __name__ == "__main__":
    main()
