"""Reviewed date-bound issuer identity transitions for historical research only.

Do not infer a relationship from an ISIN prefix, and never adjust financial
amounts for a share split. Each reviewed transition cites an exchange notice.
"""
from datetime import date
from msk_ai_builder_primary import IndexMember
from msk_ai_builder_evidence import EvidenceError
from msk_ai_builder_quarter_check import check_historical_quarter

# Restrict this registry to the periods explicitly reviewed in this rehearsal.
# Older stale metadata outside these periods remains withheld.
_TRANSITIONS = {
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


def historical_legacy_discovery(member,evidence,*,period_end,discover):
    """Only recover a documented prior security, not any stale metadata."""
    try:
        return discover(member,evidence,period_end=period_end)
    except EvidenceError as exc:
        transition=reviewed_transition(member,period_end)
        if str(exc)!="LEGACY_METADATA_IDENTITY" or transition is None:
            raise
    old=IndexMember(member.symbol,transition["historical_isin"])
    observed=discover(old,evidence,period_end=period_end)
    if (observed.get("symbol"),observed.get("isin"),observed.get("period"),
        observed.get("scope"),observed.get("status"),observed.get("publication_status")) != (
            old.symbol,old.isin,period_end.isoformat(),evidence.scope,
            "LEGACY_REFERENCES_DISCOVERED_ONLY","WITHHELD"):
        raise EvidenceError("HISTORICAL_TRANSITION_OBSERVATION_IDENTITY")
    return {**observed,"historical_identity_transition":transition}


def historical_legacy_verify(member,evidence,*,period_end,discovery,verify):
    transition=discovery.get("historical_identity_transition")
    if transition is None:
        return verify(member,evidence,period_end=period_end,discovery=discovery)
    if transition!=reviewed_transition(member,period_end):
        raise EvidenceError("HISTORICAL_TRANSITION_UNREVIEWED")
    old=IndexMember(member.symbol,transition["historical_isin"])
    raw={k:v for k,v in discovery.items() if k!="historical_identity_transition"}
    obs=verify(old,evidence,period_end=period_end,discovery=raw)
    if (obs.get("symbol"),obs.get("isin"),obs.get("period"),obs.get("scope"),
        obs.get("status"),obs.get("publication_status")) != (
            old.symbol,old.isin,period_end.isoformat(),evidence.scope,
            "HISTORICAL_QUARTER_MATCHED_ONLY","WITHHELD"):
        raise EvidenceError("HISTORICAL_TRANSITION_OBSERVATION_IDENTITY")
    return {**obs,"isin":member.isin,"filing_isin":old.isin,
            "historical_identity_transition":transition}
