"""
stocks_buzz.py — 🔥 Stocks Buzz: Breakout Radar over the top-1000 NSE stocks
────────────────────────────────────────────────────────────────────────────────
What it does
  1. Loads the top-1000 universe (universe.py)
  2. Bulk-downloads 1y daily candles (market_data.py)
  3. Scores every stock for a *fresh, confirmed* breakout
  4. Returns the best breakouts + a "about to break" watchlist, each with a
     rule-based trade plan (entry / stop / T1 / T2)

What a breakout means here
  A daily CLOSE above the prior 20-day, 55-day or 52-week high, seen today or
  within the last 2 sessions (fresh), then graded on whether the move is
  *confirmed*:

    Breakout class        30  52W high > 55D high > 20D high   (× freshness)
    Volume surge          20  today's volume vs 20-day average
    Trend & momentum      20  EMA 20>50>200 stack, MACD, RSI sweet-spot
    Candle strength       10  close near the high of the day (no big wick)
    Base quality          10  Bollinger squeeze / tight 10-day range
    Relative strength     10  3-month return vs Nifty 50
    Delivery %            +5  high delivery = real buying (if NSE data present)
    Penalties            -x   overextended vs EMA20, RSI > 80, chasing > 3 ATR

  These weights are practical heuristics, NOT a backtested edge. The bot says so.

Liquidity gate: price ≥ ₹20 and 20-day average traded value ≥ ₹2 Cr, so the
list is tradeable and not dominated by illiquid operator-driven names.
"""

import time
import html
import logging
import threading
import os
import math
from datetime import datetime, timezone, timedelta, date
from typing import Callable, Dict, List, Optional

import pandas as pd

from market_data import bulk_history, index_history
from universe import get_universe
from technical_indicators import rsi_series, calc_atr

logger = logging.getLogger(__name__)

MIN_PRICE = 20.0
MIN_TRADED_VALUE = 2e7          # ₹2 Cr average daily traded value
MIN_BARS = 130
MAX_AGE = 2                     # breakout may be up to 2 sessions old
CACHE_TTL = 30 * 60
MIN_SCAN_COVERAGE = 0.80  # Never claim a 1000-stock ranking from a tiny partial sample
MIN_UNIVERSE_FOR_TOP1000 = 800
MAX_EXTENSION_PCT = 10.0
MAX_TRADE_RISK_PCT = 8.0

IST = timezone(timedelta(hours=5, minutes=30))
_state: Dict = {"result": None, "ts": 0.0}
_state_lock = threading.Lock()


# ══════════════════════════════════════════════════════════════════════════
# Core analysis (pure function — fully unit-testable)
# ══════════════════════════════════════════════════════════════════════════
def _find_breakout(h: pd.Series, c: pd.Series, v: pd.Series) -> Optional[dict]:
    """Strongest close-above-prior-high within the last MAX_AGE+1 sessions."""
    n = len(c)
    for k in range(MAX_AGE + 1):
        close_k = float(c.iloc[-(1 + k)])
        for lookback, label in ((252, "52W High"), (55, "55-Day High"), (20, "20-Day High")):
            lb = min(lookback, n - 2 - k)
            if lb < 20 or (label == "52W High" and lb < 200):
                continue
            level = float(h.iloc[-(lb + 1 + k):-(1 + k)].max())
            if close_k > level:
                vbase = float(v.iloc[-(21 + k):-(1 + k)].mean())
                vol_ratio = float(v.iloc[-(1 + k)]) / vbase if vbase > 0 else 0.0
                return {"label": label, "level": level, "age": k, "vol_ratio": vol_ratio}
    return None


def _nearest_overhead_level(h: pd.Series, ltp: float, max_dist_pct: float = 2.0) -> Optional[dict]:
    """For the watchlist: strongest prior-high level sitting 0–2% above price."""
    n = len(h)
    best = None
    for lookback, label in ((252, "52W High"), (55, "55-Day High"), (20, "20-Day High")):
        lb = min(lookback, n - 1)
        if lb < 20 or (label == "52W High" and lb < 200):
            continue
        level = float(h.iloc[-(lb + 1):-1].max())
        dist = (level / ltp - 1) * 100
        if 0 < dist <= max_dist_pct:
            best = {"label": label, "level": level, "dist": dist}
            break                       # first (strongest) class wins
    return best


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def analyze_stock(sym: str, df: pd.DataFrame, nifty_close: Optional[pd.Series] = None,
                  delivery_pct: Optional[float] = None, *, central_gate=None, session=None) -> Optional[dict]:
    """
    Returns None if the stock fails the data/liquidity gate, otherwise a dict
    with kind in {"BREAKOUT", "WATCH", "EXTENDED", "NONE"} plus all the numbers.
    """
    if central_gate is not None:
        from msk_central_scan_adapter_v4 import ScanCentralGate
        if not isinstance(central_gate,ScanCentralGate) or session is None:
            return None
        df = _completed_session_frame(df,session)
        if not central_gate.matches("stocks_buzz",sym,df,session=session):
            return None
    if df is None or len(df) < MIN_BARS:
        return None
    df = df[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close", "High", "Low"])
    if len(df) < MIN_BARS:
        return None

    c, h, l, v = df["Close"], df["High"], df["Low"], df["Volume"]
    ltp, prev = float(c.iloc[-1]), float(c.iloc[-2])
    if ltp < MIN_PRICE or prev <= 0:
        return None

    try:                                         # stale / suspended stock
        if (pd.Timestamp.now() - pd.Timestamp(df.index[-1])).days > 7:
            return None
    except Exception:
        pass

    traded_value = float((c.iloc[-21:-1] * v.iloc[-21:-1]).mean())
    if not traded_value >= MIN_TRADED_VALUE:
        return None

    chg = (ltp / prev - 1) * 100
    ema20 = float(c.ewm(span=20, adjust=False).mean().iloc[-1])
    ema50 = float(c.ewm(span=50, adjust=False).mean().iloc[-1])
    ema200 = float(c.ewm(span=200, adjust=False).mean().iloc[-1]) if len(c) >= 200 else None
    rsi = float(rsi_series(c).iloc[-1])
    ml = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    macd_hist = float((ml - ml.ewm(span=9, adjust=False).mean()).iloc[-1])
    atr = float(calc_atr(df))
    if not atr > 0:
        return None

    # relative strength vs Nifty over 63 sessions (percentage points)
    rs3m = None
    if len(c) > 64:
        r_s = ltp / float(c.iloc[-64]) - 1
        if nifty_close is not None and len(nifty_close) > 64:
            r_n = float(nifty_close.iloc[-1]) / float(nifty_close.iloc[-64]) - 1
            rs3m = (r_s - r_n) * 100
        else:
            rs3m = r_s * 100            # no benchmark → absolute 3M return

    # Bollinger bandwidth squeeze + tight base (measured just before the move)
    bw = (4 * c.rolling(20).std()) / c.rolling(20).mean()
    brk = _find_breakout(h, c, v)
    age = brk["age"] if brk else 0
    ref_i = -(age + 2)
    bw_hist = bw.iloc[-(120 + age + 1):-(age + 1)].dropna()
    squeeze = bool(len(bw_hist) > 30 and pd.notna(bw.iloc[ref_i])
                   and (bw_hist <= bw.iloc[ref_i]).mean() <= 0.25)
    rng10 = (float(h.iloc[-(11 + age):-(1 + age)].max()) - float(l.iloc[-(11 + age):-(1 + age)].min()))
    tight = bool(float(c.iloc[ref_i]) > 0 and rng10 / float(c.iloc[ref_i]) <= 0.08)

    ext_pct = (ltp / ema20 - 1) * 100
    stack = ema20 > ema50 and ltp > ema20 and (ema200 is None or ema50 > ema200)
    base = {
        "sym": sym, "ltp": ltp, "chg": chg, "rsi": rsi, "rs3m": rs3m,
        "squeeze": squeeze, "tight": tight, "ext_pct": ext_pct, "atr": atr,
        "atr_pct": atr / ltp * 100, "tv_cr": traded_value / 1e7,
        "delivery": delivery_pct, "kind": "NONE", "score": 0.0,
        "reasons": [], "flags": [],
    }

    # ───────────────────────── confirmed breakout ─────────────────────────
    if brk and ltp > ema50:
        k = brk["age"]
        hi_k, lo_k, cl_k = float(h.iloc[-(1 + k)]), float(l.iloc[-(1 + k)]), float(c.iloc[-(1 + k)])
        clv = (cl_k - lo_k) / (hi_k - lo_k) if hi_k > lo_k else 0.5

        cls_pts = {"52W High": 30, "55-Day High": 24, "20-Day High": 16}[brk["label"]]
        age_mult = {0: 1.0, 1: 0.7, 2: 0.4}[k]
        s_break = cls_pts * age_mult
        s_vol = _clamp((brk["vol_ratio"] - 1.0) / 2.0 * 20, 0, 20)
        s_trend = (8 if stack else (4 if ltp > ema20 > ema50 else 0))
        s_trend += 4 if (ema200 is not None and ltp > ema200 and ema50 > ema200) else 0
        s_trend += 4 if macd_hist > 0 else 0
        s_trend += 4 if 55 <= rsi <= 75 else (2 if 50 <= rsi < 55 else 0)
        s_candle = 10 if clv >= 0.8 else 6 if clv >= 0.6 else 3 if clv >= 0.5 else 0
        s_base = (6 if squeeze else 0) + (4 if tight else 0)
        s_rs = _clamp((rs3m or 0) / 2.0, -5, 10)
        s_del = 0.0
        if delivery_pct is not None:
            s_del = 5 if delivery_pct >= 60 else 3 if delivery_pct >= 45 else 0

        penalty = 0.0
        flags = []
        if ext_pct > MAX_EXTENSION_PCT:
            flags.append(f"extended {ext_pct:.0f}% above EMA20 — do not chase")
        elif ext_pct > 8:
            penalty += 4
            flags.append(f"stretched {ext_pct:.0f}% above EMA20")
        if rsi > 80:
            penalty += 5
            flags.append(f"RSI {rsi:.0f} very hot")
        if (ltp - brk["level"]) / atr > 3:
            penalty += 5
            flags.append("price already >3 ATR past the breakout level")
        if brk["vol_ratio"] < 1.2:
            flags.append("weak volume confirmation")
        if clv < 0.5:
            flags.append("weak close (long upper wick)")

        score = _clamp(s_break + s_vol + s_trend + s_candle + s_base + s_rs + s_del - penalty, 0, 100)

        reasons = [f"closed above {brk['label']} ₹{brk['level']:,.2f}"
                   + (" today" if k == 0 else f" ({k}d ago)")]
        reasons.append(f"volume {brk['vol_ratio']:.1f}× 20D avg")
        if squeeze:
            reasons.append("Bollinger squeeze before the move")
        elif tight:
            reasons.append("tight 10-day base")
        if clv >= 0.8:
            reasons.append("closed near the day's high")
        if stack:
            reasons.append("EMA 20>50>200 aligned" if ema200 is not None else "EMA 20>50 aligned")
        if rs3m is not None and rs3m >= 5:
            reasons.append(f"beating Nifty by {rs3m:.0f} pts (3M)")
        if delivery_pct is not None and delivery_pct >= 60:
            reasons.append(f"delivery {delivery_pct:.0f}%")

        passes = (brk["vol_ratio"] >= 1.2 and score >= 50)
        # One classification threshold: over 10% above EMA20 is NEVER
        # a ranked breakout or a trade-ready candidate.
        if passes and ext_pct > MAX_EXTENSION_PCT:
            base.update({
                "kind": "EXTENDED", "label": brk["label"],
                "score": round(score, 1), "vol_ratio": brk["vol_ratio"],
                "reasons": reasons, "flags": flags,
            })
            return base
        if passes:
            from msk_target_levels import calculate_targets
            levels = calculate_targets(h.to_numpy(), l.to_numpy(), len(c)-1,
                entry=ltp, atr=atr, side="LONG")
            base.update({
                "kind": "BREAKOUT", "label": brk["label"], "level": brk["level"],
                "age": k, "vol_ratio": brk["vol_ratio"], "clv": clv,
                "score": round(score, 1), "reasons": reasons, "flags": flags,
                "entry": ltp, "level_status": "OBSERVATION_ONLY",
            })
            if levels:
                base.update(levels)
                base["level_status"] = "STRUCTURE"
                base["risk_pct"] = (ltp - levels["sl"]) / ltp * 100
        return base

    # ─────────────────────────── near-breakout watch ──────────────────────
    near = _nearest_overhead_level(h, ltp)
    if near and ltp > ema50 and ema20 > ema50 and 48 <= rsi <= 72 and ext_pct < 8:
        vol5 = float(v.iloc[-5:].mean())
        vol20 = float(v.iloc[-21:-1].mean())
        dryup = vol20 > 0 and vol5 / vol20 < 0.9
        w = (35 * (1 - near["dist"] / 2.0)
             + (20 if squeeze else 0) + (15 if tight else 0)
             + (15 if ltp > ema20 else 0)
             + 15 * _clamp((rs3m or 0) / 15.0, 0, 1))
        trigger = near["level"] * 1.002
        reasons = [f"{near['dist']:.1f}% below {near['label']} ₹{near['level']:,.2f}"]
        if squeeze:
            reasons.append("Bollinger squeeze (coiling)")
        elif tight:
            reasons.append("tight 10-day base")
        if dryup:
            reasons.append("volume drying up (classic pre-breakout)")
        if stack:
            reasons.append("trend stack intact")
        base.update({
            "kind": "WATCH", "label": near["label"], "level": near["level"],
            "dist": near["dist"], "score": round(_clamp(w, 0, 100), 1),
            "reasons": reasons, "entry": trigger,
            "level_status": "OBSERVATION_ONLY",
        })
    return base


# ══════════════════════════════════════════════════════════════════════════
# Market regime — do breakouts have a tailwind?
# ══════════════════════════════════════════════════════════════════════════
def market_regime(nifty_df: Optional[pd.DataFrame]) -> dict:
    if nifty_df is None or len(nifty_df) < 60:
        return {"text": "Nifty trend unavailable", "supportive": None}
    c = nifty_df["Close"]
    ltp = float(c.iloc[-1])
    e50 = float(c.ewm(span=50, adjust=False).mean().iloc[-1])
    e200 = float(c.ewm(span=200, adjust=False).mean().iloc[-1]) if len(c) >= 200 else None
    r1m = (ltp / float(c.iloc[-22]) - 1) * 100 if len(c) > 22 else 0.0
    if ltp > e50 and (e200 is None or ltp > e200):
        txt, sup = f"Nifty {ltp:,.0f} above 50 & 200 EMA ({r1m:+.1f}% 1M) — breakouts have a tailwind", True
    elif ltp > e50:
        txt, sup = f"Nifty {ltp:,.0f} above 50 EMA but below 200 EMA ({r1m:+.1f}% 1M) — selective", None
    else:
        txt, sup = f"Nifty {ltp:,.0f} below 50 EMA ({r1m:+.1f}% 1M) — breakouts fail more often, size down", False
    return {"text": txt, "supportive": sup}


# ══════════════════════════════════════════════════════════════════════════
# Scan orchestration
# ══════════════════════════════════════════════════════════════════════════
def _last_completed_session(now=None):
    """Completed NSE weekday session, conservatively ignoring unknown holidays."""
    now = (now or datetime.now(IST)).astimezone(IST)
    today = pd.Timestamp(now.date())
    if now.weekday() < 5 and (now.hour, now.minute) >= (16, 0):
        return today.date()
    return (today - pd.offsets.BDay(1)).date()


def _completed_session_frame(frame, session):
    """Drop unfinished bars; reject stale/misdated provider histories."""
    if frame is None or getattr(frame, "empty", True):
        return None
    try:
        days = [pd.Timestamp(x).date() for x in frame.index]
        clean = frame.loc[[d <= session for d in days]].sort_index()
        if (len(clean) < MIN_BARS or not clean.index.is_unique or
                pd.Timestamp(clean.index[-1]).date() != session):
            return None
        return clean
    except (TypeError, ValueError, KeyError, AttributeError):
        return None


def get_cached() -> Optional[dict]:
    """Reuse a verified completed-session result; coalesce Neon cache misses.

    Only one reader per process may query Neon at a time. Missing or failed
    lookups are throttled for 60 seconds, never treated as valid stock data.
    A new completed NSE session bypasses the previous session's miss.
    """
    completed = _last_completed_session()
    now = time.monotonic()
    with _state_lock:
        result = _state["result"]
        if (result and result.get("data_session") == completed and
                result.get("coverage", 0) >= MIN_SCAN_COVERAGE):
            return result
        if (_state.get("buzz_miss_session") == completed and
                now - _state.get("buzz_miss_checked", -1e12) < 60):
            return None
        try:
            from stocks_buzz_snapshot import load_verified_scan
            result = load_verified_scan()
            if result is not None:
                result["coverage"] = result["downloaded"] / result["universe_size"]
                _state.update(result=result, ts=time.time(), buzz_miss_session=None)
                return result
        except Exception as exc:
            logger.warning("Stocks Buzz durable snapshot unavailable: %s",
                           type(exc).__name__)
        _state.update(buzz_miss_session=completed, buzz_miss_checked=now)
        return None

def run_scan(progress_cb: Optional[Callable[[int, int], None]] = None, *,
             save_snapshot: bool = True) -> dict:
    """Full-universe scan with bounded OHLCV RAM and the original coverage gate.

    Keep at most one 100-symbol batch of DataFrames in memory. Stage verified
    candles in an anonymous temporary file, then score only after the full
    universe meets the completed-session coverage requirement. The temporary
    file is local to this scan, never a customer/DB cache, and always closes.
    No stock, trading threshold, fallback source, or coverage limit changes.
    """
    import pickle
    import tempfile

    t0 = time.time()
    uni = get_universe()
    symbols: List[str] = uni["symbols"]
    delivery: Dict[str, float] = uni.get("delivery", {}) or {}
    if len(symbols) < MIN_UNIVERSE_FOR_TOP1000 or uni.get("degraded"):
        raise ValueError("Stock universe degraded: not enough NSE companies for a Top-1000 scan")

    completed = _last_completed_session()
    nifty = _completed_session_frame(index_history("^NSEI", "1y"), completed)
    benchmark_source = "Yahoo EOD"
    if nifty is None and os.getenv("MSK_BUZZ_ALLOW_SECONDARY_EOD", "").lower() == "true":
        from stocks_buzz_benchmark import recover_nifty
        rows = recover_nifty(completed)
        if rows:
            nifty = _completed_session_frame(
                pd.DataFrame(rows, columns=["Date", "Open", "High", "Low", "Close"])
                  .set_index("Date"), completed)
            if nifty is not None:
                benchmark_source = "NSE Indices official history + daily index archive"
                logger.info("MSK_BUZZ_BENCHMARK_RECOVERED session=%s", completed)
    if nifty is None or len(nifty) < 65:
        raise ValueError("Nifty benchmark has no verified completed-session candles")
    nifty_close = nifty["Close"]

    # Preserve the old provider request shape (100 symbols per Yahoo batch)
    # and its per-batch fallback ceiling, but never retain the full 1y history
    # of all 1000 NSE stocks as a single large Python dictionary.
    batch_size = 100
    valid_count = 0
    primary_downloaded = 0
    secondary_count = 0
    archive_count = 0
    allow_secondary = os.getenv("MSK_BUZZ_ALLOW_SECONDARY_EOD", "").lower() == "true"
    archive = None
    if allow_secondary:
        from smart_chart_eod_recovery import ArchiveRecovery
        from portfolio_doctor_live import doctor_trading_session, PortfolioDoctorError
        try:
            if doctor_trading_session(completed):
                archive = ArchiveRecovery((sym + ".NS" for sym in symbols), completed)
        except PortfolioDoctorError:
            logger.info("Stocks Buzz exchange calendar unavailable for %s", completed)
    missing: List[str] = []
    breakouts, watch, liquid, extended = [], [], 0, 0
    extended_setups = []

    with tempfile.TemporaryFile(mode="w+b") as staged:
        for start in range(0, len(symbols), batch_size):
            part = symbols[start:start + batch_size]

            def batch_progress(done, _total):
                if progress_cb:
                    progress_cb(min(primary_downloaded + done, len(symbols)),
                                len(symbols))

            batch = bulk_history(part, "1y", chunk_size=batch_size,
                                 progress_cb=batch_progress)
            primary_downloaded += len(batch)
            for sym in part:
                frame = batch.get(sym)
                clean = _completed_session_frame(frame, completed)
                if clean is None and archive is not None and frame is not None and len(frame) >= MIN_BARS - 1:
                    clean = _completed_session_frame(archive(sym + ".NS", frame), completed)
                    if clean is not None:
                        archive_count += 1
                if clean is None:
                    missing.append(sym)
                    continue
                # Anonymous local file stores exact pandas candle values:
                # no rounding, no additional dependencies or DB writes.
                pickle.dump((sym, clean), staged, protocol=pickle.HIGHEST_PROTOCOL)
                valid_count += 1
            del batch

        coverage = valid_count / len(symbols) if symbols else 0.0
        # This existing optional fallback is restricted to the scheduled
        # after-close worker. A Telegram button cannot enable it by default.
        if coverage < MIN_SCAN_COVERAGE and allow_secondary:
            from concurrent.futures import ThreadPoolExecutor
            from overnight_index_sources import fetch_tej_history

            def fetch_verified(sym):
                frame = fetch_tej_history(sym, completed)
                return sym, _completed_session_frame(frame, completed)

            # map() eagerly submits its iterable. Bound completed frames retained
            # behind a slow response while preserving the original symbol order.
            workers = 8
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for start in range(0, len(missing), workers):
                    for sym, frame in pool.map(fetch_verified, missing[start:start + workers]):
                        if frame is not None:
                            pickle.dump((sym, frame), staged,
                                        protocol=pickle.HIGHEST_PROTOCOL)
                            valid_count += 1
                            secondary_count += 1
            coverage = valid_count / len(symbols) if symbols else 0.0
            logger.info("MSK_BUZZ_SECONDARY_EOD session=%s recovered=%d total=%d",
                        completed, secondary_count, len(symbols))

        # Fail closed BEFORE loading or scoring any staged candidate. A
        # partially downloaded universe cannot produce a ranking or snapshot.
        if coverage < MIN_SCAN_COVERAGE:
            raise ValueError(
                f"Current NSE session {completed}: only {valid_count}/{len(symbols)} "
                "valid stock histories; ranking withheld")

        staged.seek(0)
        for _ in range(valid_count):
            sym, df = pickle.load(staged)
            try:
                r = analyze_stock(sym, df, nifty_close, delivery.get(sym))
            except Exception as exc:
                logger.debug("[buzz] analyze %s failed: %s", sym, exc)
                continue
            if r is None:
                continue
            liquid += 1
            if r["kind"] == "BREAKOUT":
                breakouts.append(r)
            elif r["kind"] == "WATCH":
                watch.append(r)
            elif r["kind"] == "EXTENDED":
                extended += 1
                extended_setups.append(r)

    breakouts.sort(key=lambda x: (x["score"], x["vol_ratio"]), reverse=True)
    watch.sort(key=lambda x: x["score"], reverse=True)
    extended_setups.sort(key=lambda x: x["score"], reverse=True)

    result = {
        "ts": datetime.now(IST), "elapsed": time.time() - t0,
        "data_session": completed, "coverage": coverage,
        "universe_size": len(symbols), "downloaded": valid_count, "liquid": liquid,
        "source": uni.get("source", "?"), "note": uni.get("note"),
        "degraded": uni.get("degraded", False),
        "secondary_count": secondary_count,
        "archive_recovered": archive_count,
        "price_sources": "Yahoo EOD" + (" + NSE final Bhavcopy" if archive_count else "")
                         + (" + TejHQ verified raw NSE EOD" if secondary_count else ""),
        "breakouts": breakouts, "watch": watch, "extended": extended,
        "extended_setups": extended_setups,
        "regime": market_regime(nifty), "benchmark_source": benchmark_source,
    }
    with _state_lock:
        _state["result"] = result
        _state["ts"] = time.time()
    logger.info("[buzz] scan done in %.0fs: %d/%d downloaded, %d liquid, "
                "%d breakouts, %d watch (bounded batches)",
                result["elapsed"], valid_count, len(symbols), liquid,
                len(breakouts), len(watch))
    # Live callers retain the legacy optional durable save. The scheduled
    # worker saves once explicitly and must surface a failed Neon write.
    if save_snapshot:
        try:
            from stocks_buzz_snapshot import save_verified_scan
            if save_verified_scan(result):
                logger.info("MSK_BUZZ_SCAN_DURABLE session=%s", completed)
        except Exception as exc:
            logger.warning("MSK_BUZZ_SCAN_DURABLE_FAILED type=%s",
                           type(exc).__name__)
    return result

# ══════════════════════════════════════════════════════════════════════════
# Telegram formatting
# ══════════════════════════════════════════════════════════════════════════
def _e(s) -> str:
    return html.escape(str(s), quote=False)


def _stars(score: float) -> str:
    return "🔥🔥🔥" if score >= 80 else "🔥🔥" if score >= 65 else "🔥"


def _safe_float(value):
    """Missing or non-finite risk inputs must fail closed."""
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _trade_ready_block_reasons(r: dict) -> List[str]:
    """Independent, explainable gates; a score is never a trade permit."""
    reasons = []
    risk = _safe_float(r.get("risk_pct"))
    rsi = _safe_float(r.get("rsi"))
    extension = _safe_float(r.get("ext_pct"))
    volume = _safe_float(r.get("vol_ratio"))
    turnover = _safe_float(r.get("tv_cr"))
    if risk is None or risk < 0:
        reasons.append("stop loss risk unavailable")
    elif risk > MAX_TRADE_RISK_PCT:
        reasons.append(f"stop loss {risk:.1f}% > 8% limit")
    if rsi is None or not 50 <= rsi <= 75:
        reasons.append(f"RSI {rsi:.0f} outside 50–75" if rsi is not None else "RSI unavailable")
    if extension is None or extension > MAX_EXTENSION_PCT:
        reasons.append(f"EMA20 extension {extension:.1f}% > 10% limit"
                       if extension is not None else "EMA20 extension unavailable")
    if volume is None or volume < 2:
        reasons.append(f"volume {volume:.1f}× < 2× limit"
                       if volume is not None else "volume confirmation unavailable")
    if turnover is None or turnover < MIN_TRADED_VALUE / 1e7:
        reasons.append(f"turnover ₹{turnover:.1f} Cr < ₹2 Cr liquidity limit"
                       if turnover is not None else "liquidity unavailable")
    from msk_target_levels import target_quality
    if not target_quality(r, min_rr=1.5):
        reasons.append("target structure or 1:1.5 reward/risk not verified")
    return reasons


def _partition_breakouts(result: dict):
    """Recheck even old Neon snapshots so previous rankings cannot bypass gates."""
    confirmed = []
    extended = list(result.get("extended_setups") or [])
    for row in result.get("breakouts", []):
        ext = _safe_float(row.get("ext_pct"))
        if ext is not None and ext > MAX_EXTENSION_PCT:
            extended.append(dict(row, kind="EXTENDED"))
        else:
            confirmed.append(row)
    trade_ready = [row for row in confirmed if not _trade_ready_block_reasons(row)]
    return confirmed, trade_ready, extended


def _buzz_data_status(result: dict, now=None):
    """Age in completed weekday sessions, not calendar days (weekend safe)."""
    try:
        day = pd.Timestamp(result["data_session"]).date()
        expected = _last_completed_session(now)
        if day > expected:
            return "STALE", None
        lag = max(0, len(pd.bdate_range(day, expected)) - 1)
        # A prior completed NSE session is historical, never trade-ready.
        # The last completed day must match exactly to claim FRESH.
        return ("FRESH" if lag == 0 and day == expected else "STALE"), lag
    except (ValueError, TypeError, KeyError):
        return "STALE", None


def _breakout_card(i: int, r: dict, trade_ready: bool = False) -> str:
    icon = "🟢" if r["chg"] >= 0 else "🔴"
    lines = [
        f"<b>{i}. {_e(r['sym'])}</b>  ₹{r['ltp']:,.2f} {icon}{r['chg']:+.2f}%  "
        f"{_stars(r['score'])} <b>{r['score']:.0f}</b>/100",
        "   📌 " + " · ".join(r["reasons"][:4]),
        f"   RSI {r['rsi']:.0f}  |  ATR {r['atr_pct']:.1f}%  |  Turnover ₹{r['tv_cr']:.0f} Cr/day",
    ]
    if trade_ready:
        lines.extend([
            f"   🎯 Reference Entry ₹{r['entry']:,.2f}  SL ₹{r['sl']:,.2f} (-{r['risk_pct']:.1f}%)",
            f"       T1 ₹{r['t1']:,.2f} (resistance; 1:{(r['t1']-r['entry'])/(r['entry']-r['sl']):.1f})",
            (f"       T2 ₹{r['t2']:,.2f} (conditional; 1:{(r['t2']-r['entry'])/(r['entry']-r['sl']):.1f})"
             if r.get("t2") is not None else "       T2: no verified resistance above T1"),
        ])
    else:
        blocked = _trade_ready_block_reasons(r)
        lines.append("   ⛔ Blocked from trade-ready: " + "; ".join(blocked)
                     if blocked else "   ✅ Meets risk gates; see separate trade-ready section")
    if r.get("flags"):
        lines.append("   ⚠️ " + "; ".join(r["flags"][:2]))
    return "\n".join(lines)


def _extended_card(i: int, r: dict) -> str:
    return (f"<b>{i}. {_e(r['sym'])}</b>  ₹{r['ltp']:,.2f}  "
            f"score {r['score']:.0f}/100 — {_safe_float(r.get('ext_pct')) or 0:.1f}% above EMA20\n"
            "   🚫 Extended / Do Not Chase — no entry or targets issued")

def _watch_card(i: int, r: dict) -> str:
    return (
        f"<b>{i}. {_e(r['sym'])}</b>  ₹{r['ltp']:,.2f} ({r['chg']:+.2f}%) score {r['score']:.0f}\n"
        f"   👀 " + " · ".join(r["reasons"][:3]) + "\n"
        f"   Research watch only — possible trigger above ₹{r['entry']:,.2f}; no trade signal"
    )

def _quality_shortlist(result: dict, n: int = 10) -> List[dict]:
    """Strict fresh-session conditional long setups; never fill with research."""
    if _buzz_data_status(result)[0] != "FRESH" or result.get("degraded"):
        return []
    try:
        size, count = int(result["universe_size"]), int(result["downloaded"])
        if size < 800 or not 0 <= count <= size or count / size < 0.8:
            return []
    except (KeyError, ValueError, TypeError, ZeroDivisionError):
        return []
    _, ready, _ = _partition_breakouts(result)
    eligible = []
    for row in ready:
        score = _safe_float(row.get("score"))
        age = _safe_float(row.get("age"))
        entry, stop, t1, risk_pct = (_safe_float(row.get(k)) for k in ("entry", "sl", "t1", "risk_pct"))
        # Conservative screening rules, not a backtested win probability.
        if (row.get("kind") != "BREAKOUT" or row.get("side", "LONG") != "LONG"
                or score is None or not 70 <= score <= 100 or age != 0
                or any(v is None for v in (entry, stop, t1, risk_pct))
                or not 0 < stop < entry < t1
                or not 0 < (entry-stop)/entry*100 <= 8
                or abs(risk_pct - (entry-stop)/entry*100) > .01):
            continue
        eligible.append(row)
    eligible.sort(key=lambda r: (-float(r["score"]),
                                 -(float(r["t1"])-float(r["entry"]))/(float(r["entry"])-float(r["sl"])),
                                 str(r["sym"])))
    unique, seen = [], set()
    cap = max(0, min(10, int(n)))
    for row in eligible:
        if len(unique) >= cap:
            break
        symbol = str(row["sym"]).strip().upper()
        if symbol and symbol not in seen:
            seen.add(symbol)
            unique.append(row)
    return unique


def _nearby_watchlist(result: dict, n: int = 5) -> List[dict]:
    """Fresh, liquid, near-resistance observations, never trade permits."""
    if _buzz_data_status(result)[0] != "FRESH" or result.get("degraded"):
        return []
    try:
        size, count = int(result["universe_size"]), int(result["downloaded"])
        if size < 800 or not 0 <= count <= size or count / size < 0.8:
            return []
    except (KeyError, ValueError, TypeError, ZeroDivisionError):
        return []
    candidates = []
    for row in result.get("watch") or []:
        if row.get("kind") != "WATCH":
            continue
        score, close, resistance, rsi, extension, turnover = (
            _safe_float(row.get(k)) for k in ("score", "ltp", "level", "rsi", "ext_pct", "tv_cr"))
        if (any(v is None for v in (score, close, resistance, rsi, extension, turnover))
                or not 60 <= score <= 100 or close < 20 or resistance <= close
                or not 48 <= rsi <= 72 or not 0 <= extension < 8 or turnover < 2):
            continue
        distance = (resistance / close - 1) * 100
        if not 0 < distance <= 2:
            continue
        candidates.append(dict(row, observation_distance=distance))
    candidates.sort(key=lambda r: (-float(r["score"]), r["observation_distance"], str(r["sym"])))
    selected, seen = [], set()
    cap = max(0, min(10, int(n)))
    for row in candidates:
        if len(selected) >= cap:
            break
        symbol = str(row["sym"]).strip().upper()
        if symbol and symbol not in seen:
            seen.add(symbol)
            selected.append(row)
    return selected


def top_symbols(result: dict, n: int = 5) -> List[str]:
    return [r["sym"] for r in _quality_shortlist(result, n)]


def format_buzz(result: dict, top_n: int = 10, watch_n: int = 5) -> List[str]:
    """Compact conditional trade plans with explicit session and source provenance."""
    status, lag = _buzz_data_status(result)
    downloaded = int(result.get("downloaded") or 0)
    universe_size = int(result.get("universe_size") or 0)
    coverage_text = (
        f"{downloaded}/{universe_size} ({downloaded / universe_size * 100:.1f}%)"
        if universe_size > 0 else "unavailable (0/0)"
    )
    generated_at = result.get("ts")
    if isinstance(generated_at, datetime) and generated_at.tzinfo:
        generated_text = generated_at.astimezone(IST).strftime("%d-%b-%Y %H:%M IST")
    else:
        generated_text = "unknown"
    confirmed, _, extended = _partition_breakouts(result)
    saved_extended = result.get("extended_setups") or []
    extended_count = (max(int(result.get("extended") or 0), len(saved_extended))
                      + max(0, len(extended) - len(saved_extended)))
    chosen = _quality_shortlist(result, top_n)
    lines = [
        "🔥 <b>STOCKS BUZZ — Breakout Radar</b>",
        f"📅 EOD session: {result.get('data_session', 'unknown')} | DATA STATUS: <b>{status}</b>",
        f"Generated: {generated_text} | Completed sessions behind: {lag if lag is not None else 'unknown'}",
        f"Scanned: {coverage_text}",
        f"Universe: {_e(result.get('source', 'not recorded'))}",
        f"Benchmark source: {_e(result.get('benchmark_source', 'not recorded'))}",
        f"EOD price sources: {_e(result.get('price_sources', 'not recorded'))}",
        f"{len(confirmed)} confirmed breakouts · {extended_count} extended excluded",
        "✅ <b>TRADE-READY BREAKOUTS — CONDITIONAL LONG SETUPS</b>",
        f"Shortlist: {len(chosen)}/10 maximum unique stocks",
    ]
    if status != "FRESH":
        lines.append("⛔ No trade-ready calls on stale data.")
    elif not chosen:
        lines.append("⛔ NO QUALIFYING TRADE SETUP — WAIT.")
        nearby = _nearby_watchlist(result, min(top_n, watch_n))
        if nearby:
            lines.extend(["", "👀 <b>NEAR BREAKOUT — NOT CONFIRMED TRADE</b>"])
            for i, row in enumerate(nearby, 1):
                lines.extend([
                    f"<b>{i}. {_e(row['sym'])}</b> | EOD ₹{float(row['ltp']):,.2f} | Score {float(row['score']):.0f}/100",
                    f"Resistance ₹{float(row['level']):,.2f} | {row['observation_distance']:.2f}% below",
                ])
            lines.append("WAIT: price breakout, volume and risk/target structure are not confirmed. No entry, stop or targets issued.")
        else:
            lines.append("No verified near-breakout observations meet the watchlist rules.")
    for i, row in enumerate(chosen, 1):
        entry, sl, t1 = (float(row[k]) for k in ("entry", "sl", "t1"))
        rr = (t1-entry)/(entry-sl)
        risk = (entry-sl)/entry*100
        t2 = f" | T2 ₹{float(row['t2']):,.2f}" if row.get("t2") is not None else ""
        lines.extend([
            "",
            f"<b>{i}. {_e(row['sym'])} — LONG SETUP</b> | Score {float(row['score']):.0f}/100",
            f"Reference Entry ₹{entry:,.2f} | SL ₹{sl:,.2f}",
            f"T1 ₹{t1:,.2f}{t2}",
            f"R:R 1:{rr:.1f} | Risk {risk:.1f}% | Vol {float(row['vol_ratio']):.1f}×",
        ])
    lines.extend([
        "",
        "EOD setups only. Before entry, verify the live quote and breakout, "
        "and recalculate risk/reward. Skip if price is below trigger, gaps away, "
        "or no longer meets the 1:1.5 minimum. No live execution confirmation.",
        "Score is heuristic, not a win probability. Educational only; no guaranteed returns.",
    ])
    return ["\n".join(lines)]
