"""NSE public bhavcopy repair for a one-day lag in private Doctor OHLCV.

Both prior and latest *official* daily files must be available. The historical
series must end on the prior session and match its official OHLC prices within
5 paise and identical volume. The latest official file must prove previous close continuity. Never
guess a candle, merge unverified histories or write client holdings to disk.
All data is request-local memory and this file never creates logs.
"""
import csv
import io
import math
import zipfile
from datetime import datetime, date
from typing import Mapping

import pandas as pd
from portfolio_doctor_input import MAX_STOCKS

MAX_CSV_BYTES = 20 * 1024 * 1024
MIN_EQ_ROWS = 400
FINAL_ARCHIVE_HOSTS = ("https://nsearchives.nseindia.com",
                       "https://archives.nseindia.com")


def _number(value):
    try:
        x = float(str(value or "").replace(",", "").strip())
        return x if math.isfinite(x) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _csv_day(raw):
    if not raw:
        return None
    text = str(raw).strip()
    for fmt in ("%d-%b-%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except (TypeError, ValueError):
            pass
    return None


def recover_official_archive_transport(day, wanted, *, opener=None, max_symbols=MAX_STOCKS):
    """Deterministic recovery of transport failures, not an AI price estimate.

    Reuse the central V4's successful bounded urllib transport contract.
    Only the exact official final archive is allowed; no redirects, alternative
    dates, private holdings disclosure, external AI calls or persistent writes.
    The existing Doctor parser validates the downloaded bytes.
    """
    from types import SimpleNamespace
    from urllib.request import Request, build_opener, HTTPRedirectHandler
    from urllib.error import URLError
    from time import monotonic

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    if type(day) is not date:
        return {}
    hosts = (FINAL_ARCHIVE_HOSTS[0], "https://nsearchives.nseindia.in",
             FINAL_ARCHIVE_HOSTS[1])
    urls = tuple(host + "/content/cm/" +
                 f"BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv.zip" for host in hosts)
    open_url = opener or build_opener(NoRedirect()).open
    deadline = monotonic() + 18

    for url in urls:
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        try:
            request = Request(url, headers={"User-Agent":"Mozilla/5.0","Accept":"*/*"})
            with open_url(request, timeout=min(6, remaining)) as response:
                if response.status != 200 or response.geturl() != url:
                    continue
                chunks = bytearray()
                while True:
                    if monotonic() >= deadline:
                        raise TimeoutError
                    chunk = response.read(min(65536, 4_000_001-len(chunks)))
                    if not chunk:
                        break
                    chunks.extend(chunk)
                    if len(chunks) > 4_000_000:
                        raise ValueError("archive exceeds bound")
            if not chunks:
                continue
            # Feed only the received official ZIP to the existing parser.
            # Its synthetic transport adapter never fabricates file contents.
            first = FINAL_ARCHIVE_HOSTS[0] + "/content/cm/" + url.rsplit("/",1)[-1]
            def archive_bytes(candidate, **kwargs):
                return SimpleNamespace(ok=candidate == first,content=bytes(chunks) if candidate == first else b"")
            return fetch_nse_bhavcopy_rows(day,wanted,get=archive_bytes,max_symbols=max_symbols)
        except (URLError,OSError,ValueError,TypeError,AttributeError):
            continue
    return {}


def peer_reference_rows(day, wanted, *, max_symbols=180):
    """Reuse authenticated staged public archive, or fetch final archive directly.

    The staged worker must not silently refetch an absent or corrupt archive.
    Neither route writes holdings or logs the requested symbols.
    """
    import os
    from types import SimpleNamespace
    from msk_doctor_daily_v4 import PUBLIC_ARCHIVE_DIR, read_retained_archive
    directory = os.getenv(PUBLIC_ARCHIVE_DIR)
    if directory:
        try:
            from portfolio_doctor_live import IST
            source = read_retained_archive(directory, day)
            if source.session != day or source.observed_on > datetime.now(IST).date():
                return {}
            first = FINAL_ARCHIVE_HOSTS[0] + "/content/cm/" + source.url.rsplit("/", 1)[-1]
            def staged(url, **kwargs):
                return SimpleNamespace(ok=url == first, content=source.raw if url == first else b"")
            return fetch_nse_bhavcopy_rows(day, wanted, get=staged, max_symbols=max_symbols)
        except Exception:
            return {}
    # Skip the obsolete CSV route, which can consume the entire peer budget.
    return recover_official_archive_transport(day, wanted, max_symbols=max_symbols)


def fetch_nse_bhavcopy_rows(day, wanted, *, get=None, max_symbols=MAX_STOCKS):
    """Read an official public NSE equity CSV, retaining only requested symbols.

    The remote URL and request headers are reused from the already working
    universe.py bhavcopy discovery. This never uses the shared universe cache.
    """
    from universe import _BHAV_URL, _UA
    import requests
    from portfolio_doctor_live import doctor_trading_session
    if not isinstance(day, date):
        return {}
    try:
        if not doctor_trading_session(day):
            return {}
    except Exception:
        return {}
    symbols = {str(sym).strip().upper() for sym in (wanted or [])}
    if not symbols or not MAX_STOCKS <= max_symbols <= 180 or len(symbols) > max_symbols:
        return {}
    url = _BHAV_URL.format(d=day.strftime("%d%m%Y"))
    allow_recovery = get is None
    get = get or requests.get
    try:
        try:
            resp = get(url, headers=_UA, timeout=12)
        except requests.RequestException:
            resp = None
        # Independent official final archive, reusing AiAutoUpdate's UDiFF
        # endpoint and bounded in-memory ZIP approach. Never use a different
        # trading date or exchange, or mask a malformed legacy response.
        aliases = {}
        if not getattr(resp, "ok", False):
            # Try each official archive host at most once for this exact day.
            # A transport failure may use the mirror; a malformed successful
            # response must still fail closed, never be hidden by another source.
            for host in FINAL_ARCHIVE_HOSTS:
                final_url = (host + "/content/cm/"
                             f"BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv.zip")
                try:
                    resp = get(final_url, headers=_UA, timeout=12)
                except requests.RequestException:
                    continue
                if getattr(resp, "ok", False):
                    break
            else:
                return recover_official_archive_transport(day,symbols,max_symbols=max_symbols) if allow_recovery else {}
            payload = resp.content
            if not 0 < len(payload) <= 4_000_000:
                return {}
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                files = [f for f in archive.infolist()
                         if not f.is_dir() and f.filename.lower().endswith(".csv")]
                if len(files) != 1 or not 0 < files[0].file_size <= MAX_CSV_BYTES:
                    return {}
                body = archive.read(files[0])
            aliases = {"TCKRSYMB": "SYMBOL", "SCTYSRS": "SERIES",
                       "TRADDT": "DATE1", "OPNPRIC": "OPEN_PRICE",
                       "HGHPRIC": "HIGH_PRICE", "LWPRIC": "LOW_PRICE",
                       "CLSPRIC": "CLOSE_PRICE", "PRVSCLSGPRIC": "PREV_CLOSE",
                       "TTLTRADGVOL": "TTL_TRD_QNTY"}
        else:
            body = resp.content
        if not body or not (50_000 <= len(body) <= MAX_CSV_BYTES):
            return {}
        source = io.StringIO(body.decode("utf-8-sig"))
        reader = csv.DictReader(source)
        def normalized(key):
            key = str(key or "").strip().upper()
            return aliases.get(key, key)
        headers = [normalized(h) for h in (reader.fieldnames or [])]
        required = {"SYMBOL", "SERIES", "DATE1", "OPEN_PRICE", "HIGH_PRICE",
                    "LOW_PRICE", "CLOSE_PRICE", "PREV_CLOSE", "TTL_TRD_QNTY"}
        if not required.issubset(headers) or len(headers) != len(set(headers)):
            return {}
        seen = set()
        rows = {}
        eq_total = 0
        for raw in reader:
            row = {normalized(k): str(v or "").strip()
                   for k, v in raw.items()}
            if row.get("SERIES") != "EQ":
                continue
            eq_total += 1
            symbol = row.get("SYMBOL", "").upper()
            if symbol not in symbols:
                continue
            if symbol in seen or _csv_day(row.get("DATE1")) != day:
                return {}
            seen.add(symbol)
            fields = {
                "Open": _number(row.get("OPEN_PRICE")),
                "High": _number(row.get("HIGH_PRICE")),
                "Low": _number(row.get("LOW_PRICE")),
                "Close": _number(row.get("CLOSE_PRICE")),
                "Volume": _number(row.get("TTL_TRD_QNTY")),
                "PreviousClose": _number(row.get("PREV_CLOSE")),
            }
            if (any(fields[k] is None or fields[k] <= 0 for k in
                    ("Open", "High", "Low", "Close", "PreviousClose")) or
                    fields["Volume"] is None or fields["Volume"] < 0 or not fields["Volume"].is_integer() or
                    fields["High"] < max(fields["Open"], fields["Low"], fields["Close"]) or
                    fields["Low"] > min(fields["Open"], fields["High"], fields["Close"])):
                return {}
            rows[symbol] = fields
        return rows if eq_total >= MIN_EQ_ROWS else {}
    except (requests.RequestException, UnicodeError, ValueError, KeyError,
            TypeError, OverflowError, OSError, csv.Error, zipfile.BadZipFile, RuntimeError):
        return {}


def official_daily_bar_matches(observed, official):
    """Strict raw exchange OHLCV match; no synthetic prices or adjustment."""
    try:
        if not isinstance(official, Mapping):
            return False
        for field in ("Open", "High", "Low", "Close", "Volume"):
            a, b = _number(observed[field]), _number(official[field])
            if a is None or b is None:
                return False
            if field == "Volume":
                if a < 0 or b < 0 or a != b:
                    return False
            elif min(a, b) <= 0 or abs(a - b) > .05 + 1e-9:
                return False
        return True
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return False


def stitch_one_verified_day(primary, *, prior, latest, previous_day, expected_day, now):
    """Append only if prior-session NSE OHLC agrees with existing series.

    PrevClose continuity prevents a hidden split/bonus restatement on the new
    session. A >40% overnight gap also blocks an unchecked corporate action.
    """
    from market_data import _clean_frame
    from portfolio_doctor_live import verified_completed_daily_frame
    if not isinstance(prior, Mapping) or not isinstance(latest, Mapping):
        return None
    try:
        # Inspect the raw sequence before a shared normalizer can sort or
        # collapse exact duplicates. Official one-day recovery must be strict.
        if (not isinstance(primary, pd.DataFrame) or
                not isinstance(primary.index, pd.DatetimeIndex) or
                primary.index.has_duplicates or primary.index.hasnans or
                not primary.index.is_monotonic_increasing or
                len(set(primary.index.date)) != len(primary)):
            return None
        original = _clean_frame(primary)
        if original is None:
            return None
        # Before the exchange close, Yahoo can already include an unfinished
        # current-day candle. That later candle must not prevent checking the
        # previous COMPLETED session against the official NSE file. Keep the
        # raw sequence strict: reject duplicate/out-of-order dates and never
        # overwrite an expected-session candle already present in the feed.
        if (not original.index.is_monotonic_increasing or
                original.index.has_duplicates or
                len(set(original.index.date)) != len(original)):
            return None
        if any(day == expected_day for day in original.index.date):
            return None
        original = original.loc[original.index.date <= previous_day]
        # Only a genuine preceding-session OHLCV history may be extended by
        # one official exchange candle. Never fill more than one missing day.
        if original.empty or original.index[-1].date() != previous_day or len(original) < 20:
            return None
        hist = original.iloc[-1]
        if not official_daily_bar_matches(hist, prior):
            return None
        prior_close = _number(prior.get("Close"))
        last_prev = _number(latest.get("PreviousClose"))
        latest_open = _number(latest.get("Open"))
        if (not prior_close or not last_prev or not latest_open or
                abs(last_prev - prior_close) > .05 + 1e-9 or
                abs(latest_open / last_prev - 1) > 0.40):
            return None
        target_fields = ("Open", "High", "Low", "Close", "Volume")
        row = pd.DataFrame(
            [{field: latest[field] for field in target_fields}],
            index=pd.DatetimeIndex([pd.Timestamp(expected_day)]))
        merged = _clean_frame(pd.concat([original, row]))
        if merged is None or merged.index.has_duplicates:
            return None
        complete = verified_completed_daily_frame(merged, now=now)
        return (complete if len(complete) >= 20 and
                official_daily_bar_matches(complete.iloc[-1], latest) else None)
    except (IndexError, TypeError, KeyError, ValueError, AttributeError,
            OverflowError):
        return None


def reconcile_rejected_current_day(frame, *, prior, latest, previous_day, expected_day, now):
    """Discard a rejected current observation; never mutate the provider frame.

    This explicit reconciliation is separate from the missing-day-only stitch.
    Both official rows and strict prior overlap/continuity are required.
    """
    try:
        if (not isinstance(frame, pd.DataFrame) or frame.empty
                or not isinstance(frame.index, pd.DatetimeIndex)
                or frame.index.hasnans or frame.index.has_duplicates
                or not frame.index.is_monotonic_increasing
                or len(set(frame.index.date)) != len(frame)):
            return None
        return stitch_one_verified_day(
            frame.loc[frame.index.date <= previous_day],
            prior=prior, latest=latest, previous_day=previous_day,
            expected_day=expected_day, now=now)
    except (ValueError, TypeError, AttributeError, IndexError):
        return None


def crosscheck_completed_doctor_frames(frames, symbols, *, now, reference=None):
    """One batched official check, then one prior file only for conflicts.

    Missing public evidence does not change the existing completed-provider
    acceptance contract; observed disagreements MUST be resolved or withheld.
    No customer data is persisted or logged.
    """
    from portfolio_doctor_live import expected_doctor_session, previous_doctor_session
    symbols = list(dict.fromkeys(symbols))
    if not 1 <= len(symbols) <= MAX_STOCKS:
        return set(), {}, {}
    expected = expected_doctor_session(now)
    previous = previous_doctor_session(expected)
    try:
        current = (reference or fetch_nse_bhavcopy_rows)(expected, symbols)
    except Exception:
        current = {}
    confirmed, repaired, conflicts = set(), {}, {}
    for sym in symbols:
        if sym not in current:
            continue
        frame = frames.get(sym)
        if (isinstance(frame, pd.DataFrame) and not frame.empty
                and frame.index[-1].date() == expected
                and official_daily_bar_matches(frame.iloc[-1], current[sym])):
            confirmed.add(sym)
        else:
            conflicts[sym] = (None, current[sym])
    if not conflicts:
        return confirmed, repaired, conflicts
    try:
        prior = (reference or fetch_nse_bhavcopy_rows)(previous, list(conflicts))
    except Exception:
        prior = {}
    for sym in list(conflicts):
        pair = (prior.get(sym), current[sym])
        conflicts[sym] = pair
        if pair[0] is None:
            continue
        recovered = reconcile_rejected_current_day(
            frames.get(sym), prior=pair[0], latest=pair[1],
            previous_day=previous, expected_day=expected, now=now)
        if recovered is not None:
            repaired[sym] = recovered
            del conflicts[sym]
    return confirmed, repaired, conflicts


def recover_from_public_bhavcopy(primary_frames, symbols, *, now, reference=None):
    """Fetch 2 exchange sessions for 1–10 symbols; do not cache or persist."""
    symbols = list(dict.fromkeys(symbols))
    if not 1 <= len(symbols) <= MAX_STOCKS:
        return {}
    from portfolio_doctor_live import expected_doctor_session, previous_doctor_session
    expected = expected_doctor_session(now)
    previous = previous_doctor_session(expected)
    # Expected/prior dates skip reviewed exchange holidays, include special sessions.
    current_rows = (reference or fetch_nse_bhavcopy_rows)(expected, symbols)
    if not current_rows:
        return {}
    prior_rows = (reference or fetch_nse_bhavcopy_rows)(previous, symbols)
    if not prior_rows:
        return {}
    found = {}
    for sym in symbols:
        result = stitch_one_verified_day(
            primary_frames.get(sym), prior=prior_rows.get(sym),
            latest=current_rows.get(sym), previous_day=previous,
            expected_day=expected, now=now)
        if result is not None:
            found[sym] = result
    return found
