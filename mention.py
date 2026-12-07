"""@ 转发处理（clawdbot-feishu 提取报告第 15 节，mention.ts 的 Python 版）。

规则（与原文一致）：
- 解析 @ 时过滤掉机器人自身，保留 ``{open_id, name, key}``
  （``key`` 为原文占位符，如 ``@_user_1``）。
- 是否转发请求：群聊需同时 @机器人 + 至少一个其他人才成立；
  私聊只要 @了任一非机器人用户即成立。
- 格式差异，不可混用：文本消息 ``<at user_id="{openId}">{name}</at>``、
  ``@所有人`` 为 ``<at user_id="all">Everyone</at>``；
  卡片消息 ``<at id={openId}></at>``、``<at id=all></at>``。
- ``mentions`` 只挂首个分块，避免多块重复 @（见 feishu_util.chunk_text
  与调用方的分块发送循环）。

机器人 open_id 取环境变量 ``FEISHU_BOT_OPEN_ID``（未设置时不过滤机器人自身），
或在调用时显式传入。
"""
import html
import os
import re
from dataclasses import dataclass

DEFAULT_BOT_OPEN_ID = os.environ.get("FEISHU_BOT_OPEN_ID", "").strip()
BOT_OPEN_ID = DEFAULT_BOT_OPEN_ID  # 未设置时不过滤机器人自身

AT_TAG_RE = re.compile(r'<at\s+user_id="([^"]+)">(.*?)</at>', re.DOTALL)

# L5：open_id 只允许字母/数字/下划线；字面量 "all" 另行处理
#（format_mention_all_*），这里出现即非法——否则 <at user_id="all">
# 会被飞书解析成 @所有人。
OPEN_ID_RE = re.compile(r"^[A-Za-z0-9_]+$")


def _validate_open_id(open_id: str) -> str:
    """校验单个用户的 open_id，非法时抛 ValueError。"""
    if not open_id or open_id == "all" or not OPEN_ID_RE.match(open_id):
        raise ValueError(f"invalid open_id for @ mention: {open_id!r}")
    return open_id


def _escape_name(name: str) -> str:
    """转义 @ 显示名里的 <>&"'，防止 </at> 截断标签或注入假 @所有人。"""
    return html.escape(name, quote=True)


@dataclass
class MentionTarget:
    open_id: str
    name: str = ""
    key: str = ""  # 原文占位符，如 @_user_1；手工构造时可为空

    def display_name(self) -> str:
        return self.name.strip() or self.open_id


def _as_target(m) -> MentionTarget | None:
    """把飞书事件 mentions 里的一项（dict）转成 MentionTarget；缺 open_id 则丢弃。"""
    if isinstance(m, MentionTarget):
        return m if m.open_id else None
    if not isinstance(m, dict):
        return None
    ident = m.get("id") or {}
    if isinstance(ident, dict):
        open_id = ident.get("open_id") or ""
    elif isinstance(ident, str):
        open_id = ident
    else:
        open_id = ""
    open_id = open_id or m.get("open_id") or m.get("user_id") or ""
    if not open_id:
        return None
    return MentionTarget(open_id=open_id,
                         name=m.get("name") or "",
                         key=m.get("key") or "")


def extract_mention_targets(mentions, bot_open_id: str | None = None) -> list:
    """从事件 mentions 列表里抽出 @ 目标，过滤机器人自身。"""
    bot_open_id = bot_open_id or BOT_OPEN_ID
    targets = []
    for m in mentions or []:
        t = _as_target(m)
        if t is None or t.open_id == bot_open_id:
            continue
        targets.append(t)
    return targets


def is_mention_forward_request(mentions, chat_type: str = "p2p",
                               bot_open_id: str | None = None) -> bool:
    """是否 @ 转发请求：群聊需 @机器人 + 至少一个其他人；私聊 @任一非机器人用户即可。"""
    bot_open_id = bot_open_id or BOT_OPEN_ID
    mentions = list(mentions or [])
    if not mentions:
        return False
    ids = []
    for m in mentions:
        t = _as_target(m)
        if t is not None:
            ids.append(t.open_id)
    has_other = any(i != bot_open_id for i in ids)
    if chat_type == "group":
        return any(i == bot_open_id for i in ids) and has_other
    return has_other


def extract_message_body(text: str, mention_keys) -> str:
    """去掉正文里的 @ 占位符（如 @_user_1），多余空白压成一个空格。"""
    result = text or ""
    for key in mention_keys or []:
        if key:
            result = result.replace(key, "")
    return re.sub(r"\s+", " ", result).strip()


def parse_at_tags_from_text(text: str) -> list:
    """从文本消息内容里解析 ``<at user_id="...">name</at>``，返回 MentionTarget 列表。"""
    return [MentionTarget(open_id=m.group(1), name=m.group(2) or "")
            for m in AT_TAG_RE.finditer(text or "")]


def format_mention_for_text(target: MentionTarget) -> str:
    _validate_open_id(target.open_id)
    return f'<at user_id="{target.open_id}">{_escape_name(target.display_name())}</at>'


def format_mention_all_for_text() -> str:
    return '<at user_id="all">Everyone</at>'


def format_mention_for_card(target: MentionTarget) -> str:
    _validate_open_id(target.open_id)
    return f"<at id={target.open_id}></at>"


def format_mention_all_for_card() -> str:
    return "<at id=all></at>"


def _valid_targets(targets) -> list:
    """过滤掉 open_id 非法的目标（L5），其余原样保留。"""
    valid = []
    for t in targets or []:
        try:
            _validate_open_id(t.open_id)
        except (ValueError, AttributeError):
            continue
        valid.append(t)
    return valid


def build_mentioned_message(targets, message: str) -> str:
    """文本消息：在正文前拼 @ 标签（无目标时原样返回；非法目标被丢弃）。"""
    targets = _valid_targets(targets)
    if not targets:
        return message
    parts = [format_mention_for_text(t) for t in targets]
    return f"{' '.join(parts)} {message}"


def build_mentioned_card_content(targets, message: str) -> str:
    """卡片内容：在正文前拼卡片 @ 标签（无目标时原样返回；非法目标被丢弃）。"""
    targets = _valid_targets(targets)
    if not targets:
        return message
    parts = [format_mention_for_card(t) for t in targets]
    return f"{' '.join(parts)} {message}"


def attach_mentions_first_chunk_only(chunks, targets, card: bool = False) -> list:
    """把 @ 只挂首块：返回与 chunks 等长的字符串列表，首块带 @，其余原样。

    空 chunks 返回 []；无 targets 时原样返回 chunks 的副本。
    """
    chunks = list(chunks or [])
    if not chunks:
        return []
    targets = list(targets or [])
    if not targets:
        return list(chunks)
    build = build_mentioned_card_content if card else build_mentioned_message
    return [build(targets, chunks[0])] + list(chunks[1:])
