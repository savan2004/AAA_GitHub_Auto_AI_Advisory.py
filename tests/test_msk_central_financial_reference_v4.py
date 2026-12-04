import unittest
from datetime import date
from decimal import Decimal as D
from dataclasses import replace
from financial_reference_v4 import Fiscal, calculate, pe_fy

AS_OF=date(2026,11,27)

def fiscal(year, **values):
    return Fiscal('INE205A01025',date(year-1,4,1),date(year,3,31),date(year,5,1),
                  'consolidated','a'*64,{k:D(str(v)) for k,v in values.items()})

class FinanceTests(unittest.TestCase):
    def setUp(self):
        self.a=fiscal(2026,revenue=1200,parent_profit=120,ebit=200,parent_equity=600,total_equity=800,debt=400,assets=1500,current_liabilities=500,weighted_shares=60)
        self.b=fiscal(2025,revenue=1000,parent_profit=100,parent_equity=400,assets=1300,current_liabilities=300)
    def run_calc(self,a=None,b=None,**kw):
        return calculate(a or self.a,b or self.b,as_of=AS_OF,verify=kw.pop('verify',lambda f:True),**kw)
    def test_hand_calculated(self):
        self.assertEqual(self.run_calc(),{'eps_fy_inr':D(2),'roe_fy_pct':D(24),'roce_fy_pct':D(20),'debt_equity_fy_x':D('.5'),'revenue_growth_yoy_pct':D(20),'profit_growth_yoy_pct':D(20)})
    def test_missing_and_zero_denominator(self):
        a=replace(self.a,values={'parent_profit':D(120),'weighted_shares':D(0),'total_equity':D(0),'debt':D(10)})
        r=self.run_calc(a)
        self.assertEqual(r.pop('profit_growth_yoy_pct'),D(20))
        self.assertTrue(all(v is None for v in r.values()))
    def test_loss_and_negative_base(self):
        a=replace(self.a,values=self.a.values|{'parent_profit':D(-20)})
        b=replace(self.b,values=self.b.values|{'parent_profit':D(-10)})
        r=self.run_calc(a,b)
        self.assertIsNone(r['profit_growth_yoy_pct']); self.assertLess(r['roe_fy_pct'],0)
        self.assertIsNone(pe_fy(D(100),r['eps_fy_inr'],price_verified=True,same_share_basis=True))
    def test_lender(self):
        r=self.run_calc(lender=True)
        self.assertIsNone(r['roce_fy_pct']); self.assertIsNone(r['debt_equity_fy_x']); self.assertEqual(r['roe_fy_pct'],D(24))
    def test_identity_scope_basis_period(self):
        for b in (replace(self.b,isin='INE002A01018'),replace(self.b,scope='standalone'),replace(self.b,basis='b'*64),fiscal(2024,revenue=1000)):
            with self.assertRaises(ValueError): self.run_calc(b=b)
    def test_future_and_unverified(self):
        with self.assertRaises(ValueError): self.run_calc(replace(self.a,published=date(2026,12,1)))
        with self.assertRaises(ValueError): self.run_calc(verify=lambda f:1)
    def test_bad_values(self):
        for v in (D('NaN'),D('Infinity'),True,1.5):
            with self.assertRaises(ValueError): self.run_calc(replace(self.a,values={'revenue':v}))
    def test_pe_requires_evidence(self):
        self.assertEqual(pe_fy(D(100),D(2),price_verified=True,same_share_basis=True),D(50))
        self.assertIsNone(pe_fy(D(100),D(2),price_verified=True))
        self.assertIsNone(pe_fy(D(100),D(0),price_verified=True,same_share_basis=True))

if __name__=='__main__': unittest.main()
