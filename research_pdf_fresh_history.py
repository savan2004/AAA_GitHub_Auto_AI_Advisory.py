"""Strict, PDF-only recovery for a lagging completed NSE daily candle.

Never combines candles from different price providers, fills missing dates,
or publishes yesterday's prices as the required EOD session.
"""
import logging
import math
import pandas as pd

LOG = logging.getLogger("msk_research_pdf_prices")

def expected_research_pdf_session(*, central_evidence=None):
    """Use the exact frozen completed-session contract admitted by central evidence."""
    if central_evidence is not None:
        from datetime import date, timedelta
        as_of = getattr(central_evidence, "as_of", None)
        completed = getattr(central_evidence, "completed_session", None)
        if type(as_of) is not date or not callable(completed):
            raise ValueError("central evidence session contract required")
        for offset in range(15):
            candidate = as_of - timedelta(days=offset)
            try:
                if completed(candidate) is True:
                    return candidate
            except Exception:
                continue
        raise ValueError("no completed session admitted by central evidence")
    from market_breadth import expected_completed_session
    return expected_completed_session()

REQUIRED = ("Open", "High", "Low", "Close", "Volume")


def normalize_real_history(history, expected_session, minimum=200):
    if history is None or getattr(history, "empty", True):
        return None
    try:
        frame = history.copy()
        if isinstance(frame.columns, pd.MultiIndex):
            # Only one symbol can be accepted. Reject ambiguous multi-symbol data.
            names = frame.columns.get_level_values(0)
            if set(REQUIRED).issubset(set(names)):
                if len(set(frame.columns.get_level_values(1))) != 1:
                    return None
                frame.columns = names
            else:
                return None
        if not set(REQUIRED).issubset(frame.columns):
            return None
        frame = frame.loc[:, REQUIRED].copy()
        dates = pd.DatetimeIndex(pd.to_datetime(frame.index))
        if dates.tz is not None:
            dates = dates.tz_convert("Asia/Kolkata").tz_localize(None)
        frame.index = dates.normalize()
        if frame.index.hasnans or frame.index.has_duplicates or not frame.columns.is_unique:
            return None
        frame = frame.sort_index()
        for name in REQUIRED:
            frame[name] = pd.to_numeric(frame[name], errors="coerce")
        frame = frame.replace([float("inf"), float("-inf")], float("nan")).dropna()
        frame = frame[frame.index <= pd.Timestamp(expected_session)]
        if (len(frame) < minimum
                or frame.index[-1].date().isoformat() != str(expected_session)):
            return None
        if not ((frame.loc[:, ["Open", "High", "Low", "Close"]] > 0).all().all()
                and (frame["Volume"] >= 0).all()
                and (frame["High"] >= frame[["Open", "Close", "Low"]].max(axis=1)).all()
                and (frame["Low"] <= frame[["Open", "Close", "High"]].min(axis=1)).all()):
            return None
        return frame
    except (TypeError, ValueError, KeyError, IndexError, AttributeError):
        return None


def _recover_official_day(symbol, annual, expected_session, minimum, *, now=None):
    """Reuse the public Doctor archive parser; no synthetic or adjusted bars."""
    from datetime import date, datetime
    from portfolio_doctor_live import IST, expected_doctor_session, previous_doctor_session
    from portfolio_doctor_bhavcopy import fetch_nse_bhavcopy_rows, stitch_one_verified_day
    try:
        now = now or datetime.now(IST)
        expected = date.fromisoformat(str(expected_session))
        if expected_doctor_session(now) != expected:
            return None
        previous = previous_doctor_session(expected)
        # Refuse to overwrite any existing target-session observation.
        if annual is None or any(d == expected for d in pd.DatetimeIndex(annual.index).date):
            return None
        prior_frame = normalize_real_history(annual, str(previous), minimum=minimum-1)
        if prior_frame is None:
            return None
        latest = fetch_nse_bhavcopy_rows(expected, [symbol]).get(symbol)
        prior = fetch_nse_bhavcopy_rows(previous, [symbol]).get(symbol)
        if not latest or not prior:
            return None
        observed = prior_frame.iloc[-1]
        if any(abs(float(observed[k])-float(prior[k])) > .05
               for k in ("Open", "High", "Low", "Close")):
            return None
        if float(observed["Volume"]) != float(prior["Volume"]):
            return None
        merged = stitch_one_verified_day(prior_frame, prior=prior, latest=latest,
            previous_day=previous, expected_day=expected, now=now)
        return normalize_real_history(merged, expected_session, minimum=minimum)
    except Exception as exc:
        LOG.warning("MSK_PDF_OFFICIAL_RECOVERY_FAILED symbol=%s type=%s",
                    symbol, type(exc).__name__)
        return None


def _alternate_history(symbol, expected_session, minimum):
    """Bounded unadjusted Yahoo downloads, then official one-day recovery."""
    from market_data import _download_chunk
    ticker = symbol + ".NS"
    annual = _download_chunk([ticker], "1y", retries=0, adjusted=False,
                             timeout=12).get(ticker)
    fresh = normalize_real_history(annual, expected_session, minimum=minimum)
    if fresh is not None:
        return fresh
    # A genuine recent window may cover a non-publisher issuer's 60-bar gate.
    if minimum <= 60:
        recent = _download_chunk([ticker], "6mo", retries=0, adjusted=False,
                                 timeout=12).get(ticker)
        fresh = normalize_real_history(recent, expected_session, minimum=minimum)
        if fresh is not None:
            return fresh
    return _recover_official_day(symbol, annual, expected_session, minimum)


def reconcile_pdf_history(symbol,history,expected_session,official,*,prior_fetch=None,now=None):
    """Strict pre-render check against exact-session official OHLCV.

    A conflicting final candle is removed only when the preceding raw bar
    matches the official previous session and continuity is demonstrated.
    Never change an observed historical bar or accept an unverified replacement.
    """
    from datetime import date,datetime
    from portfolio_doctor_live import IST,previous_doctor_session,expected_doctor_session
    from portfolio_doctor_bhavcopy import (official_daily_bar_matches,
        reconcile_rejected_current_day)
    from research_pdf_price_guard import public_pdf_reference
    minimum=200 if symbol in ("SBIN","DLF") else 60
    expected=date.fromisoformat(str(expected_session))
    current=normalize_real_history(history,expected_session,minimum=minimum)
    if current is not None and official_daily_bar_matches(current.iloc[-1],official):
        return current
    try:
        now=now or datetime.now(IST)
        if expected_doctor_session(now)!=expected:
            return None
        previous=previous_doctor_session(expected)
        # Recheck exact prior OHLCV before stitching a conflicting or missing
        # final bar. No substitution of another exchange or reporting date.
        fetch=prior_fetch or public_pdf_reference
        prior=fetch(previous,[symbol]).get(symbol)
        if not prior or not official:
            return None
        base=normalize_real_history(history,str(previous),minimum=minimum-1)
        if base is None or not official_daily_bar_matches(base.iloc[-1],prior):
            return None
        repaired=reconcile_rejected_current_day(base,prior=prior,latest=official,
            previous_day=previous,expected_day=expected,now=now)
        result=normalize_real_history(repaired,expected_session,minimum=minimum)
        return result if result is not None and official_daily_bar_matches(result.iloc[-1],official) else None
    except Exception as exc:
        LOG.warning("MSK_PDF_RECONCILIATION_FAILED symbol=%s type=%s",symbol,type(exc).__name__)
        return None


def verified_pdf_history(symbol, base_fetch, expected_session, alternate_fetch=None, *, central_gate=None, official_reference=None, prior_fetch=None):
    """Latest confirmed full-year issuer OHLCV; recover only if base is stale."""
    # Keep the existing publisher's full-year minimum. Other research reports
    # previously accepted 60 sessions; do not silently increase their minimum.
    minimum = 200 if symbol in ("SBIN", "DLF") else 60
    if central_gate is not None:
        from msk_central_research_adapter_v4 import ResearchCentralGate
        if not isinstance(central_gate, ResearchCentralGate):
            raise ValueError("explicit central research gate required")
    strict = official_reference is not None
    if strict and (not isinstance(official_reference,dict) or symbol not in official_reference):
        raise ValueError("Research report withheld: official daily reference missing")
    def normalize_candidate(frame):
        return (reconcile_pdf_history(symbol,frame,expected_session,official_reference[symbol],prior_fetch=prior_fetch)
                if strict else normalize_real_history(frame,expected_session,minimum=minimum))
    def accepted(frame):
        return frame is not None and (central_gate is None or central_gate.matches(
            symbol, frame, expected_session=expected_session))
    # Only the explicitly configured scheduled public-report worker uses disk
    # snapshots. Interactive and private calls preserve their existing path.
    import os
    snapshot = os.environ.get("MSK_PUBLIC_HISTORY_PATH", "")
    if snapshot and symbol in ("SBIN", "DLF") and alternate_fetch is None:
        from msk_public_incremental_history import refresh_public_history
        incremental = refresh_public_history(symbol, expected_session, snapshot)
        if incremental is not None:
            if central_gate is None and not strict:
                return incremental
            incremental = normalize_candidate(incremental)
            if accepted(incremental):
                return incremental
    try:
        original = base_fetch(symbol, "1y")
        verified = normalize_candidate(original)
    except Exception as exc:
        LOG.warning("MSK_PDF_PRIMARY_FAILED symbol=%s type=%s",
                    symbol, type(exc).__name__)
        verified = None
    if accepted(verified):
        return verified
    LOG.warning("MSK_PDF_STALE_PRIMARY symbol=%s required=%s", symbol, expected_session)

    if alternate_fetch is None:
        def alternate_fetch(ticker):
            return _alternate_history(ticker, expected_session, minimum)

    try:
        alternate = alternate_fetch(symbol)
        verified = normalize_candidate(alternate)
    except Exception as exc:
        LOG.warning("MSK_PDF_FRESH_ALT_FAILED symbol=%s type=%s",
                    symbol, type(exc).__name__)
        verified = None
    if not accepted(verified):
        raise ValueError(
            "Research report withheld: historical price session stale or "
            "unverified; no sufficient completed-session NSE OHLCV "
            "from either real source"
        )
    LOG.info("MSK_PDF_FRESH_ALT_ACCEPTED symbol=%s session=%s rows=%d",
             symbol, expected_session, len(verified))
    return verified
