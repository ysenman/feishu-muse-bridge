"""撤回一条由本应用发送的飞书消息。

用法：
    .venv/bin/python -m feishu_bridge.send.recall_message <message_id>

调 DELETE /open-apis/im/v1/messages/:message_id（tenant token）。
只能撤回本应用自己发的消息，且要在企业管理员设置的撤回时限内
（默认 24 小时），超期会报 230009。成功打印 recalled <message_id>，
失败打印飞书返回的 code/msg/log_id 并以非零退出（99991672 时
如实列出缺少的权限名，不反复重试）。凭证只从 .env 读，不打印。

供 send_outage_notice.py 调用：先发新的断线恢复通知，成功后再撤回
上一条同类通知，飞书里只保留最新的一条。
"""
import os
import sys

import requests
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"))

BASE = "https://open.feishu.cn/open-apis"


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
            print(
                "  缺少权限：飞书未在返回中指明具体权限名，"
                "请在飞书开放平台后台核对应用权限。",
                file=sys.stderr,
            )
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


def recall(message_id: str) -> None:
    token = get_tenant_access_token()
    resp = requests.delete(
        f"{BASE}/im/v1/messages/{message_id}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
    )
    data = resp.json()
    if data.get("code") != 0:
        fail(data, f"recall {message_id}")
    print(f"recalled {message_id}")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].startswith("om_"):
        print("用法：recall_message.py <message_id>", file=sys.stderr)
        sys.exit(2)
    recall(sys.argv[1])
