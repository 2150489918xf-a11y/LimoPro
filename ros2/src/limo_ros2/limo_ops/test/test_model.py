from copy import deepcopy
import unittest

from limo_ops.model import Tasks, valid_pose


POSE = {'frame_id': 'map', 'position': {'x': 1., 'y': 2., 'z': 0.},
        'orientation': {'x': 0., 'y': 0., 'z': 0., 'w': 1.}}


class TasksTest(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.tasks = Tasks(self.events.append, lambda: (True, ''), 'map-v3')

    def test_rejects_bad_frames_nonfinite_and_nonplanar_quaternions(self):
        for mutate in [lambda p: p.update(frame_id='odom'),
                       lambda p: p['position'].update(x=float('nan')),
                       lambda p: p['position'].update(x=True),
                       lambda p: p['position'].update(x=10**1000),
                       lambda p: p['orientation'].update(w=0.),
                       lambda p: p['orientation'].update(x=.5),
                       lambda p: p['position'].update(z=3.)]:
            pose = deepcopy(POSE)
            mutate(pose)
            with self.assertRaises(ValueError):
                valid_pose(pose)
        self.assertEqual(valid_pose(POSE), POSE)

    def test_idempotence_and_busy_goal_never_replace_owner(self):
        task, send = self.tasks.submit(POSE, 'one', 'test')
        self.assertTrue(send)
        self.assertFalse(self.tasks.submit(POSE, 'one', 'test')[1])
        different = deepcopy(POSE)
        different['position']['x'] = 3
        with self.assertRaises(ValueError):
            self.tasks.submit(different, 'one', 'test')
        rejected, send = self.tasks.submit(POSE, 'two', 'test')
        self.assertFalse(send)
        self.assertEqual(rejected['state'], 'rejected')
        self.assertEqual(self.tasks.active_id, task['task_id'])

    def test_cancel_before_acceptance_and_success_race(self):
        task, _ = self.tasks.submit(POSE, 'one', 'test')
        identity = task['task_id']
        self.assertFalse(self.tasks.cancel(identity))  # queued, no Action handle yet
        self.assertTrue(self.tasks.accepted(identity, 'goal-uuid'))
        self.assertFalse(self.tasks.cancel(identity))  # duplicate cancellation
        self.tasks.finish(identity, 4)  # success wins a late cancel response
        self.tasks.cancel_response(identity, True)
        self.assertEqual(task['state'], 'succeeded')
        self.assertIsNone(self.tasks.active_id)

    def test_lost_response_retains_ownership_until_known_result(self):
        task, _ = self.tasks.submit(POSE, 'one', 'test')
        self.tasks.uncertain(task['task_id'], 'timeout')
        self.assertEqual(task['state'], 'unknown')
        self.assertFalse(self.tasks.submit(POSE, 'two', 'test')[1])
        self.tasks.accepted(task['task_id'], 'late-uuid')
        self.tasks.finish(task['task_id'], 5)
        self.assertEqual(task['state'], 'canceled')
        self.assertTrue(self.tasks.submit(POSE, 'three', 'test')[1])

    def test_cancel_only_owner_and_server_refusal_is_not_canceled(self):
        task, _ = self.tasks.submit(POSE, 'one', 'test')
        self.tasks.accepted(task['task_id'], 'uuid')
        self.assertFalse(self.tasks.cancel('unowned'))
        self.assertTrue(self.tasks.cancel(task['task_id']))
        self.tasks.cancel_response(task['task_id'], False)
        self.assertEqual(task['state'], 'executing')
        self.tasks.finish(task['task_id'], 6)
        self.assertEqual(task['state'], 'aborted')

    def test_readiness_and_bounded_history_snapshot_are_explicit(self):
        tasks = Tasks(self.events.append, lambda: (False, 'not_localized'), 'map', capacity=2)
        for request in ['a', 'b', 'c']:
            self.assertFalse(tasks.submit(POSE, request, 'test')[1])
        self.assertEqual(list(tasks.tasks), ['b', 'c'])
        snapshot = tasks.snapshot()
        self.assertEqual(snapshot['restart_recovery'], 'not_implemented')
        self.assertEqual(self.events[-1]['detail']['reason'], 'not_localized')
        self.assertTrue(all(e['map_id'] == 'map' for e in self.events))

    def test_history_limit_never_evicts_active_owner(self):
        tasks = Tasks(self.events.append, lambda: (True, ''), 'map', capacity=3)
        owner, _ = tasks.submit(POSE, 'active', 'test')
        for i in range(10):
            task, send = tasks.submit(POSE, str(i), 'test')
            self.assertFalse(send)
        self.assertEqual(len(tasks.tasks), 3)
        self.assertEqual(tasks.active_id, owner['task_id'])
        self.assertIn('active', tasks.tasks)


if __name__ == '__main__':
    unittest.main()
