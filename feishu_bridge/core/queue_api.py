"""
队列 HTTP API（标准库，无额外依赖），供 Muse 定时任务调用。

    python3 -m feishu_bridge.core.queue_api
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

    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"))
except ImportError:
    pass


from feishu_bridge.core.feishu_api import (FeishuError, api_request, get_tenant_access_token,
                        is_retryable_send_error, send_text_message)
from feishu_bridge.core.feishu_util import (DEFAULT_TEXT_CHUNK_LIMIT, chunk_text, make_uuid,
                         normalize_markdown_links, parse_target)
from feishu_bridge.tools.mention import (BOT_OPEN_ID, MentionTarget,
                     attach_mentions_first_chunk_only)

DB_PATH = os.environ.get("QUEUE_DB", os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "messages.db"))
HOST = os.environ.get("QUEUE_API_HOST", "127.0.0.1")
PORT = int(os.environ.get("QUEUE_API_PORT", "8765"))
API_KEY = os.environ.get("QUEUE_API_KEY", "")

# 回复最长 20000 字符（L6）；认领超过 5 分钟未完成视为 worker 已崩溃，
# 由 hook 脚本放回 new（#3）；观测最长正常处理 237 秒，300 秒有余量，
# 更长的任务由 worker 调 POST /queue/<id>/renew 续认领。
MAX_REPLY_CHARS = 20000
CLAIM_TIMEOUT_SECS = 300


_MIGRATE_LOCK = threading.Lock()


def ensure_columns(conn):
    """#2/#3 新增列的迁移：gateway.init_db 也做同样检查，这里是
    queue_api 直连旧库时的兜底，否则 UPDATE 新列会报错。
    锁 + duplicate-column 容忍：多线程并发请求时两个连接可能同时
    看到列缺失、同时 ALTER（实测会报 duplicate column）。"""
    with _MIGRATE_LOCK:
        # 启动时直连全新库（messages 表尚不存在）时先建表，否则下面的
        # ALTER 会报 no such table；老库不受影响（IF NOT EXISTS）。
        # 列定义与 gateway.init_db 的建表语句同款。
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id TEXT UNIQUE,
                chat_id TEXT,
                open_id TEXT,
                sender_name TEXT,
                message_type TEXT,
                content TEXT,
                file_key TEXT,
                file_name TEXT,
                status TEXT DEFAULT 'new',
                reply_text TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        cols = [row[1] for row in conn.execute("PRAGMA table_info(messages)")]
        for col, ddl in (
            ("send_error", "ALTER TABLE messages ADD COLUMN send_error TEXT"),
            ("sent_chunks", "ALTER TABLE messages ADD COLUMN sent_chunks INTEGER DEFAULT 0"),
            ("claimed_at", "ALTER TABLE messages ADD COLUMN claimed_at INTEGER DEFAULT 0"),
            # P0（phase 2，D-F3-06）：埋点列，与 gateway.init_db 同款。
            ("handled_by", "ALTER TABLE messages ADD COLUMN handled_by TEXT DEFAULT ''"),
            ("replied_at", "ALTER TABLE messages ADD COLUMN replied_at INTEGER"),
            ("intent", "ALTER TABLE messages ADD COLUMN intent TEXT DEFAULT ''"),
            # P1（phase 2，R-F3-01）：来源列，与 gateway.init_db 同款。
            ("source", "ALTER TABLE messages ADD COLUMN source TEXT DEFAULT 'wss'"),
            # P3b（phase 2，§4.5）：快路径失败标记，与 gateway.init_db 同款。
            ("fast_path_failed_at", "ALTER TABLE messages ADD COLUMN fast_path_failed_at INTEGER"),
            # 改进方案 D1：网关加的 Typing 表情 id，与 gateway.init_db 同款。
            ("ack_reaction_id", "ALTER TABLE messages ADD COLUMN ack_reaction_id TEXT DEFAULT ''"),
            # 改进方案 A3：自动重试计数与退避、交 agent 标记，与 gateway.init_db 同款。
            ("send_attempts", "ALTER TABLE messages ADD COLUMN send_attempts INTEGER DEFAULT 0"),
            ("retry_at", "ALTER TABLE messages ADD COLUMN retry_at INTEGER DEFAULT 0"),
            ("first_attempt_at", "ALTER TABLE messages ADD COLUMN first_attempt_at INTEGER DEFAULT 0"),
            ("needs_agent", "ALTER TABLE messages ADD COLUMN needs_agent INTEGER DEFAULT 0"),
            # 每行唤醒退避（2026-12-09 审计）：hook 按行记上次唤醒时间与
            # 次数（last_wake_at / wake_attempts），与 gateway.init_db 同款。
            ("last_wake_at", "ALTER TABLE messages ADD COLUMN last_wake_at INTEGER DEFAULT 0"),
            ("wake_attempts", "ALTER TABLE messages ADD COLUMN wake_attempts INTEGER DEFAULT 0"),
            # 重试耗尽失败告知已发送标记，与
            # gateway.init_db 同款。
            ("failure_notified", "ALTER TABLE messages ADD COLUMN failure_notified INTEGER DEFAULT 0"),
        ):
            if col not in cols:
                try:
                    conn.execute(ddl)
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e):
                        raise
        # P3b（phase 2，§4.3/§4.6）：卡片去重表与 interim 去重表，
        # 与 gateway.init_db 同款（CREATE TABLE IF NOT EXISTS，幂等）。
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS card_actions (
                action_key TEXT PRIMARY KEY,
                open_message_id TEXT NOT NULL,
                action_id TEXT NOT NULL,
                kind TEXT,
                status TEXT DEFAULT 'processing',
                operator_open_id TEXT,
                result TEXT,
                created_at_ms INTEGER,
                updated_at_ms INTEGER,
                last_row_id INTEGER
            )
            """
        )
        # P5：card_actions 是 P3b 建的表；已存在的表用 ALTER 补 last_row_id。
        _ca_cols = [row[1] for row in conn.execute(
            "PRAGMA table_info(card_actions)")]
        if "last_row_id" not in _ca_cols:
            try:
                conn.execute(
                    "ALTER TABLE card_actions ADD COLUMN last_row_id INTEGER")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e):
                    raise
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS interim_sent (
                message_id TEXT PRIMARY KEY,
                sent_at_ms INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        # 改进方案 D2：/clear 的上下文截断点，与 gateway.init_db 同款。
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_context_cutoff (
                chat_id TEXT PRIMARY KEY,
                cutoff_id INTEGER NOT NULL DEFAULT 0
            )
            """
        )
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


def _remove_ack_reaction_bg(row_id: int, message_id: str,
                            reaction_id: str) -> None:
    """D1：/reply 成功后在后台线程删 Typing 表情并清空列。

    无 reaction_id 时直接返回（快路径/卡片动作行本来就不加）。
    先调删除接口，成功才清空列；删除失败留待 maintenance 的兜底清理。
    """
    if not message_id or not reaction_id:
        return

    def _run():
        try:
            from feishu_bridge.core.feishu_api import get_tenant_access_token, remove_typing_reaction
            token = get_tenant_access_token()
            remove_typing_reaction(token, message_id, reaction_id)
        except Exception as exc:  # noqa: BLE001 - 删除失败留待兜底清理
            print(f"[api] remove ack reaction failed id={row_id}: {exc}")
            return
        try:
            conn = _connect()
            try:
                conn.execute(
                    "UPDATE messages SET ack_reaction_id='' "
                    "WHERE id=? AND ack_reaction_id=?",
                    (row_id, reaction_id))
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001 - 清列失败留待兜底清理
            print(f"[api] clear ack reaction failed id={row_id}: {exc}")

    threading.Thread(target=_run, daemon=True,
                     name="ack-reaction-remove").start()


def send_reply_to_feishu(chat_id: str, chunks, start: int = 0,
                         uuid_scope: str | None = None) -> tuple:
    """从第 start 块起依次发出各分块（断点续发，#2）。

    返回 (sent_all, sent_count, error_text)，其中 sent_count 是绝对
    块数（start + 本次实际发出的块数），失败时调用方把它写库，
    下次重试从该下标继续，而不是全文重发。
    chat_id 目标走 gateway.send_text（失败抛异常）；ou_/user_id 目标走
    feishu_api.send_text_message。

    ``uuid_scope``（A2）：传了则每块带稳定幂等键
    ``make_uuid(uuid_scope, 绝对块序号, 块内容)``，同一块在任何重试
    里生成相同 ``uuid``；不传则不带，不改变默认行为。
    """
    receive_id_type, receive_id = parse_target(chat_id)
    if not receive_id:
        return False, start, f"无效的目标 id：{chat_id!r}"
    sent = start
    try:
        if receive_id_type == "chat_id":
            from feishu_bridge.core.gateway import send_text
            for i, chunk in enumerate(chunks[start:]):
                uuid = (make_uuid(uuid_scope, start + i, chunk)
                        if uuid_scope else None)
                send_text(receive_id, chunk, uuid=uuid)
                sent += 1
        else:
            token = get_tenant_access_token()
            for i, chunk in enumerate(chunks[start:]):
                uuid = (make_uuid(uuid_scope, start + i, chunk)
                        if uuid_scope else None)
                send_text_message(token, receive_id, chunk, receive_id_type,
                                  uuid=uuid)
                sent += 1
    except FeishuError as e:
        return False, sent, f"{e.msg} code={e.code} log_id={e.log_id}"
    except Exception as exc:  # noqa: BLE001 - 发消息失败要如实返回
        return False, sent, str(exc)
    return True, sent, ""


# A3（改进方案 rev3）：发送失败由 queue_api 自动退避重试。
RETRY_INTERVAL_SECS = 15
RETRY_MAX_ATTEMPTS = 8
RETRY_WINDOW_SECS = 3600  # 从第一次发送尝试起超过 1 小时不再自动重试
RETRY_BASE_DELAY_SECS = 30
RETRY_MAX_DELAY_SECS = 600


def retry_delay_secs(failures: int) -> int:
    """第 failures 次失败后、下次重试前的等待秒数（failures 从 1 数）。
    30、60、120、240、480、600、600、600……8 次累计约 45 分钟。"""
    if failures < 1:
        failures = 1
    return min(RETRY_BASE_DELAY_SECS * (2 ** (failures - 1)),
               RETRY_MAX_DELAY_SECS)


def _mark_needs_agent(row_id: int) -> None:
    conn = _connect()
    try:
        conn.execute("UPDATE messages SET needs_agent=1 WHERE id=?",
                     (row_id,))
        conn.commit()
    finally:
        conn.close()


def _notify_send_failure(row_id: int, chat_id: str, reply_text: str) -> None:
    """重试耗尽后确定性地发一条失败告知（每行只发一次）。

    发给原消息所在的会话，带回复正文前 40 字，方便用户认出是哪条。
    发送失败不抛错（只记日志），标记不写——hook 会唤醒 worker，
    worker 按提示词向用户说明发送失败。成功才写 failure_notified=1。
    """
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT failure_notified FROM messages WHERE id=?", (row_id,)
        ).fetchone()
        if not row or row[0]:
            return
    finally:
        conn.close()
    excerpt = (reply_text or "").strip().replace("\n", " ")[:40]
    text = "这条回复发送失败，已重试多次仍未成功，请检查后重发一次。"
    if excerpt:
        text = (f"这条回复发送失败，已重试多次仍未成功：{excerpt}……"
                "请检查后重发一次。")
    try:
        from feishu_bridge.core.gateway import send_text
        send_text(chat_id, text)
    except Exception as exc:  # noqa: BLE001（发送失败留给 worker 汇报）
        print(f"[retry] failure notice send failed id={row_id}: {exc}")
        return
    conn = _connect()
    try:
        conn.execute(
            "UPDATE messages SET failure_notified=1 WHERE id=?", (row_id,))
        conn.commit()
    finally:
        conn.close()


def _give_up(row_id: int, chat_id: str, reply_text: str) -> None:
    """重试耗尽：交 agent + 发失败告知（每行只发一次）。"""
    _mark_needs_agent(row_id)
    _notify_send_failure(row_id, chat_id, reply_text)


def _retry_one(row_id: int, send_fn, now: int):
    """重试一行 send_failed。返回 (attempted, done, gave_up)。"""
    conn = _connect()
    try:
        # 租约：60 秒内只有拿到租约的一方发送；first_attempt_at 为 0
        # 的老行在这里补成 now（1 小时窗口从被重试线程首次见到算起）。
        cur = conn.execute(
            "UPDATE messages SET retry_at=?, "
            "first_attempt_at=CASE WHEN first_attempt_at IS NULL "
            "OR first_attempt_at=0 THEN ? ELSE first_attempt_at END "
            "WHERE id=? AND status='send_failed' AND retry_at<=?",
            (now + 60, now, row_id, now),
        )
        conn.commit()
        if cur.rowcount != 1:
            return False, False, False
        row = conn.execute(
            "SELECT status, chat_id, reply_text, sent_chunks, "
            "send_attempts, first_attempt_at, message_id, "
            "ack_reaction_id FROM messages WHERE id=?",
            (row_id,),
        ).fetchone()
    finally:
        conn.close()
    if not row or row[0] != "send_failed":
        return False, False, False
    (_status, chat_id, reply_text, sent_chunks, attempts,
     first_attempt_at, message_id, ack_reaction_id) = row
    # 超过 1 小时：不再重试，交 agent（hook 下轮唤醒）+ 发失败告知。
    if first_attempt_at and now - first_attempt_at > RETRY_WINDOW_SECS:
        _give_up(row_id, chat_id, reply_text)
        return True, False, True
    if (attempts or 0) >= RETRY_MAX_ATTEMPTS:
        _give_up(row_id, chat_id, reply_text)
        return True, False, True
    chunks = build_reply_chunks(reply_text, [])
    sent, sent_count, error = send_fn(
        chat_id, chunks, start=sent_chunks or 0,
        uuid_scope=f"q{row_id}")
    conn = _connect()
    try:
        if sent:
            cur = conn.execute(
                "UPDATE messages SET status='done', send_error='', "
                "sent_chunks=?, reply_text=?, replied_at=? WHERE id=? "
                "AND status='send_failed'",
                (len(chunks), reply_text, int(time.time() * 1000), row_id),
            )
            conn.commit()
            if cur.rowcount == 1:
                # 与 /reply 成功路径一致：后台线程删 Typing。
                _remove_ack_reaction_bg(row_id, message_id or "",
                                        ack_reaction_id or "")
                return True, True, False
            # 已被另一方先标 done：本次发送已无法撤回，A2 的 uuid
            # 保证飞书侧只有一条。
            print(f"[retry] row {row_id} already done by another worker")
            return True, True, False
        new_attempts = (attempts or 0) + 1
        if not is_retryable_send_error(error):
            needs_agent, delay = 1, 0
        elif new_attempts >= RETRY_MAX_ATTEMPTS:
            needs_agent, delay = 1, 0
        else:
            needs_agent, delay = 0, retry_delay_secs(new_attempts)
        conn.execute(
            "UPDATE messages SET send_error=?, sent_chunks=?, "
            "send_attempts=?, retry_at=?, needs_agent=? WHERE id=?",
            (error, sent_count, new_attempts, now + delay,
             needs_agent, row_id),
        )
        conn.commit()
        if needs_agent:
            # 重试耗尽（不可重试错误或第 8 次失败）：发失败告知。
            _notify_send_failure(row_id, chat_id, reply_text)
        return True, False, bool(needs_agent)
    finally:
        conn.close()


def retry_failed_replies(send_fn=None, now=None):
    """A3：扫一轮 send_failed 行，能重试的发一次。

    返回 (attempted, sent_ok, given_up)。
    send_fn 缺省用 send_reply_to_feishu；单测注入替身，签名一致：
    (chat_id, chunks, start, uuid_scope) -> (sent, sent_count, error)。
    只扫 reply_text 非空、可重试、未交 agent 的行；卡片动作行
    （reply_text 为空）由 hook 第 1 段的执行器处理，不进这里。
    """
    now = int(now if now is not None else time.time())
    if send_fn is None:
        send_fn = send_reply_to_feishu
    attempted = sent_ok = given_up = 0
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id FROM messages WHERE status='send_failed' "
            "AND reply_text IS NOT NULL AND reply_text<>'' "
            "AND retry_at<=? AND send_attempts<? AND needs_agent=0 "
            "ORDER BY id ASC",
            (now, RETRY_MAX_ATTEMPTS),
        ).fetchall()
    finally:
        conn.close()
    for (row_id,) in rows:
        try:
            did, done, gave_up = _retry_one(row_id, send_fn, now)
        except Exception as exc:  # noqa: BLE001 - 单行失败不杀整轮
            print(f"[retry] row {row_id} failed: {exc}")
            continue
        attempted += 1 if did else 0
        sent_ok += 1 if done else 0
        given_up += 1 if gave_up else 0
    return attempted, sent_ok, given_up


def retry_loop(stop_event, send_fn=None,
               interval: int = RETRY_INTERVAL_SECS) -> None:
    """A3：15 秒一轮扫 send_failed 行重试。daemon 线程用；单轮异常不杀线程。"""
    while not stop_event.is_set():
        try:
            retry_failed_replies(send_fn=send_fn)
        except Exception as exc:  # noqa: BLE001 - 单轮失败不杀线程
            print(f"[retry] sweep failed: {exc}")
        stop_event.wait(interval)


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
        # 不做同会话串行：长任务会堵住整个会话。同一会话的多条消息
        # 可以同时被不同 worker 认领、并行处理，回复顺序不保证与消息
        # 顺序一致；各行靠 claim 租约（300 秒 + renew）防重复。
        if len(parts) == 3 and parts[0] == "queue" and parts[2] == "claim":
            if not parts[1].isdigit():
                return self._json(400, {"error": "invalid id"})
            conn = _connect()
            try:
                row = conn.execute(
                    "SELECT id FROM messages WHERE id=?",
                    (parts[1],)
                ).fetchone()
                if not row:
                    return self._json(404, {"error": "message not found"})
                cur = conn.execute(
                    "UPDATE messages SET status='processing', "
                    "claimed_at=? WHERE id=? "
                    "AND status IN ('new', 'send_failed')",
                    (int(time.time()), parts[1]),
                )
                conn.commit()
                if cur.rowcount == 0:
                    return self._json(409, {"error": "already claimed or replied"})
                return self._json(200, {"ok": True, "id": parts[1],
                                        "status": "processing"})
            finally:
                conn.close()
        # POST /queue/<id>/renew（K）：长任务续认领——仅当 status='processing'
        # 时把 claimed_at 刷新为 now，防 hook 的认领超时把活着的 worker
        # 的行放回 new。行不存在 404；非 processing 状态 409。
        if len(parts) == 3 and parts[0] == "queue" and parts[2] == "renew":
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
                    "UPDATE messages SET claimed_at=? "
                    "WHERE id=? AND status='processing'",
                    (int(time.time()), parts[1]),
                )
                conn.commit()
                if cur.rowcount == 0:
                    return self._json(409, {"error": "not processing"})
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
            # P3a（R-F3-12）：快路径回复成功时写 handled_by='fast-path:<命令>'。
            handled_by = payload.get("handled_by", "")
            if not isinstance(handled_by, str):
                return self._json(400, {"error": "handled_by must be a string"})
            conn = _connect()
            try:
                row = conn.execute(
                    "SELECT chat_id, status, sent_chunks, reply_text, "
                    "message_id, ack_reaction_id "
                    "FROM messages WHERE id=?", (parts[1],)
                ).fetchone()
                if not row:
                    return self._json(404, {"error": "message not found"})
                (chat_id, status, sent_chunks, stored_reply, message_id,
                 ack_reaction_id) = row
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
                chat_id, chunks, start=start, uuid_scope=f"q{parts[1]}")
            conn = _connect()
            try:
                if not sent:
                    print(f"[api] send to Feishu failed id={parts[1]}: {error}")
                    # A3：记首次发送尝试时间（1 小时重试窗口从这里算）；
                    # 不可重试的错误立刻标 needs_agent=1，hook 下轮直接唤醒
                    # agent，不要等 8 次用完。
                    needs_agent = (0 if is_retryable_send_error(error)
                                   else 1)
                    conn.execute(
                        "UPDATE messages SET status='send_failed', "
                        "send_error=?, sent_chunks=?, reply_text=?, "
                        "first_attempt_at=CASE WHEN first_attempt_at IS NULL "
                        "OR first_attempt_at=0 THEN ? ELSE first_attempt_at "
                        "END, needs_agent=? WHERE id=?",
                        (error, sent_count, reply_text, int(time.time()),
                         needs_agent, parts[1]),
                    )
                    conn.commit()
                    return self._json(
                        502, {"ok": False, "id": parts[1],
                              "sent_to_feishu": False,
                              "chunks": len(chunks), "sent_chunks": sent_count,
                              "send_error": error,
                              "queued_reply": reply_text}
                    )
                if handled_by:
                    cur = conn.execute(
                        "UPDATE messages SET status='done', send_error='', "
                        "sent_chunks=?, reply_text=?, replied_at=?,"
                        " handled_by=? WHERE id=? "
                        "AND status IN ('new', 'processing', 'send_failed')",
                        (len(chunks), reply_text, int(time.time() * 1000),
                         handled_by, parts[1]),
                    )
                else:
                    cur = conn.execute(
                        "UPDATE messages SET status='done', send_error='', "
                        "sent_chunks=?, reply_text=?, replied_at=? WHERE id=? "
                        "AND status IN ('new', 'processing', 'send_failed')",
                        (len(chunks), reply_text, int(time.time() * 1000),
                         parts[1]),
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
                # D1：回复成功后在后台线程删 Typing 表情。
                _remove_ack_reaction_bg(int(parts[1]), message_id or "",
                                        ack_reaction_id or "")
                return self._json(
                    200, {"ok": True, "id": parts[1], "sent_to_feishu": True,
                          "chunks": len(chunks), "sent_chunks": sent_count,
                          "send_error": "",
                          "queued_reply": reply_text}
                )
            finally:
                conn.close()
        # POST /queue/<id>/release（P3b，D-F3-11）：
        # 仅当 status='processing' 时置回 'new' 并清空 claimed_at；
        # 行已是 new/done/send_failed 时直接返回 ok（幂等）。
        # 请求体可选 {"reason": "fast_path_failed"}：写 fast_path_failed_at
        # = now（毫秒）；分类器跳过非空的行，防放回后无限重试。
        if len(parts) == 3 and parts[0] == "queue" and parts[2] == "release":
            if not parts[1].isdigit():
                return self._json(400, {"error": "invalid id"})
            payload, err = self._read_json_body()
            if err is not None:
                return self._json(400, err)
            conn = _connect()
            try:
                row = conn.execute(
                    "SELECT status FROM messages WHERE id=?", (parts[1],)
                ).fetchone()
                if not row:
                    return self._json(404, {"error": "message not found"})
                if row[0] == "processing":
                    if payload.get("reason") == "fast_path_failed":
                        conn.execute(
                            "UPDATE messages SET status='new', claimed_at=NULL,"
                            " fast_path_failed_at=? WHERE id=?",
                            (int(time.time() * 1000), parts[1]),
                        )
                    else:
                        conn.execute(
                            "UPDATE messages SET status='new', claimed_at=NULL"
                            " WHERE id=?",
                            (parts[1],),
                        )
                    conn.commit()
                return self._json(
                    200, {"ok": True, "id": parts[1], "released": row[0] == "processing"}
                )
            finally:
                conn.close()
        # POST /queue/<id>/card-done（P3b/P5，D-F5-06）：
        # 读行（content JSON 里取 open_message_id）→ PATCH 飞书更新卡片
        # 为终态 → 成功才标 done；PATCH 失败 → send_failed + 502。
        # 请求体可选 {"card": <卡片 JSON 对象>}；不带 card 时只标 done。
        if len(parts) == 3 and parts[0] == "queue" and parts[2] == "card-done":
            if not parts[1].isdigit():
                return self._json(400, {"error": "invalid id"})
            payload, err = self._read_json_body()
            if err is not None:
                return self._json(400, err)
            card = payload.get("card")
            if card is not None and not isinstance(card, dict):
                return self._json(400, {"error": "card must be an object"})
            conn = _connect()
            try:
                row = conn.execute(
                    "SELECT content, status FROM messages WHERE id=?",
                    (parts[1],),
                ).fetchone()
                if not row:
                    return self._json(404, {"error": "message not found"})
                content, status = row
                if status not in ("new", "processing", "send_failed"):
                    return self._json(409, {"error": "already replied"})
                try:
                    data = json.loads(content or "{}")
                    open_message_id = data.get("open_message_id", "")
                except (ValueError, TypeError):
                    open_message_id = ""
                if not open_message_id:
                    return self._json(
                        400, {"error": "row content has no open_message_id"})
            finally:
                conn.close()
            if card:
                # 先 PATCH 卡片；PATCH 失败不标 done，行置 send_failed。
                try:
                    token = get_tenant_access_token()
                    api_request(
                        "PATCH", f"/im/v1/messages/{open_message_id}", token,
                        "update card",
                        body={"content": json.dumps(card, ensure_ascii=False)},
                    )
                except Exception as e:  # noqa: BLE001（FeishuError 或网络错误）
                    print(f"[api] card-done PATCH failed id={parts[1]}: {e}")
                    conn = _connect()
                    try:
                        conn.execute(
                            "UPDATE messages SET status='send_failed',"
                            " send_error=? WHERE id=?",
                            (str(e), parts[1]),
                        )
                        conn.commit()
                    finally:
                        conn.close()
                    return self._json(
                        502, {"ok": False, "id": parts[1],
                              "send_error": str(e)})
            conn = _connect()
            try:
                cur = conn.execute(
                    "UPDATE messages SET status='done', send_error='',"
                    " replied_at=? WHERE id=? "
                    "AND status IN ('new', 'processing', 'send_failed')",
                    (int(time.time() * 1000), parts[1]),
                )
                conn.commit()
                if cur.rowcount == 0:
                    return self._json(
                        409, {"ok": False, "id": parts[1],
                              "send_error": "already replied by another worker"})
                return self._json(200, {"ok": True, "id": parts[1]})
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
    # 先建一次连接跑 ensure_columns（含 ack_reaction_id 迁移），再起维护
    # 线程：否则维护线程首轮 sweep 可能抢在建列之前，误报一条
    # "no such column"（下一轮自愈，但日志里多一条假错误）。
    _init_conn = _connect()
    _init_conn.close()
    # 改进方案 D1+B2(b)：后台维护线程（60 秒周期）：兜底清理残留 Typing
    # 表情 + 日志轮转。daemon 线程，进程退出即停。
    from feishu_bridge.core.maintenance import maintenance_loop
    _stop = threading.Event()
    threading.Thread(
        target=maintenance_loop,
        args=(DB_PATH,
              os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "logs"),
              _stop),
        daemon=True, name="maintenance").start()
    # A3：发送失败自动退避重试（15 秒一轮），与 maintenance 线程共用停止事件。
    threading.Thread(
        target=retry_loop,
        args=(_stop,),
        daemon=True, name="send-retry").start()
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
