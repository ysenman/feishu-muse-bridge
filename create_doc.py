"""在飞书创建云文档（docx）并写入内容。v2：走官方 convert 接口转 Markdown。

用法：
    .venv/bin/python create_doc.py --title "标题"
        [--content-file 文本文件 | --content "多行文本"]
        [--share-to <open_id>] [--no-share]

流程（已按飞书开放平台文档与 lark-oapi SDK 核对）：
    1. POST /docx/v1/documents 创建文档（只传 title）。
    2. POST /docx/v1/documents/blocks/convert
       {"content_type": "markdown", "content": ...}
       拿到扁平块数组 + first_level_block_ids，按顶层顺序重排，
       剥离只读字段（block_id / parent_id / comment_ids），children 的
       id 列表换成嵌套结构。
    3. POST /docx/v1/documents/{doc_id}/blocks/{doc_id}/children
       分批写入，每批最多 50 个顶层块，每批间隔 0.4 秒。
    4. POST /drive/v1/permissions/{doc_id}/members?type=docx
       {"member_type": "openid", "member_id": ..., "perm": "edit"}
       把文档以编辑权限分享给发送者（默认本桥用户）；分享失败只告警，
       不影响文档本身。

降级与重试（参考 clawdbot-feishu）：
    - convert 失败时回退到手拼块（# / ## / - / 段落四种）；
    - convert 成功但返回 0 个块时直接报错；
    - 可重试错误码 429、1254290、1254291、1255040 最多重试 4 次，
      指数退避 250ms→2500ms ±20% 抖动；整批写入失败则逐个重试；
    - 内容里的 Markdown 表格飞书无法新建（convert 会跳过），
      检测到表格先告警，不静默丢掉；若 convert 结果里出现
      表格块（block_type 31）也丢弃并告警。

凭证只从 .env 读（FEISHU_APP_ID / FEISHU_APP_SECRET），不打印。
失败时打印飞书返回的 code/msg 并以非零退出。
"""
import argparse
import json
import os
import random
import sys
import time

import requests
from dotenv import load_dotenv

load_dotenv()

BASE = "https://open.feishu.cn/open-apis"
BATCH_SIZE = 50
BATCH_SLEEP = 0.4
MAX_RETRIES = 4
RETRY_CODES = {429, 1254290, 1254291, 1255040}
RETRY_BASE_MS = 250
RETRY_MAX_MS = 2500
DEFAULT_SHARE_TO = os.environ.get("FEISHU_OWNER_OPEN_ID", "").strip()  # 未设置时不自动分享

# 手拼块降级用（v1 的逻辑，convert 失败时回退）
BLOCK_TYPES = {
    "text": (2, "text"),
    "heading1": (3, "heading1"),
    "heading2": (4, "heading2"),
    "bullet": (12, "bullet"),
}
# convert 结果里要剥离的只读字段
READONLY_FIELDS = {"block_id", "parent_id", "comment_ids"}


def get_tenant_access_token() -> str:
    resp = requests.post(
        f"{BASE}/auth/v3/tenant_access_token/internal",
        json={
            "app_id": os.environ["FEISHU_APP_ID"],
            "app_secret": os.environ["FEISHU_APP_SECRET"],
        },
        timeout=30,
    )
    data = resp.json()
    if data.get("code") != 0:
        print(f"get tenant_access_token failed: code={data.get('code')} msg={data.get('msg')}", file=sys.stderr)
        sys.exit(1)
    return data["tenant_access_token"]


def _backoff_sleep(attempt: int) -> None:
    delay_ms = min(RETRY_BASE_MS * (2 ** attempt), RETRY_MAX_MS)
    delay_ms *= random.uniform(0.8, 1.2)
    time.sleep(delay_ms / 1000.0)


def api_call(headers: dict, method: str, url: str, payload: dict | None, what: str) -> dict:
    """带可重试码退避的飞书 API 调用；最终失败抛 RuntimeError。"""
    last = None
    for attempt in range(MAX_RETRIES + 1):
        resp = requests.request(method, url, headers=headers, json=payload, timeout=60)
        data = resp.json()
        if data.get("code") == 0:
            return data
        last = data
        code = data.get("code")
        if code in RETRY_CODES and attempt < MAX_RETRIES:
            print(f"[retry] {what} code={code} attempt={attempt + 1}/{MAX_RETRIES}", file=sys.stderr)
            _backoff_sleep(attempt)
            continue
        break
    raise RuntimeError(f"{what} failed: code={last.get('code')} msg={last.get('msg')}")


def parse_lines(content: str) -> list:
    """v1 手拼块（降级用）：`# ` 一级标题、`## ` 二级标题、`- ` 列表、其余正文。"""
    blocks = []
    for raw in content.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("## "):
            kind, text = "heading2", line[3:].strip()
        elif line.startswith("# "):
            kind, text = "heading1", line[2:].strip()
        elif line.startswith("- "):
            kind, text = "bullet", line[2:].strip()
        else:
            kind, text = "text", line
        if not text:
            continue
        block_type, key = BLOCK_TYPES[kind]
        blocks.append({"block_type": block_type, key: {"elements": [{"text_run": {"content": text}}]}})
    return blocks


def has_markdown_table(content: str) -> bool:
    """检测 Markdown 表格行（| 列 | 列 |），飞书 convert 无法新建表格。"""
    for line in content.splitlines():
        s = line.strip()
        if s.startswith("|") and s.endswith("|") and s.count("|") >= 3:
            return True
    return False


def _clean_block(raw: dict, by_id: dict) -> dict | None:
    """把 convert 返回的扁平块转成 children-create 可用的嵌套块。

    剥离只读字段；children 的 id 列表递归换成嵌套块；表格块（31）
    无法新建，直接丢弃返回 None。
    """
    if raw.get("block_type") == 31:
        return None
    block = {k: v for k, v in raw.items() if k not in READONLY_FIELDS and k != "children"}
    children = []
    for child_id in raw.get("children") or []:
        child_raw = by_id.get(child_id)
        if not child_raw:
            continue
        child = _clean_block(child_raw, by_id)
        if child is not None:
            children.append(child)
    if children:
        block["children"] = children
    return block


def convert_markdown(headers: dict, content: str) -> list:
    """调官方 convert 接口把 Markdown 转成顶层块列表（嵌套结构）。"""
    data = api_call(
        headers, "POST", f"{BASE}/docx/v1/documents/blocks/convert",
        {"content_type": "markdown", "content": content},
        "convert markdown",
    )
    payload = data.get("data") or {}
    raw_blocks = payload.get("blocks") or []
    first_ids = payload.get("first_level_block_ids") or []
    by_id = {b.get("block_id"): b for b in raw_blocks if b.get("block_id")}
    top = []
    dropped_tables = 0
    for bid in first_ids:
        raw = by_id.get(bid)
        if not raw:
            continue
        if raw.get("block_type") == 31:
            dropped_tables += 1
            continue
        block = _clean_block(raw, by_id)
        if block is not None:
            top.append(block)
    if dropped_tables:
        print(f"警告：convert 结果含 {dropped_tables} 个表格块，飞书无法新建表格，已丢弃。", file=sys.stderr)
    return top


def write_blocks(headers: dict, doc_id: str, blocks: list) -> int:
    """分批写入顶层块；整批失败时逐个重试；返回成功写入的块数。"""
    written = 0
    url = f"{BASE}/docx/v1/documents/{doc_id}/blocks/{doc_id}/children"
    for i in range(0, len(blocks), BATCH_SIZE):
        batch = blocks[i:i + BATCH_SIZE]
        try:
            api_call(headers, "POST", url, {"children": batch}, f"create blocks batch {i // BATCH_SIZE + 1}")
            written += len(batch)
            print(f"wrote {len(batch)} blocks (batch {i // BATCH_SIZE + 1})")
        except RuntimeError as exc:
            print(f"[fallback] {exc}，逐个重试本批 {len(batch)} 个块", file=sys.stderr)
            for j, block in enumerate(batch):
                try:
                    api_call(headers, "POST", url, {"children": [block]}, f"create block {i + j + 1}")
                    written += 1
                except RuntimeError as exc2:
                    print(f"[warn] block {i + j + 1} 写入失败，已跳过：{exc2}", file=sys.stderr)
        time.sleep(BATCH_SLEEP)
    return written


def maybe_share_document(headers: dict, doc_id: str, share_to: str) -> None:
    """自动分享：未设置 FEISHU_OWNER_OPEN_ID（或传了 --no-share）时跳过并告警。"""
    if not share_to:
        print("跳过自动分享：未设置 FEISHU_OWNER_OPEN_ID，"
              "可用 --share-to 指定分享对象。", file=sys.stderr)
        return
    share_document(headers, doc_id, share_to)


def share_document(headers: dict, doc_id: str, share_to: str) -> None:
    """把文档以编辑权限分享给指定 open_id；失败只告警，不影响主流程。"""
    try:
        api_call(
            headers, "POST",
            f"{BASE}/drive/v1/permissions/{doc_id}/members?type=docx",
            {"member_type": "openid", "member_id": share_to, "perm": "edit"},
            "share document",
        )
        print(f"shared to {share_to} (edit)")
    except RuntimeError as exc:
        print(f"[warn] 自动分享失败，文档本身已创建：{exc}", file=sys.stderr)
        print("[warn] 分享是权限问题：上面错误信息里已列出可开通的任一权限"
              "（例如 drive:drive 或 docs:permission.member:create），"
              "请在飞书后台开通其中一个并发布版本后重试。", file=sys.stderr)


def main() -> None:
    parser = argparse.ArgumentParser(description="在飞书创建云文档并写入内容（v2：convert 接口）")
    parser.add_argument("--title", required=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--content-file", default="")
    group.add_argument("--content", default="")
    parser.add_argument("--share-to", default=DEFAULT_SHARE_TO,
                        help="建完后以编辑权限分享给该 open_id（默认本桥用户）")
    parser.add_argument("--no-share", action="store_true", help="建完后不自动分享")
    args = parser.parse_args()

    content = ""
    if args.content_file:
        with open(args.content_file, encoding="utf-8") as f:
            content = f.read()
    elif args.content:
        content = args.content

    token = get_tenant_access_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json; charset=utf-8",
    }

    if content and has_markdown_table(content):
        print("警告：内容含 Markdown 表格，飞书无法新建表格，"
              "表格部分将被跳过（不会静默丢掉其他内容）。", file=sys.stderr)

    try:
        data = api_call(headers, "POST", f"{BASE}/docx/v1/documents",
                        {"title": args.title}, "create document")
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
    doc_id = data["data"]["document"]["document_id"]
    print(f"document_id={doc_id}")
    print(f"url=https://feishu.cn/docx/{doc_id}")

    if not content.strip():
        if not args.no_share:
            maybe_share_document(headers, doc_id, args.share_to)
        return

    blocks = None
    try:
        blocks = convert_markdown(headers, content)
    except RuntimeError as exc:
        print(f"[warn] convert 接口失败，回退到手拼块：{exc}", file=sys.stderr)
    if blocks is None:
        blocks = parse_lines(content)
        print(f"[fallback] 手拼块 {len(blocks)} 个", file=sys.stderr)
    if not blocks:
        print("error: 内容转换后得到 0 个块，无法写入", file=sys.stderr)
        sys.exit(1)

    written = write_blocks(headers, doc_id, blocks)
    print(f"total blocks written: {written}/{len(blocks)}")
    if written == 0:
        print("error: 最终插入 0 个块", file=sys.stderr)
        sys.exit(1)

    if not args.no_share:
        maybe_share_document(headers, doc_id, args.share_to)


if __name__ == "__main__":
    main()
