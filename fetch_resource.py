"""从飞书下载消息资源（文件/图片/视频/音频）。

用法：
    .venv/bin/python fetch_resource.py <message_id> <file_key> --type file|image|video|audio [--out 路径]

凭证只从 .env 读（FEISHU_APP_ID / FEISHU_APP_SECRET），不打印。
默认存到 downloads/<file_key>，可用 --out 指定路径。
下载内容超过 30MB（MEDIA_MAX_BYTES）时先报错、不落盘（feishu_api 校验）。
失败时打印统一格式的飞书错误（code/msg/log_id）并以非零退出。
"""
import argparse
import os
import sys

import requests
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from feishu_api import (BASE, MEDIA_MAX_BYTES, FeishuError, check_media_bytes,
                        fail_error, get_tenant_access_token)

load_dotenv()


def main() -> None:
    parser = argparse.ArgumentParser(description="下载飞书消息资源")
    parser.add_argument("message_id")
    parser.add_argument("file_key")
    parser.add_argument("--type", dest="type", default="file",
                        choices=["file", "image", "video", "audio"])
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    try:
        token = get_tenant_access_token()
    except FeishuError as e:
        fail_error(e, "get tenant_access_token")

    url = f"{BASE}/im/v1/messages/{args.message_id}/resources/{args.file_key}"
    try:
        resp = requests.get(
            url,
            params={"type": args.type},
            headers={"Authorization": f"Bearer {token}"},
            timeout=300,
        )
    except requests.RequestException as e:
        print(f"download failed: request error: {e}", file=sys.stderr)
        sys.exit(1)
    # 飞书出错时返回 JSON（含 code/msg），成功时返回二进制
    content_type = resp.headers.get("Content-Type", "")
    if "application/json" in content_type or resp.content[:1] == b"{":
        try:
            data = resp.json()
        except ValueError:
            data = None
        if isinstance(data, dict) and data.get("code") not in (None, 0):
            fail_error(FeishuError(msg=data.get("msg") or "",
                                   code=data.get("code"),
                                   log_id=data.get("log_id"), raw=data),
                       "download")
        if isinstance(data, dict) and "code" in data and data["code"] == 0:
            # 极少数情况资源接口也可能包一层 JSON，视为异常
            print(f"download failed: unexpected json response: {data}", file=sys.stderr)
            sys.exit(1)
    if resp.status_code != 200:
        print(f"download failed: http={resp.status_code} body={resp.content[:500]!r}", file=sys.stderr)
        sys.exit(1)

    # 30MB 上限校验：先看 Content-Length，下载完再按实际字节数校验，超限不落盘。
    try:
        declared = resp.headers.get("Content-Length")
        if declared is not None:
            check_media_bytes(int(declared))
        check_media_bytes(len(resp.content))
    except ValueError as e:
        print(f"download failed: {e}（上限 {MEDIA_MAX_BYTES} 字节，30MB）",
              file=sys.stderr)
        sys.exit(1)

    out = args.out
    if not out:
        os.makedirs("downloads", exist_ok=True)
        out = os.path.join("downloads", args.file_key)
    else:
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "wb") as f:
        f.write(resp.content)
    print(f"saved to {out} ({len(resp.content)} bytes)")


if __name__ == "__main__":
    main()
