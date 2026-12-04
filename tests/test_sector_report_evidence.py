import unittest
from datetime import date,datetime
from unittest.mock import Mock
import numpy as np
import pandas as pd
from sector_report_evidence import index_frame,equity_frame,verify_sector_history,recover_index_archive_tail
from portfolio_doctor_live import IST,expected_doctor_session

DAY=date(2026,12,3)
def frame():
    idx=pd.bdate_range(end=DAY,periods=100)
    c=np.linspace(80,100,100)
    return pd.DataFrame({"Open":c,"High":c+1,"Low":c-1,"Close":c,"Volume":1000},index=idx)
OFF={"Open":100,"High":101,"Low":99,"Close":100,"Volume":1000}
CSV="Index Name,Index Date,Closing Index Value\nNIFTY 50,03-12-2026,100\nNIFTY IT,03-12-2026,100\n"
INDICES=[("Nifty 50","^NSEI",None,"broad"),("Nifty IT","^CNXIT",None,"sector")]

class SectorEvidence(unittest.TestCase):
    def test_index_close_mismatch_missing_interior_and_stale(self):
        data=frame()
        self.assertIsNotNone(index_frame(data,DAY,100))
        self.assertIsNone(index_frame(data,DAY,101))
        self.assertIsNone(index_frame(data.iloc[:-1],DAY,100))
        data.iloc[40,data.columns.get_loc("Close")]=np.nan
        self.assertIsNone(index_frame(data,DAY,100))

    def test_equity_all_five_fields_and_valid_history(self):
        self.assertIsNotNone(equity_frame(frame(),DAY,OFF))
        for key in OFF:
            self.assertIsNone(equity_frame(frame(),DAY,dict(OFF,**{key:OFF[key]+1})))
        self.assertIsNone(equity_frame(frame(),DAY,None))

    def test_reader_no_archive_and_mismatched_rows_fail_closed(self):
        get=Mock(return_value={"GOOD.NS":OFF,"BAD.NS":dict(OFF,Close=110)})
        hist={"^NSEI":frame(),"^CNXIT":frame(),"GOOD":frame(),"BAD":frame()}
        verified=verify_sector_history(hist,INDICES,["GOOD","BAD"],DAY,get_index_archive=lambda d:CSV,get_cash=get)
        self.assertEqual(set(verified),{"^NSEI","^CNXIT","GOOD"})
        get.assert_called_once()
        with self.assertRaisesRegex(ValueError,"cash archive"):
            verify_sector_history(hist,INDICES,["GOOD"],DAY,get_index_archive=lambda d:CSV,get_cash=lambda *_:{})
        with self.assertRaisesRegex(ValueError,"Nifty 50"):
            verify_sector_history(hist,INDICES,["GOOD"],DAY,get_index_archive=lambda d:CSV.replace("NIFTY 50","OTHER"),get_cash=get)

    def test_exact_calendar_cutoff(self):
        self.assertEqual(expected_doctor_session(datetime(2026,12,3,16,30,tzinfo=IST)),date(2026,12,2))
        self.assertEqual(expected_doctor_session(datetime(2026,12,25,18,tzinfo=IST)),date(2026,12,24))


class IndexArchiveTailRecovery(unittest.TestCase):
    def setUp(self):
        from portfolio_doctor_live import previous_doctor_session
        self.prior=previous_doctor_session(DAY)
        self.data=frame()
        self.anchor=self.data.loc[pd.Timestamp(self.prior)]
        self.today={"Open":100.5,"High":103.0,"Low":99.0,"Close":102.0}
        self.archives={self.prior:self.csv(self.prior,self.anchor),
                       DAY:self.csv(DAY,self.today)}

    @staticmethod
    def csv(day,row):
        return ("Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value\n"
                +f"NIFTY 50,{day:%d-%m-%Y},{row['Open']},{row['High']},{row['Low']},{row['Close']}\n")

    def test_missing_and_rejected_latest_repaired_only_from_official_ohlc(self):
        for raw in (self.data.iloc[:-1],self.data):
            got=recover_index_archive_tail(raw,"NIFTY 50",DAY,self.archives.get)
            self.assertIsNotNone(got)
            self.assertEqual(got.iloc[-1].to_dict(),self.today)
            self.assertEqual(float(got.iloc[-2].Close),float(self.anchor.Close))
            self.assertEqual(got.index[-1].date(),DAY)

    def test_missing_or_wrong_overlap_and_close_only_archive_withheld(self):
        wrong=dict(self.anchor,High=float(self.anchor.High)+3)
        for archives in (
                {DAY:self.archives[DAY]},
                {self.prior:self.csv(self.prior,wrong),DAY:self.archives[DAY]},
                {self.prior:self.archives[self.prior],DAY:CSV},
                {self.prior:self.archives[self.prior],DAY:self.archives[DAY].replace("NIFTY 50","NIFTY IT")},
                {self.prior:self.archives[self.prior],DAY:self.archives[DAY]+self.archives[DAY].splitlines()[1]+"\n"}):
            self.assertIsNone(recover_index_archive_tail(self.data,"NIFTY 50",DAY,archives.get))

    def test_recovery_runs_before_broken_history_endpoint(self):
        endpoint=Mock(side_effect=AssertionError("must not call broken endpoint"))
        got=verify_sector_history({"^NSEI":self.data.iloc[:-1],"GOOD":frame()},
              INDICES[:1],["GOOD"],DAY,allow_recovery=True,
              get_index_archive=self.archives.get,get_cash=lambda *_:{"GOOD.NS":OFF},recover=endpoint)
        self.assertEqual(float(got["^NSEI"].Close.iloc[-1]),102)
        endpoint.assert_not_called()
