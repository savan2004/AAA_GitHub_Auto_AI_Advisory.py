"""Bounded public official archive retention for restart-safe shadow verification.

The approved roster and completed-session check remain external trust inputs.
No production Neon, private holdings, or network access on read.
"""
import sqlite3
from contextlib import closing
from datetime import date
from hashlib import sha256
from pathlib import Path
from msk_central_daily_document_v4 import OfficialDailyDocument
from msk_central_evidence_v4 import Receipt

class ArchiveVault:
    def __init__(self,path):
        self.path=Path(path)
        if not self.path.is_absolute() or self.path.is_symlink() or not self.path.parent.is_dir():
            raise ValueError("explicit protected shadow path required")
        with closing(sqlite3.connect(self.path,timeout=5)) as db,db:
            db.execute("CREATE TABLE IF NOT EXISTS official_daily_bytes (digest TEXT NOT NULL, url TEXT NOT NULL, session TEXT NOT NULL, observed TEXT NOT NULL, raw BLOB NOT NULL, PRIMARY KEY(digest,url,session,observed))")
    def retain(self,raw,url,*,session,observed_on,identities,series):
        doc=OfficialDailyDocument(raw,url,session=session,observed_on=observed_on,
                                  identities=identities,series=series)
        if doc.missing or doc.rejected:
            raise ValueError("incomplete source evidence")
        digest=sha256(raw).hexdigest()
        with closing(sqlite3.connect(self.path,timeout=5)) as db,db:
            db.execute("BEGIN IMMEDIATE")
            key=(digest,url,session.isoformat(),observed_on.isoformat())
            if db.execute("SELECT 1 FROM official_daily_bytes WHERE digest=? AND url=? AND session=? AND observed=?",key).fetchone() is None:
                # Never silently evict evidence referenced by retained receipts.
                # Explicit reviewed retention/migration is required at capacity.
                if db.execute("SELECT count(*) FROM official_daily_bytes").fetchone()[0]>=8:
                    raise ValueError("shadow archive capacity reached")
                db.execute("INSERT INTO official_daily_bytes VALUES(?,?,?,?,?)",(*key,raw))
        return doc
    def verifier(self,*,identities,series):
        identities,series=dict(identities),dict(series)
        if set(identities)!=set(series) or len(identities)>700:
            raise ValueError("invalid admitted identities")
        def verify(receipt,key):
            try:
                if (not isinstance(receipt,Receipt) or key.symbol not in identities
                        or identities[key.symbol]!=key.isin or receipt.key!=key):
                    return False
                with closing(sqlite3.connect(self.path,timeout=5)) as db:
                    row=db.execute("SELECT raw FROM official_daily_bytes WHERE digest=? AND url=? AND session=? AND observed=? AND length(raw)<=4000000",
                      (receipt.document_sha256,receipt.source_url,key.period_end.isoformat(),receipt.published.isoformat())).fetchone()
                if row is None or sha256(row[0]).hexdigest()!=receipt.document_sha256:
                    return False
                doc=OfficialDailyDocument(row[0],receipt.source_url,session=key.period_end,
                      observed_on=receipt.published,identities={key.symbol:key.isin},
                      series={key.symbol:series[key.symbol]})
                return doc.verify(receipt,key)
            except Exception:
                return False
        return verify
