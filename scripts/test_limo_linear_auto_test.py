"""Check bounded delegation and failure handling without importing ROS."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('linear_auto', Path(__file__).with_name('limo-linear-auto-test.py'))
auto = importlib.util.module_from_spec(spec)
spec.loader.exec_module(auto)


class AutoTests(unittest.TestCase):
    def test_real_offline_plan_is_30_bounded_opposite_legs_without_output(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'must-not-exist'
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(auto.main(['--plan', '--output', str(target)]), 0)
            plan = json.loads(output.getvalue())
            self.assertEqual(plan['count'], 30)
            self.assertFalse(plan['published_commands'])
            self.assertFalse(plan['ros_node_created'])
            self.assertFalse(target.exists())
            for positive, negative in zip(plan['trials'][::2], plan['trials'][1::2]):
                self.assertEqual(positive['vx'], -negative['vx'])
                self.assertLessEqual(abs(positive['vx']), .05)
            for speed in (.01, .02, .03, .04, .05):
                for sign in (1, -1):
                    self.assertEqual(sum(abs(r['vx'] - sign * speed) < 1e-8 for r in plan['trials']), 3)

    def test_pipe_cannot_arm_or_load_motion_engine(self):
        with patch.object(auto.sys.stdin, 'isatty', return_value=False), \
             patch.object(auto, 'load_engine') as load, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                auto.main(['--run', '--supervised-reverse'])
            load.assert_not_called()

    def test_changed_collector_is_rejected_before_execution(self):
        with patch.object(auto, 'ENGINE_SHA256', '0' * 64):
            with self.assertRaisesRegex(ValueError, '版本不匹配'):
                auto.load_engine()

    def test_default_check_never_requests_sweep_and_reports_missing_feedback(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'check'
            def engine(args):
                self.assertIn('--check', args)
                self.assertNotIn('--sweep', args)
                target.mkdir()
                (target / 'samples.jsonl').write_text(json.dumps({'kind': 'preflight', 'problems': ['odom missing']}) + '\n')
                return 0
            with patch.object(auto, 'load_engine', return_value=engine):
                self.assertEqual(auto.main(['--output', str(target)]), 1)
            self.assertFalse(json.loads((target / 'auto_test_profile.json').read_text())['run_requested'])

    def test_existing_session_cannot_be_overwritten(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(auto, 'load_engine') as load, \
             contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(auto.main(['--output', directory]), 1)
            load.assert_not_called()
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_aborted_sweep_does_not_announce_any_candidate(self):
        groups = [{'direction': direction, 'speed_m_s': speed, 'wheel_screen_pass_trials': 1, 'expected_trials': 3}
                  for direction in ('forward', 'reverse') for speed in (.01, .02, .03, .04, .05)]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'sweep_summary.json').write_text(json.dumps({'plan_complete': False, 'stop_reason': 'odom stale',
                'groups': groups, 'preliminary_wheel_only_candidate_m_s': {'forward': .01, 'reverse': .01}}))
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(auto.finish_run(root, 0), 1)
            self.assertIn('odom stale', output.getvalue())
            self.assertNotIn('轮侧初步候选：', output.getvalue())


if __name__ == '__main__':
    unittest.main()
