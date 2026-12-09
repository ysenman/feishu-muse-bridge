"""给飞书原消息加/删 Typing 表情，作“正在输入 / 收到，正在处理”指示。

按 clawdbot-feishu 的 typing.ts：正在输入指示就是给原消息加一个
emoji_type 为 "Typing" 的表情反应，回复完再删掉；加不上（限流/无权限）
也不阻塞主流程。

用法：
    .venv/bin/python -m feishu_bridge.send.typing_indicator add <message_id>       # 打印 reaction_id=...
    .venv/bin/python -m feishu_bridge.send.typing_indicator remove <message_id> <reaction_id>

接口（已按 lark-oapi SDK 核对）：
    POST   /open-apis/im/v1/messages/:message_id/reactions
           body {"reaction_type": {"emoji_type": "Typing"}}
    DELETE /open-apis/im/v1/messages/:message_id/reactions/:reaction_id

需要权限 im:message.reactions:write_only（飞书后台开通并发布版本后生效）。
凭证只从 .env 读，不打印。失败时打印飞书返回的 code/msg 并以非零退出，
调用方应把失败当作“指示不可用”继续主流程，不要因此报错中断。
"""
import os
import sys

import requests
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"))

BASE = "https://open.feishu.cn/open-apis"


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


def main() -> None:
    if len(sys.argv) < 3 or sys.argv[1] not in ("add", "remove"):
        print("用法: typing_indicator.py add <message_id> | typing_indicator.py remove <message_id> <reaction_id>", file=sys.stderr)
        sys.exit(2)
    action, message_id = sys.argv[1], sys.argv[2]
    token = get_tenant_access_token()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"}

    if action == "add":
        resp = requests.post(
            f"{BASE}/im/v1/messages/{message_id}/reactions",
            headers=headers,
            json={"reaction_type": {"emoji_type": "Typing"}},
            timeout=30,
        )
        data = resp.json()
        if data.get("code") != 0:
            print(f"add Typing reaction failed: code={data.get('code')} msg={data.get('msg')}", file=sys.stderr)
            sys.exit(1)
        reaction_id = data["data"]["reaction_id"]
        print(f"reaction_id={reaction_id}")
    else:
        if len(sys.argv) < 4:
            print("remove 需要 reaction_id", file=sys.stderr)
            sys.exit(2)
        reaction_id = sys.argv[3]
        resp = requests.delete(
            f"{BASE}/im/v1/messages/{message_id}/reactions/{reaction_id}",
            headers=headers,
            timeout=30,
        )
        data = resp.json()
        if data.get("code") != 0:
            print(f"remove Typing reaction failed: code={data.get('code')} msg={data.get('msg')}", file=sys.stderr)
            sys.exit(1)
        print("removed=true")


if __name__ == "__main__":
    main()
