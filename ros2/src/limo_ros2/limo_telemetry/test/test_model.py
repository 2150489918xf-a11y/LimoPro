import math
import unittest

from limo_telemetry.model import TelemetryModel, render_text


class TelemetryModelTest(unittest.TestCase):
    def test_missing_command_is_not_a_zero_velocity_measurement(self):
        readings = TelemetryModel().readings(10.0)
        self.assertEqual(readings['feedback_speed'].state, 'waiting')
        self.assertEqual(readings['command_speed'].value, '无近期指令')

    def test_stale_feedback_and_acceleration_are_hidden(self):
        model = TelemetryModel(acceleration_tau=0.0)
        model.update_odometry(0.1, 0.0, 0.2, 100.0, 10.0)
        model.update_odometry(0.2, 0.0, 0.3, 100.1, 10.1)
        model.update_status(12.34, 0, 10.0)
        self.assertAlmostEqual(model.acceleration, 1.0)
        readings = model.readings(11.2)
        self.assertEqual(readings['feedback_speed'].state, 'stale')
        self.assertEqual(readings['acceleration'].state, 'stale')
        self.assertNotIn('+0.200', render_text(model, 11.2))
        self.assertEqual(readings['battery_voltage'].value, '12.34')
        self.assertEqual(model.readings(12.1)['battery_voltage'].state, 'stale')

    def test_derivative_uses_message_time_and_filters_noise(self):
        model = TelemetryModel(acceleration_tau=0.3)
        model.update_odometry(0.0, 0.0, 0.0, 100.0, 10.0)
        model.update_odometry(0.1, 0.0, 0.0, 100.1, 10.15)
        self.assertAlmostEqual(model.acceleration, 1.0)
        model.update_odometry(0.1, 0.0, 0.0, 100.2, 10.2)
        self.assertAlmostEqual(model.acceleration, 0.75)

    def test_backward_time_and_gaps_restart_derivative(self):
        model = TelemetryModel()
        for vx, stamp, received in [(0.0, 100.0, 10.0), (0.1, 100.1, 10.1)]:
            model.update_odometry(vx, 0.0, 0.0, stamp, received)
        model.update_odometry(0.2, 0.0, 0.0, 99.0, 10.2)
        self.assertIsNone(model.acceleration)
        model.update_odometry(0.3, 0.0, 0.0, 99.1, 10.3)
        self.assertIsNotNone(model.acceleration)
        model.update_odometry(0.4, 0.0, 0.0, 101.0, 12.0)
        self.assertIsNone(model.acceleration)

    def test_duplicate_timestamps_do_not_create_spikes(self):
        model = TelemetryModel(acceleration_tau=0.0)
        model.update_odometry(0.1, 0.0, 0.0, 100.0, 10.0)
        model.update_odometry(0.2, 0.0, 0.0, 100.0, 10.01)
        self.assertIsNone(model.acceleration)
        model.update_odometry(0.2, 0.0, 0.0, 100.1, 10.1)
        self.assertAlmostEqual(model.acceleration, 1.0)

    def test_invalid_data_does_not_refresh_old_measurement(self):
        model = TelemetryModel()
        model.update_odometry(0.2, 0.0, 0.1, 100.0, 10.0)
        model.update_odometry(math.nan, 0.0, 0.1, 100.1, 10.1)
        self.assertEqual(model.odom.received_at, 10.0)
        self.assertEqual(model.readings(11.1)['feedback_speed'].state, 'stale')

    def test_error_and_custom_title_are_safe_rich_text(self):
        model = TelemetryModel()
        model.update_status(12.34, 0x123, 10.0)
        text = render_text(model, 10.1, ['error_code'], '<robot>')
        self.assertIn('&lt;robot&gt;', text)
        self.assertIn('0x0123', text)
        self.assertEqual(model.readings(10.1)['error_code'].state, 'error')
        self.assertNotIn('电池电压', text)


if __name__ == '__main__':
    unittest.main()
