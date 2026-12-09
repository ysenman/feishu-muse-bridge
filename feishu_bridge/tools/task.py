"""飞书任务的查 / 改 / 删 / 完成 / 重开、列出我的任务、子任务创建。

用法：
    .venv/bin/python -m feishu_bridge.tools.task get <task_guid>
    .venv/bin/python -m feishu_bridge.tools.task list [--limit N] [--assignee <open_id>]
    .venv/bin/python -m feishu_bridge.tools.task update <task_guid> --summary "新标题"
        [--due "YYYY-MM-DD HH:MM"] [--description "描述"]
    .venv/bin/python -m feishu_bridge.tools.task complete <task_guid>
    .venv/bin/python -m feishu_bridge.tools.task reopen <task_guid>
    .venv/bin/python -m feishu_bridge.tools.task delete <task_guid> --confirm
    .venv/bin/python -m feishu_bridge.tools.task subtask <parent_guid> --summary "子任务标题"
        [--due "YYYY-MM-DD HH:MM"]
    .venv/bin/python -m feishu_bridge.tools.task create --summary "标题" [--description "描述"]
        [--due "2026-12-04 15:00"] [--remind-minutes-before 30]
        [--assignee <open_id>]

- list：按 assignee 服务端筛选走 POST /task/v2/tasks/search
  （body.filter.assignee_ids=[open_id]，需 task:task:read 权限），
  再对每个命中逐条 GET /task/v2/tasks/:guid 取详情，翻页取到 --limit 条为止。
  但 search 接口只认 user_access_token（lark-oapi SDK 标注 token_types={USER}）：
  用 tenant token 调即使 task:task:read 已开通也会报 99991672（2026-12-03 重测实测）。
  因此 list 只有在环境变量 FEISHU_USER_ACCESS_TOKEN 已设置时才走 search，
  否则回退到 GET /task/v2/tasks（tenant token 下实测返回空列表，如实返回，
  见 cmd_list 里的 note）。GET 列表接口本身没有按用户筛选的参数，
  回退路径取回后在本地按成员/创建者的 open_id 筛选，不要说成服务端筛选。
- complete / reopen：按飞书 task v2 的约定，用 PATCH 改 completed_at 实现——
  完成时 completed_at=当前毫秒时间戳，重开时 completed_at=0。
  （飞书文档：创建任务时 completed_at 填 0 为未完成、填具体时间戳为已完成；
  更新接口用 update_fields 指明要改的字段。）
- update：PATCH /task/v2/tasks/:guid，body 为
  {"task": {...}, "update_fields": [...]}，update_fields 与传入的字段一一对应。
- delete / complete / reopen / update 均走 task:task:write；
  get / list 走 task:task:read；subtask 走创建子任务接口
  POST /task/v2/tasks/:guid/subtasks。
- create 不另写一套：直接调同目录 create_task.py 的 CLI（subprocess，
  参数原样透传，退出码与输出原样透传），创建逻辑以 create_task.py 为准。
  提醒字段沿用 create_task.py 已验证的写法：
  reminders=[{"relative_fire_minute": int}]，且提醒必须先设 due。
  注意：提醒字段是我们按 task v2 API 文档自己实现的，clawdbot 代码里没有；
  任务可见性（仅 assignee 可见）是飞书服务端行为，本脚本不做代码校验。

接口路径与字段已按 .venv 里 lark-oapi SDK（task v2）核对：
    GET    /task/v2/tasks/:task_guid
    GET    /task/v2/tasks?page_size=&page_token=&completed=&user_id_type=open_id
    PATCH  /task/v2/tasks/:task_guid
    DELETE /task/v2/tasks/:task_guid
    POST   /task/v2/tasks/:task_guid/subtasks
    POST   /task/v2/tasks（创建，见 create_task.py）

凭证只从 .env 读（FEISHU_APP_ID / FEISHU_APP_SECRET），不打印。
失败时打印飞书返回的 code/msg/log_id 并以非零退出；99991672 表示缺权限，
脚本会同时提示可能缺的 scope，不反复重试。
"""
import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

# 复用 create_task.py 的 due 解析（同一目录；只 import，不执行其 main）
from feishu_bridge.tools import create_task  # noqa: E402
from feishu_bridge.core.feishu_api import FeishuError, api_request as _feishu_api_request
from feishu_bridge.core.feishu_api import fail_error, get_tenant_access_token

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"))

BASE = "https://open.feishu.cn/open-apis"
TZ = ZoneInfo("Asia/Shanghai")
DEFAULT_USER = os.environ.get("FEISHU_OWNER_OPEN_ID", "").strip()  # 未设置时子任务不设默认处理人


def api_request(method: str, path: str, token: str, action: str,
                scope_hint: str = "", params=None, body=None) -> dict:
    """feishu_api.api_request 的薄封装：失败时按统一格式打印并退出（原 CLI 行为）。"""
    try:
        return _feishu_api_request(method, path, token, action,
                                   scope_hint=scope_hint, params=params,
                                   body=body)
    except FeishuError as e:
        fail_error(e, action, scope_hint)


def is_completed(task: dict) -> bool:
    # 飞书 task v2 的时间戳常以字符串返回（如 "0" / "1675742789470"），
    # "0" 是字符串真值，必须先转 int 再判断，否则会把未完成误判为已完成。
    try:
        return int(task.get("completed_at") or 0) != 0
    except (TypeError, ValueError):
        return False


def fmt_due(task: dict) -> str:
    due = task.get("due") or {}
    ts = due.get("timestamp")
    if not ts:
        return "-"
    dt = datetime.fromtimestamp(int(ts) / 1000, tz=TZ)
    fmt = "%Y-%m-%d" if due.get("is_all_day") else "%Y-%m-%d %H:%M"
    return dt.strftime(fmt) + (" (all-day)" if due.get("is_all_day") else "")


def fmt_task_line(task: dict) -> str:
    status = "completed" if is_completed(task) else "open"
    members = ",".join(
        (m.get("id") or "") for m in (task.get("members") or []))
    return (f"guid={task.get('guid')} summary={task.get('summary')} "
            f"status={status} due={fmt_due(task)} "
            f"members={members} url={task.get('url') or ''}")


def print_task(task: dict) -> None:
    print(f"guid={task.get('guid')}")
    print(f"summary={task.get('summary')}")
    print(f"status={'completed' if is_completed(task) else 'open'}")
    if is_completed(task):
        print(f"completed_at={task['completed_at']}")
    print(f"due={fmt_due(task)}")
    if task.get("description"):
        print(f"description={task['description']}")
    if task.get("members"):
        print(f"members={json.dumps(task['members'], ensure_ascii=False)}")
    if task.get("creator"):
        print(f"creator={json.dumps(task['creator'], ensure_ascii=False)}")
    if task.get("reminders"):
        print(f"reminders={json.dumps(task['reminders'], ensure_ascii=False)}")
    if task.get("parent_task_guid"):
        print(f"parent_task_guid={task['parent_task_guid']}")
    if task.get("subtask_count") is not None:
        print(f"subtask_count={task['subtask_count']}")
    if task.get("url"):
        print(f"url={task['url']}")


def cmd_get(args, token: str) -> None:
    data = api_request(
        "GET", f"/task/v2/tasks/{args.task_guid}", token, "get task",
        scope_hint="task:task:read", params={"user_id_type": "open_id"},
    )
    print_task(data.get("task") or {})


def cmd_list(args, token: str) -> None:
    """list：有 FEISHU_USER_ACCESS_TOKEN 时走 search 服务端筛选，否则回退 GET 列表。

    search 只认 user_access_token（SDK 标注 token_types={USER}），tenant token
    即使已开通 task:task:read 也会报 99991672；回退的 GET 接口在 tenant token 下
    实测返回空列表，如实返回，不编造。
    """
    limit = args.limit
    user_token = os.environ.get("FEISHU_USER_ACCESS_TOKEN", "").strip()
    if user_token:
        print("使用 FEISHU_USER_ACCESS_TOKEN 走 search 服务端筛选。",
              file=sys.stderr)
        matched = []
        page_token = ""
        fetched = 0
        while len(matched) < limit:
            params = {"page_size": 50, "user_id_type": "open_id"}
            if page_token:
                params["page_token"] = page_token
            data = api_request(
                "POST", "/task/v2/tasks/search", user_token, "search tasks",
                scope_hint="task:task:read", params=params,
                body={"filter": {"assignee_ids": [args.assignee]}},
            )
            items = data.get("items") or []
            fetched += len(items)
            for item in items:
                guid = item.get("id") or ""
                if not guid:
                    continue
                detail = api_request(
                    "GET", f"/task/v2/tasks/{guid}", user_token, "get task",
                    scope_hint="task:task:read",
                    params={"user_id_type": "open_id"},
                )
                task = detail.get("task") or {}
                if task:
                    matched.append(task)
                if len(matched) >= limit:
                    break
            if not data.get("has_more"):
                break
            page_token = data.get("page_token") or ""
            if not page_token:
                break
        print(f"matched={len(matched)} fetched={fetched} "
              f"assignee={args.assignee}")
        for t in matched:
            print(fmt_task_line(t))
        return
    # 回退：GET /task/v2/tasks，取回后按 open_id 本地筛选，翻页到 limit 为止。
    matched = []
    page_token = ""
    fetched = 0
    while len(matched) < limit:
        params = {"page_size": 50, "user_id_type": "open_id"}
        if page_token:
            params["page_token"] = page_token
        data = api_request(
            "GET", "/task/v2/tasks", token, "list tasks",
            scope_hint="task:task:read", params=params,
        )
        items = data.get("items") or []
        fetched += len(items)
        for t in items:
            ids = {(m.get("id") or "") for m in (t.get("members") or [])}
            creator_id = (t.get("creator") or {}).get("id") or ""
            if args.assignee in ids or args.assignee == creator_id:
                matched.append(t)
                if len(matched) >= limit:
                    break
        if not data.get("has_more"):
            break
        page_token = data.get("page_token") or ""
        if not page_token:
            break
    print(f"matched={len(matched)} fetched={fetched} assignee={args.assignee}")
    if not matched:
        print("note: GET /task/v2/tasks 在 tenant_access_token 下返回空列表；"
              "按 assignee 服务端筛选需 POST /task/v2/tasks/search，"
              "该接口只认 user_access_token（需设 FEISHU_USER_ACCESS_TOKEN）")
    for t in matched:
        print(fmt_task_line(t))


def cmd_update(args, token: str) -> None:
    task = {}
    update_fields = []
    if args.summary is not None:
        task["summary"] = args.summary
        update_fields.append("summary")
    if args.description is not None:
        task["description"] = args.description
        update_fields.append("description")
    if args.due:
        task["due"] = create_task.parse_due(args.due)
        update_fields.append("due")
    if not update_fields:
        print("nothing to update: pass --summary / --due / --description",
              file=sys.stderr)
        sys.exit(1)
    data = api_request(
        "PATCH", f"/task/v2/tasks/{args.task_guid}", token, "update task",
        scope_hint="task:task:write", params={"user_id_type": "open_id"},
        body={"task": task, "update_fields": update_fields},
    )
    print_task(data.get("task") or {})


def cmd_complete(args, token: str, complete: bool) -> None:
    action = "complete task" if complete else "reopen task"
    completed_at = int(time.time() * 1000) if complete else 0
    data = api_request(
        "PATCH", f"/task/v2/tasks/{args.task_guid}", token, action,
        scope_hint="task:task:write", params={"user_id_type": "open_id"},
        body={"task": {"completed_at": completed_at},
              "update_fields": ["completed_at"]},
    )
    task = data.get("task") or {}
    print_task(task)
    print(f"result={'completed' if is_completed(task) else 'open'}")


def cmd_delete(args, token: str) -> None:
    if not args.confirm:
        print("refusing to delete task without --confirm", file=sys.stderr)
        sys.exit(1)
    api_request(
        "DELETE", f"/task/v2/tasks/{args.task_guid}", token, "delete task",
        scope_hint="task:task:write",
    )
    print(f"deleted task_guid={args.task_guid}")


def cmd_subtask(args, token: str) -> None:
    body = {"summary": args.summary}
    if args.due:
        body["due"] = create_task.parse_due(args.due)
    if DEFAULT_USER:
        body["members"] = [{"id": DEFAULT_USER, "type": "user", "role": "assignee"}]
    else:
        print("提示：未设置 FEISHU_OWNER_OPEN_ID，子任务不设处理人。", file=sys.stderr)
    data = api_request(
        "POST", f"/task/v2/tasks/{args.parent_guid}/subtasks", token,
        "create subtask", scope_hint="task:task:write",
        params={"user_id_type": "open_id"}, body=body,
    )
    # 注意：创建子任务接口返回 data.subtask，不是 data.task（与创建/更新任务不同）
    print_task(data.get("subtask") or data.get("task") or {})


_BRIDGE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _subprocess_env():
    """子进程环境：PYTHONPATH 指向桥根（-m 形式解析包用），其余继承当前环境。"""
    env = dict(os.environ)
    env["PYTHONPATH"] = _BRIDGE_ROOT + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    return env


def cmd_create(args, _token: str) -> None:
    """不另写创建逻辑：调同目录 create_task.py 的 CLI，参数与输出原样透传。"""
    cmd = [sys.executable, "-m", "feishu_bridge.tools.create_task",
           "--summary", args.summary]
    if args.description:
        cmd += ["--description", args.description]
    if args.due:
        cmd += ["--due", args.due]
    if args.remind_minutes_before is not None:
        cmd += ["--remind-minutes-before", str(args.remind_minutes_before)]
    if args.assignee:
        cmd += ["--assignee", args.assignee]
    proc = subprocess.run(cmd, env=_subprocess_env())
    sys.exit(proc.returncode)


def main() -> None:
    parser = argparse.ArgumentParser(description="飞书任务操作")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("get", help="查任务详情")
    p.add_argument("task_guid")
    p.set_defaults(func=lambda a, t: cmd_get(a, t))

    p = sub.add_parser("list", help="列出我的任务（按 open_id 本地筛选）")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--assignee", default=DEFAULT_USER)
    p.set_defaults(func=lambda a, t: cmd_list(a, t))

    p = sub.add_parser("update", help="改标题/截止/描述")
    p.add_argument("task_guid")
    p.add_argument("--summary", default=None)
    p.add_argument("--due", default="")
    p.add_argument("--description", default=None)
    p.set_defaults(func=lambda a, t: cmd_update(a, t))

    p = sub.add_parser("complete", help="完成任务")
    p.add_argument("task_guid")
    p.set_defaults(func=lambda a, t: cmd_complete(a, t, True))

    p = sub.add_parser("reopen", help="重开已完成任务")
    p.add_argument("task_guid")
    p.set_defaults(func=lambda a, t: cmd_complete(a, t, False))

    p = sub.add_parser("delete", help="删除任务（需 --confirm）")
    p.add_argument("task_guid")
    p.add_argument("--confirm", action="store_true")
    p.set_defaults(func=lambda a, t: cmd_delete(a, t))

    p = sub.add_parser("subtask", help="在任务下建子任务")
    p.add_argument("parent_guid")
    p.add_argument("--summary", required=True)
    p.add_argument("--due", default="")
    p.set_defaults(func=lambda a, t: cmd_subtask(a, t))

    p = sub.add_parser("create", help="创建任务（复用 create_task.py）")
    p.add_argument("--summary", required=True)
    p.add_argument("--description", default="")
    p.add_argument("--due", default="")
    p.add_argument("--remind-minutes-before", type=int, default=None)
    p.add_argument("--assignee", default=DEFAULT_USER)
    p.set_defaults(func=lambda a, t: cmd_create(a, t))

    args = parser.parse_args()
    try:
        token = get_tenant_access_token()
    except FeishuError as e:
        fail_error(e, "get tenant_access_token")
    args.func(args, token)


if __name__ == "__main__":
    main()
