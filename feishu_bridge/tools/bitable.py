"""飞书多维表格（Bitable）操作。

用法：
    .venv/bin/python -m feishu_bridge.tools.bitable parse <链接>
        解析 /base/ 或 /wiki/ 链接得 app_token / table_id。
        wiki 链接需先调 GET /wiki/v2/spaces/get_node 换成真正的 app_token。
    .venv/bin/python -m feishu_bridge.tools.bitable meta <app_token>
        列出该多维表格下的表清单。
    .venv/bin/python -m feishu_bridge.tools.bitable fields <app_token> <table_id>
        列字段（字段名、类型 id、field_id、是否主键）。
    .venv/bin/python -m feishu_bridge.tools.bitable records <app_token> <table_id>
        [--limit N] [--page-token X]
        列记录（分页；--limit 为单页 page_size，默认 20）。
    .venv/bin/python -m feishu_bridge.tools.bitable get-record <app_token> <table_id> <record_id>
    .venv/bin/python -m feishu_bridge.tools.bitable add-record <app_token> <table_id>
        --fields '{"字段名": 值}'
    .venv/bin/python -m feishu_bridge.tools.bitable update-record <app_token> <table_id> <record_id>
        --fields '{"字段名": 值}'
    .venv/bin/python -m feishu_bridge.tools.bitable delete-record <app_token> <table_id> <record_id>
        --confirm
    .venv/bin/python -m feishu_bridge.tools.bitable batch-delete <app_token> <table_id> <id1,id2>
        --confirm   （一次最多 500 条）
    .venv/bin/python -m feishu_bridge.tools.bitable create-app --name "名称"
        新建一个多维表格（测试用；返回 app_token 与默认表 id）。
    .venv/bin/python -m feishu_bridge.tools.bitable create-table <app_token> --name "表名"
        --fields '[{"field_name": "名称", "type": 1}, {"field_name": "数量", "type": 2}]'
        在已有表格应用里新建一张表（测试用）。

字段值格式（按 clawdbot-feishu 提取报告第 10 节）：
    文本="字符串"、数字=123、单选="选项"、多选=["A","B"]、
    日期时间=毫秒时间戳、人员=[{"id": "ou_xxx"}]、URL={"text": ..., "link": ...}。
字段类型 id：1 文本、2 数字、3 单选、4 多选、5 日期时间、7 复选框、
11 人员、13 电话、15 URL、17 附件、18 单向关联、19 查找引用、20 公式、
21 双向关联、22 位置、23 群组、1001 创建时间、1002 修改时间、1003 创建人、
1004 修改人、1005 自动编号。

接口路径与字段已按 .venv 里 lark-oapi SDK（bitable v1 / wiki v2）核对：
    GET  /bitable/v1/apps/:app_token/tables
    GET  /bitable/v1/apps/:app_token/tables/:table_id/fields
    GET  /bitable/v1/apps/:app_token/tables/:table_id/records
    GET  /bitable/v1/apps/:app_token/tables/:table_id/records/:record_id
    POST /bitable/v1/apps/:app_token/tables/:table_id/records
    PUT  /bitable/v1/apps/:app_token/tables/:table_id/records/:record_id
    DELETE /bitable/v1/apps/:app_token/tables/:table_id/records/:record_id
    POST /bitable/v1/apps/:app_token/tables/:table_id/records/batch_delete
    POST /bitable/v1/apps
    POST /bitable/v1/apps/:app_token/tables
    GET  /wiki/v2/spaces/get_node?token=<node_token>&obj_type=bitable

注意：没有按条件筛选/排序记录、批量新建/批量更新的接口，本脚本不假装有。
可重试错误码（按提取报告）：1254607（数据未就绪）、1255040（超时）、
1254290（限流）、1254291（写冲突），退避 350/900/1800ms，最多重试 3 次。

凭证只从 .env 读（FEISHU_APP_ID / FEISHU_APP_SECRET），不打印。
失败时打印飞书返回的 code/msg/log_id 并以非零退出；99991672 表示缺权限，
脚本会同时提示可能缺的 scope，不反复重试。
"""
import argparse
import json
import os
import re
import sys
from urllib.parse import parse_qs, urlparse

from dotenv import load_dotenv

from feishu_bridge.core.feishu_api import (BASE, FeishuError, api_request as _feishu_api_request,
                        fail_error, get_tenant_access_token)

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"))

# 可重试的飞书错误码（bitable 模块白名单，见提取报告第 22 节）
RETRY_CODES = {1254607, 1255040, 1254290, 1254291}
RETRY_BACKOFF_MS = [350, 900, 1800]

# 各操作可能需要的权限（99991672 时如实提示，不猜测其它 scope）
SCOPE_HINTS = {
    "parse": "wiki:wiki:readonly（仅 wiki 链接解析需要）",
    "meta": "bitable:app:readonly 或 bitable:app",
    "fields": "bitable:app:readonly 或 bitable:app",
    "records": "bitable:app:readonly 或 bitable:app",
    "get-record": "bitable:app:readonly 或 bitable:app",
    "add-record": "bitable:app",
    "update-record": "bitable:app",
    "delete-record": "bitable:app",
    "batch-delete": "bitable:app",
    "create-app": "bitable:app",
    "create-table": "bitable:app",
}


def api_request(method: str, path: str, token: str, action: str,
                scope_hint: str = "", params=None, body=None) -> dict:
    """feishu_api.api_request 的薄封装：只对 bitable 白名单码按
    350/900/1800ms 退避（最多 3 次），失败时按统一格式打印并退出。"""
    try:
        return _feishu_api_request(method, path, token, action,
                                   scope_hint=scope_hint, params=params,
                                   body=body, retry_codes=RETRY_CODES,
                                   max_retries=len(RETRY_BACKOFF_MS),
                                   backoff_ms=RETRY_BACKOFF_MS)
    except FeishuError as e:
        fail_error(e, action, scope_hint)


def parse_fields_arg(raw: str) -> dict:
    try:
        fields = json.loads(raw)
    except json.JSONDecodeError as e:
        print(f"invalid --fields JSON: {e}", file=sys.stderr)
        sys.exit(1)
    if not isinstance(fields, dict):
        print("invalid --fields: must be a JSON object like '{\"字段名\": 值}'",
              file=sys.stderr)
        sys.exit(1)
    return fields


def cmd_parse(args, token: str) -> None:
    link = args.link.strip()
    parsed = urlparse(link)
    path = parsed.path.rstrip("/")
    query = parse_qs(parsed.query)

    base_m = re.search(r"/base/([A-Za-z0-9]+)", path)
    if base_m:
        app_token = base_m.group(1)
        table_id = query.get("table", [None])[0]
        print(f"app_token={app_token}")
        print(f"table_id={table_id or ''}")
        if not table_id:
            print("note: 链接里没有 table 参数（只有 app_token），"
                  "可用 `meta <app_token>` 列出表清单再选 table_id")
        return

    wiki_m = re.search(r"/wiki/([A-Za-z0-9]+)", path)
    if wiki_m:
        node_token = wiki_m.group(1)
        # wiki.space.getNode：GET /wiki/v2/spaces/get_node
        data = api_request(
            "GET", "/wiki/v2/spaces/get_node", token, "wiki get_node",
            scope_hint=SCOPE_HINTS["parse"],
            params={"token": node_token, "obj_type": "bitable"},
        )
        node = data.get("node") or {}
        print(f"node_token={node_token}")
        print(f"obj_type={node.get('obj_type')}")
        print(f"app_token={node.get('obj_token')}")
        print(f"title={node.get('title')}")
        if node.get("obj_type") != "bitable":
            print("note: 该 wiki 节点不是多维表格（obj_type 不是 bitable），"
                  "换回的 obj_token 不是 app_token", file=sys.stderr)
        else:
            print("note: wiki 链接本身不含 table_id，"
                  "可用 `meta <app_token>` 列出表清单再选 table_id")
        return

    print(f"cannot parse link: {link!r}（仅支持 /base/ 或 /wiki/ 链接）",
          file=sys.stderr)
    sys.exit(1)


def cmd_meta(args, token: str) -> None:
    data = api_request(
        "GET", f"/bitable/v1/apps/{args.app_token}/tables", token,
        "list tables", scope_hint=SCOPE_HINTS["meta"],
        params={"page_size": 100},
    )
    items = data.get("items") or []
    print(f"total={data.get('total')} app_token={args.app_token}")
    for t in items:
        print(f"table_id={t.get('table_id')} name={t.get('name')} "
              f"revision={t.get('revision')}")


def cmd_fields(args, token: str) -> None:
    data = api_request(
        "GET",
        f"/bitable/v1/apps/{args.app_token}/tables/{args.table_id}/fields",
        token, "list fields", scope_hint=SCOPE_HINTS["fields"],
        params={"page_size": 100},
    )
    items = data.get("items") or []
    print(f"total={data.get('total')} table_id={args.table_id}")
    for f in items:
        print(f"field_id={f.get('field_id')} field_name={f.get('field_name')} "
              f"type={f.get('type')} ui_type={f.get('ui_type')} "
              f"is_primary={f.get('is_primary')}")


def cmd_records(args, token: str) -> None:
    params = {"page_size": args.limit, "user_id_type": "open_id"}
    if args.page_token:
        params["page_token"] = args.page_token
    data = api_request(
        "GET",
        f"/bitable/v1/apps/{args.app_token}/tables/{args.table_id}/records",
        token, "list records", scope_hint=SCOPE_HINTS["records"],
        params=params,
    )
    items = data.get("items") or []
    print(f"total={data.get('total')} returned={len(items)} "
          f"has_more={data.get('has_more')} "
          f"page_token={data.get('page_token') or ''}")
    for r in items:
        print(f"record_id={r.get('record_id')} "
              f"fields={json.dumps(r.get('fields') or {}, ensure_ascii=False)}")


def cmd_get_record(args, token: str) -> None:
    data = api_request(
        "GET",
        f"/bitable/v1/apps/{args.app_token}/tables/{args.table_id}/records/{args.record_id}",
        token, "get record", scope_hint=SCOPE_HINTS["get-record"],
        params={"user_id_type": "open_id"},
    )
    rec = data.get("record") or {}
    print(f"record_id={rec.get('record_id')}")
    print(f"fields={json.dumps(rec.get('fields') or {}, ensure_ascii=False)}")
    print(f"created_time={rec.get('created_time')} "
          f"last_modified_time={rec.get('last_modified_time')}")
    if rec.get("record_url"):
        print(f"record_url={rec['record_url']}")


def cmd_add_record(args, token: str) -> None:
    fields = parse_fields_arg(args.fields)
    data = api_request(
        "POST",
        f"/bitable/v1/apps/{args.app_token}/tables/{args.table_id}/records",
        token, "create record", scope_hint=SCOPE_HINTS["add-record"],
        params={"user_id_type": "open_id"},
        body={"fields": fields},
    )
    rec = data.get("record") or {}
    print(f"record_id={rec.get('record_id')}")
    print(f"fields={json.dumps(rec.get('fields') or {}, ensure_ascii=False)}")
    if rec.get("record_url"):
        print(f"record_url={rec['record_url']}")


def cmd_update_record(args, token: str) -> None:
    fields = parse_fields_arg(args.fields)
    data = api_request(
        "PUT",
        f"/bitable/v1/apps/{args.app_token}/tables/{args.table_id}/records/{args.record_id}",
        token, "update record", scope_hint=SCOPE_HINTS["update-record"],
        params={"user_id_type": "open_id"},
        body={"fields": fields},
    )
    rec = data.get("record") or {}
    print(f"record_id={rec.get('record_id')}")
    print(f"fields={json.dumps(rec.get('fields') or {}, ensure_ascii=False)}")


def cmd_delete_record(args, token: str) -> None:
    if not args.confirm:
        print("refusing to delete record without --confirm", file=sys.stderr)
        sys.exit(1)
    api_request(
        "DELETE",
        f"/bitable/v1/apps/{args.app_token}/tables/{args.table_id}/records/{args.record_id}",
        token, "delete record", scope_hint=SCOPE_HINTS["delete-record"],
    )
    print(f"deleted record_id={args.record_id}")


def cmd_batch_delete(args, token: str) -> None:
    if not args.confirm:
        print("refusing to batch-delete records without --confirm", file=sys.stderr)
        sys.exit(1)
    ids = [i.strip() for i in args.ids.split(",") if i.strip()]
    if not ids:
        print("no record ids given", file=sys.stderr)
        sys.exit(1)
    if len(ids) > 500:
        print(f"too many record ids: {len(ids)} (max 500)", file=sys.stderr)
        sys.exit(1)
    api_request(
        "POST",
        f"/bitable/v1/apps/{args.app_token}/tables/{args.table_id}/records/batch_delete",
        token, "batch delete records", scope_hint=SCOPE_HINTS["batch-delete"],
        body={"records": ids},
    )
    print(f"deleted {len(ids)} record(s): {','.join(ids)}")


def cmd_create_app(args, token: str) -> None:
    data = api_request(
        "POST", "/bitable/v1/apps", token, "create app",
        scope_hint=SCOPE_HINTS["create-app"],
        body={"name": args.name, "time_zone": "Asia/Shanghai"},
    )
    app = data.get("app") or {}
    print(f"app_token={app.get('app_token')}")
    print(f"name={app.get('name')}")
    print(f"default_table_id={app.get('default_table_id')}")
    if app.get("url"):
        print(f"url={app['url']}")


def cmd_create_table(args, token: str) -> None:
    try:
        fields = json.loads(args.fields) if args.fields else []
    except json.JSONDecodeError as e:
        print(f"invalid --fields JSON: {e}", file=sys.stderr)
        sys.exit(1)
    if not isinstance(fields, list) or not all(
            isinstance(f, dict) and "field_name" in f and "type" in f
            for f in fields):
        print("invalid --fields: must be a JSON list like "
              "'[{\"field_name\": \"名称\", \"type\": 1}]'", file=sys.stderr)
        sys.exit(1)
    data = api_request(
        "POST", f"/bitable/v1/apps/{args.app_token}/tables", token,
        "create table", scope_hint=SCOPE_HINTS["create-table"],
        body={"table": {"name": args.name, "fields": fields}},
    )
    # 创建表接口的返回体 data 里直接是 table_id（无 "table" 包装、也无 name）：
    # {"table_id": ..., "default_view_id": ..., "field_id_list": [...]}
    print(f"table_id={data.get('table_id')}")
    print(f"name={args.name}")


def main() -> None:
    parser = argparse.ArgumentParser(description="飞书多维表格操作")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("parse", help="解析 /base/ 或 /wiki/ 链接")
    p.add_argument("link")
    p.set_defaults(func=cmd_parse)

    p = sub.add_parser("meta", help="列出表清单")
    p.add_argument("app_token")
    p.set_defaults(func=cmd_meta)

    p = sub.add_parser("fields", help="列字段")
    p.add_argument("app_token")
    p.add_argument("table_id")
    p.set_defaults(func=cmd_fields)

    p = sub.add_parser("records", help="列记录（分页）")
    p.add_argument("app_token")
    p.add_argument("table_id")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--page-token", default="")
    p.set_defaults(func=cmd_records)

    p = sub.add_parser("get-record", help="查单条记录")
    p.add_argument("app_token")
    p.add_argument("table_id")
    p.add_argument("record_id")
    p.set_defaults(func=cmd_get_record)

    p = sub.add_parser("add-record", help="创建记录")
    p.add_argument("app_token")
    p.add_argument("table_id")
    p.add_argument("--fields", required=True, help="JSON 对象，如 '{\"名称\": \"a\"}'")
    p.set_defaults(func=cmd_add_record)

    p = sub.add_parser("update-record", help="更新记录")
    p.add_argument("app_token")
    p.add_argument("table_id")
    p.add_argument("record_id")
    p.add_argument("--fields", required=True, help="JSON 对象，如 '{\"数量\": 2}'")
    p.set_defaults(func=cmd_update_record)

    p = sub.add_parser("delete-record", help="删除单条记录（需 --confirm）")
    p.add_argument("app_token")
    p.add_argument("table_id")
    p.add_argument("record_id")
    p.add_argument("--confirm", action="store_true")
    p.set_defaults(func=cmd_delete_record)

    p = sub.add_parser("batch-delete", help="批量删除记录（≤500，需 --confirm）")
    p.add_argument("app_token")
    p.add_argument("table_id")
    p.add_argument("ids", help="逗号分隔的 record_id 列表")
    p.add_argument("--confirm", action="store_true")
    p.set_defaults(func=cmd_batch_delete)

    p = sub.add_parser("create-app", help="新建多维表格（测试用）")
    p.add_argument("--name", required=True)
    p.set_defaults(func=cmd_create_app)

    p = sub.add_parser("create-table", help="在应用里新建一张表（测试用）")
    p.add_argument("app_token")
    p.add_argument("--name", required=True)
    p.add_argument("--fields", default="",
                   help="JSON 列表，如 '[{\"field_name\": \"名称\", \"type\": 1}]'")
    p.set_defaults(func=cmd_create_table)

    args = parser.parse_args()
    try:
        token = get_tenant_access_token()
    except FeishuError as e:
        fail_error(e, "get tenant_access_token")
    args.func(args, token)


if __name__ == "__main__":
    main()
