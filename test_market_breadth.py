"""Offline breadth regression tests; no live market calls."""
import io
import threading
import time
import sys
import zipfile
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from types import SimpleNamespace
import numpy as np
import pandas as pd
from market_breadth import calculate_breadth, completed_prices, format_breadth, IST

def frame(n=300, up=True):
    # Use the reviewed NSE calendar for the 2026 portion of this synthetic
    # history. In particular, 20 October is not an ordinary trading day.
    from portfolio_doctor_live import doctor_trading_session
    candidates = pd.bdate_range(end='2026-10-23',periods=n+25)
    idx = pd.DatetimeIndex([d for d in candidates
                            if d.year != 2026 or doctor_trading_session(d.date())][-n:])
    close = np.linspace(100,200,n) if up else np.linspace(200,100,n)
    return pd.DataFrame(dict(Open=close,High=close+1,Low=close-1,Close=close,Volume=1000),index=idx)

NOW = datetime(2026,10,24,18,tzinfo=IST)

class InvestorFriendlyBreadthTests(unittest.TestCase):
    def test_weak_day_with_good_ma_does_not_claim_downtrend(self):
        r = {
            'session': '2026-11-13', 'source': 'Nifty 500 constituent CSV',
            'requested': 501, 'valid': 497, 'coverage': 99.2,
            'advances': 161, 'declines': 335, 'unchanged': 1,
            'ma20': {'pct': 81.9, 'count': 497},
            'ma50': {'pct': 59.0, 'count': 497},
            'ma200': {'pct': 50.6, 'count': 490},
            'benchmark_change': -0.61, 'trend_delta': -11.5,
            'trend_count': 497, 'trend_context': None,
            'sectors': {
                'Textiles': {'adv_pct': 60, 'count': 5},
                'Telecommunication': {'adv_pct': 54, 'count': 11},
                'Capital Goods': {'adv_pct': 51, 'count': 69},
                'Metals & Mining': {'adv_pct': 5, 'count': 20},
            },
            'fetched': '13-Nov 22:25 IST',
        }
        msg = format_breadth(r)
        self.assertIn('CAUTIOUS — daily selling; short-term trend holding', msg)
        self.assertIn('Falling: 335/497 (67.4%)', msg)
        self.assertIn('Rising: 161/497 (32.4%)', msg)
        self.assertIn('20-day: 81.9% above average (497 stocks)', msg)
        self.assertIn('5-session participation: -11.5 percentage points', msg)
        self.assertIn('Capital Goods: 51.0% rising (69)', msg)
        self.assertIn('Metals &amp; Mining: 5.0% rising (20)', msg)
        self.assertNotIn('Textiles: 60.0%', msg)
        self.assertNotIn('Telecommunication: 54.0%', msg)
        self.assertIn('One-day industry breadth, not an entry or sector BUY signal.', msg)
        self.assertIn('a lasting downtrend is NOT confirmed', msg)
        self.assertLess(len(msg), 3500)

    def test_golden_market_health_499_stock_verified_session(self):
        """13-Nov-2026 actual saved NSE breadth: no false sector leadership."""
        snapshot = {
            'session': '2026-11-13', 'requested': 501,
            'valid': 499, 'coverage': 99.6, 'stale': False,
            'advances': 162, 'declines': 336, 'unchanged': 1,
            'benchmark_change': -0.61,
            'ma20': {'pct': 82.0, 'count': 499},
            'ma50': {'pct': 58.7, 'count': 499},
            'ma200': {'pct': 50.6, 'count': 492},
            'trend_delta': -11.6, 'trend_count': 499,
            'highs': 17, 'lows': 1, 'high_low_count': 481,
            'sectors': {
                'Textiles': {'count': 5, 'adv_pct': 60.0},
                'Telecommunication': {'count': 11, 'adv_pct': 54.5},
                'Capital Goods': {'count': 69, 'adv_pct': 50.7},
                'Consumer Services': {'count': 23, 'adv_pct': 43.5},
                'Power': {'count': 19, 'adv_pct': 21.1},
                'Metals & Mining': {'count': 20, 'adv_pct': 5.0},
                'Financial Services': {'count': 98, 'adv_pct': 25.5},
            },
            'source': 'Nifty 500 constituent CSV (current membership)',
            'fetched': '14-Nov 23:33 IST',
            'trend_context': 'Weak daily participation alone does not establish a persistent downtrend.',
        }
        output = format_breadth(snapshot)
        required = (
            '📊 <b>MSK MARKET HEALTH | NIFTY 500</b>',
            'CAUTIOUS — daily selling; short-term trend holding',
            'Falling: 336/499 (67.3%)',
            'Rising: 162/499 (32.5%)',
            'Nifty 50: -0.61%',
            '20-day: 82.0% above average (499 stocks)',
            '50-day: 58.7% above average (499 stocks)',
            '200-day: 50.6% above average (492 stocks)',
            '5-session participation: -11.6 percentage points (same 499 stocks)',
            '252-session closing highs/lows: 17/1 (481 stocks)',
            'Capital Goods: 50.7% rising (69)',
            'Consumer Services: 43.5% rising (23)',
            'Power: 21.1% rising (19)',
            'Metals &amp; Mining: 5.0% rising (20)',
            'Banking/financial sector context: 25.5% rising (98 covered)',
            '50%+ stocks advancing',
            'another &lt;40% advancing session',
            'Coverage: 499/501 (99.6%)',
            '14-Nov 23:33 IST',
        )
        for text in required:
            self.assertIn(text, output)
        self.assertNotIn('Textiles:', output)
        self.assertNotIn('Telecommunication:', output)
        self.assertNotIn('a persistent downtrend.\n⚠️', output)
        self.assertEqual(output.count('Capital Goods: 50.7%'), 1)
        self.assertLess(len(output), 2700)

    def test_report_has_no_sector_invention_for_small_samples(self):
        case = {
            'session': '2026-11-13', 'requested': 500, 'valid': 450,
            'coverage': 90, 'advances': 300, 'declines': 140,
            'unchanged': 10, 'benchmark_change': 0.5,
            'ma20': {'pct': 36, 'count': 450},
            'ma50': {'pct': 38, 'count': 450},
            'ma200': {'pct': None, 'count': 0},
            'sectors': {'Tiny': {'count': 5, 'adv_pct': 100}},
            'source': '<data source>', 'fetched': '<fetch>',
        }
        report = format_breadth(case)
        self.assertIn('No industry has 15+ covered stocks', report)
        self.assertIn('Source: &lt;data source&gt;', report)
        self.assertIn('Fetched: &lt;fetch&gt;', report)
        self.assertIn('not available', report)
        self.assertIn('REBOUND WATCH', report)
        self.assertIn('weak underlying trend', report)
        self.assertNotIn('Tiny:', report)
        self.assertNotIn('<data source>', report)

    def test_warming_and_missing_data_do_not_make_recommendations(self):
        self.assertIn('preparing', format_breadth({'state': 'warming'}))
        self.assertIn('unavailable', format_breadth({'state': 'unavailable'}))


class BreadthTests(unittest.TestCase):
    def test_v4_archive_uses_exact_series_and_withholds_bad_identity(self):
        from msk_breadth_daily_evidence import official_breadth_changes
        from tests.test_msk_central_500_v4 import DAY, ROSTER, archive
        raw = archive(wrong="S3")
        with zipfile.ZipFile(io.BytesIO(raw)) as zipped:
            header, *rows = zipped.read("final.csv").decode().splitlines()
        roster = ("Company Name,Symbol,ISIN Code,Series\n"
                  + "\n".join(f"Company {s},{s},{i},EQ" for s, i in ROSTER.items())
                  + "\nExtra,OTHER,INE123456789,BE").encode()
        blob = io.BytesIO()
        with zipfile.ZipFile(blob, "w") as zipped:
            zipped.writestr("final.csv", "\n".join([header + ",PrvsClsgPric",
                *(row + ",100" for row in rows), f"{DAY},OTHER,BE,INE123456789,100,110,90,100,100,100"]))
        def roster_only(url, limit):
            from scripts.msk_central_500_evidence import ROSTERS
            self.assertIn(url, ROSTERS)
            return roster
        gateway = SimpleNamespace(scheduled_archive=lambda _: SimpleNamespace(session=DAY, raw=blob.getvalue()))
        with patch.dict("os.environ", {"MSK_V4_ARCHIVE_MODE": "reader"}), \
             patch.dict(sys.modules, {"msk_central_archive_transport_v4": gateway}):
            changes = official_breadth_changes([*ROSTER, "OTHER"], DAY, get=roster_only)
        self.assertEqual(len(changes), 500)
        self.assertNotIn("S3", changes)
        self.assertEqual(changes["OTHER"], 0)
        self.assertEqual(changes["S1"], 5)

    def test_official_benchmark_fallback_reuses_existing_calendar(self):
        import market_breadth as b
        old = frame().iloc[:-1]
        latest = date(2026, 10, 23)
        prior = date(2026, 10, 22)
        def archive(day):
            return ("Index Name,Index Date,Closing Index Value\n"
                    f"NIFTY 50,{day:%d-%m-%Y},{200 if day == latest else 198}\n")
        with patch("stocks_buzz_benchmark.load_index_archive", side_effect=archive) as read:
            got = b._recover_breadth_benchmark(old, latest, NOW)
        self.assertEqual(got.index[-1].date(), latest)
        self.assertEqual(got["Close"].iloc[-2:].tolist(), [198, 200])
        self.assertEqual([c.args[0] for c in read.call_args_list], [latest, prior])
        self.assertEqual(len(got), len(old) + 1)

    def test_conflicting_duplicate_completed_close_is_withheld(self):
        base = frame()
        other = base.iloc[-1:].copy()
        other["Close"] *= 2
        self.assertNotIn(base.index[-1], completed_prices(pd.concat([base, other]), NOW).index)

    def test_participation_denominators_and_short_history(self):
        f=frame();down=frame(up=False);short=frame(30)
        r=calculate_breadth({'UP':f,'DOWN':down,'SHORT':short,'STALE':f.iloc[:-1]},
                            ['UP','DOWN','SHORT','STALE','MISSING'],f,now=NOW)
        self.assertEqual((r['advances'],r['declines'],r['valid']),(2,1,3))
        self.assertEqual(r['coverage'],60)
        self.assertEqual(r['ma200']['count'],2)
        self.assertEqual(r['ma200']['pct'],50)
        self.assertEqual(r['ma20']['count'],3)
        self.assertEqual(r['high_low_count'],2)
        self.assertEqual((r['highs'],r['lows']),(1,1))
        self.assertEqual(r['trend_count'],3)
        self.assertIn('Insufficient coverage',r['interpretation'])

    def test_partial_session_excluded_before_buffer(self):
        f=frame();now=datetime(2026,10,23,15,45,tzinfo=IST)
        self.assertEqual(completed_prices(f,now).index[-1].date(),date(2026,10,22))
        self.assertEqual(completed_prices(f,now.replace(hour=16)).index[-1].date(),date(2026,10,23))

    def test_missing_common_session_and_invalid_close_excluded(self):
        f=frame();bad=f.copy();bad.iloc[-1,bad.columns.get_loc('Close')]=np.nan
        r=calculate_breadth({'BAD':bad,'OLD':f.iloc[:-1]},['BAD','OLD'],f,now=NOW)
        self.assertEqual(r['valid'],0)
        self.assertIsNone(r['ma20']['pct'])

    def test_divergence_and_stale_session(self):
        f=frame();d=frame(up=False)
        r=calculate_breadth({'A':d,'B':d,'C':f},['A','B','C'],f,now=NOW)
        self.assertIn('Index rising',r['interpretation'])
        old=calculate_breadth({'A':f},['A'],f,now=NOW+timedelta(days=15))
        self.assertTrue(old['stale']);self.assertIn('Stale',old['interpretation'])

    def test_monday_must_not_republish_previous_friday_as_current(self):
        from market_breadth import expected_completed_session
        monday = datetime(2026, 10, 26, 20, 12, tzinfo=IST)
        friday_prices = frame()
        stale = calculate_breadth({'UP': friday_prices}, ['UP'], friday_prices, now=monday)
        self.assertTrue(stale['stale'])
        self.assertEqual(stale['session'], '2026-10-23')
        self.assertEqual(stale['expected_session'], '2026-10-26')
        self.assertEqual(expected_completed_session(monday), date(2026, 10, 26))
        fresh_prices = frame()
        fresh_prices.index = pd.bdate_range(end='2026-10-26', periods=len(fresh_prices))
        current = calculate_breadth({'UP': fresh_prices}, ['UP'], fresh_prices, now=monday)
        self.assertFalse(current['stale'])
        self.assertEqual(current['session'], '2026-10-26')

    def test_strong_daily_breadth_but_weak_trend_is_not_a_reversal(self):
        benchmark = frame(up=False)
        series = {}
        for i in range(4):
            df = frame(up=False).copy()
            if i < 3:
                df.iloc[-1, df.columns.get_loc('Close')] = df['Close'].iloc[-2] * 1.008
            series[f'STOCK{i}'] = df
        r = calculate_breadth(series, list(series), benchmark, now=NOW)
        self.assertEqual((r['advances'], r['declines']), (3, 1))
        self.assertLess(r['ma20']['pct'], 40)
        self.assertLess(r['ma50']['pct'], 40)
        self.assertIn('positive DAILY', r['interpretation'])
        self.assertIn('NOT a confirmed medium-term reversal', r['trend_context'])
        r.update(source='Fixture', fetched='testing offline')
        html_text = format_breadth(r)
        self.assertIn('weak underlying trend', html_text)
        self.assertIn('NOT a confirmed', html_text)

    def test_no_false_trend_warning_when_daily_and_ma_agree(self):
        benchmark = frame(up=True)
        series = {}
        for i in range(4):
            df = frame(up=True).copy()
            if i == 3:
                df.iloc[-1, df.columns.get_loc('Close')] = df['Close'].iloc[-2] * .995
            series[f'STOCK{i}'] = df
        r = calculate_breadth(series, list(series), benchmark, now=NOW)
        self.assertEqual((r['advances'], r['declines']), (3, 1))
        self.assertGreater(r['ma20']['pct'], 40)
        self.assertGreater(r['ma50']['pct'], 40)
        self.assertIsNone(r['trend_context'])

    def test_publication_blocks_stale_data_even_when_coverage_is_high(self):
        import market_breadth as breadth
        import market_data
        past = frame()
        breadth._cache = None
        with patch.object(breadth, 'load_universe', return_value=(['UP'] + [f'EQ{i}' for i in range(499)], {}, 'fixture', False)), \
             patch.object(market_data, 'bulk_history', return_value={'UP': past}), \
             patch.object(market_data, 'index_history', return_value=past), \
             patch.object(breadth, 'expected_completed_session', return_value=date(2026, 10, 26)):
            # Live wall-clock in get_breadth need not match test: force its
            # calculate_breadth result to a verified stale sample.
            stale_result = calculate_breadth({'UP': past}, ['UP'], past,
                                              now=datetime(2026, 10, 26, 20, tzinfo=IST))
            with patch.object(breadth, 'calculate_breadth', return_value=stale_result):
                with self.assertRaisesRegex(ValueError, 'no stale breadth report'):
                    breadth._collect_breadth()
        breadth._cache = None

    def test_five_session_trend_withheld_if_benchmark_skips_session(self):
        f=frame()
        benchmark=f.drop(f.index[-3])
        r=calculate_breadth({"A":f},["A"],benchmark,now=NOW)
        self.assertEqual(r["trend_count"],0)
        self.assertIsNone(r["trend_delta"])

    def test_five_session_fixed_cohort_and_html(self):
        f=frame();hole=f.copy();hole.iloc[-4,hole.columns.get_loc('Close')]=np.nan
        r=calculate_breadth({'A':f,'B':hole},['A','B'],f,{'A':'A&B'},now=NOW)
        self.assertEqual(r['trend_count'],1)
        self.assertEqual(r['trend_delta'],0)
        r.update(source='Sample <test>',fetched='now')
        self.assertIn('Sample &lt;test&gt;',format_breadth(r))

    def test_partial_download_retries_only_missing_symbols_serially(self):
        import market_data as md
        with patch('yfinance.download',return_value=pd.DataFrame()) as download,patch.object(md,'_split_multi',side_effect=[{'A.NS':frame()},{'B.NS':frame()}]),patch.object(md.time,'sleep'):
            got=md._download_chunk(['A.NS','B.NS'],'1mo',retries=1,adjusted=True)
        self.assertEqual(set(got),{'A.NS','B.NS'})
        self.assertEqual(download.call_args_list[1].kwargs['tickers'],'B.NS')
        self.assertFalse(download.call_args_list[1].kwargs['threads'])
    def test_adjusted_cache_separated(self):
        import market_data as md
        md._cache.clear()
        with patch.object(md,'_download_chunk',return_value={'A.NS':frame()}) as fetch:
            md.bulk_history(['A'],'2y',cache_ttl=900,adjusted=True)
            md.bulk_history(['A'],'2y',cache_ttl=900,adjusted=True)
            self.assertEqual(fetch.call_count,1)
            md.bulk_history(['A'],'2y',cache_ttl=900,adjusted=False)
            self.assertEqual(fetch.call_count,2)
        md._cache.clear()


    def test_full_breadth_never_uses_unverified_sample(self):
        import market_breadth as b
        import market_data as md
        b._cache = None
        with patch.object(b, 'load_universe',
                          return_value=(['DUMMYHEG'], {}, 'Built-in sample', True)), \
             patch.object(md, 'bulk_history') as download:
            with self.assertRaisesRegex(ValueError, 'Official Nifty 500 CSV unavailable'):
                b._collect_breadth()
            download.assert_not_called()
        b._cache = None

    def test_breadth_bounded_fetch_and_single_retry(self):
        import market_breadth as b
        import market_data as md
        b._cache = None
        syms = ['SYM'+str(i) for i in range(500)]
        partial = {sym: frame() for sym in syms[:300]}
        additional = {sym: frame() for sym in syms[300:450]}
        valid = {'session': '2026-10-23', 'expected_session': '2026-10-23',
                 'stale': False, 'coverage': 90, 'valid': 450,
                 'interpretation': 'Verified'}
        with patch.object(b,'load_universe',return_value=(syms, {}, 'Official CSV', False)), \
             patch.object(b, 'expected_completed_session', return_value=date(2026, 10, 23)), \
             patch.object(md,'bulk_history',side_effect=[partial, additional]) as bulk, \
             patch.object(md,'index_history',return_value=frame()) as index, \
             patch.object(b,'calculate_breadth',return_value=valid):
            report=b._collect_breadth()
        self.assertEqual(report['coverage'],90)
        self.assertEqual(bulk.call_count,2)
        self.assertEqual(bulk.call_args_list[0].kwargs['max_fallbacks'],0)
        self.assertEqual(bulk.call_args_list[1].kwargs['retries'],0)
        self.assertEqual(len(bulk.call_args_list[1].args[0]),200)
        self.assertEqual(index.call_count,1)
        b._cache = None

    def test_breadth_retries_small_missing_set_once(self):
        import market_breadth as b
        import market_data as md
        b._cache = None
        syms = ['SYM'+str(i) for i in range(501)]
        missing = ['SYM17', 'SYM34']
        partial = {sym: frame() for sym in syms if sym not in missing}
        partial['SYM17'] = frame().iloc[:-1]
        additional = {'SYM17': frame()}
        valid = {'session': '2026-12-02', 'expected_session': '2026-12-02',
                 'stale': False, 'coverage': 99.8, 'valid': 500,
                 'interpretation': 'Verified'}
        with patch.object(b,'load_universe',return_value=(syms, {}, 'Official CSV', False)), \
             patch.object(b, 'expected_completed_session', return_value=date(2026, 10, 23)), \
             patch.object(md,'bulk_history',side_effect=[partial, additional]) as bulk, \
             patch.object(md,'index_history',return_value=frame()) as index, \
             patch.object(b,'calculate_breadth',return_value=valid):
            report=b._collect_breadth()
        self.assertEqual(report['coverage'],99.8)
        self.assertEqual(bulk.call_count,2)
        self.assertEqual(bulk.call_args_list[1].args[0],missing)
        self.assertEqual(bulk.call_args_list[1].kwargs['max_fallbacks'],0)
        self.assertEqual(index.call_count,1)
        b._cache = None


    def test_nonblocking_request_and_verified_daily_cache(self):
        import market_breadth as b
        release = threading.Event()
        collected = threading.Event()
        good = {'session': '2026-10-23', 'stale': False,
                'coverage': 90, 'valid': 450, 'requested': 500,
                'source': 'Nifty 500 constituent CSV (current membership)',
                'advances': 250, 'declines': 190, 'unchanged': 10,
                'sectors': {}, 'ma20': {}, 'ma50': {}, 'ma200': {},
                'highs': 0, 'lows': 0, 'high_low_count': 0,
                'interpretation': 'Fixture', 'fetched': 'fixture'}

        def slow_scan():
            collected.set()
            if not release.wait(3):
                raise AssertionError("Test worker did not finish")
            return good

        with patch.object(b, "expected_completed_session", return_value=date(2026, 10, 23)), \
             patch.object(b, "_collect_breadth", side_effect=slow_scan) as scan:
            b._cache, b._refresh_thread, b._last_error, b._next_retry_at = None, None, None, 0.0
            try:
                started = time.monotonic()
                pending = b.get_breadth()
                self.assertLess(time.monotonic() - started, 0.5)
                self.assertEqual(pending['state'], 'warming')
                self.assertTrue(collected.wait(1))
                self.assertEqual(b.get_breadth()['state'], 'warming')
                scan.assert_called_once()
                release.set()
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and b._refresh_thread is not None:
                    time.sleep(.01)
                self.assertIsNone(b._refresh_thread)
                self.assertIs(b.get_breadth(), good)
                scan.assert_called_once()
            finally:
                release.set()
                b._cache, b._refresh_thread, b._last_error, b._next_retry_at = None, None, None, 0.0

    def test_failed_scan_never_returns_false_market_numbers(self):
        import market_breadth as b
        with patch.object(b, "expected_completed_session", return_value=date(2026, 10, 23)), \
             patch.object(b, "_collect_breadth", side_effect=ValueError("bad provider")):
            b._cache, b._refresh_thread, b._last_error, b._next_retry_at = None, None, None, 0.0
            self.assertEqual(b.get_breadth()['state'], 'warming')
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and b._refresh_thread is not None:
                time.sleep(.01)
            self.assertIsNone(b._refresh_thread)
            state = b.get_breadth()
            self.assertEqual(state['state'], 'unavailable')
            self.assertNotIn('advances', state)
            self.assertTrue(format_breadth(state).startswith('⚠️'))
            b._cache, b._refresh_thread, b._last_error, b._next_retry_at = None, None, None, 0.0

    def test_previous_session_cache_not_released(self):
        import market_breadth as b
        release = threading.Event()
        old = {'session': '2026-10-22', 'stale': False, 'coverage': 100}
        with patch.object(b, "expected_completed_session", return_value=date(2026, 10, 23)), \
             patch.object(b, "_collect_breadth", side_effect=lambda: (release.wait(2), {'session': '2026-10-23', 'stale': False, 'coverage': 90, 'valid': 450})[1]):
            b._cache, b._refresh_thread, b._last_error, b._next_retry_at = old, None, None, 0.0
            try:
                result = b.get_breadth()
                self.assertEqual(result['state'], 'warming')
                self.assertTrue(format_breadth(result).startswith('⏳'))
            finally:
                release.set()
                if b._refresh_thread:
                    b._refresh_thread.join(timeout=2)
                b._cache, b._refresh_thread, b._last_error, b._next_retry_at = None, None, None, 0.0


    def test_persisted_neon_snapshot_is_fast_and_avoids_download(self):
        import market_breadth as b
        expected = '2026-10-23'
        verified = {'session': expected, 'stale': False,
                    'source': 'Nifty 500 constituent CSV (current membership)',
                    'coverage': 90.0, 'valid': 450, 'requested': 500,
                    'advances': 250, 'declines': 190, 'unchanged': 10,
                    'sectors': {}, 'ma20': {}, 'ma50': {}, 'ma200': {},
                    'highs': 0, 'lows': 0, 'high_low_count': 0,
                    'interpretation': 'Verified', 'fetched': 'fixture'}
        self.assertTrue(b._valid_daily_snapshot(verified, expected))
        b._cache, b._refresh_thread, b._last_error, b._next_retry_at = None, None, None, 0.0
        with patch.object(b, "expected_completed_session", return_value=date(2026, 10, 23)), \
             patch.object(b, "_load_daily_snapshot", return_value=verified) as read, \
             patch.object(b, "_collect_breadth") as download:
            started = time.monotonic()
            self.assertIs(b.get_breadth(), verified)
            self.assertLess(time.monotonic() - started, .5)
            self.assertIs(b.get_breadth(), verified)
            read.assert_called_once_with(expected)
            download.assert_not_called()
        b._cache = None

    def test_neon_snapshot_fails_closed_on_missing_coverage_or_stale_session(self):
        import market_breadth as b
        example = {'session': '2026-10-23', 'stale': False,
                   'source': 'Nifty 500 constituent CSV (current membership)',
                   'coverage': 90.0, 'valid': 450, 'requested': 500,
                   'advances': 250, 'declines': 190, 'unchanged': 10,
                   'sectors': {}, 'ma20': {}, 'ma50': {}, 'ma200': {},
                   'highs': 0, 'lows': 0, 'high_low_count': 0,
                   'interpretation': 'Verified', 'fetched': 'fixture'}
        self.assertTrue(b._valid_daily_snapshot(example, '2026-10-23'))
        self.assertFalse(b._valid_daily_snapshot(example, '2026-10-26'))
        self.assertFalse(b._valid_daily_snapshot(dict(example, coverage=79), '2026-10-23'))
        self.assertFalse(b._valid_daily_snapshot(dict(example, advances=500), '2026-10-23'))
        self.assertFalse(b._valid_daily_snapshot(dict(example, stale=True), '2026-10-23'))
        self.assertFalse(b._valid_daily_snapshot(dict(example, source='Sample'), '2026-10-23'))


    def test_neon_pooler_never_receives_unsupported_startup_options(self):
        """Real 13-Nov CI failed on options=-c statement_timeout through pooler."""
        import os
        import sys
        import types
        from unittest.mock import MagicMock
        import market_breadth as b

        record = {'session': '2026-10-23', 'stale': False,
                  'source': 'Nifty 500 constituent CSV (current membership)',
                  'coverage': 90.0, 'valid': 450, 'requested': 500,
                  'advances': 250, 'declines': 190, 'unchanged': 10,
                  'sectors': {}, 'ma20': {}, 'ma50': {}, 'ma200': {},
                  'highs': 0, 'lows': 0, 'high_low_count': 0,
                  'interpretation': 'Verified', 'fetched': 'fixture'}
        fake = types.ModuleType('psycopg')
        fake_types = types.ModuleType('psycopg.types')
        fake_json = types.ModuleType('psycopg.types.json')
        fake_json.Jsonb = lambda value: value
        connection = MagicMock()
        connection.execute.return_value.fetchone.return_value = (record,)
        ctx = MagicMock()
        ctx.__enter__.return_value = connection

        def pooler_connect(*args, **kwargs):
            if 'options' in kwargs:
                raise RuntimeError("Neon pooler rejects startup parameter")
            return ctx

        fake.connect = MagicMock(side_effect=pooler_connect)
        modules = {'psycopg': fake, 'psycopg.types': fake_types,
                   'psycopg.types.json': fake_json}
        with patch.dict(sys.modules, modules), patch.dict(
                os.environ, {'MSK_INDEX_DATABASE_URL':
                             'postgresql://test.invalid/research?sslmode=require'}):
            self.assertEqual(b._load_daily_snapshot('2026-10-23'), record)
            self.assertEqual(fake.connect.call_count, 1)
            self.assertNotIn('options', fake.connect.call_args.kwargs)
            self.assertIn('SET LOCAL statement_timeout',
                          connection.execute.call_args_list[0].args[0])
            fake.connect.reset_mock()
            connection.execute.reset_mock()
            with patch.object(b, 'expected_completed_session',
                              return_value=date(2026, 10, 23)):
                b.persist_daily_snapshot(record)
            self.assertEqual(fake.connect.call_count, 1)
            self.assertNotIn('options', fake.connect.call_args.kwargs)
            self.assertIn('SET LOCAL statement_timeout',
                          connection.execute.call_args_list[0].args[0])


if __name__ == '__main__':
    unittest.main()


class OfficialDailyCohortTests(unittest.TestCase):
    def test_daily_changes_do_not_invent_adjusted_indicators(self):
        data=frame()
        report=calculate_breadth({"A":data,"B":data.iloc[:-1]},["A","B","C"],data,now=NOW,official_changes={"A":5.,"B":-2.,"C":3.})
        self.assertEqual(report["valid"],3)
        self.assertEqual(report["advances"],2)
        self.assertEqual(report["ma20"]["count"],1)
        self.assertEqual(report["coverage"],100.)
        self.assertIn("Official NSE",report["daily_price_basis"])
