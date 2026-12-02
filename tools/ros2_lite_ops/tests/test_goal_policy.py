import copy
import importlib.util
from pathlib import Path
import unittest


spec = importlib.util.spec_from_file_location('viewer', Path(__file__).parents[1] / 'readonly_bridge.py')
viewer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(viewer)
GOAL = {'topic': '/goal_pose', 'msg': {
    'header': {'frame_id': 'map'}, 'pose': {
        'position': {'x': 1, 'y': 2, 'z': 0},
        'orientation': {'x': 0, 'y': 0, 'z': 0, 'w': 1}}}}


class GoalPolicyTest(unittest.TestCase):
    def test_accepts_planar_map_goal(self):
        self.assertEqual(viewer.goal_pose(GOAL), (1., 2., 0., 0., 0., 0., 1.))

    def test_rejects_other_topic_and_latching(self):
        for change in [{'topic': '/cmd_vel'}, {'topic': 'goal_pose'}, {'latch': True}]:
            value = copy.deepcopy(GOAL)
            value.update(change)
            with self.assertRaises(ValueError):
                viewer.goal_pose(value)

    def test_rejects_wrong_frame_and_nonfinite_values(self):
        value = copy.deepcopy(GOAL)
        value['msg']['header']['frame_id'] = 'odom'
        with self.assertRaises(ValueError):
            viewer.goal_pose(value)
        for number in [float('nan'), float('inf'), True, '1', 10**1000]:
            value = copy.deepcopy(GOAL)
            value['msg']['pose']['position']['x'] = number
            with self.assertRaises(ValueError):
                viewer.goal_pose(value)

    def test_rejects_missing_nonplanar_and_invalid_rotation(self):
        for field, key, number in [('position', 'z', 1), ('orientation', 'x', .5),
                                    ('orientation', 'w', 0), ('orientation', 'w', None)]:
            value = copy.deepcopy(GOAL)
            value['msg']['pose'][field][key] = number
            with self.assertRaises(ValueError):
                viewer.goal_pose(value)


if __name__ == '__main__':
    unittest.main()
