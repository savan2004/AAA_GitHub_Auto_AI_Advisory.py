"""Shared, bounded NSE final cash-archive evidence for MSK daily research.
No private data, synthetic prices, intraday guesses, or new persistence.
"""
import csv
import io
import math
import zipfile
from datetime import date
from decimal import Decimal, InvalidOperation

from scripts.msk_central_500_evidence import ARCHIVES, ROSTERS, fetch, _roster_details, archive_rows, SYMBOL, ISIN


def rows_from_archive(raw, session):
    """Only exact-session, unambiguous EQ rows with actual exchange identity."""
    if type(session) is not date or not isinstance(raw, bytes) or not 0 < len(raw) <= 4_000_000:
        raise ValueError("invalid archive")
    rows, duplicates, count = {}, set(), 0
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        members = [m for m in z.infolist() if not m.is_dir() and m.filename.lower().endswith(".csv")]
        if len(members) != 1 or not 0 < members[0].file_size <= 20_000_000:
            raise ValueError("invalid archive member")
        with z.open(members[0]) as stream, io.TextIOWrapper(stream, encoding="utf-8-sig") as text:
            reader = csv.DictReader(text)
            required = {"TRADDT","SCTYSRS","TCKRSYMB","ISIN","OPNPRIC","HGHPRIC","LWPRIC","CLSPRIC","PRVSCLSGPRIC","TTLTRADGVOL"}
            headers = {h.strip().upper() for h in reader.fieldnames or []}
            if len(headers) != len(reader.fieldnames or []) or not required <= headers:
                raise ValueError("incomplete archive header")
            for original in reader:
                if None in original or any(v is None for v in original.values()):
                    raise ValueError("invalid archive row")
                row = {k.strip().upper(): v.strip() for k,v in original.items()}
                if row["SCTYSRS"] != "EQ":
                    continue
                count += 1
                if row["TRADDT"] != session.isoformat():
                    raise ValueError("wrong archive session")
                sym, isin = row["TCKRSYMB"], row["ISIN"]
                if not SYMBOL.fullmatch(sym) or not ISIN.fullmatch(isin):
                    continue
                if sym in rows or sym in duplicates:
                    duplicates.add(sym)
                    rows.pop(sym,None)
                    continue
                try:
                    o,h,l,c,p,v = (Decimal(row[k]) for k in ("OPNPRIC","HGHPRIC","LWPRIC","CLSPRIC","PRVSCLSGPRIC","TTLTRADGVOL"))
                    if not all(x.is_finite() for x in (o,h,l,c,p,v)) or min(o,h,l,c,p)<=0 or not l<=min(o,c)<=max(o,c)<=h or v<0 or v!=v.to_integral_value():
                        continue
                    turnover = Decimal(row.get("TTLTRFVAL") or "0")
                    if not turnover.is_finite() or turnover<0:
                        continue
                    rows[sym] = (isin,c,p,turnover,v)
                except (InvalidOperation,ValueError,TypeError):
                    continue
    if count<400:
        raise ValueError("implausibly small official exchange file")
    return rows


def load_final_rows(session, *, get=fetch):
    # Injected fixture transports remain independent of environment flags.
    if get is fetch:
        from msk_central_archive_transport_v4 import mode, scheduled_archive
        if mode()!="off":
            source=scheduled_archive(session)
            return (rows_from_archive(source.raw,session),source.url) if source else ({},None)
    for endpoint in ARCHIVES:
        url = endpoint.format(day=session.strftime("%Y%m%d"))
        try:
            rows = rows_from_archive(get(url,4_000_000),session)
            if rows:
                return rows,url
        except Exception:
            continue
    return {},None


def liquidity_universe(session, *, target=1000, get=fetch):
    rows,url = load_final_rows(session,get=get)
    ranked = sorted(((s,r) for s,r in rows.items() if r[3]>0 and r[4]>0),
                    key=lambda item:(-item[1][3],item[0]))
    # Do not silently substitute a smaller index basket for the legacy Top-1000.
    if len(ranked)<target:
        return {}
    selected=ranked[:target]
    if len({row[1][0] for row in selected})!=target:
        return {}
    return {"symbols":[s for s,_ in selected],"delivery":{},
            "source":f"NSE final UDiFF archive {session.isoformat()} (top {target} by official turnover)",
            "archive_url":url}


def official_daily_changes(symbols, session, *, get=fetch):
    """Exchange close / exchange previous close, separate from adjusted MA history."""
    wanted=set(symbols)
    roster={}
    for url in ROSTERS:
        try:
            identities,series,_=_roster_details(get(url,2_000_000))
            if len(wanted & set(identities))>=.95*len(wanted):
                roster={s:i for s,i in identities.items() if s in wanted and series[s]=="EQ"}
                break
        except Exception:
            continue
    if not roster:
        return {}
    rows,_=load_final_rows(session,get=get)
    return {s:float((r[1]/r[2]-1)*100) for s,r in rows.items()
            if s in roster and r[0]==roster[s] and r[4]>0}
