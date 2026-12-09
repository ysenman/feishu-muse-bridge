"""发一条断线恢复通知，同时撤回上一条同类通知，飞书里只保留最新的一条。

用法：
    .venv/bin/python -m feishu_bridge.send.send_outage_notice --content "刚刚服务断线约 X 分钟，..."

流程（先发后撤 + 待撤回清单，见核查报告第 8 条）：
  1. 先重试上次遗留的 pending_recall 清单。超 24h 的条目（飞书报
     230009）直接丢弃；其他失败的条目保留在清单里。
     注意：清单里的都是已被新通知取代的旧通知，最新一条（state 的
     message_id）不在清单里，所以这一步即使随后发送失败，聊天里
     也至少还剩最新一条通知。
  2. 调 send_card.py 发新通知（文本模式）到私聊。
     发送失败时直接退出：旧通知仍在聊天里，state 文件也不动，
     绝不会出现“旧的已撤、新的没发、聊天里零条”的情况。
  3. 发送成功后立即写 state：
     {"message_id": new, "pending_recall": [prev, ...]}，
     再尝试撤回上一条通知；撤回成功后把 state 改写为仅含 new id；
     撤回失败则保留 pending_recall，下次运行先重试。
  4. 最坏情况是聊天里暂时留两条通知（新旧并存），远好于零条；
     稳态仍是一条。

state 文件与脚本同目录，兼容旧格式 {"message_id": "..."}（无
pending_recall 键时按空清单处理）。
chat_id 从环境变量 FEISHU_DM_CHAT_ID 取（见 .env.example），
或用 --chat-id 传入；两者都没有时报错退出，不写死任何会话 id。
state 文件与脚本同目录。凭证只从 .env 读，不打印。

测试时可用环境变量注入替身（生产环境不设即用同目录脚本）：
  SEND_OUTAGE_NOTICE_SEND_CARD   替 send_card.py 的脚本路径
  SEND_OUTAGE_NOTICE_RECALL      替 recall_message.py 的脚本路径
  SEND_OUTAGE_NOTICE_STATE_FILE  替 state 文件路径
"""
import argparse
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STATE_FILE = os.environ.get(
    "SEND_OUTAGE_NOTICE_STATE_FILE", os.path.join(HERE, "last_outage_notice.json")
)
# -m 形式：默认跑包内模块；环境变量仍可覆盖为一条可执行脚本路径（测试用假脚本）。
_BRIDGE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _subprocess_env():
    """子进程环境：PYTHONPATH 指向桥根（-m 形式解析包用），其余继承当前环境。"""
    env = dict(os.environ)
    env["PYTHONPATH"] = _BRIDGE_ROOT + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    return env


SEND_CARD_CMD = [sys.executable, "-m", "feishu_bridge.send.send_card"]
if os.environ.get("SEND_OUTAGE_NOTICE_SEND_CARD"):
    SEND_CARD_CMD = [sys.executable, os.environ["SEND_OUTAGE_NOTICE_SEND_CARD"]]
RECALL_CMD = [sys.executable, "-m", "feishu_bridge.send.recall_message"]
if os.environ.get("SEND_OUTAGE_NOTICE_RECALL"):
    RECALL_CMD = [sys.executable, os.environ["SEND_OUTAGE_NOTICE_RECALL"]]
DEFAULT_CHAT_ID = os.environ.get("FEISHU_DM_CHAT_ID", "").strip()

# 飞书撤回时限（默认 24h）已过：该 id 再也撤不掉，应直接丢弃，
# 不要永久留在 pending_recall 里。
RECALL_EXPIRED_CODE = "230009"


def load_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(state, dict):
        return {}
    return state


def save_state(message_id: str | None, pending_recall=None) -> None:
    state: dict = {}
    if message_id:
        state["message_id"] = message_id
    pending = [m for m in (pending_recall or []) if m and m != message_id]
    if pending:
        state["pending_recall"] = pending
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


def recall_previous(message_id: str) -> str:
    """尝试撤回一条旧通知。返回 "ok" / "expired" / "failed"。

    expired：飞书报 230009，撤回窗口（默认 24h）已过，该 id 再也撤不掉，
    调用方应直接丢弃，不要留在 pending_recall 里。
    failed：其他失败，调用方应把该 id 保留在 pending_recall 里下次重试。
    """
    try:
        r = subprocess.run(
            RECALL_CMD + [message_id],
            capture_output=True,
            text=True,
            timeout=60,
            env=_subprocess_env(),
        )
    except Exception as e:  # noqa: BLE001 - best effort, 失败只记日志
        print(f"recall previous notice failed (kept pending): {e}", file=sys.stderr)
        return "failed"
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode == 0:
        print(f"recalled previous outage notice {message_id}")
        return "ok"
    m = re.search(r"code=(\d+)", out)
    if m and m.group(1) == RECALL_EXPIRED_CODE:
        print(
            f"recall {message_id} expired (code 230009), dropping from pending list",
            file=sys.stderr,
        )
        return "expired"
    print(
        f"recall previous notice failed (kept pending): {out.strip()[:200]}",
        file=sys.stderr,
    )
    return "failed"


def send_notice(chat_id: str, content: str) -> str:
    r = subprocess.run(
        SEND_CARD_CMD + [
            chat_id,
            "--mode",
            "text",
            "--title",
            "服务已恢复",
            "--content",
            content,
        ],
        capture_output=True,
        text=True,
        timeout=120,
        env=_subprocess_env(),
    )
    out = (r.stdout or "") + (r.stderr or "")
    m = re.search(r"message_id=(om_[A-Za-z0-9]+)", out)
    if r.returncode != 0 or not m:
        print(f"send outage notice failed: {out.strip()[:500]}", file=sys.stderr)
        sys.exit(1)
    return m.group(1)


def main() -> None:
    ap = argparse.ArgumentParser(description="发断线恢复通知，撤回上一条")
    ap.add_argument("--content", required=True, help="通知文本")
    ap.add_argument("--chat-id", default=DEFAULT_CHAT_ID)
    args = ap.parse_args()
    if not args.chat_id:
        print(
            "error: 未指定会话：传 --chat-id，或在 .env 里设 FEISHU_DM_CHAT_ID。",
            file=sys.stderr,
        )
        sys.exit(2)

    state = load_state()
    prev = state.get("message_id")
    pending = state.get("pending_recall") or []
    if not isinstance(pending, list):
        pending = []
    pending = [m for m in pending if isinstance(m, str) and m and m != prev]

    # 1. 先重试上次遗留的待撤回清单（最新一条 prev 不在清单里，
    #    即使接下来发送失败，聊天里也至少还剩 prev 这一条）。
    #    超期（230009）直接丢弃，其他失败保留。
    remaining: list[str] = []
    if pending:
        for mid in pending:
            if recall_previous(mid) == "failed":
                remaining.append(mid)
        if remaining != pending:
            save_state(prev, remaining)

    # 2. 发新通知。失败时 send_notice 内 sys.exit(1)，
    #    state 文件不动，旧通知仍在聊天里。
    new_id = send_notice(args.chat_id, args.content)

    # 3. 发送成功后立即落盘：新 id + 待撤回的旧 id。
    todo = ([prev] if prev else []) + remaining
    save_state(new_id, todo)

    # 4. 尝试撤回旧通知；成功后 state 只留新 id，失败则保留清单。
    still_pending = [mid for mid in todo if recall_previous(mid) == "failed"]
    if still_pending != todo:
        save_state(new_id, still_pending)
    print(f"sent outage notice {new_id}")


if __name__ == "__main__":
    main()
