#!/usr/bin/env python3
"""Batch-export one clear H264 MP4 from each of one or more MCAP files.

This simplified exporter does not import PyAV or OpenCV. It extracts the raw
video payloads and lets the system FFmpeg remux them to MP4, with an automatic
libx264 transcode fallback when remuxing is not valid.
"""

import argparse
import glob
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from mcap.reader import make_reader


MAX_BLUR_SCORE = 6.0
MAX_BLACK_SECONDS = 5.0
MAX_FREEZE_SECONDS = 10.0
MIN_VIDEO_WIDTH = 640
MIN_VIDEO_HEIGHT = 360


def parse_args():
    parser = argparse.ArgumentParser(
        description="Select and export one clear MP4 from each MCAP file."
    )
    parser.add_argument(
        "inputs",
        nargs="+",
        help="MCAP files, directories, or glob patterns such as /data/*.mcap",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        type=Path,
        help=(
            "Output directory. One input writes directly here; multiple inputs "
            "create one subdirectory per MCAP."
        ),
    )
    parser.add_argument(
        "--recursive",
        action="store_true",
        help="Recursively find .mcap files inside input directories.",
    )
    parser.add_argument(
        "--only-good",
        action="store_true",
        help="Compatibility flag; playable partial MP4 files are retained with warnings.",
    )
    parser.add_argument(
        "--min-decode-ratio",
        type=float,
        default=0.90,
        help="Completeness warning threshold for MP4 packets / MCAP video messages (default: 0.90).",
    )
    parser.add_argument(
        "--strict-quality",
        action="store_true",
        help="Run the slow blur/black/freeze scan and reject failed videos.",
    )
    parser.add_argument("--reuse-output", action="store_true", help="Validate an existing MP4 using its source manifest without extracting it again.")
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser.parse_args()


def setup_logging(verbose):
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(message)s",
    )


def require_tools():
    missing = [name for name in ("ffmpeg", "ffprobe") if not shutil.which(name)]
    if missing:
        raise SystemExit("Missing command(s): %s" % ", ".join(missing))


def collect_mcap_files(raw_inputs, recursive=False):
    files = []
    for raw in raw_inputs:
        matches = glob.glob(raw, recursive=recursive) if any(c in raw for c in "*?[") else [raw]
        for match in matches:
            path = Path(match).expanduser().resolve()
            if path.is_dir():
                iterator = path.rglob("*.mcap") if recursive else path.glob("*.mcap")
                files.extend(item.resolve() for item in iterator if item.is_file())
            elif path.is_file() and path.suffix.lower() == ".mcap":
                files.append(path)
            else:
                logging.warning("Ignored missing or non-MCAP input: %s", path)
    unique = []
    seen = set()
    for path in files:
        if path not in seen:
            unique.append(path)
            seen.add(path)
    return unique


def read_varint(data, position):
    value = 0
    shift = 0
    while position < len(data):
        byte = data[position]
        position += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, position
        shift += 7
        if shift >= 70:
            break
    raise ValueError("invalid protobuf varint")


def protobuf_fields(data):
    position = 0
    while position < len(data):
        tag, position = read_varint(data, position)
        number, wire_type = tag >> 3, tag & 7
        if wire_type == 0:
            value, position = read_varint(data, position)
        elif wire_type == 1:
            value = data[position:position + 8]
            position += 8
        elif wire_type == 2:
            length, position = read_varint(data, position)
            value = data[position:position + length]
            position += length
        elif wire_type == 5:
            value = data[position:position + 4]
            position += 4
        else:
            raise ValueError("unsupported protobuf wire type %d" % wire_type)
        yield number, wire_type, value


def normalize_codec(value):
    text = str(value or "").strip().lower()
    if "h264" in text or "h.264" in text or "avc" in text:
        return "h264"
    if "h265" in text or "h.265" in text or "hevc" in text:
        return "h265"
    return None


def nal_headers(payload):
    headers = []
    if payload.startswith((b"\x00\x00\x00\x01", b"\x00\x00\x01")):
        start = 0
        while start < len(payload) and len(headers) < 20:
            marker4 = payload.find(b"\x00\x00\x00\x01", start)
            marker3 = payload.find(b"\x00\x00\x01", start)
            markers = [m for m in (marker4, marker3) if m >= 0]
            if not markers:
                break
            marker = min(markers)
            size = 4 if payload[marker:marker + 4] == b"\x00\x00\x00\x01" else 3
            header_at = marker + size
            if header_at < len(payload):
                headers.append(payload[header_at])
            start = header_at + 1
    else:
        position = 0
        while position + 4 <= len(payload) and len(headers) < 20:
            length = int.from_bytes(payload[position:position + 4], "big")
            position += 4
            if length <= 0 or position + length > len(payload):
                break
            headers.append(payload[position])
            position += length
    return headers


def detect_codec(payload, hint=None):
    codec = normalize_codec(hint)
    if codec:
        return codec
    headers = nal_headers(payload)
    if any(((header >> 1) & 0x3F) in (32, 33, 34) for header in headers):
        return "h265"
    if any((header & 0x1F) in (7, 8) for header in headers):
        return "h264"
    return None


def parse_compressed_video(data, codec_hint=None):
    payload = None
    declared_format = None
    for number, wire_type, value in protobuf_fields(data):
        if wire_type != 2:
            continue
        if number == 3:
            payload = bytes(value)
        elif number == 4:
            declared_format = value.decode("utf-8", errors="replace")
    if not payload:
        return None, None
    return payload, detect_codec(payload, declared_format or codec_hint)


def to_annexb(payload):
    if payload.startswith((b"\x00\x00\x00\x01", b"\x00\x00\x01")):
        return payload
    output = bytearray()
    position = 0
    while position + 4 <= len(payload):
        length = int.from_bytes(payload[position:position + 4], "big")
        position += 4
        if length <= 0 or position + length > len(payload):
            raise ValueError("invalid length-prefixed NAL payload")
        output.extend(b"\x00\x00\x00\x01")
        output.extend(payload[position:position + length])
        position += length
    if position != len(payload) or not output:
        raise ValueError("could not convert payload to Annex-B")
    return bytes(output)


def message_time(message):
    return int(getattr(message, "publish_time", 0) or getattr(message, "log_time", 0) or 0)


def scan_to_raw_streams(mcap_path):
    streams = {}
    total_messages = 0
    file_size = max(1, mcap_path.stat().st_size)
    last_scan_percent = 4
    with mcap_path.open("rb") as source:
        for schema, channel, message in make_reader(source).iter_messages(log_time_order=False):
            total_messages += 1
            if total_messages % 500 == 0:
                try:
                    fraction = min(1.0, max(0.0, source.tell() / file_size))
                    percent = 5 + int(fraction * 19)
                    if percent > last_scan_percent or total_messages % 10000 == 0:
                        last_scan_percent = percent
                        logging.info(
                            "WEB_PROGRESS %d 正在读取 MCAP（已检查 %d 条消息）",
                            percent,
                            total_messages,
                        )
                except OSError:
                    pass
            schema_name = getattr(schema, "name", "") if schema is not None else ""
            if not schema_name.endswith("CompressedVideo"):
                continue
            channel_id = int(getattr(channel, "id", 0) or 0)
            topic = getattr(channel, "topic", "") or "channel_%d" % channel_id
            hint = normalize_codec(topic)
            try:
                payload, codec = parse_compressed_video(bytes(message.data), hint)
            except Exception as exc:
                logging.debug("Skipped malformed message on %s: %s", topic, exc)
                continue
            if not payload or codec not in ("h264", "h265"):
                continue
            if channel_id not in streams:
                suffix = ".h264" if codec == "h264" else ".h265"
                raw = tempfile.NamedTemporaryFile(prefix="mcap_video_", suffix=suffix, delete=False)
                streams[channel_id] = {
                    "channel_id": channel_id,
                    "topic": topic,
                    "schema": schema_name,
                    "codec": codec,
                    "raw_path": Path(raw.name),
                    "raw_file": raw,
                    "frame_count": 0,
                    "first_time": None,
                    "last_time": None,
                    "skipped_frames": 0,
                }
            stream = streams[channel_id]
            if stream["codec"] != codec:
                stream["skipped_frames"] += 1
                continue
            try:
                stream["raw_file"].write(to_annexb(payload))
            except OSError:
                for opened in streams.values():
                    opened["raw_file"].close()
                    opened["raw_path"].unlink(missing_ok=True)
                raise
            except Exception as exc:
                stream["skipped_frames"] += 1
                logging.debug("Skipped invalid NAL payload on %s: %s", topic, exc)
                continue
            timestamp = message_time(message)
            stream["first_time"] = timestamp if stream["first_time"] is None else min(stream["first_time"], timestamp)
            stream["last_time"] = timestamp if stream["last_time"] is None else max(stream["last_time"], timestamp)
            stream["frame_count"] += 1
    for stream in streams.values():
        stream["raw_file"].close()
        del stream["raw_file"]
    return total_messages, list(streams.values())


def stream_fps(stream):
    count = stream["frame_count"]
    first = stream["first_time"]
    last = stream["last_time"]
    if count > 1 and first is not None and last is not None and last > first:
        fps = (count - 1) / ((last - first) / 1_000_000_000.0)
        fps = min(240.0, max(1.0, fps))
        for standard in (15.0, 20.0, 24.0, 25.0, 30.0, 50.0, 60.0, 120.0):
            if abs(fps - standard) < 0.5:
                return standard
        return round(fps, 3)
    return 30.0


def stream_priority(stream):
    """Prefer a normal primary/left camera over stereo diagnostic streams."""
    topic = stream["topic"].lower()
    score = 0
    if "camera0" in topic or "/left/" in topic or topic.endswith("/left"):
        score += 100
    if "video" in topic or "compressed" in topic:
        score += 20
    if "side_by_side" in topic:
        score -= 20
    if "stereo" in topic:
        score -= 30
    if "gray_rg" in topic or "/right/" in topic or topic.endswith("/right"):
        score -= 100
    score += min(stream["frame_count"], 10000) / 10000.0
    return score


def stream_video_filter(stream):
    topic = stream["topic"].lower()
    if "side_by_side" in topic:
        return "crop=floor(iw/2/2)*2:floor(ih/2)*2:0:0"
    return None


def validate_mp4(path, expected_frames, min_ratio):
    result = {
        "ok": False,
        "frames": 0,
        "width": None,
        "height": None,
        "duration": 0.0,
        "expected_frames": int(expected_frames or 0),
        "frame_ratio": 0.0,
        "playable": False,
        "complete": False,
        "error": None,
    }
    if not path.exists() or path.stat().st_size == 0:
        result["error"] = "output file is missing or empty"
        return result
    probe = subprocess.run(
        [
            shutil.which("ffprobe") or "ffprobe", "-v", "error",
            "-select_streams", "v:0", "-show_entries",
            "stream=width,height,nb_frames:format=duration",
            "-of", "json", str(path),
        ],
        capture_output=True,
        text=True,
    )
    if probe.returncode != 0:
        result["error"] = probe.stderr.strip() or "ffprobe failed"
        return result
    try:
        probe_data = json.loads(probe.stdout)
        info = probe_data["streams"][0]
        frame_text = info.get("nb_frames") or "0"
        if not str(frame_text).isdigit() or int(frame_text) == 0:
            counted = subprocess.run([
                shutil.which("ffprobe") or "ffprobe", "-v", "error", "-count_packets",
                "-select_streams", "v:0", "-show_entries", "stream=nb_read_packets",
                "-of", "json", str(path),
            ], capture_output=True, text=True)
            if counted.returncode != 0:
                raise ValueError(counted.stderr.strip() or "packet count failed")
            frame_text = json.loads(counted.stdout)["streams"][0].get("nb_read_packets", "0")
        result["frames"] = int(frame_text) if str(frame_text).isdigit() else 0
        result["width"] = int(info.get("width") or 0) or None
        result["height"] = int(info.get("height") or 0) or None
        result["duration"] = float((probe_data.get("format") or {}).get("duration") or 0.0)
        result["playable"] = bool(result["frames"] and result["width"] and result["height"])
    except Exception as exc:
        result["error"] = "invalid ffprobe output: %s" % exc
        return result
    # Decode the complete output once. This is slower than sampling five seconds,
    # but guarantees that later corruption is not accepted as a complete video.
    decode_backend = os.environ.get("MCAP_DECODE_BACKEND", "software")
    hardware_options = (
        ["-hwaccel", "d3d11va", "-hwaccel_output_format", "d3d11"]
        if decode_backend == "d3d11va" else []
    )
    decode_command = [
            shutil.which("ffmpeg") or "ffmpeg",
            "-v",
            "error",
            "-xerror",
            *hardware_options,
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-f",
            "null",
            "-",
        ]
    decoded = run_ffmpeg_with_progress(
        decode_command,
        result["duration"],
        start_percent=90,
        end_percent=95,
        phase_message="正在完整解码验证 MP4",
        completion_message="正在核对帧数与分辨率",
    )
    if hardware_options and (decoded.returncode != 0 or decoded.stderr.strip()):
        logging.warning("Hardware validation failed; retrying full software decode")
        software_command = [arg for arg in decode_command if arg not in hardware_options]
        decoded = run_ffmpeg_with_progress(
            software_command, result["duration"], start_percent=90, end_percent=95,
            phase_message="正在用软件完整解码复核 MP4",
        )
        decode_backend = "software-fallback"
    result["decode_backend"] = decode_backend
    if decoded.returncode != 0 or decoded.stderr.strip():
        result["error"] = decoded.stderr.strip() or "ffmpeg decode failed"
        return result
    ratio = result["frames"] / float(expected_frames) if expected_frames else 0.0
    result["frame_ratio"] = ratio
    result["complete"] = bool(expected_frames and result["frames"] >= expected_frames)
    if ratio < min_ratio:
        result["error"] = "frame ratio %.6f is below %.6f" % (ratio, min_ratio)
        return result
    result["ok"] = True
    return result


def analyze_visual_quality(path, validation):
    """Reject low-resolution, heavily blurred, black, or frozen outputs."""
    result = {
        "ok": False,
        "blur_score": None,
        "max_black_seconds": 0.0,
        "max_freeze_seconds": 0.0,
        "error": None,
    }
    width = int(validation.get("width") or 0)
    height = int(validation.get("height") or 0)
    duration = float(validation.get("duration") or 0.0)
    if width < MIN_VIDEO_WIDTH or height < MIN_VIDEO_HEIGHT:
        result["error"] = "resolution %dx%d is below %dx%d" % (
            width, height, MIN_VIDEO_WIDTH, MIN_VIDEO_HEIGHT
        )
        return result
    filters = (
        "fps=1,"
        "blurdetect=block_width=32:block_height=32:block_pct=80,"
        "blackdetect=d=2:pic_th=0.98:pix_th=0.10,"
        "freezedetect=n=0.001:d=5"
    )
    checked = subprocess.run(
        [
            shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-nostats",
            "-i", str(path), "-vf", filters, "-an", "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
    )
    log_text = checked.stderr
    blur_matches = re.findall(r"blur mean:\s*([0-9.]+)", log_text)
    black_matches = re.findall(r"black_duration:([0-9.]+)", log_text)
    freeze_matches = re.findall(r"freeze_duration:\s*([0-9.]+)", log_text)
    result["blur_score"] = float(blur_matches[-1]) if blur_matches else None
    result["max_black_seconds"] = max((float(value) for value in black_matches), default=0.0)
    result["max_freeze_seconds"] = max((float(value) for value in freeze_matches), default=0.0)
    if checked.returncode != 0:
        result["error"] = "visual quality analysis failed"
    elif result["blur_score"] is None:
        result["error"] = "blur score was not produced"
    elif result["blur_score"] > MAX_BLUR_SCORE:
        result["error"] = "blur score %.3f exceeds %.3f" % (
            result["blur_score"], MAX_BLUR_SCORE
        )
    elif result["max_black_seconds"] > max(MAX_BLACK_SECONDS, duration * 0.25):
        result["error"] = "black interval is too long: %.3fs" % result["max_black_seconds"]
    elif result["max_freeze_seconds"] > max(MAX_FREEZE_SECONDS, duration * 0.50):
        result["error"] = "frozen interval is too long: %.3fs" % result["max_freeze_seconds"]
    else:
        result["ok"] = True
    return result


def stream_duration_seconds(stream):
    first = stream.get("first_time")
    last = stream.get("last_time")
    if first is not None and last is not None and last > first:
        return (last - first) / 1_000_000_000.0
    return stream.get("frame_count", 0) / max(stream_fps(stream), 1.0)


def run_ffmpeg_with_progress(
    command,
    duration,
    start_percent=30,
    end_percent=90,
    phase_message="正在转换视频",
    completion_message="正在验证 MP4",
):
    """Run FFmpeg while emitting stable progress markers for the web queue."""
    enriched = command[:-1] + ["-progress", "pipe:1", "-nostats", command[-1]]
    process = subprocess.Popen(
        enriched,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    messages = []
    last_percent = start_percent - 1
    last_update = time.monotonic()
    logging.info("WEB_PROGRESS %d %s", start_percent, phase_message)
    assert process.stdout is not None
    progress_keys = {
        "frame", "fps", "stream_0_0_q", "bitrate", "total_size",
        "out_time_us", "out_time_ms", "out_time", "dup_frames",
        "drop_frames", "speed", "progress",
    }
    for raw_line in process.stdout:
        line = raw_line.strip()
        if not line:
            continue
        key, separator, value = line.partition("=")
        if separator and key in ("out_time_us", "out_time_ms"):
            try:
                seconds = int(value) / 1_000_000.0
                fraction = min(1.0, max(0.0, seconds / max(duration, 0.001)))
                percent = start_percent + int(fraction * (end_percent - start_percent))
                if percent >= last_percent + 2 or time.monotonic() - last_update >= 15:
                    last_percent = max(last_percent, percent)
                    last_update = time.monotonic()
                    logging.info("WEB_PROGRESS %d %s（%.0f / %.0f 秒）", percent, phase_message, seconds, duration)
            except ValueError:
                pass
        elif not (separator and key in progress_keys):
            messages.append(line)
    return_code = process.wait()
    if return_code == 0:
        logging.info("WEB_PROGRESS %d %s", end_percent, completion_message)
    return subprocess.CompletedProcess(
        command, return_code, stdout="", stderr="\n".join(messages)
    )


def export_stream(stream, output_path, min_ratio, strict_quality=False):
    codec = stream["codec"]
    raw_format = "h264" if codec == "h264" else "hevc"
    fps = stream_fps(stream)
    fps_text = "%.9f" % fps
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    video_filter = stream_video_filter(stream)
    common_input = [
        # Let FFmpeg skip damaged packets and finalize a playable prefix. The
        # full decode validation below still records corruption/incompleteness.
        ffmpeg, "-y", "-loglevel", "error", "-fflags", "+genpts+discardcorrupt",
        "-r", fps_text, "-f", raw_format, "-i", str(stream["raw_path"]), "-an",
    ]
    attempts = []
    if codec == "h264" and not video_filter:
        # Preserve an already browser-compatible H264 stream without re-encoding.
        attempts.append(("ffmpeg-direct-remux", common_input + [
            "-c:v", "copy", "-movflags", "+faststart", str(output_path),
        ]))
    transcode = common_input[:]
    filters = []
    if video_filter:
        filters.append(video_filter)
    filters.extend([
        "fps=%s" % fps_text,
        "scale=in_range=auto:out_range=tv",
        "format=yuv420p",
    ])
    transcode += ["-vf", ",".join(filters)]
    key_interval = max(12, int(round(fps * 2)))
    threads = max(1, min(6, os.cpu_count() or 2))
    transcode += [
        "-c:v", "libx264", "-preset", "superfast", "-crf", "21",
        "-profile:v", "high", "-level:v", "4.1", "-pix_fmt", "yuv420p",
        "-color_range", "tv", "-colorspace", "bt709",
        "-r", fps_text, "-fps_mode", "cfr",
        "-g", str(key_interval), "-keyint_min", str(key_interval),
        "-sc_threshold", "0", "-threads", str(threads),
        "-video_track_timescale", "90000",
        "-avoid_negative_ts", "make_zero", "-movflags", "+faststart",
        str(output_path),
    ]
    attempts.append((
        "ffmpeg-web-crop-transcode" if video_filter else "ffmpeg-web-transcode",
        transcode,
    ))
    # Compatibility fallback for older Linux FFmpeg builds. It intentionally
    # uses only long-established options and filters.
    compatibility = common_input[:]
    compatibility_filters = []
    if video_filter:
        compatibility_filters.append(video_filter)
    compatibility_filters.extend(["fps=%s" % fps_text, "format=yuv420p"])
    compatibility += ["-vf", ",".join(compatibility_filters)]
    compatibility += [
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22",
        "-pix_fmt", "yuv420p", "-r", fps_text, "-fps_mode", "cfr",
        "-g", str(key_interval), "-threads", str(threads),
        "-movflags", "+faststart", str(output_path),
    ]
    attempts.append((
        "ffmpeg-linux-compat-crop" if video_filter else "ffmpeg-linux-compat",
        compatibility,
    ))
    if not video_filter:
        attempts.append((
            "ffmpeg-emergency-remux",
            common_input + [
                "-c:v", "copy", "-movflags", "+faststart", str(output_path),
            ],
        ))
    errors = []
    for method, command in attempts:
        output_path.unlink(missing_ok=True)
        completed = run_ffmpeg_with_progress(
            command, stream_duration_seconds(stream), start_percent=30, end_percent=90
        )
        if completed.returncode != 0:
            errors.append("%s: %s" % (method, completed.stderr.strip()))
            continue
        validation = validate_mp4(output_path, stream["frame_count"], min_ratio)
        if validation["ok"]:
            if not strict_quality:
                quality = {
                    "ok": True,
                    "checked": False,
                    "blur_score": None,
                    "max_black_seconds": None,
                    "max_freeze_seconds": None,
                    "error": None,
                    "note": "fast mode: visual rejection disabled",
                }
                return method, validation, quality, errors
            quality = analyze_visual_quality(output_path, validation)
            if quality["ok"]:
                return method, validation, quality, errors
            errors.append("%s visual quality: %s" % (method, quality["error"]))
            continue
        errors.append("%s validation: %s" % (method, validation["error"]))
        if validation.get("playable"):
            quality = {
                "ok": False,
                "checked": False,
                "blur_score": None,
                "max_black_seconds": None,
                "max_freeze_seconds": None,
                "error": validation["error"],
                "note": "partial video kept for preview; see playback_issues",
            }
            return method, validation, quality, errors
    output_path.unlink(missing_ok=True)
    return (
        None,
        {"ok": False, "frames": 0, "error": "; ".join(errors)},
        {"ok": False, "error": "; ".join(errors)},
        errors,
    )


def output_directory(mcap_path, output_root, multiple, used_names):
    if not multiple:
        return output_root
    name = mcap_path.stem
    candidate = name
    suffix = 2
    while candidate in used_names:
        candidate = "%s_%d" % (name, suffix)
        suffix += 1
    used_names.add(candidate)
    return output_root / candidate


def convert_one(mcap_path, output_dir, only_good, min_ratio, strict_quality=False, reuse_output=False):
    logging.info("\nMCAP: %s", mcap_path)
    logging.info("WEB_PROGRESS 5 正在扫描 MCAP 视频流")
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "source_streams.json"
    source_stat = mcap_path.stat()
    fingerprint = {"path": str(mcap_path.resolve()), "size": source_stat.st_size,
                   "mtime_ns": source_stat.st_mtime_ns}
    if reuse_output:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest["source"] != fingerprint or len(manifest["streams"]) != 1:
            raise ValueError("Existing output does not match the source manifest")
        total_messages, streams = manifest["total_messages"], manifest["streams"]
        if strict_quality:
            raise ValueError("Reuse requires a separate strict visual-quality run")
        logging.info("WEB_PROGRESS 85 复用已有 MP4，继续完整解码校验")
    else:
        total_messages, streams = scan_to_raw_streams(mcap_path)
        manifest_path.write_text(json.dumps({
            "source": fingerprint, "total_messages": total_messages,
            "streams": [{k: v for k, v in item.items() if k not in ("raw_path", "raw_file")}
                        for item in streams],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        logging.info("WEB_PROGRESS 25 已提取视频流，准备转换")
    streams.sort(key=lambda item: (-stream_priority(item), item["channel_id"]))
    kept = []
    discarded = []
    try:
        # Remove outputs created by the previous multi-stream version so this
        # MCAP directory contains only one managed MP4.
        for old_output in output_dir.glob("camera[0-9]*.mp4"):
            old_output.unlink(missing_ok=True)
        output_path = output_dir / (mcap_path.stem + ".mp4")
        if not reuse_output:
            output_path.unlink(missing_ok=True)

        selected_index = None
        for index, stream in enumerate(streams):
            logging.info(
                "Checking candidate %d/%d: %s (%s, %d frames)",
                index + 1, len(streams), stream["topic"],
                stream["codec"].upper(), stream["frame_count"],
            )
            if reuse_output:
                validation = validate_mp4(output_path, stream["frame_count"], min_ratio)
                if not validation["ok"]:
                    raise RuntimeError(f"Existing MP4 failed validation: {validation['error']}")
                method, recovery_errors = "ffmpeg-resumed-validated", []
                quality = {"ok": True, "checked": False, "error": None,
                           "note": "Complete decode checked; visual rejection disabled"}
            else:
                method, validation, quality, recovery_errors = export_stream(
                    stream, output_path, min_ratio, strict_quality=strict_quality
                )
            item = {
                "name": "video",
                "topic_name": stream["topic"],
                "channel_id": stream["channel_id"],
                "schema": stream["schema"],
                "codec": stream["codec"],
                "selection_priority": round(stream_priority(stream), 6),
                "crop_applied": bool(stream_video_filter(stream)),
                "source_frame_count": stream["frame_count"],
                "skipped_frame_count": stream["skipped_frames"],
                "fps": round(stream_fps(stream), 6),
                "width": validation.get("width"),
                "height": validation.get("height"),
                "validated_frame_count": validation.get("frames", 0),
                "expected_frame_count": validation.get("expected_frames", stream["frame_count"]),
                "frame_completeness_pct": round(
                    float(validation.get("frame_ratio") or 0.0) * 100, 3
                ),
                "complete": bool(validation.get("complete")),
                "playable": bool(validation.get("playable")),
                "visual_quality": quality,
                "export_method": method,
                "mp4": str(output_path) if method else None,
                "errors": recovery_errors,
                "playback_issues": [
                    issue for issue in (
                        (
                            "%d source messages could not be extracted"
                            % stream["skipped_frames"]
                            if stream["skipped_frames"] else None
                        ),
                        (
                            "MP4 is incomplete: %d/%d frames (%.2f%%)"
                            % (
                                validation.get("frames", 0),
                                validation.get("expected_frames", stream["frame_count"]),
                                float(validation.get("frame_ratio") or 0.0) * 100,
                            )
                            if not validation.get("complete") else None
                        ),
                        validation.get("error") if not validation.get("ok") else None,
                    )
                    if issue
                ],
            }
            if method:
                kept.append(item)
                selected_index = index
                logging.info(
                    "WEB_PROGRESS 96 %s",
                    "MP4 已通过完整性验证"
                    if validation.get("complete")
                    else "已生成可预览的不完整 MP4，正在整理问题提示",
                )
                blur_text = (
                    "%.3f" % quality["blur_score"]
                    if quality.get("blur_score") is not None else "not checked"
                )
                logging.info(
                    "  SELECTED: %s, %d frames, %dx%d, blur %s",
                    method, validation["frames"], validation["width"],
                    validation["height"], blur_text,
                )
                break
            else:
                output_path.unlink(missing_ok=True)
                item["mp4"] = None
                item["discard_reason"] = quality.get("error") or validation.get("error") or "export failed"
                discarded.append(item)
                logging.warning("  REJECTED: %s", item["discard_reason"])

        if selected_index is not None:
            for stream in streams[selected_index + 1:]:
                discarded.append({
                    "name": None,
                    "topic_name": stream["topic"],
                    "channel_id": stream["channel_id"],
                    "codec": stream["codec"],
                    "source_frame_count": stream["frame_count"],
                    "selection_priority": round(stream_priority(stream), 6),
                    "mp4": None,
                    "discard_reason": "lower priority; one-MCAP-one-MP4 policy",
                })
        report_streams = kept
        report = {
            "mcap": str(mcap_path),
            "output_dir": str(output_dir),
            "total_messages": total_messages,
            "detected_stream_count": len(streams),
            "kept_stream_count": len(kept),
            "kept_mp4s": [item["mp4"] for item in kept],
            "selection_policy": "one MCAP -> one clear MP4",
            "validation_mode": "strict-quality" if strict_quality else "fast-playable",
            "streams": report_streams,
            "discarded_streams": discarded,
        }
        (output_dir / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        if not kept:
            raise RuntimeError("no video stream could be converted to a playable MP4")
        return report
    finally:
        for stream in streams:
            if stream.get("raw_path"):
                Path(stream["raw_path"]).unlink(missing_ok=True)


def main():
    args = parse_args()
    setup_logging(args.verbose)
    if not 0.0 <= args.min_decode_ratio <= 1.0:
        raise SystemExit("--min-decode-ratio must be between 0 and 1")
    require_tools()
    mcap_files = collect_mcap_files(args.inputs, args.recursive)
    if not mcap_files:
        raise SystemExit("No MCAP files found")
    multiple = len(mcap_files) > 1
    if args.output_dir:
        output_root = args.output_dir.expanduser().resolve()
    elif multiple:
        output_root = (Path.cwd() / "mcap_export_batch").resolve()
    else:
        output_root = (Path.cwd() / "mcap_export" / mcap_files[0].stem).resolve()
    output_root.mkdir(parents=True, exist_ok=True)

    reports = []
    failures = []
    used_names = set()
    for mcap_path in mcap_files:
        destination = output_directory(mcap_path, output_root, multiple, used_names)
        try:
            reports.append(
                convert_one(
                    mcap_path,
                    destination,
                    only_good=args.only_good,
                    min_ratio=args.min_decode_ratio,
                    strict_quality=args.strict_quality,
                    reuse_output=args.reuse_output,
                )
            )
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            logging.exception("Failed: %s", mcap_path) if args.verbose else logging.error(
                "Failed: %s: %s", mcap_path, exc
            )
            failures.append({"mcap": str(mcap_path), "error": "%s: %s" % (type(exc).__name__, exc)})

    if multiple:
        batch_report = {
            "input_count": len(mcap_files),
            "successful_count": len(reports),
            "failed_count": len(failures),
            "reports": [str(Path(report["output_dir"]) / "report.json") for report in reports],
            "failures": failures,
        }
        (output_root / "batch_report.json").write_text(
            json.dumps(batch_report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        logging.info("\nBatch report: %s", output_root / "batch_report.json")
    logging.info("Finished: %d succeeded, %d failed", len(reports), len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
