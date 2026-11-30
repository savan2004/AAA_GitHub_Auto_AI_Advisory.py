"""Public-only exact-series recovery pilot, independent daily match stays separate."""
from datetime import date
from hashlib import sha256
from scripts.msk_central_750_pilot import ROSTERS,parse_total
from scripts.msk_central_500_evidence import ARCHIVES,fetch
from msk_central_daily_document_v4 import OfficialDailyDocument
from msk_central_consumer_v4 import daily_keys
from msk_central_evidence_v4 import official_url
from portfolio_doctor_bhavcopy import official_daily_bar_matches
from msk_chart_release import validated_daily_history

def recover_non_eq(session,observed_on,symbols,*,get=fetch,history=None):
    if not 1<=len(symbols)<=10 or len(set(symbols))!=len(symbols):
        raise ValueError("bounded unique public symbols required")
    if history is None:
        from market_data import bulk_history
        history=lambda syms:bulk_history(syms,period="1y",adjusted=False,chunk_size=10,retries=0,max_fallbacks=0,download_timeout=10)
    identities,series={},{}
    roster_digest=None
    for url in ROSTERS:
        try:
            raw_roster=get(url,2_000_000)
            members,kinds,_=parse_total(raw_roster)
            if all(s in members and kinds[s]!="EQ" for s in symbols):
                identities={s:members[s] for s in symbols}
                series={s:kinds[s] for s in symbols}
                roster_digest=sha256(raw_roster).hexdigest()
                break
        except Exception:
            continue
    if not identities:
        return {"status":"withheld_roster","stocks":{},"production_ready":False}
    doc=None
    for template in ARCHIVES:
        url=template.format(day=session.strftime("%Y%m%d"))
        if not official_url(url):
            continue
        try:
            doc=OfficialDailyDocument(get(url,4_000_000),url,session=session,
                     observed_on=observed_on,identities=identities,series=series,total_shadow=True)
            break
        except Exception:
            continue
    if doc is None:
        return {"status":"withheld_archive","stocks":{},"production_ready":False}
    try:
        histories=history(symbols)
    except Exception:
        histories={}
    rows={}
    for symbol in symbols:
        keys=daily_keys(symbol,identities[symbol],session)
        results=[doc.resolve(k) for k in keys]
        row={"isin":identities[symbol],"series":series[symbol],
             "official_daily_receipt":False,"independent_latest_match":False,
             "full_history_verified":False,"publication_allowed":False,
             "history_shape_valid":False,"history_bars":0}
        if all(r.status=="verified" for r in results):
            row["official_daily_receipt"]=True
            row["document_sha256"]=results[0].receipts[0].document_sha256
            row["source_url"]=results[0].receipts[0].source_url
            values=dict(zip(("Open","High","Low","Close","Volume"),(r.value for r in results)))
            frame=validated_daily_history(histories.get(symbol),str(session))
            if frame is not None:
                row["history_shape_valid"]=True
                row["history_bars"]=len(frame)
                row["independent_latest_match"]=official_daily_bar_matches(frame.iloc[-1],values)
        rows[symbol]=row
    return {"status":"observed_only","stocks":rows,"production_ready":False,
            "session":session.isoformat(),"roster_sha256":roster_digest}

if __name__=="__main__":
    import json
    from datetime import datetime,timezone
    session=date(2026,11,27)
    out=recover_non_eq(session,datetime.now(timezone.utc).date(),
        ["BAGMANE","BIRET","EMBASSY","HEGRAPHITE","HFCL","OMNI","SIGMAADV","STLTECH"])
    print("MSK_NON_EQ_RECOVERY "+json.dumps(out,sort_keys=True),flush=True)
    if len(out["stocks"])!=8 or not all(r["official_daily_receipt"] for r in out["stocks"].values()):
        raise SystemExit(1)
