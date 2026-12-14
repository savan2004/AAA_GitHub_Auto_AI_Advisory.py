"""Request-scoped MSK central evidence bridge for PDF acceptance.

Collect the complete bounded public sample from original official documents,
then reuse the exact central receipt bundle for every PDF and prior-bar repair.
No paid AI, production activation, or persistent customer data.
"""
from datetime import date
from pathlib import Path
from msk_central_consumer_v4 import DailyConsumer,daily_keys
from msk_central_daily_document_v4 import OfficialDailyDocument
from msk_central_shadow_store_v4 import ShadowEvidenceStore,collect_batch
from msk_central_security_master_v4 import load_master
from scripts.msk_central_500_evidence import ARCHIVES,fetch


class CentralPDFEvidence:
    def __init__(self,symbols,*,workdir,as_of,completed_session,get=fetch,master=None,archive_cache=None):
        symbols=tuple(symbols)
        if not 1<=len(symbols)<=10 or len(set(symbols))!=len(symbols):
            raise ValueError("unique bounded public sample required")
        if type(as_of) is not date or not callable(completed_session):
            raise ValueError("explicit completed calendar required")
        self.symbols=symbols
        self.as_of,self.completed_session,self.get=as_of,completed_session,get
        self.store=ShadowEvidenceStore(Path(workdir)/"central-pdf.sqlite")
        self._archive_cache = archive_cache
        self._documents={}
        self._attempted=set()
        # A failed master request must not poison the request-local evidence
        # bridge for every issuer. Retry only a completely unavailable sample;
        # never combine different master documents or replace known identities.
        from time import sleep
        resolve_master = master or load_master
        for attempt in range(1, 4):
            try:
                rows,receipt=resolve_master(fetch=get)
            except (OSError, ValueError) as exc:
                print(f"MSK_PDF_MASTER attempt={attempt} type={type(exc).__name__}",flush=True)
                rows,receipt={},{}
            self._identities={s:rows[s][0] for s in symbols if s in rows} if receipt else {}
            print(f"MSK_PDF_MASTER attempt={attempt} coverage={len(self._identities)}/{len(symbols)}",flush=True)
            if self._identities:
                break
            if attempt < 3:
                sleep(attempt)
        self._listed={s:rows[s][1] for s in self._identities}
        if len(set(self._identities.values()))!=len(self._identities):
            raise ValueError("ambiguous current identity")

    def _collect(self,session):
        if session in self._attempted:
            return
        self._attempted.add(session)
        identities={s:i for s,i in self._identities.items() if self._listed[s]<=session}
        if not identities:
            return
        from time import sleep
        # Retry only when all mirrors failed to yield a parseable document.
        # A valid document containing rejected identities is terminal evidence.
        for attempt in range(1, 3):
            for template in ARCHIVES:
                url=template.format(day=session.strftime("%Y%m%d"))
                try:
                    raw = self._archive_cache.get(url) if self._archive_cache is not None else None
                    if raw is None:
                        raw = self.get(url,4_000_000)
                    doc=OfficialDailyDocument(raw,url,session=session,observed_on=self.as_of,
                            identities=identities,series={s:"EQ" for s in identities})
                except Exception as exc:
                    print(f"MSK_PDF_CENTRAL_SOURCE session={session} attempt={attempt} url={url} type={type(exc).__name__}",flush=True)
                    continue
                # A parsed official document with missing/rejected rows is evidence
                # of a gap, not grounds to silently replace identities or dates.
                if self._archive_cache is not None and any(doc.previous_close(s) for s in identities):
                    self._archive_cache[url] = raw
                self._documents[session]=doc
                keys=tuple(k for s,i in identities.items() for k in daily_keys(s,i,session))
                collect_batch(self.store,keys,revision="daily-shadow:"+session.isoformat(),
                              as_of=self.as_of,verify=doc.verify,resolve_missing=doc.resolve)
                return
            if attempt < 2:
                sleep(1)


    def reference(self,session,symbols):
        symbols=tuple(symbols)
        if (type(session) is not date or not symbols or len(set(symbols))!=len(symbols)
                or not set(symbols).issubset(self.symbols)):
            raise ValueError("unadmitted reference request")
        if session>self.as_of or self.completed_session(session) is not True:
            return {}
        self._collect(session)
        doc=self._documents.get(session)
        if doc is None:
            return {}
        wanted=[s for s in symbols if s in self._identities and self._listed[s]<=session]
        if not wanted:
            return {}
        reader=DailyConsumer(self.store,identities=self._identities,verify=doc.verify,
                             completed_session=self.completed_session)
        results=reader.read("research_pdf",wanted,session=session,as_of=self.as_of,
                            revision="daily-shadow:"+session.isoformat())
        rows={}
        for s,result in results.items():
            b=result.bar
            prev=doc.previous_close(s)
            if result.status=="verified_shadow_bar" and b is not None and prev is not None:
                rows[s]={"Open":float(b.open),"High":float(b.high),"Low":float(b.low),
                         "Close":float(b.close),"Volume":b.volume,"PreviousClose":float(prev)}
        return rows
