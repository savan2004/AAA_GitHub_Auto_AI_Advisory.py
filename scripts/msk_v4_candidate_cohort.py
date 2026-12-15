"""Read-only V4 exact-session daily corroboration for a candidate admission cohort.

No database credentials, publication, synthetic bars or production flag changes.
The proposed extras are the first 200 sorted current Total Market EQ names
outside the reviewed core, checked against the official equity security master.
This is a candidate roster, not the owner's production admission configuration.
"""
import argparse
import csv
import hashlib
import io
import json
import math
import zipfile
from datetime import date, datetime
from decimal import Decimal

from msk_central_admission_v4 import verified_coverage
from msk_central_security_master_v4 import load_master
from scripts.msk_central_500_evidence import ARCHIVES, archive_rows, fetch
from scripts.msk_central_500_pilot import load_membership as load_core
from scripts.msk_central_750_pilot import ROSTERS, parse_total

FIELDS = ("Open", "High", "Low", "Close", "Volume")
COLUMNS = ("OPNPRIC", "HGHPRIC", "LWPRIC", "CLSPRIC", "TTLTRADGVOL")
PRICE_FIELDS = ("Open", "High", "Low", "Close")


def select_candidate(core, total, series, master, session):
    if (len(core) != 500 or len(set(core.values())) != 500
            or any(total.get(s) != i for s, i in core.items())):
        raise ValueError("exact 500-core identity mismatch")
    used = set(core.values())
    extras = {}
    for s in sorted(total.keys() - core.keys()):
        i = total[s]
        if (series.get(s) != "EQ" or i in used or s not in master
                or master[s][0] != i or master[s][1] > session):
            continue
        extras[s] = i
        used.add(i)
        if len(extras) == 200:
            break
    if len(extras) != 200:
        raise ValueError("200 verified candidate extra identities unavailable")
    return dict(core), extras


def official_bars(raw, session, identities, series):
    accepted, rejected = archive_rows(raw, identities, session, series=series,
                                      total_shadow=True)
    bars = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        member = next(m for m in z.infolist()
                      if not m.is_dir() and m.filename.lower().endswith(".csv"))
        with z.open(member) as stream, io.TextIOWrapper(stream, encoding="utf-8-sig") as t:
            for original in csv.DictReader(t):
                row = {str(k).strip().upper(): str(v).strip() for k, v in original.items()}
                sym = row["TCKRSYMB"].upper()
                if sym in accepted and row["SCTYSRS"].upper() == series[sym]:
                    bars[sym] = {f: Decimal(row[c]) for f, c in zip(FIELDS, COLUMNS)}
    if set(bars) != accepted:
        raise ValueError("official accepted-row extraction mismatch")
    return bars, sorted(rejected)


def compare_history(frame, day, reference, *, symbol, source,
                    identity_verified=True, identity_evidence="requested ticker mapping"):
    """Classify one raw source by exact identity, session, and OHLCV fields."""
    import pandas as pd

    result = {
        "symbol": symbol,
        "source": source,
        "expected_session": day.isoformat(),
        "identity": {
            "expected_symbol": symbol,
            "expected_provider_ticker": symbol + ".NS",
            "verified": bool(identity_verified),
            "evidence": identity_evidence,
        },
        "status": "missing_history",
        "observed_session": None,
        "expected_ohlcv": {},
        "observed_ohlcv": {},
        "mismatched_fields": [],
    }
    if not identity_verified:
        result["status"] = "identity_mismatch"
        return result
    if frame is None:
        return result
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        result["status"] = "empty_history"
        return result
    if not frame.columns.is_unique or not all(field in frame.columns for field in FIELDS):
        result["status"] = "missing_or_duplicate_columns"
        result["missing_fields"] = sorted(set(FIELDS) - set(frame.columns))
        return result
    if not isinstance(frame.index, pd.DatetimeIndex):
        result["status"] = "invalid_date_index"
        return result
    dates = frame.index
    if dates.hasnans:
        result["status"] = "invalid_date_index"
        return result
    if dates.tz is not None:
        dates = dates.tz_convert("Asia/Kolkata").tz_localize(None)
    dates = dates.normalize()
    if not dates.is_monotonic_increasing or not dates.is_unique:
        result["status"] = "duplicate_or_unsorted_sessions"
        return result
    target = pd.Timestamp(day)
    result["observed_session"] = dates[-1].date().isoformat()
    positions = [i for i, stamp in enumerate(dates) if stamp == target]
    if not positions:
        result["status"] = "session_missing"
        return result
    row = frame.iloc[positions[0]]
    mismatches = []
    for field in FIELDS:
        try:
            actual = float(row[field])
            expected = float(reference[field])
        except (TypeError, ValueError, OverflowError):
            actual = None
            expected = float(reference[field])
        result["expected_ohlcv"][field] = expected
        result["observed_ohlcv"][field] = actual if actual is not None and math.isfinite(actual) else None
        valid = actual is not None and math.isfinite(actual)
        if field == "Volume":
            valid = valid and actual >= 0 and actual == int(actual) and actual == expected
        else:
            valid = valid and math.isclose(actual, expected, rel_tol=1e-6, abs_tol=.01)
        if not valid:
            mismatches.append(field)
    result["mismatched_fields"] = mismatches
    result["status"] = "matched" if not mismatches else "field_mismatch"
    return result


def latest_matches(frame, day, reference):
    """Daily-only corroboration, not a full-history or technical certification."""
    return compare_history(frame, day, reference, symbol="UNKNOWN", source="test") ["status"] == "matched"


def dated_yahoo_bulk(symbols, session, *, lookback=7, download=None):
    """Candidate-only fixed date query; replay never depends on today's rolling range."""
    from datetime import timedelta
    from market_data import _split_multi, to_yahoo
    if download is None:
        from yfinance import download
    if not 1 <= len(symbols) <= 50 or lookback not in (7, 31):
        raise ValueError("bounded dated candidate batch required")
    mapping = {to_yahoo(symbol): symbol for symbol in symbols}
    if len(mapping) != len(symbols):
        raise ValueError("ambiguous provider ticker mapping")
    try:
        raw = download(tickers=list(mapping), start=(session-timedelta(days=lookback)).isoformat(),
                       end=(session+timedelta(days=1)).isoformat(), interval="1d",
                       group_by="ticker", auto_adjust=False, progress=False,
                       threads=min(8, len(mapping)), timeout=12)
        return {mapping[ticker]: frame for ticker, frame in _split_multi(raw, list(mapping)).items()}
    except Exception as exc:
        print("MSK_V4_DATED_BULK_UNAVAILABLE type=" + type(exc).__name__, flush=True)
        return {}


def upstox_daily_frame(payload, session):
    """Parse only an exact raw dated candle from the documented broker schema."""
    import pandas as pd
    from datetime import timedelta
    if not isinstance(payload, dict) or payload.get("status") != "success":
        return None
    data = payload.get("data")
    rows = data.get("candles") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not 1 <= len(rows) <= 2:
        return None
    observed = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != 7 or not isinstance(row[0], str):
            return None
        try:
            stamp = pd.Timestamp(row[0])
            if pd.isna(stamp) or stamp.tzinfo is None or stamp.utcoffset() != timedelta(hours=5, minutes=30):
                return None
            day = stamp.tz_convert("Asia/Kolkata").date()
            if day not in (session-timedelta(days=1), session) or day in observed:
                return None
            vals = row[1:6]
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in vals):
                return None
            o,h,l,c,v = vals
            if min(o,h,l,c) <= 0 or l > min(o,c) or h < max(o,c) or v < 0 or v != int(v):
                return None
            observed[day] = dict(zip(FIELDS, vals))
        except (ValueError, TypeError, OverflowError):
            return None
    if session not in observed:
        return None
    return pd.DataFrame([observed[session]], index=pd.DatetimeIndex([session]))


def upstox_exact_session(isin, session, *, token, get=None):
    """Authenticated, read-only, exact NSE_EQ ISIN request; never logs secrets."""
    import re
    from datetime import timedelta
    from urllib.parse import quote
    import requests
    if not isinstance(isin, str) or not re.fullmatch(r"IN[A-Z0-9]{10}", isin):
        return None, "invalid_identity"
    if not token or any(ch.isspace() for ch in token):
        return None, "not_configured"
    key = quote("NSE_EQ|" + isin, safe="")
    url = ("https://api.upstox.com/v3/historical-candle/" + key + "/days/1/"
           + session.isoformat() + "/" + (session-timedelta(days=1)).isoformat())
    get = get or requests.get
    try:
        with get(url, headers={"Accept":"application/json","Authorization":"Bearer "+token},
                 timeout=(2,3), stream=True, allow_redirects=False) as reply:
            status = reply.status_code
            if status in (401, 403, 429):
                return None, "stop_http_" + str(status)
            if status != 200:
                return None, "http_" + str(status)
            data = bytearray()
            for chunk in reply.iter_content(chunk_size=8192):
                data.extend(chunk)
                if len(data) > 65536:
                    return None, "response_limit"
        frame = upstox_daily_frame(json.loads(data), session)
        return (frame, "received") if frame is not None else (None, "invalid_or_missing_session")
    except (requests.RequestException, ValueError, TypeError, OSError):
        return None, "transport_or_decode_error"


def recover_broker_pending(admitted, kinds, pending, session, *, token, record,
                           fetch_frame=upstox_exact_session, clock=None, pause=None):
    """Explicit opt-in only; no paid entitlement assumed, no retries on auth/rate failures."""
    import time
    clock, pause = clock or time.monotonic, pause or time.sleep
    report = {"configured": bool(token), "attempted": 0, "matched": 0, "stop_reason": None}
    if not token:
        report["stop_reason"] = "no_approved_access_token"
        return report
    deadline = clock() + 180
    for symbol in pending:
        if kinds[symbol] != "EQ":
            continue  # The broker key does not establish a non-EQ series.
        if report["attempted"] >= 350 or clock() >= deadline:
            report["stop_reason"] = "bounded_budget"
            break
        frame, status = fetch_frame(admitted[symbol], session, token=token)
        report["attempted"] += 1
        result = record(symbol, "upstox_daily_isin:" + status, frame,
                        identity_evidence="authenticated NSE_EQ request bound to official ISIN")
        if result["status"] == "matched":
            report["matched"] += 1
        if status.startswith("stop_"):
            report["stop_reason"] = status
            break
        pause(0.5)
    return report


def audit(session):
    import os
    from scripts.msk_central_non_eq_recovery import alternate_histories
    from smart_chart_eod_recovery import yahoo_daily_session_frames

    core, core_receipt = load_core()
    master, master_receipt = load_master()
    for roster_url in ROSTERS:
        try:
            roster_raw = fetch(roster_url, 2_000_000)
            total, series, _ = parse_total(roster_raw)
            core, extras = select_candidate(core, total, series, master, session)
            break
        except Exception:
            continue
    else:
        raise ValueError("single official cohort unavailable")
    admitted = {**core, **extras}
    kinds = {s: series[s] for s in admitted}
    for template in ARCHIVES:
        url = template.format(day=session.strftime("%Y%m%d"))
        try:
            raw = fetch(url, 4_000_000)
            official, rejected = official_bars(raw, session, admitted, kinds)
            break
        except Exception:
            continue
    else:
        raise ValueError("completed official archive unavailable")

    matched, routes, diagnostics = {}, {}, {}
    frame_cache = {}

    def record(symbol, route, frame, *, identity_evidence):
        frame_cache[(symbol, route)] = frame
        comparison = compare_history(frame, session, official[symbol], symbol=symbol,
                                     source=route, identity_evidence=identity_evidence)
        diagnostics.setdefault(symbol, {})[route] = comparison
        if comparison["status"] == "matched":
            matched[symbol], routes[symbol] = admitted[symbol], route
        return comparison

    # Primary Yahoo bulk retrieval; preserve every frame for exact diagnostics
    # and later retries rather than refetching or silently replacing it.
    for offset in range(0, len(admitted), 50):
        batch = list(admitted)[offset:offset + 50]
        frames = dated_yahoo_bulk(batch, session, lookback=7)
        for symbol in batch:
            if symbol in official:
                record(symbol, "yahoo_dated_bulk_50", frames.get(symbol),
                       identity_evidence="market_data ticker-key mapping from requested .NS ticker")
        print("MSK_V4_COHORT_PROGRESS phase=bulk checked=%d corroborated=%d" %
              (min(offset + 50, len(admitted)), len(matched)), flush=True)

    # Retry only failures, using the existing Yahoo bulk collector with smaller
    # 10-ticker transport batches. This addresses partial/omitted multi-ticker
    # responses without changing the source, cohort, price basis, or gate.
    pending = [symbol for symbol in admitted if symbol in official and symbol not in matched]
    bulk_retry = pending[:]
    for offset in range(0, len(bulk_retry), 50):
        batch = bulk_retry[offset:offset + 50]
        frames = {}
        for start in range(0, len(batch), 10):
            frames.update(dated_yahoo_bulk(batch[start:start+10], session, lookback=31))
        for symbol in batch:
            comparison = record(symbol, "yahoo_dated_bulk_10_retry", frames.get(symbol),
                                 identity_evidence="market_data ticker-key mapping; 10-symbol retry")
            if comparison["status"] == "matched":
                print("MSK_V4_COHORT_RECOVERED symbol=%s source=yahoo_dated_bulk_10_retry session=%s" %
                      (symbol, session), flush=True)
        print("MSK_V4_COHORT_PROGRESS phase=small-batch-retry checked=%d/%d corroborated=%d" %
              (min(offset + 50, len(bulk_retry)), len(bulk_retry), len(matched)), flush=True)

    # A separately approved broker source can recover missing raw daily candles.
    # Without explicit free-entitlement approval and credentials, no request is made.
    broker_token = (os.environ.get("MSK_V4_UPSTOX_ACCESS_TOKEN", "").strip()
                    if os.environ.get("MSK_V4_UPSTOX_ENABLED") == "1" else "")
    broker = recover_broker_pending(admitted, kinds,
        [s for s in admitted if s in official and s not in matched], session,
        token=broker_token, record=record)

    # The day-only comparison can use one raw row. The chart history gate
    # requires at least 55 days and would discard otherwise usable evidence.
    direct_retry = [symbol for symbol in admitted if symbol in official and symbol not in matched]
    for index, symbol in enumerate(direct_retry, 1):
        for host, frame in yahoo_daily_session_frames(symbol + ".NS", session):
            route = f"yahoo_chart_raw:{host}"
            comparison = record(symbol, route, frame,
                                identity_evidence="Yahoo chart NSE ticker, exchange, timezone and interval")
            if comparison["status"] == "matched":
                print(f"MSK_V4_COHORT_RECOVERED symbol={symbol} source={route} session={session}", flush=True)
                break
        else:
            if not any(key.startswith("yahoo_chart_raw:") for key in diagnostics[symbol]):
                record(symbol, "yahoo_chart_raw", None,
                       identity_evidence="No response with verified Yahoo NSE daily metadata")
        if index % 25 == 0:
            print("MSK_V4_COHORT_PROGRESS phase=chart-hosts checked=%d/%d corroborated=%d" %
                  (index, len(direct_retry), len(matched)), flush=True)

    # Preserve the existing very small TejHQ diagnostic budget. Its own module
    # documents that records may derive from NSE bhavcopy, so matching values
    # are reported separately and are NOT counted as independent corroboration.
    tejhq_agreements = {}
    unresolved = [symbol for symbol in admitted if symbol in official and symbol not in matched]
    non_eq_retry = [symbol for symbol in unresolved if kinds[symbol] != "EQ"][:10]
    eq_retry = [symbol for symbol in unresolved if kinds[symbol] == "EQ"][:5]
    for symbol in non_eq_retry + eq_retry:
        for route, load in alternate_histories(symbol, session):
            if route == "yahoo_direct":
                continue  # already queried and recorded above
            try:
                frame = load()
            except Exception:
                frame = None
            comparison = record(symbol, route, frame,
                                identity_evidence="existing TejHQ NSE/exchange metadata validation")
            if comparison["status"] == "matched":
                tejhq_agreements[symbol] = admitted[symbol]
                # The record is diagnostic only; remove any accidental eligibility.
                matched.pop(symbol, None)
                routes.pop(symbol, None)
                print("MSK_V4_COHORT_SOURCE_AGREEMENT_NOT_INDEPENDENT symbol=%s source=%s session=%s" %
                      (symbol, route, session), flush=True)
            break

    report = {
        "session": session.isoformat(), "production": False,
        "candidate_only": True, "full_history_independently_verified": False,
        "core": verified_coverage(core, matched, target=500),
        "extended": verified_coverage(admitted, matched, target=700),
        "official_identity_core": len(set(core) & official.keys()),
        "official_identity_total": len(official),
        "missing_official": sorted(set(admitted) - official.keys()),
        "rejected_official": rejected,
        "missing_corroboration": sorted(set(admitted) - matched.keys()),
        "failure_classifications": {
            symbol: {
                "isin": admitted[symbol],
                "series": kinds[symbol],
                "session": session.isoformat(),
                "sources": diagnostics.get(symbol, {}),
            }
            for symbol in sorted(set(admitted) & set(official) - set(matched))
        },
        "source_agreement_not_independent": {
            symbol: {"isin": isin, "session": session.isoformat(),
                     "reason": "existing TejHQ route may share NSE bhavcopy origin"}
            for symbol, isin in sorted(tejhq_agreements.items())
        },
        "non_eq": {s: {"series": kinds[s], "corroborated": s in matched}
                   for s in core if kinds[s] != "EQ"},
        "routes": {r: list(routes.values()).count(r) for r in sorted(set(routes.values()))},
        "core_receipt": core_receipt, "master_receipt": master_receipt,
        "total_roster_sha256": hashlib.sha256(roster_raw).hexdigest(),
        "archive_sha256": hashlib.sha256(raw).hexdigest(),
        "archive_url": url,
        "candidate_extras": list(extras),
        "cohort_sha256": hashlib.sha256(json.dumps(list(admitted.items()),
                     separators=(",", ":")).encode()).hexdigest(),
        "diagnostic_counts": {
            route: sum(1 for per_symbol in diagnostics.values()
                      if route in per_symbol)
            for route in sorted({route for per_symbol in diagnostics.values()
                                 for route in per_symbol})
        },
        "transport_frames_cached": len(frame_cache),
        "broker_recovery": broker,
    }
    return report


if __name__ == "__main__":
    from portfolio_doctor_live import IST, expected_doctor_session
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", type=date.fromisoformat,
                        help="Replay a completed session against current verified roster identities")
    args = parser.parse_args()
    from portfolio_doctor_live import doctor_trading_session
    latest = expected_doctor_session(datetime.now(IST))
    day = args.session or latest
    if day > latest or not doctor_trading_session(day):
        parser.error("session must be a completed NSE trading session")
    result = audit(day)
    print("MSK_V4_COHORT_EVIDENCE " + json.dumps(result, sort_keys=True), flush=True)
    with open("msk_v4_candidate_cohort.json", "w", encoding="utf-8") as out:
        json.dump(result, out, indent=2, sort_keys=True)
    raise SystemExit(0 if result["core"]["eligible"] and result["extended"]["eligible"] else 1)
