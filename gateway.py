"""
飞书 × Muse 中间网关：飞书长连接收消息 -> SQLite 队列。

按腾讯云文章《OpenClaw 接入飞书十步法》改编：
https://cloud.tencent.com/developer/article/2649054
文章里 OpenClaw 的飞书插件做的是同一件事：wss 长连接收
im.message.receive_v1，再把消息交给本地 Agent。
这里 Agent 换成 Muse，但 Muse 没有 inbound 聊天 API，
所以本文件只负责“收进来、存队列、发回去”，
回复由 Muse 的定时任务通过 queue_api.py 生成。

用法：
    pip install -r requirements.txt
    cp .env.example .env   # 填 FEISHU_APP_ID / FEISHU_APP_SECRET
    python3 gateway.py

注意：
- 长连接客户端 (lark.ws.Client) 只能接收事件，不能发消息；
  发消息要用普通的 lark.Client（REST）。
- 飞书事件 3 秒超时会重试：回调里只做入队、立即返回，
  不要在回调里同步调大模型 / 等回复，并用 message_id 去重。
"""

import json
import os
import queue
import sqlite3
import threading
import time
from dataclasses import dataclass

import lark_oapi as lark
from lark_oapi.api.im.v1 import (
    CreateMessageRequest,
    CreateMessageRequestBody,
    GetMessageRequest,
    P2ImMessageReceiveV1,
)

from prune_old_frames import prune_old_frames

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass  # 没有 python-dotenv 时直接读环境变量


@dataclass
class Config:
    app_id: str = os.environ.get("FEISHU_APP_ID", "")
    app_secret: str = os.environ.get("FEISHU_APP_SECRET", "")
    db_path: str = os.environ.get("QUEUE_DB", "messages.db")
    download_dir: str = os.environ.get("DOWNLOAD_DIR", "./downloads")
    dm_chat_id: str = os.environ.get("FEISHU_DM_CHAT_ID", "")
    allowed_open_ids: set = None

    def __post_init__(self):
        raw = os.environ.get("ALLOWED_OPEN_IDS", "").strip()
        self.allowed_open_ids = {x.strip() for x in raw.split(",") if x.strip()}


CONFIG = Config()

# 这台机器（Muse VM）出站必须走环境里的 HTTPS 代理，直连飞书 wss 会
# 报 SSL WRONG_VERSION_NUMBER。lark-oapi 1.9.0 的 ws 客户端会把
# proxy 强制设成 None，所以这里打补丁，改回走代理。实测：直连失败，
# proxy=HTTPS_PROXY 时 wss://msg-frontier.feishu.cn 能连上。
# 在你自己的电脑/服务器上跑时，有代理就走代理，没有就直连，不影响。
try:
    import lark_oapi.ws.client as _ws_client_mod

    _orig_ws_kwargs = _ws_client_mod._ws_connect_kwargs

    def _ws_kwargs_with_proxy(connection_headers=None):
        kwargs = _orig_ws_kwargs(connection_headers)
        proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
        if proxy:
            kwargs["proxy"] = proxy
        return kwargs

    _ws_client_mod._ws_connect_kwargs = _ws_kwargs_with_proxy
except Exception as _exc:  # noqa: BLE001 - 补丁失败时让 SDK 按原样跑
    print(f"[gateway] ws proxy patch skipped: {_exc}")


def init_db(path: str) -> sqlite3.Connection:
    # #11：WAL + busy_timeout + connect timeout=10，让两进程并发写
    # （网关入队 vs queue_api 回复标记）不再 5 秒就报 database is locked。
    # WAL 是库级持久属性，任一连接设置一次即生效；每处都设防新库漏配。
    # 注意：WAL 会产生 -wal/-shm 附加文件，备份 messages.db 时须先
    # checkpoint（PRAGMA wal_checkpoint(TRUNCATE)）或连同附加文件一起拷。
    conn = sqlite3.connect(path, check_same_thread=False, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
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
    # 回补用：飞书消息的 create_time（毫秒）。老库没有该列时补上，
    # 旧行默认 0；enqueue() 写入新消息时一并存。
    cols = [row[1] for row in conn.execute("PRAGMA table_info(messages)")]
    if "create_time_ms" not in cols:
        conn.execute("ALTER TABLE messages ADD COLUMN create_time_ms INTEGER DEFAULT 0")
    # 队列可靠性（#2/#3）：老库没有这几列时补上。send_error 记录最近一次
    # 发送失败原因；sent_chunks 记录已发出的分块数（断点续发用）；
    # claimed_at 是认领时间的 epoch 秒（0 = 未认领）。
    # duplicate-column 容忍：网关与 queue_api 可能同时迁移同一库。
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
    # P2：消息表索引。hook / queue_api 的 status='new' 扫描与回补的
    # created_at 范围查询走索引；13 行时收益为零，长期卫生用。
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_status_id "
        "ON messages(status, id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_created_at "
        "ON messages(created_at)")
    # L3：已 flush 的转发去重表。ForwardedCoalescer 的 _flushed 集合
    # 只在内存里（10 分钟 TTL），网关重启后清空；此表让重启窗口内
    # 的重推仍能去重。companion/pending 状态仍只在内存里（已知限制）。
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS forwarded_flushed (
            chat_id TEXT NOT NULL,
            forwarded_id TEXT NOT NULL,
            flushed_at_ms INTEGER NOT NULL,
            PRIMARY KEY (chat_id, forwarded_id)
        )
        """
    )
    conn.commit()
    return conn


def prune_old_messages(conn: sqlite3.Connection, days: int = 30) -> int:
    """P2：清理 30 天前已 done 的消息（只删 done，new/send_failed/
    processing 绝不动）。回补文本去重只看 2 小时窗口，不受影响。
    返回删除行数；调用方在网关启动时执行一次，不要放进 5 秒 hook。
    删前须先备份 messages.db（见 P2 核查结论）。"""
    cur = conn.execute(
        "DELETE FROM messages WHERE status='done' "
        "AND created_at < datetime('now', ?)",
        (f"-{int(days)} days",),
    )
    conn.commit()
    return cur.rowcount


DB = init_db(CONFIG.db_path)
DB_LOCK = threading.Lock()


# --- wss 心跳（断线自愈） --------------------------------------------------
# 网关把连接状态写进 wss_status.json，供看门狗判断网关是否失联：
# {"connected": bool, "conn_id": str, "connected_at": 毫秒时间戳,
#  "last_heartbeat_at": 毫秒时间戳, "last_event_at": 毫秒时间戳,
#  "last_backfill": {"at": 毫秒时间戳, "window_minutes": 60,
#                   "found": N, "enqueued": N} 或 null}
# 连接状态来源（lark-oapi ws.Client 的公开行为，不改 SDK）：
# - on_reconnecting / on_reconnected 回调：断开 / 重连成功时触发；
# - 监控线程轮询 ws_client._conn_id：SDK 在 _connect() 成功时赋值，
#   在 _disconnect() 时清成 ""，所以非空即已连接，能覆盖初始连接。
# 心跳线程每 30 秒刷新 last_heartbeat_at，但仅当 connected 为真；
# 写文件一律 try/except，写失败绝不影响主循环。
WSS_STATUS_FILE = os.environ.get("WSS_STATUS_FILE", "wss_status.json")
WSS_HEARTBEAT_INTERVAL_S = 30
WSS_STALE_MS = 180_000
WSS_MONITOR_POLL_S = 5


class WssStatus:
    """wss 连接状态，线程安全；写文件失败只记日志，永不抛错。"""

    def __init__(self, path: str = WSS_STATUS_FILE):
        self.path = path
        self._lock = threading.Lock()
        self.data = {"connected": False, "conn_id": "", "connected_at": 0,
                     "last_heartbeat_at": 0, "last_event_at": 0,
                     "last_backfill": None}

    def _write(self) -> None:
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except Exception as exc:  # noqa: BLE001 - 状态写失败不影响主循环
            print(f"[wss-status] write failed: {exc}")

    def update(self, **kw) -> None:
        with self._lock:
            self.data.update(kw)
            self._write()

    def mark_connected(self, conn_id: str = "") -> None:
        now = int(time.time() * 1000)
        with self._lock:
            self.data.update({"connected": True, "conn_id": conn_id or "",
                              "connected_at": now, "last_heartbeat_at": now})
            self._write()

    def mark_disconnected(self) -> None:
        with self._lock:
            self.data["connected"] = False
            self._write()

    def mark_event(self) -> None:
        with self._lock:
            self.data["last_event_at"] = int(time.time() * 1000)
            self._write()

    def heartbeat(self) -> None:
        with self._lock:
            if self.data.get("connected"):
                self.data["last_heartbeat_at"] = int(time.time() * 1000)
                self._write()

    def set_backfill(self, summary: dict) -> None:
        with self._lock:
            self.data["last_backfill"] = summary
            self._write()


WSS_STATUS = WssStatus()


def is_wss_stale(status_data, now_ms: int, stale_ms: int = WSS_STALE_MS) -> bool:
    """心跳过期判定（看门狗 bash 侧同款规则）：未连接，或心跳超过
    stale_ms 未刷新，或数据缺失/非法，都算失联。"""
    if not isinstance(status_data, dict):
        return True
    if not status_data.get("connected"):
        return True
    try:
        last = int(status_data.get("last_heartbeat_at") or 0)
    except (TypeError, ValueError):
        return True
    return now_ms - last > stale_ms


def _wss_monitor_loop(ws_client, status: WssStatus, stop_event: threading.Event) -> None:
    """轮询 ws_client._conn_id，发现初始连接与回调漏掉的重连。"""
    last_conn_id = ""
    while not stop_event.is_set():
        try:
            conn_id = getattr(ws_client, "_conn_id", "") or ""
        except Exception:  # noqa: BLE001 - 取不到只当未连接
            conn_id = ""
        if conn_id and conn_id != last_conn_id:
            last_conn_id = conn_id
            status.mark_connected(conn_id)
        elif not conn_id and last_conn_id:
            # L2：_conn_id 被清空（SDK _disconnect 时清成 ""）时也要
            # 置 disconnected，否则 connected 会卡在 True、心跳一直新鲜，
            # 看门狗永远看不到失联。SDK 每次清 _conn_id 前后都会触发
            # on_reconnecting，但监控线程补这一支防回调漏掉的极端路径。
            last_conn_id = ""
            status.mark_disconnected()
        stop_event.wait(WSS_MONITOR_POLL_S)


def _wss_heartbeat_loop(status: WssStatus, stop_event: threading.Event) -> None:
    """每 30 秒刷新心跳；仅当 connected 为真时写 last_heartbeat_at。"""
    while not stop_event.is_set():
        status.heartbeat()
        stop_event.wait(WSS_HEARTBEAT_INTERVAL_S)

# --- 第 16 项：逐群串行队列 -----------------------------------------------
# 按 chat_id 的串行任务链（对应 clawdbot-feishu monitor.ts 的
# createChatQueue）：同一 chat_id 的消息按提交顺序串行执行，不同
# chat_id 各有自己的队列/工作线程，可并发；单条任务抛错只记日志，
# 不阻塞该群的下一条。工作线程空闲 60 秒后退出，避免常驻线程泄漏；
# 下一条消息来时按需重建。只管“处理顺序”，去重与过期逻辑不动。
_CHAT_QUEUES: dict[str, queue.Queue] = {}
_CHAT_QUEUES_LOCK = threading.Lock()
_CHAT_WORKER_IDLE_TIMEOUT = 60.0


def _chat_worker(chat_id: str, q: "queue.Queue") -> None:
    while True:
        try:
            fn, done = q.get(timeout=_CHAT_WORKER_IDLE_TIMEOUT)
        except queue.Empty:
            with _CHAT_QUEUES_LOCK:
                # 只有本队列仍注册且确实为空时才退出；提交与退出
                # 共用同一把锁，不会丢掉刚入队的任务。
                if _CHAT_QUEUES.get(chat_id) is q and q.empty():
                    del _CHAT_QUEUES[chat_id]
                    return
                continue
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - 单条失败不阻塞下一条
            print(f"[chat-queue] chat={chat_id} task failed: {exc}")
        finally:
            q.task_done()
            done.set()


def run_serial_per_chat(chat_id: str, fn) -> threading.Event:
    """把 fn 提交到 chat_id 的串行队列，返回其完成事件。

    同一 chat_id 的 fn 按提交顺序执行；不同 chat_id 互不阻塞。
    fn 抛错时事件照常置位，下一条继续执行。
    """
    done = threading.Event()
    with _CHAT_QUEUES_LOCK:
        q = _CHAT_QUEUES.get(chat_id)
        if q is None:
            q = queue.Queue()
            _CHAT_QUEUES[chat_id] = q
            threading.Thread(
                target=_chat_worker,
                args=(chat_id, q),
                daemon=True,
                name=f"chat-queue-{chat_id}",
            ).start()
        q.put((fn, done))
    return done


# --- 第 23 项：引用上下文 -------------------------------------------------
# parent_id 存在时取被引用消息拼 [Replying to: "…"]；取不到只跳过，
# 绝不报错阻塞。引用摘要上限 200 字符，换行压成空格。
REPLY_QUOTE_MAX_LEN = 200


def attach_reply_context(text: str, quoted: str) -> str:
    """把被引用内容的摘要以前缀拼进正文；已包含该引用时不再重复拼。"""
    quoted = (quoted or "").strip()
    if not quoted:
        return text
    if quoted in text:
        return text
    if len(quoted) > REPLY_QUOTE_MAX_LEN:
        quoted = quoted[:REPLY_QUOTE_MAX_LEN].rstrip() + "…"
    return f'[Replying to: "{quoted}"]\n{text}'


def _fetch_parent_via_sdk(parent_id: str) -> tuple[str, str]:
    """用 lark-oapi 取单条被引用消息，返回 (msg_type, raw_content)。

    接口以 SDK 为准：GetMessageRequest.builder().message_id(..)，
    client.im.v1.message.get(req)，resp.data.items[0] 为 Message，
    正文在 .body.content。任何异常由调用方处理，这里直接抛出。
    """
    client = lark.Client.builder().app_id(CONFIG.app_id).app_secret(CONFIG.app_secret).build()
    req = GetMessageRequest.builder().message_id(parent_id).build()
    resp = client.im.v1.message.get(req)
    if not resp.success():
        raise RuntimeError(f"get message failed: {resp.code} {resp.msg}")
    items = (resp.data.items or []) if resp.data else []
    if not items:
        raise RuntimeError("get message returned no items")
    parent = items[0]
    body = getattr(parent, "body", None)
    return parent.msg_type or "", (body.content if body else "") or ""


def fetch_parent_text(parent_id: str, fetch_fn=None) -> str:
    """取被引用消息的文本摘要；取不到返回 ""，永不抛错阻塞主流程。

    fetch_fn(parent_id) -> (msg_type, raw_content)，可注入测试替身；
    省略时走 _fetch_parent_via_sdk。
    """
    if not parent_id:
        return ""
    try:
        msg_type, raw = (fetch_fn or _fetch_parent_via_sdk)(parent_id)
        text, _file_key, _file_name = parse_content(msg_type, raw)
        return " ".join(text.split())
    except Exception as exc:  # noqa: BLE001 - 引用取不到只跳过
        print(f"[reply] parent fetch skipped {parent_id}: {exc}")
        return ""

# 消息过期丢弃：create_time 距现在超过该值（毫秒）直接丢弃，
# 防网关重启后飞书重放旧消息。按 clawdbot-feishu 的
# DEFAULT_MAX_MESSAGE_AGE_MS=300_000。
MAX_MESSAGE_AGE_MS = 300_000


def is_stale(create_time, now_ms: int) -> bool:
    """create_time 为飞书事件消息的毫秒时间戳；拿不到则不丢弃。"""
    if not create_time:
        return False
    try:
        ts = int(create_time)
    except (TypeError, ValueError):
        return False
    if ts < 10**12:  # 容错：若给的是秒级时间戳，转毫秒
        ts *= 1000
    return now_ms - ts > MAX_MESSAGE_AGE_MS


def enqueue(message_id, chat_id, open_id, message_type, content, file_key="", file_name="",
            create_time_ms=0):
    """message_id 去重：飞书重试时同一条只存一次。

    #11：OperationalError（database is locked）重试 3 次、100/200/400ms
    退避并记日志；WAL + busy_timeout=10s 已能吸收短暂碰撞，这层是
    最后一道防线——重试耗尽才抛错（调用方 _chat_worker 只记日志，
    极端情况下仍可能丢消息，但比无重试时 5 秒即丢好得多）。"""
    delays = (0.1, 0.2, 0.4)
    for attempt in range(4):
        try:
            with DB_LOCK:
                cur = DB.execute(
                    """INSERT OR IGNORE INTO messages
                       (message_id, chat_id, open_id, message_type, content, file_key, file_name,
                        create_time_ms)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (message_id, chat_id, open_id, message_type, content, file_key, file_name,
                     int(create_time_ms or 0)),
                )
                DB.commit()
                return cur.rowcount == 1
        except sqlite3.OperationalError as exc:
            try:
                DB.rollback()
            except sqlite3.Error:
                pass
            if attempt >= 3:
                raise
            print(f"[enqueue] OperationalError ({exc}), retry {attempt + 1}/3 "
                  f"after {delays[attempt]}s: message_id={message_id}")
            time.sleep(delays[attempt])
    return False


def parse_content(message_type: str, raw: str) -> tuple[str, str, str]:
    """返回 (text, file_key, file_name)。只解析最常见的几种类型。"""
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return raw or "", "", ""
    if message_type == "text":
        return data.get("text", ""), "", ""
    if message_type == "image":
        return "[图片]", data.get("image_key", ""), ""
    if message_type == "file":
        return f"[文件] {data.get('file_name', '')}", data.get("file_key", ""), data.get("file_name", "")
    if message_type == "audio":
        return "[语音]", data.get("file_key", ""), data.get("file_name", "")
    if message_type == "video":
        return "[视频]", data.get("file_key", ""), data.get("file_name", "")
    if message_type == "post":
        return _parse_post(data)
    if message_type in FORWARDED_MESSAGE_TYPES:
        return _parse_forwarded_fallback(data)
    return f"[{message_type}]", "", ""


def _parse_forwarded_fallback(data: dict) -> tuple[str, str, str]:
    """转发消息事件自带内容的兜底解析：取 text 字段，post 形取正文，
    否则只留占位。正常路径是 _fetch_forwarded_via_sdk 读接口完整内容；
    这里只在接口取数失败时用，不静默丢消息。"""
    text = data.get("text")
    if isinstance(text, str) and text.strip():
        return text.strip(), "", ""
    if isinstance(data.get("content"), list):
        return _parse_post(data)
    return "[转发消息]", "", ""


def _parse_post(data: dict) -> tuple[str, str, str]:
    """解析飞书富文本 post：抽出标题、正文和图片。

    post 的 content 可能是两种形状：
    - {"title": ..., "content": [[{"tag": "text", "text": ...},
      {"tag": "img", "image_key": ...}], ...]}
    - {"zh_cn": {"title": ..., "content": [[...]]}} / en_us 同理

    返回 (text, first_image_key, "")。text 里保留正文和 [图片] 标记，
    这样队列里的 worker 不用再手动去飞书接口下载也能知道图在哪。
    """
    body = data
    if isinstance(data.get("zh_cn"), dict):
        body = data["zh_cn"]
    elif isinstance(data.get("en_us"), dict):
        body = data["en_us"]
    title = (body.get("title") or "").strip()
    rows = body.get("content") or []
    texts: list[str] = []
    image_keys: list[str] = []
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, list):
                continue
            for el in row:
                if not isinstance(el, dict):
                    continue
                tag = el.get("tag", "")
                if tag == "text":
                    if el.get("text"):
                        texts.append(str(el["text"]))
                elif tag == "a":
                    t = str(el.get("text") or "")
                    href = str(el.get("href") or "")
                    texts.append(f"{t} ({href})" if href else t)
                elif tag == "at":
                    texts.append(f"@{el.get('user_id') or el.get('name') or ''}")
                elif tag == "img":
                    key = str(el.get("image_key") or "")
                    if key:
                        image_keys.append(key)
                        texts.append("[图片]")
                elif tag in ("media", "video"):
                    key = str(el.get("file_key") or el.get("image_key") or "")
                    if key:
                        image_keys.append(key)
                    texts.append("[视频]")
                elif tag:
                    texts.append(f"[{tag}]")
    text = " ".join(t for t in texts if t).strip()
    if title:
        text = f"{title} {text}".strip() if text else title
    if not text and not image_keys:
        return "[富文本消息]", "", ""
    if image_keys and "[图片]" not in text:
        text = f"{text} [图片]".strip() if text else "[图片]"
    return text or "[富文本消息]", image_keys[0] if image_keys else "", ""


# --- 第 18 项：转发消息接收侧合并 -------------------------------------------
# 按 clawdbot-feishu bot.ts 的接收侧规则（send.ts 的 merge_forward 取数）：
# - 转发消息（forwarded / merged_forwarded / merge_forward）先调接口
#   读完整内容（merge_forward 时接口还返回全部子消息），再挂 1.5 秒
#   窗口；窗口结束才合成一条 text 事件入队，message_id 为
#   {原id}:forwarded-flush:{毫秒时间戳}；
# - 窗口内到达的跟随消息（parent_id 指向该转发消息）与之合并
#   （"\n\n---\n\n" 连接并去重），由跟随消息本身入队，挂起的 flush 取消；
# - flush 后 10 分钟内重推同一条转发直接跳过（L3：_flushed 带 TTL
#   的已 flush 集合），防 synthetic_id 时间戳不同导致重复入队、
#   重复回复；10 分钟后再次主动转发可正常入队；
# - 跟随消息若先于转发消息到达（乱序），记 companion 标记（20 秒），
#   随后到达的转发消息直接丢弃，防父子各回一次；
# - 引用回复的合并仍靠 parent_id（既有的 [Replying to] 前缀），只有
#   parent_id 指向挂起中转发消息的跟随消息才参与窗口合并，其余引用
#   不进时间窗。
# 逐群串行队列保证同一 chat 内事件按序处理，所以转发取数期间不会
# 有同群跟随消息插队；窗口 flush 经同一串行队列入队，保序。
# 已知限制：挂起中的转发消息若在窗口结束前进程退出，flush 丢失，
# 不做持久化（与 clawdbot 内存 Map 一致）。
FORWARDED_MESSAGE_TYPES = frozenset({"forwarded", "merged_forwarded", "merge_forward"})
FORWARDED_COALESCE_WINDOW_MS = 1500
FORWARDED_COMPANION_TTL_MS = 20_000
FORWARDED_FLUSH_DEDUP_TTL_MS = 600_000  # 10 分钟
# L3：已 flush 的转发去重 TTL。flush 后重推的同一条转发会生成新的
# synthetic_id（带毫秒时间戳），库的 message_id 去重挡不住，会重复
# 入队、重复回复。这里记 (chat_id, forwarded_id) → 过期时间，10 分钟
# 内重推直接跳过；10 分钟后同一条原消息被用户再次主动转发时可正常
# 入队（所以不能简单去掉 synthetic_id 里的时间戳）。


def is_forwarded_message_type(message_type: str) -> bool:
    return (message_type or "") in FORWARDED_MESSAGE_TYPES


def merge_forwarded_content(base: str, addition: str) -> str:
    """用 "\n\n---\n\n" 连接转发内容与跟随消息；一方已包含另一方时去重。"""
    base = (base or "").strip()
    addition = (addition or "").strip()
    if not addition:
        return base
    if not base:
        return addition
    if addition in base or base in addition:
        return base if len(base) >= len(addition) else addition
    return f"{base}\n\n---\n\n{addition}"


def _fetch_forwarded_via_sdk(message_id: str) -> tuple[str, str, str]:
    """用 lark-oapi 取转发消息的完整内容，返回 (text, file_key, file_name)。

    merge_forward 时接口返回首条合并消息 + 全部子消息（items[1:]），
    逐条解析后用 "\\n\\n---\\n\\n" 连接；单条转发直接解析首条。
    任何异常由调用方处理，这里直接抛出。
    """
    client = lark.Client.builder().app_id(CONFIG.app_id).app_secret(CONFIG.app_secret).build()
    req = GetMessageRequest.builder().message_id(message_id).build()
    resp = client.im.v1.message.get(req)
    if not resp.success():
        raise RuntimeError(f"get message failed: {resp.code} {resp.msg}")
    items = (resp.data.items or []) if resp.data else []
    if not items:
        raise RuntimeError("get message returned no items")
    first_type = (items[0].msg_type or "") if items else ""
    if len(items) > 1 and first_type == "merge_forward":
        parts: list[str] = []
        file_key, file_name = "", ""
        for item in items[1:]:
            body = getattr(item, "body", None)
            t, fk, fn = parse_content(item.msg_type or "", (body.content if body else "") or "")
            if t.strip():
                parts.append(t.strip())
            if not file_key and fk:
                file_key, file_name = fk, fn
        return "\n\n---\n\n".join(parts), file_key, file_name
    first = items[0]
    body = getattr(first, "body", None)
    return parse_content(first.msg_type or "", (body.content if body else "") or "")


def fetch_forwarded_text(message_id: str, fetch_fn=None) -> tuple[str, str, str]:
    """取转发消息的完整内容；取不到返回 ("", "", "")，永不抛错阻塞主流程。

    fetch_fn(message_id) -> (text, file_key, file_name)，可注入测试替身；
    省略时走 _fetch_forwarded_via_sdk。
    """
    if not message_id:
        return "", "", ""
    try:
        return (fetch_fn or _fetch_forwarded_via_sdk)(message_id)
    except Exception as exc:  # noqa: BLE001 - 取不到只回退到事件内容
        print(f"[forwarded] full fetch skipped {message_id}: {exc}")
        return "", "", ""


class ForwardedCoalescer:
    """转发消息的 1.5 秒合并窗口（§18 接收侧），线程安全。"""

    def __init__(self, window_ms=FORWARDED_COALESCE_WINDOW_MS,
                 companion_ttl_ms=FORWARDED_COMPANION_TTL_MS,
                 flushed_ttl_ms=FORWARDED_FLUSH_DEDUP_TTL_MS,
                 enqueue_fn=None, submit_serial=None, db_conn=None):
        self.window_s = window_ms / 1000.0
        self.companion_ttl_ms = companion_ttl_ms
        self.flushed_ttl_ms = flushed_ttl_ms
        self._enqueue = enqueue_fn or enqueue
        self._submit_serial = submit_serial or run_serial_per_chat
        self._lock = threading.Lock()
        self._pending: dict = {}
        self._companions: dict = {}
        # L3：已 flush 的 (chat_id, forwarded_id) -> 过期时间（毫秒）。
        # 10 分钟内重推同一条转发时跳过，防重复入队、重复回复。
        self._flushed: dict = {}
        # L3 持久化：db_conn 给定时，已 flush 记录同时写
        # forwarded_flushed 表，网关重启后仍能去重；为 None 时保持
        # 现有纯内存行为。DB 操作失败时回退到纯内存、记日志，绝不
        # 阻塞 flush。
        self._db = db_conn

    def _db_already_flushed(self, key, now_ms: int) -> bool:
        """查 forwarded_flushed 表：TTL 内已 flush 过返回 True，否则
        记一行并返回 False。须在 self._lock 内调用。DB 失败返回
        False（回退纯内存），调用方仍按内存集合去重。"""
        if self._db is None:
            return False
        try:
            cutoff = now_ms - self.flushed_ttl_ms
            self._db.execute(
                "DELETE FROM forwarded_flushed WHERE flushed_at_ms < ?",
                (cutoff,))
            row = self._db.execute(
                "SELECT 1 FROM forwarded_flushed "
                "WHERE chat_id = ? AND forwarded_id = ? "
                "AND flushed_at_ms >= ?",
                (key[0], key[1], cutoff)).fetchone()
            if row is not None:
                self._db.commit()
                return True
            self._db.execute(
                "INSERT OR REPLACE INTO forwarded_flushed "
                "(chat_id, forwarded_id, flushed_at_ms) VALUES (?, ?, ?)",
                (key[0], key[1], now_ms))
            self._db.commit()
            return False
        except Exception as exc:  # noqa: BLE001 - DB 失败只回退内存
            print(f"[recv] forwarded-flush db fallback: {exc}")
            try:
                self._db.rollback()
            except Exception:
                pass
            return False

    def reset(self):
        """测试用：取消全部挂起定时器并清空状态。"""
        with self._lock:
            for entry in self._pending.values():
                entry["timer"].cancel()
            self._pending.clear()
            self._companions.clear()
            self._flushed.clear()

    def _now_ms(self) -> int:
        return int(time.time() * 1000)

    def _prune_flushed(self, now_ms: int) -> None:
        for key, expire in list(self._flushed.items()):
            if expire <= now_ms:
                del self._flushed[key]

    def _prune_companions(self, now_ms: int) -> None:
        for key, expire in list(self._companions.items()):
            if expire <= now_ms:
                del self._companions[key]

    def mark_companion(self, chat_id: str, parent_id: str) -> None:
        """记一条跟随消息：parent_id 指向的转发消息若随后到达则跳过。"""
        if not parent_id:
            return
        now_ms = int(time.time() * 1000)
        with self._lock:
            self._prune_companions(now_ms)
            self._companions[(chat_id, parent_id)] = now_ms + self.companion_ttl_ms

    def consume_companion(self, chat_id: str, forwarded_id: str) -> bool:
        """转发消息到达时查：已有跟随消息先回过则 True（只消费一次）。"""
        now_ms = int(time.time() * 1000)
        with self._lock:
            self._prune_companions(now_ms)
            return self._companions.pop((chat_id, forwarded_id), None) is not None

    def register(self, chat_id: str, forwarded_id: str, open_id: str,
                 content: str, file_key: str = "", file_name: str = "") -> None:
        """挂起一条转发消息，窗口结束时 flush 合成 text 事件入队。
        同一 key 重复注册时取消旧定时器（与 clawdbot 一致）。"""
        key = (chat_id, forwarded_id)
        token = f"{forwarded_id}:{time.time_ns()}"
        timer = threading.Timer(self.window_s, self._flush, args=(key, token))
        timer.daemon = True
        entry = {"token": token, "timer": timer, "chat_id": chat_id,
                 "forwarded_id": forwarded_id, "open_id": open_id,
                 "content": content, "file_key": file_key, "file_name": file_name}
        with self._lock:
            self._prune_flushed(self._now_ms())
            old = self._pending.pop(key, None)
            if old is not None:
                old["timer"].cancel()
            self._pending[key] = entry
        timer.start()

    def try_merge_companion(self, chat_id: str, parent_id: str, text: str):
        """parent_id 指向挂起中转发消息时合并并返回合并后文本，否则 None。
        合并成功即取消挂起的 flush，防父子各回一次。"""
        key = (chat_id, parent_id)
        with self._lock:
            entry = self._pending.pop(key, None)
        if entry is None:
            return None
        entry["timer"].cancel()
        return merge_forwarded_content(entry["content"], text)

    def _flush(self, key, token):
        with self._lock:
            entry = self._pending.get(key)
            if entry is None or entry["token"] != token:
                return
            del self._pending[key]
            # L3：10 分钟内已 flush 过同一条转发则跳过（查 + 记在同一把
            # 锁内完成，防并发两次 flush 都通过）。过期项顺手清理。
            # 内存集合是快路径；db_conn 给定时再查 forwarded_flushed
            # 表（重启后仍去重），DB 失败时回退纯内存。
            now_ms = self._now_ms()
            self._prune_flushed(now_ms)
            if key in self._flushed:
                print(f"[recv] forwarded-flush skip dup-in-ttl {key[1]}")
                return
            if self._db_already_flushed(key, now_ms):
                self._flushed[key] = now_ms + self.flushed_ttl_ms
                print(f"[recv] forwarded-flush skip dup-in-ttl(db) {key[1]}")
                return
            self._flushed[key] = now_ms + self.flushed_ttl_ms
        chat_id = entry["chat_id"]
        synthetic_id = f"{entry['forwarded_id']}:forwarded-flush:{int(time.time() * 1000)}"
        content, file_key, file_name = entry["content"], entry["file_key"], entry["file_name"]
        open_id = entry["open_id"]

        def _do_flush():
            inserted = self._enqueue(synthetic_id, chat_id, open_id, "text",
                                     content, file_key, file_name)
            print(f"[recv] forwarded-flush {'new' if inserted else 'dup'} "
                  f"{synthetic_id} {content[:80]}")

        # 经同一 chat 的串行队列入队，保序；定时器线程不直接写库。
        self._submit_serial(chat_id, _do_flush)


FORWARD_COALESCE = ForwardedCoalescer(db_conn=DB)


# --- 启动回补（断线期间漏消息找回） -----------------------------------------
# 网关启动时（wss 启动前，走 HTTP 接口，不依赖 wss）拉取用户私聊最近
# 的消息，只把满足以下条件的入队（status='new'，SQLite 按 message_id
# 去重）：create_time 比库里已有的最大 create_time_ms 新，且在启动前
# 60 分钟以内；再加一道去重：库里 2 小时内已有文本完全相同的消息时
# 跳过（防用户已重发后又回补出重复回答）。只回补私聊，不碰群聊。
# 注意：5 分钟过期丢弃规则只针对实时收到的 wss 消息，回补不走那条。
BACKFILL_WINDOW_MINUTES = 60
BACKFILL_TEXT_DEDUP_HOURS = 2
BACKFILL_MAX_PAGES = 5
BACKFILL_PAGE_SIZE = 50


def _max_create_time_ms(conn) -> int:
    try:
        row = conn.execute("SELECT MAX(create_time_ms) FROM messages").fetchone()
        return int(row[0] or 0)
    except Exception:  # noqa: BLE001 - 列不存在等情况按 0 处理
        return 0


def _has_same_text_recently(conn, text: str, hours: int = BACKFILL_TEXT_DEDUP_HOURS) -> bool:
    """库里最近 hours 小时内是否已有文本完全相同的消息（created_at 为 UTC）。"""
    if not (text or "").strip():
        return False
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE content = ? "
            "AND created_at >= datetime('now', ?)",
            (text, f"-{int(hours)} hours")).fetchone()
        return (row[0] or 0) > 0
    except Exception:  # noqa: BLE001 - 查不到只当没有
        return False


def _sender_open_id(sender) -> str:
    """取列表接口 sender 的 open_id：id 可能是 {"open_id": ...}，
    也可能是纯字符串 open_id（id_type=open_id 时）；app 的 id 是
    cli_... 字符串，不算 open_id，返回 ""。"""
    sid = (sender or {}).get("id") or ""
    if isinstance(sid, dict):
        return sid.get("open_id") or ""
    if isinstance(sid, str) and sid.startswith("ou_"):
        return sid
    return ""


def filter_backfill_items(items, max_create_ms: int, window_start_ms: int,
                          window_end_ms: int, allowed_open_ids=None):
    """纯过滤：只保留用户本人发的、时间在窗口内、且比库里最新还新的消息，
    按 create_time 升序返回（入队后队列保持时间顺序）。"""
    kept = []
    for item in items or []:
        sender = item.get("sender") or {}
        if (sender.get("sender_type") or "") != "user":
            continue
        open_id = _sender_open_id(sender)
        if allowed_open_ids and open_id not in allowed_open_ids:
            continue
        try:
            ct = int(item.get("create_time") or 0)
        except (TypeError, ValueError):
            continue
        if ct < 10**12:  # 容错：秒级时间戳转毫秒
            ct *= 1000
        if ct <= max_create_ms:
            continue
        if ct < window_start_ms or ct > window_end_ms:
            continue
        kept.append((ct, item))
    kept.sort(key=lambda p: p[0])
    return [item for _, item in kept]


def _backfill_item_to_parts(item, fetch_forwarded=None):
    """把列表接口的一条消息转成 (message_type, text, file_key, file_name,
    parent_id)。转发消息尽量读完整内容，取不到用事件内容兜底。"""
    msg_type = item.get("msg_type", "") or ""
    body = (item.get("body") or {}).get("content", "") or ""
    text, fk, fn = parse_content(msg_type, body)
    if msg_type in FORWARDED_MESSAGE_TYPES:
        full_text, full_fk, full_fn = fetch_forwarded_text(item.get("message_id", ""),
                                                           fetch_forwarded)
        if full_text.strip():
            text, fk, fn = full_text, full_fk, full_fn
    return msg_type, text, fk, fn, item.get("parent_id") or ""


def run_backfill(conn, chat_id: str, list_fn, now_ms: int,
                 window_minutes: int = BACKFILL_WINDOW_MINUTES,
                 allowed_open_ids=None, fetch_parent=None, fetch_forwarded=None):
    """回补主流程。list_fn(page_token) -> (items, has_more, next_page_token)。
    返回 {"found": N, "enqueued": N, "skipped_dup_text": N, "chat_id": ...}。
    list_fn 失败时返回 found=0，永不抛错阻塞启动。"""
    summary = {"found": 0, "enqueued": 0, "skipped_dup_text": 0, "chat_id": chat_id}
    if not chat_id:
        print("[backfill] skipped: no FEISHU_DM_CHAT_ID")
        return summary
    window_start_ms = now_ms - int(window_minutes) * 60 * 1000
    max_create_ms = _max_create_time_ms(conn)
    page_token = ""
    pages = 0
    try:
        while pages < BACKFILL_MAX_PAGES:
            items, has_more, next_token = list_fn(page_token)
            pages += 1
            candidates = filter_backfill_items(items, max_create_ms,
                                               window_start_ms, now_ms,
                                               allowed_open_ids)
            for item in candidates:
                summary["found"] += 1
                msg_type, text, fk, fn, parent_id = _backfill_item_to_parts(
                    item, fetch_forwarded)
                if parent_id and parent_id != item.get("message_id"):
                    text = attach_reply_context(
                        text, fetch_parent_text(parent_id, fetch_parent))
                if _has_same_text_recently(conn, text):
                    summary["skipped_dup_text"] += 1
                    continue
                sender = item.get("sender") or {}
                open_id = _sender_open_id(sender)
                try:
                    ct = int(item.get("create_time") or 0)
                except (TypeError, ValueError):
                    ct = 0
                if ct < 10**12:
                    ct *= 1000
                inserted = enqueue(item.get("message_id"), chat_id, open_id,
                                   msg_type, text, fk, fn, create_time_ms=ct)
                if inserted:
                    summary["enqueued"] += 1
            if not has_more or not next_token:
                break
            page_token = next_token
    except Exception as exc:  # noqa: BLE001 - 回补失败不阻塞网关启动
        print(f"[backfill] aborted: {exc}")
    print(f"[backfill] chat={chat_id} found={summary['found']} "
          f"enqueued={summary['enqueued']} "
          f"skipped_dup_text={summary['skipped_dup_text']}")
    return summary


def _production_backfill_list_fn(chat_id: str):
    """生产环境的 list_fn：feishu_api 取 token + 分页拉历史（带白名单重试）。"""
    from feishu_api import api_request, get_tenant_access_token

    token = get_tenant_access_token()

    def list_fn(page_token):
        params = {"container_id_type": "chat", "container_id": chat_id,
                  "sort_type": "ByCreateTimeDesc", "page_size": BACKFILL_PAGE_SIZE}
        if page_token:
            params["page_token"] = page_token
        data = api_request("GET", "/im/v1/messages", token, "list messages",
                           params=params)
        return (data.get("items") or [], bool(data.get("has_more")),
                data.get("page_token") or "")

    return list_fn


def send_text(chat_id: str, text: str) -> str:
    """用 REST 客户端发文本。长连接客户端不能发消息。

    成功返回飞书 message_id；失败时打印后抛异常（调用方据此把消息
    标为 send_failed 而不是 done，见 #2）。
    """
    client = lark.Client.builder().app_id(CONFIG.app_id).app_secret(CONFIG.app_secret).build()
    req = (
        CreateMessageRequest.builder()
        .receive_id_type("chat_id")
        .request_body(
            CreateMessageRequestBody.builder()
            .receive_id(chat_id)
            .msg_type("text")
            .content(json.dumps({"text": text}, ensure_ascii=False))
            .build()
        )
        .build()
    )
    resp = client.im.v1.message.create(req)
    if not resp.success():
        print(f"[send] failed chat={chat_id}: {resp.code} {resp.msg}")
        raise RuntimeError(f"send_text failed: {resp.code} {resp.msg}")
    data = getattr(resp, "data", None)
    message_id = getattr(data, "message_id", None) if data is not None else None
    return message_id or ""


def _process_message(data: P2ImMessageReceiveV1, fetch_parent=None,
                     fetch_forwarded=None) -> None:
    """单条消息的实际处理：白名单、过期丢弃、转发合并、引用拼接、入队。

    在所属 chat_id 的串行队列里执行（见 run_serial_per_chat），
    SQLite 去重（INSERT OR IGNORE）与 5 分钟过期逻辑保持原样。
    fetch_parent / fetch_forwarded 仅供测试注入，生产调用不传，
    走 SDK 取被引用消息 / 转发消息完整内容。
    """
    msg = data.event.message
    sender = data.event.sender
    open_id = sender.sender_id.open_id if sender and sender.sender_id else ""
    if CONFIG.allowed_open_ids and open_id not in CONFIG.allowed_open_ids:
        print(f"[skip] open_id not allowed: {open_id}")
        return
    # 只处理用户发来的消息，跳过机器人自己发的回显
    if sender and getattr(sender, "sender_type", "") == "app":
        return
    # 过期丢弃：飞书重放的旧消息（create_time 超过 5 分钟）直接丢弃
    if is_stale(getattr(msg, "create_time", None), int(time.time() * 1000)):
        print(f"[skip] stale message {msg.message_id} create_time={msg.create_time}")
        return
    # 转发消息（§18 接收侧）：先读完整内容，再挂 1.5 秒窗口等跟随消息，
    # 窗口结束才合成 text 事件入队；这里不立即入队。跟随消息若已先
    # 回过（乱序），直接丢弃，防父子各回一次。
    if is_forwarded_message_type(msg.message_type):
        if FORWARD_COALESCE.consume_companion(msg.chat_id, msg.message_id):
            print(f"[skip] forwarded {msg.message_id} covered by companion reply")
            return
        text, file_key, file_name = fetch_forwarded_text(msg.message_id, fetch_forwarded)
        if not text.strip():
            text, file_key, file_name = parse_content(msg.message_type, msg.content)
        FORWARD_COALESCE.register(msg.chat_id, msg.message_id, open_id,
                                  text, file_key, file_name)
        print(f"[recv] forwarded {msg.message_id} queued for coalesce window")
        return
    text, file_key, file_name = parse_content(msg.message_type, msg.content)
    # 跟随消息：parent_id 指向挂起中的转发消息 → 合并后由本条入队，
    # 挂起的 flush 取消；合并后不再拼 [Replying to] 前缀，转发全文已在内。
    # 其余引用回复仍走既有的 parent_id 前缀，不进时间窗；同时记一条
    # companion 标记，防随后到达的转发消息重复处理。
    parent_id = getattr(msg, "parent_id", None)
    if parent_id and parent_id != msg.message_id:
        merged = FORWARD_COALESCE.try_merge_companion(msg.chat_id, parent_id, text)
        if merged is not None:
            text = merged
        else:
            text = attach_reply_context(text, fetch_parent_text(parent_id, fetch_parent))
            FORWARD_COALESCE.mark_companion(msg.chat_id, parent_id)
    try:
        create_ms = int(getattr(msg, "create_time", None) or 0)
    except (TypeError, ValueError):
        create_ms = 0
    if create_ms < 10**12:
        create_ms *= 1000
    inserted = enqueue(
        message_id=msg.message_id,
        chat_id=msg.chat_id,
        open_id=open_id,
        message_type=msg.message_type,
        content=text,
        file_key=file_key,
        file_name=file_name,
        create_time_ms=create_ms,
    )
    print(f"[recv] {'new' if inserted else 'dup'} {msg.message_id} {msg.message_type} {text[:80]}")


def on_message(data: P2ImMessageReceiveV1) -> None:
    """飞书事件回调：只提交到所属 chat 的串行队列，立即返回，
    避免 3 秒超时重试。同一群按序处理，不同群并发。"""
    WSS_STATUS.mark_event()
    chat_id = getattr(data.event.message, "chat_id", "") or "default"
    run_serial_per_chat(chat_id, lambda: _process_message(data))


def main() -> None:
    if not CONFIG.app_id or not CONFIG.app_secret:
        raise SystemExit("请先在 .env 里填 FEISHU_APP_ID 和 FEISHU_APP_SECRET")
    os.makedirs(CONFIG.download_dir, exist_ok=True)
    # 先写一份未连接的心跳文件，看门狗在连接建立前不会误判旧状态。
    WSS_STATUS.update(connected=False, conn_id="", connected_at=0,
                      last_heartbeat_at=0, last_event_at=0)
    # P2：启动时清理一次 30 天前已 done 的消息（只此一次，不进 5 秒
    # hook、不新建 cron）。删前备份是运维动作，不在代码里自动备份。
    try:
        pruned = prune_old_messages(DB)
        if pruned:
            print(f"[prune] removed {pruned} done messages older than 30 days")
    except Exception as exc:  # noqa: BLE001 - 清理失败不阻塞网关启动
        print(f"[prune] failed: {exc}")
    # 帧目录清理：启动时删 7 天前的 *_frames 目录（1 小时内改动过的永不删，
    # 见 prune_old_frames.py）。失败不阻塞启动。
    try:
        removed, freed = prune_old_frames(CONFIG.download_dir)
        if removed:
            print(f"[prune-frames] removed {removed} frame dir(s), freed {freed} bytes")
    except Exception as exc:  # noqa: BLE001 - 清理失败不阻塞网关启动
        print(f"[prune-frames] failed: {exc}")
    # 启动回补：走 HTTP 拉私聊最近 60 分钟的消息，找回断线期间漏掉的；
    # 失败不阻塞启动（回补函数内部已兜底）。
    try:
        list_fn = _production_backfill_list_fn(CONFIG.dm_chat_id)
        summary = run_backfill(DB, CONFIG.dm_chat_id, list_fn,
                               int(time.time() * 1000),
                               allowed_open_ids=CONFIG.allowed_open_ids)
        summary["at"] = int(time.time() * 1000)
        summary["window_minutes"] = BACKFILL_WINDOW_MINUTES
        WSS_STATUS.set_backfill(summary)
    except Exception as exc:  # noqa: BLE001 - 回补失败不阻塞网关启动
        print(f"[backfill] startup backfill failed: {exc}")
    handler = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(on_message)
        .build()
    )
    ws_client = lark.ws.Client(CONFIG.app_id, CONFIG.app_secret, event_handler=handler)
    # SDK 回调：断开 / 重连成功时更新心跳状态（初始连接由监控线程发现）。
    ws_client.on_reconnecting = lambda: WSS_STATUS.mark_disconnected()
    ws_client.on_reconnected = lambda: WSS_STATUS.mark_connected(
        getattr(ws_client, "_conn_id", "") or "")
    stop_event = threading.Event()
    threading.Thread(target=_wss_monitor_loop,
                     args=(ws_client, WSS_STATUS, stop_event),
                     daemon=True, name="wss-monitor").start()
    threading.Thread(target=_wss_heartbeat_loop,
                     args=(WSS_STATUS, stop_event),
                     daemon=True, name="wss-heartbeat").start()
    print("[gateway] starting Feishu long connection (wss), Ctrl+C to stop")
    ws_client.start()


if __name__ == "__main__":
    main()
