"""飞书群聊工具与群公告。

用法（公告）：
    .venv/bin/python chat.py announcement get <chat_id>
    .venv/bin/python chat.py announcement info <chat_id>
    .venv/bin/python chat.py announcement list <chat_id> [--page-size N]
    .venv/bin/python chat.py announcement block <chat_id> <block_id>
    .venv/bin/python chat.py announcement write <chat_id> --content "文本"
    .venv/bin/python chat.py announcement append <chat_id> --content "文本"
    .venv/bin/python chat.py announcement update-block <chat_id> <block_id> --content "新文本"

用法（群管理）：
    .venv/bin/python chat.py create --name "群名" [--user <open_id> ...]
        [--description "描述"]
    .venv/bin/python chat.py add-members <chat_id> <open_id> [...]
    .venv/bin/python chat.py check <chat_id>
    .venv/bin/python chat.py info <chat_id>
    .venv/bin/python chat.py members <chat_id>
    .venv/bin/python chat.py session --name "群名" --user <open_id>
        [--greeting "问候语"] [--description "描述"]
    .venv/bin/python chat.py delete <chat_id> --confirm

规则（已按 lark-oapi SDK 核对，参考 clawdbot-feishu）：
  - 公告分两种格式，先调 docx 接口取 announcement_type 再分流：
    GET /docx/v1/chats/:chat_id/announcement
    （返回 revision_id / announcement_type / owner_id 等）。
  - "doc"（旧格式）：内容走 im 接口读/写：
    GET  /im/v1/chats/:chat_id/announcement（返回 content + revision）
    PATCH /im/v1/chats/:chat_id/announcement
    {"revision": "<im 接口返回的 revision>", "requests": ["<内容>"]}，
    失败时回退 {"content": ..., "revision": ...}（clawdbot 同款兼容写法）。
  - "docx"（新格式）：内容是一组文档块，走 docx 块接口：
    GET   /docx/v1/chats/:chat_id/announcement/blocks（列顶层块）
    GET   /docx/v1/chats/:chat_id/announcement/blocks/:block_id（取单个块）
    POST  /docx/v1/chats/:chat_id/announcement/blocks/:block_id/children
          {"children": [{"block_type": 2, "text": {"elements":
          [{"text_run": {"content": ...}}]}}]}（追加文本块）
    PATCH /docx/v1/chats/:chat_id/announcement/blocks/batch_update
          ?revision_id=<docx info 的 revision_id>
          {"requests": [{"block_id": ..., "update_text_elements":
          {"elements": [{"text_run": {"content": ...}}]}}]}（更新块）
    docx 格式公告不支持全文替换：write 与 append 都是在 Page 根块
    （block_type 1）下追加一个文本块；改旧块用 update-block。
    若 list 里找不到 Page 根块，write/append 直接报错，不猜 block_id。
  - 建群：POST /im/v1/chats {"name", "user_id_list", "description"?}
    ?user_id_type=open_id；机器人自动在群内，user_id_list 只放真人。
  - 加人：POST /im/v1/chats/:chat_id/members?member_id_type=open_id
    {"id_list": [...]}；返回 invalid_id_list / not_existed_id_list /
    pending_approval_id_list 时如实打印。
  - check_bot_in_chat：GET /im/v1/chats/:chat_id/members/is_in_chat，
    返回 data.is_in_chat；接口报错且消息含 90003 时按 clawdbot-feishu 的规则
    返回 in_chat=false 而不是抛错（机器人不在该群）。
  - session：建群 + 发一条文本问候语（POST /im/v1/messages，
    receive_id_type=chat_id，msg_type "text"）；问候语发送失败
    不影响建群结果，如实报告 message_error。
  - 删群：DELETE /im/v1/chats/:chat_id，要求机器人是群主，删群不可逆；
    必须带 --confirm；且拒绝删除用户的私聊 chat_id
    （FEISHU_DM_CHAT_ID 对应的私聊），只删本次新建的测试群。

接口路径与字段已按 .venv 里 lark-oapi SDK 核对：
    im/v1:   chats（create/get/delete）、chats/:id/members（create/list）、
             chats/:id/members/is_in_chat、chats/:id/announcement（get/patch）
    docx/v1: chats/:id/announcement（get）、
             chats/:id/announcement/blocks（list）、
             chats/:id/announcement/blocks/:block_id（get）、
             chats/:id/announcement/blocks/:block_id/children（create）、
             chats/:id/announcement/blocks/batch_update（batch update）

权限（见 check_scopes.py 的 [群聊] 分组；读公告另需发消息权限）：
    im:chat:read（读群信息 / check）、im:chat:update（建群/删群）、
    im:chat.members:read（读成员）、加人走 im:chat.members 相关权限、
    im:chat.announcement:read / im:chat.announcement:write_only（公告读写）、
    im:message:send_as_bot（session 问候语）。
    注意两个 2026-12-03 实测发现的坑：
    (1) check_scopes.py 只看 grant_status，不分 token_type：im:chat.members:read
    实际只开了 user 身份（application/v6/scopes 返回 scope_type=user），
    本桥用 tenant_access_token 调 is_in_chat / list members 仍报 99991672，
    飞书要求其中任一的 tenant 身份：im:chat:readonly / im:chat /
    im:chat.group_info:readonly / im:chat.members:read。
    (2) 建群不走 im:chat:update，要另开 im:chat:create（或 im:chat /
    im:chat:create_by_user 任一）；check_scopes.py 的 [群聊] 分组里没有
    im:chat:create 这一项，所以它之前全标 ✓ 也没发现缺建群权限。

凭证只从 .env 读（FEISHU_APP_ID / FEISHU_APP_SECRET），不打印。
失败时打印飞书返回的 code/msg/log_id 并以非零退出；99991672 表示缺权限，
脚本会同时提示可能缺的 scope，不反复重试。
"""
import argparse
import json
import os
import sys

import requests
from dotenv import load_dotenv

load_dotenv()

BASE = "https://open.feishu.cn/open-apis"
DEFAULT_USER = os.environ.get("FEISHU_OWNER_OPEN_ID", "").strip()
# 用户与机器人的私聊会话：删群时硬拒绝，绝不允许误删。
PROTECTED_CHAT_ID = os.environ.get("FEISHU_DM_CHAT_ID", "").strip()  # 未设置时删群保护不生效

BLOCK_TYPE_NAMES = {
    1: "Page", 2: "Text", 3: "Heading1", 4: "Heading2", 5: "Heading3",
    12: "Bullet", 13: "Ordered", 14: "Code", 15: "Quote", 17: "Todo",
    18: "Bitable", 21: "Diagram", 22: "Divider", 23: "File", 27: "Image",
    30: "Sheet", 31: "Table", 32: "TableCell",
}

SCOPE_HINTS = {
    "announcement": "im:chat.announcement:read / im:chat.announcement:write_only",
    "chat": "im:chat:read / im:chat:update",
    "create": "im:chat:create（或 im:chat / im:chat:create_by_user，任一即可）",
    "check": "im:chat:readonly / im:chat / im:chat.group_info:readonly / "
             "im:chat.members:read（任一即可，且必须是 tenant 应用身份；"
             "2026-12-03 实测：im:chat.members:read 目前只开了 user 身份，"
             "tenant token 调 is_in_chat / list members 报 99991672）",
    "members": "im:chat:readonly / im:chat / im:chat.group_info:readonly / "
               "im:chat.members:read（任一即可，且必须是 tenant 应用身份；"
               "见 check 的备注）",
    "message": "im:message:send_as_bot",
}


def fail(data: dict, action: str, scope_hint: str = "") -> None:
    code = data.get("code")
    msg = f"{action} failed: code={code} msg={data.get('msg')} log_id={data.get('log_id')}"
    if data.get("error"):
        msg += f" error={data['error']}"
    print(msg, file=sys.stderr)
    if code == 99991672:
        hint = scope_hint or "im:chat:read / im:chat:update / im:chat.announcement:read / im:chat.announcement:write_only"
        print(
            "权限不足（99991672）：请在飞书开放平台给本应用开通以下权限并发布新版本："
            f"{hint}",
            file=sys.stderr,
        )
        violations = (data.get("error") or {}).get("permission_violations") or []
        for v in violations:
            print(f"  缺少权限: {v.get('permission') or v.get('subject')} ({v.get('type')})", file=sys.stderr)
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


def api_request(method: str, path: str, token: str, action: str,
                scope_hint: str = "", params=None, body=None,
                allow_90003_false: bool = False) -> dict:
    """返回 data 字段；非 0 时 fail() 退出。

    allow_90003_false=True 时：错误消息含 90003 返回 {"_in_chat_false": True}
    而不是退出（参考 clawdbot-feishu 的 check_bot_in_chat：机器人不在群里）。
    """
    url = f"{BASE}{path}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json; charset=utf-8",
    }
    try:
        resp = requests.request(method, url, headers=headers,
                                params=params, json=body, timeout=30)
        data = resp.json()
    except requests.RequestException as e:
        print(f"{action} request error: {e}", file=sys.stderr)
        sys.exit(1)
    except ValueError:
        print(f"{action} request error: non-JSON response (http {resp.status_code})",
              file=sys.stderr)
        sys.exit(1)
    if data.get("code") != 0:
        if allow_90003_false and "90003" in str(data.get("msg") or ""):
            return {"_in_chat_false": True}
        fail(data, action, scope_hint)
    return data.get("data") or {}


# ---------------- 公告 ----------------

def block_text(block: dict) -> str:
    """从一个块里抽纯文本（text/heading/bullet 等文本类块通用）。"""
    for key in ("text", "heading1", "heading2", "heading3", "heading4",
                "heading5", "heading6", "heading7", "heading8", "heading9",
                "bullet", "ordered", "code", "quote", "todo"):
        node = block.get(key)
        if not node:
            continue
        parts = []
        for el in node.get("elements") or []:
            run = el.get("text_run") or {}
            if run.get("content"):
                parts.append(run["content"])
        return "".join(parts)
    return ""


def fmt_block(block: dict) -> str:
    btype = block.get("block_type")
    name = BLOCK_TYPE_NAMES.get(btype, f"type_{btype}")
    text = block_text(block)
    line = f"block_id={block.get('block_id')} type={name}({btype})"
    if text:
        line += f" text={text!r}"
    return line


def get_announcement_info(token: str, chat_id: str) -> dict:
    """docx 接口：公告元信息（revision_id / announcement_type / owner）。"""
    return api_request(
        "GET", f"/docx/v1/chats/{chat_id}/announcement", token,
        "get announcement info", scope_hint=SCOPE_HINTS["announcement"],
        params={"user_id_type": "open_id"},
    )


def get_announcement_im(token: str, chat_id: str) -> dict:
    """im 接口：旧格式（doc）公告的 content + revision。"""
    return api_request(
        "GET", f"/im/v1/chats/{chat_id}/announcement", token,
        "get announcement (im)", scope_hint=SCOPE_HINTS["announcement"],
        params={"user_id_type": "open_id"},
    )


def list_announcement_blocks(token: str, chat_id: str, page_size: int = 50) -> list:
    items = []
    page_token = ""
    while True:
        params = {"page_size": page_size, "user_id_type": "open_id"}
        if page_token:
            params["page_token"] = page_token
        data = api_request(
            "GET", f"/docx/v1/chats/{chat_id}/announcement/blocks", token,
            "list announcement blocks", scope_hint=SCOPE_HINTS["announcement"],
            params=params,
        )
        items.extend(data.get("items") or [])
        if not data.get("has_more"):
            break
        page_token = data.get("page_token") or ""
        if not page_token:
            break
    return items


def get_announcement(token: str, chat_id: str) -> dict:
    """合并读取：先取 docx info 判格式；doc 走 im 取 content，
    docx 走 list 取块并拼纯文本。返回 dict 供各子命令打印。"""
    info = get_announcement_info(token, chat_id)
    atype = info.get("announcement_type")
    if atype == "doc":
        doc = get_announcement_im(token, chat_id)
        return {"announcement_type": "doc", "info": info,
                "content": doc.get("content"), "revision": doc.get("revision"),
                "create_time": doc.get("create_time"),
                "update_time": doc.get("update_time")}
    blocks = list_announcement_blocks(token, chat_id)
    counts: dict = {}
    for b in blocks:
        name = BLOCK_TYPE_NAMES.get(b.get("block_type"), f"type_{b.get('block_type')}")
        counts[name] = counts.get(name, 0) + 1
    text = "\n".join(t for t in (block_text(b) for b in blocks) if t)
    return {"announcement_type": atype or "docx", "info": info,
            "blocks": blocks, "block_count": len(blocks),
            "block_types": counts, "text": text}


def find_page_root(blocks: list) -> dict | None:
    for b in blocks:
        if b.get("block_type") == 1:
            return b
    return None


def append_text_block(token: str, chat_id: str, content: str) -> dict:
    """docx 公告追加文本块：在 Page 根块下建一个 block_type=2 的子块。

    返回新建块的响应 data（含 children[].block_id）。"""
    blocks = list_announcement_blocks(token, chat_id)
    page = find_page_root(blocks)
    if not page or not page.get("block_id"):
        print("error: 公告里找不到 Page 根块（block_type 1），"
              "无法追加；先用 announcement list 检查公告结构。",
              file=sys.stderr)
        sys.exit(1)
    body = {"children": [{
        "block_type": 2,
        "text": {"elements": [{"text_run": {"content": content}}]},
    }]}
    data = api_request(
        "POST",
        f"/docx/v1/chats/{chat_id}/announcement/blocks/{page['block_id']}/children",
        token, "append announcement block",
        scope_hint=SCOPE_HINTS["announcement"],
        params={"user_id_type": "open_id"},
        body=body,
    )
    return data


def write_doc_announcement(token: str, chat_id: str, content: str) -> dict:
    """旧格式（doc）公告写入：im PATCH，先按 revision + requests=[content]
    调，失败再回退到 {content, revision}（clawdbot 同款兼容写法）。"""
    current = get_announcement_im(token, chat_id)
    revision = current.get("revision")
    if revision is None:
        print("error: 读不到当前公告 revision，无法写入旧格式公告", file=sys.stderr)
        sys.exit(1)
    url = f"{BASE}/im/v1/chats/{chat_id}/announcement"
    headers = {"Authorization": f"Bearer {token}",
               "Content-Type": "application/json; charset=utf-8"}
    for body in ({"revision": revision, "requests": [content]},
                 {"content": content, "revision": revision}):
        resp = requests.patch(url, headers=headers, json=body, timeout=30)
        data = resp.json()
        if data.get("code") == 0:
            return data.get("data") or {}
        last = data
    fail(last, "write announcement (im patch)", SCOPE_HINTS["announcement"])
    return {}


def cmd_ann_get(args, token: str) -> None:
    result = get_announcement(token, args.chat_id)
    print(f"announcement_type={result['announcement_type']}")
    info = result.get("info") or {}
    print(f"revision_id={info.get('revision_id')}")
    print(f"owner_id={info.get('owner_id')} modifier_id={info.get('modifier_id')}")
    if result["announcement_type"] == "doc":
        print(f"revision={result.get('revision')}")
        print(f"content={result.get('content')!r}")
    else:
        print(f"block_count={result.get('block_count')} "
              f"block_types={json.dumps(result.get('block_types') or {}, ensure_ascii=False)}")
        for b in result.get("blocks") or []:
            print(fmt_block(b))
        print(f"text={result.get('text')!r}")


def cmd_ann_info(args, token: str) -> None:
    info = get_announcement_info(token, args.chat_id)
    print(f"revision_id={info.get('revision_id')}")
    print(f"announcement_type={info.get('announcement_type')}")
    print(f"create_time={info.get('create_time')} update_time={info.get('update_time')}")
    print(f"owner_id={info.get('owner_id')} owner_id_type={info.get('owner_id_type')}")
    print(f"modifier_id={info.get('modifier_id')} modifier_id_type={info.get('modifier_id_type')}")


def cmd_ann_list(args, token: str) -> None:
    blocks = list_announcement_blocks(token, args.chat_id, args.page_size)
    print(f"block_count={len(blocks)}")
    for b in blocks:
        print(fmt_block(b))


def cmd_ann_block(args, token: str) -> None:
    data = api_request(
        "GET",
        f"/docx/v1/chats/{args.chat_id}/announcement/blocks/{args.block_id}",
        token, "get announcement block", scope_hint=SCOPE_HINTS["announcement"],
        params={"user_id_type": "open_id"},
    )
    block = data.get("block") or {}
    print(fmt_block(block))
    print(f"raw={json.dumps(block, ensure_ascii=False)}")


def _content_arg(args) -> str:
    if args.content_file:
        with open(args.content_file, encoding="utf-8") as f:
            return f.read()
    return args.content or ""


def cmd_ann_write(args, token: str) -> None:
    content = _content_arg(args)
    if not content.strip():
        print("error: 内容为空，请用 --content 或 --content-file 提供内容", file=sys.stderr)
        sys.exit(1)
    result = get_announcement(token, args.chat_id)
    if result["announcement_type"] == "doc":
        write_doc_announcement(token, args.chat_id, content)
        print("write_announcement ok (doc format, full replace via im patch)")
        return
    # docx：不支持全文替换，只追加文本块（参考 clawdbot-feishu）。
    data = append_text_block(token, args.chat_id, content)
    children = data.get("children") or []
    new_id = children[0].get("block_id") if children else ""
    print(f"write_announcement ok (docx format: appended text block, "
          f"no full replace) block_id={new_id}")


def cmd_ann_append(args, token: str) -> None:
    content = _content_arg(args)
    if not content.strip():
        print("error: 内容为空，请用 --content 或 --content-file 提供内容", file=sys.stderr)
        sys.exit(1)
    result = get_announcement(token, args.chat_id)
    if result["announcement_type"] == "doc":
        existing = result.get("content") or ""
        write_doc_announcement(token, args.chat_id,
                               existing + "\n" + content if existing else content)
        print("append_announcement ok (doc format)")
        return
    data = append_text_block(token, args.chat_id, content)
    children = data.get("children") or []
    new_id = children[0].get("block_id") if children else ""
    print(f"append_announcement ok block_id={new_id}")


def cmd_ann_update_block(args, token: str) -> None:
    content = _content_arg(args)
    if not content.strip():
        print("error: 内容为空，请用 --content 或 --content-file 提供内容", file=sys.stderr)
        sys.exit(1)
    info = get_announcement_info(token, args.chat_id)
    revision_id = info.get("revision_id")
    if revision_id is None:
        print("error: 读不到公告 revision_id，无法更新块", file=sys.stderr)
        sys.exit(1)
    body = {"requests": [{
        "block_id": args.block_id,
        "update_text_elements": {
            "elements": [{"text_run": {"content": content}}],
        },
    }]}
    api_request(
        "PATCH",
        f"/docx/v1/chats/{args.chat_id}/announcement/blocks/batch_update",
        token, "update announcement block",
        scope_hint=SCOPE_HINTS["announcement"],
        params={"revision_id": revision_id, "user_id_type": "open_id"},
        body=body,
    )
    print(f"update_announcement_block ok block_id={args.block_id} revision_id={revision_id}")


# ---------------- 群管理 ----------------

def send_text_message(token: str, chat_id: str, text: str) -> str:
    data = api_request(
        "POST", "/im/v1/messages", token, "send message",
        scope_hint=SCOPE_HINTS["message"],
        params={"receive_id_type": "chat_id"},
        body={"receive_id": chat_id, "msg_type": "text",
              "content": json.dumps({"text": text}, ensure_ascii=False)},
    )
    return data.get("message_id") or ""


def create_chat(token: str, name: str, user_ids: list, description: str = "") -> dict:
    body: dict = {"name": name}
    if user_ids:
        body["user_id_list"] = user_ids
    if description:
        body["description"] = description
    return api_request(
        "POST", "/im/v1/chats", token, "create chat",
        scope_hint=SCOPE_HINTS["create"],
        params={"user_id_type": "open_id"}, body=body,
    )


def cmd_create(args, token: str) -> None:
    data = create_chat(token, args.name, args.user or [], args.description or "")
    print(f"chat_id={data.get('chat_id')}")
    print(f"name={data.get('name')} chat_type={data.get('chat_type')} "
          f"owner_id={data.get('owner_id')} owner_id_type={data.get('owner_id_type')}")


def cmd_add_members(args, token: str) -> None:
    data = api_request(
        "POST", f"/im/v1/chats/{args.chat_id}/members", token, "add members",
        scope_hint=SCOPE_HINTS["members"],
        params={"member_id_type": "open_id"},
        body={"id_list": args.user_ids},
    )
    print(f"add_members ok chat_id={args.chat_id} added={args.user_ids}")
    for key in ("invalid_id_list", "not_existed_id_list", "pending_approval_id_list"):
        if data.get(key):
            print(f"{key}={data[key]}")


def cmd_check(args, token: str) -> None:
    data = api_request(
        "GET", f"/im/v1/chats/{args.chat_id}/members/is_in_chat", token,
        "check bot in chat", scope_hint=SCOPE_HINTS["check"],
        allow_90003_false=True,
    )
    if data.get("_in_chat_false"):
        print(f"in_chat=false chat_id={args.chat_id} (90003: bot not in chat)")
        return
    print(f"in_chat={data.get('is_in_chat')} chat_id={args.chat_id}")


def cmd_info(args, token: str) -> None:
    data = api_request(
        "GET", f"/im/v1/chats/{args.chat_id}", token, "get chat",
        scope_hint=SCOPE_HINTS["chat"],
        params={"user_id_type": "open_id"},
    )
    print(f"chat_id={data.get('chat_id')} name={data.get('name')} "
          f"chat_type={data.get('chat_type')} chat_mode={data.get('chat_mode')}")
    print(f"owner_id={data.get('owner_id')} owner_id_type={data.get('owner_id_type')}")
    print(f"user_count={data.get('user_count')} bot_count={data.get('bot_count')}")
    if data.get("description"):
        print(f"description={data['description']}")


def cmd_members(args, token: str) -> None:
    data = api_request(
        "GET", f"/im/v1/chats/{args.chat_id}/members", token, "list chat members",
        scope_hint=SCOPE_HINTS["members"],
        params={"member_id_type": "open_id", "page_size": 50},
    )
    print(f"member_total={data.get('member_total')}")
    for m in data.get("items") or []:
        print(f"member_id={m.get('member_id')} member_id_type={m.get('member_id_type')} "
              f"name={m.get('name')}")


def cmd_session(args, token: str) -> None:
    data = create_chat(token, args.name, args.user or [], args.description or "")
    chat_id = data.get("chat_id")
    if not chat_id:
        print("error: 建群未返回 chat_id", file=sys.stderr)
        sys.exit(1)
    print(f"chat_id={chat_id}")
    greeting = args.greeting or "你好！这是我们的群聊。"
    try:
        message_id = send_text_message(token, chat_id, greeting)
        print(f"greeting sent message_id={message_id}")
    except SystemExit:
        # 问候语失败不影响建群结果：群已建好，如实报告。
        print(f"chat created but greeting failed: chat_id={chat_id}",
              file=sys.stderr)
        raise


def cmd_delete(args, token: str) -> None:
    if not args.confirm:
        print("refusing to delete chat without --confirm", file=sys.stderr)
        sys.exit(1)
    if PROTECTED_CHAT_ID and args.chat_id == PROTECTED_CHAT_ID:
        print("refusing to delete the user's DM chat "
              f"({PROTECTED_CHAT_ID}); only test groups created in this run may be deleted",
              file=sys.stderr)
        sys.exit(1)
    if not PROTECTED_CHAT_ID:
        print("警告：未设置 FEISHU_DM_CHAT_ID，删群保护未生效；"
              "请确认要删的是本次新建的测试群。", file=sys.stderr)
    api_request(
        "DELETE", f"/im/v1/chats/{args.chat_id}", token, "delete chat",
        scope_hint=SCOPE_HINTS["chat"],
    )
    print(f"deleted chat_id={args.chat_id} (irreversible)")


def main() -> None:
    parser = argparse.ArgumentParser(description="飞书群聊工具与群公告")
    sub = parser.add_subparsers(dest="cmd", required=True)

    ann = sub.add_parser("announcement", help="群公告操作")
    ann_sub = ann.add_subparsers(dest="ann_cmd", required=True)

    p = ann_sub.add_parser("get", help="读公告（判格式后取内容/块）")
    p.add_argument("chat_id")
    p.set_defaults(func=lambda a, t: cmd_ann_get(a, t))

    p = ann_sub.add_parser("info", help="读公告元信息（docx 接口）")
    p.add_argument("chat_id")
    p.set_defaults(func=lambda a, t: cmd_ann_info(a, t))

    p = ann_sub.add_parser("list", help="列公告顶层块")
    p.add_argument("chat_id")
    p.add_argument("--page-size", type=int, default=50)
    p.set_defaults(func=lambda a, t: cmd_ann_list(a, t))

    p = ann_sub.add_parser("block", help="取公告单个块")
    p.add_argument("chat_id")
    p.add_argument("block_id")
    p.set_defaults(func=lambda a, t: cmd_ann_block(a, t))

    for name, func, help_text in [
        ("write", cmd_ann_write, "写公告（docx 只追加文本块，不全文替换）"),
        ("append", cmd_ann_append, "追加公告文本块"),
    ]:
        p = ann_sub.add_parser(name, help=help_text)
        p.add_argument("chat_id")
        p.add_argument("--content", default="")
        p.add_argument("--content-file", default="")
        p.set_defaults(func=func)

    p = ann_sub.add_parser("update-block", help="更新公告指定块的文本")
    p.add_argument("chat_id")
    p.add_argument("block_id")
    p.add_argument("--content", default="")
    p.add_argument("--content-file", default="")
    p.set_defaults(func=lambda a, t: cmd_ann_update_block(a, t))

    p = sub.add_parser("create", help="建群")
    p.add_argument("--name", required=True)
    p.add_argument("--user", action="append", default=[],
                   help="拉入群的 open_id，可重复（默认只建机器人+用户时传用户 open_id）")
    p.add_argument("--description", default="")
    p.set_defaults(func=lambda a, t: cmd_create(a, t))

    p = sub.add_parser("add-members", help="往群里加人")
    p.add_argument("chat_id")
    p.add_argument("user_ids", nargs="+", help="open_id 列表")
    p.set_defaults(func=lambda a, t: cmd_add_members(a, t))

    p = sub.add_parser("check", help="查机器人是否在群里")
    p.add_argument("chat_id")
    p.set_defaults(func=lambda a, t: cmd_check(a, t))

    p = sub.add_parser("info", help="查群信息")
    p.add_argument("chat_id")
    p.set_defaults(func=lambda a, t: cmd_info(a, t))

    p = sub.add_parser("members", help="列群成员")
    p.add_argument("chat_id")
    p.set_defaults(func=lambda a, t: cmd_members(a, t))

    p = sub.add_parser("session", help="建群+加人+发问候语一步完成")
    p.add_argument("--name", required=True)
    p.add_argument("--user", action="append", default=[], required=True,
                   help="拉入群的 open_id，可重复")
    p.add_argument("--greeting", default="")
    p.add_argument("--description", default="")
    p.set_defaults(func=lambda a, t: cmd_session(a, t))

    p = sub.add_parser("delete", help="删群（需 --confirm，不可逆）")
    p.add_argument("chat_id")
    p.add_argument("--confirm", action="store_true")
    p.set_defaults(func=lambda a, t: cmd_delete(a, t))

    args = parser.parse_args()
    token = get_tenant_access_token()
    args.func(args, token)


if __name__ == "__main__":
    main()
