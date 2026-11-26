import errno
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import export_mcap_media as media
import mcap_to_lerobot as lerobot
import backend as backend_package
backend = backend_package._module


class WorkbenchRegressionTest(unittest.TestCase):
    def test_qsv_encode_failure_falls_back_to_software_with_same_inputs(self):
        frames = [b'frame']
        with patch.dict(os.environ, {'MCAP_VIDEO_ENCODER': 'qsv'}), \
             patch.object(lerobot, '_encode_video_once', side_effect=[
                 {'ok': False, 'error': 'GPU unavailable'},
                 {'ok': True, 'frames': 1},
             ]) as encode:
            result = lerobot.encode_video(frames, 'output.mp4', source_fps=30, target_fps=12)
        self.assertTrue(result['ok'])
        self.assertEqual(result['encoder_backend'], 'software-fallback')
        self.assertEqual(encode.call_args_list[0].kwargs['encoder_backend'], 'qsv')
        self.assertEqual(encode.call_args_list[1].kwargs['encoder_backend'], 'software')
        self.assertIs(encode.call_args_list[1].args[0], frames)

    def test_hardware_failure_retries_the_complete_software_decode(self):
        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / 'video.mp4'
            video.write_bytes(b'fixture')
            probe = SimpleNamespace(returncode=0, stderr='', stdout=json.dumps({
                'streams': [{'width': 3200, 'height': 1200, 'nb_frames': '149'}],
                'format': {'duration': '4.966667'},
            }))
            failed = SimpleNamespace(returncode=1, stderr='device unavailable')
            success = SimpleNamespace(returncode=0, stderr='')
            with patch.dict(os.environ, {'MCAP_DECODE_BACKEND': 'd3d11va'}), \
                 patch.object(media.subprocess, 'run', return_value=probe) as probe_call, \
                 patch.object(media, 'run_ffmpeg_with_progress', side_effect=[failed, success]) as decode:
                result = media.validate_mp4(video, 149, 0.99)
            self.assertTrue(result['ok'])
            self.assertEqual(result['decode_backend'], 'software-fallback')
            self.assertNotIn('-count_packets', probe_call.call_args.args[0])
            self.assertIn('-hwaccel', decode.call_args_list[0].args[0])
            self.assertNotIn('-hwaccel', decode.call_args_list[1].args[0])
            self.assertIn('-xerror', decode.call_args_list[1].args[0])

    def test_resume_rejects_a_changed_source_without_deleting_mp4(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source.mcap'
            source.write_bytes(b'changed')
            output = Path(directory) / 'output'
            output.mkdir()
            video = output / 'source.mp4'
            video.write_bytes(b'keep this')
            (output / 'source_streams.json').write_text(json.dumps({
                'source': {'path': str(source.resolve()), 'size': 0, 'mtime_ns': 0},
                'streams': [{}], 'total_messages': 1,
            }), encoding='utf-8')
            with self.assertRaises(ValueError):
                media.convert_one(source, output, False, 0.99, reuse_output=True)
            self.assertEqual(video.read_bytes(), b'keep this')

    def test_disk_full_is_fatal_and_raw_file_is_cleaned_up(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'input.mcap'
            source.write_bytes(b'fixture')
            raw = tempfile.NamedTemporaryFile(dir=directory, delete=False)
            failing = Mock(name=raw.name)
            failing.name = raw.name
            failing.write.side_effect = OSError(errno.ENOSPC, 'disk full')
            failing.close.side_effect = raw.close
            reader = Mock()
            reader.iter_messages.return_value = iter([
                (SimpleNamespace(name='foxglove.CompressedVideo'),
                 SimpleNamespace(id=1, topic='/video'),
                 SimpleNamespace(data=b'payload', publish_time=1, log_time=1))
            ])
            with patch.object(media, 'make_reader', return_value=reader), \
                 patch.object(media, 'parse_compressed_video', return_value=(b'\x00\x00\x01\x65', 'h264')), \
                 patch.object(media.tempfile, 'NamedTemporaryFile', return_value=failing):
                with self.assertRaises(OSError) as error:
                    media.scan_to_raw_streams(source)
            self.assertEqual(error.exception.errno, errno.ENOSPC)
            self.assertFalse(Path(raw.name).exists())
            reader.iter_messages.assert_called_once_with(log_time_order=False)

    def test_disk_payload_keeps_frame_boundaries_when_read_out_of_order(self):
        with tempfile.TemporaryFile() as file:
            left = lerobot.DiskPayload(file, b'first')
            right = lerobot.DiskPayload(file, b'second')
            self.assertEqual(right.read(), b'second')
            self.assertEqual(left.read(), b'first')
            self.assertEqual(right.read(), b'second')

    def test_binary_state_lookup_handles_boundaries_and_ties(self):
        states = [(1.0, 10), (3.0, 30), (5.0, 50)]
        self.assertEqual(lerobot.find_nearest_state(0, states, [0]), [10])
        self.assertEqual(lerobot.find_nearest_state(2, states, [0]), [10])
        self.assertEqual(lerobot.find_nearest_state(3.1, states, [0]), [30])
        self.assertEqual(lerobot.find_nearest_state(6, states, [0]), [50])

    def test_worker_continues_after_one_job_raises(self):
        queue = Mock()
        queue.get.side_effect = ['broken-job', SystemExit()]
        with patch.object(backend, 'job_queue', queue), \
             patch.object(backend, 'read_job', side_effect=RuntimeError('test failure')), \
             patch.object(backend, 'update_job') as update:
            with self.assertRaises(SystemExit):
                backend.worker()
        self.assertEqual(update.call_args.kwargs['status'], 'failed')
        queue.task_done.assert_called_once()

    def test_sensor_summary_covers_hand_extra_camera_and_video_content(self):
        """dex 形态：两只手、副相机、画面遮挡都要出现在传感器汇总里。

        这三个字段以前只落在「检测项明细」表，页面顶部传感器表看不到，
        于是一个「状态 PASS 但画面被手挡住」的文件会显示成全绿。
        """
        def metric(name, topic, target, actual, result, note=''):
            return {'metric': name, 'topic': topic, 'target': target,
                    'actual': actual, 'result': result, 'note': note}

        rgb, cam2 = '/common/camera/video1', '/common/camera/video0'
        hand_l, hand_r = '/common/hand/left/state', '/common/hand/right/state'
        report = {
            'duration_s': 171.1,
            'metrics': [
                metric('Camera FPS', rgb, '30', '29.48', 'PASS'),
                metric('Camera 分辨率', rgb, '1920x1080', '1920x1080', 'PASS'),
                metric('手部 FPS', hand_l, '200', '199.86', 'PASS',
                       'messages=34208, drops=820, max_gap=128.0ms'),
                metric('手部序号连续性', hand_l, '缺帧=0', '缺帧=0', 'PASS'),
                metric('手部采样间隔', hand_l, '≈5.00ms', '中位 5.00ms', 'PASS'),
                metric('手部 FPS', hand_r, '200', '199.86', 'PASS',
                       'messages=34208, drops=715, max_gap=129.1ms'),
                metric('手部序号连续性', hand_r, '缺帧=0', '缺帧=2', 'CHECK'),
                metric('手部采样间隔', hand_r, '≈5.00ms', '中位 5.00ms', 'PASS'),
                metric('副相机 FPS', cam2, '30', '29.49', 'PASS'),
                metric('副相机 帧数', cam2, '5100', '5047', 'PASS'),
                metric('副相机 分辨率', cam2, '1920x1080', '1920x1080', 'PASS'),
                metric('画面有效性', rgb, '纹理>=10', '纹理=12.34', 'PASS'),
                metric('画面有效性', cam2, '纹理>=10', '纹理=4.46', 'CHECK'),
            ],
            'topic_candidates': [
                {'selected': True, 'kind': 'RGB', 'topic': rgb,
                 'media_format': 'h264', 'message_count': 5040},
                # 每类只保留一个 selected，左手故意不给 message_count
                {'selected': True, 'kind': 'Hand', 'topic': hand_l},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job_root = root / 'job'
            job_root.mkdir()
            (job_root / 'analysis.json').write_text(
                json.dumps(report), encoding='utf-8')
            with patch.object(backend, 'JOBS_DIR', root):
                summary = backend.summarize_analysis(
                    'job', report, job_root / 'analysis.json')

        sensors = summary['sensors']
        self.assertIn('HAND-LEFT', sensors)
        self.assertIn('HAND-RIGHT', sensors)
        self.assertIn('CAM-video0', sensors)
        # 未选中那只手的数量要从 note 的 messages= 里兜回来
        self.assertEqual(sensors['HAND-LEFT']['count'], 34208)
        self.assertEqual(sensors['HAND-LEFT']['data_validity'], '缺帧=0')
        self.assertEqual(sensors['HAND-LEFT']['status'], 'PASS')
        self.assertEqual(sensors['HAND-RIGHT']['status'], 'CHECK')
        # 副相机 29.49Hz 本身达标，但画面纹理只有 4.46 -> 整行必须是 CHECK
        self.assertEqual(sensors['CAM-video0']['video_content']['result'], 'CHECK')
        self.assertEqual(sensors['CAM-video0']['status'], 'CHECK')
        self.assertEqual(sensors['RGB']['video_content']['result'], 'PASS')
        self.assertEqual(sensors['RGB']['status'], 'PASS')
        self.assertEqual(summary['status'], 'CHECK')



if __name__ == '__main__':
    unittest.main()
