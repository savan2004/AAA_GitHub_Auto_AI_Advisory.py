"""MSK Asset Comparison Phase 1: HDFC gold pilot evidence ingestion.

Offline ingestion of saved official exports. No network or trust in caller URL
alone. Reconciliation is numerical, not authentication of supplied documents.
Never authorizes publication. No artificial recovery or interpolation.
"""
import csv
import hashlib
import io
from calendar import monthrange
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from math import isfinite
from msk_asset_comparison import (ComparisonRefused, MonthlyObservation, Series,
                                  compare_gold, strategy_builder, _month, _source)

AMFI = "https://www.amfiindia.com/net-asset-value/nav-download"
AMC = "https://www.hdfcfund.com/nav-and-idcw"
GOLD = "https://www.gold.org/goldhub/data/gold-prices"
SPLIT_NOTICE = ("https://files.hdfcfund.com/s3fs-public/2021-02/"
                "1805%20-%20Notice%20-%20Change%20in%20Face%20Value%20-%20HDFC%20ETF%20Schemes.pdf")
TAX_SOURCE = "https://www.amfiindia.com/investor/knowledge-center-info?zoneName=TaxRegimeForMutualFunds"
SCHEMES = {
    "gold_etf": ("113049", "HDFC Gold ETF", "nav_inr_growth"),
    "gold_fof": ("119132", "HDFC Gold ETF Fund of Fund Direct Growth", "direct_growth_nav_inr"),
    "physical_gold": ("gold_inr_10g", "Gold benchmark INR/10g", "benchmark_inr"),
}
# Monthly observation in February 2021 is selected near month-end, AFTER
# the Feb 19 record date. Earlier months use pre-split NAV if the export is raw.
SPLIT_MONTH = 2021 * 12 + 1


def _fail(message):
    raise ComparisonRefused(message)


def _price(value):
    try:
        n = Decimal(value.strip())
        if not n.is_finite() or n <= 0:
            _fail("Nonpositive/nonfinite price")
        return n
    except (InvalidOperation, AttributeError) as exc:
        raise ComparisonRefused("Invalid numeric price") from exc


def _put(rows, day, price):
    if day in rows and rows[day] != price:
        _fail("Conflicting duplicate date")
    rows[day] = price


def parse_amfi(raw, kind):
    """AMFI semicolon export: only exact scheme code, date and positive NAV.
    Older/newer scheme names are not used as the primary key.
    Accepts concatenated <=90-day exports with repeated headers.
    """
    if kind not in ("gold_etf", "gold_fof"):
        _fail("Unsupported AMFI scheme")
    rows = {}
    code = SCHEMES[kind][0]
    for line in raw.splitlines():
        fields = [v.strip() for v in line.split(";")]
        if fields[0].lstrip("\ufeff") != code:
            continue
        if len(fields) != 6:
            _fail("Malformed selected AMFI row")
        try:
            day = datetime.strptime(fields[5], "%d-%b-%Y").date()
        except ValueError as exc:
            raise ComparisonRefused("Invalid AMFI date") from exc
        _put(rows, day, _price(fields[4]))
    if not rows:
        _fail("Selected AMFI scheme absent")
    return rows


def parse_evidence_csv(raw, kind):
    """Canonical adapter contract: instrument_id,date,price_inr.
    Gold benchmark must be INR per 10g, not USD or monthly average.
    Keep original provider exports separately for independent audit.
    """
    if kind not in SCHEMES:
        _fail("Unknown product")
    rows = {}
    reader = csv.DictReader(io.StringIO(raw.lstrip("\ufeff")))
    if reader.fieldnames != ["instrument_id", "date", "price_inr"]:
        _fail("Unexpected CSV schema")
    for row in reader:
        if None in row or row["instrument_id"] != SCHEMES[kind][0]:
            _fail("Instrument identity mismatch")
        try:
            day = date.fromisoformat(row["date"])
        except (ValueError, TypeError) as exc:
            raise ComparisonRefused("Invalid evidence date") from exc
        _put(rows, day, _price(row["price_inr"]))
    if not rows:
        _fail("Empty price series")
    return rows


def normalize(kind, rows, unit_basis):
    """Explicit raw or adjusted basis; never guess a split from price changes."""
    if kind == "gold_etf":
        if unit_basis not in ("raw_pre2021_split", "already_adjusted"):
            _fail("ETF split treatment required")
        if unit_basis == "raw_pre2021_split":
            # Record-day data are not safely interpretable without the actual
            # publication convention; exclude the transition window entirely.
            return {d: p / Decimal(100) if d < date(2021, 2, 19) else p
                    for d, p in rows.items()
                    if not date(2021, 2, 19) <= d <= date(2021, 2, 22)}
    elif unit_basis != "unchanged":
        _fail("Unexpected unit adjustment")
    return rows.copy()


def reconcile_gold(evidence, *, as_of, capital=1_000_000, monthly=10_000):
    """Three pairs of raw export strings; source provenance remains unverified.

    Each pair contains primary/secondary raw text, format ('amfi' or 'csv'),
    unit basis and HTTPS source URL. Select the latest common near-month-end
    session from all six exports, reconcile every observation to 0.05%.
    Returns calculation + audit digest; blocked on absent/conflicting rows.
    """
    if type(as_of) is not date or set(evidence) != set(SCHEMES):
        _fail("Three products and as-of date required")
    data, audit = {}, {}
    for kind, pair in evidence.items():
        if set(pair) != {"primary", "secondary", "entry_cost", "exit_cost"}:
            _fail("Incomplete evidence pair")
        sources = []
        for label in ("primary", "secondary"):
            e = pair[label]
            if set(e) != {"text", "format", "unit_basis", "url"}:
                _fail("Incomplete source record")
            host = _source(e["url"])
            if not isinstance(e["text"], str) or len(e["text"]) > 12_000_000:
                _fail("Invalid evidence payload")
            if e["format"] == "amfi":
                if host != "amfiindia.com" and not host.endswith(".amfiindia.com"):
                    _fail("AMFI format requires AMFI provenance")
                rows = parse_amfi(e["text"], kind)
            elif e["format"] == "csv":
                rows = parse_evidence_csv(e["text"], kind)
            else:
                _fail("Unknown source format")
            rows = normalize(kind, rows, e["unit_basis"])
            sources.append(rows)
            audit.setdefault(kind, {})[label] = {
                "url": e["url"], "sha256": hashlib.sha256(e["text"].encode()).hexdigest(),
                "row_count": len(rows), "unit_basis": e["unit_basis"],
            }
        if _source(pair["primary"]["url"]) == _source(pair["secondary"]["url"]):
            _fail("Separate source host required")
        data[kind] = sources
    common = set.intersection(*(set(rows) for sources in data.values() for rows in sources))
    by_month = {}
    for day in common:
        if _month(day) < _month(as_of):
            by_month[_month(day)] = max(day, by_month.get(_month(day), day))
    result = []
    for kind, pair in evidence.items():
        rows = []
        for m in range(_month(as_of)-121, _month(as_of)):
            day = by_month.get(m)
            if day is None or monthrange(day.year, day.month)[1] - day.day > 7:
                _fail("Missing near-month-end common date")
            a, b = (s[day] for s in data[kind])
            if abs(a-b)/max(a,b) > Decimal("0.0005"):
                _fail(f"Source price mismatch: {kind} {day}")
            rows.append(MonthlyObservation(day, float(a)))
        # Detect possible missed split, mixed units, or source corruption.
        # Do not repair large jumps automatically.
        if any(not 0.5 <= b.price_inr/a.price_inr <= 2
               for a,b in zip(rows,rows[1:])):
            _fail("Implausible monthly change; investigate unit history")
        code, name, basis = SCHEMES[kind]
        result.append(Series(kind, name, basis, pair["primary"]["url"],
                             pair["secondary"]["url"], tuple(rows),
                             pair["entry_cost"], pair["exit_cost"]))
    out = compare_gold(result, as_of=as_of, capital=capital, monthly=monthly)
    out["evidence"] = audit
    out["status"] = "numerically_reconciled_source_authentication_pending"
    out["release_allowed"] = False
    return out


def tax_reference(kind, *, as_of):
    """FY26-27 broad resident-individual reference, NOT lot-level tax advice.
    Never reuse this time-bounded reference as a future tax rule.
    """
    if kind not in SCHEMES or type(as_of) is not date:
        _fail("Unknown tax instrument/date")
    if not date(2026,4,1) <= as_of <= date(2027,3,31):
        _fail("Tax reference expired or out of scope")
    return {"long_term_holding_months_strictly_more_than": 12 if kind == "gold_etf" else 24,
            "long_term_base_rate": 0.125, "short_term": "applicable slab rate",
            "source": TAX_SOURCE, "status": "reference_only_requires_current_legal_review",
            "exclusions": "cess, surcharge, exemptions, losses, special cases, future changes"}


def expert_and_strategy(report, *, as_of, goal, fof_sip_available, etf_available,
                        wants_demat, eligibility_evidence):
    """Distinct evidence/risk review and objective-fit decision. No release."""
    if report.get("status") != "numerically_reconciled_source_authentication_pending":
        _fail("Numerical reconciliation required")
    if report.get("as_of") != as_of.isoformat() or set(report.get("products", {})) != set(SCHEMES):
        _fail("Stale or incomplete research")
    _source(eligibility_evidence)
    assessment = {}
    for kind, p in report["products"].items():
        history = p["history"][-1]
        assessment[kind] = {
            "cagr": history["gross_cagr"],
            "sip_xirr": history["sip_cost_scenario_xirr"],
            "monthly_drawdown": history["monthly_observed_max_drawdown"],
            "tax": tax_reference(kind, as_of=as_of),
            "risk": {"physical_gold": "purity, custody, spreads; benchmark not actual bars",
                     "gold_etf": "tracking, demat, exchange liquidity and execution",
                     "gold_fof": "underlying ETF and fund costs, scheme restrictions"}[kind],
        }
    plan = strategy_builder(goal=goal, fof_sip_available=fof_sip_available,
                            etf_available=etf_available, wants_demat=wants_demat)
    # Existing objective-fit recommendation is explicitly conditional.
    plan["eligibility_evidence"] = eligibility_evidence
    plan["capital_scope"] = "gold allocation only; SIP and lump sum are separate alternatives"
    return {"expert_advisory": assessment, "strategy_builder": plan,
            "status": "private_draft_pending_independent_source_and_eligibility_review",
            "release_allowed": False}
