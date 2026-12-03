"""抽取视频信息并均匀抽帧。

用法：
    .venv/bin/python extract_video.py <视频路径>

ffprobe 读时长/尺寸，ffmpeg 均匀抽最多 8 帧存到
downloads/<文件名>_frames/frame_N.jpg，打印时长和各帧路径。
"""
import json
import os
import subprocess
import sys


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def main() -> None:
    if len(sys.argv) < 2:
        print("用法: extract_video.py <视频路径>", file=sys.stderr)
        sys.exit(1)
    path = sys.argv[1]
    probe = run(["ffprobe", "-v", "quiet", "-print_format", "json",
                 "-show_format", "-show_streams", path])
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
    frames_dir = os.path.join("downloads", f"{stem}_frames")
    os.makedirs(frames_dir, exist_ok=True)
    n_frames = 8
    fps = n_frames / duration if duration > 0 else 1
    out_pattern = os.path.join(frames_dir, "frame_%d.jpg")
    ff = run(["ffmpeg", "-y", "-v", "error", "-i", path,
              "-vf", f"fps={fps:.4f}", "-frames:v", str(n_frames), out_pattern])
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
