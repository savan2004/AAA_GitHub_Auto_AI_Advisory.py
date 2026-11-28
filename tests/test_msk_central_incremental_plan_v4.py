import unittest
from datetime import date
from dataclasses import replace
from incremental_plan_v4 import Receipt, plan

DAY = date(2026, 11, 27)
OLD = date(2026, 11, 26)
BASIS = 'a' * 64
ROSTER = {'AAA': 'INE000A01011', 'BBB': 'INE000B01012'}
R = Receipt('AAA', ROSTER['AAA'], DAY, BASIS, 'b' * 64)


class PlanTests(unittest.TestCase):
    def run_plan(self, receipts=(), **kwargs):
        options = dict(basis=BASIS, verify=lambda r: True)
        options.update(kwargs)
        return list(plan(ROSTER, [DAY], receipts, **options))

    def test_exact_reuse_and_dedup(self):
        self.assertEqual(self.run_plan([R, R]), [(DAY, ('BBB',))])
        self.assertEqual(self.run_plan([R, replace(R, symbol='BBB', isin=ROSTER['BBB'])]), [])

    def test_wrong_identity_date_or_basis(self):
        for r in (replace(R, isin=ROSTER['BBB']), replace(R, session=OLD), replace(R, basis='c'*64)):
            self.assertEqual(self.run_plan([r]), [(DAY, ('AAA', 'BBB'))])

    def test_conflict_requires_recollection(self):
        self.assertEqual(self.run_plan([R, replace(R, digest='c'*64)]), [(DAY, ('AAA', 'BBB'))])

    def test_unverified_never_reused(self):
        self.assertEqual(self.run_plan([R], verify=lambda r: 1), [(DAY, ('AAA', 'BBB'))])
        self.assertEqual(self.run_plan([R], verify=lambda r: False), [(DAY, ('AAA', 'BBB'))])

    def test_bounded_batches_and_calendar(self):
        self.assertEqual(self.run_plan(batch_size=1), [(DAY, ('AAA',)), (DAY, ('BBB',))])
        with self.assertRaises(ValueError): self.run_plan(batch_size=51)
        with self.assertRaises(ValueError): list(plan(ROSTER, [DAY, OLD], [], basis=BASIS, verify=lambda r: True))

    def test_old_session_cannot_cover_new_session(self):
        result = list(plan(ROSTER, [OLD, DAY], [replace(R, session=OLD)], basis=BASIS, verify=lambda r: True))
        self.assertEqual(result, [(OLD, ('BBB',)), (DAY, ('AAA', 'BBB'))])


if __name__ == '__main__': unittest.main()
