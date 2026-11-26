import math
import unittest

from analyze_mcap_detail import (
    ImuDiagnostics,
    TopicStats,
    build_timestamp_sync,
    update_imu_diagnostics,
)


class ImuQualityTest(unittest.TestCase):
    def test_valid_six_axis_imu(self):
        diagnostics = ImuDiagnostics()
        update_imu_diagnostics(
            diagnostics,
            {
                "angular_velocity": {"x": 0.1, "y": 0.2, "z": 0.3},
                "linear_acceleration": {"x": 0.0, "y": 0.0, "z": 9.81},
            },
        )
        self.assertEqual(diagnostics.valid_messages, 1)
        self.assertEqual(diagnostics.gyro_messages, 1)
        self.assertEqual(diagnostics.accel_messages, 1)
        self.assertEqual(diagnostics.valid_pct, 100.0)

    def test_non_finite_imu_is_invalid(self):
        diagnostics = ImuDiagnostics()
        update_imu_diagnostics(
            diagnostics,
            {"gyro": {"x": math.nan, "y": 0, "z": 0}},
        )
        self.assertEqual(diagnostics.invalid_messages, 1)
        self.assertEqual(diagnostics.valid_messages, 0)

    def test_bad_quaternion_norm_is_invalid(self):
        diagnostics = ImuDiagnostics()
        update_imu_diagnostics(
            diagnostics,
            {"quaternion": {"x": 0, "y": 0, "z": 0, "w": 0}},
        )
        self.assertEqual(diagnostics.invalid_quaternions, 1)
        self.assertEqual(diagnostics.invalid_messages, 1)

    def test_timestamp_sync_pass_and_clock_mismatch_fail(self):
        camera = TopicStats("/camera")
        imu = TopicStats("/imu")
        for timestamp in (2_000_000_000, 3_000_000_000):
            camera.add(timestamp, None)
        for timestamp in (2_050_000_000, 3_050_000_000):
            imu.add(timestamp, None)
        result = build_timestamp_sync("/camera", camera, "/imu", imu)
        self.assertIsNotNone(result)
        self.assertEqual(result.result, "PASS")

        unix_imu = TopicStats("/imu")
        for timestamp in (1_800_000_000_000_000_000, 1_800_000_001_000_000_000):
            unix_imu.add(timestamp, None)
        mismatch = build_timestamp_sync("/camera", camera, "/imu", unix_imu)
        self.assertEqual(mismatch.result, "FAIL")


if __name__ == "__main__":
    unittest.main()
