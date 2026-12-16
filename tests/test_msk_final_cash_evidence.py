import csv
import io
import unittest
import zipfile
from datetime import date
from msk_final_cash_evidence import rows_from_archive, liquidity_universe, official_daily_changes
from scripts.msk_central_500_evidence import ARCHIVES, ROSTERS
from unittest.mock import patch
from stocks_buzz_benchmark import parse_history, archive_close

DAY=date(2026,12,1)
def archive(n=1000, duplicate=False, wrong=False):
    text=io.StringIO()
    w=csv.writer(text)
    w.writerow(("TradDt","SctySrs","TckrSymb","ISIN","OpnPric","HghPric","LwPric","ClsPric","PrvsClsgPric","TtlTradgVol","TtlTrfVal"))
    for i in range(n):
        w.writerow(("2026-11-30" if wrong else DAY.isoformat(),"EQ",f"S{i:04d}",f"IN{i:010d}","100","110","95","105","100","1000",i+1))
    if duplicate:
        w.writerow((DAY.isoformat(),"EQ","S0999","IN0000000999","100","110","95","105","100","1000",1000))
    out=io.BytesIO()
    with zipfile.ZipFile(out,"w",zipfile.ZIP_DEFLATED) as z:z.writestr("fixture.csv",text.getvalue())
    return out.getvalue()

class FinalCashTest(unittest.TestCase):
    def test_exact_date_and_liquidity_ranking(self):
        raw=archive()
        result=liquidity_universe(DAY,get=lambda *_:raw)
        self.assertEqual(len(result["symbols"]),1000)
        self.assertEqual(result["symbols"][0],"S0999")
        self.assertEqual(result["delivery"],{})
        self.assertEqual(liquidity_universe(DAY,get=lambda *_:archive(750)),{})
        with self.assertRaises(ValueError):rows_from_archive(archive(wrong=True),DAY)
        self.assertNotIn("S0999",rows_from_archive(archive(duplicate=True),DAY))

    def test_liquidity_tries_next_official_mirror_after_partial_archive(self):
        calls = []
        def get(url, limit):
            calls.append(url)
            return archive(750) if len(calls) == 1 else archive()
        result = liquidity_universe(DAY, get=get)
        self.assertEqual(len(result["symbols"]), 1000)
        self.assertEqual(result["archive_url"], ARCHIVES[1].format(day="20261201"))
        self.assertEqual(len(calls), 2)

    def test_all_partial_mirrors_fail_closed(self):
        calls = []
        def get(url, limit):
            calls.append(url)
            return archive(750)
        self.assertEqual(liquidity_universe(DAY, get=get), {})
        self.assertEqual(len(calls), len(ARCHIVES))

    def test_scheduled_universe_continues_past_partial_provider(self):
        import universe
        partial = {"symbols": [f"S{i:04d}" for i in range(500)], "source": "partial"}
        full = {"symbols": [f"S{i:04d}" for i in range(1000)], "source": "full"}
        with patch.dict("os.environ", {"MSK_BUZZ_ALLOW_SECONDARY_EOD": "true"}), \
             patch.object(universe, "TARGET_SIZE", 1000), \
             patch.object(universe, "_cache", {"ts": 0, "data": None}), \
             patch.object(universe, "_from_final_archive", return_value=partial), \
             patch.object(universe, "_from_bhavcopy", return_value=full), \
             patch.object(universe, "_from_override") as legacy:
            result = universe.get_universe(force=True)
            self.assertEqual(len(result["symbols"]), 1000)
            self.assertEqual(result["source"], "full")
            legacy.assert_not_called()

    def test_scheduled_rejects_duplicate_static_and_cached_lists(self):
        import universe
        with patch.dict("os.environ", {"MSK_BUZZ_ALLOW_SECONDARY_EOD":"true"}), \
             patch.object(universe, "_cache", {"data":{"symbols":["OLD"]}, "ts":1e12}), \
             patch.object(universe, "_from_final_archive", return_value={"symbols":["DUP"]*1000}), \
             patch.object(universe, "_from_bhavcopy", return_value={"symbols":["EQ"]*900}), \
             patch.object(universe, "_from_builtin") as builtin:
            self.assertTrue(universe.get_universe()["degraded"])
            builtin.assert_not_called()

    def test_scheduled_bhavcopy_attempts_calendar_selected_sunday(self):
        import sys
        from types import SimpleNamespace
        from unittest.mock import Mock
        import universe
        sunday = date(2026, 11, 8)
        http = Mock()
        http.get.return_value.ok = False
        with patch.dict("os.environ", {"MSK_BUZZ_ALLOW_SECONDARY_EOD": "true"}), \
             patch.dict(sys.modules, {
                 "requests": SimpleNamespace(Session=lambda: http),
                 "stocks_buzz": SimpleNamespace(_last_completed_session=lambda: sunday),
             }):
            self.assertEqual(universe._from_bhavcopy(), {})
        http.get.assert_called_once_with(
            universe._BHAV_URL.format(d="08112026"), timeout=25)

    def test_daily_cohort_requires_official_roster_identity(self):
        text=io.StringIO()
        w=csv.writer(text)
        w.writerow(("Symbol","ISIN Code","Series","Company Name"))
        for i in range(500):
            w.writerow((f"S{i:04d}",f"IN{i:010d}" if i!=0 else "IN9999999999","EQ",f"Company {i}"))
        def get(url,limit):
            return text.getvalue().encode() if url in ROSTERS else archive()
        values=official_daily_changes([f"S{i:04d}" for i in range(500)],DAY,get=get)
        self.assertEqual(len(values),499)
        self.assertNotIn("S0000",values)
        self.assertEqual(values["S0001"],5.)
    def test_index_identity_and_exact_archive_date(self):
        raw="Index Name,Index Date,Closing Index Value\nNIFTY IT,01-12-2026,102\n"
        self.assertEqual(archive_close(raw,DAY,"Nifty IT"),102)
        with self.assertRaises(ValueError):archive_close(raw,DAY,"NIFTY 50")
        with self.assertRaises(ValueError):archive_close(raw,date(2026,11,30),"NIFTY IT")
