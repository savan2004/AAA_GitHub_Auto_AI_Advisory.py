"""Machine-readable, fail-closed diagnostics for MSK issuer-research staging.

Never treats a numerical quarter match as a stock approval. No credentials,
customer holdings, raw provider response bodies or exception strings are logged.
"""
from collections import Counter
from datetime import date, datetime, timezone
import argparse
import json
import os
import re
from urllib.parse import urlsplit, urljoin
from html.parser import HTMLParser

from msk_ai_builder_evidence import EvidenceError
from msk_ai_builder_discovery import fetch_listing, parse_listing
from msk_ai_builder_filings import download_filing
from msk_ai_builder_quarter_check import check_latest_quarter

APPROVED_STATUS = "LATEST_QUARTER_MATCHED_ONLY"  # observation, NOT customer approval

# Diagnose *which contract failed* without guessing its cause or relaxing it.
_FAILURE_RULES = (
    ("FILING_METADATA_COVERAGE", "DISCOVERY", "Inspect official NSE filing coverage; if zero, find a dated issuer/exchange source and build a separately validated parser."),
    ("FILING_METADATA_CONNECT_TIMEOUT", "SOURCE_FETCH", "Official listing connection timed out; defer after bounded retry."),
    ("FILING_METADATA_READ_TIMEOUT", "SOURCE_FETCH", "Official listing read timed out; keep evidence withheld."),
    ("FILING_METADATA_CONNECTION_ERROR", "SOURCE_FETCH", "Check official listing connectivity; do not infer an issuer failure."),
    ("FILING_METADATA_TLS_ERROR", "SOURCE_FETCH", "Review TLS trust; never disable certificate verification."),
    ("FILING_METADATA_INVALID_JSON", "SOURCE_FETCH", "Official listing did not return valid JSON; do not interpret as a financial mismatch."),
    ("FILING_METADATA_", "DISCOVERY", "Review exact NSE symbol, fiscal quarter, original/revised publication timestamps and complete listing pagination."),
    ("FILING_URL_", "SOURCE_URL", "Check the exact issuer filing template and HTTPS host allowlist; never accept an unverified redirect."),
    ("FILING_HTTP_", "SOURCE_FETCH", "Inspect the official source HTTP response and rate limits; keep missing evidence withheld."),
    ("FILING_DOWNLOAD_", "SOURCE_FETCH", "Check the official filing response, content type, byte limits and transport."),
    ("FILING_MISSING_OR_AMBIGUOUS_FIELD_", "PARSER_FIELD", "Compare the named field with the source's original HTML; add a narrowly scoped contract and regression fixture."),
    ("FILING_FINANCIAL_LAYOUT", "PARSER_LAYOUT", "Inspect income-statement table identity, reporting period and scope; do not fall back to segment data."),
    ("FILING_COLUMN_ORDER_UNSUPPORTED", "PARSER_LAYOUT", "Inspect the source's quarter versus year-to-date column labels and order."),
    ("FILING_GENERAL_LAYOUT", "PARSER_LAYOUT", "Review the issuer's general identity table; different financial templates require separate tests."),
    ("FILING_", "FILING_VALIDATION", "Inspect the documented primary-source schema, units, period, identity or rounding contract."),
    ("BANK_", "BANK_RECONCILIATION", "Check exact bank interest, total income and profit identities in both quarter and YTD columns."),
    ("EXCISE_", "EXCISE_RECONCILIATION", "Check the issuer's excise and other-expenses subtotal for both source columns."),
    ("QUARTER_CHECK_VALUE_MISMATCH", "NUMERIC_COMPARISON", "Compare original issuer and secondary numbers with identical scope, definition and period; do not alter either figure."),
    ("QUARTER_CHECK_PUBLICATION_MISMATCH", "PUBLICATION_DATE", "Check issuer board date against original exchange broadcast timestamp."),
    ("QUARTER_CHECK_SECONDARY_STALE", "SECONDARY_FRESHNESS", "Refresh the dated secondary data before another comparison."),
    ("QUARTER_CHECK_", "QUARTER_VALIDATION", "Check source identity, fiscal period, reporting scope and comparison preconditions."),
)
_SAFE_CODE = re.compile(r"[A-Z][A-Z0-9_]{1,119}\Z")


def classify_failure(error):
    """Return only known, static guidance and a safe bounded reason code."""
    code = str(error)
    if not _SAFE_CODE.fullmatch(code):
        code = "UNRECOGNIZED_EVIDENCE_ERROR"
    for prefix, stage, action in _FAILURE_RULES:
        if code.startswith(prefix):
            return {"reason_code": code, "stage": stage, "next_action": action}
    return {"reason_code": code, "stage": "UNKNOWN_VERIFICATION",
            "next_action": "Inspect the isolated failing source contract; publication stays withheld."}


# Reviewed issuer identity and official archive. A new company needs a
# separately reviewed symbol/ISIN/host mapping, never a model-generated host.
_ISSUER_ARCHIVES = {
    ("MCX", "INE745G01043"): "https://www.mcxindia.com/investor-relations/archive",
}
_ISSUER_PRESS = {
    ("MCX", "INE745G01043", date(2026, 9, 30)):
        "https://www.mcxindia.com/docs/default-source/media/press-release/english/2026/november/q2-fy27---press-release---03nov2026-_final.pdf",
}

class _ArchiveRows(HTMLParser):
    """Read actual archive table rows; never guess a document filename."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self.row = [], None
    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = {"text": [], "links": []}
        elif self.row is not None and tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.row["links"].append(href)
    def handle_data(self, data):
        if self.row is not None:
            self.row["text"].append(data)
    def handle_endtag(self, tag):
        if tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None


def issuer_source_hints(member, period, *, fetch=None):
    """Bounded official issuer discovery, independent of AI and exchange listings."""
    key = (member.symbol, member.isin)
    archive = _ISSUER_ARCHIVES.get(key)
    if archive is None or type(period) is not date or (period.month, period.day) not in (
            (3,31), (6,30), (9,30), (12,31)):
        return {"status":"NO_REVIEWED_ISSUER_ROUTE", "urls":[]}
    press = _ISSUER_PRESS.get((*key, period))
    result = {"status":"ISSUER_ARCHIVE_UNAVAILABLE", "archive_url":archive,
              "press_release_url":press, "urls":[]}
    try:
        if fetch is None:
            import requests
            def fetch(url):
                with requests.get(url, headers={"User-Agent":"Mozilla/5.0"},
                                  timeout=(3,6), allow_redirects=False, stream=True) as response:
                    if response.status_code != 200 or response.url != url:
                        raise ValueError("archive unavailable")
                    body = bytearray()
                    for chunk in response.iter_content(16384):
                        body.extend(chunk)
                        if len(body) > 2_000_000:
                            raise ValueError("archive oversized")
                    return bytes(body)
        body = fetch(archive)
        if not isinstance(body,bytes) or not 0 < len(body) <= 2_000_000:
            raise ValueError("archive invalid")
        parser = _ArchiveRows()
        parser.feed(body.decode("utf-8-sig"))
        q = {6:1,9:2,12:3,3:4}[period.month]
        start = period.year if period.month != 3 else period.year-1
        title = f"financial results q{q} fy {start}-{start+1}"
        links = []
        for row in parser.rows:
            label = " ".join(" ".join(row["text"]).split()).lower()
            if label not in (title, title+" view pdf"):
                continue
            for href in row["links"]:
                url = urljoin(archive, href)
                u = urlsplit(url)
                if (u.scheme == "https" and u.netloc == "www.mcxindia.com"
                        and u.path.startswith("/docs/default-source/")
                        and u.path.lower().endswith(".pdf")
                        and not u.query and not u.fragment and len(url)<=512
                        and ".." not in u.path and "%" not in u.path
                        and url not in links):
                    links.append(url)
        result["status"] = "ISSUER_DOCUMENT_DISCOVERED_ONLY" if len(links)==1 else "ISSUER_DOCUMENT_NOT_UNIQUE"
        result["urls"] = links if len(links)==1 else []
    except Exception:
        pass
    return result


def ai_source_hints(symbol, period, scope, *, environ=None, request=None):
    """Opt-in source discovery only; no AI numbers, downloads or approval."""
    env = os.environ if environ is None else environ
    result = {"status": "DISABLED", "urls": []}
    if env.get("MSK_BUILDER_AI_SOURCE_HINTS") != "1":
        return result
    from msk_ai_builder_primary import SYMBOL
    if not isinstance(symbol, str) or not SYMBOL.fullmatch(symbol) or type(period) is not date or scope not in ("consolidated", "standalone"):
        return {"status": "INVALID_REQUEST", "urls": []}
    # Restrict to existing configured free-provider candidates. Never inherit
    # OpenAI/AskFuzz paid opt-ins or send customer holdings or financial data.
    free_env = {k: v for k, v in env.items() if k in (
        "GROQ_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
        "MSK_GROQ_MODEL", "MSK_GEMINI_MODEL")}
    try:
        if request is None:
            from msk_ai_connector_v2 import request_ai
            request = request_ai
        response = request([{"role": "user", "content":
            f"Find exact original public exchange filing document URLs for NSE symbol {symbol}, "
            f"quarter ended {period.isoformat()}, {scope} results. NSE/BSE only. "
            "Return JSON array of up to three HTTPS PDF, XML or iXBRL document URLs. "
            "If you cannot locate exact URLs, return []. No financial numbers or guesses."}],
            system="Source discovery only. URLs are unverified leads, never financial evidence.",
            max_tokens=450, financial=False, env=free_env)
        if not response.ok:
            return {"status": "AI_UNAVAILABLE", "urls": []}
        values = json.loads(response.text)
        if not isinstance(values, list) or len(values) > 3:
            raise ValueError("invalid hints")
        urls = []
        for value in values:
            if not isinstance(value, str) or len(value) > 512 or not re.fullmatch(r"https://[A-Za-z0-9./_-]+", value):
                continue
            u = urlsplit(value)
            if u.netloc in ("www.bseindia.com", "bseindia.com"):
                valid = (u.path.startswith("/xml-data/corpfiling/AttachLive/") and u.path.lower().endswith(".pdf")
                         or u.path.startswith("/XBRLFILES/") and u.path.lower().endswith(".xml"))
            elif u.netloc in ("nsearchives.nseindia.com", "nsearchives.nseindia.in", "archives.nseindia.com"):
                valid = u.path.startswith("/corporate/") and u.path.lower().endswith((".pdf", ".xml", ".html"))
            else:
                valid = False
            if valid and ".." not in u.path and value not in urls:
                urls.append(value)
        return {"status": "UNVERIFIED_SOURCE_HINTS" if urls else "NO_SOURCE_HINTS", "urls": urls}
    except Exception:
        return {"status": "AI_HINTS_UNAVAILABLE", "urls": []}


def diagnose_quarter(member, evidence, *, listing=fetch_listing,
                     download=download_filing, clock=None, audit=None, archive=None):
    """Run the same strict production comparison with a bounded failure record.

    Wrappers retain useful metadata (count and source template) without saving
    provider bodies. No retries, bypasses or financial-data substitutions.
    """
    from msk_ai_builder_primary import IndexMember
    symbol = member.symbol if isinstance(member, IndexMember) else "UNKNOWN"
    phase = {"name": "EVIDENCE_VALIDATION"}
    coverage = {}
    def observed_listing(sym, end):
        phase["name"] = "DISCOVERY"
        payload = listing(sym, end)
        if isinstance(payload, dict):
            count = payload.get("totalCount")
            coverage["listing_total"] = count if type(count) is int and 0 <= count <= 10000 else None
            rows = payload.get("data")
            coverage["listing_rows"] = len(rows) if isinstance(rows, list) else None
        phase["name"] = "SOURCE_URL"
        return payload
    def observed_download(url):
        phase["name"] = "SOURCE_FETCH"
        result = download(url)
        # No raw URL text leaks; the validated URL is already stored in a
        # successful comparison by check_latest_quarter itself.
        phase["name"] = "FILING_VALIDATION"
        return result
    def observed_audit(data):
        phase["name"] = "NUMERIC_COMPARISON"
        if audit is not None:
            audit(data)
    if clock is None:
        clock = lambda: datetime.now(timezone.utc)
    try:
        result = check_latest_quarter(
            member, evidence, listing=observed_listing,
            download=observed_download, clock=clock, audit=observed_audit, archive=archive)
        return {**result, "stage": "LATEST_QUARTER_ONLY",
                "next_action": "Complete all historic-quarter, annual, valuation, corporate-action and release verification.",
                "listing_total": coverage.get("listing_total"),
                "publication_status": "WITHHELD"}
    except EvidenceError as exc:
        diagnostic = classify_failure(exc)
        failure = {"symbol": symbol, "status": diagnostic["reason_code"],
                   "stage": diagnostic["stage"], "next_action": diagnostic["next_action"],
                   "listing_total": coverage.get("listing_total"),
                   "listing_rows": coverage.get("listing_rows"),
                   "publication_status": "WITHHELD"}
        # Missing exchange listing only. Prefer reviewed issuer archive
        # discovery, then optional AI leads. Never promote a press summary.
        if (failure["status"] == "FILING_METADATA_COVERAGE"
                and failure["listing_total"] == 0 and failure["listing_rows"] == 0):
            try:
                period = evidence.quarterly[-1].end
                if (member.symbol, member.isin) in _ISSUER_ARCHIVES:
                    failure["issuer_source_hints"] = issuer_source_hints(member, period)
                if (not failure.get("issuer_source_hints", {}).get("urls")
                        and os.getenv("MSK_BUILDER_AI_SOURCE_HINTS") == "1"):
                    failure["ai_source_hints"] = ai_source_hints(symbol, period, evidence.scope)
            except Exception:
                failure["source_discovery_status"] = "SOURCE_HINTS_UNAVAILABLE"
        return failure


_HISTORY_MATCHES = frozenset(("LATEST_QUARTER_MATCHED_ONLY","HISTORICAL_QUARTER_MATCHED_ONLY"))
_TRANSIENT_RECOVERY = frozenset(("HISTORICAL_PROVIDER_UNAVAILABLE","FILING_METADATA_UNAVAILABLE",
    "LEGACY_METADATA_UNAVAILABLE","LEGACY_XML_UNAVAILABLE","FILING_DOWNLOAD_UNAVAILABLE",
    "FILING_METADATA_CONNECT_TIMEOUT","FILING_METADATA_READ_TIMEOUT","FILING_METADATA_CONNECTION_ERROR"))

def history_recovery_route(reason):
    """Route by failed contract, not by a stock name or a guessed diagnosis."""
    if reason == "NOT_ATTEMPTED":
        return "PENDING_FIRST_ATTEMPT"
    if reason in _TRANSIENT_RECOVERY or re.fullmatch(r"(?:FILING_METADATA_HTTP_|FILING_HTTP_|LEGACY_METADATA_HTTP_)(?:500|502|503|504)",reason):
        return "TRANSIENT_RETRY"
    if any(x in reason for x in ("IDENTITY","ISIN","TRANSITION","STALE_METADATA")):
        return "SECURITY_IDENTITY_REVIEW"
    if any(x in reason for x in ("VALUE_MISMATCH","AMOUNT","EXCISE","BANK_","NUMERIC","STATEMENT_MISMATCH")):
        return "FINANCIAL_RECONCILIATION"
    if "PERIOD" in reason or "SCOPE" in reason or "COLUMN" in reason:
        return "REPORTING_PERIOD_SCOPE_REVIEW"
    if reason.startswith(("FILING_METADATA_HTTP_","LEGACY_METADATA_HTTP_","FILING_HTTP_","FILING_DOWNLOAD_","LEGACY_XML_HTTP")):
        return "SOURCE_ACCESS_REVIEW"
    if reason.startswith(("FILING_METADATA_","LEGACY_METADATA_","FILING_URL_","LEGACY_XML_URL_")):
        return "OFFICIAL_SOURCE_DISCOVERY"
    if reason.startswith(("FILING_","LEGACY_XML_")):
        return "PARSER_CONTRACT_REVIEW"
    return "EVIDENCE_REVIEW"


def _history_reason(obs):
    """Prefer the most specific legacy failure while preserving the original observation."""
    code=obs.get("legacy_verification")
    if not isinstance(code,str):
        legacy=obs.get("legacy_discovery")
        code=legacy.get("status") if isinstance(legacy,dict) else None
    if not isinstance(code,str) or code == "LEGACY_REFERENCES_DISCOVERED_ONLY":
        code=obs.get("status","UNRECOGNIZED_EVIDENCE_ERROR")
    return classify_failure(code)["reason_code"]


_SOURCE_DISCOVERY_ROUTES = frozenset(("OFFICIAL_SOURCE_DISCOVERY",
    "SECURITY_IDENTITY_REVIEW","FINANCIAL_RECONCILIATION",
    "REPORTING_PERIOD_SCOPE_REVIEW","PARSER_CONTRACT_REVIEW"))

def _safe_history_source_url(value, member, *, issuer=False):
    """Recheck every adapter result, including injected or AI adapters."""
    if (not isinstance(value,str) or len(value)>512
            or not re.fullmatch(r"https://[A-Za-z0-9./_-]+",value)):
        return False
    u=urlsplit(value)
    if ".." in u.path or u.query or u.fragment:
        return False
    if issuer:
        archive=_ISSUER_ARCHIVES.get((member.symbol,member.isin))
        return bool(archive and u.netloc==urlsplit(archive).netloc
            and u.path.startswith("/docs/default-source/") and u.path.lower().endswith(".pdf"))
    if u.netloc in ("www.bseindia.com","bseindia.com"):
        return (u.path.startswith("/xml-data/corpfiling/AttachLive/") and u.path.lower().endswith(".pdf")
                or u.path.startswith("/XBRLFILES/") and u.path.lower().endswith(".xml"))
    return (u.netloc in ("nsearchives.nseindia.com","nsearchives.nseindia.in","archives.nseindia.com")
            and u.path.startswith("/corporate/") and u.path.lower().endswith((".pdf",".xml",".html")))


def discover_history_sources(member, period, scope, *, environ=None, issuer_discover=None, ai_discover=None):
    """Discover bounded public source leads; do not fetch or certify a filing.

    Only the reviewed issuer registry and explicitly confirmed free AI may be
    queried. A URL or AI response never counts as a matched quarter.
    """
    env=os.environ if environ is None else environ
    issuer_discover=issuer_discover or issuer_source_hints
    ai_discover=ai_discover or ai_source_hints
    result={"status":"NO_SOURCE_HINTS","urls":[],"verified":False,
            "publication_status":"WITHHELD","issuer_status":"NO_REVIEWED_ISSUER_ROUTE",
            "ai_status":"DISABLED"}
    def collect(raw, *, issuer=False):
        if not isinstance(raw,dict) or not isinstance(raw.get("urls"),list) or len(raw["urls"])>3:
            return []
        return list(dict.fromkeys(u for u in raw["urls"] if _safe_history_source_url(u,member,issuer=issuer)))
    if (member.symbol,member.isin) in _ISSUER_ARCHIVES:
        try:
            raw=issuer_discover(member,period)
            result["urls"]=collect(raw,issuer=True)
            result["issuer_status"]="SOURCE_HINTS_FOUND" if result["urls"] else "NO_SOURCE_HINTS"
        except Exception:
            result["issuer_status"]="ISSUER_DISCOVERY_UNAVAILABLE"
    if not result["urls"] and env.get("MSK_BUILDER_AI_SOURCE_HINTS")=="1":
        if env.get("MSK_AI_RECOVERY_FREE_CONFIRMED")!="1":
            result["ai_status"]="FREE_PROVIDER_NOT_CONFIRMED"
        else:
            try:
                # Explicit allowlist: even injected adapters cannot see paid keys.
                free_env={k:v for k,v in env.items() if k in (
                    "MSK_BUILDER_AI_SOURCE_HINTS","GROQ_API_KEY","GEMINI_API_KEY",
                    "GOOGLE_API_KEY","MSK_GROQ_MODEL","MSK_GEMINI_MODEL")}
                raw=ai_discover(member.symbol,period,scope,environ=free_env)
                result["urls"]=collect(raw)
                result["ai_status"]="SOURCE_HINTS_FOUND" if result["urls"] else "NO_SOURCE_HINTS"
            except Exception:
                result["ai_status"]="AI_DISCOVERY_UNAVAILABLE"
    if result["urls"]:
        result["status"]="UNVERIFIED_SOURCE_HINTS"
    return result


def verify_history_source_leads(member,evidence,period,leads,*,verify,legacy_discover=None,legacy_verify=None):
    """Corroborate leads using existing official metadata and strict parsers.

    Never directly download AI-proposed URLs. An exact source must be returned
    by the independently executed verifier. Unsupported sources remain leads.
    """
    from msk_ai_builder_filings import check_url
    from msk_ai_builder_legacy_xml import check_diagnostic_url
    result={"status":"NO_SUPPORTED_SOURCE","verified":False,"publication_status":"WITHHELD"}
    urls=leads.get("urls",[]) if isinstance(leads,dict) else []
    if not isinstance(urls,list) or len(urls)>3:
        return result,None
    integrated,legacy=set(),set()
    for url in urls:
        if not _safe_history_source_url(url,member):
            continue
        try:
            integrated.add(check_url(url))
            continue
        except EvidenceError:
            pass
        try:
            legacy.add(check_diagnostic_url(url))
        except EvidenceError:
            pass
    obs=None
    try:
        if period<date(2025,3,31) and legacy and legacy_discover and legacy_verify:
            discovery=legacy_discover(member,evidence,period_end=period)
            refs=discovery.get("references",[]) if isinstance(discovery,dict) else []
            if (not isinstance(refs,list) or len(refs)!=1 or not isinstance(refs[0],dict)
                    or refs[0].get("url") not in legacy):
                return dict(result,status="OFFICIAL_REFERENCE_NOT_CORROBORATED"),None
            obs=legacy_verify(member,evidence,period_end=period,discovery=discovery)
            allowed=legacy
        elif integrated:
            obs=verify(member,evidence,period_end=period)
            allowed=integrated
        else:
            return result,None
    except EvidenceError as exc:
        return dict(result,status="SOURCE_VERIFICATION_FAILED",reason_code=classify_failure(exc)["reason_code"]),None
    except Exception:
        return dict(result,status="SOURCE_VERIFICATION_UNAVAILABLE"),None
    if (not isinstance(obs,dict) or obs.get("filing_url") not in allowed
        or (obs.get("symbol"),obs.get("isin"),obs.get("period"),obs.get("scope"),
            obs.get("status"),obs.get("publication_status"))!=(
            member.symbol,member.isin,period.isoformat(),evidence.scope,
            "HISTORICAL_QUARTER_MATCHED_ONLY","WITHHELD")
        or not isinstance(obs.get("document_sha256"),str)
        or not re.fullmatch(r"[0-9a-f]{64}",obs["document_sha256"])):
        return dict(result,status="OFFICIAL_REFERENCE_NOT_CORROBORATED"),None
    return dict(result,status="OFFICIAL_SOURCE_MATCHED_ONLY",verified=True,
                filing_url=obs["filing_url"],document_sha256=obs["document_sha256"]),obs


def build_historical_recovery_queue(rows):
    """Deterministic unresolved work bank; never changes a financial observation."""
    pending=[]
    for row in rows:
        for period,obs in row["periods"].items():
            if obs.get("status") in _HISTORY_MATCHES:
                continue
            reason=_history_reason(obs)
            route=history_recovery_route(reason)
            retried="recovery_retry" in obs
            pending.append({"source_discovery_eligible":route in _SOURCE_DISCOVERY_ROUTES and "source_recovery" not in obs,
                "source_recovery":obs.get("source_recovery"),"symbol":row["symbol"],"isin":row["isin"],"period":period,
                "scope":row["scope"],"reason_code":reason,"route":route,
                "automatic_retry_eligible":route=="TRANSIENT_RETRY" and not retried,
                "retry_attempted":retried,"publication_status":"WITHHELD"})
    pending.sort(key=lambda item:(item["route"],item["period"],item["symbol"]))
    groups=dict(sorted(Counter(item["route"] for item in pending).items()))
    return {"pending_count":len(pending),"groups":groups,"items":pending,
            "publication_status":"WITHHELD","production_ready":False}


def audit_quarter_history(companies, latest_checks, *, verify=None,
                          deadline_seconds=300, clock=None, checkpoint=None, legacy_discover=None, legacy_verify=None,
                          retry_limit=6, discovery_limit=6, environ=None,
                          issuer_discover=None, ai_discover=None, initial_report=None):
    """Exercise missing primary periods, newest first across all selected issuers.

    Keep the already matched latest quarter; never re-fetch it. Failures and
    unattempted periods are explicit. A full numerical match is still not
    independent review, annual verification, or customer approval.
    """
    import time
    from msk_ai_builder_quarter_check import check_historical_quarter
    verify=verify or check_historical_quarter
    clock=clock or time.monotonic
    started=clock()
    companies=tuple(companies)
    latest_checks=tuple(latest_checks)
    if (not 1<=len(companies)<=20 or not 1<=deadline_seconds<=600
            or type(retry_limit) is not int or not 0<=retry_limit<=10
            or type(discovery_limit) is not int or not 0<=discovery_limit<=10
            or len({c.member.symbol for c in companies})!=len(companies)):
        raise EvidenceError("HISTORY_AUDIT_INVALID_INPUT")
    latest={x.get("symbol"):x for x in latest_checks if isinstance(x,dict)}
    if len(latest)!=len(latest_checks) or set(latest)!={c.member.symbol for c in companies}:
        raise EvidenceError("HISTORY_AUDIT_LATEST_COVERAGE")
    rows={}
    outage_streak=0
    stop_reason=None
    def matched(obs,c,period,status):
        return (isinstance(obs,dict) and obs.get("status")==status
                and obs.get("symbol")==c.member.symbol and obs.get("isin")==c.member.isin
                and obs.get("period")==period.isoformat() and obs.get("scope")==c.evidence.scope
                and obs.get("publication_status")=="WITHHELD"
                and isinstance(obs.get("document_sha256"),str)
                and re.fullmatch(r"[0-9a-f]{64}",obs["document_sha256"]) is not None)
    for c in companies:
        quarters=tuple(p.end for p in c.evidence.quarterly)
        if len(quarters)!=8 or len(set(quarters))!=8 or tuple(sorted(quarters))!=quarters:
            raise EvidenceError("HISTORY_AUDIT_PERIODS")
        obs=latest[c.member.symbol]
        if not matched(obs,c,quarters[-1],"LATEST_QUARTER_MATCHED_ONLY"):
            raise EvidenceError("HISTORY_AUDIT_LATEST_IDENTITY")
        rows[c.member.symbol]={"symbol":c.member.symbol,"isin":c.member.isin,
            "scope":c.evidence.scope,"periods":{d.isoformat():{
                "status":"NOT_ATTEMPTED","publication_status":"WITHHELD"} for d in quarters},
            "publication_status":"WITHHELD"}
        rows[c.member.symbol]["periods"][quarters[-1].isoformat()]=obs
    if initial_report is not None:
        if (not isinstance(initial_report,dict)
                or initial_report.get("publication_status")!="WITHHELD"
                or initial_report.get("requested")!=len(companies)*8
                or not isinstance(initial_report.get("companies"),list)):
            raise EvidenceError("HISTORY_CHECKPOINT_INVALID")
        saved_rows={r.get("symbol"):r for r in initial_report["companies"] if isinstance(r,dict)}
        if len(saved_rows)!=len(initial_report["companies"]) or set(saved_rows)!={c.member.symbol for c in companies}:
            raise EvidenceError("HISTORY_CHECKPOINT_IDENTITY")
        for c in companies:
            saved=saved_rows[c.member.symbol]
            quarters=tuple(p.end for p in c.evidence.quarterly)
            periods=saved.get("periods")
            if ((saved.get("isin"),saved.get("scope"),saved.get("publication_status"))
                    !=(c.member.isin,c.evidence.scope,"WITHHELD")
                    or not isinstance(periods,dict) or set(periods)!={p.isoformat() for p in quarters}):
                raise EvidenceError("HISTORY_CHECKPOINT_IDENTITY")
            latest_saved=periods[quarters[-1].isoformat()]
            if (not matched(latest_saved,c,quarters[-1],"LATEST_QUARTER_MATCHED_ONLY")
                    or latest_saved.get("document_sha256")!=latest[c.member.symbol].get("document_sha256")):
                raise EvidenceError("HISTORY_CHECKPOINT_LATEST_REVISION")
            for period in quarters[:-1]:
                key=period.isoformat()
                item=periods[key]
                if not isinstance(item,dict):
                    raise EvidenceError("HISTORY_CHECKPOINT_INVALID")
                status=item.get("status")
                if item.get("publication_status")!="WITHHELD" or not isinstance(status,str):
                    raise EvidenceError("HISTORY_CHECKPOINT_INVALID")
                if status=="HISTORICAL_QUARTER_MATCHED_ONLY":
                    if not matched(item,c,period,status):
                        raise EvidenceError("HISTORY_CHECKPOINT_RECEIPT")
                    rows[c.member.symbol]["periods"][key]=item
                elif status=="NOT_ATTEMPTED":
                    rows[c.member.symbol]["periods"][key]={"status":status,"publication_status":"WITHHELD"}
                elif status not in _HISTORY_MATCHES and re.fullmatch(r"[A-Z][A-Z0-9_]{1,119}",status):
                    rows[c.member.symbol]["periods"][key]={"status":status,"publication_status":"WITHHELD"}
                else:
                    raise EvidenceError("HISTORY_CHECKPOINT_STATUS")
        actual_matched=sum(p["status"] in _HISTORY_MATCHES for r in rows.values() for p in r["periods"].values())
        if initial_report.get("matched")!=actual_matched:
            raise EvidenceError("HISTORY_CHECKPOINT_COUNTS")
        stopped=initial_report.get("source_stop_reason")
        if isinstance(stopped,str) and re.fullmatch(
                r"(?:FILING_METADATA_(?:SESSION_)?HTTP_|LEGACY_METADATA_(?:SESSION_)?HTTP_|FILING_HTTP_)(?:401|403|429)",stopped):
            stop_reason=stopped
    def snapshot():
        result=list(rows.values())
        count=sum(p["status"] in ("LATEST_QUARTER_MATCHED_ONLY","HISTORICAL_QUARTER_MATCHED_ONLY")
                  for r in result for p in r["periods"].values())
        attempted=sum(p["status"]!="NOT_ATTEMPTED" for r in result for p in r["periods"].values())
        return {"requested":len(result)*8,"matched":count,"attempted":attempted,
                "companies_complete":sum(all(p["status"] in (
                    "LATEST_QUARTER_MATCHED_ONLY","HISTORICAL_QUARTER_MATCHED_ONLY")
                    for p in r["periods"].values()) for r in result),
                "companies":result,"publication_status":"WITHHELD",
                "source_stop_reason":stop_reason,
                "recovery_queue":build_historical_recovery_queue(result),
                "remaining_release_gates":["five annual primary periods","valuation and risk",
                    "corporate actions","completed-session price reconciliation","independent review and release approval"]}
    if checkpoint:
        checkpoint(snapshot())
    if stop_reason is not None:
        return snapshot()
    def observe(c,period):
        try:
            obs=verify(c.member,c.evidence,period_end=period)
            if not matched(obs,c,period,"HISTORICAL_QUARTER_MATCHED_ONLY"):
                raise EvidenceError("HISTORY_AUDIT_OBSERVATION_IDENTITY")
        except EvidenceError as exc:
            diagnostic=classify_failure(exc)
            obs={"status":diagnostic["reason_code"],"stage":diagnostic["stage"],
                 "next_action":diagnostic["next_action"],"publication_status":"WITHHELD"}
            if legacy_discover and period<date(2025,3,31) and str(exc)=="FILING_METADATA_COVERAGE":
                try:
                    discovery=legacy_discover(c.member,c.evidence,period_end=period)
                    obs["legacy_discovery"]=discovery
                    if legacy_verify and discovery.get("status")=="LEGACY_REFERENCES_DISCOVERED_ONLY":
                        try:
                            recovered=legacy_verify(c.member,c.evidence,period_end=period,discovery=discovery)
                            if not matched(recovered,c,period,"HISTORICAL_QUARTER_MATCHED_ONLY"):
                                raise EvidenceError("HISTORY_AUDIT_OBSERVATION_IDENTITY")
                            obs={**recovered,"legacy_discovery":discovery}
                        except EvidenceError as verify_exc:
                            obs["legacy_verification"]=classify_failure(verify_exc)["reason_code"]
                        except Exception:
                            obs["legacy_verification"]="LEGACY_XML_UNAVAILABLE"
                except EvidenceError as legacy_exc:
                    obs["legacy_discovery"]={"status":classify_failure(legacy_exc)["reason_code"],
                                             "publication_status":"WITHHELD"}
                except Exception:
                    obs["legacy_discovery"]={"status":"LEGACY_METADATA_UNAVAILABLE",
                                             "publication_status":"WITHHELD"}
        except Exception:
            obs={"status":"HISTORICAL_PROVIDER_UNAVAILABLE","publication_status":"WITHHELD"}
        return obs
    def source_blocked(obs):
        # Treat repeated exchange transport failures as an infrastructure incident,
        # not as individual issuer failures. Never retry an explicit denial.
        nonlocal outage_streak, stop_reason
        reason=_history_reason(obs)
        if re.fullmatch(r"(?:FILING_METADATA_(?:SESSION_)?HTTP_|LEGACY_METADATA_(?:SESSION_)?HTTP_|FILING_HTTP_)(?:401|403|429)",reason):
            stop_reason=reason
            return True
        transport=(reason in _TRANSIENT_RECOVERY or reason in (
            "FILING_METADATA_TLS_ERROR","FILING_METADATA_INVALID_JSON")
            or re.fullmatch(r"(?:FILING_METADATA_(?:SESSION_)?HTTP_|LEGACY_METADATA_(?:SESSION_)?HTTP_|FILING_HTTP_)(?:500|502|503|504)",reason))
        outage_streak=outage_streak+1 if transport else 0
        if outage_streak>=3:
            stop_reason="CONSECUTIVE_SOURCE_FAILURES"
            return True
        return False
    # Round robin by period avoids spending the whole budget on one issuer.
    for offset in range(2,9):
        for c in companies:
            if clock()-started>=deadline_seconds:
                return snapshot()
            period=c.evidence.quarterly[-offset].end
            prior=rows[c.member.symbol]["periods"][period.isoformat()]
            if prior["status"] in _HISTORY_MATCHES:
                continue
            obs=observe(c,period)
            rows[c.member.symbol]["periods"][period.isoformat()]=obs
            blocked=source_blocked(obs)
            if checkpoint:
                checkpoint(snapshot())
            if blocked:
                return snapshot()
    # A single bounded second pass, only for transient source failures.
    # No automatic alias, numerical override, rate-limit bypass or paid provider.
    # Verified work is never fetched again; unresolved errors remain in the queue.
    by_symbol={c.member.symbol:c for c in companies}
    for item in [q for q in build_historical_recovery_queue(list(rows.values()))["items"]
                 if q["automatic_retry_eligible"]][:retry_limit]:
        if clock()-started>=deadline_seconds:
            break
        c=by_symbol[item["symbol"]]
        period=date.fromisoformat(item["period"])
        old=rows[c.member.symbol]["periods"][item["period"]]
        recovered=observe(c,period)
        trace={"prior_reason":item["reason_code"],"prior_observation":old,"attempts":1,
               "result":"MATCHED" if recovered.get("status") in _HISTORY_MATCHES else _history_reason(recovered)}
        rows[c.member.symbol]["periods"][item["period"]]={**recovered,"recovery_retry":trace}
        blocked=source_blocked(recovered)
        if checkpoint:
            checkpoint(snapshot())
        if blocked:
            return snapshot()
    # Discover leads only for unresolved records, after safe retry. No
    # numerical or identity promotion, and no repeated requests in this pass.
    for item in [q for q in build_historical_recovery_queue(list(rows.values()))["items"]
                 if q["source_discovery_eligible"]][:discovery_limit]:
        if clock()-started>=deadline_seconds:
            break
        c=by_symbol[item["symbol"]]
        period=date.fromisoformat(item["period"])
        obs=rows[c.member.symbol]["periods"][item["period"]]
        leads=discover_history_sources(c.member,period,c.evidence.scope,environ=environ,
                                      issuer_discover=issuer_discover,ai_discover=ai_discover)
        verification={"status":"NOT_ATTEMPTED","verified":False,"publication_status":"WITHHELD"}
        recovered=None
        if leads["urls"] and clock()-started<deadline_seconds:
            verification,recovered=verify_history_source_leads(c.member,c.evidence,period,leads,
                verify=verify,legacy_discover=legacy_discover,legacy_verify=legacy_verify)
        trace={**leads,"verification":verification}
        if recovered is not None and matched(recovered,c,period,"HISTORICAL_QUARTER_MATCHED_ONLY"):
            rows[c.member.symbol]["periods"][item["period"]]={**recovered,
                "source_recovery":trace,"prior_source_failure":obs}
        else:
            rows[c.member.symbol]["periods"][item["period"]]={**obs,"source_recovery":trace}
        if checkpoint:
            checkpoint(snapshot())
    return snapshot()



def diagnostic_summary(rows, *, requested=None, rejected=()):
    """Small actionable result for CI: exactly which issuer and contract failed."""
    checked = list(rows)
    errors = [r for r in checked if r.get("status") != APPROVED_STATUS]
    rejected = list(rejected)
    # Replaced candidates remain visible, but do not invalidate a complete
    # independently matched final roster. Never report unattempted firms as failures.
    all_errors = errors + rejected
    counts = Counter(r.get("stage", "UNKNOWN_VERIFICATION") for r in all_errors)
    output = {"publication_status": "WITHHELD", "stage": "LATEST_QUARTER_ONLY",
              "checked": len(checked) + len(rejected),
              "selected_checked": len(checked),
              "rejected_candidates": len(rejected),
              "matched": len(checked) - len(errors),
              "requested": requested if requested is not None else len(checked),
              "failure_counts_by_stage": dict(sorted(counts.items())),
              "failures": [
                  {k: r.get(k) for k in (
                      "symbol", "status", "stage", "next_action", "listing_total", "listing_rows", "issuer_source_hints", "ai_source_hints")}
                  for r in all_errors
              ],
              # These observations certify only a latest-quarter comparison.
              # Absence here means unverified by this rehearsal, not absent
              # from every other source or previously reviewed document.
              "release_coverage": [
                  {"symbol": r.get("symbol"), "isin": r.get("isin"),
                   "period": r.get("period"), "scope": r.get("scope"),
                   "document_sha256": r.get("document_sha256"),
                   "latest_quarter": r.get("status"),
                   "remaining_evidence": [
                       "five annual and eight quarterly primary periods",
                       "valuation and risk",
                       "corporate actions",
                       "completed-session price reconciliation",
                       "independent source review and release approval"],
                   "publication_status": "WITHHELD"}
                  for r in checked + rejected]}
    output["rehearsal_passed"] = (
        type(output["requested"]) is int and output["requested"] > 0
        and len(checked) == output["requested"] and not errors)
    return output


def diagnostic_markdown(summary):
    """GitHub step summary; static corrective hints, no provider payload."""
    lines = [
        "## MSK Builder — Primary Quarter Source Diagnostic",
        "",
        "Publication: **WITHHELD** (a numeric quarter match is not stock approval).",
        "",
        "**Latest-quarter numerical matches: {}/{}**".format(
            summary["matched"], summary["requested"]),
        "Candidates checked: {} ({} rejected).".format(summary["checked"], summary.get("rejected_candidates",0)),
        "",
        "| Company | Verification stage | Failure code | Next investigation |",
        "|---|---|---|---|",
    ]
    for r in summary["failures"]:
        # Symbol/status/stage validated by the internal checks; neutralize
        # any unlikely markdown delimiters rather than generating HTML.
        def safe(x):
            return re.sub(r"[^A-Za-z0-9_ .,/;:()\-]", "", str(x or ""))[:240]
        lines.append("| {} | {} | {} | {} |".format(
            safe(r["symbol"]), safe(r["stage"]), safe(r["status"]), safe(r["next_action"])))
    if not summary["failures"]:
        lines.append("| — | Latest-quarter matching only | — | Complete remaining primary-source and approval gates |")
    lines.extend(["", "## Per-company release coverage", "",
                  "Remaining evidence is unverified by this rehearsal. Check existing audited documents before collecting it again.",
                  "", "| Company | Period | Scope | Latest quarter | Remaining evidence | Publication |",
                  "|---|---|---|---|---|---|"])
    for row in summary.get("release_coverage", []):
        cells = [row["symbol"], row["period"], row["scope"], row["latest_quarter"],
                 ", ".join(row["remaining_evidence"]), row["publication_status"]]
        lines.append("| " + " | ".join(
            re.sub(r"[^A-Za-z0-9_ .,/()\-]", "", str(cell or ""))[:350]
            for cell in cells) + " |")
    return "\n".join(lines) + "\n"


def main(argv=None):
    """Fast targeted source check: does not run the slow 20-issuer refresh."""
    parser = argparse.ArgumentParser(description="Verify one NSE issuer filing reference only")
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--period-end", required=True)
    parser.add_argument("--scope", choices=("standalone", "consolidated"), required=True)
    args = parser.parse_args(argv)
    from msk_ai_builder_primary import SYMBOL
    try:
        period = date.fromisoformat(args.period_end)
        if not SYMBOL.fullmatch(args.symbol):
            raise ValueError("invalid symbol")
    except ValueError:
        parser.error("Expected NSE symbol and ISO date YYYY-MM-DD")
    now = datetime.now(timezone.utc)
    try:
        payload = fetch_listing(args.symbol, period)
        ref = parse_listing(payload, symbol=args.symbol, period_end=period,
                            scope=args.scope, now=now)
        out = {"symbol": args.symbol, "status": "REFERENCE_DISCOVERED_ONLY",
               "source_template": ref.url.split("/corporate/ixbrl/")[-1].split("_", 3)[:3],
               "publication_status": "WITHHELD"}
        status = 0
    except EvidenceError as exc:
        out = {"symbol": args.symbol, "status": classify_failure(exc)["reason_code"],
               **classify_failure(exc), "publication_status": "WITHHELD"}
        if out["status"] == "FILING_METADATA_COVERAGE" and os.getenv("MSK_BUILDER_AI_SOURCE_HINTS") == "1":
            out["ai_source_hints"] = ai_source_hints(args.symbol, period, args.scope)
        status = 1
    print(json.dumps(out, sort_keys=True))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
