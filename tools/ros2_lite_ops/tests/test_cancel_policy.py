import importlib.util
from pathlib import Path
import unittest


spec = importlib.util.spec_from_file_location('cancel', Path(__file__).parents[1] / 'navigation_cancel.py')
cancel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cancel)


class CancelPolicyTest(unittest.TestCase):
    def test_selects_exact_active_uuid_ignoring_terminal_history(self):
        identity = bytes(range(16))
        self.assertEqual(cancel.unique_active_goal([(bytes([9]*16), 4), (identity, 2)]), (identity, 2))

    def test_refuses_cancel_all_and_ambiguous_tasks(self):
        for entries in [[], [(bytes(16), 2)], [(bytes(15), 2)],
                        [(bytes([1]*16), 2), (bytes([2]*16), 1)]]:
            with self.assertRaises(ValueError):
                cancel.unique_active_goal(entries)

    def test_canceling_is_preserved_and_terminal_tasks_are_not_selected(self):
        identity = bytes([1]*16)
        self.assertEqual(cancel.unique_active_goal([(identity, 3)]), (identity, 3))
        for status in (0, 4, 5, 6):
            with self.assertRaises(ValueError):
                cancel.unique_active_goal([(identity, status)])


if __name__ == '__main__':
    unittest.main()
