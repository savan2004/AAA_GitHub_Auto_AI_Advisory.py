import unittest
from decimal import Decimal as D
from msk_failover_policy import decide

class FailoverTests(unittest.TestCase):
    def check(self, expected, **kwargs):
        args = dict(active="railway", used=D("0.79"), allowance=D("1"),
                    credit_fresh=True, railway_failed=False, render_ready=True,
                    reset_verified=False, railway_ready=True)
        args.update(kwargs)
        self.assertEqual(decide(**args).target, expected)

    def test_below_threshold(self):
        self.check("railway")
    def test_threshold(self):
        self.check("render", used=D("0.8"))
    def test_outage(self):
        self.check("render", railway_failed=True)
    def test_unready_backup(self):
        self.check("none", used=D("0.8"), render_ready=False)
    def test_unknown_credit(self):
        self.check("none", credit_fresh=False)
    def test_no_early_return(self):
        self.check("render", active="render")
    def test_verified_reset(self):
        self.check("railway", active="render", reset_verified=True, used=D("0"))
    def test_invalid_credit(self):
        self.check("none", used=D("NaN"))
    def test_reset_without_primary(self):
        self.check("render", active="render", reset_verified=True, railway_ready=False)
