"""飞书知识库（Wiki）操作。

用法：
    .venv/bin/python -m feishu_bridge.tools.wiki spaces
        列知识库空间（机器人只看得到它已被加为成员的空间，
        光有 API 权限不够，未加成员的空间不会出现）。
    .venv/bin/python -m feishu_bridge.tools.wiki nodes [--space-id X] [--parent-node-token Y]
        列空间下节点；不给 --space-id 时，若恰好只有 1 个可见空间
        就用它，多个时先列出空间请指定。
    .venv/bin/python -m feishu_bridge.tools.wiki get <node_token>
        节点详情（含 obj_token / obj_type）。
    .venv/bin/python -m feishu_bridge.tools.wiki search <关键词> [--space-id X]
        搜索节点。调真实接口 POST /wiki/v1/nodes/search；注意该接口
        按飞书开放平台文档只支持 user_access_token，本桥只有
        tenant token 时会失败并如实报错（见下），绝不返回假结果。
        若环境变量 FEISHU_USER_ACCESS_TOKEN 已设置（OAuth 拿到
        的用户 token），则用它调用。
    .venv/bin/python -m feishu_bridge.tools.wiki create --space-id X --title "标题"
        [--parent-node-token Y] [--obj-type docx]
        创建节点（默认 docx；obj_type 可选 docx / sheet /
        bitable / mindnote；file 类型不支持创建）。
    .venv/bin/python -m feishu_bridge.tools.wiki rename <node_token> "新标题"
    .venv/bin/python -m feishu_bridge.tools.wiki move <node_token> --space-id X
        [--parent-node-token Y]

接口核对（lark-oapi SDK + 飞书开放平台文档）：
    spaces  GET  /wiki/v2/spaces
    nodes   GET  /wiki/v2/spaces/:space_id/nodes
    get     GET  /wiki/v2/spaces/get_node?token=
    search  POST /wiki/v1/nodes/search（仅 user_access_token）
    create  POST /wiki/v2/spaces/:space_id/nodes
            {"obj_type","node_type":"origin","title","parent_node_token"}
    rename  POST /wiki/v2/spaces/:space_id/nodes/:node_token/update_title
    move    POST /wiki/v2/spaces/:space_id/nodes/:node_token/move
            {"target_space_id","target_parent_token"}

凭证只从 .env 读（FEISHU_APP_ID / FEISHU_APP_SECRET），不打印。
失败时打印飞书返回的 code/msg/log_id 并以非零退出；99991672
时把缺的权限名（如 permission_violations 里的 scope）一并打印，
不反复重试。
"""
import argparse
import os
import sys

from dotenv import load_dotenv

from feishu_bridge.core.feishu_api import (BASE, FeishuError, api_request as _feishu_api_request,
                        fail_error, get_tenant_access_token)

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"))

OBJ_TYPES = {"docx", "sheet", "bitable", "mindnote"}


def fail(what: str, data: dict) -> None:
    """打印飞书错误并以非零退出；99991672 时把缺的权限名写出来。"""
    fail_error(FeishuError(msg=(data.get("msg") or ""),
                           code=data.get("code"),
                           log_id=data.get("log_id"), raw=data), what)


def api(token: str, method: str, path: str, params: dict | None = None,
        body: dict | None = None, what: str = "request") -> dict:
    """feishu_api.api_request 的薄封装：失败时按统一格式打印并退出（原 CLI 行为）。"""
    try:
        return _feishu_api_request(method, path, token, what,
                                   params=params, body=body)
    except FeishuError as e:
        fail_error(e, what)


def list_spaces(token: str) -> list:
    data = api(token, "GET", "/wiki/v2/spaces",
               params={"page_size": 50}, what="list spaces")
    return data.get("items") or []


def print_space(space: dict) -> None:
    print(f"space_id={space.get('space_id')}")
    print(f"  name={space.get('name')}")
    print(f"  space_type={space.get('space_type')}")
    if space.get("description"):
        print(f"  description={space.get('description')}")


def print_node(node: dict) -> None:
    print(f"node_token={node.get('node_token')}")
    print(f"  title={node.get('title')}")
    print(f"  obj_type={node.get('obj_type')} obj_token={node.get('obj_token')}")
    print(f"  space_id={node.get('space_id')} parent={node.get('parent_node_token') or ''}"
          f" has_child={node.get('has_child')}")
    if node.get("url"):
        print(f"  url={node.get('url')}")


def resolve_space_id(token: str, space_id: str) -> str:
    """nodes 未给 --space-id 时：恰好 1 个可见空间就用它，否则报错请指定。"""
    if space_id:
        return space_id
    spaces = list_spaces(token)
    if not spaces:
        print("error: 没有可见的知识库空间。机器人只看得到它已被加为"
              "成员的空间，请先在飞书把机器人加为目标知识库的成员，"
              "再用 --space-id 指定空间。", file=sys.stderr)
        sys.exit(1)
    if len(spaces) == 1:
        print(f"未指定 --space-id，使用唯一可见空间：{spaces[0].get('name')} "
              f"({spaces[0].get('space_id')})", file=sys.stderr)
        return str(spaces[0].get("space_id"))
    print("error: 有多个可见空间，请用 --space-id 指定：", file=sys.stderr)
    for s in spaces:
        print(f"  {s.get('space_id')}  {s.get('name')}", file=sys.stderr)
    sys.exit(1)


def get_node(token: str, node_token: str) -> dict:
    data = api(token, "GET", "/wiki/v2/spaces/get_node",
               params={"token": node_token}, what="get node")
    return data.get("node") or {}


def cmd_spaces(token: str) -> None:
    spaces = list_spaces(token)
    if not spaces:
        print("没有可见的知识库空间（0 个）。")
        print("注意：光开通 wiki 权限不够，机器人还必须是每个知识库"
              "空间的成员，否则空间不会出现在这里。")
        return
    print(f"共 {len(spaces)} 个可见空间：")
    for s in spaces:
        print_space(s)


def cmd_nodes(token: str, args) -> None:
    space_id = resolve_space_id(token, args.space_id)
    params = {"page_size": 50}
    if args.parent_node_token:
        params["parent_node_token"] = args.parent_node_token
    data = api(token, "GET", f"/wiki/v2/spaces/{space_id}/nodes",
               params=params, what="list nodes")
    nodes = data.get("items") or []
    if not nodes:
        print(f"空间 {space_id} 下没有节点"
              + (f"（父节点 {args.parent_node_token} 下为空）" if args.parent_node_token else "。"))
        return
    print(f"空间 {space_id} 下共 {len(nodes)} 个节点：")
    for n in nodes:
        print_node(n)


def cmd_get(token: str, args) -> None:
    node = get_node(token, args.node_token)
    if not node:
        print("error: 未返回节点信息", file=sys.stderr)
        sys.exit(1)
    print_node(node)
    obj_token = node.get("obj_token")
    obj_type = node.get("obj_type")
    if obj_token:
        print()
        print("读节点内容（本脚本不另写文档读取）：")
        if obj_type == "docx":
            print(f"  GET /docx/v1/documents/{obj_token}/raw_content"
                  "（同款 tenant token 可调；create_doc.py 的建文档"
                  "流程与此同源）")
        else:
            print(f"  obj_type={obj_type}，按该文档类型对应的"
                  f"飞书接口用 obj_token={obj_token} 读取内容。")


def cmd_search(token: str, args) -> None:
    user_token = os.environ.get("FEISHU_USER_ACCESS_TOKEN", "")
    if user_token:
        search_token = user_token
        print("使用 FEISHU_USER_ACCESS_TOKEN 调用搜索接口。", file=sys.stderr)
    else:
        search_token = token
        print("注意：搜索接口按飞书文档只支持 user_access_token，"
              "本桥当前只有 tenant token，先按 tenant token 实调，"
              "若失败即如实报错，不返回假结果。", file=sys.stderr)
    body = {"query": args.keyword}
    if args.space_id:
        body["space_id"] = args.space_id
    try:
        payload = _feishu_api_request(
            "POST", "/wiki/v1/nodes/search", search_token, "search",
            params={"page_size": 20}, body=body, timeout=60)
    except FeishuError as e:
        print(f"search failed: {e.msg} code={e.code} log_id={e.log_id}",
              file=sys.stderr)
        if not user_token:
            print("原因：/wiki/v1/nodes/search 只支持 user_access_token"
                  "（飞书开放平台文档与 lark-oapi SDK 均标注 token_types"
                  " 仅 USER），tenant token 无法调用。需要用户走 OAuth"
                  " 授权拿到 user_access_token 后，设环境变量"
                  " FEISHU_USER_ACCESS_TOKEN 再跑本命令。", file=sys.stderr)
        sys.exit(1)
    items = payload.get("items") or []
    if not items:
        print(f"关键词 {args.keyword!r} 没有搜到节点。")
        return
    print(f"关键词 {args.keyword!r} 搜到 {len(items)} 个节点：")
    for it in items:
        print(f"node_id={it.get('node_id')}")
        print(f"  title={it.get('title')}")
        print(f"  obj_type={it.get('obj_type')} obj_token={it.get('obj_token')}")
        print(f"  space_id={it.get('space_id')}")
        if it.get("url"):
            print(f"  url={it.get('url')}")


def cmd_create(token: str, args) -> None:
    if args.obj_type not in OBJ_TYPES:
        print(f"error: --obj-type 只能是 {sorted(OBJ_TYPES)}；"
              "file 类型飞书不支持创建。", file=sys.stderr)
        sys.exit(1)
    body = {
        "obj_type": args.obj_type,
        "node_type": "origin",
        "title": args.title,
    }
    if args.parent_node_token:
        body["parent_node_token"] = args.parent_node_token
    data = api(token, "POST", f"/wiki/v2/spaces/{args.space_id}/nodes",
               body=body, what="create node")
    node = data.get("node") or {}
    print_node(node)


def cmd_rename(token: str, args) -> None:
    node = get_node(token, args.node_token)
    space_id = node.get("space_id")
    if not space_id:
        print("error: 先查节点拿 space_id 失败，无法重命名", file=sys.stderr)
        sys.exit(1)
    api(token, "POST",
        f"/wiki/v2/spaces/{space_id}/nodes/{args.node_token}/update_title",
        body={"title": args.title}, what="rename node")
    print(f"renamed node_token={args.node_token} space_id={space_id} title={args.title!r}")


def cmd_move(token: str, args) -> None:
    node = get_node(token, args.node_token)
    space_id = node.get("space_id")
    if not space_id:
        print("error: 先查节点拿 space_id 失败，无法移动", file=sys.stderr)
        sys.exit(1)
    body = {"target_space_id": args.space_id}
    if args.parent_node_token:
        body["target_parent_token"] = args.parent_node_token
    api(token, "POST",
        f"/wiki/v2/spaces/{space_id}/nodes/{args.node_token}/move",
        body=body, what="move node")
    print(f"moved node_token={args.node_token} from space {space_id}"
          f" to space {args.space_id}"
          + (f" parent {args.parent_node_token}" if args.parent_node_token else "（顶级）"))


def main() -> None:
    parser = argparse.ArgumentParser(description="飞书知识库（Wiki）操作")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("spaces", help="列知识库空间")
    p = sub.add_parser("nodes", help="列空间下节点")
    p.add_argument("--space-id", default="")
    p.add_argument("--parent-node-token", default="")
    p = sub.add_parser("get", help="节点详情")
    p.add_argument("node_token")
    p = sub.add_parser("search", help="搜索节点（需 user_access_token，见脚本说明）")
    p.add_argument("keyword")
    p.add_argument("--space-id", default="")
    p = sub.add_parser("create", help="创建节点")
    p.add_argument("--space-id", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--parent-node-token", default="")
    p.add_argument("--obj-type", default="docx")
    p = sub.add_parser("rename", help="重命名节点")
    p.add_argument("node_token")
    p.add_argument("title")
    p = sub.add_parser("move", help="移动节点")
    p.add_argument("node_token")
    p.add_argument("--space-id", required=True, help="目标空间 id")
    p.add_argument("--parent-node-token", default="", help="目标父节点 token，不给为顶级")
    args = parser.parse_args()

    try:
        token = get_tenant_access_token()
    except FeishuError as e:
        fail_error(e, "get tenant_access_token")
    if args.cmd == "spaces":
        cmd_spaces(token)
    elif args.cmd == "nodes":
        cmd_nodes(token, args)
    elif args.cmd == "get":
        cmd_get(token, args)
    elif args.cmd == "search":
        cmd_search(token, args)
    elif args.cmd == "create":
        cmd_create(token, args)
    elif args.cmd == "rename":
        cmd_rename(token, args)
    elif args.cmd == "move":
        cmd_move(token, args)


if __name__ == "__main__":
    main()
