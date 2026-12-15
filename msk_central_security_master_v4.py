"""Read-only current NSE equity security master; exact identity and listing evidence.

The current snapshot is not a historical roster or proof of pre-listing
history. No alias mutation, price adjustments or automatic financial approval.
"""
import csv
import hashlib
import io
from datetime import date, datetime, timezone
import re

SOURCES = (
    "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
    "https://archives.nseindia.com/content/equities/EQUITY_L.csv",
)
PARSER_VERSION = "nse-equity-master-v4.1"

def parse_master(raw):
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    headers = {h.strip().upper():h for h in reader.fieldnames or []}
    required = {"SYMBOL","NAME OF COMPANY","SERIES","DATE OF LISTING","ISIN NUMBER"}
    if len(headers)!=len(reader.fieldnames or []) or not required.issubset(headers):
        raise ValueError("invalid security master schema")
    result, duplicates = {}, set()
    for row in reader:
        if None in row or any(v is None for v in row.values()):
            raise ValueError("malformed security master")
        sym, name, series, listed, isin = (row[headers[k]].strip() for k in
            ("SYMBOL","NAME OF COMPANY","SERIES","DATE OF LISTING","ISIN NUMBER"))
        if series != "EQ":
            continue
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9&._-]{0,29}",sym) or not re.fullmatch(r"IN[A-Z0-9]{9}[0-9]",isin) or not name:
            continue
        try:
            listing = datetime.strptime(listed,"%d-%b-%Y").date()
        except ValueError:
            continue
        if sym in result:
            duplicates.add(sym)
        result[sym] = (isin,listing)
        if len(result)>10000:
            raise ValueError("oversized security master")
    return {s:r for s,r in result.items() if s not in duplicates}

def load_master(*, fetch=None, now=None):
    if fetch is None:
        from scripts.msk_central_500_evidence import fetch
    stamp = now or datetime.now(timezone.utc)
    for url in SOURCES:
        try:
            raw = fetch(url,2_000_000)
            rows = parse_master(raw)
            if len(rows)<400:
                continue
            return rows, {"source_url":url,"sha256":hashlib.sha256(raw).hexdigest(),
                          "byte_size":len(raw), "parser_version":PARSER_VERSION,
                          "fields":["SYMBOL","NAME OF COMPANY","SERIES","DATE OF LISTING","ISIN NUMBER"],
                          "retrieved_at":stamp.isoformat()}
        except Exception:
            continue
    return {}, {}

def listing_evidence(symbol, isin, session, rows, receipt, *, bars):
    """Conservative bound: even calendar days cannot support 200 daily bars."""
    item = rows.get(symbol)
    if not item or item[0]!=isin or not receipt or item[1]>session:
        return {"listing_status":"unverified"}
    listed = item[1]
    days = (session-listed).days+1
    out = {"listing_status":"current_master_identity_matched",
           "listing_date":listed.isoformat(),"listing_source":dict(receipt)}
    if type(bars) is int and 0<bars<=days<200:
        out["sma200_applicability"]="not_yet_eligible"
    return out
