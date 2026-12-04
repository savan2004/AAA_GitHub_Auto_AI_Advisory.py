"""Offline synthetic evidence only; no real investment claims."""
import unittest
from datetime import date
from decimal import Decimal
from calendar import monthrange
from msk_asset_comparison import ComparisonRefused
from msk_asset_research import (SCHEMES, parse_amfi, normalize, reconcile_gold,
                                tax_reference, expert_and_strategy)

AS_OF = date(2026,11,30)

def fixture():
    end = AS_OF.year*12+AS_OF.month-1
    out = {}
    for kind,(code,_,_) in SCHEMES.items():
        lines = ["instrument_id,date,price_inr"]
        for m in range(end-121,end):
            y,mo=m//12,m%12+1
            lines.append(f"{code},{date(y,mo,monthrange(y,mo)[1])},100")
        raw="\n".join(lines)
        basis="already_adjusted" if kind=="gold_etf" else "unchanged"
        out[kind]={"entry_cost":0,"exit_cost":0,
                   "primary":{"text":raw,"format":"csv","unit_basis":basis,"url":"https://a.example/export"},
                   "secondary":{"text":raw,"format":"csv","unit_basis":basis,"url":"https://b.example/export"}}
    return out

class ResearchTest(unittest.TestCase):
    def test_amfi(self):
        self.assertEqual(parse_amfi("113049;X;-;Name;50.1;31-Oct-2025","gold_etf"),
                         {date(2025,10,31):Decimal("50.1")})
        with self.assertRaises(ComparisonRefused):
            parse_amfi("119132;X;-;Name;50.1;31-Oct-2025","gold_etf")

    def test_split(self):
        old,new=date(2021,1,29),date(2021,2,26)
        self.assertEqual(normalize("gold_etf",{old:Decimal(5000),new:Decimal(50)},
                                  "raw_pre2021_split"),{old:Decimal(50),new:Decimal(50)})

    def test_reconcile_and_advisory(self):
        report=reconcile_gold(fixture(),as_of=AS_OF)
        self.assertFalse(report["release_allowed"])
        self.assertEqual(len(report["evidence"]["gold_etf"]["primary"]["sha256"]),64)
        result=expert_and_strategy(report,as_of=AS_OF,goal="monthly",
                                   fof_sip_available=True,etf_available=True,wants_demat=True,
                                   eligibility_evidence="https://a.example/notice")
        self.assertEqual(result["strategy_builder"]["preferred"],"gold_fof")
        self.assertFalse(result["release_allowed"])
        self.assertEqual(result["expert_advisory"]["gold_etf"]["tax"]["long_term_holding_months_strictly_more_than"],12)

    def test_mismatch(self):
        data=fixture()
        data["gold_fof"]["secondary"]["text"]=data["gold_fof"]["secondary"]["text"].replace(",100",",101")
        with self.assertRaises(ComparisonRefused):
            reconcile_gold(data,as_of=AS_OF)

    def test_missing_date(self):
        data=fixture()
        e=data["physical_gold"]["primary"]
        e["text"]="\n".join(e["text"].splitlines()[:-1])
        with self.assertRaises(ComparisonRefused):
            reconcile_gold(data,as_of=AS_OF)

    def test_tax_expiration(self):
        with self.assertRaises(ComparisonRefused):
            tax_reference("gold_fof",as_of=date(2027,4,1))

if __name__=="__main__":
    unittest.main()
