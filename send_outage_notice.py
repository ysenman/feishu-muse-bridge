"""发一条断线恢复通知，同时撤回上一条同类通知，飞书里只保留最新的一条。

用法：
    .venv/bin/python send_outage_notice.py --content "刚刚服务断线约 X 分钟，..."

流程：
  1. 读 last_outage_notice.json（上次通知的 message_id），有则调
     recall_message.py 撤回（失败不阻塞，记到 stderr 继续）。
  2. 调 send_card.py 发新通知（文本模式）到私聊。
  3. 把新 message_id 写回 last_outage_notice.json。

chat_id 从环境变量 FEISHU_DM_CHAT_ID 取（见 .env.example），
或用 --chat-id 传入；两者都没有时报错退出，不写死任何会话 id。
state 文件与脚本同目录。凭证只从 .env 读，不打印。
"""
import argparse
import json
import os
import re
import subprocess
import sys

from dotenv import load_dotenv

load_dotenv()

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "last_outage_notice.json")
DEFAULT_CHAT_ID = os.environ.get("FEISHU_DM_CHAT_ID", "").strip()


def load_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(message_id: str) -> None:
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"message_id": message_id}, f, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


def recall_previous(message_id: str) -> None:
    try:
        r = subprocess.run(
            [sys.executable, os.path.join(HERE, "recall_message.py"), message_id],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if r.returncode == 0:
            print(f"recalled previous outage notice {message_id}")
        else:
            print(
                f"recall previous notice failed (ignored): "
                f"{(r.stderr or r.stdout or '').strip()[:200]}",
                file=sys.stderr,
            )
    except Exception as e:  # noqa: BLE001 - best effort, must not block the new notice
        print(f"recall previous notice failed (ignored): {e}", file=sys.stderr)


def send_notice(chat_id: str, content: str) -> str:
    r = subprocess.run(
        [
            sys.executable,
            os.path.join(HERE, "send_card.py"),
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

    prev = load_state().get("message_id")
    if prev:
        recall_previous(prev)
    new_id = send_notice(args.chat_id, args.content)
    save_state(new_id)
    print(f"sent outage notice {new_id}")


if __name__ == "__main__":
    main()
