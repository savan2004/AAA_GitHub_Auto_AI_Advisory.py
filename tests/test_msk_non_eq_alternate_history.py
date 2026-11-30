import unittest
from datetime import date
from unittest.mock import Mock
import pandas as pd
from scripts.msk_central_non_eq_recovery import choose_matched_history

DAY=date(2026,11,27)
VALUES=dict(Open=100,High=102,Low=98,Close=101,Volume=1000)

def frame():
    return pd.DataFrame([VALUES]*80,index=pd.bdate_range(end=DAY,periods=80))

class NonEQAlternateTests(unittest.TestCase):
    def test_exact_match_reuses_primary_without_network(self):
        alternate=Mock()
        good,source=choose_matched_history("FIXTURE",DAY,VALUES,frame(),alternates=alternate)
        self.assertEqual(source,"bulk_raw")
        self.assertEqual(len(good),80)
        alternate.assert_not_called()

    def test_alternate_after_missing_primary(self):
        wrong=frame(); wrong.iloc[-1,wrong.columns.get_loc("Volume")]=999
        one=Mock(return_value=wrong); two=Mock(return_value=frame())
        good,source=choose_matched_history("FIXTURE",DAY,VALUES,None,
            alternates=lambda *a:(("first",one),("second",two)))
        self.assertEqual(source,"second")
        self.assertEqual(len(good),80)
        one.assert_called_once();two.assert_called_once()

    def test_no_wrong_session_or_wrong_volume_promotion(self):
        wrong=frame();wrong.iloc[-1,wrong.columns.get_loc("Volume")]=999
        self.assertEqual(choose_matched_history("FIXTURE",DAY,VALUES,None,
            alternates=lambda *a:(("stale",lambda:frame().iloc[:-1]),("wrong",lambda:wrong))),(None,None))

if __name__=="__main__":
    unittest.main()
