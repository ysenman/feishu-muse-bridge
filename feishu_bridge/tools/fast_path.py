#!/usr/bin/env python3
"""快路径命令与确定性执行器（phase 2，P3a/P3b）。

用法（被 hook 调用，见 feishu-new-message.sh；progress 由 worker 调）：
    fast_path.py interim <row_id>       # 可能触发的 interim 回复（不 claim 行）
    fast_path.py card-action <row_id>   # 确定性执行卡片动作
    fast_path.py handle <row_id>        # 快路径命令：分类 → claim → 执行 → 回复
    fast_path.py progress <row_id> "<text>"  # 长任务进度（不 claim 行；
       # 5 分钟内最多发一次，每行最多 6 次；行已 done 时不发）
    fast_path.py stuck <row_id>         # 卡死告知（不 claim 行；每行只发一次）

退出码：
    0  已处理（interim 已发或无需发；卡片动作已完成终态，含失败态卡片；
       快路径命令已回复；progress/stuck 已发或无需发）
    1  出错（hook 静默，行由 claim 超时或下次轮询处理）
    2  未走快路径 / 未知动作类型（hook 回落唤醒 agent；仅 handle/card-action）

命令注册表（D-F3-04，表驱动）：P3a 首版只注册查天气；其余 4 个命令
（记一条、查状态、帮助、现在几点）在 P3a 扩容复核通过后加行。匹配用
锚定正则（D-F3-02），关键词包含不算匹配。

设计要点（开发文档 D-F3-09/D-F3-10/D-F3-11，R-F3-01）：
- interim：不 claim 行，行仍为 new；同一 message_id 只发一次
  （interim_sent 表去重）；失败不影响后续 worker 正常唤醒。
- 确定性执行器：先 claim（409 静默退出），再读 card_actions 表
  （done+result 直接复用，不重跑 CLI）；已知动作同步执行，全程硬
  上限 20 秒，超时即失败态、不回落 agent；未知动作类型返回 2。
- 幂等：confirm_create_task 用 trigger_message_id 作 client_token；
  失败 60 秒内不重跑 CLI（updated_at_ms 节流），防卡片 PATCH 失败
  时的重试风暴；CLI 失败只重试卡片更新，不重跑 CLI。
- 日志：每次处理写一行到 logs/fast_path.log（D-F3-06）。
"""

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.request
import urllib.error


try:
    from dotenv import load_dotenv

    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"))
except ImportError:
    pass

BRIDGE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DB_PATH = os.environ.get("QUEUE_DB", os.path.join(BRIDGE_DIR, "messages.db"))
HOST = os.environ.get("QUEUE_API_HOST", "127.0.0.1")
PORT = int(os.environ.get("QUEUE_API_PORT", "8765"))
API_KEY = os.environ.get("QUEUE_API_KEY", "")
LOG_PATH = os.path.join(BRIDGE_DIR, "logs", "fast_path.log")


def _subprocess_env():
    """子进程环境：PYTHONPATH 指向桥根（-m 形式解析包用），其余继承当前环境。"""
    env = dict(os.environ)
    env["PYTHONPATH"] = BRIDGE_DIR + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    return env

# 执行器全程硬上限（秒）；create_task 子进程留 15 秒，余量给卡片更新。
EXECUTOR_TIMEOUT_SECS = 20
CLI_TIMEOUT_SECS = 15
# 同一卡片动作失败后，60 秒内不重跑 CLI（只重试卡片更新）。
FAILED_RETRY_BACKOFF_SECS = 60


# ---------------------------------------------------------------------------
# 基础：DB / queue_api HTTP / 日志
# ---------------------------------------------------------------------------
def _connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _api(method, path, body=None):
    """调 queue_api，返回 (status, parsed_json)。"""
    req = urllib.request.Request(
        f"http://{HOST}:{PORT}{path}",
        method=method,
        data=json.dumps(body or {}).encode("utf-8") if body is not None else None,
        headers={
            "Content-Type": "application/json",
            "X-Api-Key": API_KEY,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return e.code, {}
    except Exception as e:  # noqa: BLE001（连接失败等）
        return 0, {"error": str(e)}


def _claim(row_id):
    status, _ = _api("POST", f"/queue/{row_id}/claim")
    return status


def _release(row_id, reason=None):
    status, _ = _api(
        "POST", f"/queue/{row_id}/release",
        {"reason": reason} if reason else {},
    )
    return status


def _card_done(row_id, card=None):
    status, body = _api(
        "POST", f"/queue/{row_id}/card-done",
        {"card": card} if card is not None else {},
    )
    return status, body


def _reply(row_id, text, handled_by=""):
    """调 /reply 发回复；成功时写 handled_by（R-F3-12）。"""
    status, body = _api(
        "POST", f"/queue/{row_id}/reply",
        {"reply_text": text, "handled_by": handled_by},
    )
    return status, body


# ---------------------------------------------------------------------------
# 快路径命令注册表（D-F3-04；P3a 首版只注册查天气，R-F3-15）
# ---------------------------------------------------------------------------
WEATHER_PATTERNS = [
    re.compile(r"^查天气([：:\s](?P<city>.+))?$"),
    re.compile(r"^天气([：:\s](?P<city>.+))?$"),
]
# 城市名限长 20 字（R-F3-03）；超长视为参数无效，回落 agent。
MAX_CITY_LEN = 20


def match_command(text):
    """锚定正则匹配。命中返回 (命令名, 参数 dict)，否则 None。

    归一化复用 intent_classifier.normalize_text（剥引用前缀与 @ 占位符）。
    """
    from feishu_bridge.tools.intent_classifier import normalize_text

    text = normalize_text(text)
    for pat in WEATHER_PATTERNS:
        m = pat.match(text)
        if m:
            city = (m.group("city") or "").strip()
            if len(city) > MAX_CITY_LEN:
                return None
            return ("weather", {"city": city or "上海"})
    return None


def execute_command(name, params):
    """执行命令并返回回复文本。失败抛异常（调用方负责 release + 回落）。"""
    if name == "weather":
        from feishu_bridge.tools.get_weather import get_weather

        return get_weather(params.get("city") or "上海")
    raise ValueError(f"unknown fast-path command: {name}")


def _cmd_control(row_id, row, control, elapsed_ms):
    """控制命令 /stop、/new。

    先 claim 本行（409 静默退出），再执行、再 /reply；任一步失败都
    release 回落 worker，不留半截状态。
    - /stop：把同一会话里正在处理（processing）的行置为 cancelled——
      它们的 worker 随后 /reply 会拿 409，等于停掉了；残留的 Typing
      由 maintenance.sweep_ack_reactions 定期清理。
    - /new：把 chat_context_cutoff 写到本行 id（与 /clear 同款），
      之后 read_context 只读本行之后的记录。
    """
    status = _claim(row_id)
    if status == 409:
        _log("handle", row_id, "skipped", "claim 409", ms=elapsed_ms())
        return 0
    if status != 200:
        _log("handle", row_id, "error", f"claim {status}", ms=elapsed_ms())
        return 1
    chat_id = row["chat_id"]
    if control == "/stop":
        conn = _connect()
        try:
            conn.execute(
                "UPDATE messages SET status='cancelled'"
                " WHERE chat_id=? AND status='processing' AND id!=?",
                (chat_id, row_id),
            )
            conn.commit()
        finally:
            conn.close()
        reply_text = "已停止当前任务。"
    else:  # /new
        conn = _connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO chat_context_cutoff"
                " (chat_id, cutoff_id) VALUES (?, ?)",
                (chat_id, row_id),
            )
            conn.commit()
        finally:
            conn.close()
        reply_text = "好的，已开始一段新对话，之前的上下文不再参考。"
    rstatus, body = _reply(row_id, reply_text, handled_by="fast-path:control")
    if rstatus == 200 and (body or {}).get("sent_to_feishu"):
        _log("handle", row_id, "done", control, ms=elapsed_ms())
        return 0
    _release(row_id, reason="fast_path_failed")
    _log("handle", row_id, "fallback",
         f"{control}: reply {rstatus}", ms=elapsed_ms())
    return 2


def cmd_handle(row_id):
    """快路径命令处理（D-F3-05）。

    0 已回复；1 出错（hook 静默）；2 未走快路径（hook 唤醒 worker）。
    流程：资格检查（仅 new/text、非回补、未失败过）→ 匹配 → claim
    （409 静默退出）→ 执行（8 秒超时在 get_weather 内）→ /reply；
    任一步失败（参数无效、后端失败、回复失败、超时）都先 release
    （reason=fast_path_failed，写 fast_path_failed_at）再返回 2，
    由 hook 在同一轮询周期内唤醒 worker；飞书里不留失败痕迹。
    """
    t0 = time.time()

    def elapsed_ms():
        return int((time.time() - t0) * 1000)

    conn = _connect()
    try:
        row = conn.execute(
            "SELECT message_id, chat_id, open_id, message_type, content,"
            " source, fast_path_failed_at, status FROM messages WHERE id=?",
            (row_id,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        _log("handle", row_id, "error", "row not found", ms=elapsed_ms())
        return 1
    # 资格检查：只处理 status='new' 的 text 行；send_failed 的行不分类
    # （已有 agent 生成的回复，断点续发优先）；回补消息不进快路径
    # （旧消息按当前时间回答会错）；失败过的行只走 agent（D-F3-02/03）。
    if row["status"] != "new" or (row["message_type"] or "") != "text":
        return 2
    # 控制命令 /stop、/new 先于一切——它们不是查询，
    # 回补来的也照办（停掉的任务、清掉的上下文都以当前状态为准）。
    from feishu_bridge.tools.intent_classifier import normalize_text
    control = normalize_text(row["content"] or "")
    if control in ("/stop", "/new"):
        return _cmd_control(row_id, row, control, elapsed_ms)
    if (row["source"] or "") == "backfill":
        return 2
    if row["fast_path_failed_at"]:
        return 2
    matched = match_command(row["content"] or "")
    if not matched:
        return 2
    name, params = matched
    # 先 claim：409 表示另一实例已在处理，静默退出。
    status = _claim(row_id)
    if status == 409:
        _log("handle", row_id, "skipped", "claim 409", ms=elapsed_ms())
        return 0
    if status != 200:
        _log("handle", row_id, "error", f"claim {status}", ms=elapsed_ms())
        return 1
    try:
        reply_text = execute_command(name, params)
    except Exception as e:  # noqa: BLE001（未知城市/接口失败/超时）
        _release(row_id, reason="fast_path_failed")
        _log("handle", row_id, "fallback", f"{name}: {e}", ms=elapsed_ms())
        return 2
    if elapsed_ms() > (EXECUTOR_TIMEOUT_SECS - 2) * 1000:
        _release(row_id, reason="fast_path_failed")
        _log("handle", row_id, "fallback", f"{name}: timeout",
             ms=elapsed_ms())
        return 2
    rstatus, body = _reply(row_id, reply_text, handled_by=f"fast-path:{name}")
    if rstatus == 200 and (body or {}).get("sent_to_feishu"):
        _log("handle", row_id, "done", name, ms=elapsed_ms())
        return 0
    _release(row_id, reason="fast_path_failed")
    _log("handle", row_id, "fallback",
         f"{name}: reply {rstatus}", ms=elapsed_ms())
    return 2


def _rotate_log_if_needed():
    """日期变化时轮转日志（D-F3-06）：旧日志重命名为
    fast_path_YYYY-MM-DD.log，删 7 天前的。"""
    log_dir = os.path.dirname(LOG_PATH)
    if not os.path.exists(LOG_PATH):
        return
    try:
        with open(LOG_PATH, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return
    if not lines:
        return
    last_date = lines[-1].split("T", 1)[0]
    today = time.strftime("%Y-%m-%d")
    if last_date == today or not last_date:
        return
    rotated = os.path.join(log_dir, f"fast_path_{last_date}.log")
    try:
        os.rename(LOG_PATH, rotated)
    except OSError:
        return  # 另一进程已轮转
    cutoff = time.strftime(
        "%Y-%m-%d", time.localtime(time.time() - 7 * 86400))
    try:
        for name in os.listdir(log_dir):
            if name.startswith("fast_path_") and name.endswith(".log"):
                if name[len("fast_path_"):-len(".log")] < cutoff:
                    os.remove(os.path.join(log_dir, name))
    except OSError:
        pass


def _update_daily_summary():
    """按当日日志重算汇总文件 logs/fast_path_daily_YYYY-MM-DD.json
    （D-F3-06）：命中数、回落数、回落原因分类；回落率单日超过 50%
    时 alert=true。数字直接取自日志，保证一致。"""
    log_dir = os.path.dirname(LOG_PATH)
    today = time.strftime("%Y-%m-%d")
    summary = {
        "date": today, "hits": 0, "fallbacks": 0,
        "fallback_reasons": {}, "interim_sent": 0,
        "card_action_done": 0, "card_action_fallback": 0,
        "progress_sent": 0, "stuck_sent": 0,
        "alert": False,
    }
    try:
        with open(LOG_PATH, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        lines = []
    for line in lines:
        if not line.startswith(today):
            continue
        parts = dict(
            kv.split("=", 1) for kv in line.split()
            if "=" in kv and len(kv.split("=", 1)) == 2
        )
        command = parts.get("command", "")
        result = parts.get("result", "")
        reason = parts.get("reason", "")
        if command == "handle" and result == "done":
            summary["hits"] += 1
        elif command == "handle" and result == "fallback":
            summary["fallbacks"] += 1
            key = reason.split(":", 1)[0] if reason else "unknown"
            summary["fallback_reasons"][key] = (
                summary["fallback_reasons"].get(key, 0) + 1)
        elif command == "interim" and result == "sent":
            summary["interim_sent"] += 1
        elif command == "progress" and result == "sent":
            summary["progress_sent"] += 1
        elif command == "stuck" and result == "sent":
            summary["stuck_sent"] += 1
        elif command == "card-action" and result == "done":
            summary["card_action_done"] += 1
        elif command == "card-action" and result == "fallback":
            summary["card_action_fallback"] += 1
    total = summary["hits"] + summary["fallbacks"]
    if total > 0 and summary["fallbacks"] / total > 0.5:
        summary["alert"] = True
    path = os.path.join(log_dir, f"fast_path_daily_{today}.json")
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def _log(command, row_id, result, reason="", ms=None):
    """每次处理写一行日志（D-F3-06）：时间戳、命令、行 id、结果、原因、耗时。"""
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    _rotate_log_if_needed()
    line = (
        f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} command={command} "
        f"row_id={row_id} result={result} reason={reason} "
        f"ms={ms if ms is not None else ''}\n"
    )
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line)
    _update_daily_summary()


def _now_ms():
    return int(time.time() * 1000)


# ---------------------------------------------------------------------------
# 长任务进度与卡死告知——与 interim 同款“不 claim 行、
# 直接调 gateway.send_text 发文本”机制，区别在去重表与节流：
# - progress_sent：每行进度记录（message_id, sent_at_ms），5 分钟内
#   最多发一次，每行最多 6 次；表由本模块自建（CREATE TABLE IF NOT
#   EXISTS），不依赖 DB 迁移，hook 不读此表，无部署顺序问题。
# - stuck_sent：每行只发一次的卡死告知（message_id 主键）。
# ---------------------------------------------------------------------------
PROGRESS_MIN_INTERVAL_SECS = 300
PROGRESS_MAX_PER_ROW = 6
MAX_PROGRESS_TEXT_LEN = 200


def _ensure_notice_tables(conn):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS progress_sent ("
        " message_id TEXT NOT NULL, sent_at_ms INTEGER NOT NULL DEFAULT 0)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS stuck_sent ("
        " message_id TEXT PRIMARY KEY, sent_at_ms INTEGER NOT NULL DEFAULT 0)"
    )


def _send_text_no_claim(row_id):
    """读行并返回 (chat_id, message_id, content, status)，行不存在返回 None。"""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT chat_id, message_id, content, status FROM messages"
            " WHERE id=?",
            (row_id,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return row["chat_id"], row["message_id"], row["content"] or "", row["status"]


def _send_via_gateway(chat_id, text):
    """直接调 gateway.send_text 发文本。成功返回 True，失败返回 False。"""
    try:
        from feishu_bridge.core.gateway import send_text
    except ImportError:
        return False
    try:
        send_text(chat_id, text)
    except Exception:  # noqa: BLE001（FeishuError 或网络错误）
        return False
    return True


def cmd_progress(row_id, text):
    """发长任务进度（不 claim 行）。返回 0。"""
    t0 = time.time()
    text = (text or "").strip()
    if len(text) > MAX_PROGRESS_TEXT_LEN:
        text = text[:MAX_PROGRESS_TEXT_LEN]
    got = _send_text_no_claim(row_id)
    if got is None:
        _log("progress", row_id, "error", "row not found",
             ms=int((time.time() - t0) * 1000))
        return 1
    chat_id, message_id, _, status = got
    if not text or status == "done":
        return 0
    conn = _connect()
    try:
        _ensure_notice_tables(conn)
        rows = conn.execute(
            "SELECT sent_at_ms FROM progress_sent WHERE message_id=?"
            " ORDER BY sent_at_ms DESC",
            (message_id,),
        ).fetchall()
        if len(rows) >= PROGRESS_MAX_PER_ROW:
            return 0
        if rows and _now_ms() - rows[0][0] < PROGRESS_MIN_INTERVAL_SECS * 1000:
            return 0
    finally:
        conn.close()
    if not _send_via_gateway(chat_id, text):
        _log("progress", row_id, "error", "send failed",
             ms=int((time.time() - t0) * 1000))
        return 1
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO progress_sent (message_id, sent_at_ms)"
            " VALUES (?, ?)",
            (message_id, _now_ms()),
        )
        conn.commit()
    finally:
        conn.close()
    _log("progress", row_id, "sent", text[:40],
         ms=int((time.time() - t0) * 1000))
    return 0


def cmd_stuck(row_id):
    """发卡死告知（不 claim 行；每行只发一次）。返回 0。"""
    t0 = time.time()
    got = _send_text_no_claim(row_id)
    if got is None:
        _log("stuck", row_id, "error", "row not found",
             ms=int((time.time() - t0) * 1000))
        return 1
    chat_id, message_id, content, status = got
    if status == "done":
        return 0
    conn = _connect()
    try:
        _ensure_notice_tables(conn)
        sent = conn.execute(
            "SELECT 1 FROM stuck_sent WHERE message_id=?", (message_id,)
        ).fetchone()
        if sent:
            return 0
    finally:
        conn.close()
    snippet = (content or "").strip().replace("\n", " ")[:40]
    text = "这条消息处理卡住了（已尝试多次仍未完成），正在重试；如果着急可以重发一次。"
    if snippet:
        text = f"这条消息处理卡住了：{snippet}……正在重试；如果着急可以重发一次。"
    if not _send_via_gateway(chat_id, text):
        _log("stuck", row_id, "error", "send failed",
             ms=int((time.time() - t0) * 1000))
        return 1
    conn = _connect()
    try:
        conn.execute(
            "INSERT OR IGNORE INTO stuck_sent (message_id, sent_at_ms)"
            " VALUES (?, ?)",
            (message_id, _now_ms()),
        )
        conn.commit()
    finally:
        conn.close()
    _log("stuck", row_id, "sent", snippet,
         ms=int((time.time() - t0) * 1000))
    return 0


# ---------------------------------------------------------------------------
# interim 回复（D-F3-09）
# ---------------------------------------------------------------------------
# 预设文本 → interim 文案。菜单预设与手输同款文本都走这里；
# P4 菜单的“查天气”不走 interim（快路径直接出结果，见 D-F3-08）。
INTERIM_TRIGGERS = [
    (re.compile(r"^(查)?今日\s*(大盘|A\s?股\s?大盘)$"), "market", "正在查今日大盘，稍等"),
    (re.compile(r"^(给我一份)?今日简报$"), "briefing", "正在准备今日简报，稍等"),
]


def match_interim(text):
    """命中则返回 (kind, interim_text)，否则 None。"""
    text = (text or "").strip()
    for pattern, kind, reply in INTERIM_TRIGGERS:
        if pattern.match(text):
            return kind, reply
    return None


def cmd_interim(row_id):
    """发 interim（不 claim 行）。返回 0。"""
    t0 = time.time()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT chat_id, message_id, content FROM messages WHERE id=?",
            (row_id,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        _log("interim", row_id, "error", "row not found",
             ms=int((time.time() - t0) * 1000))
        return 1
    matched = match_interim(row["content"] or "")
    if not matched:
        return 0
    kind, reply = matched
    message_id = row["message_id"]
    conn = _connect()
    try:
        sent = conn.execute(
            "SELECT 1 FROM interim_sent WHERE message_id=?", (message_id,)
        ).fetchone()
        if sent:
            return 0
    finally:
        conn.close()
    # 发 interim 文本（直接调飞书，不走 /reply，避免改行状态）。
    # gateway.send_text 自建 lark 客户端，不需要传 token。
    try:
        from feishu_bridge.core.gateway import send_text
    except ImportError as e:
        _log("interim", row_id, "error", f"import failed: {e}",
             ms=int((time.time() - t0) * 1000))
        return 1
    try:
        send_text(row["chat_id"], reply)
    except Exception as e:  # noqa: BLE001（FeishuError 或网络错误）
        _log("interim", row_id, "error", f"send failed: {e}",
             ms=int((time.time() - t0) * 1000))
        return 1
    conn = _connect()
    try:
        conn.execute(
            "INSERT OR IGNORE INTO interim_sent (message_id, sent_at_ms)"
            " VALUES (?, ?)",
            (message_id, _now_ms()),
        )
        conn.commit()
    finally:
        conn.close()
    _log("interim", row_id, "sent", kind,
         ms=int((time.time() - t0) * 1000))
    return 0


# ---------------------------------------------------------------------------
# 确定性执行器（D-F3-10）
# ---------------------------------------------------------------------------
def _operator_label(content, open_id):
    """卡片署名：有名字用名字，否则写 open_id 后四位（R-F5-13）。"""
    name = (content or {}).get("operator_name", "")
    if name:
        return name
    if open_id:
        return f"…{open_id[-4:]}"
    return "用户"


def _time_str():
    return time.strftime("%H:%M", time.localtime())


def _simple_card(title, content, template="blue"):
    """schema 2.0 简单卡片（与 send_card.build_card 同款结构），无按钮。"""
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": template,
        },
        "body": {"elements": [{"tag": "markdown", "content": content}]},
    }


def build_final_card(kind, result, operator_label):
    """终态卡片：无按钮，写清结果 + 确认人 + 时间。"""
    if kind == "confirm_create_task":
        return _simple_card(
            "任务已创建",
            f"任务：{result.get('summary', '')}\n"
            f"链接：{result.get('url', '')}\n"
            f"由 {operator_label} 确认 · {_time_str()}",
            template="green",
        )
    if kind == "cancel":
        return _simple_card(
            "已取消",
            f"由 {operator_label} 确认 · {_time_str()}",
        )
    return _simple_card(
        "已处理",
        f"由 {operator_label} 确认 · {_time_str()}",
    )


def build_failure_card(kind, error, operator_label):
    """失败态卡片：写清失败原因 + 重试指引，不回落 agent。"""
    return _simple_card(
        "处理失败",
        f"原因：{error}\n请直接发消息重试，或再点一次。"
        f"由 {operator_label} 确认 · {_time_str()}",
        template="red",
    )


def _run_create_task(value):
    """调 create_task.py 建任务。返回 (ok, result_dict)。"""
    summary = (value or {}).get("summary", "")
    if not summary:
        return False, {"error": "卡片缺少任务标题"}
    cmd = [
        sys.executable, "-m", "feishu_bridge.tools.create_task",
        "--summary", summary,
    ]
    due = value.get("due")
    if due:
        cmd += ["--due", str(due)]
    remind = value.get("remind_minutes_before")
    if remind is not None:
        cmd += ["--remind", str(remind)]
    assignee = value.get("assignee")
    if assignee:
        cmd += ["--assignee", str(assignee)]
    for follower in value.get("followers") or []:
        cmd += ["--follower", str(follower)]
    client_token = value.get("trigger_message_id") or ""
    if client_token:
        cmd += ["--client_token", str(client_token)]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=CLI_TIMEOUT_SECS,
            env=_subprocess_env(),
        )
    except subprocess.TimeoutExpired:
        return False, {"error": "创建任务超时"}
    except Exception as e:  # noqa: BLE001（进程启动失败等）
        return False, {"error": f"创建任务失败：{e}"}
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip().splitlines()
        return False, {"error": err[-1] if err else "创建任务失败"}
    guid = url = ""
    for line in (proc.stdout or "").splitlines():
        if line.startswith("task_guid="):
            guid = line.split("=", 1)[1].strip()
        elif line.startswith("url="):
            url = line.split("=", 1)[1].strip()
    if not guid:
        return False, {"error": "创建任务未返回 task_guid"}
    return True, {"task_guid": guid, "url": url, "summary": summary}


def _record_action(action_key, open_message_id, action_id, kind,
                   operator_open_id, status, result, row_id=None):
    """写 card_actions（INSERT ... ON CONFLICT DO UPDATE）。
    row_id：最近一次执行该动作的队列行 id（P5：失败后同行重试 60 秒内
    不重跑 CLI；用户重点击产生新行时重跑 CLI）。"""
    conn = _connect()
    try:
        now = _now_ms()
        conn.execute(
            "INSERT INTO card_actions (action_key, open_message_id, action_id,"
            " kind, status, operator_open_id, result, created_at_ms,"
            " updated_at_ms, last_row_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(action_key) DO UPDATE SET status=excluded.status,"
            " result=excluded.result, updated_at_ms=excluded.updated_at_ms,"
            " last_row_id=excluded.last_row_id",
            (action_key, open_message_id, action_id, kind, status,
             operator_open_id, json.dumps(result, ensure_ascii=False),
             now, now, row_id),
        )
        conn.commit()
    finally:
        conn.close()


def cmd_card_action(row_id):
    """确定性执行卡片动作。0 已处理；1 出错；2 未知动作（回落 agent）。"""
    t0 = time.time()

    def elapsed_ms():
        return int((time.time() - t0) * 1000)

    conn = _connect()
    try:
        row = conn.execute(
            "SELECT message_id, chat_id, open_id, content FROM messages"
            " WHERE id=?",
            (row_id,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        _log("card-action", row_id, "error", "row not found",
             ms=elapsed_ms())
        return 1
    try:
        content = json.loads(row["content"] or "{}")
    except (ValueError, TypeError):
        content = {}
    open_message_id = content.get("open_message_id", "")
    action_id = content.get("action_id", "")
    value = content.get("value") or {}
    kind = value.get("kind", "")
    if not open_message_id or not action_id:
        # 畸形行：无卡片可更新，直接标 done 防无限重试。
        conn = _connect()
        try:
            conn.execute(
                "UPDATE messages SET status='done',"
                " reply_text='malformed card_action row' WHERE id=?",
                (row_id,),
            )
            conn.commit()
        finally:
            conn.close()
        _log("card-action", row_id, "done", "malformed row, marked done",
             ms=elapsed_ms())
        return 0
    action_key = f"{open_message_id}:{action_id}"
    operator_label = _operator_label(content, row["open_id"] or "")

    # 1) 先 claim：409 表示另一执行器已在处理，静默退出。
    status = _claim(row_id)
    if status == 409:
        _log("card-action", row_id, "skipped", "claim 409",
             ms=elapsed_ms())
        return 0
    if status != 200:
        _log("card-action", row_id, "error", f"claim {status}",
             ms=elapsed_ms())
        return 1

    # 2) 查 card_actions：done+result 直接复用，不重跑 CLI。
    conn = _connect()
    try:
        prev = conn.execute(
            "SELECT status, result, updated_at_ms, last_row_id FROM card_actions"
            " WHERE action_key=?",
            (action_key,),
        ).fetchone()
    finally:
        conn.close()
    if prev and prev["status"] == "done" and prev["result"]:
        result = json.loads(prev["result"])
        card_status, _ = _card_done(
            row_id, build_final_card(kind, result, operator_label))
        if card_status == 200:
            _log("card-action", row_id, "done", "reused result",
                 ms=elapsed_ms())
            return 0
        _log("card-action", row_id, "error",
             f"card-done {card_status} on reuse", ms=elapsed_ms())
        return 1
    if prev and prev["status"] == "failed" and prev["updated_at_ms"]:
        # 失败 60 秒内：同行重试（card-done 失败导致行 send_failed）只
        # 重试卡片更新，不重跑 CLI；用户重点击产生新行时重跑 CLI（P5）。
        if (_now_ms() - prev["updated_at_ms"] < FAILED_RETRY_BACKOFF_SECS * 1000
                and prev["last_row_id"] == row_id):
            prev_result = json.loads(prev["result"] or "{}")
            card_status, _ = _card_done(
                row_id,
                build_failure_card(
                    kind, prev_result.get("error", "处理失败"),
                    operator_label))
            if card_status == 200:
                _log("card-action", row_id, "done", "failure card retried",
                     ms=elapsed_ms())
                return 0
            _log("card-action", row_id, "error",
                 f"card-done {card_status} on failure retry",
                 ms=elapsed_ms())
            return 1

    # 3) 分发已知动作；未知动作回落 agent（hook 唤醒 worker）。
    if kind == "cancel":
        result = {"cancelled": True}
        _record_action(action_key, open_message_id, action_id, kind,
                       row["open_id"] or "", "done", result, row_id=row_id)
        card_status, _ = _card_done(
            row_id, build_final_card(kind, result, operator_label))
        if card_status == 200:
            _log("card-action", row_id, "done", "cancel", ms=elapsed_ms())
            return 0
        _log("card-action", row_id, "error",
             f"card-done {card_status} on cancel", ms=elapsed_ms())
        return 1
    if kind == "confirm_create_task":
        ok, result = _run_create_task(value)
        if ok:
            _record_action(action_key, open_message_id, action_id, kind,
                           row["open_id"] or "", "done", result,
                           row_id=row_id)
            card_status, _ = _card_done(
                row_id, build_final_card(kind, result, operator_label))
            if card_status == 200:
                _log("card-action", row_id, "done", "task created",
                     ms=elapsed_ms())
                return 0
            _log("card-action", row_id, "error",
                 f"card-done {card_status} after task created",
                 ms=elapsed_ms())
            return 1
        _record_action(action_key, open_message_id, action_id, kind,
                       row["open_id"] or "", "failed", result, row_id=row_id)
        card_status, _ = _card_done(
            row_id,
            build_failure_card(kind, result.get("error", "创建任务失败"),
                               operator_label))
        if card_status == 200:
            _log("card-action", row_id, "done", "failure card sent",
                 ms=elapsed_ms())
            return 0
        _log("card-action", row_id, "error",
             f"card-done {card_status} after task failed", ms=elapsed_ms())
        return 1
    # 未知动作：释放行，回落 agent。
    _release(row_id)
    _log("card-action", row_id, "fallback", f"unknown kind {kind!r}",
         ms=elapsed_ms())
    return 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("interim", "card-action", "handle", "stuck"):
        p = sub.add_parser(name)
        p.add_argument("row_id", type=int)
    p = sub.add_parser("progress")
    p.add_argument("row_id", type=int)
    p.add_argument("text")
    args = parser.parse_args()
    if args.command == "interim":
        return cmd_interim(args.row_id)
    if args.command == "card-action":
        return cmd_card_action(args.row_id)
    if args.command == "progress":
        return cmd_progress(args.row_id, args.text)
    if args.command == "stuck":
        return cmd_stuck(args.row_id)
    return cmd_handle(args.row_id)


if __name__ == "__main__":
    sys.exit(main())
