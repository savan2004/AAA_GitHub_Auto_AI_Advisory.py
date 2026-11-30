"""Evidence-first retrieval for MSK internal research staging.

Retrieve exact issuer/period/scope matches from the existing reviewed filing
registry; do not treat retrieved text, provider ratios or AI output as proof.
Optional model ranks record IDs only. No arbitrary text or new numbers may
enter the output. No customer publishing, trade or storage authority.
"""
from datetime import date, datetime, timezone, timedelta
from hashlib import sha256
import json
import math
import os
import re
from urllib.parse import urlsplit

from research_filing_evidence import (OFFICIAL_QUARTERS, _period,
    reconcile_official_quarter)


def _day(raw):
    try:
        if not isinstance(raw,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",raw):
            return None
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _number(value):
    if isinstance(value,bool):
        return None
    try:
        n=float(value)
        return n if math.isfinite(n) else None
    except (ValueError,TypeError,OverflowError):
        return None


def _official_url(raw):
    if not isinstance(raw,str) or len(raw)>512:
        return False
    try:
        u=urlsplit(raw)
        return (u.scheme=="https" and u.netloc in ("nsearchives.nseindia.com","nsearchives.nseindia.in")
                and bool(re.fullmatch(r"/corporate/ixbrl/INTEGRATED_FILING_(?:(?:NBFC_)?INDAS|BANKING)_[0-9]+_[0-9]{14}_iXBRL_WEB\.html",u.path))
                and not u.query and not u.fragment)
    except ValueError:
        return False


def retrieve_filing_facts(symbol,statements,*,as_of):
    """Do not promote a partial quarterly match to complete financial coverage."""
    if (type(as_of) is not date or not isinstance(symbol,str)
        or not re.fullmatch(r"[A-Z0-9][A-Z0-9&-]{0,19}",symbol)
        or not isinstance(statements,dict)):
        return []
    registry=OFFICIAL_QUARTERS.get(symbol)
    if not registry:
        return []
    rows=statements.get("quarters")
    if not isinstance(rows,list) or not rows or not isinstance(rows[-1],dict):
        return []
    latest=rows[-1]
    period=_day(registry.get("period_end"))
    filed=_day(registry.get("filed"))
    reviewed=_day(registry.get("reviewed_date"))
    if not period or not filed or not reviewed or not period<=filed<=reviewed<=as_of:
        return []
    # A dated quarterly record can support historical research, but not a
    # current claim once its maximum age expires. Never substitute old periods.
    if (as_of-period).days>140 or _period(latest.get("label"))!=period.isoformat():
        return []
    if any(not isinstance(r,dict) for r in rows):
        return []
    dates=[_period(r.get("label")) for r in rows]
    if dates.count(period.isoformat())!=1 or any(d is not None and d>period.isoformat() for d in dates):
        return []
    scope=latest.get("scope",statements.get("scope",statements.get("_statement_scope")))
    if scope not in ("standalone","consolidated") or scope!=registry.get("scope"):
        return []
    if any(statements.get(k) not in (None,scope) for k in ("scope","_statement_scope")):
        return []
    source=registry.get("source_url")
    isin=registry.get("isin")
    if not _official_url(source) or not isinstance(isin,str) or not re.fullmatch(r"INE[A-Z0-9]{9}",isin):
        return []
    # Re-run existing comparison rather than trusting any caller-provided status.
    observed=reconcile_official_quarter(symbol,{**statements,"scope":scope})
    if observed.get("status")!="partial_match" or observed.get("mismatched"):
        return []
    values={"revenue":registry["metrics_in_crore"]["revenue"],
            "net_profit":registry["metrics_in_crore"]["net_profit"],
            "eps":registry["eps_rupees"]}
    units={"revenue":"INR crore","net_profit":"INR crore","eps":"INR per share"}
    facts=[]
    for match in observed.get("matched",[]):
        metric=match.get("field")
        if metric not in values:
            continue
        value=_number(values[metric])
        if value is None or value!=_number(match.get("official")):
            continue
        fact={"symbol":symbol,"isin":isin,"metric":metric,"value":value,
              "unit":units[metric],"period_end":period.isoformat(),"scope":scope,
              "filed":filed.isoformat(),"reviewed":reviewed.isoformat(),
              "source_url":source,"evidence_status":"REVIEWED_REGISTRY_FIELD_MATCH_ONLY"}
        digest=sha256(json.dumps(fact,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
        facts.append({"id":"F"+digest,**fact})
    return facts if len(facts)>=2 and len({f["metric"] for f in facts})==len(facts) else []


def _select(facts,env,request):
    if env.get("MSK_RESEARCH_RAG_AI_ENABLED")!="1":
        return facts,"LOCAL_RETRIEVAL"
    if env.get("MSK_AI_RECOVERY_FREE_CONFIRMED")!="1":
        return facts,"FREE_PROVIDER_NOT_CONFIRMED"
    # Exactly one configured provider and no paid fallback. Account-level
    # entitlement must be independently confirmed by the operator.
    free={}
    if env.get("GROQ_API_KEY"):
        free["GROQ_API_KEY"]=env["GROQ_API_KEY"]
    elif env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY"):
        free["GEMINI_API_KEY"]=env.get("GEMINI_API_KEY") or env["GOOGLE_API_KEY"]
    else:
        return facts,"NO_FREE_PROVIDER_CONFIGURED"
    if request is None:
        from msk_ai_connector_v2 import request_ai
        request=request_ai
    try:
        # No raw document text, secrets, portfolio data or recommendations.
        public=[{k:f[k] for k in ("id","metric","value","unit","period_end","scope")} for f in facts]
        result=request([{"role":"user","content":json.dumps(public,separators=(",",":"),allow_nan=False)}],
            system="Rank these evidence records by relevance to financial research. Return a JSON array of every supplied ID exactly once. No additional text, numbers, recommendations or new IDs.",
            max_tokens=350,financial=False,env=free)
        if not result.ok or not isinstance(result.text,str) or len(result.text)>1024:
            return facts,"AI_UNAVAILABLE"
        ids=json.loads(result.text)
        known={f["id"]:f for f in facts}
        if (not isinstance(ids,list) or len(ids)!=len(facts)
            or any(not isinstance(i,str) or i not in known for i in ids)
            or len(set(ids))!=len(ids)):
            return facts,"AI_OUTPUT_REJECTED"
        return [known[i] for i in ids],"AI_RANKED_EXISTING_FACTS"
    except Exception:
        return facts,"AI_OUTPUT_REJECTED"


def build_research_context(symbol,statements,*,as_of=None,allow_ai=False,environ=None,request=None):
    """Return internal evidence bundle, not a report, forecast or signal."""
    as_of=as_of or datetime.now(timezone(timedelta(hours=5,minutes=30))).date()
    facts=retrieve_filing_facts(symbol,statements,as_of=as_of)
    status="NO_MATCHED_EVIDENCE" if not facts else "LOCAL_RETRIEVAL"
    if facts and allow_ai is True:
        facts,status=_select(facts,os.environ if environ is None else environ,request)
    return {"status":status,"facts":facts,"fact_count":len(facts),
            "publication_status":"WITHHELD","production_ready":False,
            "trade_authority":False,"live_filing_reverified":False,
            "remaining_gates":["fresh independent filing retrieval","complete financial history",
                "technical and risk provenance","independent review"]}
