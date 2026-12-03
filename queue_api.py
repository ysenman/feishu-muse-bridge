"""
队列 HTTP API（标准库，无额外依赖），供 Muse 定时任务调用。

    python3 queue_api.py
    curl -H "X-Api-Key: $QUEUE_API_KEY" http://127.0.0.1:8765/queue/new
    curl -X POST -H "X-Api-Key: $QUEUE_API_KEY" -H "Content-Type: application/json" \
         -d '{"reply_text":"收到，正在处理"}' http://127.0.0.1:8765/queue/1/reply

注意：本机测试用 127.0.0.1 即可。Muse 云端要调到它，必须放到公网 HTTPS
后面并加鉴权，不要把无鉴权的接口暴露到公网。
reply 接口把回复写回数据库并标记 done 后，会懒加载 gateway.send_text
把回复发回飞书，返回里 sent_to_feishu 说明是否发出。

回复发送前统一处理（参考 clawdbot-feishu）：
- Markdown 链接规范化（feishu_util.normalize_markdown_links）；
- 按 4000 字 fallback、newline 模式分块，多块依次发送；
- payload 可带 ``mentions``（[{"open_id": ..., "name": ...}]），
  @ 只挂首块，机器人自身会被过滤掉；
- 目标解析：DB 里的 chat_id 按 ``oc_`` → chat_id、``ou_`` → open_id
  归一化；chat_id 目标仍走 gateway.send_text，其余目标走
  feishu_api.send_text_message（gateway.send_text 只支持 chat_id）。

改动 queue_api.py 后需重启本服务才生效（见回报）。
"""

import json
import os
import sqlite3
import sys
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


def send_reply_to_feishu(chat_id: str, chunks) -> tuple:
    """依次发出各分块。返回 (sent_all, sent_count, error_text)。

    chat_id 目标走 gateway.send_text（原路径）；ou_/user_id 目标走
    feishu_api.send_text_message。注意 gateway.send_text 失败时只打印
    不抛错（网关实现如此），这种情况下 sent_all 仍按“无异常”计，
    详见回报。
    """
    receive_id_type, receive_id = parse_target(chat_id)
    if not receive_id:
        return False, 0, f"无效的目标 id：{chat_id!r}"
    sent = 0
    try:
        if receive_id_type == "chat_id":
            from gateway import send_text
            for chunk in chunks:
                send_text(receive_id, chunk)
                sent += 1
        else:
            token = get_tenant_access_token()
            for chunk in chunks:
                send_text_message(token, receive_id, chunk, receive_id_type)
                sent += 1
    except FeishuError as e:
        return False, sent, f"{e.msg} code={e.code} log_id={e.log_id}"
    except Exception as exc:  # noqa: BLE001 - 发消息失败要如实返回
        return False, sent, str(exc)
    return True, sent, ""


class Handler(BaseHTTPRequestHandler):
    def _auth(self):
        if not API_KEY:
            return True
        return self.headers.get("X-Api-Key") == API_KEY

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
        conn = sqlite3.connect(DB_PATH)
        try:
            if path == "/queue/new":
                cur = conn.execute(
                    "SELECT * FROM messages WHERE status='new' ORDER BY id ASC LIMIT 50"
                )
                return self._json(200, {"messages": rows_to_dicts(cur)})
            return self._json(404, {"error": "not found"})
        finally:
            conn.close()

    def do_POST(self):
        if not self._auth():
            return self._json(401, {"error": "unauthorized"})
        parts = urlparse(self.path).path.strip("/").split("/")
        # POST /queue/<id>/reply
        if len(parts) == 3 and parts[0] == "queue" and parts[2] == "reply":
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length) or b"{}")
            reply_text = payload.get("reply_text", "")
            conn = sqlite3.connect(DB_PATH)
            try:
                row = conn.execute(
                    "SELECT chat_id FROM messages WHERE id=?", (parts[1],)
                ).fetchone()
                if not row:
                    return self._json(404, {"error": "message not found"})
                conn.execute(
                    "UPDATE messages SET status='done', reply_text=? WHERE id=?",
                    (reply_text, parts[1]),
                )
                conn.commit()
            finally:
                conn.close()
            # 发回飞书：分块 + 链接规范化 + @ 只挂首块（见模块说明）。
            # 发失败也不回滚，回复已在库里，日志会记录错误。
            mentions = parse_reply_mentions(payload)
            chunks = build_reply_chunks(reply_text, mentions)
            sent, sent_count, error = send_reply_to_feishu(row[0], chunks)
            if not sent:
                print(f"[api] send to Feishu failed id={parts[1]}: {error}")
            return self._json(
                200, {"ok": True, "id": parts[1], "sent_to_feishu": sent,
                      "chunks": len(chunks), "sent_chunks": sent_count,
                      "send_error": error,
                      "queued_reply": reply_text}
            )
        return self._json(404, {"error": "not found"})

    def log_message(self, fmt, *args):
        print("[api]", fmt % args)


if __name__ == "__main__":
    print(f"[api] listening on http://{HOST}:{PORT}  db={DB_PATH}")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
