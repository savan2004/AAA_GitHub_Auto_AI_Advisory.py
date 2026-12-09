"""Investor-facing, reproducible Nifty top-five research from durable NSE evidence.

The source is the latest available completed candle and saved financial facts.
No invented quotes, no stale-day BUY claims, and no per-user/daily send lock.
"""
from __future__ import annotations

import html
import math
import re
from datetime import date, datetime, timedelta, timezone, time as dtime
from concurrent.futures import ThreadPoolExecutor, wait

# Keep command routing dependency-free: the original menu smoke suite runs
# without third-party networking packages installed.
IST = timezone(timedelta(hours=5, minutes=30))

NAMES = {
    "conservative": ("LARGE CAP", "Nifty 100", 8.0),
    "moderate": ("MID CAP", "Nifty Midcap 100", 11.0),
    "aggressive": ("SMALL CAP", "Nifty Smallcap 100", 12.0),
}
WEIGHTS = (0.30, 0.25, 0.20, 0.15, 0.10)
VERDICT_FIVE = "SCREENING COMPLETE — 5 RESEARCH CANDIDATES"
VERDICT_NONE = "SCREENING COMPLETE — NO QUALIFYING SETUP TODAY"
VERDICT_INCOMPLETE = "SCREENING INCOMPLETE — VERIFIED DATA PENDING"


def parse_request(message):
    """Recognize market report requests, never swallow /report SYMBOL PDFs."""
    if not isinstance(message, str):
        return ()
    raw = re.sub(r"\s+", " ", message.strip()).lower()
    raw = re.sub(r"^/(?:top5|top_5|fullreport|report)(?:@\w+)?", lambda m: m.group().split("@")[0], raw)
    if not raw:
        return ()
    if raw in ("all", "/fullreport", "full report", "/all", "top5 all",
               "top 5 all", "all reports", "all top 5", "full market report"):
        return tuple(NAMES)
    if raw in ("top5 mid", "top 5 mid", "mid cap", "mid cap report", "mc",
               "/mc", "/top5 mid", "top5 midcap", "mid cap top 5",
               "⚖️ mid cap top 5", "⚖️ moderate"):
        return ("moderate",)
    if raw in ("top5 small", "top 5 small", "small cap", "small cap report",
               "sc", "/sc", "/top5 small", "top5 smallcap",
               "small cap top 5", "🚀 small cap top 5", "🚀 aggressive"):
        return ("aggressive",)
    if raw in ("top5", "top 5", "/top5", "report", "/report", "lc",
               "/lc", "large cap", "large cap report", "large cap top 5",
               "🏦 large cap top 5", "🏦 conservative", "market report",
               "top picks", "top five", "nifty 100 top 5"):
        return ("conservative",)
    # Natural requests must name the segment or a clear top-picks intent.
    if any(s in raw for s in ("top picks", "market report", "top 5",
                              "top5", "research watchlist")) and not raw.startswith("/report "):
        if "small" in raw:
            return ("aggressive",)
        if "mid" in raw:
            return ("moderate",)
        if "all" in raw or "full" in raw:
            return tuple(NAMES)
        return ("conservative",)
    return ()


def _num(value):
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) else None


def _bound(v):
    return min(100.0, max(0.0, v))


def _score(f, t):
    """Five explicit non-predictive components with agreed 30/25/20/15/10 weights.

    Source OHLCV screening already requires median 20D daily turnover >= Rs 2cr.
    Legacy records do not persist the turnover; risk score therefore uses stop
    distance, and no claim of verified turnover beyond that screening gate.
    """
    adx, rsi, relvol, pe, roe, growth, risk = (
        _num(t.get("adx")), _num(t.get("rsi")), _num(t.get("volx")),
        _num(f.get("pe")), _num(f.get("roe")), _num(f.get("profit_growth")),
        _num(t.get("risk_pct")),
    )
    if any(v is None for v in (adx, rsi, relvol, pe, roe, growth, risk)):
        return None
    if not (0 < pe <= 250 and -100 <= growth <= 1000 and
            0 <= roe <= 200 and 0 <= rsi <= 100 and 0 < relvol <= 100 and
            0 <= adx <= 100 and 0 < risk <= 100):
        return None
    trend = _bound(45 + (24 if t.get("trend_confirmed") is True else 0)
                   + (5 if t.get("breakout_confirmed") is True else 0)
                   + 0.5 * (adx - 18))
    momentum = _bound(0.7 * _bound(100 - abs(rsi - 62) * 2.5)
                      + 0.3 * _bound(relvol * 50))
    valuation = _bound(100 - (pe - 10) * 1.7)
    earnings = _bound(45 + roe * 0.9 + growth * 0.8)
    # Risk and actual 20-session turnover share the final 10%. Historic
    # screened rows without persisted turnover receive a neutral 50/100
    # liquidity score, never an invented traded-value number.
    turnover = _num(t.get("turnover_20d"))
    liquidity = (_bound(50 + 25 * math.log10(turnover / 2e7))
                 if turnover is not None and turnover >= 2e7 else 50.0)
    liquidity_risk = _bound(0.7 * _bound(100 - risk * 4) + 0.3 * liquidity)
    return round(sum(v * w for v, w in zip(
        (trend, momentum, valuation, earnings, liquidity_risk), WEIGHTS)), 1)


def _ranked(profile, records, stats, session, *, watch_only=False):
    hash_value = stats.get("membership_hash")
    if not isinstance(hash_value, str) or len(hash_value) != 16:
        return []
    signals = ("WAIT",) if watch_only else ("WAIT", "CONDITIONAL BUY")
    candidates = []
    for sym, r in records.items():
        if not isinstance(r, dict) or r.get("membership_hash") != hash_value:
            continue
        if r.get("fund_status") != "VALIDATED" or r.get("price_reason") != "ok":
            continue
        t, f = r.get("technical"), r.get("fundamental")
        if not isinstance(t, dict) or not isinstance(f, dict) or t.get("asof") != str(session):
            continue
        if t.get("signal") not in signals:
            continue
        entry, sl, t1, t2, ltp = (_num(t.get(key)) for key in
                                   ("entry", "sl", "t1", "t2", "ltp"))
        if any(v is None for v in (entry, sl, t1, t2, ltp)):
            continue
        if not (0 < sl < entry < t1 < t2 and ltp > 0):
            continue
        risk = _num(t.get("risk_pct"))
        if risk is None or abs(100 * (entry - sl) / entry - risk) > 0.15:
            continue
        score = _score(f, t)
        if score is None:
            continue
        # Real liquidity was already checked inside the technical collector.
        # If a newer record exposes turnover explicitly, recheck it here.
        turnover = _num(t.get("turnover_20d"))
        if "turnover_20d" in t and (turnover is None or turnover < 2e7):
            continue
        candidates.append((score, str(sym), str(r.get("industry") or "Unclassified"), t))
    return sorted(candidates, key=lambda a: (-a[0], a[1]))[:5]


def _context(breadth, session, segment, risk_limit):
    lines = []
    if isinstance(breadth, dict) and str(breadth.get("session")) == str(session):
        change = _num(breadth.get("benchmark_change"))
        up, down = (_num(breadth.get("advances")), _num(breadth.get("declines")))
        valid = _num(breadth.get("valid"))
        if change is not None:
            lines.append(f"Nifty 50: {change:+.2f}% (last completed session).")
        if valid and up is not None and down is not None:
            lines.append(f"Nifty 500: {up/valid*100:.1f}% advancing; "
                         f"{down/valid*100:.1f}% declining.")
    if not lines:
        lines.append(f"Market-wide breadth not available for {html.escape(str(session))}; "
                     "stock-specific levels are from that close.")
    lines.append(f"{segment} risk ceiling: stop distance ≤{risk_limit:.0f}%; "
                 "price breakout alone is not an entry.")
    return lines[:3]


# Shared bounded quote pool; incomplete provider requests must never hold reports.
_QUOTE_POOL = ThreadPoolExecutor(max_workers=5, thread_name_prefix="msk-top5-quote")


def _intraday_quotes(symbols, now):
    """Optional timestamp-verified LTPs; no price-only cache becomes a BUY signal."""
    if (now.weekday() > 4 or
            not dtime(9, 15) <= now.timetz().replace(tzinfo=None) < dtime(15, 30)):
        return {}
    try:
        from data_engine import get_verified_quote
    except ImportError:
        return {}
    tasks = {_QUOTE_POOL.submit(get_verified_quote, sym): sym for sym in symbols}
    done, _unfinished = wait(tasks, timeout=5)
    result = {}
    for future in done:
        try:
            quote = future.result()
            if not isinstance(quote, dict) or quote.get("quote_status") != "recent_observation":
                continue
            stamp = datetime.fromisoformat(quote.get("quote_asof_ist", ""))
            price = _num(quote.get("price"))
            source = quote.get("quote_source")
            seconds = (now - stamp.astimezone(IST)).total_seconds()
            if (price is not None and price > 0 and stamp.tzinfo is not None
                    and stamp.astimezone(IST).date() == now.date()
                    and -30 <= seconds <= 900
                    and source in ("NSE India", "Yahoo Finance v8")):
                result[tasks[future]] = (price, stamp.astimezone(IST))
        except (ValueError, TypeError, KeyError, RuntimeError, OSError):
            continue
    return result


def _large_cap_telegram_print(ranked, session, now, breadth, quotes, risk_limit):
    """Investor-approved Large Cap Telegram layout; all numbers from dated evidence.

    Separate this presentation from the scoring/eligibility path so that Mid
    and Small Cap output remains untouched until their own acceptance passes.
    """
    session_label = session.strftime("%d %B %Y")
    lines = [
        "━━━━━━━━━━━━━━━━━━━━━━━",
        "📊 <b>MSK MARKET UPDATE</b>",
        "",
        "<b>LARGE CAP | Nifty 100</b>",
        "",
        f"📅 {now.strftime('%d %B %Y')}",
        f"🕒 As of {session_label} close",
    ]
    if session != now.date():
        lines.append("Next update after market close")
    if quotes:
        latest = max(stamp for _price, stamp in quotes.values())
        lines.append(f"Live quotes checked {latest.strftime('%H:%M')} IST; "
                     "entry levels use the last completed close.")
    lines.extend(["", "🎯 <b>TOP 5 RANKED CANDIDATES</b>", "",
                  "━━━━━━━━━━━━━━━━━━━━━━━"])
    active_buy = 0
    for i, (score, symbol, sector, tech) in enumerate(ranked, 1):
        entry, stop, target1, target2 = (
            _num(tech[k]) for k in ("entry", "sl", "t1", "t2")
        )
        risk_pct = _num(tech.get("risk_pct"))
        confirmed = (
            tech.get("signal") == "CONDITIONAL BUY"
            and session == now.date()
            and risk_pct <= risk_limit
            and tech.get("breakout_confirmed") is True
            and tech.get("trend_confirmed") is True
            and (_num(tech.get("volx")) or 0) >= 1
        )
        status = "BUY" if confirmed else "WAIT"
        if confirmed:
            active_buy += 1
        labels = {
            "breakout_not_confirmed": "Breakout unconfirmed",
            "trend_not_confirmed": "Trend unconfirmed",
            "rsi_below_54": "RSI below 54",
            "adx_below_18": "ADX below 18",
            "stop_risk_above_profile_limit":
                f"stop risk {risk_pct:.2f}% exceeds {risk_limit:.0f}% limit",
        }
        explanations = [
            labels.get(code, str(code).replace("_", " "))
            for code in (tech.get("signal_reasons") or [])
        ]
        if risk_pct > risk_limit and not any(
                str(x) == "stop_risk_above_profile_limit"
                for x in tech.get("signal_reasons") or []):
            explanations.append(
                f"stop risk {risk_pct:.2f}% exceeds {risk_limit:.0f}% limit")
        reason = ("Breakout, trend and volume confirmed at the last close."
                  if confirmed else
                  "; ".join(explanations) + ("." if explanations else
                  "Awaiting a confirmed fresh-session entry."))
        if symbol in quotes:
            observed, stamp = quotes[symbol]
            reason += (f" Quote ₹{observed:,.2f} at "
                       f"{stamp.strftime('%H:%M')} IST, not an entry confirmation.")
        # Upper entry bound is a WATCH zone, not a new permitted BUY trigger.
        zone_max = round(entry * 1.005, 2)
        rr1 = (target1 - entry) / (entry - stop)
        rr2 = (target2 - entry) / (entry - stop)
        lines.extend([
            "",
            f"<b>{i}. {html.escape(symbol)} | Score {score:.1f}/100</b>",
            "",
            f"Sector: {html.escape(sector)}",
            f"Entry: ₹{entry:,.2f}–₹{zone_max:,.2f} | SL: ₹{stop:,.2f}",
            f"T1: ₹{target1:,.2f} | T2: ₹{target2:,.2f}",
            f"R:R = 1:{rr1:.1f} (T1) | 1:{rr2:.1f} (T2)",
            f"🟢 <b>Status: {status}</b>" if confirmed
            else "🟡 <b>Status: WAIT</b>",
            f"Reason: {html.escape(reason)}",
        ])

    lines.extend(["", "━━━━━━━━━━━━━━━━━━━━━━━", "",
                  "🧠 <b>MARKET CONTEXT</b>", ""])
    if isinstance(breadth, dict) and str(breadth.get("session")) == str(session):
        nifty = _num(breadth.get("benchmark_change"))
        valid = _num(breadth.get("valid"))
        declines = _num(breadth.get("declines"))
        ma20 = breadth.get("ma20") or {}
        above20 = _num(ma20.get("pct")) if isinstance(ma20, dict) else None
        if nifty is not None:
            lines.append(f"📉 Nifty 50: {nifty:+.2f}%".replace("-", "−"))
        if valid and declines is not None:
            lines.append(f"🔴 Nifty 500: {declines/valid*100:.1f}% stocks declined.")
        if above20 is not None:
            lines.append(
                f"📊 {above20:.1f}% of covered stocks remain above "
                "their 20-day average.")
    if not any("Nifty 500:" in line for line in lines):
        lines.append("⚠️ Market-wide participation data unavailable for this session.")
    sectors = {s.casefold() for _score, _sym, s, _tech in ranked}
    if len(sectors) == 1:
        sector_name = ranked[0][2].lower()
        lines.append(f"⚠️ All five candidates belong to {html.escape(sector_name)}; "
                     "sector concentration is high.")
    else:
        lines.append("⚠️ Check portfolio sector concentration before taking new risk.")

    lines.extend(["", "✅ <b>ACTION SUMMARY</b>", ""])
    watch = ", ".join(
        f"{html.escape(sym)} {'above ' if i == 0 else ''}₹{_num(t['entry']):,.2f}"
        for i, (_score, sym, _sector, t) in enumerate(ranked)
    )
    # Keep the investor-readable one-line watch order; every price from Neon.
    watch = watch.rsplit(", ", 1)
    watch_line = (watch[0] + " and " + watch[1]) if len(watch) == 2 else watch[0]
    lines.append("Watch " + watch_line + ".")
    if active_buy == 0:
        lines.append(
            f"Require confirmed breakout, volume support and stop risk within "
            f"{risk_limit:.0f}% before considering entry. <b>No BUY is active.</b>")
    else:
        lines.append(
            f"{active_buy} entry setup(s) meet the completed-session gates. "
            "Recheck live price and exposure before trading.")
    lines.extend(["", "⛔ <b>STATUS: " + VERDICT_FIVE + "</b>",
                  "", f"📍 Data as of {session_label}. Educational purposes only.",
                  "", "━━━━━━━━━━━━━━━━━━━━━━━"])
    output = "\n".join(lines)
    if len(output) > 4096:
        raise ValueError("large_cap_report_exceeds_telegram_limit")
    return output


def format_report(profile, records, stats, session, *, now=None, breadth=None, quotes=None,
                  no_candidates=False):
    """Fresh rendering for each request, no fabricated price levels or winners."""
    if profile not in NAMES:
        raise ValueError("unknown_profile")
    now = now or datetime.now(IST)
    segment, index, cap = NAMES[profile]
    day = date.fromisoformat(str(session))
    if day > now.date():
        raise ValueError("future_candle_is_not_valid")
    # Production snapshots always supply full-index coverage. Never turn
    # an incomplete collection into a market verdict. Also check the live
    # underlying rows against saved summary counts before showing rankings.
    incomplete = False
    coverage_note = ""
    if "expected" in stats:
        expected = stats.get("expected")
        matching = [r for r in records.values() if isinstance(r,dict)
                    and r.get("membership_hash")==stats.get("membership_hash")]
        reviewed = sum(r.get("fund_attempted") is True for r in matching)
        fresh = sum(isinstance(r.get("technical"),dict)
                    and r["technical"].get("asof")==str(day)
                    for r in matching)
        from overnight_index_reports import PRICE_REQUIRED
        incomplete = (type(expected) is not int or expected <= 0
                      or len(matching)!=expected or reviewed!=expected
                      or fresh < PRICE_REQUIRED*expected
                      or reviewed!=stats.get("reviewed")
                      or fresh!=stats.get("price_fresh"))
        coverage_note = (f"Financial reviews: {reviewed}/{expected}; "
                         f"current-session price records: {fresh}/{expected}.")
    ranked = [] if incomplete else _ranked(profile, records, stats, day, watch_only=no_candidates)
    quotes = {} if incomplete else (quotes or {})
    if profile == "conservative" and len(ranked) == 5:
        return _large_cap_telegram_print(ranked, day, now, breadth, quotes, cap)
    label = (f"As of {day.isoformat()} close" if day == now.date()
             else f"As of {day.isoformat()} — next update after market close")
    if quotes:
        latest = max(stamp for _price, stamp in quotes.values())
        label = (f"As of {latest.strftime('%d %b %H:%M')} IST (verified quotes); "
                 f"trade levels: {day.isoformat()} close")
    lines = [
        "━━━━━━━━━━━━━━━━━━━━━━━",
        "📊 <b>MSK MARKET UPDATE</b>",
        f"<b>{segment} | {index}</b>",
        f"📅 {now.strftime('%d %b %Y')} | {label}",
        "",
        "🎯 <b>TOP 5 RANKED CANDIDATES</b>",
        "━━━━━━━━━━━━━━━━━━━━━━━",
    ]
    if no_candidates and not incomplete:
        lines.append("Index review complete. No stock met the Small Cap entry rules.")
        if coverage_note:
            lines.append(coverage_note)
    if incomplete:
        lines.append("Verified index research is incomplete. No ranking issued.")
        lines.append(coverage_note)
    elif len(ranked) < 5:
        if not no_candidates:
            lines.append(f"NO QUALIFYING SETUP TODAY: {len(ranked)}/5 companies "
                         "have complete financial, price, risk and liquidity evidence.")
    else:
        for i, (score, sym, sector, t) in enumerate(ranked, 1):
            entry, sl, t1, t2 = (_num(t[k]) for k in ("entry", "sl", "t1", "t2"))
            risk = _num(t.get("risk_pct"))
            notes = list(t.get("signal_reasons") or [])
            confirmed = (t.get("signal") == "CONDITIONAL BUY" and day == now.date()
                         and risk <= cap and t.get("breakout_confirmed") is True
                         and t.get("trend_confirmed") is True
                         and _num(t.get("volx")) is not None
                         and _num(t.get("volx")) >= 1)
            status = "BUY" if confirmed else "WAIT"
            if risk > cap and "stop_risk_above_profile_limit" not in notes:
                notes.append("stop_risk_above_profile_limit")
            labels = {
                "breakout_not_confirmed": "breakout unconfirmed",
                "trend_not_confirmed": "trend unconfirmed",
                "stop_risk_above_profile_limit": f"stop risk {risk:.1f}% > {cap:.0f}% limit",
                "rsi_below_54": "RSI below 54",
                "adx_below_18": "ADX below 18",
            }
            reason = ("breakout, trend and volume confirmed at the last close"
                      if confirmed else "; ".join(labels.get(k, str(k).replace("_", " "))
                                                   for k in notes[:3]))
            if status == "WAIT" and not reason:
                reason = "requires fresh completed-session breakout confirmation"
            # The range is purely an observation band, never a BUY order.
            high = round(entry * 1.005, 2)
            rr = (t1 - entry) / (entry - sl)
            if sym in quotes:
                live_price, stamp = quotes[sym]
                reason += (f"; LTP ₹{live_price:,.2f} at "
                           f"{stamp.strftime('%H:%M')} IST (not a breakout confirmation)")
            lines.extend([
                "",
                f"<b>{i}. {html.escape(sym)} | Score {score:.1f}/100</b>",
                f"Sector: {html.escape(sector)}",
                f"Entry: ₹{entry:,.2f}–{high:,.2f} | SL: ₹{sl:,.2f}",
                f"T1: ₹{t1:,.2f} | T2: ₹{t2:,.2f}",
                f"R:R = 1:{rr:.1f} at trigger | Status: <b>{status}</b>",
                f"Reason: {html.escape(reason)}",
            ])
    lines.extend(["", "━━━━━━━━━━━━━━━━━━━━━━━",
                  "🧠 <b>MARKET CONTEXT</b>"])
    if incomplete:
        lines.append("Current-session stock levels are not fully verified.")
    else:
        lines.extend(_context(breadth, day, segment, cap))
    lines.extend(["", "✅ <b>ACTION SUMMARY</b>"])
    if len(ranked) == 5:
        watch = ", ".join(f"{sym} >₹{_num(t['entry']):,.2f}" for _, sym, _, t in ranked)
        lines.append("Watch: " + watch)
        lines.append("Enter only after confirmed breakout, supporting volume and stop risk within limit.")
    elif incomplete:
        lines.append("WAIT — awaiting verified data recovery and report refresh.")
    else:
        lines.append("Keep a WAIT stance until five data-complete, liquid candidates emerge.")
        lines.append("No BUY signal from missing or stale evidence.")
    lines.extend(["", "⛔ STATUS: " + (VERDICT_INCOMPLETE if incomplete else
                                     VERDICT_FIVE if len(ranked) == 5 else VERDICT_NONE),
                  f"📍 Data as of {day.isoformat()}. Educational purposes only.",
                  "━━━━━━━━━━━━━━━━━━━━━━━"])
    out = "\n".join(lines)
    if len(out) > 4096:
        raise ValueError("report_exceeds_telegram_limit")
    return out


def render_latest_profile(profile, *, now=None):
    """Always re-read saved per-company evidence; never replay a 'sent today' flag."""
    if profile not in NAMES:
        raise ValueError("unknown_profile")
    from overnight_index_reports import EvidenceStore, readiness_check, _session
    now = now or datetime.now(IST)
    session = _session(now=now)
    with EvidenceStore() as store:
        report = store.get_report(profile, day=session)
        if not report:
            raise ValueError("no_current_completed_market_session")
        if profile in ("moderate", "aggressive"):
            # Midcap150 and Smallcap250 old ledgers must never be relabeled
            # as current official 100-member rankings. Verify exact session,
            # membership count, issuer hash, full review and fresh coverage.
            if not readiness_check(store, session, (profile,), allow_no_candidates=True)["ready"]:
                kind = "midcap100" if profile == "moderate" else "smallcap100"
                raise ValueError(kind + "_index_evidence_not_ready")
        rows = store.rows(report["day"], profile)
    breadth = None
    try:
        from market_breadth import _load_daily_snapshot
        breadth = _load_daily_snapshot(str(report["day"]))
    except (ValueError, RuntimeError, OSError, ImportError, KeyError, TypeError):
        pass
    no_candidates = report["state"] == "NO_CANDIDATES"
    candidates = _ranked(profile, rows, report["stats"], session, watch_only=no_candidates)
    quotes = (_intraday_quotes([sym for _score, sym, _sector, _tech in candidates], now)
              if len(candidates) == 5 else {})
    return format_report(profile, rows, report["stats"], session,
                         now=now, breadth=breadth, quotes=quotes, no_candidates=no_candidates)
