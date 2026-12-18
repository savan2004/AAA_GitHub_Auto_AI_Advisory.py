"""Offline MSK Asset Comparison v1. No provider, database, or Telegram calls.

Input is externally reconciled INR monthly observations, never generated data.
Evidence references are required but are not authenticated by this module.
Outputs are research calculations, NOT a publication or trading approval.
"""
from dataclasses import dataclass
from datetime import date
from math import isfinite
from urllib.parse import urlsplit

PERIODS = (1, 3, 5, 10)
GOLD_KINDS = ("physical_gold", "gold_etf", "gold_fof")


class ComparisonRefused(ValueError):
    pass


def _number(value, name, *, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ComparisonRefused(f"Invalid {name}")
    if not isfinite(value) or value < 0 or (positive and value == 0):
        raise ComparisonRefused(f"Invalid {name}")
    return float(value)


def _month(day):
    return day.year * 12 + day.month - 1


def _source(url):
    if not isinstance(url, str):
        raise ComparisonRefused("Missing evidence URL")
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError
        return parsed.hostname.lower()
    except ValueError as exc:
        raise ComparisonRefused("Invalid evidence URL") from exc


@dataclass(frozen=True)
class MonthlyObservation:
    day: date
    price_inr: float


@dataclass(frozen=True)
class Series:
    kind: str
    instrument: str
    basis: str
    source_url: str
    reconciliation_url: str
    observations: tuple
    # Fractions of cash spent or gross sale proceeds, not annual TER.
    # NAV-based returns already include fund expenses. Physical storage,
    # investor taxes and historical transaction charges are NOT inferred.
    entry_cost: float = 0.0
    exit_cost: float = 0.0


def _validate(series, as_of):
    if not isinstance(series, Series):
        raise ComparisonRefused("Invalid series")
    if series.kind not in GOLD_KINDS or not isinstance(series.instrument, str) or not series.instrument.strip():
        raise ComparisonRefused("Instrument identity missing")
    allowed = {
        "physical_gold": ("benchmark_inr",),
        "gold_etf": ("nav_inr_growth",),
        "gold_fof": ("direct_growth_nav_inr",),
    }
    if series.basis not in allowed[series.kind]:
        raise ComparisonRefused("Inconsistent return basis")
    primary = _source(series.source_url)
    secondary = _source(series.reconciliation_url)
    if primary == secondary:
        raise ComparisonRefused("Separate reconciliation source required")
    for cost in (series.entry_cost, series.exit_cost):
        if _number(cost, "cost") >= 1:
            raise ComparisonRefused("Cost must be below 100%")
    if not isinstance(series.observations, tuple) or len(series.observations) != 121:
        raise ComparisonRefused("Exactly 121 monthly observations required")
    for row in series.observations:
        if not isinstance(row, MonthlyObservation) or type(row.day) is not date:
            raise ComparisonRefused("Invalid observation date")
        _number(row.price_inr, "price", positive=True)
        if _month(row.day) >= _month(as_of):
            raise ComparisonRefused("Incomplete or future month")
    months = [_month(x.day) for x in series.observations]
    if months != list(range(_month(as_of) - 121, _month(as_of))):
        raise ComparisonRefused("Missing, duplicate, stale or unordered month")
    return tuple(row.day for row in series.observations)


def _xirr(flows):
    # Single positive terminal cash flow, earlier flows negative; unique root.
    origin = flows[0][0]
    years = [(d - origin).days / 365.0 for d, _ in flows]
    values = [v for _, v in flows]
    def npv(log_rate):
        from math import exp
        return sum(v * exp(-log_rate * t) for v, t in zip(values, years))
    lo, hi = -30.0, 30.0
    if not (npv(lo) > 0 > npv(hi)):
        raise ComparisonRefused("XIRR outside supported numeric range")
    for _ in range(100):
        mid = (lo + hi) / 2
        if npv(mid) > 0:
            lo = mid
        else:
            hi = mid
    from math import expm1
    return expm1((lo + hi) / 2)


def _metrics(series, years, capital, monthly):
    rows = series.observations[-(years * 12 + 1):]
    prices = [r.price_inr for r in rows]
    start, end = prices[0], prices[-1]
    elapsed = (rows[-1].day - rows[0].day).days / 365.2425
    multiplier = (1 - series.entry_cost) * (1 - series.exit_cost)
    gross = end / start
    net = gross * multiplier
    # SIP at each observed monthly date excluding terminal date, fractional units.
    units = sum(monthly * (1 - series.entry_cost) / p for p in prices[:-1])
    terminal = units * end * (1 - series.exit_cost)
    flows = [(r.day, -monthly) for r in rows[:-1]] + [(rows[-1].day, terminal)]
    peak, drawdown = start, 0.0
    for p in prices:
        peak = max(peak, p)
        drawdown = max(drawdown, 1 - p / peak)
    result = {
        "years": years, "start": rows[0].day.isoformat(), "end": rows[-1].day.isoformat(),
        "gross_cagr": gross ** (1 / elapsed) - 1,
        "cost_scenario_cagr": net ** (1 / elapsed) - 1,
        "gross_lump_sum_value": capital * gross,
        "cost_scenario_lump_sum_value": capital * net,
        "sip_contributed": monthly * years * 12,
        "sip_cost_scenario_value": terminal,
        "sip_cost_scenario_xirr": _xirr(flows),
        "monthly_observed_max_drawdown": drawdown,
    }
    if not all(isfinite(v) for v in result.values() if isinstance(v, (int, float))):
        raise ComparisonRefused("Non-finite result")
    return result


def compare_gold(series, *, as_of, capital=1_000_000, monthly=10_000):
    """Common-date historical calculations; no interpolated or synthetic prices.

    SIP budget is separate from lump-sum capital. Benchmark fractions and
    cost assumptions are hypothetical execution scenarios, not dealer quotes.
    Excludes tax, storage, bid/ask variation and whole-unit constraints.
    """
    if type(as_of) is not date:
        raise ComparisonRefused("Invalid as-of date")
    capital = _number(capital, "capital", positive=True)
    monthly = _number(monthly, "monthly contribution", positive=True)
    series = tuple(series)
    if len(series) != 3 or any(not isinstance(x, Series) for x in series):
        raise ComparisonRefused("Three distinct gold products required")
    if {s.kind for s in series} != set(GOLD_KINDS):
        raise ComparisonRefused("Three distinct gold products required")
    calendars = [_validate(s, as_of) for s in series]
    if not all(c == calendars[0] for c in calendars):
        raise ComparisonRefused("Observation dates must match across products")
    return {
        "category": "Asset Comparison", "as_of": as_of.isoformat(),
        "currency": "INR", "capital": capital, "monthly": monthly,
        "status": "calculated_unverified_inputs_not_for_release",
        "products": {s.kind: {
            "instrument": s.instrument, "basis": s.basis,
            "source_url": s.source_url, "reconciliation_url": s.reconciliation_url,
            "entry_cost": s.entry_cost, "exit_cost": s.exit_cost,
            "history": [_metrics(s, y, capital, monthly) for y in PERIODS],
        } for s in series},
    }


def strategy_builder(*, goal, fof_sip_available, etf_available, wants_demat):
    """Conditional product suitability, not performance-based ranking.
    Availability inputs are not independently verified here.
    """
    if goal not in ("monthly", "lump_sum", "physical_ownership"):
        raise ComparisonRefused("Unsupported objective")
    if any(type(v) is not bool for v in (fof_sip_available, etf_available, wants_demat)):
        raise ComparisonRefused("Availability must be explicit")
    if goal == "physical_ownership":
        preferred = "physical_gold"
    elif goal == "monthly" and fof_sip_available:
        preferred = "gold_fof"
    elif etf_available and wants_demat:
        preferred = "gold_etf"
    else:
        preferred = None
    return {"preferred": preferred, "status": "conditional_not_for_release",
            "reason": "Convenience and access, not guaranteed returns",
            "requires": ["verified current scheme eligibility", "expense and tax review",
                         "investor suitability", "independent evidence approval"]}
