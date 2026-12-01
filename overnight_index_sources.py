"""Keyless end-of-day price fallback for missing NSE symbols.

TejHQ's public OHLCV endpoint serves exchange bhavcopy-derived RAW daily data.
No symbol substitution, market-data entitlement, adjusted-price or "live"
claims. Its public API is not a commercial market-data redistribution license.
"""
from __future__ import annotations

import math
import re
from datetime import date, timedelta

import pandas as pd
import requests

ENDPOINT="https://api.tejhq.dev/v1/ohlcv/nse/"
SAFE_SYMBOL=re.compile(r"^[A-Z0-9][A-Z0-9&-]{0,29}$")
HEADERS={"Accept":"application/json",
         "User-Agent":"MSKIndexOvernightResearch/1.0 (historical EOD)"}


def fetch_tej_history(symbol:str, session:date, *, http=None):
    """Return valid pandas OHLCV or None, never surrogate/other ticker.

    This is a secondary source, used only when scheduled collection requests
    it after TejHQ publishes completed evening bhavcopy. If unavailable the
    main evidence ledger records missing/stale history, not an invented price.
    """
    if not isinstance(session,date):
        session=date.fromisoformat(str(session))
    symbol=str(symbol).strip().upper()
    if not SAFE_SYMBOL.fullmatch(symbol):
        return None
    client=http or requests
    try:
        start=session-timedelta(days=260)
        response=client.get(ENDPOINT+symbol,
            params={"from":start.isoformat(),"to":session.isoformat()},
            headers=HEADERS,timeout=(5,18))
        if response.status_code!=200:
            return None
        payload=response.json()
        meta=payload.get("meta") or {}
        if (str(meta.get("symbol","")).upper()!=symbol or
            str(meta.get("exchange","")).upper()!="NSE"):
            return None
        data=payload.get("data")
        if not isinstance(data,list) or len(data)<80 or len(data)>280:
            return None
        rows=[]
        for entry in data:
            if not isinstance(entry,dict):return None
            stamp=date.fromisoformat(str(entry["date"]))
            if stamp>session:return None
            values={k:float(entry[k.lower()]) for k in ("Open","High","Low","Close","Volume")}
            if (not all(math.isfinite(v) for v in values.values()) or
                min(values[x] for x in ("Open","High","Low","Close"))<=0 or
                values["Volume"]<0 or
                values["High"]<max(values["Open"],values["Close"],values["Low"]) or
                values["Low"]>min(values["Open"],values["Close"],values["High"])):
                return None
            rows.append((stamp,values))
        if len({stamp for stamp,_ in rows})!=len(rows):
            return None
        rows.sort(key=lambda x:x[0])
        if rows[-1][0]!=session:
            return None
        df=pd.DataFrame([values for _,values in rows],
                        index=pd.to_datetime([d for d,_ in rows]))
        df.index.name="Date"
        return df
    except (ValueError,KeyError,TypeError,requests.RequestException,OverflowError):
        return None


def _verified_full_history_alternate(symbol, session, recovery, *, providers=None):
    """Replace an unusable history, never splice incompatible price bases.

    Confirm both final sessions against the SAME shared official archives.
    An independently downloaded history cannot bypass exact date, OHLCV,
    previous-close continuity or minimum history requirements.
    """
    from msk_chart_release import validated_daily_history, REQUIRED
    from portfolio_doctor_live import previous_doctor_session
    from smart_chart_eod_recovery import _matches
    from smart_chart_nse_history import official_nse_chart_history

    day=date.fromisoformat(str(session))
    prior_day=previous_doctor_session(day)
    ticker=symbol+".NS"
    if providers is None:
        providers=(
            ("NSE historical API",lambda:official_nse_chart_history(ticker,str(day))),
            ("TejHQ / NSE bhavcopy",lambda:fetch_tej_history(symbol,day)),
            # If the secondary source has not published the newest bar, request
            # its prior completed history and reconstruct ONLY the missing final
            # session from two verified official archive rows via ArchiveRecovery.
            ("TejHQ prior history + final NSE archive",
             lambda:recovery(ticker,fetch_tej_history(symbol,prior_day))),
        )
    # Reuse existing official files; do not make two downloads per stock.
    for stamp in (day,prior_day):
        if stamp not in recovery.archives:
            recovery.archives[stamp]=recovery.fetch(stamp,recovery.symbols)
    current=recovery.archives[day].get(ticker)
    previous=recovery.archives[prior_day].get(ticker)
    if not current or not previous:
        print(f"TOP5_FULL_HISTORY_REJECT symbol={symbol} reason=missing_official_two_session_rows",flush=True)
        return None
    if not _matches(previous["Close"],current["PreviousClose"]):
        print(f"TOP5_FULL_HISTORY_REJECT symbol={symbol} reason=official_previous_close_discontinuity",flush=True)
        return None
    if abs(current["Open"]/current["PreviousClose"]-1)>.40:
        print(f"TOP5_FULL_HISTORY_REJECT symbol={symbol} reason=possible_corporate_action",flush=True)
        return None
    for label,provider in providers:
        try:
            good=validated_daily_history(provider(),str(day))
            if good is None or len(good)<80 or good.index[-2].date()!=prior_day:
                print(f"TOP5_FULL_HISTORY_REJECT symbol={symbol} source={label} reason=invalid_or_incomplete_history",flush=True)
                continue
            for row,official in ((good.iloc[-2],previous),(good.iloc[-1],current)):
                if (any(not _matches(row[k],official[k]) for k in REQUIRED if k!="Volume")
                        or float(row["Volume"])!=float(official["Volume"])):
                    print(f"TOP5_FULL_HISTORY_REJECT symbol={symbol} source={label} reason=official_overlap_mismatch",flush=True)
                    break
            else:
                good.attrs["history_source"]=label+" + NSE final overlap"
                print(f"TOP5_FULL_HISTORY_RECOVERY_OK symbol={symbol} source={label}",flush=True)
                return good
        except Exception as exc:
            print(f"TOP5_FULL_HISTORY_UNAVAILABLE symbol={symbol} source={label} type={type(exc).__name__}",flush=True)
    return None


def collect_completed_index_histories(symbols, session, *, batch_size=20,
                                      max_seconds=240, download=None, central_gate=None):
    """Same raw, bounded batch and NSE recovery contract as Smart Chart.

    Returns only exact-session valid histories, independent of trading scores.
    Each profile shares one archive cache; try alternate Yahoo hosts only
    for remaining symbols. No Telegram imports, writes or invented candles.
    """
    import time
    from smart_chart_fast_scan import _ticker_frame
    from smart_chart_eod_recovery import ArchiveRecovery, yahoo_host_history
    from msk_chart_release import validated_daily_history
    live_download = download is None
    if download is None:
        import yfinance as yf
        download = yf.download
    if central_gate is not None:
        from msk_central_scan_adapter_v4 import ScanCentralGate
        if not isinstance(central_gate,ScanCentralGate):
            raise ValueError("explicit central scan gate required")
    session = str(session)
    symbols = tuple(dict.fromkeys(symbols))
    if not symbols:
        return {}
    tickers = [sym+".NS" for sym in symbols]
    recovery = ArchiveRecovery(tickers, session)
    completed = {}
    started = time.monotonic()
    size = max(1,min(20,int(batch_size)))

    def accept(symbol, frame, source):
        good = validated_daily_history(frame, session)
        if good is None:
            return False
        if central_gate is not None and not central_gate.matches("top5",symbol,good,session=session):
            return False
        good.attrs["history_source"] = source
        completed[symbol] = good
        return True

    # Match the real 100/100 Smart Chart route: retain incomplete raw
    # provider rows until official recovery has inspected them.
    for offset in range(0,len(symbols),size):
        if time.monotonic()-started >= max_seconds:
            break
        batch = tickers[offset:offset+size]
        try:
            raw = download(tickers=batch, period="1y", interval="1d",
                           auto_adjust=False, group_by="ticker",
                           progress=False, threads=4, timeout=9)
        except Exception as exc:
            print(f"TOP5_BULK_UNAVAILABLE type={type(exc).__name__}",flush=True)
            raw = None
        for ticker in batch:
            symbol = ticker[:-3]
            try:
                frame = _ticker_frame(raw,ticker,len(batch))
                if accept(symbol,frame,"Yahoo raw OHLCV"):
                    continue
                if frame is not None:
                    repaired = recovery(ticker,frame)
                    accept(symbol,repaired,"Yahoo raw OHLCV + NSE final archive")
            except Exception as exc:
                print(f"TOP5_BATCH_RECOVERY_UNAVAILABLE symbol={symbol} type={type(exc).__name__}",flush=True)
        print(f"TOP5_HISTORY_BATCH attempted={min(offset+size,len(symbols))}/{len(symbols)} "
              f"verified={len(completed)}",flush=True)
    # Retry only unresolved live downloads serially, avoiding cache-lock contention.
    for symbol in (symbols if live_download else ()):
        if symbol in completed or time.monotonic()-started >= max_seconds:
            continue
        ticker=symbol+".NS"
        try:
            raw=download(tickers=ticker,period="1y",interval="1d",
                         auto_adjust=False,group_by="ticker",progress=False,
                         threads=False,timeout=6)
            frame=_ticker_frame(raw,ticker,1)
            if not accept(symbol,frame,"Yahoo serial retry") and frame is not None:
                accept(symbol,recovery(ticker,frame),"Yahoo serial retry + NSE final archive")
        except Exception as exc:
            print(f"TOP5_SERIAL_RETRY_UNAVAILABLE symbol={symbol} type={type(exc).__name__}",flush=True)
    # Direct Yahoo v8 uses both hosts and the same official archive cache.
    # Never repeat successful histories and stop starting requests at deadline.
    for symbol in symbols:
        if symbol in completed:
            continue
        if time.monotonic()-started >= max_seconds:
            break
        try:
            frame = yahoo_host_history(symbol+".NS",session,recover=recovery)
            if frame is not None:
                accept(symbol,frame,frame.attrs.get("history_source","Yahoo chart hosts"))
        except Exception as exc:
            print(f"TOP5_ALTERNATE_UNAVAILABLE symbol={symbol} type={type(exc).__name__}",flush=True)
    # If all Yahoo transports fail, obtain an independent complete history.
    # Bound work to the remaining symbols and existing overall deadline.
    for symbol in symbols:
        if symbol in completed:
            continue
        if time.monotonic()-started >= max_seconds:
            break
        try:
            frame=_verified_full_history_alternate(symbol,session,recovery)
            if frame is not None:
                accept(symbol,frame,frame.attrs["history_source"])
        except Exception as exc:
            print(f"TOP5_FULL_HISTORY_FAILED symbol={symbol} type={type(exc).__name__}",flush=True)
    print(f"TOP5_HISTORY_COVERAGE verified={len(completed)}/{len(symbols)} "
          f"missing={','.join(sym for sym in symbols if sym not in completed)}",flush=True)
    return completed
