"""Shared MSK shadow consumer boundary for exact completed-session daily bars.

No customer holdings, Telegram, live consumer imports, or production release.
All products read the same immutable evidence bundle. A missing/conflicting
field withholds the entire bar. An accepted bar is not a trade signal.
"""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import sqlite3
from msk_central_data_v4 import Dataset
from msk_central_evidence_v4 import EvidenceKey, Resolution, valid_receipt

FIELDS = ("open", "high", "low", "close", "volume")
PRODUCTS = frozenset(("doctor", "builder", "research_pdf", "smart_chart",
                      "top5", "stocks_buzz", "scanner", "market_health"))
MAX_SYMBOLS_PER_READ = 10


def daily_keys(symbol, isin, session):
    return tuple(EvidenceKey(symbol, Dataset.DAILY_OHLCV, field, session, "raw",
                             "SHARES" if field == "volume" else "INR",
                             session, isin) for field in FIELDS)


@dataclass(frozen=True)
class DailyBar:
    symbol: str
    isin: str
    session: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    document_sha256: str
    source_url: str


@dataclass(frozen=True)
class ConsumerResult:
    status: str
    bar: DailyBar | None = None
    gaps: tuple[str, ...] = ()


def _assemble(keys, results, as_of):
    gaps = tuple(k.field + ":" + getattr(results.get(k), "status", "withheld_missing")
                 for k in keys if not isinstance(results.get(k), Resolution)
                 or results[k].status != "verified")
    if gaps:
        return ConsumerResult("withheld_incomplete", gaps=gaps)
    common = None
    values = []
    for key in keys:
        receipts = results[key].receipts
        if not receipts or not all(valid_receipt(r, key, as_of) for r in receipts):
            return ConsumerResult("withheld_invalid_receipt")
        amounts = {r.value for r in receipts}
        if len(amounts) != 1:
            return ConsumerResult("withheld_conflict")
        values.append(next(iter(amounts)))
        # A complete row must be proven by the SAME document and row locator.
        origins = {(r.source_url, r.document_sha256, r.locator, r.published)
                   for r in receipts}
        common = origins if common is None else common & origins
    if not common:
        return ConsumerResult("withheld_mixed_evidence")
    o,h,l,c,v = values
    if min(o,h,l,c) <= 0 or h < max(o,l,c) or l > min(o,h,c) or v < 0 or v != v.to_integral_value():
        return ConsumerResult("withheld_invalid_ohlcv")
    url,digest,_,_ = sorted(common)[0]
    key = keys[0]
    return ConsumerResult("verified_shadow_bar", DailyBar(key.symbol,key.isin,key.period_end,o,h,l,c,int(v),digest,url))


class DailyConsumer:
    """Explicitly scoped, read-only access for each MSK product in shadow QA.

    The caller supplies the admitted exchange identity map and reviewed
    completed-session calendar. No AI guesses, fallback date or implicit
    revision. Caller-owned verifier must check original source bytes.
    """
    def __init__(self, store, *, identities, verify, completed_session):
        self.store = store
        self.identities = dict(identities)
        self.verify = verify
        self.completed_session = completed_session
        if len(self.identities) > 700 or len(set(self.identities.values())) != len(self.identities):
            raise ValueError("invalid admitted identities")
        if not callable(verify) or not callable(completed_session):
            raise ValueError("trusted verifier and calendar required")

    def read(self, product, symbols, *, session, as_of, revision):
        from itertools import islice
        if product not in PRODUCTS or type(session) is not date or type(as_of) is not date:
            raise ValueError("explicit MSK product and session required")
        symbols = tuple(islice(symbols, MAX_SYMBOLS_PER_READ + 1))
        if not 1 <= len(symbols) <= MAX_SYMBOLS_PER_READ or len(set(symbols)) != len(symbols):
            raise ValueError("unique bounded symbol request required")
        if any(s not in self.identities for s in symbols):
            raise ValueError("unadmitted security")
        try:
            completed = self.completed_session(session) is True
        except Exception:
            completed = False
        if session > as_of or not completed:
            return {s: ConsumerResult("withheld_uncompleted_session") for s in symbols}
        groups = {s: daily_keys(s,self.identities[s],session) for s in symbols}
        try:
            results = self.store.load_many((k for group in groups.values() for k in group),
                                           revision,as_of=as_of,verify=self.verify)
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            return {s: ConsumerResult("withheld_store_failure") for s in symbols}
        return {s:_assemble(keys,results,as_of) for s,keys in groups.items()}
