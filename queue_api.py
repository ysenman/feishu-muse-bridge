"""
队列 HTTP API（标准库，无额外依赖），供 Muse 定时任务调用。

    python3 queue_api.py
    curl -H "X-Api-Key: $QUEUE_API_KEY" http://127.0.0.1:8765/queue/new
    curl -X POST -H "X-Api-Key: $QUEUE_API_KEY" -H "Content-Type: application/json" \
         -d '{"reply_text":"收到，正在处理"}' http://127.0.0.1:8765/queue/1/reply

注意：本机测试用 127.0.0.1 即可。Muse 云端要调到它，必须放到公网 HTTPS
后面并加鉴权，不要把无鉴权的接口暴露到公网。
reply 接口先把回复发回飞书，全部成功后才把消息标记 done；
发送失败时标 send_failed 并记原因，返回 502（可重试，见 #2）。
发之前先认领：POST /queue/<id>/claim（#3，重复认领返回 409）。
回复接口按顺序校验输入（L6）：Content-Length/JSON 解析失败、
reply_text 非字符串/空/超 20000 字符、id 非纯数字都返回 400。

回复发送前统一处理（提取报告第 15、23 节）：
- Markdown 链接规范化（feishu_util.normalize_markdown_links）；
- 按 4000 字 fallback、newline 模式分块，多块依次发送；
- payload 可带 ``mentions``（[{"open_id": ..., "name": ...}]），
  @ 只挂首块，机器人自身会被过滤掉；
- 目标解析：DB 里的 chat_id 按 ``oc_`` → chat_id、``ou_`` → open_id
  归一化；chat_id 目标仍走 gateway.send_text，其余目标走
  feishu_api.send_text_message（gateway.send_text 只支持 chat_id）。

改动 queue_api.py 后需重启本服务才生效（见回报）。
"""

import hmac
import json
import os
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from feishu_api import FeishuError, get_tenant_access_token, send_text_message
from feishu_util import (DEFAULT_TEXT_CHUNK_LIMIT, chunk_text,
                         normalize_markdown_links, parse_target)
from mention import (BOT_OPEN_ID, MentionTarget,
                     attach_mentions_first_chunk_only)

DB_PATH = os.environ.get("QUEUE_DB", "messages.db")
HOST = os.environ.get("QUEUE_API_HOST", "127.0.0.1")
PORT = int(os.environ.get("QUEUE_API_PORT", "8765"))
API_KEY = os.environ.get("QUEUE_API_KEY", "")

# 回复最长 20000 字符（L6）；认领超过 10 分钟未完成视为 worker 已崩溃，
# 由 hook 脚本放回 new（#3，与 hook 的 10 分钟唤醒节流窗口一致）。
MAX_REPLY_CHARS = 20000
CLAIM_TIMEOUT_SECS = 600


_MIGRATE_LOCK = threading.Lock()


def ensure_columns(conn):
    """#2/#3 新增列的迁移：gateway.init_db 也做同样检查，这里是
    queue_api 直连旧库时的兜底，否则 UPDATE 新列会报错。
    锁 + duplicate-column 容忍：多线程并发请求时两个连接可能同时
    看到列缺失、同时 ALTER（实测会报 duplicate column）。"""
    with _MIGRATE_LOCK:
        cols = [row[1] for row in conn.execute("PRAGMA table_info(messages)")]
        for col, ddl in (
            ("send_error", "ALTER TABLE messages ADD COLUMN send_error TEXT"),
            ("sent_chunks", "ALTER TABLE messages ADD COLUMN sent_chunks INTEGER DEFAULT 0"),
            ("claimed_at", "ALTER TABLE messages ADD COLUMN claimed_at INTEGER DEFAULT 0"),
        ):
            if col not in cols:
                try:
                    conn.execute(ddl)
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e):
                        raise
        conn.commit()


def _connect():
    # #11：与 gateway.init_db 同款 timeout=10（WAL 是库级持久属性，
    # 任一连接设置一次即生效；这里只补 timeout，journal_mode 由网关设）。
    conn = sqlite3.connect(DB_PATH, timeout=10)
    ensure_columns(conn)
    return conn


def rows_to_dicts(cur):
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def parse_reply_mentions(payload) -> list:
    """解析 reply payload 里的 mentions，过滤机器人自身。"""
    targets = []
    for m in payload.get("mentions") or []:
        if not isinstance(m, dict):
            continue
        open_id = (m.get("open_id") or m.get("id") or "").strip()
        if not open_id:
            continue
        targets.append(MentionTarget(open_id=open_id,
                                     name=(m.get("name") or "").strip()))
    # 过滤机器人自身（mention.extract_mention_targets 同款规则）
    return [t for t in targets if t.open_id != BOT_OPEN_ID]


def build_reply_chunks(reply_text: str, mentions) -> list:
    """回复发送前的统一处理：链接规范化 → 分块 → @ 只挂首块。"""
    normalized = normalize_markdown_links(reply_text or "")
    chunks = chunk_text(normalized, limit=DEFAULT_TEXT_CHUNK_LIMIT,
                        mode="newline")
    return attach_mentions_first_chunk_only(chunks, mentions, card=False)


def send_reply_to_feishu(chat_id: str, chunks, start: int = 0) -> tuple:
    """从第 start 块起依次发出各分块（断点续发，#2）。

    返回 (sent_all, sent_count, error_text)，其中 sent_count 是绝对
    块数（start + 本次实际发出的块数），失败时调用方把它写库，
    下次重试从该下标继续，而不是全文重发。
    chat_id 目标走 gateway.send_text（失败抛异常）；ou_/user_id 目标走
    feishu_api.send_text_message。
    """
    receive_id_type, receive_id = parse_target(chat_id)
    if not receive_id:
        return False, start, f"无效的目标 id：{chat_id!r}"
    sent = start
    try:
        if receive_id_type == "chat_id":
            from gateway import send_text
            for chunk in chunks[start:]:
                send_text(receive_id, chunk)
                sent += 1
        else:
            token = get_tenant_access_token()
            for chunk in chunks[start:]:
                send_text_message(token, receive_id, chunk, receive_id_type)
                sent += 1
    except FeishuError as e:
        return False, sent, f"{e.msg} code={e.code} log_id={e.log_id}"
    except Exception as exc:  # noqa: BLE001 - 发消息失败要如实返回
        return False, sent, str(exc)
    return True, sent, ""


class Handler(BaseHTTPRequestHandler):
    def _auth(self):
        # L1：空 key 时启动即拒绝（见 __main__），这里只在显式放行
        # QUEUE_API_ALLOW_NO_AUTH=1 时才返回 True；比较用
        # hmac.compare_digest（常量时间比较）。
        if not API_KEY:
            return True
        return hmac.compare_digest(
            self.headers.get("X-Api-Key") or "", API_KEY)

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            return self._json(200, {"ok": True})
        if not self._auth():
            return self._json(401, {"error": "unauthorized"})
        conn = _connect()
        try:
            if path == "/queue/new":
                # 待处理 = 未回复 + 发送失败待重试的（#2 的重试入口在 hook；
                # 这里列出 send_failed 是为了让 worker 能看到失败行）。
                cur = conn.execute(
                    "SELECT * FROM messages WHERE status IN ('new', 'send_failed') "
                    "ORDER BY id ASC LIMIT 50"
                )
                return self._json(200, {"messages": rows_to_dicts(cur)})
            return self._json(404, {"error": "not found"})
        finally:
            conn.close()

    def _read_json_body(self):
        """读并解析 POST body。失败返回 (None, error_obj)；成功返回
        (payload, None)。L6：Content-Length 与 JSON 解析都包 try。"""
        try:
            length = int(self.headers.get("Content-Length", 0))
        except (TypeError, ValueError):
            return None, {"error": "invalid Content-Length"}
        if length < 0:
            return None, {"error": "invalid Content-Length"}
        try:
            raw = self.rfile.read(length) if length else b"{}"
            payload = json.loads(raw or b"{}")
        except (ValueError, OSError):
            return None, {"error": "invalid JSON"}
        if not isinstance(payload, dict):
            return None, {"error": "JSON body must be an object"}
        return payload, None

    def do_POST(self):
        if not self._auth():
            return self._json(401, {"error": "unauthorized"})
        parts = urlparse(self.path).path.strip("/").split("/")
        # POST /queue/<id>/claim（#3）：原子认领，防两个 worker 重复回复。
        if len(parts) == 3 and parts[0] == "queue" and parts[2] == "claim":
            if not parts[1].isdigit():
                return self._json(400, {"error": "invalid id"})
            conn = _connect()
            try:
                row = conn.execute(
                    "SELECT id FROM messages WHERE id=?", (parts[1],)
                ).fetchone()
                if not row:
                    return self._json(404, {"error": "message not found"})
                cur = conn.execute(
                    "UPDATE messages SET status='processing', claimed_at=? "
                    "WHERE id=? AND status IN ('new', 'send_failed')",
                    (int(time.time()), parts[1]),
                )
                conn.commit()
                if cur.rowcount == 0:
                    return self._json(409, {"error": "already claimed or replied"})
                return self._json(200, {"ok": True, "id": parts[1],
                                        "status": "processing"})
            finally:
                conn.close()
        # POST /queue/<id>/reply
        if len(parts) == 3 and parts[0] == "queue" and parts[2] == "reply":
            # 顺序：校验 → 404 检查 → 状态检查 → 发送（L6/#3）。
            if not parts[1].isdigit():
                return self._json(400, {"error": "invalid id"})
            payload, err = self._read_json_body()
            if err is not None:
                return self._json(400, err)
            reply_text = payload.get("reply_text", "")
            if not isinstance(reply_text, str):
                return self._json(400, {"error": "reply_text must be a string"})
            if not reply_text.strip():
                return self._json(400, {"error": "reply_text must not be empty"})
            if len(reply_text) > MAX_REPLY_CHARS:
                return self._json(400, {"error": "reply_text too long"})
            conn = _connect()
            try:
                row = conn.execute(
                    "SELECT chat_id, status, sent_chunks, reply_text "
                    "FROM messages WHERE id=?", (parts[1],)
                ).fetchone()
                if not row:
                    return self._json(404, {"error": "message not found"})
                chat_id, status, sent_chunks, stored_reply = row
                if status not in ("new", "processing", "send_failed"):
                    # 已 done（或其它终态）：先查再发，绝不重复发送。
                    return self._json(409, {"error": "already replied"})
            finally:
                conn.close()
            # 发回飞书：分块 + 链接规范化 + @ 只挂首块（见模块说明）。
            # 先发后标 done；断点续发：上次失败已发的块不再重发。
            mentions = parse_reply_mentions(payload)
            chunks = build_reply_chunks(reply_text, mentions)
            start = 0
            if status == "send_failed" and stored_reply == reply_text:
                start = min(sent_chunks or 0, len(chunks))
            sent, sent_count, error = send_reply_to_feishu(
                chat_id, chunks, start=start)
            conn = _connect()
            try:
                if not sent:
                    print(f"[api] send to Feishu failed id={parts[1]}: {error}")
                    conn.execute(
                        "UPDATE messages SET status='send_failed', "
                        "send_error=?, sent_chunks=?, reply_text=? WHERE id=?",
                        (error, sent_count, reply_text, parts[1]),
                    )
                    conn.commit()
                    return self._json(
                        502, {"ok": False, "id": parts[1],
                              "sent_to_feishu": False,
                              "chunks": len(chunks), "sent_chunks": sent_count,
                              "send_error": error,
                              "queued_reply": reply_text}
                    )
                cur = conn.execute(
                    "UPDATE messages SET status='done', send_error='', "
                    "sent_chunks=?, reply_text=? WHERE id=? "
                    "AND status IN ('new', 'processing', 'send_failed')",
                    (len(chunks), reply_text, parts[1]),
                )
                conn.commit()
                if cur.rowcount == 0:
                    # 另一方已先标 done：本次发送已无法撤回，如实报告。
                    print(f"[api] reply id={parts[1]} already done by another worker")
                    return self._json(
                        409, {"ok": False, "id": parts[1],
                              "sent_to_feishu": True,
                              "chunks": len(chunks), "sent_chunks": sent_count,
                              "send_error": "already replied by another worker",
                              "queued_reply": reply_text}
                    )
                return self._json(
                    200, {"ok": True, "id": parts[1], "sent_to_feishu": True,
                          "chunks": len(chunks), "sent_chunks": sent_count,
                          "send_error": "",
                          "queued_reply": reply_text}
                )
            finally:
                conn.close()
        return self._json(404, {"error": "not found"})

    def log_message(self, fmt, *args):
        print("[api]", fmt % args)


if __name__ == "__main__":
    # L1：QUEUE_API_KEY 为空时拒绝启动，防配置漂移（.env 丢了该行）后
    # 接口变无鉴权；本机无鉴权调试须显式设 QUEUE_API_ALLOW_NO_AUTH=1。
    if not API_KEY and os.environ.get("QUEUE_API_ALLOW_NO_AUTH") != "1":
        print("[api] refusing to start: QUEUE_API_KEY is empty "
              "(set it in .env, or QUEUE_API_ALLOW_NO_AUTH=1 for local "
              "loopback-only testing)", file=sys.stderr)
        sys.exit(1)
    print(f"[api] listening on http://{HOST}:{PORT}  db={DB_PATH}")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
