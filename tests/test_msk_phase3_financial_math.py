"""Phase 3 deterministic financial calculations, no market data or network."""
import math
import unittest
from research_data import cagr,series_cagr,consecutive_statement_rows
from research_engine import _de_ratio,compute_fundamentals

class FinancialMathContract(unittest.TestCase):
    def test_debt_equity_is_already_normalized(self):
        for value in (0,0.12,1.25,8,8.01,12,125):
            self.assertEqual(_de_ratio({"de":value},None),value)
        self.assertEqual(_de_ratio({"de":0.12},{"borrowings":1200,"networth":100}),12)
        self.assertEqual(_de_ratio({"de":2},{"borrowings":0,"networth":100}),0)
        for value in (-1,True,float("nan"),float("inf"),None):
            self.assertIsNone(_de_ratio({"de":value},None))
        for equity in (0,-10,float("nan"),float("inf"),True):
            self.assertIsNone(_de_ratio({"de":0.12},{"borrowings":100,"networth":equity}))

    def test_cagr_independent_compounding_examples(self):
        self.assertAlmostEqual(cagr(100,133.1,3),10,places=9)
        self.assertAlmostEqual(cagr(100,72.9,3),-10,places=9)
        self.assertAlmostEqual(cagr(100,100,5),0,places=9)
        for args in ((0,100,1),(100,-1,1),(100,120,0),(True,120,1),
                     (100,float("inf"),1),(float("nan"),120,1),(100,120,float("nan"))):
            self.assertIsNone(cagr(*args))

    def test_annual_cagr_refuses_gaps_duplicates_and_ttm(self):
        rows=[{"label":f"Mar {2023+i}","revenue":v} for i,v in enumerate((100,110,121,133.1))]
        self.assertAlmostEqual(series_cagr(rows,"revenue",3),10,places=9)
        for label in ("Mar 2023","Mar 2025","TTM","Sep 2024"):
            bad=[dict(r) for r in rows];bad[1]["label"]=label
            self.assertIsNone(series_cagr(bad,"revenue",3))
        self.assertIsNone(series_cagr(rows+[{"label":"TTM","revenue":160}],"revenue",3))

    def test_quarter_comparisons_require_exact_fiscal_spacing(self):
        rows=[{"label":label,"revenue":rev,"net_profit":10} for label,rev in
            zip(("Sep 2025","Dec 2025","Mar 2026","Jun 2026","Sep 2026"),(100,105,110,120,130))]
        self.assertIsNotNone(consecutive_statement_rows(rows,4,3))
        result=compute_fundamentals({},{"quarters":rows},{},[],"Industrial",100)
        self.assertEqual(result["q_rev_yoy"],30.0)
        self.assertEqual(result["q_rev_qoq"],8.3)
        missing=rows[:2]+[dict(rows[2],label="Feb 2026")]+rows[3:]
        result=compute_fundamentals({},{"quarters":missing},{},[],"Industrial",100)
        self.assertIsNone(result["q_rev_yoy"])
        self.assertEqual(result["q_rev_qoq"],8.3)
        missing=rows[:-2]+[dict(rows[-2],label="May 2026"),rows[-1]]
        result=compute_fundamentals({},{"quarters":missing},{},[],"Industrial",100)
        self.assertIsNone(result["q_rev_qoq"])
        self.assertIsNone(result["q_rev_yoy"])


    def test_valuation_uses_finite_positive_peer_multiple_and_valid_price(self):
        fund={"roe":12.5,"eps":10,"pe":20,"pb":2,"fwd_pe":18}
        peers=[{"pe":10,"roe":10},{"pe":30,"roe":20},{"pe":float("inf"),"roe":float("nan")}]
        fv=compute_fundamentals(fund,{}, {},peers,"Industrial",200)
        self.assertEqual(fv["roe"],12.5)
        self.assertEqual(fv["peer_pe"],20)
        self.assertEqual(fv["peer_roe"],15)
        self.assertEqual(fv["earn_yield"],5)
        self.assertEqual(fv["implied_peer_value"],200)
        self.assertIsNone(compute_fundamentals(fund,{}, {},peers,"Industrial",0)["implied_peer_value"])
        invalid=compute_fundamentals({"roe":True,"eps":float("inf"),"pe":0,"pb":-1,"fwd_pe":float("nan")},None,{},[],None,100)
        for key in ("roe","eps","pe","pb","fwd_pe","earn_yield"):
            self.assertIsNone(invalid[key])

    def test_roce_preserves_zero_and_negative_but_rejects_nonfinite(self):
        for value,expected in ((0,0),(-5,-5),(24.2,24.2),(float("inf"),None),(True,None)):
            fv=compute_fundamentals({},{"years":[{"label":"Mar 2026","roce":value}]},{},[],"Industrial",100)
            self.assertEqual(fv["roce"],expected)

    def test_risk_rejects_corrupt_prices_and_does_not_fill_gaps(self):
        import pandas as pd
        from research_engine import compute_risk,_risk_score
        days=pd.bdate_range("2025-01-01",periods=80)
        frame=pd.DataFrame({"Close":[100.0]*80},index=days)
        result=compute_risk(frame,frame)
        self.assertEqual(result["ann_vol"],0)
        self.assertEqual(result["max_dd"],0)
        self.assertIsNone(result["beta"])
        self.assertEqual(_risk_score({},{"ann_vol":0}),90)
        for invalid in (0,-1,float("nan"),float("inf"),True):
            bad=frame.astype(object);bad.iloc[10,0]=invalid
            self.assertEqual(compute_risk(bad,None),{"level":"N/A"})
        self.assertEqual(compute_risk(frame.iloc[::-1],None),{"level":"N/A"})

    def test_beta_uses_identical_return_intervals(self):
        import pandas as pd
        import numpy as np
        from research_engine import compute_risk
        dates=pd.bdate_range("2025-01-01",periods=85)
        returns=np.array([0.01 if i%2 else -0.006 for i in range(84)])
        benchmark=pd.DataFrame({"Close":100*np.r_[1,np.cumprod(1+returns)]},index=dates)
        stock=pd.DataFrame({"Close":100*np.r_[1,np.cumprod(1+2*returns)]},index=dates)
        result=compute_risk(stock,benchmark)
        self.assertEqual(result["beta"],2)
        self.assertEqual(result["corr"],1)
        missing=stock.drop(dates[30])
        result=compute_risk(missing,benchmark)
        self.assertEqual(result["beta"],2)
        self.assertEqual(result["corr"],1)

if __name__=="__main__":
    unittest.main()
