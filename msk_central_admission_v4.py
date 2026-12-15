"""Persistent MSK public stock admission, explicit construction, default OFF.

A fixed independently sourced 500-core roster and at most 200 extra equities
share one PostgreSQL quota. Existing admissions never silently expire or
change ISIN. Roster/corporate-action revisions require reviewed migration.
No portfolio/customer data, collection scheduler or production flag changes.
"""
import json
import re
from datetime import datetime, timezone
from msk_central_data_v4 import CORE_LIMIT, TOTAL_LIMIT, normalize_symbol
from scripts.msk_central_500_evidence import SYMBOL, ISIN, ROSTERS, fetch
from msk_central_security_master_v4 import SOURCES

TABLE="public.msk_v4_stock_admission"
META="public.msk_v4_stock_admission_meta"
LOCK=40701053


def _digest(value):
    return isinstance(value,str) and re.fullmatch(r"[0-9a-f]{64}",value) is not None


def _identity(symbol,isin):
    return (isinstance(symbol,str) and SYMBOL.fullmatch(symbol) is not None
            and normalize_symbol(symbol)==symbol
            and isinstance(isin,str) and ISIN.fullmatch(isin) is not None)


class AdmissionStore:
    def __init__(self,connect):
        if not callable(connect):
            raise ValueError("explicit public MSK connection required")
        self.connect=connect

    def initialize(self):
        with self.connect() as db:
            db.execute("SET LOCAL statement_timeout = '10000ms'")
            db.execute(f"""CREATE TABLE IF NOT EXISTS {META} (
                singleton BOOLEAN PRIMARY KEY CHECK(singleton),
                receipt JSONB NOT NULL)""")
            db.execute(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
                slot SMALLINT PRIMARY KEY CHECK(slot BETWEEN 1 AND {TOTAL_LIMIT}),
                symbol VARCHAR(30) NOT NULL UNIQUE,
                isin CHAR(12) NOT NULL UNIQUE,
                evidence JSONB NOT NULL)""")

    @staticmethod
    def _lock(db):
        db.execute("SET LOCAL statement_timeout = '10000ms'")
        db.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))

    def _seed(self, identities, receipt):
        # Internal transaction boundary. Public callers must use seed_official_core.
        identities=dict(identities)
        if (len(identities)!=CORE_LIMIT or len(set(identities.values()))!=CORE_LIMIT
                or not all(_identity(s,i) for s,i in identities.items())):
            raise ValueError("exact unique 500-core identities required")
        if (not isinstance(receipt,dict) or not _digest(receipt.get("sha256"))
                or receipt.get("source_url") not in ROSTERS
                or receipt.get("regular_core_count")!=CORE_LIMIT
                or receipt.get("official_roster_count") not in (500,501)):
            raise ValueError("official core receipt required")
        overflow=receipt.get("overflow_not_collected")
        if (not isinstance(overflow,dict) or len(overflow)!=receipt["official_roster_count"]-CORE_LIMIT
                or set(overflow)&set(identities)
                or set(overflow.values())&set(identities.values())
                or not all(_identity(s,i) for s,i in overflow.items())):
            raise ValueError("official transitional overflow must be disclosed")
        evidence=json.dumps({"source_url":receipt["source_url"],"sha256":receipt["sha256"]},
                            separators=(",",":"))
        with self.connect() as db:
            self._lock(db)
            rows=db.execute(f"SELECT slot,symbol,isin FROM {TABLE} ORDER BY slot").fetchall()
            meta=db.execute(f"SELECT receipt FROM {META} WHERE singleton=TRUE").fetchone()
            if rows or meta:
                current={r[1]:str(r[2]).strip() for r in rows if r[0]<=CORE_LIMIT}
                if (meta and current==identities
                        and [r[0] for r in rows]==list(range(1,len(rows)+1))):
                    return "reused"
                raise ValueError("existing core differs; reviewed roster migration required")
            db.execute(f"INSERT INTO {META}(singleton,receipt) VALUES(TRUE,%s::jsonb)",
                       (json.dumps(receipt,sort_keys=True),))
            with db.cursor() as cur:
                cur.executemany(f"INSERT INTO {TABLE}(slot,symbol,isin,evidence) VALUES(%s,%s,%s,%s::jsonb)",
                    [(slot,s,i,evidence) for slot,(s,i) in enumerate(identities.items(),1)])
        return "stored"

    def seed_official_core(self, *, get=fetch):
        """Reuse the reviewed official component/500 selection and overflow policy."""
        from scripts.msk_central_500_pilot import load_membership
        identities,receipt=load_membership(get=get)
        return self._seed(identities,receipt)

    def _admit(self,symbol,isin,receipt):
        # Internal boundary: public wrapper independently parses official security master.
        if (not _identity(symbol,isin) or not isinstance(receipt,dict)
                or receipt.get("source_url") not in SOURCES
                or not _digest(receipt.get("sha256"))):
            raise ValueError("exact official extra identity required")
        stamp=datetime.fromisoformat(receipt["retrieved_at"])
        if stamp.tzinfo is None:
            raise ValueError("timestamped source receipt required")
        with self.connect() as db:
            self._lock(db)
            slots=[r[0] for r in db.execute(f"SELECT slot FROM {TABLE} ORDER BY slot").fetchall()]
            if (len(slots)<CORE_LIMIT or slots!=list(range(1,len(slots)+1))
                    or not db.execute(f"SELECT 1 FROM {META} WHERE singleton=TRUE").fetchone()):
                raise ValueError("official core must be seeded first")
            existing=db.execute(f"SELECT symbol,isin FROM {TABLE} WHERE symbol=%s OR isin=%s",
                               (symbol,isin)).fetchall()
            if existing:
                if len(existing)==1 and existing[0][0]==symbol and str(existing[0][1]).strip()==isin:
                    return "reused"
                return "withheld_identity_conflict"
            if len(slots)>=TOTAL_LIMIT:
                return "withheld_capacity"
            db.execute(f"INSERT INTO {TABLE}(slot,symbol,isin,evidence) VALUES(%s,%s,%s,%s::jsonb)",
                       (len(slots)+1,symbol,isin,json.dumps(receipt,sort_keys=True)))
            return "stored"

    def admit_requested_public_equity(self,symbol,*,get=fetch,now=None):
        """One explicitly requested public EQ symbol, never holdings-derived admission."""
        from msk_central_security_master_v4 import load_master
        symbol=normalize_symbol(symbol)
        stamp=now or datetime.now(timezone.utc)
        if stamp.tzinfo is None:
            raise ValueError("timezone-aware retrieval time required")
        rows,receipt=load_master(fetch=get,now=stamp)
        value=rows.get(symbol)
        if not value or value[1]>stamp.date():
            return "withheld_unverified_identity"
        return self._admit(symbol,value[0],receipt)

    def admit_requested_public_equities(self, symbols, *, get=fetch, now=None):
        """Use one official security-master receipt for a bounded public batch."""
        from msk_central_security_master_v4 import load_master
        requested = tuple(dict.fromkeys(normalize_symbol(symbol) for symbol in symbols))
        if len(requested) > TOTAL_LIMIT - CORE_LIMIT or any(not SYMBOL.fullmatch(s) for s in requested):
            raise ValueError("invalid public extra requests")
        state = self.read()
        admitted = set(state["core"]) | set(state["extras"])
        pending = [symbol for symbol in requested if symbol not in admitted]
        outcomes = {symbol: "reused" for symbol in requested if symbol in admitted}
        if not pending:
            return outcomes
        stamp = now or datetime.now(timezone.utc)
        if stamp.tzinfo is None:
            raise ValueError("timezone-aware retrieval time required")
        rows, receipt = load_master(fetch=get, now=stamp)
        for symbol in pending:
            value = rows.get(symbol)
            outcomes[symbol] = (self._admit(symbol, value[0], receipt)
                                if value and value[1] <= stamp.date() else "withheld_unverified_identity")
        return outcomes

    def read(self, *, allow_unseeded=False):
        """One atomic read transaction; partial or inconsistent membership fails closed."""
        with self.connect() as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            db.execute("SET LOCAL statement_timeout = '5000ms'")
            meta=db.execute(f"SELECT receipt FROM {META} WHERE singleton=TRUE").fetchone()
            rows=db.execute(f"SELECT slot,symbol,isin FROM {TABLE} ORDER BY slot").fetchall()
        if allow_unseeded and not meta and not rows:
            return None
        if (not meta or not CORE_LIMIT<=len(rows)<=TOTAL_LIMIT
                or [r[0] for r in rows]!=list(range(1,len(rows)+1))):
            raise ValueError("incomplete persistent admission")
        identities={r[1]:str(r[2]).strip() for r in rows}
        if len(identities)!=len(rows) or len(set(identities.values()))!=len(rows) or not all(_identity(s,i) for s,i in identities.items()):
            raise ValueError("invalid persistent identity")
        return {"core":dict(list(identities.items())[:CORE_LIMIT]),
                "extras":dict(list(identities.items())[CORE_LIMIT:]),
                "receipt":meta[0]}


def verified_coverage(admitted, verified, *, target):
    """Count only exact admitted identities from independently verified receipts."""
    if target not in (CORE_LIMIT, TOTAL_LIMIT) or len(admitted) > target:
        raise ValueError("invalid acceptance cohort")
    minimum = (992 * target + 999) // 1000
    matched = sum(_identity(symbol, isin) and verified.get(symbol) == isin
                  for symbol, isin in admitted.items())
    return {"target": target, "admitted": len(admitted), "verified": matched,
            "minimum": minimum, "missing": target - matched,
            "eligible": len(admitted) == len(set(admitted.values())) == target and matched >= minimum}


def audited_daily_coverage(rows, *, target):
    """Apply the acceptance floor after the probe's identity and OHLCV audit."""
    admitted = {symbol: row.get("isin") for symbol, row in rows.items()}
    verified = {symbol: admitted[symbol] for symbol, row in rows.items()
                if row.get("batch_status") == "observed" and row.get("latest_raw_ohlcv_match") is True}
    return verified_coverage(admitted, verified, target=target)
