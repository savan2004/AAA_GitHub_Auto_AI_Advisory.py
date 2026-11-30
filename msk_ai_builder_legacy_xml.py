"""Strict legacy Ind AS XBRL quarterly recovery; shadow research only.

Use original exchange bytes, not scraped third-party values. The public
taxonomy references distinguish OneD (quarter) from FourD (year-to-date).
Other taxonomies and historical ISIN changes remain withheld.
"""
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO
import json
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from msk_ai_builder_evidence import EvidenceError

XBRLI="http://www.xbrl.org/2003/instance"
ISO="http://www.xbrl.org/2003/iso4217"
MAX_BYTES=2_000_000
HOSTS=("nsearchives.nseindia.com","nsearchives.nseindia.in","archives.nseindia.com")
# The legacy ordinary-company format is distinct from banking/NBFC.
PATH=re.compile(r"/corporate/xbrl/INDAS_[0-9]+_[0-9]+_[0-9]{14}\.xml")
NBFC_PATH=re.compile(r"/corporate/xbrl/NBFC_INDAS_[0-9]+_[0-9]+_[0-9]{14}\.xml")
TAXONOMY=re.compile(r"https?://www\.bseindia\.com/xbrl/fin/[0-9]{4}-[0-9]{2}-[0-9]{2}/in-bse-fin")

def check_url(url):
    u=urlsplit(url) if isinstance(url,str) else None
    if not u or u.scheme!="https" or u.netloc not in HOSTS or u.query or u.fragment or not PATH.fullmatch(u.path):
        raise EvidenceError("LEGACY_XML_URL_OR_TAXONOMY")
    return url

def check_diagnostic_url(url):
    u=urlsplit(url) if isinstance(url,str) else None
    if (not u or u.scheme!="https" or u.netloc not in HOSTS or u.query or u.fragment
            or not (PATH.fullmatch(u.path) or NBFC_PATH.fullmatch(u.path))):
        raise EvidenceError("LEGACY_XML_URL_OR_TAXONOMY")
    return url


def download_xml(url):
    check_url(url)
    return _download_diagnostic_xml(url)


def _download_diagnostic_xml(url):
    import requests
    check_diagnostic_url(url)
    try:
        with requests.get(url,headers={"User-Agent":"Mozilla/5.0","Accept":"application/xml,text/xml"},
                          timeout=(4,10),stream=True,allow_redirects=False) as response:
            if response.status_code!=200 or response.url!=url:
                raise EvidenceError("LEGACY_XML_HTTP")
            if response.headers.get("Content-Type","").split(";")[0].strip().lower() not in ("application/xml","text/xml","application/octet-stream"):
                raise EvidenceError("LEGACY_XML_CONTENT_TYPE")
            body=bytearray()
            for chunk in response.iter_content(16384):
                body.extend(chunk)
                if len(body)>MAX_BYTES:
                    raise EvidenceError("LEGACY_XML_SIZE")
            return bytes(body)
    except EvidenceError:
        raise
    except (requests.RequestException,ValueError,TypeError) as exc:
        raise EvidenceError("LEGACY_XML_UNAVAILABLE") from exc

def schema_diagnostic(body, member, *, period_end):
    """Inspect original public XML schema without copying financial values.

    A diagnostic is never evidence approval. Limit bytes, reject DTDs, retain
    only bounded tag/context metadata and exact identity presence flags.
    """
    result = {"status": "LEGACY_SCHEMA_UNAVAILABLE", "publication_status": "WITHHELD"}
    if (not isinstance(body, bytes) or not 0 < len(body) <= MAX_BYTES or
            b"\x00" in body or b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper()):
        return result
    try:
        root = ET.fromstring(body)
        if root.tag != "{" + XBRLI + "}xbrl":
            return result
        facts = [n for n in root if n.get("contextRef") is not None]
        def local(node):
            return node.tag.rsplit("}", 1)[-1]
        def names(nodes):
            return sorted({local(n)[:100] for n in nodes})[:40]
        identity = [n for n in facts if re.search(r"isin|symbol|scrip|companyname|cin|lei|identifier", local(n), re.I)]
        exact_isin = [n for n in identity if not list(n) and (n.text or "").strip() == member.isin]
        exact_symbol = [n for n in identity if not list(n) and (n.text or "").strip() == member.symbol]
        contexts = root.findall("{" + XBRLI + "}context")
        result.update(status="LEGACY_SCHEMA_OBSERVED_ONLY", document_sha256=sha256(body).hexdigest(),
                      period=period_end.isoformat(), identity_fact_names=names(identity),
                      exact_isin_fact_names=names(exact_isin), exact_symbol_fact_names=names(exact_symbol),
                      context_ids=sorted({n.get("id","")[:80] for n in contexts})[:40],
                      namespaces=sorted({n.tag[1:].split("}",1)[0][:180] for n in facts if n.tag.startswith("{")})[:12],
                      revenue_profit_fact_names=names(n for n in facts if re.search(r"revenue|profit|interest|income",local(n),re.I)))
    except (ET.ParseError, ValueError, TypeError, AttributeError):
        pass
    return result


def extract_quarter(body, member, *, period_end, scope, disseminated_at, now):
    return _extract_quarter(body,member,period_end=period_end,scope=scope,
                            disseminated_at=disseminated_at,now=now)


def _extract_quarter(body, member, *, period_end, scope, disseminated_at, now,
                     exchange_identity_bound=False):
    if not isinstance(body,bytes) or not 0<len(body)<=MAX_BYTES or b"\x00" in body:
        raise EvidenceError("LEGACY_XML_SIZE_OR_ENCODING")
    if b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
        raise EvidenceError("LEGACY_XML_UNSAFE")
    if (type(period_end) is not date or period_end>=date(2025,3,31)
            or period_end.month not in (3,6,9,12)
            or scope not in ("standalone","consolidated")):
        raise EvidenceError("LEGACY_XML_PERIOD")
    if not isinstance(disseminated_at,datetime) or disseminated_at.utcoffset() is None or now.utcoffset() is None or disseminated_at>now:
        raise EvidenceError("LEGACY_XML_PUBLICATION")
    try:
        namespaces={}
        for _,(prefix,uri) in ET.iterparse(BytesIO(body),events=("start-ns",)):
            if prefix in namespaces and namespaces[prefix]!=uri:
                raise EvidenceError("LEGACY_XML_NAMESPACE")
            namespaces[prefix]=uri
        root=ET.fromstring(body)
    except ET.ParseError as exc:
        raise EvidenceError("LEGACY_XML_MALFORMED") from exc
    if root.tag!="{"+XBRLI+"}xbrl":
        raise EvidenceError("LEGACY_XML_ROOT")
    taxonomies={uri for uri in namespaces.values() if TAXONOMY.fullmatch(uri)}
    if len(taxonomies)!=1:
        raise EvidenceError("LEGACY_XML_TAXONOMY")
    ns=taxonomies.pop()
    def q(local):return "{"+ns+"}"+local
    def x(local):return "{"+XBRLI+"}"+local
    contexts=[n for n in root.findall(x("context")) if n.get("id")=="OneD"]
    if len(contexts)!=1:
        raise EvidenceError("LEGACY_XML_CONTEXT")
    ctx=contexts[0]
    if any(el.tag.split("}")[-1] in ("segment","scenario","explicitMember","typedMember") for el in ctx.iter()):
        raise EvidenceError("LEGACY_XML_DIMENSION")
    start=date(period_end.year,period_end.month-2,1)
    if (ctx.findtext(x("period")+"/"+x("startDate"))!=start.isoformat()
            or ctx.findtext(x("period")+"/"+x("endDate"))!=period_end.isoformat()):
        raise EvidenceError("LEGACY_XML_CONTEXT_DATE")
    def fact(name):
        nodes=[n for n in root.findall(q(name)) if n.get("contextRef")=="OneD"]
        if len(nodes)!=1 or list(nodes[0]) or not (nodes[0].text or "").strip():
            raise EvidenceError("LEGACY_XML_FIELD_"+name.upper())
        return nodes[0]
    def value(name):return fact(name).text.strip()
    if value("Symbol")!=member.symbol:
        raise EvidenceError("LEGACY_XML_IDENTITY")
    # Older taxonomies can place security identity in a separate context.
    # Only accept an exact ISIN fact attached to the SAME XBRL entity,
    # never infer it from the symbol, URL or numerical reconciliation.
    isin_nodes=root.findall(q("ISIN"))
    if not isin_nodes:
        # A genuine absence is different from a contradictory or unfamiliar ISIN fact.
        if any("isin" in n.tag.rsplit("}",1)[-1].lower() for n in root):
            raise EvidenceError("LEGACY_XML_ISIN_SCHEMA_UNSUPPORTED")
        if exchange_identity_bound is not True:
            raise EvidenceError("LEGACY_XML_ISIN_NOT_REPORTED")
    if any(list(n) or (n.text or "").strip()!=member.isin for n in isin_nodes):
        raise EvidenceError("LEGACY_XML_IDENTITY")
    if len({n.get("contextRef") for n in isin_nodes})!=len(isin_nodes):
        raise EvidenceError("LEGACY_XML_ISIN_AMBIGUOUS")
    def entity_key(context):
        entities=context.findall(x("entity"))
        if len(entities)!=1:
            return None
        identifiers=entities[0].findall(x("identifier"))
        if len(identifiers)!=1:
            return None
        identifier=identifiers[0]
        scheme=identifier.get("scheme")
        key=(identifier.text or "").strip()
        if not scheme or not key or list(identifier):
            return None
        if any(el.tag.split("}")[-1] in ("segment","scenario","explicitMember","typedMember") for el in context.iter()):
            return None
        return scheme,key
    external_isin_nodes = [n for n in isin_nodes if n.get("contextRef") != "OneD"]
    if external_isin_nodes:
        expected_entity=entity_key(ctx)
        if expected_entity is None:
            raise EvidenceError("LEGACY_XML_ISIN_CONTEXT_UNVERIFIED")
        for node in external_isin_nodes:
            linked=[c for c in root.findall(x("context")) if c.get("id")==node.get("contextRef")]
            if len(linked)!=1 or entity_key(linked[0])!=expected_entity:
                raise EvidenceError("LEGACY_XML_ISIN_CONTEXT_UNVERIFIED")
    if value("NatureOfReportStandaloneConsolidated").lower()!=scope:
        raise EvidenceError("LEGACY_XML_SCOPE")
    if (value("DateOfStartOfReportingPeriod")!=start.isoformat()
            or value("DateOfEndOfReportingPeriod")!=period_end.isoformat()):
        raise EvidenceError("LEGACY_XML_PERIOD")
    if value("DescriptionOfPresentationCurrency")!="INR":
        raise EvidenceError("LEGACY_XML_CURRENCY")
    if value("WhetherResultsAreAuditedOrUnaudited") not in ("Audited","Unaudited"):
        raise EvidenceError("LEGACY_XML_AUDIT")
    try:
        board=date.fromisoformat(value("DateOfBoardMeetingWhenFinancialResultsWereApproved"))
    except ValueError as exc:
        raise EvidenceError("LEGACY_XML_PUBLICATION") from exc
    if not period_end<=board<=disseminated_at.date():
        raise EvidenceError("LEGACY_XML_PUBLICATION")
    def amount(name):
        node=fact(name)
        units=[n for n in root.findall(x("unit")) if n.get("id")==node.get("unitRef")]
        if len(units)!=1 or len(units[0])!=1 or units[0][0].tag!=x("measure"):
            raise EvidenceError("LEGACY_XML_UNIT")
        measure=(units[0][0].text or "").strip().split(":")
        if len(measure)!=2 or namespaces.get(measure[0])!=ISO or measure[1]!="INR":
            raise EvidenceError("LEGACY_XML_UNIT")
        raw=node.text.strip()
        if not re.fullmatch(r"-?[0-9]{1,22}(?:\.[0-9]{1,8})?",raw):
            raise EvidenceError("LEGACY_XML_AMOUNT")
        try:
            result=Decimal(raw)/Decimal(10000000)
        except InvalidOperation as exc:
            raise EvidenceError("LEGACY_XML_AMOUNT") from exc
        return result
    revenue=amount("RevenueFromOperations")
    profit=amount("ProfitLossForPeriod")
    if revenue<=0:
        raise EvidenceError("LEGACY_XML_AMOUNT")
    return revenue,profit

# Reviewed issuer disclosure: SGX-filed consolidated Dec 2024 results,
# revenue from operations 243865 crore and separately disclosed excise 3879 crore.
# The adjustment is bound to the original NSE XML receipt and exact issuer,
# scope, period and gross revenue; no inference from a numerical difference.
_REVIEWED_EXCISE = {
    ("RELIANCE", "INE002A01018", date(2024,12,31), "consolidated",
     "45e06a7ef567ffd564e2234cbe97293407fa7f6dcd4db568c7f25fd44ec492bc",
     "https://nsearchives.nseindia.in/corporate/xbrl/INDAS_117297_1348248_16012025081520.xml"):
    (Decimal("243865"), Decimal("3879"),
     "https://links.sgx.com/FileOpen/SE_Financial%20Results.ashx?App=Announcement&FileID=830726"),
}

def _reviewed_excise_basis(member, period_end, scope, digest, url, revenue):
    record = _REVIEWED_EXCISE.get((member.symbol, member.isin, period_end, scope, digest, url))
    if record is None or revenue != record[0]:
        return None
    return record[1], record[2]


# Human-readable review receipts for immutable historic filings. The alternate
# provider's exact line items are recorded, not inferred from a difference.
# Keep the original secondary discrepancy visible and block publication.
_REVIEWED_ALTERNATE = {
    ("BSE","INE118H01025",date(2024,12,31),"consolidated",
     "154ee0312f74186576d8fd82a7d8c2d9041255e800dfff3a2ec87a6337d09b87",
     "https://nsearchives.nseindia.in/corporate/xbrl/INDAS_118932_1373545_06022025065508.xml"):
    ("768","219","773.54","218.59","773.54","198.73","19.86",
     "https://nsearchives.nseindia.com/corporate/BSE_06022025185031_NSEIntimationIntegratedfiling.pdf",
     4,"https://www.moneycontrol.com/news/business/earnings/bse-limited-consolidated-december-2024-net-sales-at-rs-831-74-crore-up-95-2-y-o-y-12933233.html",
     "Dion Global: net sales; profit before minority plus share of associates"),
    ("COFORGE","INE591G01017",date(2024,12,31),"consolidated",
     "e533631afd60fee0f1b24e09959218b9606b6ddf8145d33c86402d4007dfec84",
     "https://nsearchives.nseindia.in/corporate/xbrl/INDAS_117559_1359616_23012025064350.xml"):
    ("3258","256","3318.20","255.90","3318.20","255.90","0",
     "https://www.coforge.com/hubfs/Intimation-of-Integrated-Filing-of-Financials.pdf",
     5,"https://www.moneycontrol.com/news/business/earnings/coforge-ltd-consolidated-december-2024-net-sales-at-rs-3-318-20-crore-up-42-82-y-o-y-12918670.html/amp",
     "Dion Global: operating revenue; total period profit before minority"),
    ("KALYANKJIL","INE303R01014",date(2024,12,31),"consolidated",
     "164587c8f8be7a4af824a1d860d6176a94fabf324f28848fdff7c491dc169e32",
     "https://nsearchives.nseindia.in/corporate/xbrl/INDAS_118269_1367079_31012025024029.xml"):
    ("7278","219","7286.884","218.681","7286.88","218.68","0",
     "https://nsearchives.nseindia.com/corporate/OutcomeofBoard_30012025173132.pdf",
     11,"https://www.moneycontrol.com/news/business/earnings/kalyan-jeweller-consolidated-december-2024-net-sales-at-rs-7-286-88-crore-up-39-51-y-o-y-12925467.html",
     "Dion Global: net sales; net profit for period before minority"),
}

def _reviewed_alternate(member, period_end, scope, digest, url, revenue, profit, original_revenue, original_profit):
    record=_REVIEWED_ALTERNATE.get((member.symbol,member.isin,period_end,scope,digest,url))
    if record is None:
        return None
    old_rev,old_pat,issuer_rev,issuer_pat,alt_rev,alt_base,associates,pdf,page,secondary,basis=record
    if (original_revenue,original_profit,revenue,profit)!=tuple(map(Decimal,(old_rev,old_pat,issuer_rev,issuer_pat))):
        return None
    alternate_revenue=Decimal(alt_rev)
    alternate_profit=Decimal(alt_base)+Decimal(associates)
    # The source reports two decimal places; require agreement at that precision.
    if abs(revenue-alternate_revenue)>Decimal("0.005") or abs(profit-alternate_profit)>Decimal("0.005"):
        return None
    return {"status":"REVIEWED_ALTERNATE_SOURCE_MATCH_ONLY",
            "original_secondary_discrepancy":True,
            "alternate_revenue_cr":str(alternate_revenue),
            "alternate_profit_cr":str(alternate_profit),
            "alternate_profit_base_cr":alt_base,"alternate_associates_cr":associates,
            "alternate_source_url":secondary,"alternate_basis":basis,
            "issuer_signed_statement_url":pdf,"issuer_statement_page":page,
            "source_review_mode":"STATIC_HISTORICAL_REVIEW_NOT_LIVE_PROVIDER",
            "publication_status":"WITHHELD"}

def verify_legacy_quarter(member,evidence,*,period_end,discovery,download=download_xml,clock=lambda:datetime.now(timezone.utc),audit=None,exchange_listing=None,diagnostic_download=None):
    if (not isinstance(discovery,dict) or discovery.get("status")!="LEGACY_REFERENCES_DISCOVERED_ONLY"
            or (discovery.get("symbol"),discovery.get("isin"),discovery.get("period"),discovery.get("scope"),discovery.get("publication_status"))
            !=(member.symbol,member.isin,period_end.isoformat(),evidence.scope,"WITHHELD")):
        raise EvidenceError("LEGACY_XML_REFERENCE_IDENTITY")
    refs=discovery.get("references")
    if not isinstance(refs,list) or len(refs)!=1:
        raise EvidenceError("LEGACY_XML_REFERENCE_AMBIGUOUS")
    candidate=refs[0].get("url")
    nbfc=False
    try:
        url=check_url(candidate)
    except EvidenceError:
        # The observed NBFC filings use the same reviewed BSE financial
        # namespace and OneD facts. Enable only this exact filename family,
        # with an independent repeat listing and the original strict parser.
        # No substitute income/profit definitions or tolerance adjustments.
        if callable(exchange_listing) and callable(diagnostic_download):
            check_diagnostic_url(candidate)
            if NBFC_PATH.fullmatch(urlsplit(candidate).path):
                from msk_ai_builder_discovery import parse_legacy_listing
                checked=parse_legacy_listing(exchange_listing(member.symbol),member=member,
                    period_end=period_end,scope=evidence.scope,now=clock())
                if checked!=discovery:
                    raise EvidenceError("LEGACY_XML_EXCHANGE_REFERENCE_CHANGED")
                nbfc=True
                url=candidate
        if not nbfc:
            # Unknown taxonomy is never accepted. Inspect exact official NBFC
            # reference only, after the discovery identity checks above.
            if audit is not None and callable(diagnostic_download):
                try:
                    check_diagnostic_url(candidate)
                    if NBFC_PATH.fullmatch(urlsplit(candidate).path):
                        audit(schema_diagnostic(diagnostic_download(candidate),member,period_end=period_end))
                except (EvidenceError,ValueError,TypeError):
                    pass
            raise
    periods=[p for p in evidence.quarterly[:-1] if p.end==period_end]
    if len(periods)!=1 or evidence.symbol!=member.symbol or not 0<=(clock()-evidence.retrieved_at).total_seconds()<=86400:
        raise EvidenceError("LEGACY_XML_SECONDARY_INVALID")
    body=diagnostic_download(url) if nbfc else download(url)
    identity_basis="XML_ISIN_FACT"
    metadata_digest=None
    args=dict(period_end=period_end,scope=evidence.scope,
              disseminated_at=datetime.fromisoformat(refs[0]["disseminated_at"]),now=clock())
    try:
        try:
            revenue,profit=extract_quarter(body,member,**args)
        except EvidenceError as exc:
            if str(exc)!="LEGACY_XML_ISIN_NOT_REPORTED" or not callable(exchange_listing):
                raise
            # An explicit shadow adapter must retrieve the original exchange
            # listing AGAIN. The exact document, timestamp, symbol, ISIN,
            # period and reporting basis must all reconcile. No aliasing.
            from msk_ai_builder_discovery import parse_legacy_listing, LEGACY_ENDPOINT
            raw_listing=exchange_listing(member.symbol)
            checked=parse_legacy_listing(raw_listing,member=member,period_end=period_end,
                                         scope=evidence.scope,now=clock())
            if checked!=discovery:
                raise EvidenceError("LEGACY_XML_EXCHANGE_REFERENCE_CHANGED")
            metadata_digest=sha256(json.dumps(raw_listing,sort_keys=True,separators=(",",":"),
                                              ensure_ascii=True).encode()).hexdigest()
            revenue,profit=_extract_quarter(body,member,**args,exchange_identity_bound=True)
            identity_basis="EXACT_NSE_METADATA_DOCUMENT_LINK"
    except EvidenceError:
        if audit is not None:
            audit(schema_diagnostic(body,member,period_end=period_end))
        raise
    expected=periods[0]
    comparable_revenue=revenue
    excise=None
    excise_source=None
    if abs(revenue-Decimal(str(expected.revenue_cr)))>Decimal("0.51"):
        reviewed=_reviewed_excise_basis(member,period_end,evidence.scope,sha256(body).hexdigest(),url,revenue)
        if reviewed is not None:
            excise,excise_source=reviewed
            comparable_revenue=revenue-excise
    alternate=None
    mismatch=(abs(comparable_revenue-Decimal(str(expected.revenue_cr)))>Decimal("0.51")
              or abs(profit-Decimal(str(expected.profit_cr)))>Decimal("0.51"))
    if mismatch and excise is None:
        alternate=_reviewed_alternate(member,period_end,evidence.scope,sha256(body).hexdigest(),
            url,revenue,profit,Decimal(str(expected.revenue_cr)),Decimal(str(expected.profit_cr)))
    if mismatch and alternate is None:
        if audit is not None:
            audit({"status":"LEGACY_NUMERIC_MISMATCH_OBSERVED_ONLY","symbol":member.symbol,
                   "period":period_end.isoformat(),"scope":evidence.scope,"publication_status":"WITHHELD",
                   "document_sha256":sha256(body).hexdigest(),"filing_url":url,
                   "issuer_revenue_cr":str(revenue),"issuer_profit_cr":str(profit),
                   "secondary_revenue_cr":str(expected.revenue_cr),"secondary_profit_cr":str(expected.profit_cr),
                   "identity_basis":identity_basis})
        raise EvidenceError("LEGACY_XML_VALUE_MISMATCH")
    return {"status":"HISTORICAL_QUARTER_MATCHED_ONLY","symbol":member.symbol,"isin":member.isin,
            "period":period_end.isoformat(),"scope":evidence.scope,"document_sha256":sha256(body).hexdigest(),
            "filing_url":url,"issuer_revenue_cr":str(revenue),"issuer_profit_cr":str(profit),
            "secondary_revenue_cr":str(expected.revenue_cr),"secondary_profit_cr":str(expected.profit_cr),
            "reconciled_comparable_revenue_cr":str(comparable_revenue),
            "disclosed_excise_cr":str(excise) if excise is not None else None,
            "excise_disclosure_source":excise_source,
            "revenue_comparison_basis":"NET_OF_REVIEWED_ISSUER_EXCISE" if excise is not None else "ISSUER_REVENUE_FROM_OPERATIONS",
            "alternate_source_review":alternate,
            "original_secondary_discrepancy":mismatch,
            "source_format":"legacy_nbfc_indas_xml_OneD" if nbfc else "legacy_indas_xml_OneD","publication_status":"WITHHELD",
            "identity_basis":identity_basis,"exchange_listing_sha256":metadata_digest,
            "exchange_listing_source":LEGACY_ENDPOINT if metadata_digest else None,
            "limitation":"Legacy quarterly numeric reconciliation only; not full financial or release approval."}
