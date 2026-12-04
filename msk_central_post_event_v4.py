"""Shadow-only post-event technical analysis, never adjusted history.

For a reviewed structural demerger, independently re-read the two original
exchange circulars. Treat the post-event series as a separate price basis.
Pre-event bars are never scaled or counted as post-event observations.
"""
from datetime import date, datetime, timezone
import hashlib
import io
import math
import re

REVIEWED = {
    ("VEDL","INE205A01025"): {
        "effective":date(2026,4,30),"published":date(2026,4,22),
        "sources":(
            ("https://nsearchives.nseindia.com/content/circulars/CMTR73856.pdf",
             ("NSE/CMTR/73856","Vedanta Limited (VEDL)","Special Pre-Open Session",
              "Thursday, April 30, 2026")),
            ("https://nsearchives.nseindia.com/content/circulars/FAOP73857.pdf",
             ("NSE/FAOP/73857","Vedanta Limited (VEDL)","Scheme of Arrangement (Demerger)",
              "Thursday 30-April-2026")),
        ),
    },
}

def normalized(text):
    return re.sub(r"\s+"," ",text.replace("\u00a0"," ").replace("–","-")).strip().casefold()

def extract_page(raw):
    from pypdf import PdfReader
    reader=PdfReader(io.BytesIO(raw),strict=False)
    if not 1<=len(reader.pages)<=10:
        raise ValueError("unexpected circular length")
    return reader.pages[0].extract_text() or ""

def reviewed_event(symbol, isin, session, *, fetch=None, extract=None):
    row=REVIEWED.get((symbol,isin))
    if row is None or type(session) is not date or session<row["effective"]:
        return None
    if fetch is None:
        from scripts.msk_central_500_evidence import fetch
    extract=extract or extract_page
    receipts=[]
    for url,required in row["sources"]:
        try:
            raw=fetch(url,2_000_000)
            if not isinstance(raw,bytes) or not raw.startswith(b"%PDF-") or len(raw)>2_000_000:
                return None
            text=normalized(extract(raw))
            if not all(normalized(s) in text for s in required):
                return None
            receipts.append({"url":url,"sha256":hashlib.sha256(raw).hexdigest(),"page":1,
                             "retrieved_at":datetime.now(timezone.utc).isoformat()})
        except Exception:
            return None
    return {"status":"reviewed_demerger_circulars_matched","symbol":symbol,"isin":isin,
            "effective":row["effective"].isoformat(),"receipts":receipts,
            "adjustment_verified":False}

def post_event_slice(frame, *, effective, session, matches_latest, matches_event):
    """Require exact event and final exchange anchors; retain original rows."""
    try:
        dates=[i.date() for i in frame.index]
        if dates!=sorted(set(dates)) or not dates or dates[-1]!=session:
            return None
        if effective not in dates or dates[0]>=effective:
            return None
        start=dates.index(effective)
        if not matches_event(frame.iloc[start]) or not matches_latest(frame.iloc[-1]):
            return None
        # Do not treat an unrelated discontinuity as the reviewed demerger.
        closes=[float(x) for x in frame.Close]
        if not all(math.isfinite(x) and x>0 for x in closes):
            return None
        gaps=[i for i in range(1,len(closes)) if abs(closes[i]/closes[i-1]-1)>=.40]
        if gaps!=[start]:
            return None
        tail=frame.iloc[start:].copy()
        return tail if len(tail)>=15 else None
    except Exception:
        return None
