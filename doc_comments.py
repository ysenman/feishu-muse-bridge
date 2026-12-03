"""飞书云文档评论工具（docx 全文评论）。

用法：
    .venv/bin/python doc_comments.py list <doc_id> [--page-size N] [--page-token T] [--whole | --block]
    .venv/bin/python doc_comments.py get <doc_id> <comment_id>
    .venv/bin/python doc_comments.py create <doc_id> "评论内容"
    .venv/bin/python doc_comments.py update <doc_id> <comment_id> --solved|--reopen
    .venv/bin/python doc_comments.py delete <doc_id> <comment_id>
    .venv/bin/python doc_comments.py list-replies <doc_id> <comment_id> [--page-size N]
    .venv/bin/python doc_comments.py create-reply <doc_id> <comment_id> "回复内容"
    .venv/bin/python doc_comments.py update-reply <doc_id> <comment_id> <reply_id> "新内容"
    .venv/bin/python doc_comments.py delete-reply <doc_id> <comment_id> <reply_id>

接口（已按飞书开放平台文档与 lark-oapi SDK 1.9.0 核对，
评论接口在 drive v1 下，不在 docx v1 下；file_token 即 docx 的
document_id，file_type=docx）：
    列出评论  GET    /drive/v1/files/:file_token/comments
    获取评论  GET    /drive/v1/files/:file_token/comments/:comment_id
    创建评论  POST   /drive/v1/files/:file_token/comments?file_type=docx
                     body {"reply_list": {"replies": [{"content":
                       {"elements": [{"type": "text_run",
                        "text_run": {"text": "..."}}]}}]}}
                     ——官方文档接口，实测可用。注意元素 type 必须是
                       "text_run"（写成 "text" 会报 99992402）。
                       另一条路 POST /new_comments（body 为扁平
                       reply_elements）实测在本应用上报 99991672，
                       要求 docs:document.comment:create 或
                       :write_only——尽管 check_scopes 显示 create
                       已开通，故本脚本不用 new_comments。
                     ——只支持添加全局（全文）评论，不支持局部评论。
    更新评论  PATCH  /drive/v1/files/:file_token/comments/:comment_id
                     body {"is_solved": true|false}
                     ——更新只能解决/重开评论，没有改评论文本的接口。
    列出回复  GET    /drive/v1/files/:file_token/comments/:comment_id/replies
    创建回复  POST   /drive/v1/files/:file_token/comments/:comment_id/replies
                     body {"content": {"elements": [{"type": "text_run",
                        "text_run": {"text": "..."}}]}}
                     ——注意回复元素的 type 是 "text_run"（不是
                       "text"），实测 hermes-agent 同款写法；
                       SDK 1.9.0 已暴露创建回复接口。但全文评论（is_whole=true）
                       不支持回复，服务端会报错，只有局部评论能被回复。
    更新回复  PUT    /drive/v1/files/:file_token/comments/:comment_id/replies/:reply_id
                     body {"content": {"elements": [...]}}
    删除回复  DELETE /drive/v1/files/:file_token/comments/:comment_id/replies/:reply_id

删除评论：飞书没有提供删除单条文档评论的接口——SDK 1.9.0 的
FileComment 资源只有 batch_query/create/get/list/patch 五个方法，
官方文档的评论接口列表里也没有 DELETE，delete 子命令只会如实
说明这一点并退出；想让一条评论不再显示，用 update --solved
把它标记为已解决。

权限（新版名，check_scopes.py 已证实均已开通）：
    docs:document.comment:read / :create / :update
    读评论正文里 user_id 字段另需 contact 相关字段权限（可选）。

凭证只从 .env 读（FEISHU_APP_ID / FEISHU_APP_SECRET），不打印。
失败时打印飞书返回的 code/msg/log_id 并以非零退出；若报
99991672，把缺的权限名如实记下来，不反复重试。
"""
import argparse
import json
import os
import sys

import requests
from dotenv import load_dotenv

load_dotenv()

BASE = "https://open.feishu.cn/open-apis"
DEFAULT_PAGE_SIZE = 50


def fail(data: dict, what: str) -> None:
    code = data.get("code")
    print(
        f"{what} failed: code={code} msg={data.get('msg')} log_id={data.get('log_id')}",
        file=sys.stderr,
    )
    if code == 99991672:
        violations = (data.get("error") or {}).get("permission_violations") or []
        for v in violations:
            print(f"  缺少权限: {v.get('permission')} ({v.get('type')})", file=sys.stderr)
        if not violations:
            print("  缺少权限：飞书未在返回中指明具体权限名，"
                  "请在飞书开放平台后台核对应用权限。", file=sys.stderr)
    sys.exit(1)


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
        fail(data, "get tenant_access_token")
    return data["tenant_access_token"]


def api(headers: dict, method: str, url: str, params: dict | None = None,
        payload: dict | None = None, what: str = "api call") -> dict:
    resp = requests.request(method, url, headers=headers, params=params,
                            json=payload, timeout=60)
    data = resp.json()
    if data.get("code") != 0:
        fail(data, what)
    return data


def text_element(text: str) -> dict:
    """回复内容里的纯文本元素（create-reply / update-reply 用）。

    注意 type 是 "text_run" 不是 "text"（hermes-agent 同款写法）。
    """
    return {"type": "text_run", "text_run": {"text": text}}


def reply_content_text(elements: list | None) -> str:
    """把 content.elements 拼成可读文本（text_run 取文本，其余标类型）。"""
    parts = []
    for el in elements or []:
        t = el.get("type")
        if t in ("text", "text_run"):
            parts.append((el.get("text_run") or {}).get("text", "")
                         or el.get("text", ""))
        elif t == "docs_link":
            parts.append(f"[文档链接 {(el.get('docs_link') or {}).get('url', '')}]")
        elif t == "person":
            parts.append(f"[@{(el.get('person') or {}).get('user_id', '')}]")
        else:
            parts.append(f"[{t}]")
    return "".join(parts)


def comment_text(comment: dict) -> str:
    """评论正文存在 reply_list.replies[0].content 里（服务端语义：
    创建第一条评论时同时创建该卡片里的第一条 reply，第一条 reply
    就是评论本身）。"""
    replies = ((comment.get("reply_list") or {}).get("replies") or [])
    if not replies:
        return ""
    return reply_content_text((replies[0].get("content") or {}).get("elements"))


def print_comment(comment: dict) -> None:
    whole = comment.get('is_whole')
    whole_s = '全文' if whole is True else ('局部' if whole is False else '未知')
    print(f"comment_id={comment.get('comment_id')}")
    print(f"  is_whole={whole_s}"
          f"  is_solved={comment.get('is_solved')}")
    print(f"  user_id={comment.get('user_id') or ''}"
          f"  create_time={comment.get('create_time') or ''}"
          f"  update_time={comment.get('update_time') or ''}")
    if comment.get("quote"):
        print(f"  quote={comment.get('quote')}")
    print(f"  text={comment_text(comment)}")
    replies = ((comment.get("reply_list") or {}).get("replies") or [])
    if len(replies) > 1:
        print(f"  replies: 另有 {len(replies) - 1} 条回复（用 list-replies 查看）")


def print_reply(reply: dict) -> None:
    print(f"reply_id={reply.get('reply_id')}")
    print(f"  user_id={reply.get('user_id') or ''}"
          f"  create_time={reply.get('create_time') or ''}"
          f"  update_time={reply.get('update_time') or ''}")
    print(f"  text={reply_content_text((reply.get('content') or {}).get('elements'))}")


def main() -> None:
    parser = argparse.ArgumentParser(description="飞书云文档评论工具（docx 全文评论）")
    parser.add_argument("--file-type", default="docx",
                        help="云文档类型，默认 docx（旧版文档用 doc）")
    parser.add_argument("--json", action="store_true", help="输出原始 JSON 而不是摘要")
    sub = parser.add_subparsers(dest="action", required=True)

    p_list = sub.add_parser("list", help="列出文档评论")
    p_list.add_argument("doc_id")
    p_list.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE)
    p_list.add_argument("--page-token", default="")
    scope = p_list.add_mutually_exclusive_group()
    scope.add_argument("--whole", action="store_true", help="只列全文评论")
    scope.add_argument("--block", action="store_true", help="只列局部评论")

    p_get = sub.add_parser("get", help="获取单条评论")
    p_get.add_argument("doc_id")
    p_get.add_argument("comment_id")

    p_create = sub.add_parser("create", help="创建全文评论")
    p_create.add_argument("doc_id")
    p_create.add_argument("text")

    p_update = sub.add_parser("update", help="解决 / 重开评论（只能改 is_solved）")
    p_update.add_argument("doc_id")
    p_update.add_argument("comment_id")
    solved = p_update.add_mutually_exclusive_group(required=True)
    solved.add_argument("--solved", action="store_true", help="标记为已解决")
    solved.add_argument("--reopen", action="store_true", help="重开（取消已解决）")

    p_delete = sub.add_parser("delete", help="删除评论（飞书未提供该接口，仅作说明）")
    p_delete.add_argument("doc_id")
    p_delete.add_argument("comment_id")

    p_lr = sub.add_parser("list-replies", help="列出评论的回复")
    p_lr.add_argument("doc_id")
    p_lr.add_argument("comment_id")
    p_lr.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE)
    p_lr.add_argument("--page-token", default="")

    p_cr = sub.add_parser("create-reply", help="回复评论（仅局部评论可回复，全文评论会报错）")
    p_cr.add_argument("doc_id")
    p_cr.add_argument("comment_id")
    p_cr.add_argument("text")

    p_ur = sub.add_parser("update-reply", help="更新一条回复的文本")
    p_ur.add_argument("doc_id")
    p_ur.add_argument("comment_id")
    p_ur.add_argument("reply_id")
    p_ur.add_argument("text")

    p_dr = sub.add_parser("delete-reply", help="删除一条回复")
    p_dr.add_argument("doc_id")
    p_dr.add_argument("comment_id")
    p_dr.add_argument("reply_id")

    args = parser.parse_args()
    token = get_tenant_access_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json; charset=utf-8",
    }
    params = {"file_type": args.file_type}
    base = f"{BASE}/drive/v1/files/{args.doc_id}/comments"

    if args.action == "list":
        if args.whole:
            params["is_whole"] = "true"
        elif args.block:
            params["is_whole"] = "false"
        params["page_size"] = args.page_size
        if args.page_token:
            params["page_token"] = args.page_token
        data = api(headers, "GET", base, params=params, what="list comments")
        body = data.get("data") or {}
        items = body.get("items") or []
        if args.json:
            print(json.dumps(body, ensure_ascii=False, indent=2))
            return
        print(f"doc_id={args.doc_id}  共 {len(items)} 条评论"
              f"  has_more={body.get('has_more')}"
              f"  page_token={body.get('page_token') or ''}")
        for item in items:
            print("-" * 60)
            print_comment(item)

    elif args.action == "get":
        data = api(headers, "GET", f"{base}/{args.comment_id}",
                   params=params, what="get comment")
        # get 的 data 本身就是评论对象（无 comment 包裹层）。
        comment = data.get("data") or {}
        if args.json:
            print(json.dumps(comment, ensure_ascii=False, indent=2))
            return
        print_comment(comment)

    elif args.action == "create":
        # 创建评论走官方 /comments 接口：reply_list 包裹，元素 type 为 text_run。
        payload = {"reply_list": {"replies": [
            {"content": {"elements": [text_element(args.text)]}}]}}
        data = api(headers, "POST", base, params=params, payload=payload,
                   what="create comment")
        # create 的 data 本身就是评论对象（无 comment 包裹层）。
        comment = data.get("data") or {}
        if args.json:
            print(json.dumps(comment, ensure_ascii=False, indent=2))
            return
        print("created:")
        print_comment(comment)

    elif args.action == "update":
        payload = {"is_solved": True if args.solved else False}
        data = api(headers, "PATCH", f"{base}/{args.comment_id}",
                   params=params, payload=payload, what="update comment")
        # patch 的 data 只是一个字符串；重新 get 一次展示最新状态。
        data = api(headers, "GET", f"{base}/{args.comment_id}",
                   params=params, what="get comment")
        comment = data.get("data") or {}
        if args.json:
            print(json.dumps(comment, ensure_ascii=False, indent=2))
            return
        print("updated:")
        print_comment(comment)

    elif args.action == "delete":
        print("不支持删除单条文档评论：飞书开放平台没有提供删除文档评论"
              "的接口（lark-oapi SDK 1.9.0 的 FileComment 资源只有 "
              "batch_query / create / get / list / patch 五个方法，"
              "官方文档的评论接口列表里也没有 DELETE）。", file=sys.stderr)
        print("替代做法：用 update --solved 把评论标记为已解决；"
              "回复可用 delete-reply 删除。", file=sys.stderr)
        sys.exit(1)

    elif args.action == "list-replies":
        params["page_size"] = args.page_size
        if args.page_token:
            params["page_token"] = args.page_token
        data = api(headers, "GET", f"{base}/{args.comment_id}/replies",
                   params=params, what="list comment replies")
        body = data.get("data") or {}
        items = body.get("items") or []
        if args.json:
            print(json.dumps(body, ensure_ascii=False, indent=2))
            return
        print(f"comment_id={args.comment_id}  共 {len(items)} 条回复"
              f"  has_more={body.get('has_more')}")
        for item in items:
            print("-" * 60)
            print_reply(item)

    elif args.action == "create-reply":
        payload = {"content": {"elements": [text_element(args.text)]}}
        data = api(headers, "POST", f"{base}/{args.comment_id}/replies",
                   params=params, payload=payload, what="create comment reply")
        # create-reply 的 data 本身就是回复对象（无 reply 包裹层）。
        reply = data.get("data") or {}
        if args.json:
            print(json.dumps(reply, ensure_ascii=False, indent=2))
            return
        print("created reply:")
        print_reply(reply)

    elif args.action == "update-reply":
        payload = {"content": {"elements": [text_element(args.text)]}}
        data = api(headers, "PUT",
                   f"{base}/{args.comment_id}/replies/{args.reply_id}",
                   params=params, payload=payload, what="update comment reply")
        # update-reply 的 data 只是一个字符串；重新列出回复展示最新状态。
        data = api(headers, "GET", f"{base}/{args.comment_id}/replies",
                   params=params, what="list comment replies")
        items = (data.get("data") or {}).get("items") or []
        reply = next((r for r in items
                      if str(r.get("reply_id")) == str(args.reply_id)), {})
        if args.json:
            print(json.dumps(reply, ensure_ascii=False, indent=2))
            return
        print("updated reply:")
        print_reply(reply)

    elif args.action == "delete-reply":
        api(headers, "DELETE",
            f"{base}/{args.comment_id}/replies/{args.reply_id}",
            params=params, what="delete comment reply")
        print(f"deleted reply_id={args.reply_id} (comment_id={args.comment_id})")


if __name__ == "__main__":
    main()
