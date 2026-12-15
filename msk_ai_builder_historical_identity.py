"""Reviewed date-bound issuer identity transitions for historical research only.

Do not infer a relationship from an ISIN prefix, and never adjust financial
amounts for a share split. Each reviewed transition cites an exchange notice.
"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from msk_ai_builder_primary import IndexMember
from msk_ai_builder_evidence import EvidenceError
from msk_ai_builder_quarter_check import check_historical_quarter

# Restrict this registry to the periods explicitly reviewed in this rehearsal.
# Older stale metadata outside these periods remains withheld.
_TRANSITIONS = {
    # NSE/CML/70203 sets the ex-date; NSDL/CDSL confirmation names both ISINs.
    ("ADANIPOWER","INE814H01029"): (
        "INE814H01011", date(2025,9,22),
        (date(2024,12,31),date(2025,3,31),date(2025,6,30)),
        ("https://nsearchives.nseindia.com/content/circulars/CML70203.pdf",
         "https://nsearchives.nseindia.com/corporate/ADANIPOWER_24092025175759_APLcreditofshares24092025.pdf")),
    ("COFORGE","INE591G01025"): (
        "INE591G01017", date(2025,6,4), (date(2024,12,31),date(2025,3,31)),
        ("https://nsearchives.nseindia.com/content/circulars/CML68318.pdf",
         "https://www.msei.in/SX-Content/Circulars/2025/June/Circular-17281.pdf")),
    ("BAJFINANCE","INE296A01032"): (
        "INE296A01024", date(2025,6,16), (date(2025,3,31),),
        ("https://nsearchives.nseindia.com/content/circulars/CML68472.pdf",
         "https://www.msei.in/SX-Content/Circulars/2025/June/Circular-17333.pdf")),
    ("SHRIRAMFIN","INE721A01047"): (
        "INE721A01013", date(2025,1,10), (date(2024,12,31),),
        ("https://www.msei.in/SX-Content/Circulars/2025/January/Circular-16557.pdf",
         "https://nsearchives.nseindia.com/corporate/Mathew_24062025171411_NSEBSEAnnualReport2025.pdf")),
}


# Stale metadata is not a valid historical security transition. For this exact
# issuer and quarter, the signed exchange filing explicitly identifies the
# current ISIN and supplies the discrete consolidated revenue and total PAT.
# Reconcile the original XML numerically to that independent signed statement;
# neither the stale identifier nor the PDF alone can authorize publication.
_STALE_METADATA = {
    # Signed NSE submission, 30 January 2025, consolidated results page 3:
    # quarter revenue 577069 lakh, total PAT 131160 lakh (not parent-only PAT).
    # The current ISIN must additionally be observed in the dated official
    # final CM archive before accepting the stale legacy metadata route.
    ("BEL","INE263A01024",date(2024,12,31),"consolidated"): {
        "metadata_isin":"INE263A01016",
        "filing_dates":("2025-01-30",),
        "signed_statement_url":"https://nsearchives.nseindia.com/corporate/BEL_30012025140548_NSE_SIGNED.pdf",
        "issuer_revenue_cr":"5770.69",
        "issuer_profit_cr":"1311.60",
        "identity_archive_date":"2024-12-31",
    },
    # NSE integrated filing dated 5 February 2025, page 12, signed
    # consolidated quarter: sales 17550 + other operating revenue 190,
    # total period profit 1047 crore. Require original XML and dated EQ
    # archive proof of the correct security; do not accept the PDF alone.
    ("TITAN","INE280A01028",date(2024,12,31),"consolidated"): {
        "metadata_isin":"INE280A01010",
        "filing_dates":("2025-02-04","2025-02-05"),
        "signed_statement_url":"https://nsearchives.nseindia.com/corporate/TITAN_05022025130136_IntegratedFinancial.pdf",
        "issuer_revenue_cr":"17740",
        "issuer_profit_cr":"1047",
        "identity_archive_date":"2024-12-31",
    },
    ("DIXON","INE935N01020",date(2024,12,31),"consolidated"): {
        "metadata_isin":"INE935N01012",
        "filing_dates":("2025-01-20","2025-01-21"),
        "signed_statement_url":"https://nsearchives.nseindia.com/corporate/Outcome20012025_20012025162452.pdf",
        "integrated_statement_url":"https://nsearchives.nseindia.com/corporate/DIXON_21012025125119_IntegratedFilingFinance21012025.pdf",
        "issuer_revenue_cr":"10453.68",
        "issuer_profit_cr":"216.23",
    },
}


def reviewed_stale_metadata(member, period_end, scope):
    if type(period_end) is not date:
        return None
    record=_STALE_METADATA.get((member.symbol,member.isin,period_end,scope))
    if record is None:
        return None
    return {**record,"filing_dates":list(record["filing_dates"]),"symbol":member.symbol,
            "current_isin":member.isin,"period":period_end.isoformat(),"scope":scope,
            "status":"REVIEWED_STALE_METADATA_ONLY","publication_status":"WITHHELD"}


def _stale_reference_matches(discovery, record):
    refs=discovery.get("references")
    if not isinstance(refs,list) or len(refs)!=1 or not isinstance(refs[0],dict):
        return False
    try:
        stamp=datetime.fromisoformat(refs[0]["disseminated_at"])
        from msk_ai_builder_legacy_xml import check_diagnostic_url
        check_diagnostic_url(refs[0]["url"])
        return stamp.utcoffset() is not None and stamp.date().isoformat() in record["filing_dates"]
    except (KeyError,TypeError,ValueError,EvidenceError):
        return False


def _discover_stale(member,evidence,period_end,discover,record):
    old=IndexMember(member.symbol,record["metadata_isin"])
    obs=discover(old,evidence,period_end=period_end)
    if ((obs.get("symbol"),obs.get("isin"),obs.get("period"),obs.get("scope"),
         obs.get("status"),obs.get("publication_status")) !=
        (old.symbol,old.isin,period_end.isoformat(),evidence.scope,
         "LEGACY_REFERENCES_DISCOVERED_ONLY","WITHHELD")
        or not _stale_reference_matches(obs,record)):
        raise EvidenceError("STALE_METADATA_REFERENCE_UNVERIFIED")
    return {**obs,"reviewed_stale_metadata":record}


def _historical_archive_identity(member, day):
    """Prove the actual dated symbol/ISIN using the Central V4 final archive."""
    from hashlib import sha256
    from scripts.msk_central_500_evidence import ARCHIVES, archive_rows, fetch
    for template in ARCHIVES:
        url=template.format(day=day.strftime("%Y%m%d"))
        try:
            raw=fetch(url,4_000_000)
            accepted,rejected=archive_rows(raw,{member.symbol:member.isin},day,
                                            series={member.symbol:"EQ"})
            if accepted=={member.symbol} and not rejected:
                return {"session":day.isoformat(),"source_url":url,
                        "sha256":sha256(raw).hexdigest(),"isin":member.isin}
            # Valid official file with a contradictory identity: don't shop mirrors.
            break
        except (OSError,ValueError,TypeError,KeyError):
            continue
    raise EvidenceError("STALE_METADATA_HISTORICAL_IDENTITY_UNVERIFIED")


def _verify_stale(member,evidence,period_end,discovery,verify,record):
    if record != reviewed_stale_metadata(member,period_end,evidence.scope):
        raise EvidenceError("STALE_METADATA_UNREVIEWED")
    if not _stale_reference_matches(discovery,record):
        raise EvidenceError("STALE_METADATA_REFERENCE_UNVERIFIED")
    old=IndexMember(member.symbol,record["metadata_isin"])
    raw={k:v for k,v in discovery.items() if k!="reviewed_stale_metadata"}
    obs=verify(old,evidence,period_end=period_end,discovery=raw)
    if ((obs.get("symbol"),obs.get("isin"),obs.get("period"),obs.get("scope"),
         obs.get("status"),obs.get("publication_status")) !=
        (old.symbol,old.isin,period_end.isoformat(),evidence.scope,
         "HISTORICAL_QUARTER_MATCHED_ONLY","WITHHELD")
        or obs.get("filing_url")!=raw["references"][0]["url"]):
        raise EvidenceError("STALE_METADATA_OBSERVATION_IDENTITY")
    try:
        amounts_match=(Decimal(obs["issuer_revenue_cr"])==Decimal(record["issuer_revenue_cr"])
                       and Decimal(obs["issuer_profit_cr"])==Decimal(record["issuer_profit_cr"]))
    except (KeyError,InvalidOperation,ValueError,TypeError):
        amounts_match=False
    if not amounts_match:
        raise EvidenceError("STALE_METADATA_SIGNED_STATEMENT_MISMATCH")
    receipt={}
    if record.get("identity_archive_date"):
        receipt["historical_archive_identity"]=_historical_archive_identity(
            member,date.fromisoformat(record["identity_archive_date"]))
    return {**obs,"isin":member.isin,"filing_isin":old.isin,
            "reviewed_stale_metadata":record,**receipt,"publication_status":"WITHHELD"}


def reviewed_transition(member, period_end):
    record = _TRANSITIONS.get((member.symbol,member.isin))
    if record is None or type(period_end) is not date:
        return None
    old, effective, periods, sources = record
    if period_end not in periods or period_end >= effective:
        return None
    return {"symbol":member.symbol,"historical_isin":old,"current_isin":member.isin,
            "effective_date":effective.isoformat(),"period":period_end.isoformat(),
            "source_urls":list(sources),"status":"REVIEWED_SPLIT_IDENTITY_ONLY"}


def check_history_with_transition(member,evidence,*,period_end,verify=check_historical_quarter):
    try:
        return verify(member,evidence,period_end=period_end)
    except EvidenceError as exc:
        transition=reviewed_transition(member,period_end)
        if str(exc)!="FILING_IDENTITY_MISMATCH" or transition is None:
            raise
    old=IndexMember(member.symbol,transition["historical_isin"])
    obs=verify(old,evidence,period_end=period_end)
    # The dated original filing must predate the effective security change.
    # Later reports with stale identities require separate review.
    try:
        broadcast=date.fromisoformat(obs["broadcast_at"][:10])
    except (KeyError,TypeError,ValueError):
        raise EvidenceError("HISTORICAL_TRANSITION_PUBLICATION_UNVERIFIED")
    if (obs.get("symbol"),obs.get("isin"),obs.get("period"),obs.get("scope"),
        obs.get("status"),obs.get("publication_status")) != (
            old.symbol,old.isin,period_end.isoformat(),evidence.scope,
            "HISTORICAL_QUARTER_MATCHED_ONLY","WITHHELD"):
        raise EvidenceError("HISTORICAL_TRANSITION_OBSERVATION_IDENTITY")
    if not period_end <= broadcast < date.fromisoformat(transition["effective_date"]):
        raise EvidenceError("HISTORICAL_TRANSITION_PUBLICATION_UNVERIFIED")
    return {**obs,"isin":member.isin,"filing_isin":old.isin,
            "historical_identity_transition":transition}


def _transition_reference_dates(discovery, transition, period_end):
    """Legacy references must predate the reviewed security transition."""
    try:
        refs=discovery["references"]
        if not isinstance(refs,list) or len(refs)!=1:
            raise ValueError("ambiguous")
        stamp=datetime.fromisoformat(refs[0]["disseminated_at"])
        from msk_ai_builder_legacy_xml import check_diagnostic_url
        check_diagnostic_url(refs[0]["url"])
        if (stamp.utcoffset() is None
                or not period_end <= stamp.date() < date.fromisoformat(transition["effective_date"])):
            raise ValueError("outside transition")
    except (KeyError,TypeError,ValueError,EvidenceError,AttributeError):
        raise EvidenceError("HISTORICAL_TRANSITION_PUBLICATION_UNVERIFIED") from None


def historical_legacy_discovery(member,evidence,*,period_end,discover):
    """Only recover a documented prior security, not any stale metadata."""
    try:
        return discover(member,evidence,period_end=period_end)
    except EvidenceError as exc:
        transition=reviewed_transition(member,period_end)
        if str(exc)!="LEGACY_METADATA_IDENTITY":
            raise
        stale=reviewed_stale_metadata(member,period_end,evidence.scope)
        if stale is not None:
            return _discover_stale(member,evidence,period_end,discover,stale)
        if transition is None:
            raise
    old=IndexMember(member.symbol,transition["historical_isin"])
    observed=discover(old,evidence,period_end=period_end)
    if (observed.get("symbol"),observed.get("isin"),observed.get("period"),
        observed.get("scope"),observed.get("status"),observed.get("publication_status")) != (
            old.symbol,old.isin,period_end.isoformat(),evidence.scope,
            "LEGACY_REFERENCES_DISCOVERED_ONLY","WITHHELD"):
        raise EvidenceError("HISTORICAL_TRANSITION_OBSERVATION_IDENTITY")
    _transition_reference_dates(observed,transition,period_end)
    return {**observed,"historical_identity_transition":transition}


def historical_legacy_verify(member,evidence,*,period_end,discovery,verify):
    if "reviewed_stale_metadata" in discovery:
        return _verify_stale(member,evidence,period_end,discovery,verify,discovery["reviewed_stale_metadata"])
    transition=discovery.get("historical_identity_transition")
    if transition is None:
        return verify(member,evidence,period_end=period_end,discovery=discovery)
    if transition!=reviewed_transition(member,period_end):
        raise EvidenceError("HISTORICAL_TRANSITION_UNREVIEWED")
    old=IndexMember(member.symbol,transition["historical_isin"])
    raw={k:v for k,v in discovery.items() if k!="historical_identity_transition"}
    _transition_reference_dates(raw,transition,period_end)
    obs=verify(old,evidence,period_end=period_end,discovery=raw)
    if (obs.get("symbol"),obs.get("isin"),obs.get("period"),obs.get("scope"),
        obs.get("status"),obs.get("publication_status")) != (
            old.symbol,old.isin,period_end.isoformat(),evidence.scope,
            "HISTORICAL_QUARTER_MATCHED_ONLY","WITHHELD"):
        raise EvidenceError("HISTORICAL_TRANSITION_OBSERVATION_IDENTITY")
    return {**obs,"isin":member.isin,"filing_isin":old.isin,
            "historical_identity_transition":transition}
