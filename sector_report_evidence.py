"""Sector report exact-session public evidence checks; no database or Telegram writes."""
import logging
import math
from datetime import date
import numpy as np
import pandas as pd
from msk_chart_release import validated_daily_history
from stocks_buzz_benchmark import archive_close, load_index_archive, recover_index
from smart_chart_eod_recovery import final_archive_rows, ArchiveRecovery

LOG=logging.getLogger(__name__)
OFFICIAL_INDEX_NAMES = {"^CNXINFRA": "Nifty Infrastructure"}


def index_frame(frame,session,official_close):
    """Verify latest official index close and historical OHLC structure."""
    try:
        if frame is None or frame.empty or not frame.columns.is_unique:
            return None
        cols=["Open","High","Low","Close"]
        out=frame.copy()
        index=pd.DatetimeIndex(pd.to_datetime(out.index,errors="raise"))
        if index.hasnans:
            return None
        if index.tz is not None:
            index=index.tz_convert("Asia/Kolkata").tz_localize(None)
        out.index=index.normalize()
        out=out.loc[out.index<=pd.Timestamp(session)].sort_index()
        if not out.index.is_unique:
            return None
        prices=out[cols].apply(pd.to_numeric,errors="coerce")
        active=np.flatnonzero(~prices.isna().all(axis=1).to_numpy())
        if not len(active):
            return None
        out=out.iloc[active[0]:].copy()
        prices=prices.iloc[active[0]:]
        if (len(out)<70 or out.index[-1].date()!=session
                or not np.isfinite(prices.to_numpy()).all()
                or not (prices>0).all().all()
                or not math.isclose(float(prices.Close.iloc[-1]),float(official_close),abs_tol=.01,rel_tol=0)):
            return None
        if ((prices.High+1e-9<prices[["Open","Close","Low"]].max(axis=1)).any()
                or (prices.Low-1e-9>prices[["Open","Close","High"]].min(axis=1)).any()):
            return None
        out[cols]=prices
        return out
    except (KeyError,TypeError,ValueError,OverflowError,AttributeError):
        return None


def _archive_index_bar(raw, session, name):
    """Exact dated official OHLC; no close-only candle synthesis."""
    import csv
    import io
    from datetime import datetime
    if not isinstance(raw, str):
        return None
    try:
        close = archive_close(raw, session, name)
        matches = []
        for item in csv.DictReader(io.StringIO(raw.lstrip("\ufeff"))):
            row = {k.strip(): v.strip() for k, v in item.items()
                   if k and isinstance(v, str)}
            if row.get("Index Name", "").upper() != name.upper():
                continue
            if datetime.strptime(row["Index Date"], "%d-%m-%Y").date() != session:
                return None
            o, h, l = (float(row[k].replace(",", "")) for k in
                       ("Open Index Value", "High Index Value", "Low Index Value"))
            if not all(math.isfinite(v) and v > 0 for v in (o,h,l,close)):
                return None
            if not l <= min(o,close) <= max(o,close) <= h:
                return None
            matches.append({"Open":o,"High":h,"Low":l,"Close":close})
        return matches[0] if len(matches) == 1 else None
    except (KeyError, ValueError, TypeError, OverflowError):
        return None


def recover_index_archive_tail(frame, name, session, get_archive):
    """Replace at most three rejected/missing final sessions using official OHLC.

    Require an exact independent preceding-session OHLC overlap and a valid
    provider prefix. No reconstruction from close alone, no historical parity
    claim, no artificial trading dates.
    """
    from portfolio_doctor_live import previous_doctor_session
    if frame is None or frame.empty or not frame.columns.is_unique:
        return None
    try:
        idx = pd.DatetimeIndex(pd.to_datetime(frame.index, errors="raise"))
        if idx.hasnans:
            return None
        if idx.tz is not None:
            idx = idx.tz_convert("Asia/Kolkata").tz_localize(None)
        original = frame.copy()
        original.index = idx.normalize()
        if not original.index.is_unique:
            return None
        days = [session]
        for _ in range(3):
            days.append(previous_doctor_session(days[-1]))
        cols = ["Open","High","Low","Close"]
        for offset in range(1, 4):
            overlap = days[offset]
            if pd.Timestamp(overlap) not in original.index:
                continue
            anchor = _archive_index_bar(get_archive(overlap), overlap, name)
            if anchor is None:
                continue
            prefix = index_frame(original.loc[original.index <= pd.Timestamp(overlap)],
                                 overlap, anchor["Close"])
            if prefix is None or not all(math.isclose(float(prefix.iloc[-1][k]),
                    anchor[k], rel_tol=0, abs_tol=.01) for k in cols):
                continue
            tail = []
            for day in reversed(days[:offset]):
                bar = _archive_index_bar(get_archive(day), day, name)
                if bar is None:
                    break
                tail.append((day, bar))
            if len(tail) != offset:
                continue
            appended = pd.DataFrame([bar for _,bar in tail],
                       index=pd.DatetimeIndex([day for day,_ in tail]))
            candidate = pd.concat([prefix[cols], appended[cols]])
            result = index_frame(candidate, session, tail[-1][1]["Close"])
            if result is not None:
                return result
        return None
    except (KeyError, ValueError, TypeError, OverflowError, AttributeError):
        return None


def equity_frame(frame,session,official):
    """Reuse shared V4-era chart input contract; verify current raw OHLCV."""
    if not official:
        return None
    checked=validated_daily_history(frame,str(session))
    if checked is None or len(checked)<60:
        return None
    return checked if _equity_bar_matches(checked.iloc[-1], official) else None


def _equity_bar_matches(row, official):
    try:
        if not all(math.isclose(float(row[k]),float(official[k]),rel_tol=0,abs_tol=.01)
                   for k in ("Open","High","Low","Close")):
            return False
        volume=float(row["Volume"])
        return volume.is_integer() and volume==float(official["Volume"])
    except (KeyError,ValueError,TypeError,OverflowError):
        return False


def _recover_rejected_equity_tail(frame, ticker, recovery):
    """Discard only proven conflicting complete rows before archive recovery."""
    from msk_chart_release import REQUIRED
    from portfolio_doctor_live import previous_doctor_session

    if not isinstance(frame.index, pd.DatetimeIndex) or not frame.columns.is_unique:
        return None
    dates = frame.index
    if dates.tz is not None:
        dates = dates.tz_convert("Asia/Kolkata").tz_localize(None)
    dates = dates.normalize()
    if dates.hasnans or not dates.is_unique or not dates.is_monotonic_increasing:
        return None
    rejected = []
    day = recovery.expected
    for _ in range(3):
        stamp = pd.Timestamp(day)
        if stamp in dates:
            row = frame.iloc[dates.get_loc(stamp)][list(REQUIRED)]
            if not np.isfinite(pd.to_numeric(row, errors="coerce").to_numpy(dtype=float)).all():
                break  # Keep partial observations for the existing stitch checks.
            if day not in recovery.archives:
                recovery.archives[day] = recovery.fetch(day, recovery.symbols)
            official = recovery.archives[day].get(ticker)
            if official is None or _equity_bar_matches(row, official):
                break
            rejected.append(stamp)
        day = previous_doctor_session(day)
    if rejected:
        return recovery(ticker, frame.loc[~dates.isin(rejected)])
    return None


def verify_sector_history(hist,indices,symbols,session,*,allow_recovery=False,
                          get_index_archive=load_index_archive,get_cash=final_archive_rows,
                          recover=recover_index):
    """Independently verify current session; historical parity is not certified.

    Never fetch an alternative cash archive outside the existing central
    transport. Thus V4 reader mode (when released) remains fail-closed.
    """
    indices=tuple(indices)
    symbols=tuple(dict.fromkeys(symbols))
    if type(session) is not date or not symbols or len(symbols)>700 or len(indices)>20:
        raise ValueError("Invalid bounded sector universe")
    archive=get_index_archive(session)
    if not archive:
        raise ValueError("Official index archive unavailable; sector report withheld")
    out={}
    archive_cache={session:archive}
    def cached_archive(day):
        if day not in archive_cache:
            archive_cache[day]=get_index_archive(day)
        return archive_cache[day]
    for name,ticker,*_ in indices:
        official_name = OFFICIAL_INDEX_NAMES.get(ticker, name).upper()
        try:
            expected=archive_close(archive,session,official_name)
        except (ValueError,KeyError,TypeError):
            LOG.warning("MSK_SECTOR_INDEX_EVIDENCE_MISSING ticker=%s session=%s",ticker,session)
            continue
        valid=index_frame(hist.get(ticker),session,expected)
        if valid is None and allow_recovery:
            valid=recover_index_archive_tail(hist.get(ticker),official_name,session,cached_archive)
            if valid is not None:
                LOG.info("MSK_SECTOR_INDEX_ARCHIVE_TAIL_RECOVERED ticker=%s session=%s",ticker,session)
        if valid is None and allow_recovery:
            rows=recover(official_name,session,archive_text=archive)
            if rows:
                valid=index_frame(pd.DataFrame(rows,columns=["Date","Open","High","Low","Close"]).set_index("Date"),session,expected)
        if valid is not None:
            out[ticker]=valid
        else:
            LOG.warning("MSK_SECTOR_INDEX_WITHHELD ticker=%s session=%s",ticker,session)
    if "^NSEI" not in out:
        raise ValueError("Nifty 50 official completed-session close not verified")
    wanted={s+".NS" for s in symbols}
    cash=get_cash(session,wanted)
    if not cash:
        raise ValueError("Official NSE cash archive unavailable; sector report withheld")
    recovery=ArchiveRecovery(wanted,session,fetch=get_cash) if allow_recovery else None
    recovered_equities = 0
    if recovery is not None:
        recovery.archives[session]=cash
    for symbol in symbols:
        ticker=symbol+".NS"
        official=cash.get(ticker)
        if official is None:
            continue
        candidate=hist.get(symbol)
        valid=equity_frame(candidate,session,official)
        if valid is None and recovery is not None and candidate is not None:
            try:
                repaired = recovery(ticker, candidate)
                if repaired is None:
                    repaired = _recover_rejected_equity_tail(candidate, ticker, recovery)
                valid = equity_frame(repaired, session, official)
                if valid is not None:
                    recovered_equities += 1
            except Exception as exc:
                LOG.warning("MSK_SECTOR_EQUITY_RECOVERY_FAILED symbol=%s type=%s",symbol,type(exc).__name__)
        if valid is not None:
            out[symbol]=valid
    LOG.info("MSK_SECTOR_OFFICIAL_EOD session=%s indices=%d/%d equities=%d/%d recovered_equities=%d historical_independent=false",
             session,sum(t in out for _,t,*_ in indices),len(indices),sum(s in out for s in symbols),len(symbols),
             recovered_equities)
    return out
