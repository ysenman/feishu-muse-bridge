"""定期清理视频抽帧产生的旧帧目录。

extract_video.py 每次抽帧用唯一目录（<stem>_frames_<epoch>_<随机串>，
旧版用固定名 <stem>_frames），用完不删，久了会攒起来。本脚本只删
downloads/ 下超过指定天数的帧目录，7 天默认值。

安全规则：
- 只删目录，且目录名须匹配 `<stem>_frames` 或 `<stem>_frames_<epoch>_<随机串>`
  （锚定结尾，避免 "not_frames_dir" 这类名字被误判）。
- 无论 --days 多小，1 小时内改动过的目录永不删除（防删正在抽帧的目录）。
- 只删目录本身，不碰视频/图片等其他文件。
- 网关启动时自动跑一次（见 gateway.py main），也可手动跑：
  python3 -m feishu_bridge.tools.prune_old_frames [--days 7] [--dir downloads] [--dry-run]
"""

import argparse
import os
import re
import shutil
import time

# 任何情况下都不删 1 小时内改动过的目录（正在抽帧的目录一定在这个窗口内）。
MIN_AGE_SECONDS = 3600


# 两种历史格式：<stem>_frames（旧固定名）与 <stem>_frames_<epoch>_<随机串>。
# 锚定结尾，避免 "not_frames_dir" 这类名字被误判。
_FRAME_DIR_RE = re.compile(r"_frames(_\d+_[A-Za-z0-9]+)?$")


def is_frame_dir(name: str) -> bool:
    """两种历史格式：<stem>_frames（旧固定名）与 <stem>_frames_<epoch>_<rand>。"""
    return bool(_FRAME_DIR_RE.search(name))


def prune_old_frames(download_dir: str, days: float = 7) -> tuple[int, int]:
    """删除 download_dir 下超过 days 天的帧目录。

    返回 (删除的目录数, 释放的字节数)。不存在的目录返回 (0, 0)；
    单个目录删失败时记一条、继续处理其余目录，不抛异常。
    """
    if not os.path.isdir(download_dir):
        return 0, 0
    cutoff = time.time() - max(float(days) * 86400, MIN_AGE_SECONDS)
    removed, freed = 0, 0
    for entry in os.scandir(download_dir):
        if not entry.is_dir() or not is_frame_dir(entry.name):
            continue
        try:
            mtime = entry.stat().st_mtime
        except OSError:
            continue
        if mtime > cutoff:
            continue
        size = 0
        for root, _dirs, files in os.walk(entry.path):
            for fname in files:
                try:
                    size += os.path.getsize(os.path.join(root, fname))
                except OSError:
                    pass
        try:
            shutil.rmtree(entry.path)
        except OSError as exc:
            print(f"[prune-frames] failed to remove {entry.path}: {exc}")
            continue
        removed += 1
        freed += size
        print(f"[prune-frames] removed {entry.path} ({size} bytes)")
    return removed, freed


def main() -> None:
    parser = argparse.ArgumentParser(description="清理超过指定天数的视频抽帧目录")
    parser.add_argument("--dir", default=os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "downloads"), help="帧目录所在的目录（默认 downloads）")
    parser.add_argument("--days", type=float, default=7, help="删除超过多少天的目录（默认 7）")
    parser.add_argument("--dry-run", action="store_true", help="只列出将删除的目录，不实际删除")
    args = parser.parse_args()
    if args.dry_run:
        cutoff = time.time() - max(args.days * 86400, MIN_AGE_SECONDS)
        found = 0
        if os.path.isdir(args.dir):
            for entry in os.scandir(args.dir):
                if entry.is_dir() and is_frame_dir(entry.name):
                    try:
                        mtime = entry.stat().st_mtime
                    except OSError:
                        continue
                    if mtime <= cutoff:
                        print(f"[dry-run] would remove {entry.path}")
                        found += 1
        print(f"[dry-run] {found} frame dir(s) older than {args.days} day(s)")
        return
    removed, freed = prune_old_frames(args.dir, days=args.days)
    print(f"[prune-frames] removed {removed} dir(s), freed {freed} bytes")


if __name__ == "__main__":
    main()
