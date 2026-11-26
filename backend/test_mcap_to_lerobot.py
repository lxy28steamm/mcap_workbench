import unittest

from mcap_to_lerobot import (
    camera_feature_names,
    nearest_frame_indices,
    normalize_codec,
    to_annexb,
)


class ConverterHelpersTest(unittest.TestCase):
    def test_stereo_topics_get_stable_feature_names(self):
        topics = [
            "/robot0/sensor/camera1/video",
            "/robot0/sensor/camera0/video",
        ]
        names = camera_feature_names(topics)
        self.assertEqual(
            names["/robot0/sensor/camera0/video"],
            "observation.images.left",
        )
        self.assertEqual(
            names["/robot0/sensor/camera1/video"],
            "observation.images.right",
        )

    def test_generic_cameras_remain_unique(self):
        names = camera_feature_names(["/rgb/front", "/rgb/rear"])
        self.assertEqual(len(set(names.values())), 2)

    def test_stereo_matching_is_monotonic(self):
        frames = [
            (1.001, b"a", "right"),
            (1.101, b"b", "right"),
            (1.201, b"c", "right"),
        ]
        self.assertEqual(
            nearest_frame_indices([1.0, 1.1, 1.2], frames, 0.02),
            [0, 1, 2],
        )
        self.assertIsNone(
            nearest_frame_indices([1.0, 1.1, 1.2], frames, 0.0001)
        )
        self.assertEqual(
            nearest_frame_indices([1.0, 1.1, 1.2], frames, None),
            [0, 1, 2],
        )

    def test_matching_can_repeat_frames_when_upsampling(self):
        frames = [
            (1.0, b"a", "camera"),
            (1.1, b"b", "camera"),
        ]
        self.assertEqual(
            nearest_frame_indices([1.0, 1.04, 1.08], frames, None),
            [0, 0, 1],
        )

    def test_length_prefixed_nal_is_converted_to_annex_b(self):
        payload = b"\x00\x00\x00\x03abc\x00\x00\x00\x02de"
        self.assertEqual(
            to_annexb(payload),
            b"\x00\x00\x00\x01abc\x00\x00\x00\x01de",
        )

    def test_codec_aliases(self):
        self.assertEqual(normalize_codec("video/hevc"), "h265")
        self.assertEqual(normalize_codec("H.264"), "h264")


if __name__ == "__main__":
    unittest.main()
