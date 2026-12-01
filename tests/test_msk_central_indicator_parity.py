"""Synthetic independent-reference parity tests, not market evidence."""
import unittest
import pandas as pd
from msk_indicator_math import directional_series
from msk_central_technical_v4 import reference,assess

class TestIndicatorParity(unittest.TestCase):
    def test_actual_wilder_matches_scalar_on_nonuniform_series(self):
        c=pd.Series([100+i*.12+((i*13)%23)-11 for i in range(246)])
        h=c+pd.Series([1+(i%9)/3 for i in range(len(c))])
        l=c-pd.Series([.5+(i%5)/2 for i in range(len(c))])
        for n in (28,60,114,200,246):
            a,d,_,_=directional_series(h.iloc[:n],l.iloc[:n],c.iloc[:n])
            r=reference(h.iloc[:n],l.iloc[:n],c.iloc[:n])
            self.assertAlmostEqual(a.iloc[-1],r["atr14"],places=10)
            self.assertAlmostEqual(d.iloc[-1],r["adx14"],places=10)
    def test_flat_zero_matches(self):
        c=pd.Series([100.]*60)
        a,d,_,_=directional_series(c,c,c)
        self.assertEqual(a.iloc[-1],0)
        self.assertEqual(d.iloc[-1],0)
        self.assertEqual(assess(c,c,c,{"atr14":a.iloc[-1],"adx14":d.iloc[-1]})["adx14"],"reference_match")
