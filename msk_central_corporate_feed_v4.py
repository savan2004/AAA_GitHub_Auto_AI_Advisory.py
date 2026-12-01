"""Bounded official NSE corporate-action discovery for shadow QA only.

The exchange feed's free-text descriptions are source leads, not independently
verified adjustment factors. No history is restated or promoted by this module.
"""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import re
from urllib.parse import urlencode

ENDPOINT = "https://www.nseindia.com/api/corporates-corporateActions"
MAX_BYTES = 1_000_000
MAX_ROWS = 1000
MAX_EVENTS = 20

def event_kind(subject):
    s = subject.casefold()
    found = set()
    if re.search(r"\b(?:de[ -]?merger|spin[ -]?off)\b",s):
        found.add("demerger")
    elif re.search(r"\b(?:merger|amalgamation)\b",s):
        found.add("merger")
    elif "scheme of arrangement" in s:
        found.add("scheme_unclassified")
    if re.search(r"\b(?:split|sub[ -]?division|consolidation of shares)\b",s):
        found.add("split")
    if re.search(r"\bbonus\b",s):
        found.add("bonus")
    if re.search(r"\b(?:change of name|name change|change in name)\b",s):
        found.add("name_change")
    if re.search(r"\b(?:symbol change|change of symbol|change in symbol)\b",s):
        found.add("symbol_change")
    return next(iter(found)) if len(found)==1 else "ambiguous" if found else None

def parse_rows(raw, symbol, isin, start, end):
    if not isinstance(raw,bytes) or not 0<len(raw)<=MAX_BYTES:
        raise ValueError("response size")
    rows=json.loads(raw)
    if not isinstance(rows,list) or len(rows)>MAX_ROWS:
        raise ValueError("response schema")
    events=[]
    for row in rows:
        if not isinstance(row,dict):
            raise ValueError("invalid action row")
        if row.get("symbol")!=symbol or row.get("series")!="EQ":
            continue
        subject=row.get("subject")
        if not isinstance(subject,str) or len(subject)>500:
            raise ValueError("invalid description")
        kind=event_kind(subject)
        if kind is None:
            continue
        ex=datetime.strptime(row["exDate"],"%d-%b-%Y").date()
        if not start<=ex<=end:
            continue
        event={"kind":kind,"ex_date":ex.isoformat(),"symbol":symbol,
               "isin_match":row.get("isin")==isin,"subject":subject}
        if event not in events:
            events.append(event)
        if len(events)>MAX_EVENTS:
            raise ValueError("action count")
    return sorted(events,key=lambda x:(x["ex_date"],x["kind"],x["subject"]))

def collect(symbol, isin, session, *, fetch=None):
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9&._-]{0,29}",symbol) or not re.fullmatch(r"IN[A-Z0-9]{9}[0-9]",isin):
        raise ValueError("invalid security identity")
    if type(session) is not date:
        raise ValueError("invalid session")
    start=session-timedelta(days=370)
    url=ENDPOINT+"?"+urlencode({"index":"equities","symbol":symbol,
                        "from_date":start.strftime("%d-%m-%Y"),
                        "to_date":session.strftime("%d-%m-%Y")})
    if fetch is None:
        from scripts.msk_central_500_evidence import fetch
    try:
        raw=fetch(url,MAX_BYTES)
        events=parse_rows(raw,symbol,isin,start,session)
        return {"status":"official_source_leads" if events else "no_matching_action_lead",
                "source_url":url,"sha256":hashlib.sha256(raw).hexdigest(),
                "retrieved_at":datetime.now(timezone.utc).isoformat(),
                "events":events,"adjustment_verified":False}
    except Exception as exc:
        return {"status":"source_unavailable","error":type(exc).__name__,
                "events":[],"adjustment_verified":False}
