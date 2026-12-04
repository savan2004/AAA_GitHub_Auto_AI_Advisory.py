"""Independent numerical references; synthetic completed-bar fixtures only."""
import math
import unittest
import numpy as np
import pandas as pd
from msk_indicator_math import (ema,macd,wilder,true_range,atr_series,directional_series,
    bollinger,confirmed_swing_levels,cluster_levels)
from msk_core_data_guard import wilder_rsi_values


def reference_wilder(values,n):
    result=[math.nan]*(n-1)
    state=sum(values[:n])/n
    result.append(state)
    for x in values[n:]:
        state=(state*(n-1)+x)/n
        result.append(state)
    return result


class IndicatorReferenceTests(unittest.TestCase):
    def test_wilder_seed_and_restart(self):
        s=pd.Series([2,4,9,3,6,np.nan,5,7,9,12])
        r=wilder(s,3)
        self.assertTrue(r.iloc[:2].isna().all())
        self.assertAlmostEqual(r.iloc[2],5)
        self.assertAlmostEqual(r.iloc[3],13/3)
        self.assertTrue(r.iloc[5:8].isna().all())
        self.assertAlmostEqual(r.iloc[8],7)
        self.assertAlmostEqual(r.iloc[9],26/3)

    def test_ema_macd_independent_recurrence(self):
        x=[10,11,9,15,13,20,18]
        def ref(xs,n):
            result=[xs[0]]
            for v in xs[1:]: result.append(result[-1]+2/(n+1)*(v-result[-1]))
            return np.array(result)
        prices=pd.Series(x)
        np.testing.assert_allclose(ema(prices,3),ref(x,3))
        line=ref(x,2)-ref(x,4); sig=ref(line,3)
        for actual,expected in zip(macd(prices,2,4,3),(line,sig,line-sig)):
            np.testing.assert_allclose(actual,expected,atol=1e-12)
        g=ema(pd.Series([10,12,np.nan,20,22]),3,min_periods=2)
        self.assertTrue(g.iloc[[0,2,3]].isna().all())
        self.assertEqual(g.iloc[-1],21)

    def test_atr_gap_and_initial_mean(self):
        h=pd.Series([11,14,13,18,16]); l=pd.Series([9,12,8,16,14]); c=pd.Series([10,13,9,17,15])
        tr=[2,4,5,9,3]
        np.testing.assert_allclose(true_range(h,l,c),tr)
        np.testing.assert_allclose(atr_series(h,l,c,3),reference_wilder(tr,3),equal_nan=True)

    def test_adx_independent_directional_reference(self):
        h=pd.Series([11,14,13,18,16,19,17,20,18,21,23,20,22])
        l=pd.Series([9,12,8,16,14,17,13,18,14,19,20,16,19])
        c=(h+l)/2;n=3
        tr=[];plus=[];minus=[]
        for i in range(1,len(h)):
            tr.append(max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1])))
            u=h[i]-h[i-1];d=l[i-1]-l[i]
            plus.append(u if u>d and u>0 else 0)
            minus.append(d if d>u and d>0 else 0)
        den=np.array(reference_wilder(tr,n))[n-1:]
        p=100*np.array(reference_wilder(plus,n))[n-1:]/den
        m=100*np.array(reference_wilder(minus,n))[n-1:]/den
        dx=100*abs(p-m)/(p+m)
        _,adx,pdi,mdi=directional_series(h,l,c,n)
        self.assertTrue(adx.iloc[:2*n-1].isna().all())
        np.testing.assert_allclose(pdi.iloc[n:],p)
        np.testing.assert_allclose(mdi.iloc[n:],m)
        np.testing.assert_allclose(adx.iloc[n:],reference_wilder(dx,n),equal_nan=True)

    def test_flat_and_invalid_bars(self):
        flat=pd.Series([100.]*40)
        a,d,p,m=directional_series(flat,flat,flat)
        self.assertEqual((a.iloc[-1],d.iloc[-1],p.iloc[-1],m.iloc[-1]),(0,0,0,0))
        bad=flat.copy();bad.iloc[-1]=np.nan
        self.assertTrue(np.isnan(atr_series(flat,flat,bad).iloc[-1]))
        bad.iloc[-1]=110
        self.assertTrue(np.isnan(atr_series(flat,flat,bad).iloc[-1]))
        with self.assertRaises(ValueError): atr_series(flat,flat.iloc[1:],flat)

    def test_rsi_and_bollinger_reference(self):
        self.assertAlmostEqual(wilder_rsi_values([10,12,11,14],3)[-1],100*5/6)
        self.assertEqual(wilder_rsi_values([10]*15)[-1],50)
        self.assertIsNone(wilder_rsi_values([10]*15+[None,11])[-1])
        middle,upper,lower=bollinger(pd.Series([1,2,3,4,5]),5)
        self.assertAlmostEqual(middle.iloc[-1],3)
        self.assertAlmostEqual(upper.iloc[-1],3+2*math.sqrt(2))
        self.assertAlmostEqual(lower.iloc[-1],3-2*math.sqrt(2))

    def test_confirmed_pivots_exclude_incomplete_and_invalid_windows(self):
        h=pd.Series([10,12,15,12,11,16,20]);l=pd.Series([8,9,10,7,8,10,12])
        self.assertEqual(confirmed_swing_levels(h,l,window=1),([15.0],[7.0]))
        bad=h.copy();bad.iloc[3]=np.nan
        self.assertEqual(confirmed_swing_levels(bad,l,window=1),([],[]))
        self.assertEqual(cluster_levels([100,101,200,0,float("nan"),-5]),[100.5,200])
        plateau=pd.Series([10,15,15,15,10]);low=plateau-2
        self.assertEqual(confirmed_swing_levels(plateau,low,window=1)[0],[15])

if __name__=="__main__":
    unittest.main()
