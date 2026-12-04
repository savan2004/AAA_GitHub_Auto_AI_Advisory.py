import unittest
from datetime import datetime,timedelta,timezone
from msk_swing_replay_adapter import run_swing_replay

class SwingReplayAdapterTests(unittest.TestCase):
    def args(self):
        start=datetime(2025,1,1,tzinfo=timezone.utc)
        rows=[dict(at=start+timedelta(days=i),open=100,high=101,low=99,close=100,volume=1000)
              for i in range(202)]
        bench=[dict(at=r["at"],close=1000) for r in rows]
        return dict(symbol="FIXTURE",rows=rows,benchmark=bench,expected_sessions=[r["at"] for r in rows],
            as_of=rows[-1]["at"],verify_history=lambda *a:True,verify_benchmark=lambda *a:True,
            cost_bps=20,side="LONG",mode="conservative")

    def test_actual_rule_adapter_sees_prefix_and_requires_target(self):
        a=self.args();seen=[]
        def prep(bars,volume,bench):
            seen.append((len(bars),len(volume),len(bench)))
            return bars
        def evaluate(prepared,i,side):
            return {"score":8,"ltp":100,"lv":{"sl":90,"t1":120,"t2":None}},None
        result=run_swing_replay(**a,prepare=prep,evaluate=evaluate)
        self.assertEqual(seen,[(200,200,200),(201,201,201)])
        self.assertEqual(result["closed"],0)
        self.assertFalse(result["trade_authority"])

    def test_refuses_unverified_benchmark_and_stock(self):
        a=self.args()
        for field in ("verify_history","verify_benchmark"):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    run_swing_replay(**{**a,field:lambda *args:False},
                        prepare=lambda *a:None,evaluate=lambda *a:(None,None))

    def test_volume_and_dates_are_bound(self):
        a=self.args();seen=[]
        def verify(sym,rows,asof):
            seen.append(rows[0]["volume"])
            return True
        run_swing_replay(**{**a,"verify_history":verify},
            prepare=lambda *a:None,evaluate=lambda *a:(None,None))
        self.assertEqual(seen,[1000])
        a["benchmark"][0]["at"]=a["benchmark"][1]["at"]
        with self.assertRaises(ValueError):
            run_swing_replay(**a,prepare=lambda *a:None,evaluate=lambda *a:(None,None))

if __name__=="__main__":
    unittest.main()
