"""在飞书创建任务（含截止时间与提醒）。

用法：
    .venv/bin/python -m feishu_bridge.tools.create_task --summary "标题" [--description "描述"]
        [--due "2026-12-04 15:00" | "2026-12-04"] [--remind-minutes-before 30]
        [--assignee <open_id>] [--follower <open_id> ...]
        [--client_token <幂等键>]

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

from feishu_bridge.core.feishu_api import (FeishuError, api_request, fail_error,  # noqa: E402
                        get_tenant_access_token)
from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"))

TZ = ZoneInfo("Asia/Shanghai")
DEFAULT_ASSIGNEE = os.environ.get("FEISHU_OWNER_OPEN_ID", "").strip()  # 未设置时任务不设默认处理人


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


def build_task_body(summary: str, description: str = "", due: str = "",
                    remind_minutes_before=None, assignee: str = "",
                    followers=None, client_token: str = "") -> dict:
    """组装任务 v2 创建请求的 body（InputTask 字段扁平化，与现有一致）。

    - followers：关注者 open_id 列表，members 里 role="follower"（可重复）。
    - client_token：InputTask 字段（SDK 的 InputTask.client_token），
      用触发消息 id 生成时可作幂等键；同一 token 重复提交只建一个任务。
    """
    body = {"summary": summary}
    if description:
        body["description"] = description
    if due:
        body["due"] = parse_due(due)
    members = []
    if assignee:
        members.append({"id": assignee, "type": "user", "role": "assignee"})
    for follower in followers or []:
        if follower:
            members.append({"id": follower, "type": "user", "role": "follower"})
    if members:
        body["members"] = members
    if remind_minutes_before is not None:
        body["reminders"] = [{"relative_fire_minute": remind_minutes_before}]
    if client_token:
        body["client_token"] = client_token
    return body


def main() -> None:
    parser = argparse.ArgumentParser(description="在飞书创建任务")
    parser.add_argument("--summary", required=True)
    parser.add_argument("--description", default="")
    parser.add_argument("--due", default="")
    parser.add_argument("--remind-minutes-before", type=int, default=None)
    parser.add_argument("--assignee", default=DEFAULT_ASSIGNEE)
    parser.add_argument("--follower", action="append", default=[],
                        help="关注者 open_id，可重复（P2，rev3：--follower）")
    parser.add_argument("--client_token", default="",
                        help="幂等键（P2，rev3）：用触发消息 id 生成，"
                             "同一 token 重复提交只建一个任务")
    args = parser.parse_args()

    if args.remind_minutes_before is not None and not args.due:
        print("error: --remind-minutes-before requires --due (飞书要求先设截止时间才能设提醒)", file=sys.stderr)
        sys.exit(1)

    body = build_task_body(args.summary, args.description, args.due,
                           args.remind_minutes_before, args.assignee,
                           args.follower, args.client_token)

    try:
        token = get_tenant_access_token()
    except FeishuError as e:
        fail_error(e, "get tenant_access_token")
    try:
        data = api_request("POST", "/task/v2/tasks", token, "create task",
                           params={"user_id_type": "open_id"}, body=body)
    except FeishuError as e:
        fail_error(e, "create task")
    task = data["task"]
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
