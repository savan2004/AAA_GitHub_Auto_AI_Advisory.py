"""Read-only real completed-session Market Health acceptance.

Independently recompute official daily cohort and technical metrics from
actual captured public source data. No Telegram, database or flags touched.
"""
import csv
import io
import logging
import math
import os
import time
import zipfile
from collections import Counter
from decimal import Decimal
from hashlib import sha256
from unittest.mock import patch
import pandas as pd
from market_breadth import _collect_breadth, _valid_daily_snapshot, OFFICIAL_DAILY
from msk_breadth_daily_evidence import official_breadth_changes
from scripts.msk_central_500_evidence import fetch, ROSTERS, ARCHIVES
from msk_market_health import format_market_health


def main():
    if os.getenv("MSK_RESEARCH_ONLY")!="1" or os.getenv("MSK_V4_ARCHIVE_MODE","off")!="off":
        raise RuntimeError("read-only public acceptance only")
    captured={}
    def capture(url,limit):
        raw=fetch(url,limit)
        captured[url]=raw
        return raw
    def official(symbols,session):
        return official_breadth_changes(symbols,session,get=capture)
    def verify(hist,symbols,benchmark,sectors,now,changes,report):
        if changes is None or report["daily_price_basis"]!=OFFICIAL_DAILY:
            raise AssertionError("Official daily cohort missing")
        session=report["session"]
        roster=None
        for url in ROSTERS:
            if url not in captured: continue
            raw=captured[url]
            rows=list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
            candidate={}
            for r in rows:
                sym=r.get("Symbol","").strip().upper()
                isin=(r.get("ISIN Code") or r.get("ISIN") or "").strip().upper()
                series=(r.get("Series") or "EQ").strip().upper()
                if (sym,isin,r.get("Company Name","").strip(),series)==(
                        "DUMMYHEG","DUM545A01024","Dummy HEG Ltd.","EQ"):
                    continue
                if not sym or sym in candidate:
                    raise AssertionError("Invalid independent roster identity")
                candidate[sym]=(isin,series)
            if set(candidate)==set(symbols):
                roster=candidate
                break
        if roster is None:
            raise AssertionError("Independent roster mismatch")
        best={}
        digest=None
        for template in ARCHIVES:
            url=template.format(day=session.replace("-",""))
            if url not in captured: continue
            raw=captured[url]
            accepted={}
            seen=set()
            invalid=set()
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                name=next(n for n in z.namelist() if n.lower().endswith(".csv"))
                for source in csv.DictReader(io.StringIO(z.read(name).decode("utf-8-sig"))):
                    r={k.strip().upper():v.strip() for k,v in source.items()}
                    s=r["TCKRSYMB"]
                    if s not in roster or r["SCTYSRS"]!=roster[s][1]: continue
                    if s in seen:
                        invalid.add(s)
                        continue
                    seen.add(s)
                    try:
                        o,h,l,c,v,prior=(Decimal(r[k]) for k in ("OPNPRIC","HGHPRIC","LWPRIC","CLSPRIC","TTLTRADGVOL","PRVSCLSGPRIC"))
                        if (r["TRADDT"]==session and r["ISIN"]==roster[s][0]
                                and all(x.is_finite() for x in (o,h,l,c,v,prior))
                                and min(o,h,l,c,prior)>0 and v>0 and v==v.to_integral_value()
                                and h>=max(o,l,c) and l<=min(o,h,c)):
                            accepted[s]=(c/prior-1)*100
                    except (ValueError,ArithmeticError,KeyError):
                        pass
            for s in invalid: accepted.pop(s,None)
            if len(accepted)>len(best):
                best=accepted
                digest=sha256(raw).hexdigest()
        if set(best)!=set(changes) or any(abs(float(best[s])-changes[s])>1e-9 for s in best):
            raise AssertionError("Independent official member/return mismatch")
        up=sum(v>Decimal(".005") for v in best.values())
        down=sum(v<Decimal("-.005") for v in best.values())
        if (up,down,len(best)-up-down)!=(report["advances"],report["declines"],report["unchanged"]):
            raise AssertionError("Independent A/D mismatch")
        if report["missing_symbols"]!=sorted(set(symbols)-set(best)):
            raise AssertionError("Missing member list mismatch")
        if report["valid"]!=len(best) or report["coverage"]!=round(100*len(best)/len(symbols),1):
            raise AssertionError("Coverage mismatch")
        # Check the same aligned adjusted-provider sample with independent
        # arithmetic. Does not certify the historical source independently.
        from market_breadth import completed_prices
        idx=completed_prices(benchmark,now).index
        tech_day=pd.Timestamp(report["technical_session"])
        tech_idx=idx[idx<=tech_day]
        counts=Counter()
        above=Counter()
        highs=lows=0
        for s in best:
            f=completed_prices(hist.get(s),now)
            if "Close" not in f: continue
            c=pd.to_numeric(f.Close.reindex(tech_idx),errors="coerce")
            vals=c.tolist()
            if len(vals)<2 or not all(math.isfinite(x) and x>0 for x in vals[-2:]): continue
            for n in (20,50,200,252):
                w=vals[-n:]
                if len(w)!=n or not all(math.isfinite(x) and x>0 for x in w): continue
                counts[n]+=1
                if n==252:
                    highs+=w[-1]>=max(w)
                    lows+=w[-1]<=min(w)
                else:
                    above[n]+=w[-1]>math.fsum(w)/n
        for n in (20,50,200):
            expect={"count":counts[n],"pct":round(100*above[n]/counts[n],1) if counts[n] else None}
            if report["ma"+str(n)]!=expect:
                raise AssertionError("Independent SMA mismatch "+str(n))
        if (report["high_low_count"],report["highs"],report["lows"])!=(counts[252],highs,lows):
            raise AssertionError("Independent high/low mismatch")
        if not _valid_daily_snapshot(report,session):
            raise AssertionError("Snapshot validation failed")
        msg=format_market_health(report,{"session":session},now=now)
        if not msg or len(msg)>3800 or "Market Health unavailable" in msg:
            raise AssertionError("Market Health formatting failed")
        print("MSK_HEALTH_REAL_ACCEPTANCE session=%s official=%d/%d missing=%s sha256=%s advances=%d declines=%d unchanged=%d ma20=%d ma50=%d ma200=%d technical_session=%s calculations=matched telegram_chars=%d production=false" %
              (session,len(best),len(symbols),",".join(report["missing_symbols"]) or "none",digest,up,down,len(best)-up-down,counts[20],counts[50],counts[200],report["technical_session"],len(msg)),flush=True)
    started=time.monotonic()
    logging.basicConfig(level=logging.INFO)
    with patch("msk_breadth_daily_evidence.official_breadth_changes",side_effect=official):
        report=_collect_breadth(audit=verify)
    print("MSK_HEALTH_RUNTIME seconds=%.2f coverage=%.1f"%(time.monotonic()-started,report["coverage"]),flush=True)

if __name__=="__main__":
    main()
