"""视频画面有效性检查：判断 mcap 里的视频流"有没有画面"。

背景：帧率、帧数、分辨率全 PASS，不代表画面有内容。实测遇到过镜头被手/桌面
贴住、画面几乎一片平坦，但所有结构指标都正常的情况。

做法：从 mcap 取每条视频流开头 N 秒的 H.264 裸流 → ffmpeg 解码缩成 160x90 灰度
→ 统计三个量：
  texture  相邻像素差均值（纹理强度，贴镜头/纯色会非常低）
  motion   相邻帧差均值（画面是否在动）
  luma     平均亮度（全黑/全白直接判死）

用法：
    python video_sanity.py <file.mcap>
    python video_sanity.py <file.mcap> --seconds 20 --topic /common/camera/video0
"""
from __future__ import annotations

import argparse
import os
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

from mcap.reader import make_reader

W, H = 160, 90

# 纹理阈值：160x90 灰度、每 15 帧采样下实测校准
#   遮挡/贴镜头画面 4.3 | dex 正常画面 12.3 | ego 双目正常画面 16.8
# 只用于筛查，命中低纹理一律给 CHECK 让人工看一眼，不直接判死（白墙等真实场景也可能很低）
TEXTURE_FLAT = 3.0      # 低于此值基本完全平坦 → FAIL
TEXTURE_BLUR = 7.0      # 低于此值疑似遮挡/贴镜头 → CHECK
TEXTURE_WARN = 10.0     # 纹理偏少 → CHECK
MOTION_STATIC = 0.3     # 帧间差异低于此值视为完全静止 → CHECK


def find_ffmpeg(explicit: str | None) -> str:
    if explicit and Path(explicit).exists():
        return explicit
    env = os.environ.get("FFMPEG")
    if env and Path(env).exists():
        return env
    candidates = [
        r"C:\Users\EDY\AppData\Local\Programs\ffmpeg\ffmpeg-9.0.1-essentials_build\bin\ffmpeg.exe",
    ]
    for item in candidates:
        if Path(item).exists():
            return item
    return "ffmpeg"


def video_topics(path: Path) -> list[str]:
    topics: list[str] = []
    with path.open("rb") as f:
        summary = make_reader(f).get_summary()
        if not summary:
            return topics
        for channel in summary.channels.values():
            schema = summary.schemas.get(channel.schema_id)
            name = schema.name if schema else ""
            if name.endswith("CompressedVideo") or "video" in channel.topic.lower():
                topics.append(channel.topic)
    return sorted(topics)


def extract_head(path: Path, topic: str, seconds: float, out: Path, start_s: float = 0.0) -> float:
    """把某条视频流第 start_s 秒起、持续 seconds 秒的帧拼成 .h264，返回实际覆盖秒数。"""
    base_ns: int | None = None
    first_ns: int | None = None
    last_ns: int | None = None
    written = 0
    with path.open("rb") as f, out.open("wb") as sink:
        # log_time_order 默认是 True，会让 mcap 库做全文件合并排序——
        # 7.3GB 文件上实测要 6 分钟以上。这里只要某一段，必须关掉。
        for schema, channel, message in make_reader(f).iter_messages(log_time_order=False):
            if base_ns is None:
                base_ns = message.log_time
            rel = (message.log_time - base_ns) / 1e9
            if rel < start_s:
                continue
            if channel.topic != topic:
                continue
            if first_ns is None:
                first_ns = message.log_time
            elif (message.log_time - first_ns) / 1e9 > seconds:
                break
            sink.write(message.data)
            last_ns = message.log_time
            written += 1
    if first_ns is None or last_ns is None or written == 0:
        return 0.0
    return (last_ns - first_ns) / 1e9


def frame_stats(ffmpeg: str, source: Path, step: int) -> dict[str, float | int]:
    """解码抽帧，返回纹理/运动/亮度统计。"""
    proc = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-nostats", "-i", str(source),
            "-vf", f"select='not(mod(n\\,{step}))',scale={W}:{H},format=gray",
            "-fps_mode", "passthrough",
            "-f", "rawvideo", "-",
        ],
        capture_output=True,
    )
    blob = proc.stdout
    size = W * H
    count = len(blob) // size
    if count < 2:
        return {"samples": 0}

    import numpy as np

    frames = np.frombuffer(blob[: count * size], dtype=np.uint8).reshape(count, H, W).astype(np.int16)
    texture = np.abs(np.diff(frames, axis=2)).mean(axis=(1, 2)) + np.abs(np.diff(frames, axis=1)).mean(axis=(1, 2))
    motion = np.abs(np.diff(frames, axis=0)).mean(axis=(1, 2))
    luma = frames.mean(axis=(1, 2))
    return {
        "samples": int(count),
        "texture_mean": float(texture.mean()),
        "texture_p10": float(np.percentile(texture, 10)),
        "motion_mean": float(motion.mean()) if motion.size else 0.0,
        "motion_max": float(motion.max()) if motion.size else 0.0,
        "luma_mean": float(luma.mean()),
        "luma_sd": float(luma.std()),
    }


def verdict(stats: dict[str, float | int]) -> tuple[str, str]:
    if not stats.get("samples"):
        return "N/A", "解码不出画面（流损坏或编码不支持）"
    luma = float(stats["luma_mean"])
    texture = float(stats["texture_mean"])
    texture_p10 = float(stats["texture_p10"])
    motion = float(stats["motion_mean"])
    if luma < 10:
        return "FAIL", f"画面接近全黑（平均亮度 {luma:.1f}）"
    if luma > 248:
        return "FAIL", f"画面接近全白（平均亮度 {luma:.1f}）"
    if texture_p10 < TEXTURE_FLAT:
        return "FAIL", (
            f"画面几乎完全平坦（纹理 {texture:.2f}，最差帧 {texture_p10:.2f}）"
            "——镜头被挡住或输出纯色"
        )
    if texture < TEXTURE_BLUR:
        return "CHECK", (
            f"纹理很低（{texture:.2f}），疑似镜头被遮挡/贴太近，务必抽帧目视确认"
        )
    if texture < TEXTURE_WARN:
        return "CHECK", f"纹理偏少（{texture:.2f}），建议抽帧目视确认是否有效场景"
    if motion < MOTION_STATIC:
        return "CHECK", f"纹理正常（{texture:.2f}）但画面完全静止（帧间差异 {motion:.2f}）"
    return "PASS", f"画面有正常内容（纹理 {texture:.2f}，运动 {motion:.2f}，亮度 {luma:.1f}）"


def sanity_check(
    path: Path,
    seconds: float,
    only_topic: str | None,
    ffmpeg: str,
    step: int,
    start_s: float = 0.0,
) -> int:
    topics = video_topics(path)
    if only_topic:
        topics = [t for t in topics if t == only_topic] or [only_topic]
    if not topics:
        print("没有找到视频 topic（schema 里没有 CompressedVideo）")
        return 1
    print(f"文件：{path.name}（{path.stat().st_size / 1024 ** 2:.1f} MB）")
    where = f"第 {start_s:.0f} 秒起" if start_s else "开头"
    print(f"采样：每条流{where} {seconds:.0f} 秒，每 {step} 帧取 1 帧，缩放到 {W}x{H} 灰度\n")
    worst = "PASS"
    order = {"PASS": 0, "CHECK": 1, "N/A": 2, "FAIL": 3}
    for topic in topics:
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / "head.h264"
            span = extract_head(path, topic, seconds, raw, start_s)
            if raw.stat().st_size == 0:
                print(f"[N/A ] {topic}\n        该时间段内没有帧\n")
                worst = "N/A" if order["N/A"] > order[worst] else worst
                continue
            stats = frame_stats(ffmpeg, raw, step)
            result, reason = verdict(stats)
            if order[result] > order[worst]:
                worst = result
            print(f"[{result:<4}] {topic}")
            print(f"        样本 {stats.get('samples', 0)} 帧 / 覆盖 {span:.1f}s / 裸流 {raw.stat().st_size / 1024 ** 2:.1f} MB")
            if stats.get("samples"):
                print(
                    f"        纹理 均值={stats['texture_mean']:.2f} 最差帧={stats['texture_p10']:.2f} | "
                    f"运动 均值={stats['motion_mean']:.2f} 最大={stats['motion_max']:.2f} | "
                    f"亮度 {stats['luma_mean']:.1f}"
                )
            print(f"        判定：{reason}\n")
    print("=" * 66)
    print(f"画面有效性总判定：{worst}")
    if worst != "PASS":
        print("提示：结构指标 PASS 不等于画面可用，这一项要单独看。")
    return 0 if worst in {"PASS", "CHECK"} else 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="检查 mcap 视频流的画面是否有效")
    parser.add_argument("path", type=Path)
    parser.add_argument("--seconds", type=float, default=15.0, help="每条流采样开头多少秒")
    parser.add_argument("--topic", default=None, help="只查某一条视频 topic")
    parser.add_argument("--step", type=int, default=15, help="每 N 帧取 1 帧")
    parser.add_argument("--start", type=float, default=0.0, help="从第几秒开始取（查长录制的中间段）")
    parser.add_argument("--ffmpeg", default=None, help="ffmpeg 路径")
    args = parser.parse_args(argv)
    if not args.path.exists():
        print(f"文件不存在：{args.path}")
        return 1
    return sanity_check(
        args.path, args.seconds, args.topic, find_ffmpeg(args.ffmpeg), max(1, args.step), args.start
    )


if __name__ == "__main__":
    raise SystemExit(main())
