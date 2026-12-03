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
    conn = sqlite3.connect(path, check_same_thread=False)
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
    conn.commit()
    return conn


DB = init_db(CONFIG.db_path)
DB_LOCK = threading.Lock()

# --- 逐群串行队列 -----------------------------------------------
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


# --- 引用上下文 -------------------------------------------------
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


def enqueue(message_id, chat_id, open_id, message_type, content, file_key="", file_name=""):
    """message_id 去重：飞书重试时同一条只存一次。"""
    with DB_LOCK:
        cur = DB.execute(
            """INSERT OR IGNORE INTO messages
               (message_id, chat_id, open_id, message_type, content, file_key, file_name)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (message_id, chat_id, open_id, message_type, content, file_key, file_name),
        )
        DB.commit()
        return cur.rowcount == 1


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


# --- 转发消息接收侧合并 -------------------------------------------
# 按 clawdbot-feishu bot.ts 的接收侧规则（send.ts 的 merge_forward 取数）：
# - 转发消息（forwarded / merged_forwarded / merge_forward）先调接口
#   读完整内容（merge_forward 时接口还返回全部子消息），再挂 1.5 秒
#   窗口；窗口结束才合成一条 text 事件入队，message_id 为
#   {原id}:forwarded-flush:{毫秒时间戳}；
# - 窗口内到达的跟随消息（parent_id 指向该转发消息）与之合并
#   （"\n\n---\n\n" 连接并去重），由跟随消息本身入队，挂起的 flush 取消；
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
    """转发消息的 1.5 秒合并窗口（接收侧），线程安全。"""

    def __init__(self, window_ms=FORWARDED_COALESCE_WINDOW_MS,
                 companion_ttl_ms=FORWARDED_COMPANION_TTL_MS,
                 enqueue_fn=None, submit_serial=None):
        self.window_s = window_ms / 1000.0
        self.companion_ttl_ms = companion_ttl_ms
        self._enqueue = enqueue_fn or enqueue
        self._submit_serial = submit_serial or run_serial_per_chat
        self._lock = threading.Lock()
        self._pending: dict = {}
        self._companions: dict = {}

    def reset(self):
        """测试用：取消全部挂起定时器并清空状态。"""
        with self._lock:
            for entry in self._pending.values():
                entry["timer"].cancel()
            self._pending.clear()
            self._companions.clear()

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


FORWARD_COALESCE = ForwardedCoalescer()


def send_text(chat_id: str, text: str) -> None:
    """用 REST 客户端发文本。长连接客户端不能发消息。"""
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
    # 转发消息（接收侧）：先读完整内容，再挂 1.5 秒窗口等跟随消息，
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
    inserted = enqueue(
        message_id=msg.message_id,
        chat_id=msg.chat_id,
        open_id=open_id,
        message_type=msg.message_type,
        content=text,
        file_key=file_key,
        file_name=file_name,
    )
    print(f"[recv] {'new' if inserted else 'dup'} {msg.message_id} {msg.message_type} {text[:80]}")


def on_message(data: P2ImMessageReceiveV1) -> None:
    """飞书事件回调：只提交到所属 chat 的串行队列，立即返回，
    避免 3 秒超时重试。同一群按序处理，不同群并发。"""
    chat_id = getattr(data.event.message, "chat_id", "") or "default"
    run_serial_per_chat(chat_id, lambda: _process_message(data))


def main() -> None:
    if not CONFIG.app_id or not CONFIG.app_secret:
        raise SystemExit("请先在 .env 里填 FEISHU_APP_ID 和 FEISHU_APP_SECRET")
    os.makedirs(CONFIG.download_dir, exist_ok=True)
    handler = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(on_message)
        .build()
    )
    ws_client = lark.ws.Client(CONFIG.app_id, CONFIG.app_secret, event_handler=handler)
    print("[gateway] starting Feishu long connection (wss), Ctrl+C to stop")
    ws_client.start()


if __name__ == "__main__":
    main()
