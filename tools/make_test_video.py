"""构建期脚本：生成随程序分发的本地测试视频 assets/testvideo.mp4。

需要 ffmpeg（仅构建时用，运行时不需要）：
  * 最简单：`python -m pip install imageio-ffmpeg`，本脚本会自动使用其自带 ffmpeg；
  * 或者系统 PATH 里有 ffmpeg。

生成内容：1920x1080 @60 fps、8 秒、H.264 (libx264) + yuv420p + faststart 的 testsrc2 测试画面，
约 3~4 MB；用于「真实视频硬解」负载（Media Foundation / GPU Video Decode 循环播放）。
运行：python tools/make_test_video.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "testvideo.mp4"


def find_ffmpeg() -> str:
    try:
        import imageio_ffmpeg  # type: ignore
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    raise SystemExit("未找到 ffmpeg：请 `pip install imageio-ffmpeg` 或安装系统 ffmpeg")


def main() -> int:
    ff = find_ffmpeg()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ff, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=60",
        "-t", "8",
        "-c:v", "libx264", "-preset", "medium", "-crf", "29",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(OUT),
    ]
    subprocess.run(cmd, check=True)
    print(f"生成 {OUT}  ({OUT.stat().st_size / 1024 / 1024:.2f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
