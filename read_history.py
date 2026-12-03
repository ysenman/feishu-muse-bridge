"""按 chat_id 读飞书消息历史。

用法：
    .venv/bin/python read_history.py [chat_id]
        [--limit N] [--start "YYYY-MM-DD HH:MM"] [--end "YYYY-MM-DD HH:MM"]

chat_id 省略时默认取 FEISHU_DM_CHAT_ID 对应的私聊。
时间按 Asia/Shanghai 解析，转 Unix 秒时间戳后调消息列表接口
GET /open-apis/im/v1/messages（lark-oapi SDK 里 im.v1
Message.list 的接口地址与字段已核对：container_id_type=chat，
sort_type=ByCreateTimeDesc 按创建时间倒序，page_token 分页）。

输出每条消息的时间、发送者、类型与文本摘要：post 富文本拼
标题+段落，图片/文件/视频/音频只给占位符加 file_key，卡片
取标题。凭证只从 .env 读，不打印。失败时打印飞书返回的
code/msg/log_id 并以非零退出；若报 99991672，把缺的权限名
如实记下来，不反复重试。
"""
import argparse
import json
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

load_dotenv()

BASE = "https://open.feishu.cn/open-apis"
DEFAULT_CHAT_ID = os.environ.get("FEISHU_DM_CHAT_ID", "").strip()
TZ = ZoneInfo("Asia/Shanghai")
PAGE_SIZE = 50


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


def parse_time(text: str) -> int:
    """把 "YYYY-MM-DD HH:MM"（Asia/Shanghai）转 Unix 秒时间戳。"""
    dt = datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
    return int(dt.timestamp())


def fmt_time(create_time) -> str:
    """create_time 是毫秒时间戳（可能是 int 或 str），转本地时间。"""
    try:
        ms = int(create_time)
    except (TypeError, ValueError):
        return str(create_time)
    return datetime.fromtimestamp(ms / 1000, tz=TZ).strftime("%Y-%m-%d %H:%M:%S")


def summarize_post(data: dict) -> str:
    """post 富文本：拼标题+段落，图片只留 [图片] 标记。"""
    body = data
    if isinstance(data.get("zh_cn"), dict):
        body = data["zh_cn"]
    elif isinstance(data.get("en_us"), dict):
        body = data["en_us"]
    parts = []
    title = (body.get("title") or "").strip()
    if title:
        parts.append(f"标题：{title}")
    for para in body.get("content") or []:
        line = ""
        for el in para:
            tag = el.get("tag")
            if tag == "text":
                line += el.get("text", "")
            elif tag == "a":
                line += el.get("text", "") or el.get("href", "")
            elif tag == "at":
                line += f"@{el.get('user_id', '')}"
            elif tag == "img":
                line += "[图片]"
            elif tag == "media":
                line += "[媒体]"
        if line.strip():
            parts.append(line)
    return "\n    ".join(parts) if parts else "[富文本消息]"


def summarize(msg_type: str, raw: str) -> str:
    """返回消息的文本摘要（多行时首行外缩进 4 格，由调用方处理）。"""
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return raw or ""
    if msg_type == "text":
        return data.get("text", "")
    if msg_type == "post":
        return summarize_post(data)
    if msg_type == "image":
        return f"[图片 image_key={data.get('image_key', '')}]"
    if msg_type == "file":
        return (f"[文件 {data.get('file_name', '')} "
                f"file_key={data.get('file_key', '')}]")
    if msg_type == "audio":
        return f"[语音 file_key={data.get('file_key', '')}]"
    if msg_type == "video":
        return (f"[视频 {data.get('file_name', '')} "
                f"file_key={data.get('file_key', '')}]")
    if msg_type == "media":
        return f"[视频 file_key={data.get('file_key', '')}]"
    if msg_type == "sticker":
        return f"[表情 file_key={data.get('file_key', '')}]"
    if msg_type == "interactive":
        # 列表接口返回的卡片是归一化形态 {"title": ..., "elements": [...]}，
        # 不是发送时的原始卡片 JSON；标题直接在顶层 title 里。
        title = data.get("title") or ((data.get("header") or {}).get("title") or {}).get("content", "")
        return f"[卡片 {title}]" if title else "[卡片消息]"
    if msg_type == "share_chat":
        return f"[分享群聊 chat_id={data.get('chat_id', '')}]"
    if msg_type == "share_user":
        return f"[分享名片 user_id={data.get('user_id', '')}]"
    return f"[{msg_type}] {raw[:200]}"


def main() -> None:
    parser = argparse.ArgumentParser(description="按 chat_id 读飞书消息历史")
    parser.add_argument("chat_id", nargs="?", default=DEFAULT_CHAT_ID,
                        help="会话 id，省略时默认取 FEISHU_DM_CHAT_ID 对应的私聊")
    parser.add_argument("--limit", type=int, default=20, help="最多读 N 条（默认 20）")
    parser.add_argument("--start", default="", help='起始时间 "YYYY-MM-DD HH:MM"（Asia/Shanghai）')
    parser.add_argument("--end", default="", help='结束时间 "YYYY-MM-DD HH:MM"（Asia/Shanghai）')
    args = parser.parse_args()
    if not args.chat_id:
        print("error: 未指定会话：传 chat_id 位置参数，或在 .env 里设 FEISHU_DM_CHAT_ID。",
              file=sys.stderr)
        sys.exit(1)
    if args.limit <= 0:
        print("error: --limit 须为正整数", file=sys.stderr)
        sys.exit(1)

    params = {
        "container_id_type": "chat",
        "container_id": args.chat_id,
        "sort_type": "ByCreateTimeDesc",
        "page_size": min(args.limit, PAGE_SIZE),
        "with_sender_name": "true",
    }
    if args.start:
        params["start_time"] = str(parse_time(args.start))
    if args.end:
        params["end_time"] = str(parse_time(args.end))

    token = get_tenant_access_token()
    headers = {"Authorization": f"Bearer {token}"}
    items = []
    page_token = ""
    while len(items) < args.limit:
        if page_token:
            params["page_token"] = page_token
        resp = requests.get(f"{BASE}/im/v1/messages", headers=headers,
                            params=params, timeout=30)
        data = resp.json()
        if data.get("code") != 0:
            fail(data, "list messages")
        body = data.get("data") or {}
        items.extend(body.get("items") or [])
        if not body.get("has_more") or not body.get("page_token"):
            break
        page_token = body["page_token"]
    items = items[:args.limit]

    print(f"chat_id={args.chat_id}  共 {len(items)} 条（倒序）")
    print("=" * 80)
    for item in items:
        sender = item.get("sender") or {}
        sender_name = sender.get("sender_name") or sender.get("id") or "?"
        sender_type = sender.get("sender_type", "")
        who = f"{sender_name} ({sender_type})" if sender_type else sender_name
        summary = summarize(item.get("msg_type", ""), (item.get("body") or {}).get("content", ""))
        first, *rest = summary.split("\n")
        print(f"[{fmt_time(item.get('create_time'))}] {who} "
              f"[{item.get('msg_type')}] {first}")
        for line in rest:
            print(f"    {line}")
    print("=" * 80)
    print(f"total: {len(items)}")


if __name__ == "__main__":
    main()
