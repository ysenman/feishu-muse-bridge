"""上传文件到飞书并以文件/视频/音频消息发到指定会话。

用法：
    .venv/bin/python -m feishu_bridge.send.send_file <chat_id> <文件路径> [--uuid <幂等键>]

先 multipart POST /open-apis/im/v1/files 上传，再 POST
/open-apis/im/v1/messages 发送：mp4/mov 用 msg_type "media"
（飞书的视频消息类型，不是 "video"），opus 音频用 msg_type "audio"，
其它用 "file"，content 均为 {"file_key": key}。
音视频上传时传 duration（毫秒，ffprobe 读；读不到不阻塞上传）。
文件超过 30MB（MEDIA_MAX_BYTES）时先报错、不上传。
上传/发送失败时降级为只发一条文本提示（📎 文件名 + 失败原因），
不静默丢掉；降级文本发出后退出码为 0 并在输出里写明 fallback。
凭证只从 .env 读，不打印。打印 file_key 和返回的 message_id。
"""
import json
import mimetypes
import os
import sys

import requests
from dotenv import load_dotenv

from feishu_bridge.core.feishu_api import (BASE, MEDIA_MAX_BYTES, FeishuError, MediaTooLargeError,
                        check_media_size, fail_error, format_error,
                        get_media_duration_ms, get_tenant_access_token,
                        send_text_message)
from feishu_bridge.core.feishu_util import parse_target, parse_uuid_opt
from feishu_bridge.core.path_guard import ensure_sendable

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"))

CHAT_ID = sys.argv[1] if len(sys.argv) > 1 else ""
FILE_PATH = sys.argv[2] if len(sys.argv) > 2 else ""
# A2：可选幂等键（同一 uuid 1 小时内只成功一次；不传则不带）。
UUID_OPT = parse_uuid_opt(sys.argv[3:])

VIDEO_EXTS = {".mp4", ".mov"}
AUDIO_EXTS = {".opus"}  # 飞书文件上传的音频 file_type 只认 opus

# 飞书 file_type 仅认 7 种：opus / mp4 / pdf / doc / xls / ppt / stream。
# .mp3 映射到 stream 只能当普通文件发、无法当音频播放（播放需先转 opus）。
FILE_TYPE_MAP = {
    ".doc": "doc", ".docx": "doc",
    ".xls": "xls", ".xlsx": "xls",
    ".ppt": "ppt", ".pptx": "ppt",
    ".ogg": "opus",
}


def file_type_for(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        return "pdf"
    if ext in VIDEO_EXTS:
        return "mp4"
    if ext in AUDIO_EXTS:
        return "opus"
    if ext in FILE_TYPE_MAP:
        return FILE_TYPE_MAP[ext]
    return "stream"


def classify_media(path: str):
    """返回 (file_type, msg_type, needs_duration)：视频/音频需传 duration。"""
    ext = os.path.splitext(path)[1].lower()
    if ext in VIDEO_EXTS:
        return "mp4", "media", True
    if ext in AUDIO_EXTS:
        return "opus", "audio", True
    return file_type_for(path), "file", False


def build_fallback_text(file_name: str, size: int, reason: str) -> str:
    """媒体发送失败时的降级文本（报告第 20 节出站降级：只发文本提示）。"""
    return (f"📎 {file_name}（{size} 字节）媒体消息发送失败：{reason}。"
            "文件未发出，请重试或换一种方式发送。")


def send_fallback(token: str, receive_id: str, receive_id_type: str,
                  file_name: str, size: int, reason: str) -> str:
    """发降级文本提示，返回其 message_id；降级本身失败则抛 FeishuError。"""
    return send_text_message(
        token, receive_id,
        build_fallback_text(file_name, size, reason), receive_id_type)


def main() -> None:
    if not CHAT_ID or not FILE_PATH:
        print("用法: send_file.py <chat_id> <文件路径>", file=sys.stderr)
        sys.exit(1)
    if not os.path.isfile(FILE_PATH):
        print(f"file not found: {FILE_PATH}", file=sys.stderr)
        sys.exit(1)
    # A1：外发路径白名单（拒绝 .env、messages.db 等敏感路径与硬链接）。
    try:
        ensure_sendable(FILE_PATH)
    except (ValueError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
    try:
        size = check_media_size(FILE_PATH)
    except MediaTooLargeError as e:
        print(f"error: {e}（上限 {MEDIA_MAX_BYTES} 字节，30MB）", file=sys.stderr)
        sys.exit(1)

    receive_id_type, receive_id = parse_target(CHAT_ID)
    if not receive_id:
        print(f"error: 无效的目标 id：{CHAT_ID!r}", file=sys.stderr)
        sys.exit(1)

    try:
        token = get_tenant_access_token()
    except FeishuError as e:
        fail_error(e, "get tenant_access_token")

    file_name = os.path.basename(FILE_PATH)
    file_type, msg_type, needs_duration = classify_media(FILE_PATH)
    duration_ms = get_media_duration_ms(FILE_PATH) if needs_duration else None
    if needs_duration:
        print(f"duration={duration_ms}ms" if duration_ms is not None
              else "duration=unknown (ffprobe 读不到，不阻塞上传)")
    mime, _ = mimetypes.guess_type(FILE_PATH)
    try:
        with open(FILE_PATH, "rb") as f:
            upload_data = {"file_name": file_name, "file_type": file_type}
            if duration_ms is not None:
                upload_data["duration"] = str(duration_ms)
            up = requests.post(
                f"{BASE}/im/v1/files",
                headers={"Authorization": f"Bearer {token}"},
                data=upload_data,
                files={"file": (file_name, f, mime or "application/octet-stream")},
                timeout=300,
            )
        up_data = up.json()
    except requests.RequestException as e:
        reason = f"upload request error: {e}"
        print(f"upload failed: {reason}", file=sys.stderr)
        _fallback_or_exit(token, receive_id, receive_id_type,
                          file_name, size, reason)
        return
    except ValueError:
        reason = "upload request error: non-JSON response"
        print(f"upload failed: {reason}", file=sys.stderr)
        _fallback_or_exit(token, receive_id, receive_id_type,
                          file_name, size, reason)
        return
    if up_data.get("code") != 0:
        err = FeishuError(msg=up_data.get("msg") or "",
                          code=up_data.get("code"),
                          log_id=up_data.get("log_id"), raw=up_data)
        print(format_error("upload", err), file=sys.stderr)
        _fallback_or_exit(token, receive_id, receive_id_type,
                          file_name, size,
                          f"code={err.code} msg={err.msg}")
        return
    file_key = up_data["data"]["file_key"]
    print(f"uploaded file_key={file_key}")

    try:
        send_body = {
            "receive_id": receive_id,
            "msg_type": msg_type,
            "content": json.dumps({"file_key": file_key}, ensure_ascii=False),
        }
        if UUID_OPT:
            send_body["uuid"] = UUID_OPT
        send = requests.post(
            f"{BASE}/im/v1/messages?receive_id_type={receive_id_type}",
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json; charset=utf-8"},
            json=send_body,
            timeout=30,
        )
        send_data = send.json()
    except requests.RequestException as e:
        reason = f"send request error: {e}"
        print(f"send failed: {reason}", file=sys.stderr)
        _fallback_or_exit(token, receive_id, receive_id_type,
                          file_name, size, reason)
        return
    except ValueError:
        reason = "send request error: non-JSON response"
        print(f"send failed: {reason}", file=sys.stderr)
        _fallback_or_exit(token, receive_id, receive_id_type,
                          file_name, size, reason)
        return
    if send_data.get("code") != 0:
        err = FeishuError(msg=send_data.get("msg") or "",
                          code=send_data.get("code"),
                          log_id=send_data.get("log_id"), raw=send_data)
        print(format_error("send", err), file=sys.stderr)
        _fallback_or_exit(token, receive_id, receive_id_type,
                          file_name, size,
                          f"code={err.code} msg={err.msg}")
        return
    print(f"sent message_id={send_data['data']['message_id']}")


def _fallback_or_exit(token: str, receive_id: str, receive_id_type: str,
                      file_name: str, size: int, reason: str) -> None:
    """媒体失败降级：发文本提示；发出后退出 0，降级也失败则退出 1。"""
    try:
        fallback_id = send_fallback(token, receive_id, receive_id_type,
                                    file_name, size, reason)
    except FeishuError as e:
        print(f"fallback text also failed: {format_error('send text', e)}",
              file=sys.stderr)
        sys.exit(1)
    print(f"fallback=sent text message_id={fallback_id} "
          f"（媒体未发出，已用文本提示代替）")
    sys.exit(0)


if __name__ == "__main__":
    main()
