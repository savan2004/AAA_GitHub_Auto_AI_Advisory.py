"""Connect existing swing rules to the internal historical simulation engine.

This is opt-in research, not a replacement of the live scanner. The caller
provides dated independently checked security and benchmark evidence.
No network, journal writes, Telegram sends, or live trade authority.
"""
from datetime import datetime
from decimal import Decimal
from msk_historical_replay import replay,number,time

def run_swing_replay(*,symbol,rows,benchmark,expected_sessions,as_of,
                     verify_history,verify_benchmark,cost_bps,side,mode,
                     prepare=None,evaluate=None):
    if side not in ("LONG","SHORT") or mode not in ("conservative","aggressive"):
        raise ValueError("invalid swing policy")
    if not callable(verify_history) or not callable(verify_benchmark):
        raise ValueError("explicit independent verification required")
    sessions=tuple(expected_sessions)
    if not 201<=len(sessions)<=750 or len(rows)!=len(sessions):
        raise ValueError("bounded full swing warm-up required")
    cutoff=time(as_of)
    if tuple(time(r["at"]) for r in rows)!=sessions:
        raise ValueError("stock chronology mismatch")
    if not isinstance(benchmark,(tuple,list)) or tuple(time(r["at"]) for r in benchmark)!=sessions:
        raise ValueError("benchmark sessions do not match")
    if verify_benchmark(tuple(benchmark),cutoff) is not True:
        raise ValueError("benchmark verification failed")
    volumes=tuple(number(r["volume"],positive=False) for r in rows)
    if any(v<0 for v in volumes):
        raise ValueError("invalid volume")
    benchmark_values=tuple(number(r["close"]) for r in benchmark)
    # Imports are lazy: offline contracts need no bot credentials or transport.
    if prepare is None or evaluate is None:
        import pandas as pd
        from swing_trades import _prep,_signal
        def prepare(bars,vol,bench):
            dates=pd.DatetimeIndex([b.at for b in bars]).tz_convert("Asia/Kolkata").tz_localize(None).normalize()
            frame=pd.DataFrame({"Open":[float(b.open) for b in bars],"High":[float(b.high) for b in bars],
                "Low":[float(b.low) for b in bars],"Close":[float(b.close) for b in bars],
                "Volume":[float(v) for v in vol]},index=dates)
            market=pd.Series([float(v) for v in bench],index=dates)
            arrays,_=_prep(frame,market)
            if arrays is None or len(arrays["idx"])!=len(bars) or not arrays["idx"].equals(dates):
                return None
            return arrays
        evaluate=_signal
    threshold={"conservative":{"LONG":7,"SHORT":8},"aggressive":{"LONG":6,"SHORT":7}}[mode][side]
    def signal(prefix):
        n=len(prefix)
        prepared=prepare(prefix,volumes[:n],benchmark_values[:n])
        if prepared is None:
            return None
        result,_=evaluate(prepared,n-1,side)
        if result is None or result.get("score",0)<threshold:
            return None
        levels=result.get("lv",{})
        if levels.get("t2") is None:
            # Never fabricate the optional second structural target.
            return None
        try:
            # Decimal strings preserve exact two-decimal scanner levels.
            return {"direction":side,"entry":str(round(float(result["ltp"]),2)),
                    "stop":str(round(float(levels["sl"]),2)),
                    "target1":str(round(float(levels["t1"]),2)),
                    "target2":str(round(float(levels["t2"]),2))}
        except (ValueError,KeyError,TypeError,OverflowError):
            return None
    # Bind the original volume-bearing rows into the evidence check rather
    # than trusting a verifier that only received stripped OHLC bars.
    def verify(sym,bars,asof):
        return verify_history(sym,tuple(rows),asof) is True
    result=replay(symbol=symbol,rows=rows,expected_sessions=sessions,as_of=cutoff,
        signal=signal,verify_history=verify,cost_bps=cost_bps,warmup=200,
        hold_bars=10,min_rr="1.5",target_policy="TARGET1")
    result.update(strategy="swing_"+mode,direction=side,
        policy="STRICter_RESEARCH_VARIANT",scanner_threshold=threshold,
        complete_strategy_equivalence=False)
    return result
