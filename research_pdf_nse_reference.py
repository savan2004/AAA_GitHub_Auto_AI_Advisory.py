"""Bounded exact-session NSE EQ reference fallback for public PDF checks.

Only official NSE historical CSV rows, never Yahoo data or inferred prices.
An unavailable or ambiguous row is withheld. No cache, database or AI calls.
"""
import csv
from datetime import date, datetime
from io import StringIO
import math
import re

URL = "https://www.nseindia.com/api/historical/cm/equity"
LIMIT = 256_000
MAX_SYMBOLS = 4
ALIASES = {
    "symbol": ("SYMBOL", "CH_SYMBOL"),
    "series": ("SERIES", "CH_SERIES"),
    "date": ("DATE1", "DATE", "CH_TIMESTAMP"),
    "Open": ("OPEN PRICE", "OPEN_PRICE", "OPEN", "CH_OPENING_PRICE"),
    "High": ("HIGH PRICE", "HIGH_PRICE", "HIGH", "CH_TRADE_HIGH_PRICE"),
    "Low": ("LOW PRICE", "LOW_PRICE", "LOW", "CH_TRADE_LOW_PRICE"),
    "Close": ("CLOSE PRICE", "CLOSE_PRICE", "CLOSE", "CH_CLOSING_PRICE"),
    "PreviousClose": ("PREV CLOSE", "PREV. CLOSE", "PREV CLOSE PRICE",
                      "PREV_CLOSE", "CH_PREVIOUS_CLS_PRICE"),
    "Volume": ("TTL TRD QNTY", "TTL_TRD_QNTY", "VOLUME", "CH_TOT_TRADED_QTY"),
}


def parse_exact_row(raw, symbol, session):
    if (type(session) is not date or not isinstance(raw, bytes)
            or not 0 < len(raw) <= LIMIT
            or not isinstance(symbol, str)
            or not re.fullmatch(r"[A-Z0-9&-]{2,25}", symbol)):
        return None
    try:
        reader = csv.DictReader(StringIO(raw.decode("utf-8-sig")))
        headers = {h.strip().upper(): h for h in (reader.fieldnames or [])}
        if len(headers) != len(reader.fieldnames or []):
            return None
        columns = {}
        for field, aliases in ALIASES.items():
            found = [headers[a] for a in aliases if a in headers]
            if len(found) != 1:
                return None
            columns[field] = found[0]
        rows = list(reader)
        if len(rows) != 1:
            return None
        row = rows[0]
        if None in row or any(v is None for v in row.values()):
            return None
        if row[columns["symbol"]].strip().upper() != symbol or row[columns["series"]].strip() != "EQ":
            return None
        stamp = row[columns["date"]].strip()
        if stamp.upper() not in {session.strftime(fmt).upper() for fmt in
                                    ("%Y-%m-%d", "%d-%m-%Y", "%d-%b-%Y", "%d/%m/%Y")}:
            return None
        result = {k: float(row[columns[k]].replace(",", "").strip())
                  for k in ("Open", "High", "Low", "Close", "PreviousClose", "Volume")}
        if (not all(math.isfinite(v) for v in result.values())
                or min(result[k] for k in ("Open", "High", "Low", "Close", "PreviousClose")) <= 0
                or result["Volume"] < 0 or not result["Volume"].is_integer()
                or result["High"] < max(result["Open"], result["Low"], result["Close"])
                or result["Low"] > min(result["Open"], result["High"], result["Close"])):
            return None
        return result
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, csv.Error, OverflowError):
        return None


def historical_reference_rows(session, symbols, *, session_factory=None, completed_check=None):
    import requests
    if type(session) is not date:
        return {}
    wanted = tuple(dict.fromkeys(symbols))
    if not wanted or not all(isinstance(s, str) and re.fullmatch(r"[A-Z0-9&-]{2,25}", s) for s in wanted):
        return {}
    if completed_check is None:
        from portfolio_doctor_live import expected_doctor_session, doctor_trading_session
        completed_check = lambda day: doctor_trading_session(day) and day <= expected_doctor_session()
    try:
        if completed_check(session) is not True:
            return {}
    except Exception:
        return {}
    # One bounded official per-issuer request for at most four gaps.
    # No alternate date, retry storm, proxy or non-NSE source.
    result = {}
    factory = session_factory or requests.Session
    day = session.strftime("%d-%m-%Y")
    try:
        with factory() as browser:
            browser.headers.update({"User-Agent": "Mozilla/5.0", "Accept": "text/csv,application/json,*/*",
                                    "Referer": "https://www.nseindia.com/"})
            for symbol in wanted[:MAX_SYMBOLS]:
                try:
                    with browser.get(URL, params={"symbol": symbol, "series": '["EQ"]',
                                                  "from": day, "to": day, "csv": "true"},
                                     stream=True, timeout=(4, 8), allow_redirects=False) as response:
                        print(f"PUBLIC_PDF_NSE_HISTORICAL symbol={symbol} session={session} status={response.status_code}", flush=True)
                        if response.status_code != 200:
                            continue
                        raw = bytearray()
                        for chunk in response.iter_content(chunk_size=16384):
                            raw.extend(chunk)
                            if len(raw) > LIMIT:
                                break
                        row = parse_exact_row(bytes(raw), symbol, session)
                        if row is not None:
                            result[symbol] = row
                except (requests.RequestException, OSError, ValueError, TypeError) as exc:
                    print(f"PUBLIC_PDF_NSE_HISTORICAL symbol={symbol} session={session} unavailable={type(exc).__name__}", flush=True)
    except (requests.RequestException, OSError):
        pass
    return result
