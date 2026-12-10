"""每天跑一次 doctor，只在有 FAIL 时发私聊。

供 cron 调用：

    .venv/bin/python -m feishu_bridge.tools.doctor_daily

只读检查本身不改数据；有 FAIL 时给 FEISHU_DM_CHAT_ID 发一条私聊，
列出 FAIL 项；无 FAIL 静默。始终 exit 0（FAIL 是已通知的信号，
不是脚本本身失败；私聊发不出去也只记日志，不让 cron 报错刷屏）。
"""
import contextlib
import io
import os
import sys

from feishu_bridge.core import doctor


def main(argv=None) -> int:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = doctor.main(argv if argv is not None else [])
    output = buf.getvalue()
    fails = [line for line in output.splitlines()
             if line.startswith("FAIL")]
    summary = next((line for line in output.splitlines()
                    if line.startswith("doctor:")), "")
    print(output, end="")
    if code == 0 or not fails:
        print("[doctor-daily] 无 FAIL，不发通知")
        return 0
    chat_id = os.environ.get("FEISHU_DM_CHAT_ID", "")
    if not chat_id:
        print("[doctor-daily] 缺 FEISHU_DM_CHAT_ID，无法发私聊")
        return 0
    from feishu_bridge.core.gateway import send_text
    text = "每日自检发现 FAIL：\n" + "\n".join(fails)
    if summary:
        text += f"\n{summary}"
    try:
        send_text(chat_id, text)
        print(f"[doctor-daily] 已发私聊（{len(fails)} 项 FAIL）")
    except Exception as exc:  # noqa: BLE001（发不出去只记日志）
        print(f"[doctor-daily] 私聊发送失败：{exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
