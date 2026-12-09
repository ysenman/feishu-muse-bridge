"""后台维护线程共用逻辑（改进方案 rev3：D1 兜底清理 + B2(b) 日志轮转）。

由 ``queue_api.py`` 的 ``__main__`` 启动一个 60 秒周期的守护线程调用
:meth:`maintenance_loop`；函数本身不依赖 queue_api，单测可直接调。

- :func:`rotate_logs`：``logs/*.log`` 超过 10MB 时轮转为 ``.1``
  （只留一份），与二期 ``fast_path.log`` 的日期轮转合并为同一套
  尺寸逻辑。copytruncate：systemd 握着写句柄时 rename 无效，截断
  才生效；应用自己按次打开写的文件同样适用。
- :func:`sweep_ack_reactions`：删掉已 ``done``/``cancelled`` 行残留
  的 Typing 表情（D1 兜底；``/reply`` 成功路径已在后台线程删过，
  这里补删删除失败和进程崩溃的残留）。认领超时放回 ``new`` 的行与
  ``send_failed`` 行保留 Typing（消息仍在等待处理）。
"""
import os
import shutil
import sqlite3
import time

LOG_MAX_BYTES = 10 * 1024 * 1024  # 10MB


def rotate_logs(log_dir: str, max_bytes: int = LOG_MAX_BYTES) -> list:
    """轮转超大的日志文件，返回被轮转的文件名列表（出错静默跳过）。"""
    try:
        names = os.listdir(log_dir)
    except OSError:
        return []
    rotated = []
    for name in names:
        if not name.endswith(".log"):
            continue
        path = os.path.join(log_dir, name)
        try:
            if os.path.getsize(path) <= max_bytes:
                continue
            with open(path, "rb") as src, open(path + ".1", "wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
            with open(path, "wb"):
                pass  # 截断；写句柄持有方（systemd/应用）继续往同一文件写
        except OSError:
            continue
        rotated.append(name)
    return rotated


def sweep_ack_reactions(db_path: str, get_token=None, remove_fn=None) -> int:
    """删掉终态行残留的 Typing 表情，返回清理的行数。

    ``get_token`` / ``remove_fn`` 仅供单测注入；生产走 feishu_api。
    删除失败的行保留 ``ack_reaction_id``，下个周期再试。
    """
    try:
        conn = sqlite3.connect(db_path, timeout=10)
        try:
            rows = conn.execute(
                "SELECT id, message_id, ack_reaction_id FROM messages "
                "WHERE ack_reaction_id<>'' "
                "AND status IN ('done', 'cancelled')"
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        print(f"[maintenance] sweep ack reactions list failed: {exc}")
        return 0
    if not rows:
        return 0
    if get_token is None or remove_fn is None:
        from feishu_bridge.core.feishu_api import get_tenant_access_token, remove_typing_reaction
        get_token = get_token or get_tenant_access_token
        remove_fn = remove_fn or remove_typing_reaction
    try:
        token = get_token()
    except Exception as exc:  # noqa: BLE001 - 取 token 失败整轮跳过
        print(f"[maintenance] sweep ack reactions token failed: {exc}")
        return 0
    cleaned = 0
    for row_id, message_id, reaction_id in rows:
        try:
            remove_fn(token, message_id, reaction_id)
        except Exception as exc:  # noqa: BLE001 - 删失败留待下轮
            print(f"[maintenance] sweep remove ack reaction failed "
                  f"id={row_id}: {exc}")
            continue
        try:
            conn = sqlite3.connect(db_path, timeout=10)
            try:
                conn.execute(
                    "UPDATE messages SET ack_reaction_id='' "
                    "WHERE id=? AND ack_reaction_id=?",
                    (row_id, reaction_id))
                conn.commit()
            finally:
                conn.close()
        except sqlite3.Error as exc:
            print(f"[maintenance] sweep clear ack reaction failed "
                  f"id={row_id}: {exc}")
            continue
        cleaned += 1
    return cleaned


def maintenance_loop(db_path: str, log_dir: str, stop_event,
                     interval: int = 60) -> None:
    """60 秒周期：D1 兜底清理 + B2(b) 日志轮转。"""
    while not stop_event.is_set():
        sweep_ack_reactions(db_path)
        rotate_logs(log_dir)
        stop_event.wait(interval)


if __name__ == "__main__":
    import sys
    import threading
    db = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "messages.db")
    logs = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "logs")
    print(f"rotated: {rotate_logs(logs)}")
    print(f"swept: {sweep_ack_reactions(db)}")
    _ = threading.Event()
