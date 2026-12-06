"""Build 85 (item 239): the stuck state travels with a job attempt from one run to the next (headless and the GUI job path)."""
import inspect
import unittest
from types import SimpleNamespace

from trigami.job import headless
from trigami.ui import runner


class JobStuckCarryTests(unittest.TestCase):
    def test_pack_then_apply_carries_the_stuck_state(self):
        state = {"n": 6, "key": "t_btree.py", "used": ["research"]}
        before = SimpleNamespace(base={"sha": "abc", "snap": None}, review_cycles=1, stuck_state=lambda: state)
        packed = headless.pack_base(before)
        self.assertEqual(packed["stuck"], state)
        after = SimpleNamespace(base=None, review_cycles=0, help_counts=None, card_timeouts=0, stuck_carry=None)
        headless.apply_base(after, packed)
        self.assertEqual(after.stuck_carry, state)

    def test_no_stuck_state_means_no_carry(self):
        before = SimpleNamespace(base={"sha": "", "snap": None}, review_cycles=0, stuck_state=lambda: None)
        packed = headless.pack_base(before)
        self.assertNotIn("stuck", packed)
        after = SimpleNamespace(base=None, review_cycles=0, help_counts=None, card_timeouts=0, stuck_carry="old")
        headless.apply_base(after, packed)
        self.assertIsNone(after.stuck_carry)

    def test_the_gui_job_path_puts_the_stuck_state_where_the_run_reads_it(self):
        src = inspect.getsource(runner.Runner)
        # The run reads the carried stuck state at index 5; the GUI job path builds a 6-item carry from the job's base.
        self.assertIn("agent.stuck_carry = self._carry[5] if len(self._carry) > 5 else None", src)
        self.assertIn('base.get("stuck") if isinstance(base.get("stuck"), dict) else None)', src)


if __name__ == "__main__":
    unittest.main()
