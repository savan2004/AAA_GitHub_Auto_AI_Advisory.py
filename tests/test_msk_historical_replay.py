import unittest
from datetime import datetime,timedelta,timezone
from decimal import Decimal
from msk_historical_replay import replay,Plan

def rows():
    start=datetime(2026,1,1,tzinfo=timezone.utc)
    return [dict(at=start+timedelta(days=i),open=o,high=h,low=l,close=c)
            for i,(o,h,l,c) in enumerate([(100,102,98,100),(100,103,98,101),
                (100,121,89,110),(100,111,99,110),(100,121,99,120),(100,105,99,100)])]

LONG=dict(direction="LONG",entry=100,stop=90,target1=120,target2=130)
SHORT=dict(direction="SHORT",entry=100,stop=110,target1=80,target2=70)

def run(data=None,**kw):
    data=rows() if data is None else data
    args=dict(symbol="FIXTURE",rows=data,expected_sessions=[r["at"] for r in data],
        as_of=data[-1]["at"],signal=lambda prefix: LONG if len(prefix)==2 else None,
        verify_history=lambda *x: True,cost_bps=10,warmup=2,hold_bars=2)
    args.update(kw)
    return replay(**args)

class ReplayTests(unittest.TestCase):
    def test_same_bar_stop_before_target(self):
        result=run()
        self.assertEqual(result["closed"],1)
        self.assertEqual(result["losses"],1)
        self.assertEqual(result["trades"][0]["outcome"],"STOP")
        self.assertEqual(Decimal(result["trades"][0]["net_per_share"]),Decimal("-10.1"))
        self.assertEqual(result["publication_status"],"WITHHELD")

    def test_no_lookahead_next_open_and_cost(self):
        seen=[]
        data=rows()
        data[2].update(high=121,low=99,close=120)
        def signal(prefix):
            seen.append(tuple(b.at for b in prefix))
            return LONG if len(prefix)==2 else None
        result=run(data,signal=signal)
        self.assertEqual(seen[0],tuple(r["at"] for r in data[:2]))
        self.assertEqual(result["trades"][0]["entry_at"],data[2]["at"].isoformat())
        self.assertEqual(Decimal(result["trades"][0]["net_per_share"]),Decimal("19.9"))
        self.assertEqual(result["wins"],1)

    def test_short_and_gap_stop(self):
        data=rows()
        data[2].update(high=109,low=95,close=100)
        data[3].update(open=115,high=120,low=114,close=118)
        result=run(data,signal=lambda p: SHORT if len(p)==2 else None)
        self.assertEqual(result["trades"][0]["outcome"],"STOP_GAP")
        self.assertEqual(Decimal(result["trades"][0]["exit"]),115)

    def test_unfavorable_entry_gap_rejected(self):
        data=rows();data[2].update(open=115,high=125,low=110,close=120)
        result=run(data)
        self.assertEqual(result["rejected"],1)
        self.assertEqual(result["closed"],0)
        self.assertIsNone(result["win_rate_pct"])

    def test_invalid_plans_and_data(self):
        for bad in ({**LONG,"stop":110},{**LONG,"target1":105},{**LONG,"target2":True}):
            with self.assertRaises(ValueError): Plan.parse(bad)
        data=rows()
        with self.assertRaises(ValueError): run(data,expected_sessions=[r["at"] for r in data[:-1]])
        with self.assertRaises(ValueError): run(data,as_of=data[-2]["at"])
        with self.assertRaises(ValueError): run(data,verify_history=lambda *x: False)
        data[2]["high"]=float("nan")
        with self.assertRaises(ValueError): run(data)

    def test_unfinished_not_counted(self):
        data=rows();data[-1].update(high=103,low=98,close=101)
        result=run(data,signal=lambda p: LONG if len(p)==5 else None,hold_bars=10)
        self.assertEqual(result["unfinished"],1)
        self.assertEqual(result["closed"],0)

    def test_fixed_target2_policy(self):
        data=rows();data[2].update(high=121,low=98,close=120)
        data[3].update(open=120,high=131,low=115,close=130)
        result=run(data,target_policy="TARGET2")
        self.assertEqual(Decimal(result["trades"][0]["exit"]),130)
        self.assertEqual(result["target_policy"],"TARGET2")

if __name__=="__main__":
    unittest.main()
