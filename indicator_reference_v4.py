"""Shadow reference convention v1. No I/O, forecasts or production wiring."""
import math
from statistics import fmean, pstdev

VERSION = "sma-wilder-shadow-v1"
MAX_BARS = 2000


def _number(x):
    return type(x) in (int, float) and math.isfinite(x) and 0 < x <= 1e12


def _smooth(values, period, alpha):
    if len(values) < period:
        return []
    result = [fmean(values[:period])]
    for x in values[period:]:
        result.append(result[-1] + alpha * (x - result[-1]))
    return result


def calculate(bars, *, completed_verified=False, basis_verified=False):
    """Caller must establish ordered completed sessions and a consistent price basis.

    SMA-seeded EMA and Wilder smoothing; ATR excludes the first bar without a
    previous close. ADX seeds from the first 14 DX values. Zero TR gives zero DI.
    Flat RSI is explicitly neutral (50). No implicit filling or shortening.
    """
    if completed_verified is not True or basis_verified is not True:
        raise ValueError("unverified sessions or price basis")
    if not isinstance(bars, (list, tuple)) or not 1 <= len(bars) <= MAX_BARS:
        raise ValueError("invalid bar count")
    for row in bars:
        if (not isinstance(row, (list, tuple)) or len(row) != 4 or
                not all(_number(x) for x in row) or
                not row[2] <= min(row[0], row[3]) <= max(row[0], row[3]) <= row[1]):
            raise ValueError("invalid OHLC")
    o, h, l, c = zip(*bars)
    result = dict.fromkeys(("rsi14", "ema20", "sma50", "sma200", "macd", "macd_signal",
                            "macd_hist", "atr14", "adx14", "plus_di14", "minus_di14",
                            "bb_mid", "bb_upper", "bb_lower", "prior_support20", "prior_resistance20"))
    for name, p in (("sma50", 50), ("sma200", 200)):
        if len(c) >= p:
            result[name] = fmean(c[-p:])
    ema = _smooth(c, 20, 2/21)
    if ema:
        result["ema20"] = ema[-1]
        mid, sd = fmean(c[-20:]), pstdev(c[-20:])
        result.update(bb_mid=mid, bb_upper=mid+2*sd, bb_lower=mid-2*sd)
    fast, slow = _smooth(c, 12, 2/13), _smooth(c, 26, 2/27)
    if slow:
        line = [a-b for a,b in zip(fast[14:],slow)]
        result["macd"] = line[-1]
        sig = _smooth(line, 9, 2/10)
        if sig:
            result.update(macd_signal=sig[-1], macd_hist=line[-1]-sig[-1])
    delta = [b-a for a,b in zip(c,c[1:])]
    gain = _smooth([max(x,0) for x in delta],14,1/14)
    loss = _smooth([max(-x,0) for x in delta],14,1/14)
    if gain:
        total = gain[-1]+loss[-1]
        result["rsi14"] = 50.0 if total == 0 else 100*(gain[-1]/total)
    tr, plus, minus = [], [], []
    for i in range(1,len(c)):
        tr.append(max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1])))
        up, down = h[i]-h[i-1], l[i-1]-l[i]
        plus.append(up if up>down and up>0 else 0.0)
        minus.append(down if down>up and down>0 else 0.0)
    atr = _smooth(tr,14,1/14)
    if atr:
        p, m = _smooth(plus,14,1/14), _smooth(minus,14,1/14)
        pos = [100*(a/b) if b else 0.0 for a,b in zip(p,atr)]
        neg = [100*(a/b) if b else 0.0 for a,b in zip(m,atr)]
        result.update(atr14=atr[-1],plus_di14=pos[-1],minus_di14=neg[-1])
        dx = [100*abs(a-b)/(a+b) if a+b else 0.0 for a,b in zip(pos,neg)]
        adx = _smooth(dx,14,1/14)
        if adx:
            result["adx14"] = adx[-1]
    if len(c) >= 21:
        result.update(prior_support20=min(l[-21:-1]),prior_resistance20=max(h[-21:-1]))
    return result
