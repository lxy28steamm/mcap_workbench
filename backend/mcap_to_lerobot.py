#!/usr/bin/env python3
"""Convert camera/IMU MCAP recordings to LeRobot V3.0 datasets.

Video topics are discovered from their MCAP schema instead of being hard coded.
One or more cameras (including stereo camera 0/1 recordings) are synchronized
and written as independent LeRobot video features.
"""

import argparse
from bisect import bisect_left
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

try:
    from mcap.reader import make_reader
    from google.protobuf.internal.decoder import _DecodeVarint32
    from google.protobuf.internal.wire_format import (
        WIRETYPE_LENGTH_DELIMITED,
        WIRETYPE_VARINT,
        WIRETYPE_FIXED32,
        WIRETYPE_FIXED64,
    )
except ImportError as e:
    raise SystemExit(f"Missing dependency: {e}. Install: pip install mcap mcap-protobuf-support pyarrow numpy") from e


# ---------------------------------------------------------------------------
# Protobuf helpers
# ---------------------------------------------------------------------------

def _decode_varint(data, pos):
    return _DecodeVarint32(data, pos)


def parse_compressed_video(data):
    """Parse foxglove.CompressedVideo protobuf."""
    pos = 0
    result = {}
    while pos < len(data):
        tag, new_pos = _decode_varint(data, pos)
        fn, wt = tag >> 3, tag & 0x7
        if wt == WIRETYPE_LENGTH_DELIMITED:
            length, new_pos = _decode_varint(data, new_pos)
            field_data = data[new_pos:new_pos + length]
            pos = new_pos + length
            if fn == 2:
                result['frame_id'] = field_data.decode('utf-8')
            elif fn == 3:
                result['video_data'] = bytes(field_data)
            elif fn == 4:
                result['format'] = field_data.decode('utf-8')
            elif fn == 1:
                ts_pos = 0
                seconds = nanos = 0
                while ts_pos < len(field_data):
                    t_tag, t_np = _decode_varint(field_data, ts_pos)
                    t_fn, t_wt = t_tag >> 3, t_tag & 0x7
                    if t_wt == WIRETYPE_VARINT:
                        t_val, ts_pos = _decode_varint(field_data, t_np)
                        if t_fn == 1:
                            seconds = t_val
                        elif t_fn == 2:
                            nanos = t_val
                    else:
                        break
                result['timestamp_s'] = seconds + nanos * 1e-9
        elif wt == WIRETYPE_VARINT:
            _, pos = _decode_varint(data, new_pos)
        elif wt == WIRETYPE_FIXED64:
            pos = new_pos + 8
        elif wt == WIRETYPE_FIXED32:
            pos = new_pos + 4
        else:
            break
    return result


def normalize_codec(value):
    text = str(value or '').strip().lower()
    if '264' in text or 'avc' in text:
        return 'h264'
    if '265' in text or 'hevc' in text:
        return 'h265'
    return None


def to_annexb(payload):
    """Return H264/H265 data in the format accepted by FFmpeg raw demuxers."""
    if payload.startswith((b'\x00\x00\x00\x01', b'\x00\x00\x01')):
        return payload
    output = bytearray()
    position = 0
    while position + 4 <= len(payload):
        length = int.from_bytes(payload[position:position + 4], 'big')
        position += 4
        if length <= 0 or position + length > len(payload):
            return payload
        output.extend(b'\x00\x00\x00\x01')
        output.extend(payload[position:position + length])
        position += length
    return bytes(output) if output and position == len(payload) else payload


def camera_sort_key(topic):
    match = re.search(r'(?:camera|cam|image|video)[/_-]?(\d+)', topic.lower())
    return (int(match.group(1)) if match else 9999, topic)


def camera_feature_names(topics):
    """Create stable, LeRobot-safe feature names for all discovered cameras."""
    result = {}
    used = set()
    for index, topic in enumerate(sorted(topics, key=camera_sort_key)):
        lower = topic.lower()
        if re.search(r'(?:left|camera[/_-]?0|cam[/_-]?0)(?:/|_|-|$)', lower):
            base = 'left'
        elif re.search(r'(?:right|camera[/_-]?1|cam[/_-]?1)(?:/|_|-|$)', lower):
            base = 'right'
        else:
            base = f'camera_{index}'
        name = base
        suffix = 2
        while name in used:
            name = f'{base}_{suffix}'
            suffix += 1
        used.add(name)
        result[topic] = f'observation.images.{name}'
    return result


def estimate_fps(frames, fallback=30.0):
    if len(frames) < 2:
        return fallback
    duration = frames[-1][0] - frames[0][0]
    return (len(frames) - 1) / duration if duration > 0 else fallback


def parse_quaternion(data):
    """Parse visio_schema.v1.ros.geometry_msgs.Quaternion."""
    pos = 0
    result = {'x': 0.0, 'y': 0.0, 'z': 0.0, 'w': 1.0, 'timestamp_s': 0.0}
    while pos < len(data):
        tag, new_pos = _decode_varint(data, pos)
        fn, wt = tag >> 3, tag & 0x7
        if wt == WIRETYPE_FIXED64:
            result[{1: 'x', 2: 'y', 3: 'z', 4: 'w'}.get(fn, fn)] = struct.unpack_from('<d', data, new_pos)[0]
            pos = new_pos + 8
        elif wt == WIRETYPE_LENGTH_DELIMITED:
            length, new_pos = _decode_varint(data, new_pos)
            if fn == 5:
                ts_pos = 0
                seconds = nanos = 0
                while ts_pos < length:
                    t_tag, t_np = _decode_varint(data, new_pos + ts_pos)
                    t_fn, t_wt = t_tag >> 3, t_tag & 0x7
                    if t_wt == WIRETYPE_VARINT:
                        t_val, ts_pos2 = _decode_varint(data, t_np)
                        ts_pos = ts_pos2 - new_pos
                        if t_fn == 1:
                            seconds = t_val
                        elif t_fn == 2:
                            nanos = t_val
                    else:
                        break
                result['timestamp_s'] = seconds + nanos * 1e-9
            pos = new_pos + length
        elif wt == WIRETYPE_VARINT:
            _, pos = _decode_varint(data, new_pos)
        elif wt == WIRETYPE_FIXED32:
            pos = new_pos + 4
        else:
            break
    return result


def parse_imu_measurement(data):
    """Parse angular velocity and linear acceleration from IMUMeasurement."""
    pos = 0
    result = {
        'angular_velocity': [0.0, 0.0, 0.0],
        'linear_acceleration': [0.0, 0.0, 0.0],
    }
    while pos < len(data):
        tag, new_pos = _decode_varint(data, pos)
        fn, wt = tag >> 3, tag & 0x7
        if wt == WIRETYPE_LENGTH_DELIMITED:
            length, value_pos = _decode_varint(data, new_pos)
            field_data = data[value_pos:value_pos + length]
            pos = value_pos + length
            if fn in (3, 4):
                values = [0.0, 0.0, 0.0]
                vector_pos = 0
                while vector_pos < len(field_data):
                    v_tag, v_value_pos = _decode_varint(field_data, vector_pos)
                    v_fn, v_wt = v_tag >> 3, v_tag & 0x7
                    if v_wt == WIRETYPE_FIXED64 and v_fn in (1, 2, 3):
                        values[v_fn - 1] = struct.unpack_from(
                            '<d', field_data, v_value_pos
                        )[0]
                        vector_pos = v_value_pos + 8
                    else:
                        break
                key = 'angular_velocity' if fn == 3 else 'linear_acceleration'
                result[key] = values
        elif wt == WIRETYPE_VARINT:
            _, pos = _decode_varint(data, new_pos)
        elif wt == WIRETYPE_FIXED64:
            pos = new_pos + 8
        elif wt == WIRETYPE_FIXED32:
            pos = new_pos + 4
        else:
            break
    return result


import struct


def parse_camera_calib(data):
    """Parse foxglove.CameraCalibration."""
    pos = 0
    result = {}
    while pos < len(data):
        tag, new_pos = _decode_varint(data, pos)
        fn, wt = tag >> 3, tag & 0x7
        if wt == WIRETYPE_LENGTH_DELIMITED:
            length, new_pos = _decode_varint(data, new_pos)
            field_data = data[new_pos:new_pos + length]
            pos = new_pos + length
            if fn == 9:
                result['frame_id'] = field_data.decode('utf-8')
            elif fn == 4:
                result['distortion_model'] = field_data.decode('utf-8')
            elif fn in (5, 6, 7, 8):
                n = len(field_data) // 8
                result[{5: 'D', 6: 'K', 7: 'R', 8: 'P'}[fn]] = struct.unpack(f'<{n}d', field_data)
        elif wt == WIRETYPE_VARINT:
            val, pos = _decode_varint(data, new_pos)
            if fn == 2:
                result['width'] = val
            elif fn == 3:
                result['height'] = val
        elif wt == WIRETYPE_FIXED64:
            pos = new_pos + 8
        elif wt == WIRETYPE_FIXED32:
            pos = new_pos + 4
        else:
            break
    return result


# ---------------------------------------------------------------------------
# MCAP reading
# ---------------------------------------------------------------------------

def web_progress(percent, message):
    print(f"LEROBOT_PROGRESS {percent} {message}", flush=True)


class DiskPayload:
    """Keep compressed frames on disk rather than retaining gigabytes in RAM."""
    def __init__(self, file, data):
        self.file = file
        self.offset = file.tell()
        self.length = file.write(data)

    def read(self):
        self.file.seek(self.offset)
        data = self.file.read(self.length)
        if len(data) != self.length:
            raise OSError("Compressed frame spool was truncated")
        return data


def read_mcap(mcap_path):
    """Read all relevant data from an MCAP file.

    Returns:
        dict with keys:
            video_streams: topic -> frames/codec/fps/frame_id
            state_samples: timestamped quaternion or 6-axis IMU state
            intrinsics: dict[frame_id] -> {K, width, height, distortion_model}
    """
    video_streams = {}
    state_samples = []
    intrinsics = {}
    state_names = [
        'head.rotation.x',
        'head.rotation.y',
        'head.rotation.z',
        'head.rotation.w',
    ]
    default_state = [0.0, 0.0, 0.0, 1.0]

    with open(mcap_path, 'rb') as f:
        reader = make_reader(f)
        summary = reader.get_summary()
        expected = summary.statistics.message_count if summary and summary.statistics else 0
        for count, (schema, channel, message) in enumerate(
            reader.iter_messages(log_time_order=False), start=1
        ):
            if expected and count % 10000 == 0:
                web_progress(5 + min(12, int(count / expected * 12)),
                             f"正在一次扫描提取相机、标定和 IMU（{count:,}/{expected:,}）")
            schema_name = getattr(schema, 'name', '') if schema else ''
            if (schema_name.endswith('CameraCalibration')
                    or channel.topic.endswith(('/intrinsics', '/info'))):
                try:
                    calib = parse_camera_calib(message.data)
                except (ValueError, IndexError, struct.error):
                    calib = None
                if calib:
                    intrinsics[calib.get('frame_id') or channel.topic] = calib
            if schema_name.endswith('CompressedVideo'):
                try:
                    parsed = parse_compressed_video(message.data)
                except (ValueError, IndexError, UnicodeDecodeError):
                    continue
                if 'video_data' in parsed:
                    ts = parsed.get('timestamp_s') or (
                        getattr(message, 'publish_time', 0) or message.log_time
                    ) / 1e9
                    frame_id = parsed.get('frame_id', channel.topic.split('/')[-1])
                    stream = video_streams.setdefault(
                        channel.topic, {'frames': [], 'format': None, 'frame_id': frame_id})
                    if '_payload_file' not in stream:
                        stream['_payload_file'] = tempfile.TemporaryFile()
                    stream['frames'].append((
                        ts, DiskPayload(stream['_payload_file'], to_annexb(parsed['video_data'])), frame_id))
                    stream['format'] = (normalize_codec(parsed.get('format'))
                        or stream['format'] or normalize_codec(channel.topic) or 'h265')
            if channel.topic in ('/robot0/sensor/imu', '/common/imu'):
                imu = parse_imu_measurement(message.data)
                state_samples.append((message.log_time / 1e9,
                    *imu['angular_velocity'], *imu['linear_acceleration']))
                state_names = ['imu.angular_velocity.x', 'imu.angular_velocity.y',
                    'imu.angular_velocity.z', 'imu.linear_acceleration.x',
                    'imu.linear_acceleration.y', 'imu.linear_acceleration.z']
                default_state = [0.0] * 6
            elif channel.topic == '/ego/imu/0/quat':
                q = parse_quaternion(message.data)
                ts = q.get('timestamp_s') or message.log_time / 1e9
                state_samples.append((ts, q['x'], q['y'], q['z'], q['w']))
        frame_total = sum(len(item['frames']) for item in video_streams.values())
        web_progress(18, f"一次扫描完成：{frame_total:,} 帧、{len(state_samples):,} 条状态数据")

    # Sort by timestamp
    video_streams = {
        topic: stream
        for topic, stream in video_streams.items()
        if stream['frames']
    }
    for stream in video_streams.values():
        stream['frames'].sort(key=lambda x: x[0])
        stream['fps'] = estimate_fps(stream['frames'])

    # UVC stereo devices commonly publish one double-width image. Present its
    # two halves as logical cameras and crop them during FFmpeg transcoding.
    expanded_streams = {}
    for topic, stream in video_streams.items():
        normalized_topic = topic.lower().replace('-', '_')
        if 'side_by_side' in normalized_topic or 'sidebyside' in normalized_topic:
            for side, crop in (('left', 'left_half'), ('right', 'right_half')):
                virtual = dict(stream)
                virtual['crop'] = crop
                virtual['source_topic'] = topic
                virtual['frame_id'] = f"{stream.get('frame_id') or 'stereo'}_{side}"
                expanded_streams[f'{topic}/{side}'] = virtual
        else:
            expanded_streams[topic] = stream
    video_streams = expanded_streams
    state_samples.sort(key=lambda x: x[0])

    return {
        'video_streams': video_streams,
        'state_samples': state_samples,
        'state_names': state_names,
        'default_state': default_state,
        'intrinsics': intrinsics,
    }


# ---------------------------------------------------------------------------
# Temporal alignment
# ---------------------------------------------------------------------------

def find_nearest_state(target_ts, state_samples, default_state):
    """Find the state sample closest in time to target_ts."""
    if not state_samples:
        return list(default_state)
    insertion = bisect_left(state_samples, (target_ts,))
    candidates = [i for i in (insertion - 1, insertion) if 0 <= i < len(state_samples)]
    idx = min(candidates, key=lambda i: abs(state_samples[i][0] - target_ts))
    return list(state_samples[idx][1:])


def nearest_frame_indices(target_timestamps, frames, tolerance_s):
    """Match timestamps monotonically, rejecting unsynchronized camera frames.

    Indices are allowed to repeat when the requested output rate is higher than
    the source rate.  FFmpeg's CFR conversion duplicates those frames as well,
    so rejecting repeated indices here would incorrectly discard valid video.
    """
    timestamps = np.asarray([frame[0] for frame in frames])
    result = []
    previous = -1
    for target in target_timestamps:
        insertion = int(np.searchsorted(timestamps, target))
        candidates = [
            index for index in (insertion - 1, insertion)
            if previous <= index < len(frames)
        ]
        if not candidates:
            return None
        index = min(candidates, key=lambda item: abs(timestamps[item] - target))
        if tolerance_s is not None and abs(timestamps[index] - target) > tolerance_s:
            return None
        result.append(index)
        previous = index
    return result


def group_video_by_episode(video_frames, min_gap_s=1.0):
    """Split video frames into episodes based on timestamp gaps."""
    if not video_frames:
        return []

    episodes = []
    current = [video_frames[0]]
    for i in range(1, len(video_frames)):
        if video_frames[i][0] - video_frames[i - 1][0] > min_gap_s:
            episodes.append(current)
            current = [video_frames[i]]
        else:
            current.append(video_frames[i])
    episodes.append(current)
    return episodes


# ---------------------------------------------------------------------------
# Video encoding
# ---------------------------------------------------------------------------

def encoding_options(backend):
    if backend == 'qsv':
        return (['-hwaccel', 'd3d11va'],
                ['-c:v', 'h264_qsv', '-preset', 'veryfast', '-global_quality', '23', '-look_ahead', '0'],
                'nv12')
    return ([], ['-c:v', 'libx264', '-preset', 'superfast',
                 '-threads', str(max(1, min(6, os.cpu_count() or 2))), '-crf', '23'], 'yuv420p')


def encode_video(*args, **kwargs):
    backend = os.environ.get('MCAP_VIDEO_ENCODER', 'software')
    web_progress(kwargs.get('progress_start', 20),
                 '正在使用 Intel QSV 编码' if backend == 'qsv' else '正在使用软件编码')
    try:
        result = _encode_video_once(*args, encoder_backend=backend, **kwargs)
    except (OSError, RuntimeError) as exc:
        if backend != 'qsv':
            raise
        result = {'ok': False, 'error': str(exc)}
    if backend == 'qsv' and not result['ok']:
        print(f"QSV unavailable, falling back to software: {result.get('error')}", flush=True)
        web_progress(kwargs.get('progress_start', 20), '硬件编码不可用，正在回退软件编码')
        result = _encode_video_once(*args, encoder_backend='software', **kwargs)
        result['encoder_backend'] = 'software-fallback'
    else:
        result['encoder_backend'] = backend
    return result


def _encode_video_once(
    all_frames,
    output_path,
    source_fps,
    target_fps,
    video_format='h265',
    selected_indices=None,
    progress_start=20,
    progress_end=85,
    progress_label="episode",
    crop=None,
    encoder_backend="software",
):
    """Encode raw H265 NAL units into an MP4 file using ffmpeg.

    Writes ALL frames to a temp HEVC file (required for inter-frame deps),
    then transcodes to H264 MP4 at the target fps.
    """
    if not all_frames:
        return {'ok': False, 'error': 'no source frames'}

    normalized_format = normalize_codec(video_format) or 'h265'
    is_h264 = normalized_format == 'h264'
    input_format = 'h264' if is_h264 else 'hevc'
    suffix = '.h264' if is_h264 else '.h265'
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp_path = tmp.name
        for h265_data in all_frames:
            tmp.write(h265_data.read() if isinstance(h265_data, DiskPayload) else h265_data)

    try:
        expected_frames = (
            len(selected_indices)
            if selected_indices is not None
            else max(1, round(len(all_frames) / source_fps * target_fps))
        )
        expected_duration = expected_frames / max(target_fps, 0.001)
        ffmpeg = os.environ.get('MCAP_FFMPEG') or shutil.which('ffmpeg')
        ffprobe = os.environ.get('MCAP_FFPROBE') or shutil.which('ffprobe')
        if ffmpeg and not os.path.isfile(ffmpeg):
            ffmpeg = None
        if ffprobe and not os.path.isfile(ffprobe):
            ffprobe = None
        if not ffmpeg or not ffprobe:
            return {
                'ok': False,
                'error': (
                    '未找到 FFmpeg/FFprobe；请安装并加入系统 PATH，'
                    '或设置 MCAP_FFMPEG 与 MCAP_FFPROBE'
                ),
            }
        filters = []
        if crop == 'left_half':
            filters.append('crop=floor(iw/2):ih:0:0')
        elif crop == 'right_half':
            filters.append('crop=floor(iw/2):ih:floor(iw/2):0')
        filters.append(f'fps={target_fps}')
        input_options, codec_options, pixel_format = encoding_options(encoder_backend)
        cmd = [
            ffmpeg, '-y', '-loglevel', 'error', '-xerror',
            *input_options,
            '-f', input_format,
            '-r', str(source_fps),
            '-i', tmp_path,
            '-vf', ','.join(filters),
            *codec_options,
            '-pix_fmt', pixel_format,
            '-r', str(target_fps),
            '-fps_mode', 'cfr',
            '-frames:v', str(expected_frames),
            '-max_muxing_queue_size', '4096',
            '-movflags', '+faststart',
            '-progress', 'pipe:1',
            '-nostats',
            str(output_path),
        ]
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        assert process.stdout is not None
        messages = []
        last_percent = progress_start - 1
        deadline = time.monotonic() + max(1800, expected_duration * 2)
        last_update = time.monotonic()
        for raw_line in process.stdout:
            if time.monotonic() > deadline:
                process.kill()
                raise TimeoutError(f'{progress_label} FFmpeg 超过允许处理时间')
            line = raw_line.strip()
            key, separator, value = line.partition('=')
            if separator and key in ('out_time_us', 'out_time_ms'):
                try:
                    seconds = int(value) / 1_000_000.0
                    fraction = min(
                        1.0, max(0.0, seconds / max(expected_duration, 0.001))
                    )
                    percent = progress_start + int(
                        fraction * (progress_end - progress_start)
                    )
                    if percent >= last_percent + 2 or time.monotonic() - last_update >= 15:
                        last_percent = max(last_percent, percent)
                        last_update = time.monotonic()
                        web_progress(
                            percent,
                            f'正在转码 {progress_label} '
                            f'（{seconds:.1f}/{expected_duration:.1f}s）',
                        )
                except ValueError:
                    pass
            elif not (
                separator
                and key
                in {
                    'frame', 'fps', 'stream_0_0_q', 'bitrate', 'total_size',
                    'out_time_us', 'out_time_ms', 'out_time', 'dup_frames',
                    'drop_frames', 'speed', 'progress',
                }
            ):
                messages.append(line)
        return_code = process.wait()
        if return_code != 0 or not os.path.exists(output_path):
            error = '\n'.join(messages)[-500:] or f'ffmpeg exit {return_code}'
            return {'ok': False, 'error': error}
        probe = subprocess.run(
            [
                ffprobe, '-v', 'error', '-count_packets',
                '-select_streams', 'v:0',
                '-show_entries',
                'stream=width,height,nb_read_packets:format=duration',
                '-of', 'json', str(output_path),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if probe.returncode != 0:
            return {'ok': False, 'error': probe.stderr.strip() or 'ffprobe failed'}
        probe_data = json.loads(probe.stdout)
        stream_info = probe_data['streams'][0]
        actual_frames = int(stream_info.get('nb_read_packets') or 0)
        completeness = actual_frames / expected_frames if expected_frames else 0.0
        if actual_frames > expected_frames or completeness < 0.99:
            return {
                'ok': False,
                'error': (
                    f'frame completeness mismatch: '
                    f'{actual_frames}/{expected_frames} '
                    f'({completeness * 100:.2f}%)'
                ),
            }
        return {
            'ok': True,
            'frames': actual_frames,
            'expected_frames': expected_frames,
            'completeness': completeness,
            'width': int(stream_info.get('width') or 0),
            'height': int(stream_info.get('height') or 0),
            'duration': float(
                (probe_data.get('format') or {}).get('duration') or 0
            ),
        }
    finally:
        Path(tmp_path).unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Parquet writing
# ---------------------------------------------------------------------------

def write_episode_parquet(episode_data, output_path):
    """Write a single episode's tabular data to parquet."""
    table = pa.table(episode_data)
    pq.write_table(table, output_path)


# ---------------------------------------------------------------------------
# LeRobot dataset builder
# ---------------------------------------------------------------------------

def build_lerobot_dataset(mcap_path, output_dir, episode_fps=12.0):
    """Convert an MCAP file, including synchronized stereo, to LeRobot V3.0."""
    mcap_path = os.path.abspath(mcap_path)
    output_dir = os.path.abspath(output_dir)
    basename = os.path.splitext(os.path.basename(mcap_path))[0]

    if not 1.0 <= float(episode_fps) <= 60.0:
        raise ValueError('FPS 必须在 1 到 60 之间')
    if not os.path.isfile(mcap_path):
        raise FileNotFoundError(f'MCAP 文件不存在：{mcap_path}')

    web_progress(5, "正在读取 MCAP 相机与姿态数据")
    print(f"Reading MCAP: {mcap_path}", flush=True)
    data = read_mcap(mcap_path)
    streams = data['video_streams']
    if not streams:
        raise RuntimeError('未找到 foxglove.CompressedVideo 相机流')
    ordered_topics = sorted(streams, key=camera_sort_key)
    feature_names = camera_feature_names(ordered_topics)
    primary_topic = ordered_topics[0]
    primary_frames = streams[primary_topic]['frames']
    for topic in ordered_topics:
        stream = streams[topic]
        print(
            f"  Camera {feature_names[topic]}: {topic}, "
            f"{len(stream['frames'])} frames, {stream['format']}, "
            f"fps ~{stream['fps']:.2f}",
            flush=True,
        )
    print(f"  State samples: {len(data['state_samples'])}")
    print(f"  Camera intrinsics: {list(data['intrinsics'].keys())}")

    episodes = group_video_by_episode(primary_frames, min_gap_s=1.0)
    print(f"  Episodes detected: {len(episodes)}")
    web_progress(
        18,
        f"读取完成，检测到 {len(ordered_topics)} 路相机、{len(episodes)} 个 episode",
    )

    os.makedirs(os.path.join(output_dir, 'meta'), exist_ok=True)
    os.makedirs(os.path.join(output_dir, 'data', 'chunk-000'), exist_ok=True)

    state_dim = len(data['state_names'])
    total_frames = 0
    episode_entries = []
    episode_stats_list = []
    video_shapes = {}
    camera_metadata = {}
    written_episode_index = 0

    for source_ep_idx, ep_frames in enumerate(episodes):
        print(f"  Processing episode {source_ep_idx}: {len(ep_frames)} frames")
        web_progress(
            20 + int(source_ep_idx / max(1, len(episodes)) * 65),
            f"正在生成 episode {source_ep_idx + 1}/{len(episodes)}",
        )
        if len(ep_frames) < 2:
            continue

        ep_start_ts = ep_frames[0][0]
        ep_duration = ep_frames[-1][0] - ep_start_ts
        # Treat the episode as [start, end).  Adding an inclusive endpoint asks
        # FFmpeg for one frame beyond the media duration and causes an otherwise
        # valid conversion to fail its frame-count check.
        target_count = max(1, int(math.floor(ep_duration * episode_fps)))
        targets = [ep_start_ts + i / episode_fps for i in range(target_count)]
        tolerance_s = max(0.050, 0.75 / episode_fps)

        matched = {}
        primary_indices = nearest_frame_indices(
            targets, streams[primary_topic]['frames'], None
        )
        if primary_indices is None:
            continue
        targets = [
            streams[primary_topic]['frames'][index][0]
            for index in primary_indices
        ]
        for topic in ordered_topics:
            frames = streams[topic]['frames']
            indices = (
                primary_indices
                if topic == primary_topic
                else nearest_frame_indices(targets, frames, tolerance_s)
            )
            if indices is None:
                matched = {}
                break
            matched[topic] = indices
        if not matched:
            print(
                f"  Skipped episode {source_ep_idx}: cameras are not synchronized "
                f"within {tolerance_s * 1000:.0f} ms",
                flush=True,
            )
            continue

        ep_idx = written_episode_index
        states = []
        raw_timestamps = []
        for local_idx, ts in enumerate(targets):
            state = find_nearest_state(
                ts, data['state_samples'], data['default_state']
            )
            states.append(state)
            raw_timestamps.append(
                [int(streams[topic]['frames'][matched[topic][local_idx]][0] * 1e6)
                 for topic in ordered_topics]
            )
        episode_length = len(targets)
        encoded_episode_length = None

        for camera_index, topic in enumerate(ordered_topics):
            stream = streams[topic]
            indices = matched[topic]
            first, last = indices[0], indices[-1]
            # Give the FPS filter the following real source frames so it can
            # resolve its final output interval without dropping the last frame.
            last = min(len(stream['frames']) - 1,
                       last + int(math.ceil(stream['fps'] / episode_fps)))
            source_frames = stream['frames'][first:last + 1]
            relative_indices = [index - first for index in indices]
            video_key = feature_names[topic]
            video_dir = os.path.join(
                output_dir, 'videos', 'chunk-000', video_key
            )
            os.makedirs(video_dir, exist_ok=True)
            video_path = os.path.join(video_dir, f'episode_{ep_idx:06d}.mp4')
            base_start = 20 + int(source_ep_idx / max(1, len(episodes)) * 65)
            base_end = 20 + int(
                (source_ep_idx + 1) / max(1, len(episodes)) * 65
            )
            camera_start = base_start + int(
                camera_index / len(ordered_topics) * (base_end - base_start)
            )
            camera_end = base_start + int(
                (camera_index + 1) / len(ordered_topics) * (base_end - base_start)
            )
            encoded = encode_video(
                [frame[1] for frame in source_frames],
                video_path,
                source_fps=stream['fps'],
                target_fps=episode_fps,
                video_format=stream['format'],
                selected_indices=relative_indices,
                progress_start=camera_start,
                progress_end=camera_end,
                progress_label=(
                    f'{video_key} episode {source_ep_idx + 1}/{len(episodes)}'
                ),
                crop=stream.get('crop'),
            )
            if not encoded['ok']:
                raise RuntimeError(
                    f"{video_key} episode {source_ep_idx} 转码或完整性校验失败："
                    f"{encoded.get('error', '帧数不匹配')}"
                )
            if encoded_episode_length is None:
                encoded_episode_length = encoded['frames']
            elif encoded['frames'] != encoded_episode_length:
                raise RuntimeError(
                    f"{video_key} episode {source_ep_idx} 与其他相机帧数不一致："
                    f"{encoded['frames']}/{encoded_episode_length}"
                )
            video_shapes[video_key] = [
                encoded['height'], encoded['width'], 3
            ]
            camera_metadata[video_key] = {
                'topic': topic,
                'frame_id': stream.get('frame_id'),
                'source_format': stream['format'],
                'source_fps': stream['fps'],
                'source_topic': stream.get('source_topic', topic),
                'crop': stream.get('crop'),
                'encoder_backend': encoded.get('encoder_backend', 'software'),
            }

        # A raw inter-frame stream can begin before its first decodable picture,
        # leaving FFmpeg one or two frames short while still passing the 99%
        # completeness threshold.  Keep every LeRobot feature aligned to the
        # common, verified video length instead of rejecting the whole episode.
        episode_length = encoded_episode_length or episode_length
        states = states[:episode_length]
        raw_timestamps = raw_timestamps[:episode_length]
        actions = [
            states[i + 1] if i + 1 < len(states) else states[-1]
            for i in range(len(states))
        ]
        parquet_data = {
            'observation.state': states,
            'action': actions,
            'timestamp': [float(i) / episode_fps for i in range(episode_length)],
            'frame_index': list(range(episode_length)),
            'episode_index': [ep_idx] * episode_length,
            'index': [total_frames + i for i in range(episode_length)],
            'task_index': [0] * episode_length,
            'observation.raw_timestamps_us': raw_timestamps,
        }
        parquet_path = os.path.join(
            output_dir,
            'data',
            'chunk-000',
            f'episode_{ep_idx:06d}.parquet',
        )
        write_episode_parquet(parquet_data, parquet_path)

        # Compute stats
        states_arr = np.array(states)
        stats = {
            'episode_index': {
                'min': [float(ep_idx)],
                'max': [float(ep_idx)],
                'mean': [float(ep_idx)],
                'std': [0.0],
                'count': [episode_length],
            },
            'observation.state': {
                'min': states_arr.min(axis=0).tolist(),
                'max': states_arr.max(axis=0).tolist(),
                'mean': states_arr.mean(axis=0).tolist(),
                'std': states_arr.std(axis=0).tolist(),
                'count': [episode_length] * state_dim,
            },
            'action': {
                'min': states_arr.min(axis=0).tolist(),
                'max': states_arr.max(axis=0).tolist(),
                'mean': states_arr.mean(axis=0).tolist(),
                'std': states_arr.std(axis=0).tolist(),
                'count': [episode_length] * state_dim,
            },
            'timestamp': {
                'min': [0.0],
                'max': [float(episode_length - 1) / episode_fps],
                'mean': [float(episode_length - 1) / episode_fps / 2],
                'std': [float(episode_length) / episode_fps / 6],
                'count': [episode_length],
            },
            'frame_index': {
                'min': [0.0],
                'max': [float(episode_length - 1)],
                'mean': [float(episode_length - 1) / 2],
                'std': [float(episode_length) / 6],
                'count': [episode_length],
            },
        }

        episode_stats_list.append({'episode_index': ep_idx, 'stats': stats})

        episode_entries.append({
            'episode_index': ep_idx,
            'tasks': ['ego hand tracking and manipulation'],
            'length': episode_length,
            'camera_count': len(ordered_topics),
            'video_completeness_pct': 100.0,
            'video_expected_frames': episode_length,
            'video_actual_frames': episode_length,
        })

        total_frames += episode_length
        written_episode_index += 1

    web_progress(88, "正在写入 LeRobot 元数据")
    if not episode_entries:
        raise RuntimeError(
            '没有可导出的同步 episode；请检查双目时间戳、帧率或录制间隔'
        )

    features = {
        'observation.state': {
            'dtype': 'float32', 'shape': [state_dim],
            'names': data['state_names'],
        },
        'action': {
            'dtype': 'float32', 'shape': [state_dim],
            'names': data['state_names'],
        },
        'observation.raw_timestamps_us': {
            'dtype': 'int64', 'shape': [len(ordered_topics)],
            'names': [feature_names[topic].rsplit('.', 1)[-1]
                      for topic in ordered_topics],
        },
        'timestamp': {'dtype': 'float32', 'shape': [1], 'names': None},
        'frame_index': {'dtype': 'int64', 'shape': [1], 'names': None},
        'episode_index': {'dtype': 'int64', 'shape': [1], 'names': None},
        'index': {'dtype': 'int64', 'shape': [1], 'names': None},
        'task_index': {'dtype': 'int64', 'shape': [1], 'names': None},
    }
    for video_key, shape in video_shapes.items():
        features[video_key] = {
            'dtype': 'video',
            'shape': shape,
            'names': ['height', 'width', 'channels'],
            'video_info': {
                'video.fps': episode_fps,
                'video.codec': 'h264',
                'video.pix_fmt': 'yuv420p',
                'video.is_depth_map': False,
                'has_audio': False,
            },
        }

    info = {
        'codebase_version': 'v3.0',
        'robot_type': 'LivUMI-Ego-Lite-stereo' if len(ordered_topics) > 1
                      else 'LivUMI-Ego-Lite',
        'repo_id': f'local/{basename}',
        'fps': episode_fps,
        'features': features,
        'total_episodes': len(episode_entries),
        'total_frames': total_frames,
        'total_tasks': 1,
        'total_chunks': 1,
        'total_videos': len(episode_entries) * len(ordered_topics),
        'video_frame_completeness_pct': round(
            min(
                (
                    entry['video_completeness_pct']
                    for entry in episode_entries
                ),
                default=0.0,
            ),
            4,
        ),
        'data_files_size_in_mb': 0,
        'video_files_size_in_mb': 0,
        'data_path': 'data/chunk-{episode_chunk:03d}/episode_{episode_index:06d}.parquet',
        'video_path': 'videos/chunk-{episode_chunk:03d}/{video_key}/episode_{episode_index:06d}.mp4',
        'version': 0,
        'camera_streams': camera_metadata,
    }

    if data['intrinsics']:
        info['camera_calibrations'] = {
            key: {
                field: list(value) if isinstance(value, tuple) else value
                for field, value in calib.items()
            }
            for key, calib in data['intrinsics'].items()
        }

    with open(os.path.join(output_dir, 'meta', 'info.json'), 'w',
              encoding='utf-8') as f:
        json.dump(info, f, indent=4, ensure_ascii=False)

    with open(os.path.join(output_dir, 'meta', 'episodes.jsonl'), 'w',
              encoding='utf-8') as f:
        for entry in episode_entries:
            f.write(json.dumps(entry, ensure_ascii=False) + '\n')

    with open(os.path.join(output_dir, 'meta', 'tasks.jsonl'), 'w',
              encoding='utf-8') as f:
        f.write(json.dumps({
            'task_index': 0, 'task': 'ego hand tracking and manipulation'
        }) + '\n')

    with open(os.path.join(output_dir, 'meta', 'episodes_stats.jsonl'), 'w',
              encoding='utf-8') as f:
        for entry in episode_stats_list:
            f.write(json.dumps(entry) + '\n')

    # Update file sizes in info.json
    total_data_size = 0
    total_video_size = 0
    data_dir = os.path.join(output_dir, 'data')
    video_dir = os.path.join(output_dir, 'videos')
    if os.path.exists(data_dir):
        for root, _, files in os.walk(data_dir):
            for fn in files:
                total_data_size += os.path.getsize(os.path.join(root, fn))
    if os.path.exists(video_dir):
        for root, _, files in os.walk(video_dir):
            for fn in files:
                if fn.endswith('.mp4'):
                    total_video_size += os.path.getsize(os.path.join(root, fn))

    info['data_files_size_in_mb'] = round(total_data_size / 1024 / 1024)
    info['video_files_size_in_mb'] = round(total_video_size / 1024 / 1024)
    with open(os.path.join(output_dir, 'meta', 'info.json'), 'w',
              encoding='utf-8') as f:
        json.dump(info, f, indent=4, ensure_ascii=False)

    print(f"\nDataset written to: {output_dir}")
    print(f"  Episodes: {len(episode_entries)}")
    print(f"  Total frames: {total_frames}")
    print(f"  Data size: {total_data_size / 1024 / 1024:.1f} MB")
    print(f"  Video size: {total_video_size / 1024 / 1024:.1f} MB")
    web_progress(100, "LeRobot V3.0 数据集生成完成")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description='Convert MCAP to LeRobot V3.0 dataset')
    parser.add_argument('mcap_file', help='Path to .mcap file')
    parser.add_argument('-o', '--output', default=None, help='Output directory (default: <mcap_name>_lerobot)')
    parser.add_argument('--fps', type=float, default=12.0, help='Target dataset FPS (default: 12.0)')
    args = parser.parse_args()

    if args.output is None:
        basename = os.path.splitext(os.path.basename(args.mcap_file))[0]
        args.output = os.path.join(os.path.dirname(args.mcap_file) or '.', f'{basename}_lerobot')

    build_lerobot_dataset(args.mcap_file, args.output, episode_fps=args.fps)


if __name__ == '__main__':
    main()
