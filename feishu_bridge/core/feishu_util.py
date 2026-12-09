"""回复分块 / Markdown 链接规范化 / 目标解析（提取报告第 23 节）。

- 分块：``chunk_text(text, limit=4000, mode="length"|"newline")``，
  fallback 上限 4000（报告第 23 节）；mentions 只挂首块由调用方
  用 ``mention.attach_mentions_first_chunk_only`` 实现。
- Markdown 链接规范化：``normalize_markdown_links``，按 clawdbot
  ``text/markdown-links.ts`` 的规则移植——围栏代码块与行内代码不动；
  裸 URL 与 ``<url>`` 自动链接转成显式 ``[label](url)``（飞书渲染下
  更稳定）；URL 里的 ``_``/``(``/``)`` 做最小编码；已有 Markdown 链接
  的目标只做字符规范化，不重复包装；行尾标点不吞进链接。
- 目标解析：``oc_`` → ``chat_id``、``ou_`` → ``open_id``、其余合法字符
  → ``user_id``；``normalize_feishu_target`` 去 ``chat:``/``user:``/
  ``open_id:`` 前缀（按 clawdbot ``targets.ts``）。
- 表格转换：``convert_markdown_tables(text, mode)``，``native`` 原样返回
  （卡片 Markdown 原生支持表格）；``simple`` 供纯文本消息用，去掉
  分隔行（``|---|---|``），只留表头与数据行。
"""
import hashlib
import re

DEFAULT_TEXT_CHUNK_LIMIT = 4000  # fallback 上限（报告第 23 节）


def make_uuid(scope: str, seq: int, text: str) -> str:
    """发送幂等键（改进方案 rev3，A2）：飞书 ``uuid`` 最长 50 字符。

    ``sha1(f"{scope}:{seq}:{text}")`` 的前 40 位；同一 ``(scope, seq,
    text)`` 在任何重试里生成相同的 ``uuid``，飞书在 1 小时内对同一
    ``uuid`` 只成功一次。队列回复路径用 ``scope=f"q{queue_id}"``，
    ``seq`` 为绝对块序号。
    """
    raw = f"{scope}:{seq}:{text}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:40]


def parse_uuid_opt(argv) -> str | None:
    """从 ``sys.argv[3:]`` 这类可选参数里取 ``--uuid <值>``（A2）。

    位置参数脚本（send_file.py / send_image.py）用：``--uuid`` 后须
    跟非空值；不传返回 None。"""
    args = list(argv or [])
    for i, a in enumerate(args):
        if a == "--uuid" and i + 1 < len(args) and args[i + 1].strip():
            return args[i + 1].strip()
    return None

# --- Markdown 链接规范化（移植自 markdown-links.ts） ---
_FENCED_CODE_RE = re.compile(r"(```[\s\S]*?```)")
_INLINE_CODE_RE = re.compile(r"(`[^`\n]*`)")
# URL 字符类：排除 `]`（避免把刚生成的 [label](url) 的标签部分再匹配进来）
# 与 CJK/全角字符（中文正文里 URL 后常直接跟汉字，如“…看 https://…吧”）。
_URL_RE = re.compile(r"https?://[^\s<>\"'`\]\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef]+")
_TRAILING_PUNCT_RE = re.compile(r"[.,;!?\u3002\uff0c\uff1b\uff01\uff1f\u3001]")
_AUTO_LINK_RE = re.compile(r"<\s*(https?://[^>\s]+)\s*>")
_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|(?:\s*:?-{3,}:?\s*\|)+\s*$")


def _normalize_url_for_feishu(url: str) -> str:
    return url.replace("_", "%5F").replace("(", "%28").replace(")", "%29")


def _build_markdown_link(url: str) -> str:
    label = url.replace("[", "\\[").replace("]", "\\]")
    return f"[{label}]({url})"


def _count_parens(text: str):
    return text.count("("), text.count(")")


def _split_trailing_punctuation(raw_url: str):
    url, trailing = raw_url, ""
    open_c, close_c = _count_parens(raw_url)
    while url:
        tail = url[-1]
        close_paren_overflow = tail == ")" and close_c > open_c
        if not _TRAILING_PUNCT_RE.match(tail) and not close_paren_overflow:
            break
        if tail == ")":
            close_c -= 1
        trailing = tail + trailing
        url = url[:-1]
    return url, trailing


def _wrap_bare_urls(text: str) -> str:
    def _auto_link(m):
        url, trailing = _split_trailing_punctuation(m.group(1))
        if not url:
            return m.group(0)
        return f"{_build_markdown_link(_normalize_url_for_feishu(url))}{trailing}"

    converted = _AUTO_LINK_RE.sub(_auto_link, text)

    def _url(m):
        raw = m.group(0)
        url, trailing = _split_trailing_punctuation(raw)
        if not url:
            return raw
        normalized = _normalize_url_for_feishu(url)
        start = m.start()
        # 已是 Markdown 链接的标签部分（前面是 "["）时原样保留，不重复包装。
        if start >= 1 and converted[start - 1] == "[":
            return f"{raw}"
        # 已是 Markdown 链接的目标（前面是 "]("）时只规范化字符，不重复包装。
        if start >= 2 and converted[max(0, start - 2):start] == "](":
            return f"{normalized}{trailing}"
        return f"{_build_markdown_link(normalized)}{trailing}"

    return _URL_RE.sub(_url, converted)


def _normalize_non_code_segments(text: str) -> str:
    parts = _INLINE_CODE_RE.split(text)
    return "".join(
        p if (i % 2 == 1 and p.startswith("`")) else _wrap_bare_urls(p)
        for i, p in enumerate(parts))


def _normalize_code_block_fences(block: str) -> str:
    lines = block.split("\n")
    return "\n".join(
        re.sub(r"^\s+", "", line) if re.match(r"^\s*```", line) else line
        for line in lines)


def normalize_markdown_links(text: str) -> str:
    """发送前统一过一遍：裸链接转显式 Markdown 链接，代码块/行内代码不动。"""
    if not text:
        return text
    text = _normalize_code_block_fences(text)
    if "http://" not in text and "https://" not in text:
        return text
    parts = _FENCED_CODE_RE.split(text)
    return "".join(
        p if (i % 2 == 1 and p.startswith("```")) else _normalize_non_code_segments(p)
        for i, p in enumerate(parts))


def convert_markdown_tables(text: str, mode: str = "native") -> str:
    """表格转换：``native`` 原样（卡片用）；``simple`` 去分隔行（纯文本用）。"""
    if mode == "simple":
        return "\n".join(
            line for line in (text or "").split("\n")
            if not _TABLE_SEPARATOR_RE.match(line))
    if mode != "native":
        raise ValueError(f"unknown table mode: {mode!r} (native|simple)")
    return text


# --- 分块 ---
def _split_hard(text: str, limit: int) -> list:
    """按长度硬切，尽量在换行处断开；保证每块 <= limit。"""
    chunks = []
    while text:
        if len(text) <= limit:
            chunks.append(text)
            break
        cut = text.rfind("\n", 0, limit)
        if cut <= 0:
            cut = limit
        else:
            cut += 1  # 保留换行符在前一块
        chunks.append(text[:cut])
        text = text[cut:]
    return chunks


def chunk_text(text: str, limit: int = DEFAULT_TEXT_CHUNK_LIMIT,
               mode: str = "length") -> list:
    """把回复按长度/换行分块。

    ``length``：硬切，尽量在换行处断开；``newline``：先按空行分段，
    再按行分，最后对超长行硬切。空文本返回 ``[]``；``limit <= 0``
    视为 ``DEFAULT_TEXT_CHUNK_LIMIT``。每块长度都不超过 limit。
    """
    if not text:
        return []
    if not limit or limit <= 0:
        limit = DEFAULT_TEXT_CHUNK_LIMIT
    if mode not in ("length", "newline"):
        raise ValueError(f"unknown chunk mode: {mode!r} (length|newline)")
    if mode == "length" or len(text) <= limit:
        return _split_hard(text, limit)
    # newline 模式：段 -> 行 -> 硬切，拼接时不丢分隔符。
    chunks, current = [], ""

    def _flush():
        nonlocal current
        if current:
            chunks.append(current)
            current = ""

    def _add(piece: str):
        nonlocal current
        if not current:
            current = piece
        elif len(current) + len(piece) <= limit:
            current += piece
        else:
            _flush()
            current = piece

    for para in re.split(r"(?<=\n\n)", text):
        if not para:
            continue
        if len(para) <= limit:
            _add(para)
            continue
        _flush()
        for line in re.split(r"(?<=\n)", para):
            if not line:
                continue
            if len(line) <= limit:
                _add(line)
            else:
                _flush()
                chunks.extend(_split_hard(line, limit))
    _flush()
    return chunks


# --- 目标解析（移植自 targets.ts） ---
CHAT_ID_PREFIX = "oc_"
OPEN_ID_PREFIX = "ou_"
_USER_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


def detect_id_type(id: str):
    """``oc_`` → chat_id；``ou_`` → open_id；其余合法字符 → user_id；非法 → None。"""
    trimmed = (id or "").strip()
    if trimmed.startswith(CHAT_ID_PREFIX):
        return "chat_id"
    if trimmed.startswith(OPEN_ID_PREFIX):
        return "open_id"
    if _USER_ID_RE.match(trimmed):
        return "user_id"
    return None


def normalize_feishu_target(raw: str):
    """去 ``chat:``/``user:``/``open_id:`` 前缀；空串返回 None。"""
    trimmed = (raw or "").strip()
    if not trimmed:
        return None
    lowered = trimmed.lower()
    for prefix in ("chat:", "user:", "open_id:"):
        if lowered.startswith(prefix):
            return trimmed[len(prefix):].strip() or None
    return trimmed


def resolve_receive_id_type(id: str) -> str:
    """目标解析：``oc_`` → chat_id，``ou_`` → open_id，其余 → user_id。"""
    trimmed = (id or "").strip()
    if trimmed.startswith(CHAT_ID_PREFIX):
        return "chat_id"
    if trimmed.startswith(OPEN_ID_PREFIX):
        return "open_id"
    return "user_id"


def parse_target(raw: str):
    """目标解析入口：返回 ``(receive_id_type, receive_id)``；非法返回 ``(None, None)``。"""
    target = normalize_feishu_target(raw)
    if not target:
        return None, None
    return resolve_receive_id_type(target), target


def format_feishu_target(id: str, type: str | None = None) -> str:
    """按 targets.ts 的格式：chat_id 目标写作 ``chat:<id>``，open_id 写作 ``user:<id>``。"""
    trimmed = (id or "").strip()
    if type == "chat_id" or trimmed.startswith(CHAT_ID_PREFIX):
        return f"chat:{trimmed}"
    if type == "open_id" or trimmed.startswith(OPEN_ID_PREFIX):
        return f"user:{trimmed}"
    return trimmed


def looks_like_feishu_id(raw: str) -> bool:
    trimmed = (raw or "").strip()
    if not trimmed:
        return False
    if re.match(r"^(chat|user|open_id):", trimmed, re.IGNORECASE):
        return True
    return trimmed.startswith(CHAT_ID_PREFIX) or trimmed.startswith(OPEN_ID_PREFIX)
