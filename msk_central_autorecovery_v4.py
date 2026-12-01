"""Bounded automatic recovery and corporate-event routing for V4 shadow QA.

AI may discover public evidence links only. A verified event requires a trusted
original-document verifier; a model, a large price gap or a ticker alone
cannot certify a listing, identity change, or adjustment.
"""
from dataclasses import dataclass
from datetime import date
import re
from itertools import islice
from msk_central_evidence_v4 import official_url, parse_ai_leads
from msk_central_data_v4 import normalize_symbol

EVENTS = frozenset(("listing", "name_change", "symbol_change", "split",
                    "bonus", "demerger", "merger", "isin_change"))
MAX_RETRY_STOCKS = 10
_ISIN = re.compile(r"IN[A-Z0-9]{9}[0-9]")

@dataclass(frozen=True)
class CorporateEvent:
    kind: str
    isin: str
    symbol: str
    effective: date
    source_url: str
    document_sha256: str
    previous_symbol: str = ""
    previous_isin: str = ""

def verified_event(event, *, symbol, isin, session, verify):
    """Validate shape and require independent verification of original bytes."""
    try:
        return (isinstance(event, CorporateEvent) and event.kind in EVENTS
                and event.symbol == symbol and normalize_symbol(symbol) == symbol
                and event.isin == isin and bool(_ISIN.fullmatch(isin))
                and type(event.effective) is date and event.effective <= session
                and official_url(event.source_url)
                and bool(re.fullmatch(r"[0-9a-f]{64}", event.document_sha256))
                and (not event.previous_symbol or normalize_symbol(event.previous_symbol) == event.previous_symbol)
                and (not event.previous_isin or bool(_ISIN.fullmatch(event.previous_isin)))
                and verify(event) is True)
    except Exception:
        return False

def corporate_plan(event):
    """Return safe next actions, not transformed data or an authorization."""
    if event.kind == "listing":
        return "verify_first_session_and_count_real_bars"
    if event.kind in ("name_change", "symbol_change") and event.previous_isin == event.isin:
        return "refresh_verified_alias_by_isin_and_revalidate_history"
    if event.kind in ("split", "bonus"):
        return "invalidate_adjusted_history_and_rebuild_from_verified_exchange_factor"
    return "quarantine_old_identity_and_rebuild_separate_history"

def discover_events(symbol, isin, session, *, lookup, verify, discover=None, fetch_lead=None):
    """Official lookup first, then optional AI leads; never trust model values.

    Fetch/verify adapters must validate original source bytes, effective date,
    identity and scope, enforce deadlines and reject redirects off allowlist.
    """
    found = []
    def ingest(loader, expected_url=None):
        try:
            candidates = tuple(islice(iter(loader()), 13))
            if len(candidates) > 12:
                return
            for event in candidates:
                if (verified_event(event, symbol=symbol, isin=isin, session=session, verify=verify)
                        and (expected_url is None or event.source_url == expected_url)
                        and event not in found):
                    found.append(event)
        except Exception:
            pass
    ingest(lambda: lookup(symbol, isin, session))
    if not found and discover is not None and fetch_lead is not None:
        try:
            leads = parse_ai_leads(discover(symbol, isin, session))
        except Exception:
            leads = ()
        for url in leads:
            ingest(lambda: fetch_lead(url, symbol, isin, session), url)
    return tuple(found)

def classify(row):
    reasons = []
    if row.get("corporate_action_suspected") is True:
        reasons.append("corporate_action_review")
    if row.get("history_shape_valid") is not True:
        reasons.append("history_missing_or_invalid")
    if row.get("latest_raw_ohlcv_match") is not True:
        reasons.append("latest_bar_mismatch_or_missing")
    if row.get("technical_status") == "insufficient_bars_for_sma200":
        reasons.append("listing_or_short_history_review")
        if row.get("listing_status") == "current_master_identity_matched" and row.get("sma200_applicability") != "not_yet_eligible":
            reasons.append("technical_recovery")
    elif row.get("technical_calculated") is not True:
        reasons.append("technical_recovery")
    if row.get("financial_status") != "fresh_secondary_candidate":
        reasons.append("filing_recovery")
    if row.get("official_quarter_comparison") == "mismatch":
        reasons.append("conflicting_filing_review")
    return tuple(reasons)

def retry_candidates(rows):
    """Retry actionable misses once, without re-fetching reviewed partial filings.

    The primary filing is not full financial evidence. Keep filing_recovery in
    classify() and the recovery bank; skip only the redundant same-run retry.
    """
    selected = []
    for symbol, row in sorted(rows.items()):
        reasons = set(classify(row))
        if "corporate_action_review" in reasons:
            continue
        primary = row.get("primary_quarter_recovery")
        reviewed = (isinstance(primary, dict)
                    and primary.get("status") == "reviewed_primary_quarter_matched"
                    and primary.get("full_fundamentals_independently_verified") is False
                    and row.get("official_quarter_comparison") != "mismatch")
        actionable = reasons.intersection({"history_missing_or_invalid", "latest_bar_mismatch_or_missing",
                                          "technical_recovery", "filing_recovery"})
        if reviewed:
            actionable.discard("filing_recovery")
        if actionable:
            selected.append(symbol)
    return tuple(selected[:MAX_RETRY_STOCKS])


def merge_retry(original, candidate):
    """Accept only same-identity improvements; preserve conflicts and good data."""
    if not isinstance(candidate, dict) or candidate.get("isin") != original.get("isin"):
        return dict(original)
    out = dict(original)
    if candidate.get("corporate_action_suspected") is True:
        out.update(corporate_action_suspected=True, technical_calculated=False,
                   technical_status="corporate_action_review")
        out.pop("indicator_checks",None)
        # Preserve a verified event-specific result; never promote it as full history.
        for key in ("corporate_action_discovery","reviewed_corporate_event","post_event_technical"):
            if key in candidate:
                out[key] = candidate[key]
    elif (original.get("corporate_action_suspected") is not True
          and candidate.get("latest_raw_ohlcv_match") is True
          and candidate.get("history_shape_valid") is True
          and (original.get("latest_raw_ohlcv_match") is not True
               or (original.get("technical_calculated") is not True
                   and candidate.get("technical_calculated") is True))):
        for key in ("history_bars", "history_shape_valid", "latest_raw_ohlcv_match",
                    "technical_calculated", "technical_status", "history_recovery",
                    "initial_history_rejections", "corporate_action_suspected",
                    "indicator_checks"):
            if key in candidate:
                out[key] = candidate[key]
        if out.get("technical_calculated") is True:
            out.pop("sma200_applicability",None)
    if candidate.get("official_quarter_comparison") == "mismatch":
        out["official_quarter_comparison"] = "mismatch"
    elif (original.get("official_quarter_comparison") != "mismatch"
          and original.get("financial_status") != "fresh_secondary_candidate"
          and candidate.get("financial_status") == "fresh_secondary_candidate"):
        out["financial_status"] = candidate["financial_status"]
        out["official_quarter_comparison"] = candidate.get("official_quarter_comparison","not_registered")
    if candidate.get("primary_quarter_recovery",{}).get("status")=="reviewed_primary_quarter_matched":
        out["primary_quarter_recovery"] = candidate["primary_quarter_recovery"]
    out["automatic_retry_attempted"] = True
    return out
