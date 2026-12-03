"""发飞书卡片消息（auto 模式）。

用法：
    .venv/bin/python send_card.py <chat_id> --title "标题"
        [--content-file 文件 | --content "多行文本"]
        [--mode auto|text|card]
        [--mention <open_id>[:<名字>] ...] [--mention-all]

auto 规则：短文本（约 500 字以内，且无标题/列表/代码围栏）走
普通文本消息（msg_type "text"）；长回复，或含标题/列表/代码
围栏，走 interactive 卡片。--mode text/card 可强制指定。

发送前统一处理（参考 clawdbot-feishu）：
- Markdown 链接规范化（feishu_util.normalize_markdown_links）；
- 文本模式按 4000 字 fallback 分块（newline 模式），@ 只挂首块；
- 卡片模式的 @（卡片格式 ``<at id=...>``）只挂首个 markdown 元素；
- 目标解析：``oc_`` → chat_id、``ou_`` → open_id、前缀归一化
  （``chat:``/``user:``/``open_id:``），``<chat_id>`` 位置可填任一形式。

卡片用飞书卡片 JSON schema 2.0：config.wide_screen_mode、
header（标题 + 蓝色模板）、body.elements 里的 markdown 元素，
内容按段落分块（每块不超约 3000 字），链接用 Markdown 写法。
以 msg_type "interactive" 发到 /open-apis/im/v1/messages。
打印所用模式与返回的 message_id。

凭证只从 .env 读（FEISHU_APP_ID / FEISHU_APP_SECRET），不打印。
失败时打印统一格式的飞书错误（code/msg/log_id）并以非零退出；若报
99991672，把缺的权限名如实记下来，不反复重试。
"""
import argparse
import json
import os
import re
import sys

from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from feishu_api import (FeishuError, api_request, fail_error,
                        get_tenant_access_token)
from feishu_util import (DEFAULT_TEXT_CHUNK_LIMIT, chunk_text,
                         normalize_markdown_links, parse_target)
from mention import (MentionTarget, attach_mentions_first_chunk_only,
                     format_mention_all_for_card,
                     format_mention_all_for_text)

load_dotenv()

TEXT_LIMIT = 500          # auto 模式下走文本消息的字数上限
CARD_CHUNK = 3000         # 单个卡片 markdown 元素的内容上限（字）

HEADING_RE = re.compile(r"(?m)^#{1,6}\s+\S")
LIST_RE = re.compile(r"(?m)^(\s*[-*+]\s+\S|\s*\d+[.)]\s+\S)")


def parse_mention_args(values) -> list:
    """解析 --mention 参数：``open_id`` 或 ``open_id:名字``。"""
    targets = []
    for v in values or []:
        if ":" in v:
            open_id, name = v.split(":", 1)
        else:
            open_id, name = v, ""
        open_id = open_id.strip()
        if not open_id:
            continue
        targets.append(MentionTarget(open_id=open_id, name=name.strip()))
    return targets


def needs_card(content: str) -> bool:
    """auto 规则：长文本，或含标题/列表/代码围栏，走卡片。"""
    if len(content) > TEXT_LIMIT:
        return True
    if "```" in content:
        return True
    if HEADING_RE.search(content) or LIST_RE.search(content):
        return True
    return False


def build_card(title: str, content: str, targets=None) -> dict:
    """把内容按段落分块，拼成 schema 2.0 的卡片 JSON；@ 只挂首个元素。"""
    elements = []
    current = ""
    for para in content.split("\n\n"):
        para = para.strip("\n")
        if not para.strip():
            continue
        piece = para if not current else current + "\n\n" + para
        if len(piece) > CARD_CHUNK:
            if current:
                elements.append({"tag": "markdown", "content": current})
            # 单段本身超长时按行切
            current = ""
            for line in para.splitlines():
                if len(current) + len(line) + 1 > CARD_CHUNK and current:
                    elements.append({"tag": "markdown", "content": current})
                    current = line
                else:
                    current = f"{current}\n{line}" if current else line
        else:
            current = piece
    if current:
        elements.append({"tag": "markdown", "content": current})
    if not elements:
        elements = [{"tag": "markdown", "content": "(空内容)"}]
    if targets:
        first = attach_mentions_first_chunk_only(
            [e["content"] for e in elements], targets, card=True)
        for e, c in zip(elements, first):
            e["content"] = c
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": "blue",
        },
        "body": {"elements": elements},
    }


def send_message(token: str, receive_id: str, receive_id_type: str,
                 msg_type: str, content: dict) -> str:
    try:
        data = api_request(
            "POST", f"/im/v1/messages?receive_id_type={receive_id_type}",
            token, "send message",
            body={"receive_id": receive_id, "msg_type": msg_type,
                  "content": json.dumps(content, ensure_ascii=False)},
        )
    except FeishuError as e:
        fail_error(e, "send message")
    return data["message_id"]


def main() -> None:
    parser = argparse.ArgumentParser(description="发飞书卡片消息（auto 模式）")
    parser.add_argument("chat_id", help="会话 id（oc_/ou_/chat: 等形式均可）")
    parser.add_argument("--title", required=True, help="卡片标题（文本模式下不用）")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--content-file", default="")
    group.add_argument("--content", default="")
    parser.add_argument("--mode", choices=["auto", "text", "card"], default="auto",
                        help="auto：短文本走文本消息，长/结构化内容走卡片（默认）")
    parser.add_argument("--mention", action="append", default=[],
                        help="要 @ 的人：open_id 或 open_id:名字，可重复")
    parser.add_argument("--mention-all", action="store_true",
                        help="@所有人（只在群聊有效）")
    args = parser.parse_args()

    content = ""
    if args.content_file:
        with open(args.content_file, encoding="utf-8") as f:
            content = f.read()
    elif args.content:
        content = args.content
    if not content.strip():
        print("error: 内容为空，请用 --content 或 --content-file 提供内容", file=sys.stderr)
        sys.exit(1)

    receive_id_type, receive_id = parse_target(args.chat_id)
    if not receive_id:
        print(f"error: 无效的目标 id：{args.chat_id!r}", file=sys.stderr)
        sys.exit(1)

    targets = parse_mention_args(args.mention)

    # 链接规范化（发送前统一过一遍；代码块/行内代码不动）
    content = normalize_markdown_links(content)

    if args.mode == "text":
        use_card = False
    elif args.mode == "card":
        use_card = True
    else:
        use_card = needs_card(content)

    try:
        token = get_tenant_access_token()
    except FeishuError as e:
        fail_error(e, "get tenant_access_token")

    if use_card:
        if args.mention_all:
            content = format_mention_all_for_card() + " " + content
        message_id = send_message(token, receive_id, receive_id_type,
                                  "interactive",
                                  build_card(args.title, content, targets))
        print(f"mode=card message_id={message_id}")
    else:
        if args.mention_all:
            content = format_mention_all_for_text() + " " + content
        chunks = attach_mentions_first_chunk_only(
            chunk_text(content, limit=DEFAULT_TEXT_CHUNK_LIMIT, mode="newline"),
            targets, card=False)
        ids = [send_message(token, receive_id, receive_id_type, "text",
                            {"text": c}) for c in chunks]
        print(f"mode=text chunks={len(ids)} message_id={','.join(ids)}")


if __name__ == "__main__":
    main()
