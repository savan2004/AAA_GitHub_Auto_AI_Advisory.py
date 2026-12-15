"""One-session, explicitly authorized MSK production storage canary.

Only the newly provisioned public archive tables are touched. Never sends
Telegram, changes enable flags, prunes, or writes product snapshots.
Historical canary is not proof of actual scheduled execution.
"""
import logging
import os
from datetime import date, datetime
from hashlib import sha256

from msk_central_archive_transport_v4 import acquire, cold_database_dsn, _database_identity
from msk_central_shared_daily_v4 import PostgresArchiveStore, TABLE
from msk_central_archive_backup_v4 import PostgresColdArchive, COLD_TABLE
from msk_final_cash_evidence import rows_from_archive
from scripts.msk_central_500_evidence import fetch
from portfolio_doctor_live import IST, expected_doctor_session, doctor_trading_session

SESSION=date(2026,12,3)
DIGEST="934552530dacbcbd0eda9609d648ddf0f06ca9f3ea6d52bfbf60b44a8647867a"


def main():
    if os.getenv("MSK_V4_STORAGE_CANARY")!="2026-12-03" or os.getenv("MSK_RESEARCH_ONLY")!="1":
        raise RuntimeError("Explicit one-session canary authorization required")
    import psycopg
    now=datetime.now(IST)
    if SESSION>expected_doctor_session(now) or not doctor_trading_session(SESSION):
        raise RuntimeError("Canary session not completed")
    hot_dsn=os.environ["MSK_INDEX_DATABASE_URL"]
    if _database_identity(hot_dsn)[1]!="msk_index_research":
        raise ValueError("Wrong hot database")
    cold_dsn=cold_database_dsn(hot_dsn,logical_name="msk_v4_archive_cold")
    hot=PostgresArchiveStore(lambda:psycopg.connect(hot_dsn,connect_timeout=5))
    cold=PostgresColdArchive(lambda:psycopg.connect(cold_dsn,connect_timeout=5))
    # Pre-existing empty/one-session tables only. No initialize, prune or
    # schema migrations in this canary. Existing unrelated records block.
    for store,table,expected in ((hot,TABLE,"msk_index_research"),
                                 (cold,COLD_TABLE,"msk_v4_archive_cold")):
        with store.connect() as db:
            db.execute("SET TRANSACTION READ ONLY")
            db.execute("SET LOCAL statement_timeout = '5000ms'")
            name=db.execute("SELECT current_database()").fetchone()[0]
            if name!=expected:
                raise ValueError("Wrong connected database")
            rows=db.execute(f"SELECT session,digest FROM {table} LIMIT 2").fetchall()
            if len(rows)>1 or any(day!=SESSION or str(digest).strip()!=DIGEST for day,digest in rows):
                raise RuntimeError("Unexpected existing archive; no writes")
    state,old=hot.lookup(SESSION)
    if state not in ("missing","retained"):
        raise RuntimeError("Unexpected hot state; no writes")
    existing_cold=cold.restore(SESSION)
    if existing_cold is not None and existing_cold.digest!=DIGEST:
        raise RuntimeError("Unexpected cold digest; no writes")
    if old is not None and old.digest!=DIGEST:
        raise RuntimeError("Unexpected hot digest; no writes")
    downloads=0
    def exact_fetch(url,limit):
        nonlocal downloads
        downloads+=1
        raw=fetch(url,limit)
        if sha256(raw).hexdigest()!=DIGEST or len(rows_from_archive(raw,SESSION))!=2792:
            raise ValueError("Official archive changed; withhold")
        return raw
    # Safe retry if a preceding attempt committed only the cold copy:
    # restore the original observation metadata instead of redownloading.
    if old is None and existing_cold is not None:
        if len(rows_from_archive(existing_cold.raw,SESSION))!=2792:
            raise ValueError("Cold archive validation failed")
        if hot.retain(existing_cold) not in ("stored","reused"):
            raise RuntimeError("Hot restoration failed")
    completed=lambda day:day==SESSION and doctor_trading_session(day)
    if hot.lookup(SESSION)[0]=="missing":
        before=acquire(hot,SESSION,observed_on=now.date(),completed=completed,role="reader",
                       get=lambda *_: (_ for _ in ()).throw(AssertionError("reader fetched")))
        if before is not None:
            raise AssertionError("Missing writer not withheld")
        print("MSK_V4_CANARY_MISSED_WRITER_WITHHELD true",flush=True)
    item=acquire(hot,SESSION,observed_on=now.date(),completed=completed,role="writer",get=exact_fetch,cold=cold)
    if item is None or item.digest!=DIGEST or len(rows_from_archive(item.raw,SESSION))!=2792:
        raise RuntimeError("Official archive unavailable or changed")
    # Recreate connections and read both independently; never remove hot bytes.
    restored=PostgresColdArchive(cold.connect).restore(SESSION)
    reread=PostgresArchiveStore(hot.connect).load(SESSION)
    if restored!=item or reread!=item:
        raise RuntimeError("Independent hot/cold readback differs")
    def forbidden(*_):
        raise AssertionError("reader attempted download")
    for role in ("market_health","sector_report","stocks_buzz"):
        observed=acquire(PostgresArchiveStore(hot.connect),SESSION,observed_on=now.date(),
                        completed=completed,role="reader",get=forbidden)
        if observed!=item:
            raise AssertionError("Reader archive differs")
        print("MSK_V4_CANARY_READ product=%s session=%s sha256=%s"%(role,SESSION,item.digest),flush=True)
    print("MSK_V4_PRODUCTION_STORAGE_CANARY session=%s rows=%d bytes=%d sha256=%s cold_restored=true hot_readback=true downloads=%d flags_unchanged=true telegram=false" %
          (SESSION,2792,len(item.raw),item.digest,downloads),flush=True)


if __name__=="__main__":
    logging.basicConfig(level=logging.INFO)
    try:
        main()
    except Exception as exc:
        # Do not expose any DSN or connection exception text.
        print("MSK_V4_CANARY_FAILED type="+type(exc).__name__,flush=True)
        raise SystemExit(1) from None
