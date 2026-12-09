"""群聊助手薄封装（P2，F2 一期；开发 D-F2-02/D-F2-03/D-F2-08）。

worker（模型）不直接拼 shell 管道拉历史，统一走本脚本；本地预压缩
零 token，不调模型。

子命令（凭证只从 .env 读，不打印）：
    trigger-info <message_id>
        取触发消息并打印 JSON：mentions（open_id+名字）、发送者、
        被引用消息的发送者与文本（提任务触发方式 A 用；执行人默认
        原消息发送人）。供 worker 判定执行人/关注者。
    history <chat_id> [--since "YYYY-MM-DD HH:MM"] [--until "..."]
        [--limit N]
        拉群历史并以 JSON 数组输出（正序，时间升序）。默认窗口为
        今天 0 点至今；--limit 默认 100、绝对封顶 250（R-F2-09）。
    precompress
        从 stdin 读 history 的 JSON 数组，输出压缩文本（每条一行
        ``HH:MM 发送者：内容摘要``），末尾 ``---STATS---`` 后跟统计
        JSON（总数/保留/丢弃分类/是否截断/话题未计入条数）。
        丢弃：机器人自己的消息、系统消息、已撤回消息；纯表情只计
        一条占位；媒体只留占位符；post 只取标题 + 首段。
    notice-check <chat_id>   该群是否已发过纪要说明（已发 exit 0，未发 exit 1）
    notice-mark <chat_id>    记录该群已发过纪要说明
    cache-get <chat_id> <window_key>   10 分钟内命中时输出纪要文本，否则 exit 1
    cache-put <chat_id> <window_key>   从 stdin 读纪要文本写入缓存
    task-dedup-check <message_id>      已建过则输出 task_guid（exit 0），否则 exit 1
    task-dedup-record <message_id> <task_guid>

表（messages.db，CREATE TABLE IF NOT EXISTS）：
    group_minutes_notice（§4.7）、minutes_cache、task_created。
"""
import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from feishu_bridge.core.feishu_api import (FeishuError, api_request, fail_error,  # noqa: E402
                        get_tenant_access_token)
from feishu_bridge.tools.read_history import parse_time, summarize  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"))

TZ = ZoneInfo("Asia/Shanghai")
PAGE_SIZE = 50
HISTORY_HARD_CAP = 250          # R-F2-09：绝对封顶
COMPRESS_LINE_LIMIT = 200       # 预压缩后单条最长字数
CACHE_TTL_MS = 10 * 60 * 1000   # 纪要缓存 10 分钟（R-F2-13）
DB_PATH = os.environ.get(
    "GROUP_ASSISTANT_DB",
    os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "messages.db"))


def _connect():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS group_minutes_notice (
            chat_id TEXT PRIMARY KEY,
            sent_at_ms INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS minutes_cache (
            chat_id TEXT NOT NULL,
            window_key TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at_ms INTEGER NOT NULL,
            PRIMARY KEY (chat_id, window_key)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS task_created (
            message_id TEXT PRIMARY KEY,
            task_guid TEXT NOT NULL,
            created_at_ms INTEGER NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def _now_ms() -> int:
    import time
    return int(time.time() * 1000)


def _get_message(token: str, message_id: str) -> dict:
    return api_request("GET", f"/im/v1/messages/{message_id}", token,
                       "get message")


def _summarize_item(item: dict) -> str:
    return summarize(item.get("msg_type", ""),
                     (item.get("body") or {}).get("content", ""))


def cmd_trigger_info(args) -> int:
    """取触发消息：mentions、发送者、被引用消息（发送者+文本）。"""
    try:
        token = get_tenant_access_token()
    except FeishuError as e:
        fail_error(e, "get tenant_access_token")
    try:
        msg = _get_message(token, args.message_id)
    except FeishuError as e:
        fail_error(e, "get message")
    sender = msg.get("sender") or {}
    out = {
        "message_id": msg.get("message_id", args.message_id),
        "chat_id": msg.get("chat_id", ""),
        "sender_open_id": (sender.get("id") or ""),
        "sender_name": sender.get("sender_name") or sender.get("id") or "",
        "sender_type": sender.get("sender_type", ""),
        "mentions": [
            {"open_id": (m.get("id") or m.get("key") or ""),
             "name": m.get("name", "")}
            for m in msg.get("mentions") or []
        ],
        "text": _summarize_item(msg),
        "parent": None,
    }
    parent_id = msg.get("parent_id") or ""
    if parent_id and parent_id != out["message_id"]:
        try:
            parent = _get_message(token, parent_id)
        except FeishuError:
            parent = {}
        if parent:
            psender = parent.get("sender") or {}
            out["parent"] = {
                "message_id": parent.get("message_id", parent_id),
                "sender_open_id": psender.get("id") or "",
                "sender_name": (psender.get("sender_name")
                                or psender.get("id") or ""),
                "text": _summarize_item(parent),
            }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def fetch_history(chat_id: str, limit: int, start_s=None,
                  end_s=None) -> list:
    """拉群历史（ByCreateTimeDesc 分页，返回后按时间正序）。"""
    token = get_tenant_access_token()
    params = {
        "container_id_type": "chat",
        "container_id": chat_id,
        "sort_type": "ByCreateTimeDesc",
        "page_size": min(limit, PAGE_SIZE),
        "with_sender_name": "true",
    }
    if start_s is not None:
        params["start_time"] = str(start_s)
    if end_s is not None:
        params["end_time"] = str(end_s)
    items = []
    page_token = ""
    while len(items) < limit:
        if page_token:
            params["page_token"] = page_token
        body = api_request("GET", "/im/v1/messages", token,
                           "list messages", params=params)
        items.extend(body.get("items") or [])
        if not body.get("has_more") or not body.get("page_token"):
            break
        page_token = body["page_token"]
    items = items[:limit]
    items.sort(key=lambda it: (int(it.get("create_time") or 0),
                               it.get("message_id") or ""))
    return items


def cmd_history(args) -> int:
    limit = min(max(args.limit, 1), HISTORY_HARD_CAP)
    start_s = parse_time(args.since) if args.since else None
    end_s = parse_time(args.until) if args.until else None
    if start_s is None:
        # 默认窗口：今天 0 点至今（Asia/Shanghai）。
        now = datetime.now(TZ)
        start_s = int(now.replace(hour=0, minute=0, second=0,
                                  microsecond=0).timestamp())
    try:
        items = fetch_history(args.chat_id, limit, start_s, end_s)
    except FeishuError as e:
        fail_error(e, "list messages")
    print(json.dumps(items, ensure_ascii=False))
    return 0


def precompress(items: list) -> tuple:
    """本地预压缩（R-F2-13）：每条压成一行，零 token。

    返回 (lines, stats)。丢弃：机器人自己的消息、系统消息、已撤回；
    纯表情只计一条占位；媒体只留占位符；post 只取标题 + 首段；
    话题内回复一期拿不到，只计数、不展开。
    """
    stats = {"total": len(items), "kept": 0, "dropped_app": 0,
             "dropped_system": 0, "dropped_deleted": 0, "stickers": 0,
             "media_placeholders": 0, "thread_noted": 0, "truncated": False}
    lines = []
    for item in items:
        sender = item.get("sender") or {}
        if sender.get("sender_type") == "app":
            stats["dropped_app"] += 1
            continue
        if item.get("msg_type") == "system":
            stats["dropped_system"] += 1
            continue
        if item.get("deleted"):
            stats["dropped_deleted"] += 1
            continue
        if item.get("thread_id"):
            stats["thread_noted"] += 1
        msg_type = item.get("msg_type", "")
        name = (sender.get("sender_name") or sender.get("id") or "?")
        try:
            ts = int(item.get("create_time") or 0)
            hhmm = datetime.fromtimestamp(ts / 1000, tz=TZ).strftime("%H:%M")
        except (TypeError, ValueError):
            hhmm = "??:??"
        if msg_type == "sticker":
            stats["stickers"] += 1
            lines.append(f"{hhmm} {name}：[表情]")
            stats["kept"] += 1
            continue
        if msg_type in ("image", "file", "audio", "video", "media"):
            stats["media_placeholders"] += 1
            text = _summarize_item(item)
        elif msg_type == "post":
            text = summarize(msg_type,
                             (item.get("body") or {}).get("content", ""))
            # post 只取标题 + 首段：summarize 已拼标题+各段，取前两行。
            parts = [p for p in text.split("\n") if p.strip()]
            text = "\n".join(parts[:2]) if parts else "[富文本消息]"
        else:
            text = _summarize_item(item)
        text = " ".join(text.split())
        if len(text) > COMPRESS_LINE_LIMIT:
            text = text[:COMPRESS_LINE_LIMIT] + "…"
            stats["truncated"] = True
        lines.append(f"{hhmm} {name}：{text}")
        stats["kept"] += 1
    return lines, stats


def cmd_precompress(_args) -> int:
    raw = sys.stdin.read()
    try:
        items = json.loads(raw or "[]")
    except json.JSONDecodeError:
        print("error: stdin 不是合法 JSON 数组", file=sys.stderr)
        return 1
    if not isinstance(items, list):
        print("error: stdin 不是 JSON 数组", file=sys.stderr)
        return 1
    lines, stats = precompress(items)
    print("\n".join(lines))
    print("---STATS---")
    print(json.dumps(stats, ensure_ascii=False))
    return 0


def cmd_notice_check(args) -> int:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT sent_at_ms FROM group_minutes_notice WHERE chat_id=?",
            (args.chat_id,)).fetchone()
        return 0 if row else 1
    finally:
        conn.close()


def cmd_notice_mark(args) -> int:
    conn = _connect()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO group_minutes_notice "
            "(chat_id, sent_at_ms) VALUES (?, ?)",
            (args.chat_id, _now_ms()))
        conn.commit()
    finally:
        conn.close()
    return 0


def cmd_cache_get(args) -> int:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT content, created_at_ms FROM minutes_cache "
            "WHERE chat_id=? AND window_key=?",
            (args.chat_id, args.window_key)).fetchone()
        if not row:
            return 1
        content, created_at_ms = row
        if _now_ms() - created_at_ms > CACHE_TTL_MS:
            return 1
        age_min = (_now_ms() - created_at_ms) // 60000
        print(f"<!-- cached {age_min} 分钟前已生成 -->")
        print(content)
        return 0
    finally:
        conn.close()


def cmd_cache_put(args) -> int:
    content = sys.stdin.read()
    if not content.strip():
        print("error: stdin 为空，不写缓存", file=sys.stderr)
        return 1
    conn = _connect()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO minutes_cache "
            "(chat_id, window_key, content, created_at_ms) "
            "VALUES (?, ?, ?, ?)",
            (args.chat_id, args.window_key, content, _now_ms()))
        conn.commit()
    finally:
        conn.close()
    return 0


def cmd_task_dedup_check(args) -> int:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT task_guid FROM task_created WHERE message_id=?",
            (args.message_id,)).fetchone()
        if not row:
            return 1
        print(row[0])
        return 0
    finally:
        conn.close()


def cmd_task_dedup_record(args) -> int:
    conn = _connect()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO task_created "
            "(message_id, task_guid, created_at_ms) VALUES (?, ?, ?)",
            (args.message_id, args.task_guid, _now_ms()))
        conn.commit()
    finally:
        conn.close()
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="群聊助手薄封装（P2）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("trigger-info", help="取触发消息：mentions/发送者/被引用消息")
    p.add_argument("message_id")
    p.set_defaults(func=cmd_trigger_info)

    p = sub.add_parser("history", help="拉群历史（JSON 数组，正序）")
    p.add_argument("chat_id")
    p.add_argument("--since", default="", help='"YYYY-MM-DD HH:MM"（Asia/Shanghai），默认今天 0 点')
    p.add_argument("--until", default="", help='"YYYY-MM-DD HH:MM"（Asia/Shanghai）')
    p.add_argument("--limit", type=int, default=100, help="最多 N 条（默认 100，封顶 250）")
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("precompress", help="stdin 读 history JSON，输出压缩文本 + 统计")
    p.set_defaults(func=cmd_precompress)

    p = sub.add_parser("notice-check", help="该群是否已发过纪要说明")
    p.add_argument("chat_id")
    p.set_defaults(func=cmd_notice_check)

    p = sub.add_parser("notice-mark", help="记录该群已发过纪要说明")
    p.add_argument("chat_id")
    p.set_defaults(func=cmd_notice_mark)

    p = sub.add_parser("cache-get", help="取 10 分钟内纪要缓存")
    p.add_argument("chat_id")
    p.add_argument("window_key")
    p.set_defaults(func=cmd_cache_get)

    p = sub.add_parser("cache-put", help="stdin 读纪要文本写入缓存")
    p.add_argument("chat_id")
    p.add_argument("window_key")
    p.set_defaults(func=cmd_cache_put)

    p = sub.add_parser("task-dedup-check", help="该触发消息是否已建过任务")
    p.add_argument("message_id")
    p.set_defaults(func=cmd_task_dedup_check)

    p = sub.add_parser("task-dedup-record", help="记录触发消息 → task_guid")
    p.add_argument("message_id")
    p.add_argument("task_guid")
    p.set_defaults(func=cmd_task_dedup_record)

    args = parser.parse_args()
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
