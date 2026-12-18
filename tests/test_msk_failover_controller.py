import unittest
from dataclasses import replace
from decimal import Decimal as D
from msk_failover_controller import Observation, next_step

class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.o = Observation("railway", 3, "render_new", D("80"), D("100"),
                             True, False, True, True, False)
    def test_unknown_usage_preserves_running_host(self):
        self.assertEqual(next_step(replace(self.o, credit_fresh=False)).action, "HOLD")
    def test_requires_shared_state_before_switch(self):
        self.assertEqual(next_step(self.o).action, "HOLD")
    def test_break_before_make(self):
        a = replace(self.o, shared_state_verified=True)
        self.assertEqual(next_step(a).action, "PREPARE_STANDBY")
        a = replace(a, target_standby_ready=True)
        self.assertEqual(next_step(a).action, "FENCE_OLD_HOST")
        a = replace(a, old_autorestart_disabled=True)
        self.assertEqual(next_step(a).action, "STOP_OLD_HOST")
        a = replace(a, old_stopped=True)
        self.assertEqual(next_step(a).action, "TRANSFER_AUTHORITY")
        self.assertEqual(next_step(a).target, "render_new")
    def test_no_replay_of_uncertain_operation(self):
        self.assertEqual(next_step(replace(self.o, unresolved_action=True)).action, "RECONCILE")
    def test_return_only_after_reset(self):
        a = replace(self.o, active="render_new", used=D("0"))
        self.assertEqual(next_step(a).action, "HOLD")
        a = replace(a, reset_verified=True, shared_state_verified=True)
        self.assertEqual(next_step(a).target, "railway")
    def test_unready_backup_does_not_stop_primary(self):
        self.assertEqual(next_step(replace(self.o, backup_ready=False)).action, "HOLD")

if __name__ == "__main__":
    unittest.main()
