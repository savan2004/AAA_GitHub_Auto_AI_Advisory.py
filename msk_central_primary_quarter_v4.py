"""Dated, reviewed primary filing recovery, separate from secondary freshness.

Initial adapter covers the original ENRIN September 2026 filing. It verifies
both published PDF copies against the reviewed table; it is NOT a general
PDF parser or a claim of full financial history / independent auditor review.
"""
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import io
import re

# Both original published copies were visually cross-checked on 28 Nov 2026.
# Page 5 contains quarter and annual columns; use only the first column.
REVIEWED = {
    ("ENRIN","INE1NPP01017"): {
        "period_end":date(2026,9,30), "published":date(2026,11,25),
        "scope":"standalone", "assurance":"unaudited quarter; annual balancing figures",
        "sources":(
            "https://nsearchives.nseindia.com/corporate/ENRIN3_25112026203057_BoardMeetingOutcome25112026signed.pdf",
            "https://www.siemens-energy-india.com/pdf/Board_Meeting_Outcome_25.11.2026.pdf",
        ),
        "issuer":"Siemens Energy India Limited",
        "rows":(
            ("Revenue from operations",("34526","24856","26457","102432","78267")),
            ("Profit for the period / year (7-8)",("6525","4409","3596","17809","11001")),
            ("Basic and diluted EPS",("18.33","12.38","10.10","50.01","30.89")),
        ),
    },
}

def _normalize(text):
    return " ".join(text.replace("\u00a0"," ").replace("–","-").replace("−","-").replace(",","").split()).casefold()

def extract_reviewed_table(text, record):
    """Require the reviewed full row vectors, issuer, period and unit."""
    t=_normalize(text)
    headers=(record["issuer"],"Statement of Audited Financial Results",
             "30 September 2026","Rs. in million","Quarter ended","Year ended","Unaudited")
    if any(_normalize(h) not in t for h in headers):
        raise ValueError("table identity, date or units missing")
    # The original PDF is a five-column table with a row for day/month
    # and a separate row for years. Layout extraction need not concatenate
    # the date within each column. Require exact order of both rows.
    header=t.split("revenue from operations",1)[0]
    split_columns = re.search(
        r"30 september\s+30 june\s+30 september\s+30 september\s+30 september"
        r"\s+(?:sr\. no\.\s+particulars\s+)?2026\s+2026\s+2025\s+2026\s+2025\b",header)
    joined_columns = re.search(
        r"30 september 2026\s+30 june 2026\s+30 september 2025"
        r"\s+30 september 2026\s+30 september 2025\b",header)
    if not (split_columns or joined_columns):
        raise ValueError("reviewed period column order mismatch")
    for label, vector in record["rows"]:
        pattern=re.escape(_normalize(label))+r"\s+"+r"\s+".join(re.escape(x) for x in vector)+r"(?![\d.])"
        if len(re.findall(pattern,t))!=1:
            raise ValueError("reviewed table row mismatch")
    # INR million / 10 = INR crore; EPS remains INR/share.
    return {"revenue_crore":str(Decimal(record["rows"][0][1][0])/10),
            "net_profit_crore":str(Decimal(record["rows"][1][1][0])/10),
            "eps_rupees":record["rows"][2][1][0]}

def pdf_text(raw):
    from pypdf import PdfReader
    if not raw.startswith(b"%PDF-"):
        raise ValueError("not PDF")
    reader=PdfReader(io.BytesIO(raw),strict=False)
    if not 5<=len(reader.pages)<=40:
        raise ValueError("unexpected document length")
    return reader.pages[4].extract_text(extraction_mode="layout") or ""

def recover(symbol,isin,session,*,fetch=None,extract=None):
    record=REVIEWED.get((symbol,isin))
    if record is None:
        return {"status":"not_registered"}
    if type(session) is not date or not record["published"]<=session or (session-record["period_end"]).days>120:
        return {"status":"withheld_period"}
    if fetch is None:
        from scripts.msk_central_500_evidence import fetch
    extract=extract or pdf_text
    receipts=[]; values=[]
    for url in record["sources"]:
        stage="download"
        try:
            raw=fetch(url,8_000_000)
            stage="document_shape"
            if not isinstance(raw,bytes) or not raw.startswith(b"%PDF-") or len(raw)>8_000_000:
                raise ValueError("invalid PDF bytes")
            stage="extract"
            text=extract(raw)
            stage="table_validation"
            matched=extract_reviewed_table(text,record)
            values.append(matched)
            receipts.append({"url":url,"sha256":hashlib.sha256(raw).hexdigest(),"page":5,
                             "retrieved_at":datetime.now(timezone.utc).isoformat()})
        except Exception as exc:
            return {"status":"withheld_source_or_table","error":type(exc).__name__,
                    "stage":stage,"failed_url":url,
                    "detail":str(exc) if type(exc) is ValueError and str(exc) in (
                        "invalid PDF bytes","not PDF","unexpected document length",
                        "table identity, date or units missing","reviewed period column order mismatch",
                        "reviewed table row mismatch") else None,
                    "receipts":receipts}
    if len(values)!=2 or values[0]!=values[1]:
        return {"status":"withheld_conflict","receipts":receipts}
    return {"status":"reviewed_primary_quarter_matched","period_end":record["period_end"].isoformat(),
            "published":record["published"].isoformat(),"scope":record["scope"],
            "assurance":record["assurance"],"metrics":values[0],"receipts":receipts,
            "full_fundamentals_independently_verified":False}
