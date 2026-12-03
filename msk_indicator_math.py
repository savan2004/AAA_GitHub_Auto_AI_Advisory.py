"""Shared indicators: documented seeds, finite input and no gap filling.

EMA/MACD retain first-observation EMA seed for strategy compatibility.
ATR starts with the first candle range and an arithmetic mean of n ranges.
ADX uses n actual directional movements (first candle has no movement);
the first ADX is the mean of n consecutive DX values. Flat DX/DI are zero.
All recursive calculations restart after invalid observations. No I/O.
"""
import math
import numpy as np
import pandas as pd


def _period(n):
    if type(n) is not int or n<1:
        raise ValueError("invalid indicator period")


def _number(x,positive=False):
    if isinstance(x,(bool,np.bool_)):
        return np.nan
    try:
        v=float(x)
        return v if math.isfinite(v) and (not positive or v>0) else np.nan
    except (ValueError,TypeError,OverflowError):
        return np.nan


def _clean(s,positive=False):
    if not isinstance(s,pd.Series) or not s.index.is_unique or not s.index.is_monotonic_increasing:
        raise ValueError("invalid indicator series")
    return pd.Series([_number(x,positive) for x in s],index=s.index,name=s.name,dtype=float)


def _smooth(series,period,*,alpha,mean_seed,min_periods):
    values=[]
    count=0; state=0.0
    for v in series:
        if not math.isfinite(v):
            count=0; state=0.0; values.append(np.nan); continue
        count+=1
        if mean_seed and count<=period:
            state+=v/period
        elif count==1:
            state=v
        else:
            state=(1-alpha)*state+alpha*v
        if not math.isfinite(state):
            count=0; state=0.0; values.append(np.nan); continue
        values.append(state if count>=min_periods else np.nan)
    return pd.Series(values,index=series.index,name=series.name,dtype=float)


def ema(close,period,*,min_periods=0):
    _period(period)
    if type(min_periods) is not int or min_periods<0:
        raise ValueError("invalid minimum periods")
    return _smooth(_clean(close),period,alpha=2/(period+1),mean_seed=False,min_periods=max(1,min_periods))


def macd(close,fast=12,slow=26,signal=9):
    for n in (fast,slow,signal): _period(n)
    if fast>=slow:
        raise ValueError("MACD fast period must precede slow")
    prices=_clean(close,positive=True)
    line=ema(prices,fast)-ema(prices,slow)
    sig=ema(line,signal)
    return line,sig,line-sig


def wilder(series,period=14):
    _period(period)
    return _smooth(_clean(series),period,alpha=1/period,mean_seed=True,min_periods=period)


def _ohlc(high,low,close):
    h,l,c=(_clean(s,positive=True) for s in (high,low,close))
    if not h.index.equals(l.index) or not h.index.equals(c.index):
        raise ValueError("OHLC indices differ")
    valid=(h>=l)&(c>=l)&(c<=h)
    return h.where(valid),l.where(valid),c.where(valid)


def _range(h,l,c):
    previous=c.shift()
    tr=pd.concat([h-l,(h-previous).abs(),(l-previous).abs()],axis=1).max(axis=1)
    return tr.where(c.notna())


def true_range(high,low,close):
    return _range(*_ohlc(high,low,close))


def atr_series(high,low,close,period=14):
    return wilder(true_range(high,low,close),period)


def directional_series(high,low,close,period=14):
    _period(period)
    h,l,c=_ohlc(high,low,close)
    tr=_range(h,l,c)
    atr=wilder(tr,period)
    up,down=h.diff(),-l.diff()
    movement=c.notna()&c.shift().notna()
    pdm=up.where((up>down)&(up>0),0.0).where(movement)
    mdm=down.where((down>up)&(down>0),0.0).where(movement)
    # DI denominator must span exactly the same n actual movement intervals.
    denom=wilder(tr.where(movement),period)
    pdi=(100*wilder(pdm,period)/denom.replace(0,np.nan)).mask(denom==0,0.0)
    mdi=(100*wilder(mdm,period)/denom.replace(0,np.nan)).mask(denom==0,0.0)
    total=pdi+mdi
    dx=(100*(pdi-mdi).abs()/total.replace(0,np.nan)).mask(total==0,0.0)
    return atr,wilder(dx,period),pdi,mdi


def bollinger(close,window=20,num_sd=2.0):
    _period(window)
    sd=_number(num_sd)
    if not math.isfinite(sd) or sd<0:
        raise ValueError("invalid Bollinger multiplier")
    prices=_clean(close,positive=True)
    mid=prices.rolling(window,min_periods=window).mean()
    std=prices.rolling(window,min_periods=window).std(ddof=0)
    return mid,mid+sd*std,mid-sd*std


def confirmed_swing_levels(high,low,*,window=5,lookback=180):
    """Use only confirmed pivots in valid complete local windows, not future bars.

    Equal-price plateaus are counted once per consecutive run of equal pivots.
    """
    _period(window); _period(lookback)
    h,l=_clean(high,positive=True),_clean(low,positive=True)
    if not h.index.equals(l.index):
        raise ValueError("swing indices differ")
    valid=h>=l
    h,l=h.where(valid).iloc[-lookback:],l.where(valid).iloc[-lookback:]
    highs,lows=[],[]
    last_high=last_low=None
    for i in range(window,len(h)-window):
        hh,ll=h.iloc[i-window:i+window+1],l.iloc[i-window:i+window+1]
        if not (hh.notna().all() and ll.notna().all()):
            last_high=last_low=None
            continue
        if h.iloc[i]==hh.max():
            value=float(h.iloc[i])
            if last_high!=value: highs.append(value)
            last_high=value
        else: last_high=None
        if l.iloc[i]==ll.min():
            value=float(l.iloc[i])
            if last_low!=value: lows.append(value)
            last_low=value
        else: last_low=None
    return highs,lows


def cluster_levels(levels,*,tol=0.012):
    tol=_number(tol)
    if not math.isfinite(tol) or tol<0:
        raise ValueError("invalid clustering tolerance")
    groups=[]
    for value in sorted(v for x in levels if math.isfinite(v:=_number(x,positive=True))):
        if groups and abs(value/(sum(groups[-1])/len(groups[-1]))-1)<=tol:
            groups[-1].append(value)
        else: groups.append([value])
    return [sum(g)/len(g) for g in groups]
