"""Read-only retrospective Yahoo full-vs-incremental history probe.

No database, Telegram, alternative providers, cache writes or trading actions.
The historical prefix is reconstructed from the full response, NOT a stored
prior snapshot. This measures provider parity, not independent NSE accuracy
or production speed. Supply independently confirmed completed NSE sessions.
"""
import argparse
from datetime import date, datetime
import json
import re
from time import perf_counter
from zoneinfo import ZoneInfo

import pandas as pd

from market_data import bulk_history, to_yahoo
from msk_chart_release import validated_daily_history
from msk_history_incremental_pilot import merge_verified_history


def bounded_same_provider_fetch(symbols,period,*,fetch=bulk_history,**options):
    """Retry at most three absent batch results serially; preserve source parity.

    No alternative provider or adjusted prices. Never replace a valid response.
    The downstream probe still requires exact full/delta and official overlaps.
    """
    if (period not in ("1y","5d") or options.get("adjusted") is not False
            or options.get("max_fallbacks")!=0 or options.get("cache_ttl")!=0):
        raise ValueError("raw uncached same-provider probe required")
    symbols=list(symbols)
    if not 1<=len(symbols)<=10 or len(set(symbols))!=len(symbols):
        raise ValueError("bounded unique sample required")
    frames=dict(fetch(symbols,period=period,**options) or {})
    absent=[s for s in symbols if frames.get(s) is None or frames[s].empty][:3]
    for symbol in absent:
        single=fetch([symbol],period=period,**{**options,"chunk_size":1,"retries":0})
        frame=(single or {}).get(symbol)
        if frame is not None and not frame.empty:
            frames[symbol]=frame
    return frames


def run_probe(symbols, previous_session, new_sessions, fetch=bulk_history):
    symbols = list(dict.fromkeys(str(s).strip().upper() for s in symbols))
    if not 1 <= len(symbols) <= 10 or any(
        not re.fullmatch(r"[A-Z0-9&-]+(?:\.NS)?", s) for s in symbols
    ) or len({to_yahoo(s) for s in symbols}) != len(symbols):
        raise ValueError("Supply 1-10 distinct NSE equity tickers")
    prior = date.fromisoformat(previous_session)
    days = [date.fromisoformat(s) for s in new_sessions]
    if not days or days != sorted(set(days)) or days[0] <= prior:
        raise ValueError("Supply ascending, distinct completed sessions after prior")
    session = days[-1].isoformat()
    options = dict(chunk_size=len(symbols), retries=0, max_fallbacks=0,
                   cache_ttl=0, adjusted=False, download_timeout=12)
    start = perf_counter()
    full = bounded_same_provider_fetch(symbols, "1y", fetch=fetch, **options)
    full_seconds = perf_counter() - start
    start = perf_counter()
    delta = bounded_same_provider_fetch(symbols, "5d", fetch=fetch, **options)
    delta_seconds = perf_counter() - start
    results = {}
    for symbol in symbols:
        baseline = validated_daily_history(full.get(symbol), session)
        incoming = delta.get(symbol)
        record = {"status": "withheld", "full_rows": 0 if baseline is None else len(baseline),
                  "delta_rows": 0 if incoming is None else len(incoming)}
        results[symbol] = record
        if baseline is None or incoming is None:
            record["reason"] = "missing_or_invalid_provider_history"
            continue
        # Exclude current/future candles before comparison. The merge still
        # requires every explicitly supplied new session and an exact overlap.
        incoming = incoming.loc[incoming.index <= pd.Timestamp(session)].copy()
        previous = baseline.loc[baseline.index <= pd.Timestamp(prior)].copy()
        merged = merge_verified_history(previous, incoming, prior.isoformat(),
                                        session, [d.isoformat() for d in days])
        if merged is None:
            record["reason"] = "incremental_validation_rejected"
            continue
        try:
            pd.testing.assert_frame_equal(merged, baseline, check_exact=True,
                                          check_dtype=False, check_freq=False)
        except AssertionError:
            record["reason"] = "full_history_mismatch"
            continue
        record["status"] = "matched"
        record["merged_rows"] = len(merged)
    matched = sum(r["status"] == "matched" for r in results.values())
    return {"mode": "retrospective_same_provider_not_live_certification",
            "provider": "Yahoo unadjusted only", "previous_session": prior.isoformat(),
            "session": session, "expected_sessions": [d.isoformat() for d in days],
            "requested": len(symbols), "matched": matched, "withheld": len(symbols)-matched,
            "full_fetch_seconds": round(full_seconds, 3),
            "delta_fetch_seconds": round(delta_seconds, 3), "symbols": results}


def recover_missing_prior_seed(symbols, frames, *, prior, references, fetch=bulk_history):
    """Retry up to three absent or independently rejected historical prefixes.

    Preserve matching inputs. The recovered prefix is not raw probe parity;
    callers must still compare the separately fetched delta and final archive.
    """
    from portfolio_doctor_bhavcopy import official_daily_bar_matches
    if not 1 <= len(symbols) <= 10 or len(set(symbols)) != len(symbols):
        raise ValueError("bounded unique sample required")
    def accepted(symbol, frame):
        prefix = validated_daily_history(frame, prior.isoformat())
        return (prefix is not None and len(prefix) >= 60
                and symbol in references
                and official_daily_bar_matches(prefix.iloc[-1], references[symbol]))
    missing = [s for s in symbols if s in references and not accepted(s, frames.get(s))][:3]
    result = {}
    for symbol in missing:
        try:
            incoming = fetch([symbol], period="1y", chunk_size=1, retries=0,
                             max_fallbacks=0, cache_ttl=0, adjusted=False,
                             download_timeout=12)
            frame = (incoming or {}).get(symbol)
            if accepted(symbol, frame):
                result[symbol] = frame
        except (ValueError, TypeError, KeyError, AttributeError, OSError):
            continue
    return result


def reconcile_public_final_bar(frame, *, prior, latest, prior_day, session, now):
    """Reject a divergent last candle and recover only with exact prior overlap.

    Raw provider agreement is a separate result. An official replacement never
    constitutes independent agreement for the replaced candle.
    """
    from portfolio_doctor_bhavcopy import official_daily_bar_matches
    if not prior or not latest or frame is None:
        return None
    try:
        if (not isinstance(frame.index, pd.DatetimeIndex)
                or frame.index.hasnans or not frame.index.is_unique
                or not frame.index.is_monotonic_increasing
                or len(set(frame.index.date)) != len(frame)):
            return None
        current = validated_daily_history(frame, session.isoformat())
        if current is not None and official_daily_bar_matches(current.iloc[-1], latest):
            return None  # already matching, not a recovery
        prefix = validated_daily_history(frame, prior_day.isoformat())
        if prefix is None or not official_daily_bar_matches(prefix.iloc[-1], prior):
            return None
        # The current provider candle is the rejected observation. Rebuild the
        # final bar from the independently verified official archive instead
        # of routing through the generic stitcher, which is intentionally
        # stricter about missing-day recovery and may reject a present-but-
        # divergent current candle. The prior history remains untouched.
        from portfolio_doctor_live import verified_completed_daily_frame
        # Validate only the retained prefix. A malformed or incomplete
        # provider candle on the rejected current session must not poison a
        # recovery that is independently anchored to the prior NSE session.
        original = validated_daily_history(frame, prior_day.isoformat())
        if original is None or original.index[-1].date() != prior_day:
            return None
        if not official_daily_bar_matches(original.iloc[-1], prior):
            return None
        prior_close = float(prior["Close"])
        previous_close = float(latest.get("PreviousClose"))
        latest_open = float(latest["Open"])
        if (abs(previous_close - prior_close) > .05 + 1e-9
                or abs(latest_open / previous_close - 1) > .40):
            return None
        row = pd.DataFrame(
            [{field: latest[field] for field in ("Open", "High", "Low", "Close", "Volume")}],
            index=pd.DatetimeIndex([pd.Timestamp(session)]))
        repaired = pd.concat([original, row])
        repaired = validated_daily_history(repaired, session.isoformat())
        if (repaired is None or len(repaired) != len(prefix) + 1
                or not official_daily_bar_matches(repaired.iloc[-1], latest)):
            return None
        pd.testing.assert_frame_equal(repaired.iloc[:-1], prefix, check_exact=True,
                                      check_dtype=False, check_freq=False,
                                      check_names=False)
        return repaired
    except (AssertionError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        return None


def recovered_incremental_parity(full, delta, repaired, *, prior, latest, prior_day, session):
    """Compare a separately captured delta to the repaired full history.

    Remove only a missing/rejected final observation, prove exact overlap
    across the remaining delta, and use the same dated official final row.
    This is recovery parity, not independent final-candle corroboration.
    """
    from msk_chart_release import REQUIRED
    from portfolio_doctor_bhavcopy import official_daily_bar_matches
    try:
        if repaired is None or delta is None or delta.empty:
            return False
        if (not isinstance(delta.index, pd.DatetimeIndex) or delta.index.hasnans
                or not delta.index.is_unique or not delta.index.is_monotonic_increasing
                or len(set(delta.index.date)) != len(delta) or not delta.columns.is_unique):
            return False
        prefix = validated_daily_history(full, prior_day.isoformat())
        if prefix is None or not official_daily_bar_matches(prefix.iloc[-1], prior):
            return False
        overlap = delta.loc[delta.index <= pd.Timestamp(prior_day), list(REQUIRED)].copy()
        if overlap.empty or overlap.index[-1] != pd.Timestamp(prior_day):
            return False
        if not official_daily_bar_matches(overlap.iloc[-1], prior):
            return False
        row = pd.DataFrame([{k: latest[k] for k in REQUIRED}],
                           index=[pd.Timestamp(session)])
        merged = merge_verified_history(prefix, pd.concat([overlap, row]),
            prior_day.isoformat(), session.isoformat(), [session.isoformat()])
        if merged is None:
            return False
        pd.testing.assert_frame_equal(merged, repaired, check_exact=True,
                                      check_dtype=False, check_freq=False)
        return True
    except (AssertionError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols", nargs="+", required=True)
    parser.add_argument("--previous-session", required=True)
    parser.add_argument("--sessions", nargs="+", required=True,
                        help="Every independently confirmed completed NSE session after prior")
    args = parser.parse_args()
    try:
        # Conservative: do not use today's candle even after market close.
        if any(date.fromisoformat(s) >= datetime.now(ZoneInfo("Asia/Kolkata")).date()
               for s in [args.previous_session, *args.sessions]):
            raise ValueError("Use completed sessions before today's IST date")
        report = run_probe(args.symbols, args.previous_session, args.sessions)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["matched"] == report["requested"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
