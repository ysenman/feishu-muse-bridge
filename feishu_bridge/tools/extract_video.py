"""抽取视频信息并均匀抽帧。

用法：
    .venv/bin/python -m feishu_bridge.tools.extract_video <视频路径>

ffprobe 读时长/尺寸，ffmpeg 均匀抽最多 8 帧存到
downloads/<文件名>_frames_<epoch>_<短随机串>/frame_N.jpg，打印时长和各帧路径。
帧目录每次用唯一名（不复用、不删旧数据），避免旧帧混进本次结果。
ffprobe 超时 30s、ffmpeg 超时 300s，超时报清晰错误并以非零退出。
"""
import json
import os
import subprocess
import sys
import time
import uuid


def run(cmd, timeout=None):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _fail_timeout(tool: str, timeout: int) -> None:
    print(f"{tool} 超时（{timeout}s）：命令未在限时内完成，"
          f"可能是文件损坏或 header 异常，已中止", file=sys.stderr)
    sys.exit(1)


def main() -> None:
    if len(sys.argv) < 2:
        print("用法: extract_video.py <视频路径>", file=sys.stderr)
        sys.exit(1)
    path = sys.argv[1]
    try:
        probe = run(["ffprobe", "-v", "quiet", "-print_format", "json",
                     "-show_format", "-show_streams", path], timeout=30)
    except subprocess.TimeoutExpired:
        _fail_timeout("ffprobe", 30)
    if probe.returncode != 0:
        print(f"ffprobe failed: {probe.stderr.strip()}", file=sys.stderr)
        sys.exit(1)
    info = json.loads(probe.stdout)
    duration = float(info.get("format", {}).get("duration") or 0)
    video_stream = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    width = video_stream.get("width")
    height = video_stream.get("height")
    print(f"duration={duration:.2f}s size={width}x{height}")

    stem = os.path.splitext(os.path.basename(path))[0]
    # 唯一帧目录：不复用旧目录、不删旧数据，避免旧帧混进本次结果。
    frames_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "downloads", f"{stem}_frames_{int(time.time())}_{uuid.uuid4().hex[:6]}")
    os.makedirs(frames_dir, exist_ok=True)
    n_frames = 8
    fps = n_frames / duration if duration > 0 else 1
    out_pattern = os.path.join(frames_dir, "frame_%d.jpg")
    try:
        ff = run(["ffmpeg", "-y", "-v", "error", "-i", path,
                  "-vf", f"fps={fps:.4f}", "-frames:v", str(n_frames), out_pattern],
                 timeout=300)
    except subprocess.TimeoutExpired:
        _fail_timeout("ffmpeg", 300)
    if ff.returncode != 0:
        print(f"ffmpeg failed: {ff.stderr.strip()}", file=sys.stderr)
        sys.exit(1)
    frames = sorted(
        os.path.join(frames_dir, f)
        for f in os.listdir(frames_dir)
        if f.startswith("frame_") and f.endswith(".jpg")
    )
    for f in frames:
        print(f)
    print(f"frames={len(frames)} dir={frames_dir}")


if __name__ == "__main__":
    main()
