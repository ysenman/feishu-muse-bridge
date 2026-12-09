"""P0 只读意图分类器（M1 度量复核用）：给队列里的一行打 intent 标签。

只写 messages.intent 列与日志，不改变任何路由行为。hook 脚本在轮询查到
最旧一条之后、分类/唤醒之前调用；失败只记日志，不阻塞唤醒。
取值：fastpath:<命令> / group_at / task_request / minutes_request / other。

判定优先级（事前定义）：锚定正则命中快路径命令形态 → fastpath:<命令>；
非私聊会话（chat_id != FEISHU_DM_CHAT_ID）→ group_at；含提任务关键词 →
task_request；含纪要关键词 → minutes_request；其余 → other。
注意：这里的 intent 只是 M1 复核的 GROUP BY 依据，与决策表里的“宽松匹配
消息数”不是同一个数——宽松匹配（子串包含，词表：天气、记、几点、星期、
状态、帮助）只当粗筛，在复核时另行统计并列出命中样例。

用法（hook 调用）：FEISHU_DM_CHAT_ID=oc_... python3 -m feishu_bridge.tools.intent_classifier <db> <row_id>
只用标准库，可用系统 python3 运行。已打过标签的行不再重写。
"""
import json
import os
import re
import sqlite3
import sys

# 快路径命令的锚定正则（与需求 R-F3-03～R-F3-07 同款，只用于分类，不路由）。
FASTPATH_PATTERNS = [
    ("weather", [r"^查天气([：:\s](?P<city>.+))?$",
                 r"^天气([：:\s](?P<city>.+))?$"]),
    ("note", [r"^记一条[：:\s](?P<text>.+)$"]),
    ("status", [r"^查状态$", r"^桥状态$"]),
    ("help", [r"^帮助$", r"^菜单$"]),
    ("time", [r"^现在几点$", r"^今天星期几$"]),
]
TASK_KEYWORDS = ("做成任务", "提任务", "记下来", "提醒我", "建个任务", "创建任务")
MINUTES_KEYWORDS = ("总结一下", "生成纪要", "总结今天", "总结昨天",
                    "总结最近", "错过了什么", "纪要")
REPLY_PREFIX_RE = re.compile(r'^\[Replying to: ".*?"\]\n', re.DOTALL)
AT_PLACEHOLDER_RE = re.compile(r"^(@_user_\d+\s*)+")


def normalize_text(content: str) -> str:
    """剥掉引用前缀行与行首 @ 占位符，去首尾空白（与 D-F3-02 同款归一化）。"""
    text = (content or "").strip()
    text = REPLY_PREFIX_RE.sub("", text).strip()
    text = AT_PLACEHOLDER_RE.sub("", text).strip()
    return text


def classify_intent(content, message_type, chat_id, dm_chat_id="") -> str:
    """纯函数：返回 intent 标签。不读库、不写库，可直接单测。"""
    text = normalize_text(content)
    if (message_type or "") == "text" and text:
        for name, patterns in FASTPATH_PATTERNS:
            for pat in patterns:
                if re.match(pat, text):
                    return f"fastpath:{name}"
    # 群聊判定：chat_id 不是私聊 DM 的 chat_id 即为群聊。本桥只有一个私聊
    # 会话；dm_chat_id 为空（未配置）时跳过该判断，不猜。
    if chat_id and dm_chat_id and chat_id != dm_chat_id:
        return "group_at"
    for kw in TASK_KEYWORDS:
        if kw in text:
            return "task_request"
    for kw in MINUTES_KEYWORDS:
        if kw in text:
            return "minutes_request"
    return "other"


def classify_row(db_path: str, row_id: int, dm_chat_id: str = "") -> str:
    """读一行、算 intent、写回（已打标签的不重写）。返回 intent。"""
    conn = sqlite3.connect(db_path, timeout=10)
    try:
        row = conn.execute(
            "SELECT message_type, content, chat_id, intent FROM messages "
            "WHERE id=?", (row_id,)).fetchone()
        if row is None:
            raise ValueError(f"message id={row_id} not found")
        message_type, content, chat_id, intent = row
        if intent:
            return intent
        intent = classify_intent(content, message_type, chat_id, dm_chat_id)
        conn.execute("UPDATE messages SET intent=? WHERE id=?",
                     (intent, row_id))
        conn.commit()
        return intent
    finally:
        conn.close()


def main(argv) -> int:
    if len(argv) != 3:
        print("usage: intent_classifier.py <db_path> <row_id>", file=sys.stderr)
        return 2
    try:
        row_id = int(argv[2])
    except ValueError:
        print(f"invalid row id: {argv[2]!r}", file=sys.stderr)
        return 2
    dm_chat_id = os.environ.get("FEISHU_DM_CHAT_ID", "").strip()
    try:
        intent = classify_row(argv[1], row_id, dm_chat_id)
    except Exception as exc:  # noqa: BLE001 - 失败由 hook 记日志，不阻塞唤醒
        print(f"intent classify failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"id": row_id, "intent": intent}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
