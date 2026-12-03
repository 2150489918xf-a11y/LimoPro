"""Offline checks of per-trial arming, publisher release, and joint measurements."""
import importlib.util
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location('arc', Path(__file__).with_name('limo-arc-calibration.py'))
arc = importlib.util.module_from_spec(spec); spec.loader.exec_module(arc)


def good_feedback():
    common = {'mono': 10., 'header_ns': 10000000000}
    return {'odom': {**common, 'x': 0., 'y': 0., 'yaw': 0., 'vx': 0., 'vy': 0., 'wz': 0., 'child_frame': 'base_link'},
            'imu': {**common, 'base_wz': 0., 'gyro_unavailable': False},
            'status': {**common, 'control_mode': 1, 'motion_mode': 0, 'error_code': 0},
            'scan': {**common, 'geometry': {'front_covered': True, 'rear_covered': False,
                'front_finite_returns': 20, 'rear_finite_returns': 0, 'points': [(2., 0.), (1., 1.)]}}}


class ArcTests(unittest.TestCase):
    def wait_session(self, inputs):
        session = arc.ArcCalibration.__new__(arc.ArcCalibration)
        session.publisher, session.origin, session.interrupted = None, None, False
        session.record, session.log, session.discard_input = Mock(), Mock(), Mock()
        session.ex, session.rclpy, session.node = Mock(), Mock(), Mock()
        session.rclpy.ok.return_value = True
        session.node.context = object()
        session.publishers = Mock(return_value=[])
        session.guard, session.publish = Mock(), Mock()
        session.poll_input = Mock(side_effect=inputs)
        return session

    def test_plan_has_18_trials_six_combinations_three_each(self):
        plan = arc.make_plan()
        self.assertEqual(len(plan), 18)
        for vx in (.02, .03, .05):
            for wz in (.1, -.1):
                self.assertEqual(sum(p['vx'] == vx and p['wz'] == wz for p in plan), 3)
        self.assertTrue(all(p['pulse_seconds'] == 4. for p in plan))
        self.assertEqual([p['vx'] for p in plan[6:12:2]], [.05, .03, .02])
        with self.assertRaises(ValueError): arc.make_plan(4)

    def test_plan_offline_never_creates_output_or_imports_ros(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / 'absent'
            with patch('sys.stdout', io.StringIO()) as output:
                self.assertEqual(arc.main(['--plan', '--output', str(destination)]), 0)
            value = json.loads(output.getvalue())
            self.assertFalse(value['published_commands']); self.assertFalse(value['ros_node_created'])
            self.assertEqual(value['count'], 18); self.assertFalse(destination.exists())

    def test_run_cannot_be_armed_by_pipe(self):
        with patch.object(arc.sys.stdin, 'isatty', return_value=False), patch('sys.stderr', io.StringIO()):
            with self.assertRaises(SystemExit): arc.arguments(['--run'])

    def test_enter_wait_does_not_publish_while_waiting_and_accepts_only_fresh_enter(self):
        session = self.wait_session([None, None, 'not-enter\n', '\n'])
        with patch('sys.stdout', io.StringIO()):
            self.assertTrue(session.wait_for_operator(arc.make_plan()[1]))
        self.assertEqual(session.ex.spin_once.call_count, 4)
        session.publish.assert_not_called(); session.node.create_publisher.assert_not_called()
        session.guard.assert_called_once(); self.assertGreaterEqual(session.discard_input.call_count, 2)
        self.assertEqual(session.phase, 'manual_reset')
        self.assertTrue(any(c.args[0] == 'reset_ack' for c in session.record.call_args_list))

    def test_first_trial_requires_start_not_enter(self):
        session = self.wait_session(['\n', 'START\n'])
        with patch('sys.stdout', io.StringIO()):
            self.assertTrue(session.wait_for_operator(arc.make_plan()[0], first=True))
        self.assertEqual(session.poll_input.call_count, 2)

    def test_manual_reset_can_move_and_change_mode_but_recheck_prevents_arming(self):
        session = self.wait_session(['\n', '\n'])
        session.guard.side_effect = [RuntimeError('CAN mode not restored'), None]
        with patch('sys.stdout', io.StringIO()):
            self.assertTrue(session.wait_for_operator(arc.make_plan()[1]))
        self.assertEqual(session.guard.call_count, 2)
        session.node.create_publisher.assert_not_called()
        session.publish.assert_not_called()
        self.assertTrue(any(c.args[0] == 'reset_rejected' for c in session.record.call_args_list))

    def test_eof_and_q_leave_wait_without_creating_publisher(self):
        for text in ('', 'q\n'):
            session = self.wait_session([text])
            with patch('sys.stdout', io.StringIO()):
                self.assertFalse(session.wait_for_operator(arc.make_plan()[1]))
            self.assertTrue(session.interrupted)
            session.publish.assert_not_called(); session.node.create_publisher.assert_not_called()

    def test_combined_command_and_stop_set_both_components(self):
        session = arc.ArcCalibration.__new__(arc.ArcCalibration)
        session.types = {'twist': lambda: SimpleNamespace(linear=SimpleNamespace(x=0.), angular=SimpleNamespace(z=0.))}
        session.publisher, session.record = Mock(), Mock()
        session.target_wz, session.phase = -.1, 'pulse'
        session.pulse_start, session.pulse_end = None, None
        session.publish(.03)
        first = session.publisher.publish.call_args.args[0]
        self.assertEqual((first.linear.x, first.angular.z), (.03, -.1))
        self.assertEqual(session.record.call_args.args[1]['wz'], -.1)
        session.phase = 'stopping'; session.publish(0.)
        zero = session.publisher.publish.call_args.args[0]
        self.assertEqual((zero.linear.x, zero.angular.z), (0., 0.))
        self.assertIsNotNone(session.pulse_start); self.assertIsNotNone(session.pulse_end)

    def test_release_removes_publisher_and_clears_old_trial_origin(self):
        session = arc.ArcCalibration.__new__(arc.ArcCalibration)
        session.publisher, session.node = Mock(), Mock()
        publisher = session.publisher
        session.release_control()
        session.node.destroy_publisher.assert_called_once_with(publisher)
        self.assertIsNone(session.publisher); self.assertIsNone(session.origin)
        self.assertEqual((session.command, session.command_wz, session.target_wz), (0., 0., 0.))
        session.release_control()
        session.node.destroy_publisher.assert_called_once()

    def test_observed_turn_sweep_and_stale_feedback_stop(self):
        feedback = good_feedback()
        arc.feedback_guard(feedback, 10.1, 10100000000, 'base_link')
        arc.obstacle_guard(feedback['scan']['geometry'], .05, .1)
        for kind, key, value in [('odom', 'mono', 8.), ('imu', 'header_ns', 1),
                                  ('status', 'control_mode', 0), ('status', 'error_code', 1),
                                  ('imu', 'base_wz', .31), ('odom', 'vx', -.02)]:
            bad = good_feedback(); bad[kind][key] = value
            with self.assertRaises(RuntimeError): arc.feedback_guard(bad, 10.1, 10100000000, 'base_link')
        geometry = good_feedback()['scan']['geometry']
        geometry['points'] = [(.21, .24)]
        with self.assertRaises(RuntimeError): arc.obstacle_guard(geometry, .05, .1)

    def test_large_new_pose_is_allowed_only_after_origin_is_reset(self):
        session = arc.ArcCalibration.__new__(arc.ArcCalibration)
        session.interrupted = False; session.rclpy = Mock(); session.rclpy.ok.return_value = True
        session.node = Mock(); session.node.get_clock.return_value.now.return_value.nanoseconds = 10100000000
        session.args = SimpleNamespace(base_frame='base_link')
        session.publishers = Mock(return_value=[])
        session.latest = good_feedback(); session.latest['odom']['x'] = 10.
        session.origin, session.active_mode = None, None
        session.command, session.command_wz, session.target_wz = 0., 0., 0.
        session.path_length, session.imu_integral = 0., 0.
        with patch.object(arc.time, 'monotonic', return_value=10.1):
            session.guard()
            session.origin = {'x': 0., 'y': 0., 'yaw': 0.}
            with self.assertRaisesRegex(RuntimeError, '位移'): session.guard()
            session.origin = dict(session.latest['odom']); session.imu_integral = .61
            with self.assertRaisesRegex(RuntimeError, '转角'): session.guard()

    def test_joint_metrics_require_wheel_and_imu_response(self):
        baseline = [{'mono': -3 + i * .01, 'base_wz': 0.} for i in range(300)]
        pulse = [{'mono': i * .01, 'base_wz': .1 if i > 10 else 0.} for i in range(400)]
        result = arc.rotation_metrics(baseline, pulse, .1, 0., 4.)
        self.assertTrue(result['screen_pass']); self.assertTrue(result['response_detected'])
        for row in pulse: row['base_wz'] = -.1
        self.assertFalse(arc.rotation_metrics(baseline, pulse, .1, 0., 4.)['screen_pass'])
        self.assertTrue(arc.rotation_metrics(baseline, pulse, -.1, 0., 4.)['screen_pass'])

    def test_trial_exception_stops_and_releases_even_before_nonzero_command(self):
        session = arc.ArcCalibration.__new__(arc.ArcCalibration)
        session.record, session.save_results, session.log = Mock(), Mock(), Mock()
        session.stop, session.release_control = Mock(), Mock()
        session.segment = Mock(side_effect=RuntimeError('stale sensor'))
        session.publisher, session.origin, session.interrupted = None, None, False
        session.results = []
        with patch('sys.stdout', io.StringIO()): result = session.one_arc(arc.make_plan()[0])
        self.assertEqual(result['outcome'], 'aborted'); self.assertFalse(result['joint_screen_pass'])
        self.assertEqual(result['reason'], 'stale sensor')
        self.assertEqual(session.stop.call_count, 2); session.release_control.assert_called_once()

    def test_every_trial_gets_a_gate_and_abort_does_not_start_next(self):
        session = arc.ArcCalibration.__new__(arc.ArcCalibration)
        session.results = []; session.stop, session.release_control, session.save_summary = Mock(), Mock(), Mock(return_value=False)
        session.wait_for_operator = Mock(return_value=True)
        session.one_arc = Mock(return_value={'outcome': 'aborted', 'reason': 'near obstacle'})
        with tempfile.TemporaryDirectory() as directory, patch('sys.stdout', io.StringIO()):
            session.root = Path(directory); self.assertEqual(session.run_plan(arc.make_plan()), 1)
        session.wait_for_operator.assert_called_once(); session.one_arc.assert_called_once()
        session.release_control.assert_called_once()

    def test_check_never_creates_speed_publisher(self):
        session = arc.ArcCalibration.__new__(arc.ArcCalibration)
        session.segment, session.guard, session.record, session.log, session.node = Mock(), Mock(), Mock(), Mock(), Mock()
        session.args = SimpleNamespace(run=False); session.latest = good_feedback(); session.root = Path('/check')
        session.publishers = Mock(return_value=[])
        with patch('sys.stdout', io.StringIO()): self.assertTrue(session.check())
        session.node.create_publisher.assert_not_called()


if __name__ == '__main__': unittest.main()
