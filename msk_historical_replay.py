"""Bounded walk-forward replay for MSK research, separate from actual paper fills.

No database writes, no network, no execution, no publication authority.
Caller must independently check identity, corporate actions, completed bars,
and the expected trading calendar. Do not label simulations as paper fills.
"""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from statistics import mean
import re

MAX_BARS=5000
MAX_HOLD=250

def number(value, *, positive=True):
    if isinstance(value,bool) or value is None:
        raise ValueError("invalid numeric evidence")
    try:
        result=Decimal(str(value))
    except (InvalidOperation,ValueError,TypeError):
        raise ValueError("invalid numeric evidence") from None
    if (not result.is_finite() or abs(result)>Decimal("1e9")
            or (positive and result<=0) or result.as_tuple().exponent < -12):
        raise ValueError("invalid numeric evidence")
    return result

def time(value):
    if not isinstance(value,datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("aware candle timestamp required")
    return value

@dataclass(frozen=True)
class Bar:
    at: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal

    @classmethod
    def parse(cls,row):
        if not isinstance(row,dict):
            raise ValueError("invalid bar")
        at=time(row["at"])
        o,h,l,c=(number(row[k]) for k in ("open","high","low","close"))
        if not l<=min(o,c)<=max(o,c)<=h:
            raise ValueError("invalid OHLC")
        return cls(at,o,h,l,c)

@dataclass(frozen=True)
class Plan:
    direction: str
    entry: Decimal
    stop: Decimal
    target1: Decimal
    target2: Decimal

    @classmethod
    def parse(cls,raw,*,min_rr=Decimal("1.5")):
        if not isinstance(raw,dict) or set(raw)!={"direction","entry","stop","target1","target2"}:
            raise ValueError("invalid trade plan")
        direction=raw["direction"]
        e,s,t1,t2=(number(raw[k]) for k in ("entry","stop","target1","target2"))
        if not ((direction=="LONG" and s<e<t1<t2) or (direction=="SHORT" and s>e>t1>t2)):
            raise ValueError("invalid direction or level ordering")
        if abs(t1-e)/abs(e-s)<min_rr:
            raise ValueError("insufficient reward/risk")
        return cls(direction,e,s,t1,t2)

    def fill_allowed(self,fill,min_rr):
        if self.direction=="LONG":
            valid=self.stop<fill<self.target1
        else:
            valid=self.stop>fill>self.target1
        return valid and abs(self.target1-fill)/abs(fill-self.stop)>=min_rr

def exit_bar(bar,plan,target):
    """Conservative OHLC model: adverse opening gap, then stop before target."""
    if plan.direction=="LONG":
        if bar.open<=plan.stop: return bar.open,"STOP_GAP"
        if bar.open>=target: return target,"TARGET"
        if bar.low<=plan.stop: return plan.stop,"STOP"
        if bar.high>=target: return target,"TARGET"
    else:
        if bar.open>=plan.stop: return bar.open,"STOP_GAP"
        if bar.open<=target: return target,"TARGET"
        if bar.high>=plan.stop: return plan.stop,"STOP"
        if bar.low<=target: return target,"TARGET"
    return None

def replay(*,symbol,rows,expected_sessions,as_of,signal,verify_history,
           cost_bps,hold_bars=10,target_policy="TARGET1",min_rr="1.5",warmup=20):
    """One symbol, one active position, signal callback sees only past bars.

    Entry is a next-open simulation, not an observed executable fill.
    Target policy is fixed before replay; no target switching after outcomes.
    Expected sessions must independently cover the complete tested interval.
    Output is always internal simulated research, even with approved inputs.
    """
    if not isinstance(symbol,str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9&.-]{0,29}",symbol):
        raise ValueError("invalid symbol")
    if not callable(signal) or not callable(verify_history):
        raise ValueError("explicit strategy and evidence verifier required")
    if not isinstance(rows,(list,tuple)) or not 2<=len(rows)<=MAX_BARS:
        raise ValueError("invalid history length")
    if type(hold_bars) is not int or not 1<=hold_bars<=MAX_HOLD or type(warmup) is not int or not 1<=warmup<len(rows):
        raise ValueError("invalid replay horizon")
    if target_policy not in ("TARGET1","TARGET2"):
        raise ValueError("invalid target policy")
    cost=number(cost_bps,positive=False)
    rr=number(min_rr)
    if not 0<=cost<=10000 or rr<1:
        raise ValueError("invalid cost/risk policy")
    cutoff=time(as_of)
    bars=tuple(Bar.parse(row) for row in rows)
    dates=tuple(b.at for b in bars)
    if (any(a>=b for a,b in zip(dates,dates[1:])) or dates[-1]>cutoff
            or dates!=tuple(expected_sessions)):
        raise ValueError("missing, duplicate, future or unexpected candle")
    if verify_history(symbol,bars,cutoff) is not True:
        raise ValueError("independent history verification failed")
    trades=[]; rejected=0; no_setup=0; unfinished=0; idx=warmup-1
    while idx<len(bars)-1:
        # Immutable prefix excludes the next bar and all future outcomes.
        raw=signal(bars[:idx+1])
        if raw is None:
            no_setup+=1;idx+=1;continue
        try:
            plan=Plan.parse(raw,min_rr=rr)
            entry=bars[idx+1].open
            if not plan.fill_allowed(entry,rr):
                raise ValueError("fill violates reward/risk")
        except (ValueError,TypeError,KeyError,InvalidOperation):
            rejected+=1;idx+=1;continue
        target=plan.target1 if target_policy=="TARGET1" else plan.target2
        end=min(idx+hold_bars,len(bars)-1)
        closed=None
        for j in range(idx+1,end+1):
            hit=exit_bar(bars[j],plan,target)
            if hit is not None:
                closed=(j,*hit);break
        if closed is None and end==idx+hold_bars:
            closed=(end,bars[end].close,"TIME")
        if closed is None:
            unfinished+=1;break
        j,exit_price,outcome=closed
        net=(exit_price-entry if plan.direction=="LONG" else entry-exit_price)-entry*cost/10000
        trades.append({"signal_at":bars[idx].at.isoformat(),"entry_at":bars[idx+1].at.isoformat(),
            "exit_at":bars[j].at.isoformat(),"direction":plan.direction,"entry":str(entry),
            "stop":str(plan.stop),"target":str(target),"exit":str(exit_price),"outcome":outcome,
            "net_per_share":str(net),"net_return_pct":str(net/entry*100)})
        idx=j # signal at close after exit; never overlap positions
    values=[Decimal(t["net_return_pct"]) for t in trades]
    wins=sum(v>0 for v in values);losses=sum(v<0 for v in values)
    return {"symbol":symbol,"mode":"HISTORICAL_SIMULATION_ONLY","publication_status":"WITHHELD",
        "trade_authority":False,"target_policy":target_policy,"cost_bps":str(cost),
        "min_rr":str(rr),"bars":len(bars),"closed":len(trades),"wins":wins,"losses":losses,
        "breakeven":len(trades)-wins-losses,"rejected":rejected,"no_setup":no_setup,
        "unfinished":unfinished,"win_rate_pct":str(Decimal(wins)*100/len(trades)) if trades else None,
        "mean_net_return_pct":str(mean(values)) if values else None,"trades":trades}
