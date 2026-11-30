"""MSK-only shadow recovery bridge. Known official sources before free AI.

The queue records attempts and source review; it never authorizes release.
Only exact completed-session official document receipts enter the consumer
store. No private portfolios, live scheduler, Telegram or production DB.
"""
from datetime import date
from hashlib import sha256
import re

from msk_central_consumer_v4 import DailyConsumer, daily_keys
from msk_central_daily_document_v4 import OfficialDailyDocument
from msk_central_evidence_v4 import parse_ai_leads, official_url
from scripts.msk_central_500_evidence import ARCHIVES


class DailyRecovery:
    def __init__(self, queue, store, *, identities, series, fetch, verify, completed_session):
        if queue.project != "MSK" or queue.path == store.path:
            raise ValueError("separate MSK recovery and evidence stores required")
        self.queue,self.store=queue,store
        self.identities,self.series=dict(identities),dict(series)
        if (not 1 <= len(self.identities) <= 700 or set(self.identities)!=set(self.series)
                or len(set(self.identities.values()))!=len(self.identities)
                or any(not re.fullmatch(r"IN[A-Z0-9]{9}[0-9]",v) for v in self.identities.values())):
            raise ValueError("admitted official identity required")
        self.fetch,self.verify,self.completed_session=fetch,verify,completed_session

    def enqueue(self, symbols, *, session, as_of, revision):
        """Only public admitted symbols, missing fields, no conflict retry."""
        reader=DailyConsumer(self.store,identities=self.identities,verify=self.verify,
                             completed_session=self.completed_session)
        results=reader.read("doctor",symbols,session=session,as_of=as_of,revision=revision)
        items=[]
        for symbol,result in results.items():
            if result.status!="withheld_incomplete" or not result.gaps:
                continue
            if any(g.split(":",1)[1]!="withheld_missing" for g in result.gaps):
                continue
            items.append(dict(symbol=symbol,isin=self.identities[symbol],dataset="daily_ohlcv",
                              period=session.isoformat(),publish_allowed=False))
        return self.queue.ingest(dict(project="MSK",session=session.isoformat(),items=items))

    def recover(self, *, session, as_of, revision, discover=None, free_confirmed=False,
                reserve_ai=None):
        if (type(session) is not date or type(as_of) is not date or session>as_of
                or self.completed_session(session) is not True):
            return "WITHHELD_SESSION"
        task=self.queue.reserve(session.isoformat(),dataset="daily_ohlcv")
        if task is None:
            return "NO_ELIGIBLE_TASK"
        symbol,isin=task["symbol"],task["isin"]
        if self.identities.get(symbol)!=isin:
            return "WITHHELD_IDENTITY"
        keys=daily_keys(symbol,isin,session)
        before=self.store.load_many(keys,revision,as_of=as_of,verify=self.verify)
        if any(r.status=="withheld_conflict" for r in before.values()):
            return "WITHHELD_CONFLICT"
        if any(r.status not in ("verified","withheld_missing") for r in before.values()):
            return "WITHHELD_EXISTING_EVIDENCE"
        allowed=tuple(u.format(day=session.strftime("%Y%m%d")) for u in ARCHIVES)
        tried=set()
        def inspect(urls):
            for url in urls:
                if url in tried or url not in allowed or not official_url(url):
                    continue
                tried.add(url)
                try:
                    raw=self.fetch(url,4_000_000)
                    doc=OfficialDailyDocument(raw,url,session=session,observed_on=as_of,
                          identities={symbol:isin},series={symbol:self.series[symbol]})
                except Exception:
                    continue
                if doc.missing:
                    # A successfully parsed official document with an absent
                    # or rejected row is evidence of a gap, not a transport error.
                    return "WITHHELD_OFFICIAL_ROW"
                results={key:doc.resolve(key) for key in keys}
                if any(r.status!="verified" for r in results.values()):
                    return "WITHHELD_OFFICIAL_ROW"
                # Never hide conflicting previous values. The store records
                # sticky conflicts and refuses subsequent promotion.
                for key,result in results.items():
                    status=self.store.remember(key,revision,result,as_of=as_of,verify=doc.verify)
                    if status!="verified":
                        return "WITHHELD_CONFLICT"
                reader=DailyConsumer(self.store,identities=self.identities,
                    verify=lambda r,k:doc.verify(r,k) or self.verify(r,k),
                    completed_session=self.completed_session)
                bar=reader.read("doctor",[symbol],session=session,as_of=as_of,revision=revision)[symbol]
                if bar.status!="verified_shadow_bar":
                    return "WITHHELD_CONSUMER"
                if self.queue.remember_source(task,url,sha256(raw).hexdigest()):
                    return "VERIFIED_SHADOW_RECOVERY"
                return "WITHHELD_QUEUE_STATE"
            return None
        status=inspect(allowed)
        if status is not None:
            return status
        # AI cannot change the fixed URL/date allowlist. This hook is only
        # useful for future reviewed source discovery; no paid calls.
        if free_confirmed is True and callable(discover) and callable(reserve_ai):
            try:
                if reserve_ai() is True:
                    status=inspect(parse_ai_leads(discover(dict(task))))
                    if status is not None:
                        return status
            except Exception:
                pass
        return "PENDING_EVIDENCE"
