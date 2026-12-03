"""飞书消息转发工具：转发单条消息、合并转发多条消息、撤回消息。

用法：
    .venv/bin/python forward.py forward <message_id>
        [--receive-id <id>] [--receive-id-type chat_id|open_id|user_id|union_id]
        [--uuid <uuid>]
    .venv/bin/python forward.py merge-forward <message_id> [<message_id> ...]
        [--receive-id <id>] [--receive-id-type chat_id|open_id|user_id|union_id]
        [--uuid <uuid>]
    .venv/bin/python forward.py get <message_id>
    .venv/bin/python forward.py recall <message_id>

接口（已按飞书开放平台文档与 lark-oapi SDK 1.9.0 核对，
im v1 Message 资源）：
    转发单条    POST /im/v1/messages/:message_id/forward
                     ?receive_id_type=chat_id
                     body {"receive_id": "<chat_id 或 open_id 等>"}
                     响应 data.message_id 为转发后产生的新消息 id。
                     receive_id_type 与 receive_id 的对应关系：
                     chat_id → 群聊/私聊会话 id（oc_...）；
                     open_id → 用户 open_id（ou_...，发到与该用户
                     的私聊）；user_id / union_id 同理。
                     uuid 为可选幂等键，不传时本脚本每次生成新的
                     uuid4；同一 uuid 重复调用不会重复转发。
    合并转发    POST /im/v1/messages/merge_forward
                     ?receive_id_type=chat_id
                     body {"receive_id": "...",
                           "message_id_list": ["om_...", "om_..."]}
                     响应 data.message.message_id 为合并转发后产生
                     的新消息 id；data.invalid_message_id_list 列出
                     无法转发的原消息 id（如已被撤回/无权查看）。
                     注意：合并转发只接受 tenant_access_token
                     （SDK 标注 token_types={TENANT}）。
    读单条消息  GET  /im/v1/messages/:message_id
    撤回消息    DELETE /im/v1/messages/:message_id
                     （清理测试转发用；只能撤回机器人自己发的消息，
                     需 im:message:recall 权限）

权限：im:message（收发消息）、im:message:recall（撤回）。
凭证只从 .env 读（FEISHU_APP_ID / FEISHU_APP_SECRET），不打印。
失败时打印飞书返回的 code/msg/log_id 并以非零退出；若报
99991672，把缺的权限名如实记下来，不反复重试。

网关侧的转发处理规则（参考 clawdbot-feishu，本脚本不改网关，只记录）：
收到转发/合并转发消息时，网关应先调 getMessage 取完整内容，
再挂 1.5 秒定时器才以合成 text 事件重新走处理（新 message_id
后缀 :forwarded-flush:）；parentId 指向该转发消息的跟随消息会
与之合并（内容用 "\\n\\n---\\n\\n" 连接），并用
recentForwardedCompanionReplies 标记去重，避免父子各回一次；
引用回复合并靠 parent_id 关系，不靠时间窗。
"""
import argparse
import json
import os
import sys
import uuid

import requests
from dotenv import load_dotenv

load_dotenv()

BASE = "https://open.feishu.cn/open-apis"
DEFAULT_CHAT_ID = os.environ.get("FEISHU_DM_CHAT_ID", "").strip()  # 未设置时须显式传 --receive-id


def fail(data: dict, what: str) -> None:
    code = data.get("code")
    print(
        f"{what} failed: code={code} msg={data.get('msg')} log_id={data.get('log_id')}",
        file=sys.stderr,
    )
    if code == 99991672:
        violations = (data.get("error") or {}).get("permission_violations") or []
        for v in violations:
            print(f"  缺少权限: {v.get('permission')} ({v.get('type')})", file=sys.stderr)
        if not violations:
            print("  缺少权限：飞书未在返回中指明具体权限名，"
                  "请在飞书开放平台后台核对应用权限。", file=sys.stderr)
    sys.exit(1)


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
        fail(data, "get tenant_access_token")
    return data["tenant_access_token"]


def api(headers: dict, method: str, url: str, params: dict | None = None,
        payload: dict | None = None, what: str = "api call") -> dict:
    resp = requests.request(method, url, headers=headers, params=params,
                            json=payload, timeout=60)
    data = resp.json()
    if data.get("code") != 0:
        fail(data, what)
    return data


def print_message(msg: dict) -> None:
    print(f"message_id={msg.get('message_id')}")
    for key in ("chat_id", "msg_type", "root_id", "parent_id",
                "create_time", "message_app_link"):
        if msg.get(key) is not None:
            print(f"  {key}={msg.get(key)}")
    body = msg.get("body") or {}
    if body.get("content"):
        print(f"  content={body.get('content')[:300]}")


def main() -> None:
    parser = argparse.ArgumentParser(description="飞书消息转发工具")
    sub = parser.add_subparsers(dest="action", required=True)

    p_fwd = sub.add_parser("forward", help="转发单条消息")
    p_fwd.add_argument("message_id")
    p_fwd.add_argument("--receive-id", default=DEFAULT_CHAT_ID,
                       help="接收方 id，默认取 FEISHU_DM_CHAT_ID 对应的私聊")
    p_fwd.add_argument("--receive-id-type", default="chat_id",
                       choices=["chat_id", "open_id", "user_id", "union_id"])
    p_fwd.add_argument("--uuid", default="",
                       help="幂等键，不传则每次生成新的 uuid4")

    p_merge = sub.add_parser("merge-forward", help="合并转发多条消息")
    p_merge.add_argument("message_ids", nargs="+")
    p_merge.add_argument("--receive-id", default=DEFAULT_CHAT_ID,
                         help="接收方 id，默认取 FEISHU_DM_CHAT_ID 对应的私聊")
    p_merge.add_argument("--receive-id-type", default="chat_id",
                         choices=["chat_id", "open_id", "user_id", "union_id"])
    p_merge.add_argument("--uuid", default="",
                         help="幂等键，不传则每次生成新的 uuid4")

    p_get = sub.add_parser("get", help="读单条消息（核对转发结果用）")
    p_get.add_argument("message_id")

    p_recall = sub.add_parser("recall", help="撤回一条消息（清理测试转发用）")
    p_recall.add_argument("message_id")

    args = parser.parse_args()
    if args.action in ("forward", "merge-forward") and not args.receive_id:
        print("error: 未指定接收方：传 --receive-id，或在 .env 里设 FEISHU_DM_CHAT_ID。",
              file=sys.stderr)
        sys.exit(1)
    token = get_tenant_access_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json; charset=utf-8",
    }

    if args.action == "forward":
        params = {
            "receive_id_type": args.receive_id_type,
            "uuid": args.uuid or str(uuid.uuid4()),
        }
        data = api(headers, "POST",
                   f"{BASE}/im/v1/messages/{args.message_id}/forward",
                   params=params, payload={"receive_id": args.receive_id},
                   what="forward message")
        body = data.get("data") or {}
        print("forwarded:")
        print_message(body)
        if body.get("message_id"):
            print(f"新消息链接见飞书私聊；message_id={body['message_id']}")

    elif args.action == "merge-forward":
        params = {
            "receive_id_type": args.receive_id_type,
            "uuid": args.uuid or str(uuid.uuid4()),
        }
        data = api(headers, "POST", f"{BASE}/im/v1/messages/merge_forward",
                   params=params,
                   payload={"receive_id": args.receive_id,
                            "message_id_list": args.message_ids},
                   what="merge forward messages")
        body = data.get("data") or {}
        msg = body.get("message") or {}
        print("merge-forwarded:")
        print_message(msg)
        invalid = body.get("invalid_message_id_list") or []
        if invalid:
            print(f"无法转发的原消息: {invalid}", file=sys.stderr)

    elif args.action == "get":
        data = api(headers, "GET",
                   f"{BASE}/im/v1/messages/{args.message_id}",
                   what="get message")
        msg = (data.get("data") or {}).get("items") or []
        if isinstance(msg, list):
            msg = msg[0] if msg else {}
        if isinstance(msg, dict) and msg:
            print_message(msg)
        else:
            print(json.dumps(data.get("data"), ensure_ascii=False, indent=2))

    elif args.action == "recall":
        api(headers, "DELETE",
            f"{BASE}/im/v1/messages/{args.message_id}",
            what="recall message")
        print(f"recalled message_id={args.message_id}")


if __name__ == "__main__":
    main()
