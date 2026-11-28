import unittest
from msk_central_technical_v4 import reference, assess, MIN_BARS

class IndicatorRecoveryTests(unittest.TestCase):
    def prices(self,n):
        c=[100.+i*.2+(i%7)*.1 for i in range(n)]
        return [v+1 for v in c],[v-1 for v in c],c
    def test_short_history_does_not_fabricate_sma200(self):
        h,l,c=self.prices(114)
        ref=reference(h,l,c)
        checks=assess(h,l,c,ref)
        self.assertEqual(checks["sma200"],"insufficient_bars")
        self.assertEqual(sum(v=="reference_match" for v in checks.values()),7)
        self.assertNotIn("sma200",ref)
    def test_mature_history_and_individual_disagreement(self):
        h,l,c=self.prices(247)
        ref=reference(h,l,c)
        self.assertEqual(set(ref),set(MIN_BARS))
        self.assertAlmostEqual(ref["sma200"],sum(c[-200:])/200)
        self.assertTrue(all(v=="reference_match" for v in assess(h,l,c,ref).values()))
        ref["rsi14"]=-1
        ref["ema20"]+=1
        ref.pop("atr14")
        result=assess(h,l,c,ref)
        self.assertEqual(result["rsi14"],"primary_unavailable")
        self.assertEqual(result["ema20"],"reference_mismatch")
        self.assertEqual(result["atr14"],"primary_unavailable")
        self.assertEqual(result["sma200"],"reference_match")
    def test_flat_prices_and_invalid_geometry(self):
        c=[100.]*200
        ref=reference(c,c,c)
        self.assertEqual(ref["rsi14"],50)
        self.assertNotIn("adx14",ref)
        self.assertEqual(assess(c,c,c,ref)["adx14"],"reference_unavailable")
        with self.assertRaises(ValueError):
            reference([99.]*200,c,c)
    def test_canonical_wilder_rsi_and_legacy_ema(self):
        c=list(range(100,160))
        h=[x+1 for x in c]; l=[x-1 for x in c]
        ref=reference(h,l,c)
        self.assertEqual(ref["rsi14"],100)
        self.assertEqual(ref["sma50"],134.5)
        self.assertAlmostEqual(ref["adx14"],100)
