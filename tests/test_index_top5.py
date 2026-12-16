import os
"""MSK index Top-5 regression — offline only, no real NSE/Telegram orders."""
import ast
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
import unittest
from unittest.mock import Mock, patch

import index_constituents as ic
import index_top5 as top5

ROOT = Path(__file__).resolve().parents[1]


def nse_csv(n):
    return ("Company Name,Industry,Symbol,Series,ISIN Code\n"
            + "".join(f"Example {i},Sector{i%4},TEST{i:03d},EQ,IN{i:010d}\n"
                      for i in range(n))).encode("utf-8")


class OfficialIndexMembershipTests(unittest.TestCase):
    def setUp(self):
        fallback=patch('scripts.msk_central_500_evidence.fetch',side_effect=OSError('offline fixture'))
        fallback.start()
        self.addCleanup(fallback.stop)

    def test_central_transport_recovery_exact_official_identity(self):
        with patch.object(ic.requests,'get',side_effect=ic.requests.HTTPError('403')), patch(
                'scripts.msk_central_500_evidence.fetch',return_value=nse_csv(100)) as fallback:
            symbols,industries=ic._official_csv(ic._NIFTY100_OFFICIAL_MIRROR,'conservative',exact_count=100)
            self.assertEqual(len(symbols),100)
            self.assertEqual(industries['TEST001'],'Sector1')
            fallback.assert_called_once_with(ic._NIFTY100_OFFICIAL_MIRROR,2_000_000)
        with patch.object(ic.requests,'get',side_effect=ic.requests.HTTPError('403')), patch(
                'scripts.msk_central_500_evidence.fetch',return_value=nse_csv(99)):
            with self.assertRaises(ValueError):
                ic._official_csv(ic._NIFTY100_OFFICIAL_MIRROR,'conservative',exact_count=100)

    def test_nse_csv_accepts_correct_counts_and_preserves_industry(self):
        for profile, count in (("conservative", 100), ("moderate", 100), ("aggressive", 100)):
            symbols, industries = ic.parse_constituents(nse_csv(count), profile)
            self.assertEqual(len(symbols), count)
            self.assertEqual(symbols[0], "TEST000")
            self.assertEqual(industries["TEST001"], "Sector1")

    def test_rejects_bogus_html_wrong_count_and_duplicate_symbols(self):
        for profile in ic.INDEXES:
            with self.assertRaises(ValueError):
                ic.parse_constituents(b"<html>NSE access denied</html>", profile)
            with self.assertRaises(ValueError):
                ic.parse_constituents(nse_csv(20), profile)
        duplicated = b"Symbol,Industry,Series\n" + b"TEST,Tech,EQ\n" * 100
        with self.assertRaises(ValueError):
            ic.parse_constituents(duplicated, "conservative")

    def test_fetches_and_caches_official_current_membership(self):
        response = Mock()
        response.content = nse_csv(100)
        response.raise_for_status.return_value = None
        with patch.object(ic, "_CACHE", {}), patch.object(ic.requests, "get", return_value=response) as get:
            res = ic.get_index_universe("moderate")
            self.assertEqual(len(res["symbols"]), 100)
            self.assertEqual(res["name"], "Nifty Midcap 100")
            self.assertIn("nsearchives.nseindia.com", get.call_args.args[0])
            self.assertTrue(get.call_args.args[0].endswith("ind_niftymidcap100list.csv"))
            again = ic.get_index_universe("moderate")
            self.assertTrue(again["cached"])
            self.assertEqual(get.call_count, 1)

    def test_nifty100_archive_recovers_after_mirror_http_errors(self):
        response = Mock()
        response.content = nse_csv(100)
        response.raise_for_status.return_value = None
        with patch.object(ic, "_CACHE", {}), patch.object(
                ic.requests, "get", side_effect=[
                    ic.requests.HTTPError("403"), ic.requests.HTTPError("403"), response]) as get:
            universe = ic.get_index_universe("conservative")
            self.assertEqual(len(universe["symbols"]), 100)
            self.assertEqual(universe["industries"]["TEST001"], "Sector1")
            self.assertEqual(get.call_count, 3)
            self.assertEqual(get.call_args_list[0].args[0], ic._NIFTY100_OFFICIAL_MIRROR)
            self.assertEqual(get.call_args.args[0], ic._HOSTS[1] + "ind_nifty100list.csv")
            self.assertTrue(ic.get_index_universe("conservative")["cached"])
            self.assertEqual(get.call_count, 3)

    def test_nifty100_mirror_wrong_count_fails_closed(self):
        response = Mock()
        response.content = nse_csv(99)
        response.raise_for_status.return_value = None
        with patch.object(ic, "_CACHE", {}), patch.object(
                ic.requests, "get", side_effect=[
                    ic.requests.HTTPError("403"), ic.requests.HTTPError("403"), response,
                    *[ic.requests.HTTPError("403") for _ in range(3)]]):
            with patch.object(ic,"_snapshot_path",return_value=None), self.assertRaises(RuntimeError):
                ic.get_index_universe("conservative")

    def test_exact_disjoint_components_recover_official_membership(self):
        first=Mock(content=nse_csv(50))
        second=Mock(content=nse_csv(50).replace(b"TEST",b"NEXT"))
        with patch.object(ic,"_CACHE",{}), patch.object(ic,"_snapshot_path",return_value=None), patch.object(
                ic.requests,"get",side_effect=[*[ic.requests.HTTPError("403") for _ in range(3)],first,second]):
            universe=ic.get_index_universe("conservative")
        self.assertEqual(len(set(universe["symbols"])),100)
        self.assertEqual(universe["industries"]["NEXT001"],"Sector1")
        self.assertEqual(universe["source"],"Official NSE Nifty 50 + Next 50")

    def test_same_day_snapshot_and_expired_or_duplicate_rejected(self):
        import tempfile
        import json
        from datetime import datetime,timedelta
        with tempfile.TemporaryDirectory() as tmp, patch.object(ic,"_CACHE",{}), patch.object(
                ic,"_snapshot_path",return_value=Path(tmp)/"members.json"):
            response=Mock(content=nse_csv(100))
            with patch.object(ic.requests,"get",return_value=response):
                original=ic.get_index_universe("conservative")
            with patch.object(ic,"_CACHE",{}), patch.object(ic.requests,"get",side_effect=ic.requests.HTTPError("403")):
                snapshot=ic.get_index_universe("conservative")
                self.assertEqual(snapshot["symbols"],original["symbols"])
                self.assertTrue(snapshot["cached"])
                path=ic._snapshot_path()
                value=json.loads(path.read_text())
                value["captured_at"]=(datetime.now(ic.IST)-timedelta(days=1)).isoformat()
                path.write_text(json.dumps(value))
                with self.assertRaises(RuntimeError):
                    ic.get_index_universe("conservative")
                value["captured_at"]=datetime.now(ic.IST).isoformat()
                value["symbols"][0]=value["symbols"][1]
                path.write_text(json.dumps(value))
                with self.assertRaises(RuntimeError):
                    ic.get_index_universe("conservative")

    def test_old_midcap150_constituents_cannot_be_accepted_as_midcap100(self):
        self.assertEqual(ic.INDEXES["moderate"]["count"], 100)
        self.assertEqual(ic.INDEXES["moderate"]["filename"],
                         "ind_niftymidcap100list.csv")
        with self.assertRaisesRegex(ValueError, "count outside expected range"):
            ic.parse_constituents(nse_csv(150), "moderate")

    def test_smallcap100_only_rejects_legacy_250_member_list(self):
        self.assertEqual(ic.INDEXES["aggressive"]["count"], 100)
        self.assertEqual(ic.INDEXES["aggressive"]["filename"],
                         "ind_niftysmallcap100list.csv")
        with self.assertRaisesRegex(ValueError, "count outside expected range"):
            ic.parse_constituents(nse_csv(250), "aggressive")
        response = Mock()
        response.content = nse_csv(100)
        response.raise_for_status.return_value = None
        with patch.object(ic, "_CACHE", {}), patch.object(
                ic.requests, "get", return_value=response) as get:
            universe = ic.get_index_universe("aggressive")
            self.assertEqual(len(universe["symbols"]), 100)
            self.assertEqual(universe["name"], "Nifty Smallcap 100")
            self.assertTrue(get.call_args.args[0].endswith(
                "ind_niftysmallcap100list.csv"))

    def test_no_arbitrary_fallback_when_index_unavailable(self):
        with patch.object(ic, "_CACHE", {}), patch.object(ic.requests, "get", side_effect=ic.requests.RequestException):
            with self.assertRaises(RuntimeError):
                ic.get_index_universe("aggressive")


class Top5ScoringTests(unittest.TestCase):
    def test_rank_top_five_diversified_and_no_forced_picks(self):
        rows = [dict(sym=f"X{i}", score=100-i, sector="Tech" if i < 5 else "Bank",
                     volx=1.4) for i in range(10)]
        selected = top5._select_top_five(rows)
        self.assertEqual(len(selected), 4)  # Two Tech and two Bank, not forced.
        self.assertEqual([x["sym"] for x in selected], ["X0", "X1", "X5", "X6"])

    def test_low_coverage_withholds_rankings(self):
        universe = {"symbols": tuple(f"S{i}" for i in range(100)), "cap": "Large Cap",
                    "name": "Nifty 100", "source": "Official NSE constituent CSV",
                    "asof": "29 Oct 2026", "industries": {}}
        out = top5._format_index_result("conservative", universe, [], 20)
        self.assertIn("Insufficient price coverage", out)
        self.assertNotIn("1. S", out)
        self.assertIn("No stock suggestions", out)

    def test_format_five_never_six_and_carries_index_name(self):
        universe = {"symbols": tuple(f"S{i}" for i in range(100)), "cap": "Large Cap",
                    "name": "Nifty 100", "source": "Official NSE constituent CSV",
                    "asof": "29 Oct 2026", "industries": {}}
        rows = [dict(sym=f"SYM{i}", sector=f"Industry{i%4}", score=100-i,
                     tech_score=90-i, overall_score=89-i, fund_score=80-i,
                     fund_status="VALIDATED", signal="WAIT", risk_pct=6.67,
                     risk_label="MEDIUM", roe=16.5, pe=21.0,
                     de=.25, pb=None, fin=False, profit_growth=17.0,
                     sales_growth=12.0, quarter="2026-06-30",
                     ltp=150, chg=1.2, rsi=60, adx=23.5, entry=150, sl=140, t1=170,
                     t2=180, rr1=2.0, asof="2026-10-28") for i in range(12)]
        out = top5._format_index_result("conservative", universe, rows, 97)
        self.assertIn("Nifty 100", out)
        self.assertIn("5/5 ranked", out)
        self.assertEqual(out.count("📘 ROE"), 5)
        self.assertEqual(out.count("R:R 1:2"), 5)
        self.assertEqual(out.count("1:3"), 5)
        self.assertEqual(out.count("🎯 Trigger ₹"), 5)
        self.assertNotIn("SYM5", out)

    def test_full_index_data_not_fixed_20_stock_seed(self):
        histories = {"TEST000": Mock(empty=False)}
        universe = {"symbols": tuple(f"TEST{i:03d}" for i in range(100)),
                    "cap": "Small Cap", "name": "Nifty Smallcap 100",
                    "source": "Official NSE constituent CSV", "industries": {},
                    "asof": "29 Oct 2026"}
        with patch.object(top5, "get_index_universe", return_value=universe), patch(
                "market_data.bulk_history", return_value=histories) as bulk, patch.object(
                top5, "technical_candidate", return_value=None) as ev:
            out = top5._build_index_top5("aggressive")
        self.assertEqual(len(bulk.call_args.args[0]), 100)
        self.assertEqual(bulk.call_args.kwargs["chunk_size"], 50)
        self.assertIn("Insufficient price coverage", out)
        ev.assert_called_once()

    def test_legacy_and_new_menu_buttons_route_to_same_index_scans(self):
        source = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn('"🏦 Large Cap Top 5"', source)
        self.assertIn('"⚖️ Mid Cap Top 5"', source)
        self.assertIn('"🚀 Small Cap Top 5"', source)
        self.assertIn('"🏦 Conservative": "conservative"', source)
        self.assertIn('"⚖️ Moderate": "moderate"', source)
        self.assertIn('"🚀 Aggressive": "aggressive"', source)
        self.assertIn('executor.submit(deliver_daily_reports, m.chat.id, (profile,))', source)


class ResultDeliveryTests(unittest.TestCase):
    def test_top5_stops_after_unconfirmed_delivery(self):
        render = unittest.mock.Mock(return_value="verified report")
        send = unittest.mock.Mock(return_value=None)
        logger = unittest.mock.Mock()
        deliver = self.load_handler(
            "deliver_daily_reports", render_latest_profile=render,
            safe_send=send, logger=logger)
        deliver(101, ("conservative", "moderate", "aggressive"))
        render.assert_called_once_with("conservative")
        send.assert_called_once_with(101, "verified report")

    def test_top5_logs_known_evidence_failure_and_sends_one_pending_reply(self):
        render = unittest.mock.Mock(
            side_effect=ValueError("no_current_completed_market_session"))
        send = unittest.mock.Mock()
        logger = unittest.mock.Mock()
        deliver = self.load_handler(
            "deliver_daily_reports", render_latest_profile=render,
            safe_send=send, logger=logger)
        deliver(101, ("conservative", "moderate"))
        logger.warning.assert_called_once_with(
            "MSK_DAILY_REPORT_WITHHELD segment=%s reason=%s",
            "conservative", "no_current_completed_market_session")
        self.assertEqual(send.call_count, 1)
        self.assertIn("VERIFIED REPORT PENDING", send.call_args.args[1])

    def test_buzz_keyboard_arrives_without_extra_message(self):
        send = unittest.mock.Mock(return_value=object())
        buzz = unittest.mock.Mock()
        buzz.format_buzz.return_value = ["verified report"]
        keyboard = object()
        deliver = self.load_handler(
            "_deliver_buzz", stocks_buzz=buzz, _buzz_keyboard=lambda _: keyboard,
            safe_send=send, logger=unittest.mock.Mock())
        deliver(101, {})
        send.assert_called_once_with(101, "verified report", reply_markup=keyboard)

    def test_buzz_stops_without_followup_after_unconfirmed_delivery(self):
        send = unittest.mock.Mock(return_value=None)
        buzz = unittest.mock.Mock()
        buzz.format_buzz.return_value = ["first report part", "second report part"]
        deliver = self.load_handler(
            "_deliver_buzz", stocks_buzz=buzz, _buzz_keyboard=lambda _: object(),
            safe_send=send, logger=unittest.mock.Mock())
        deliver(101, {})
        send.assert_called_once_with(101, "first report part", reply_markup=None)

    @staticmethod
    def load_handler(name, **namespace):
        from pathlib import Path

        path = Path(__file__).resolve().parents[1] / "main.py"
        module = ast.parse(path.read_text(encoding="utf-8"))
        handler = next(node for node in module.body
                       if isinstance(node, ast.FunctionDef) and node.name == name)
        subset = ast.Module(body=[handler], type_ignores=[])
        exec(compile(subset, str(path), "exec"), namespace)
        return namespace[name]

    def test_one_background_job_sends_once_to_each_waiting_chat(self):
        started = threading.Event()
        release = threading.Event()
        deliveries = []
        def calculate(profile):
            started.set()
            self.assertTrue(release.wait(timeout=2))
            return "📊 synthetic cached result"
        # This suite explicitly exercises the opt-in legacy background path;
        # normal bot commands now read the durable five-stock report.
        with patch.dict(os.environ, {"MSK_INDEX_PREPARED_ONLY": "0"}), \
             ThreadPoolExecutor(max_workers=1) as pool, patch.object(
                top5, "_POOL", pool), patch.object(top5, "_PENDING", {}), patch.object(
                top5, "_WAITERS", {}), patch.object(top5, "_RESULTS", {}), patch.object(
                top5, "_build_index_top5", side_effect=calculate):
            ack1 = top5.request_index_top5("moderate", 101, lambda cid, msg: deliveries.append((cid, msg)))
            self.assertTrue(started.wait(1))
            ack2 = top5.request_index_top5("moderate", 202, lambda cid, msg: deliveries.append((cid, msg)))
            self.assertIn("scanning full", ack1)
            self.assertIn("already running", ack2)
            release.set()
            pool.shutdown(wait=True)
            self.assertEqual(sorted(cid for cid, _ in deliveries), [101, 202])
            cached = top5.request_index_top5("moderate", 303, lambda *a: None)
            self.assertIn("Cached recent index scan", cached)





class DynamicRiskRewardTests(unittest.TestCase):
    def test_risk_reward_uses_actual_entry_stop_and_targets(self):
        universe = {"symbols": tuple(f"S{i}" for i in range(100)), "cap": "Large Cap",
                    "name": "Nifty 100", "source": "Official NSE constituent CSV",
                    "asof": "27 Nov 2026", "industries": {}}
        rows = [dict(sym=f"SYM{i}", sector=f"Industry{i%4}", score=100-i,
                     tech_score=90-i, overall_score=89-i, fund_score=80-i,
                     fund_status="VALIDATED", signal="WAIT", risk_pct=6.67,
                     risk_label="MEDIUM", roe=16.5, pe=21.0,
                     de=.25, pb=None, fin=False, profit_growth=17.0,
                     sales_growth=12.0, quarter="2026-06-30",
                     ltp=150, chg=1.2, rsi=60, adx=23.5, entry=150, sl=140,
                     t1=165, t2=175, rr1=1.5, asof="2026-11-26") for i in range(12)]
        out = top5._format_index_result("conservative", universe, rows, 100)
        self.assertIn("R:R 1:1.5", out)
        self.assertIn("(1:2.5)", out)
        self.assertNotIn("(R:R 1:2) | T2", out)


if __name__ == "__main__":
    unittest.main()
