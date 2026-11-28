"""Independent scalar cross-check of the existing V4 indicator convention.

Legacy EMA/MACD and ATR/ADX use first-observation seeding; RSI uses
Wilder SMA seeding. No external data or production wiring.
"""
import math
from statistics import fmean

MIN_BARS = {"rsi14":15,"ema20":20,"macd":26,"macd_signal":34,
            "sma50":50,"sma200":200,"atr14":14,"adx14":27}

def _smooth(values, alpha):
    out=[values[0]]
    for v in values[1:]:
        out.append((1-alpha)*out[-1]+alpha*v)
    return out

def reference(high, low, close):
    h,l,c = [list(map(float,x)) for x in (high,low,close)]
    if not len(h)==len(l)==len(c) or not c or len(c)>2000:
        raise ValueError("invalid history length")
    if any(not math.isfinite(x) or x<=0 for x in h+l+c) or any(not a<=b<=d for a,b,d in zip(l,c,h)):
        raise ValueError("invalid OHLC")
    n=len(c)
    out={}
    if n>=15:
        delta=[b-a for a,b in zip(c,c[1:])]
        gains=[max(x,0) for x in delta]
        losses=[max(-x,0) for x in delta]
        gain=_smooth([fmean(gains[:14]),*gains[14:]],1/14)[-1]
        loss=_smooth([fmean(losses[:14]),*losses[14:]],1/14)[-1]
        out["rsi14"]=50 if gain==loss==0 else 100 if loss==0 else 100-100/(1+gain/loss)
    if n>=20:
        out["ema20"]=_smooth(c,2/21)[-1]
    if n>=26:
        line=[x-y for x,y in zip(_smooth(c,2/13),_smooth(c,2/27))]
        out["macd"]=line[-1]
        if n>=34:
            out["macd_signal"]=_smooth(line,2/10)[-1]
    for name,period in (("sma50",50),("sma200",200)):
        if n>=period:
            out[name]=fmean(c[-period:])
    if n>=14:
        tr=[h[0]-l[0]]
        plus=[0.0]; minus=[0.0]
        for i in range(1,n):
            tr.append(max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1])))
            up=h[i]-h[i-1]; down=l[i-1]-l[i]
            plus.append(up if up>down and up>0 else 0.0)
            minus.append(down if down>up and down>0 else 0.0)
        atr=_smooth(tr,1/14)
        out["atr14"]=atr[-1]
        p,m=_smooth(plus,1/14),_smooth(minus,1/14)
        dx=[]
        for i in range(13,n):
            if atr[i]<=0:
                continue
            a,b=100*p[i]/atr[i],100*m[i]/atr[i]
            dx.append(0.0 if a+b==0 else 100*abs(a-b)/(a+b))
        if len(dx)>=14:
            out["adx14"]=_smooth(dx,1/14)[-1]
    return out

def assess(high,low,close,primary):
    """Per-field status. Never emit or substitute a disputed value."""
    h,l,c=map(list,(high,low,close))
    expected=reference(h,l,c)
    status={}
    for name,minimum in MIN_BARS.items():
        if len(c)<minimum:
            status[name]="insufficient_bars"
        elif name not in expected:
            status[name]="reference_unavailable"
        else:
            try:
                value=primary[name]
                if isinstance(value,bool):
                    raise ValueError("boolean")
                actual=float(value)
                if not math.isfinite(actual):
                    raise ValueError("nonfinite")
                if name in ("rsi14","adx14") and not 0<=actual<=100:
                    raise ValueError("out of bounds")
                if name=="atr14" and actual<0:
                    raise ValueError("negative ATR")
                if name in ("sma50","sma200","ema20") and actual<=0:
                    raise ValueError("nonpositive average")
                status[name]=("reference_match" if math.isclose(actual,expected[name],rel_tol=1e-9,abs_tol=1e-7)
                              else "reference_mismatch")
            except (KeyError,ValueError,TypeError,OverflowError):
                status[name]="primary_unavailable"
    return status
