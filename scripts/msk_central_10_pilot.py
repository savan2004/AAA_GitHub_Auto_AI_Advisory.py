"""Bounded batch of up to ten public equities; shadow QA, no Telegram.

Existing MSK history, technical and financial adapters are reused. History
shape and latest bar match are measured separately from complete historical
independent verification. Financial secondary-provider availability is not
official field-level verification.
"""
import argparse
from datetime import date
import json
import math

PILOT = ("RELIANCE","TCS","INFY","HDFCBANK","ICICIBANK","SBIN",
         "LT","BHARTIARTL","ITC","DMART")


def technical_values(frame):
    """Compute separate indicator groups; one missing field does not hide others."""
    from msk_chart_release import wilder_rsi
    from msk_indicator_math import ema, macd, directional_series
    close = frame.Close
    values = {}
    def add(name, fn):
        try:
            values[name] = float(fn())
        except Exception:
            pass
    add("rsi14",lambda:wilder_rsi(close)[-1])
    add("ema20",lambda:ema(close,20).iloc[-1])
    add("sma50",lambda:close.rolling(50).mean().iloc[-1])
    add("sma200",lambda:close.rolling(200).mean().iloc[-1])
    try:
        line, signal, _ = macd(close)
        add("macd",lambda:line.iloc[-1])
        add("macd_signal",lambda:signal.iloc[-1])
    except Exception:
        pass
    try:
        atr, adx, _, _ = directional_series(frame.High, frame.Low, close)
        add("atr14",lambda:atr.iloc[-1])
        add("adx14",lambda:adx.iloc[-1])
    except Exception:
        pass
    return values


def financial_status(statements):
    if not statements:
        return "missing"
    if (statements.get("freshness") or {}).get("status") != "FRESH":
        return "stale_or_undated"
    quarters = statements.get("quarters") or []
    if not quarters:
        return "missing"
    try:
        if any(isinstance(quarters[-1].get(k),bool) or not math.isfinite(float(quarters[-1].get(k)))
               for k in ("revenue","net_profit","eps")):
            return "partial"
    except (ValueError,TypeError):
        return "partial"
    return "fresh_secondary_candidate"


def recover_independent_history(symbol, session, recovery, *, usable, alternate=None):
    """Reuse #292's two-session official overlap check, only for missing work.

    The existing 200-bar pilot gate remains in the caller. No short history,
    different price basis, or unverified alternate is promoted.
    """
    if alternate is None:
        from overnight_index_sources import _verified_full_history_alternate
        alternate = _verified_full_history_alternate
    try:
        candidate = alternate(symbol, session, recovery)
        return candidate if usable(candidate) else None
    except Exception:
        return None


def recover_longer_independent_history(symbol, session, recovery, *, usable):
    """Request a full year from the existing alternate adapter, shadow only.

    Its default 260 calendar days can yield only ~176 sessions. Preserve its
    identity/shape checks and the same two-session official overlap contract.
    """
    from overnight_index_sources import fetch_tej_history, _verified_full_history_alternate
    from datetime import timedelta
    import requests
    class ExtendedWindow:
        def get(self, url, *, params, **kwargs):
            return requests.get(url, params={**params,
                "from":(session-timedelta(days=365)).isoformat()}, **kwargs)
    return recover_independent_history(symbol,session,recovery,usable=usable,
        alternate=lambda s,d,r:_verified_full_history_alternate(s,d,r,providers=(
            ("TejHQ full-year / NSE bhavcopy",lambda:fetch_tej_history(s,d,http=ExtendedWindow())),)))


def recover_rejected_latest(symbol, session, history, recovery, *, dependencies=None):
    """Replace a rejected final observation only through official overlap.

    Keep the historical prefix; require its exact preceding exchange session,
    the existing strict OHLCV/previous-close and corporate-action checks,
    and a verified final bar. Never increase the number of observed sessions.
    """
    if dependencies is None:
        from portfolio_doctor_live import previous_doctor_session
        from msk_chart_release import validated_daily_history
        from smart_chart_eod_recovery import stitch_final_day
        from portfolio_doctor_bhavcopy import official_daily_bar_matches
        dependencies = (previous_doctor_session, validated_daily_history,
                        stitch_final_day, official_daily_bar_matches)
    previous_session, validate, stitch, matches = dependencies
    try:
        if history is None or len(history) < 2 or history.index[-1].date() != session:
            return None
        ticker = symbol + ".NS"
        latest = recovery.archives.get(session, {}).get(ticker)
        if not latest or matches(history.iloc[-1], latest):
            return None
        previous = previous_session(session)
        prefix = validate(history.iloc[:-1], str(previous))
        if prefix is None or len(prefix) != len(history) - 1:
            return None
        if previous not in recovery.archives:
            recovery.archives[previous] = recovery.fetch(previous, recovery.symbols)
        prior = recovery.archives[previous].get(ticker)
        if not prior:
            return None
        # The rejected final observation is not an incomplete-candle anchor.
        prefix.attrs.pop("target_observed_fields", None)
        candidate = stitch(prefix, previous, session, prior, latest)
        if (candidate is not None and len(candidate) == len(history)
                and candidate.index[-1].date() == session
                and matches(candidate.iloc[-1], latest)):
            return candidate
    except Exception:
        pass
    return None


def run(session, *, fetch_roster=None, fetch_archive=None, fetch_histories=None,
        fetch_statements=None, symbols=PILOT, roster_urls=None, roster_parser=None):
    symbols = tuple(symbols)
    if not 1 <= len(symbols) <= 10 or len(set(symbols)) != len(symbols):
        raise ValueError("batch must contain 1–10 unique stocks")
    from scripts.msk_central_500_evidence import ROSTERS, fetch, _roster_details
    from smart_chart_eod_recovery import final_archive_rows, ArchiveRecovery, yahoo_host_history
    from market_data import bulk_history
    from msk_chart_release import validated_daily_history
    from portfolio_doctor_bhavcopy import official_daily_bar_matches
    from research_data import get_statements
    from research_filing_evidence import reconcile_official_quarter

    fetch_roster = fetch_roster or fetch
    fetch_archive = fetch_archive or final_archive_rows
    fetch_histories = fetch_histories or bulk_history
    fetch_statements = fetch_statements or get_statements
    roster = {}
    roster_source = None
    for url in (roster_urls or ROSTERS):
        try:
            roster, series, _ = (roster_parser or _roster_details)(fetch_roster(url, 2_000_000))
            if all(s in roster for s in symbols):
                roster_source = url
                break
        except Exception:
            continue
    if not roster_source:
        return {"status":"withheld_roster","target":len(symbols),"stocks":{}}
    try:
        official = fetch_archive(session, [s+".NS" for s in symbols if series[s]=="EQ"])
    except Exception:
        official = {}
    try:
        frames = fetch_histories(symbols, period="1y", chunk_size=10, retries=0,
                                 adjusted=False, max_fallbacks=10, download_timeout=10)
    except Exception:
        frames = {}
    # Reuse the existing shared, bounded official trailing-session repair.
    recovery = ArchiveRecovery([s+'.NS' for s in symbols if series[s]=="EQ"], session, fetch=fetch_archive)
    recovery.archives[session] = official
    rows = {}
    for sym in symbols:
        entry = {"isin":roster[sym], "history_bars":0,"history_shape_valid":False,
                 "latest_raw_ohlcv_match":False, "technical_calculated":False,
                 "financial_status":"missing", "official_quarter_comparison":"not_attempted"}
        try:
            if series[sym] != "EQ":
                raise ValueError("non-EQ series requires exact-series history evidence")
            original = frames.get(sym)
            diagnostics = {}
            data = validated_daily_history(original, str(session), diagnostics=diagnostics)
            entry["initial_history_rejections"] = diagnostics
            entry["history_recovery"] = "not_needed"
            def matched(frame):
                return (frame is not None and len(frame) > 0 and
                        frame.index[-1].date() == session and
                        official_daily_bar_matches(frame.iloc[-1], official.get(sym+".NS")))
            def usable(frame):
                return matched(frame) and len(frame) >= 200
            if data is not None and not matched(data):
                corrected = recover_rejected_latest(sym, session, data, recovery)
                if matched(corrected):
                    data = corrected
                    entry["history_recovery"] = "official_rejected_final_bar_reconciled"
            if not usable(data) and original is not None:
                repaired = recovery(sym+".NS", original)
                if usable(repaired):
                    data = repaired
                    entry["history_recovery"] = "official_trailing_session"
            if not usable(data):
                alternate = yahoo_host_history(sym+".NS", str(session), recover=recovery)
                alternate = validated_daily_history(alternate, str(session))
                if usable(alternate):
                    data = alternate
                    entry["history_recovery"] = "alternate_chart_host"
                else:
                    # Existing #292 has a separate full-history recovery
                    # path for no_verified_trailing_anchor. It independently
                    # checks the current AND prior official archive. Do not
                    # make this call for histories already satisfying the gate.
                    independent = recover_independent_history(sym, session, recovery, usable=matched)
                    # A short, independently matched history still proves the
                    # final price bar; it never proves SMA200 or full technicals.
                    if independent is not None and (not matched(data) or len(independent) > len(data)):
                        data = independent
                        entry["history_recovery"] = "independent_history_official_overlap"
                    elif entry["history_recovery"] == "not_needed":
                        entry["history_recovery"] = "withheld"
            if not usable(data) and (data is None or len(data) < 200):
                longer = recover_longer_independent_history(sym,session,recovery,usable=usable)
                if longer is not None:
                    data = longer
                    entry["history_recovery"] = "full_year_independent_official_overlap"
            if data is not None:
                entry["history_bars"] = len(data)
                entry["history_shape_valid"] = True
                entry["latest_raw_ohlcv_match"] = official_daily_bar_matches(
                    data.iloc[-1], official.get(sym+".NS"))
                # Large raw price discontinuities are leads, not evidence of
                # a split or demerger. Withhold technicals until reviewed.
                changes = data.Close.pct_change().dropna()
                entry["corporate_action_suspected"] = bool((changes.abs() >= .40).any())
                if entry["corporate_action_suspected"]:
                    entry["technical_status"] = "corporate_action_review"
                    from msk_central_corporate_feed_v4 import collect
                    entry["corporate_action_discovery"] = collect(sym,roster[sym],session)
                    if entry["latest_raw_ohlcv_match"]:
                        from msk_central_post_event_v4 import reviewed_event, post_event_slice
                        from msk_central_technical_v4 import assess
                        proof = reviewed_event(sym,roster[sym],session)
                        if proof:
                            entry["reviewed_corporate_event"] = proof
                            effective = date.fromisoformat(proof["effective"])
                            ticker = sym+".NS"
                            if effective not in recovery.archives:
                                recovery.archives[effective] = recovery.fetch(effective,recovery.symbols)
                            event_bar = recovery.archives[effective].get(ticker)
                            tail = post_event_slice(data,effective=effective,session=session,
                                matches_latest=lambda bar:official_daily_bar_matches(bar,official.get(ticker)),
                                matches_event=lambda bar:official_daily_bar_matches(bar,event_bar))
                            if tail is not None:
                                entry["post_event_technical"] = {
                                    "basis":"raw_post_demerger_only",
                                    "bars":len(tail),"start":effective.isoformat(),
                                    "checks":assess(tail.High,tail.Low,tail.Close,technical_values(tail)),
                                    "full_history_adjustment_verified":False}
                elif entry["latest_raw_ohlcv_match"]:
                    from msk_central_technical_v4 import assess
                    checks = assess(data.High,data.Low,data.Close,technical_values(data))
                    entry["indicator_checks"] = checks
                    entry["technical_calculated"] = (len(data)>=200 and
                        all(v=="reference_match" for v in checks.values()))
                    entry["technical_status"] = ("calculated" if entry["technical_calculated"]
                        else "insufficient_bars_for_sma200" if len(data)<200
                        else "indicator_validation_failed")
                else:
                    entry["technical_status"] = "unverified_latest_bar"
        except Exception as exc:
            entry["history_error"] = type(exc).__name__
        try:
            stm = fetch_statements(sym,today=session)
            entry["financial_status"] = financial_status(stm)
            if stm:
                comparison = reconcile_official_quarter(sym, stm)
                entry["official_quarter_comparison"] = comparison.get("status","unknown")
        except Exception as exc:
            entry["financial_error"] = type(exc).__name__
        if entry["financial_status"] != "fresh_secondary_candidate":
            from msk_central_primary_quarter_v4 import recover
            entry["primary_quarter_recovery"] = recover(sym,roster[sym],session)
        rows[sym] = entry
        print("MSK_BATCH_STOCK "+json.dumps({"symbol":sym,**entry},sort_keys=True),flush=True)
    counts = {k:sum(r[k] is True for r in rows.values())
              for k in ("history_shape_valid","latest_raw_ohlcv_match","technical_calculated")}
    counts["fresh_financial_candidates"] = sum(r["financial_status"]=="fresh_secondary_candidate" for r in rows.values())
    counts["partial_official_quarter_matches"] = sum(r["official_quarter_comparison"]=="partial_match" for r in rows.values())
    return {"target":10,"session":str(session),"roster_source":roster_source,"stocks":rows,
            "counts":counts,"status":"pilot_observed" if counts["technical_calculated"]==len(symbols)
            and counts["fresh_financial_candidates"]==len(symbols) else "pilot_incomplete",
            "full_history_independently_verified":False,
            "full_fundamentals_independently_verified":False}


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--session",required=True,type=date.fromisoformat)
    p.add_argument("--recovery-file",default="msk_ai_missing_data.json")
    args=p.parse_args()
    result=run(args.session)
    from msk_central_missing_v4 import build_recovery_bank, write_recovery_bank
    bank = build_recovery_bank(result, args.session)
    write_recovery_bank(args.recovery_file, bank)
    print("MSK_AI_RECOVERY_BANK "+json.dumps(bank,sort_keys=True),flush=True)
    print("MSK_10_PILOT "+json.dumps(result,sort_keys=True),flush=True)
    raise SystemExit(0 if result["status"]=="pilot_observed" else 1)
