"""Shared original official archive transport for scheduled MSK consumers.

One designated writer (Buzz scheduled worker), two read-only consumers
(Market Health and Sector Report). Default OFF. The raw exchange document
is one source object, not an admission of every security in it. Existing
product-specific universe, coverage, signal and snapshot gates still apply.
No private data or Telegram requests are accepted by this transport.
"""
import os
import logging
from datetime import date
from hashlib import sha256
from urllib.parse import urlsplit, parse_qs, unquote
from msk_central_shared_daily_v4 import PostgresArchiveStore, SourceArchive, MAX_ARCHIVE
from msk_central_evidence_v4 import official_url
from scripts.msk_central_500_evidence import ARCHIVES, fetch

LOG=logging.getLogger(__name__)


def mode():
    value=os.getenv("MSK_V4_ARCHIVE_MODE","off")
    if value not in ("off","writer","reader"):
        raise ValueError("unknown V4 archive mode")
    if value!="off" and os.getenv("MSK_RESEARCH_ONLY")!="1":
        raise ValueError("V4 source access requires scheduled public research")
    return value


def acquire(store, session, *, observed_on, completed, role, get=fetch, cold=None):
    """Return exact original bytes or withhold. Readers never fetch or write."""
    if (role not in ("writer","reader") or type(session) is not date
            or type(observed_on) is not date or session>observed_on
            or completed(session) is not True):
        return None
    state, source = store.lookup(session)
    if source is not None:
        if source.observed_on>observed_on:
            return None
        from msk_final_cash_evidence import rows_from_archive
        if not rows_from_archive(source.raw,session):
            return None
        if role == "writer" and cold is not None:
            _verified_cold_copy(cold, source)
        LOG.info("MSK_V4_ARCHIVE_REUSED session=%s sha=%s role=%s",session,source.digest[:12],role)
        return source
    if role!="writer" or state!="missing":
        return None
    from msk_final_cash_evidence import rows_from_archive
    for template in ARCHIVES:
        url=template.format(day=session.strftime("%Y%m%d"))
        if not official_url(url):
            continue
        try:
            raw=get(url,MAX_ARCHIVE)
            if not rows_from_archive(raw,session):
                continue
            source=SourceArchive(session,observed_on,url,sha256(raw).hexdigest(),raw)
        except Exception:
            continue
        if cold is not None:
            # Do not publish a newly retained hot source before its cold
            # transaction commits and an independent connection reads it back.
            _verified_cold_copy(cold, source)
            from msk_central_archive_backup_v4 import make_hot_room
            make_hot_room(store, cold)
        state=store.retain(source)
        if state not in ("stored","reused"):
            LOG.warning("MSK_V4_ARCHIVE_WITHHELD session=%s state=%s",session,state)
            return None
        saved=store.load(session)
        if saved is None or saved.digest!=source.digest:
            return None
        if cold is not None and saved != source:
            # A concurrent observation must never certify different provenance.
            return None
        LOG.info("MSK_V4_ARCHIVE_READY session=%s sha=%s state=%s",session,saved.digest[:12],state)
        return saved
    return None


def _verified_cold_copy(cold, source):
    if cold.backup(source) != source or cold.restore(source.session) != source:
        raise RuntimeError("V4 cold backup readback failed; hot publication withheld")


def cold_database_dsn(hot_dsn, *, explicit="", logical_name=""):
    """Prefer separately configured credentials; allow explicit same-project DB.

    The logical option intentionally shares the Neon project and owner and is
    NOT an independent project-loss backup. Never construct a DSN for another
    application or arbitrary database. No credentials are logged.
    """
    hot_identity=_database_identity(hot_dsn)
    if explicit and logical_name:
        raise ValueError("Choose exactly one V4 cold destination")
    if explicit:
        target=explicit
    elif logical_name=="msk_v4_archive_cold" and hot_identity[1]=="msk_index_research":
        target=urlsplit(hot_dsn)._replace(path="/msk_v4_archive_cold").geturl()
    else:
        raise ValueError("Explicit V4 cold destination required")
    if _database_identity(target)==hot_identity:
        raise ValueError("Cold archive requires a separate durable database")
    return target


def scheduled_archive(session):
    """Explicit opt-in, TLS MSK research Neon, reviewed session calendar."""
    role=mode()
    if role=="off":
        raise ValueError("V4 archive route disabled")
    from datetime import datetime
    from portfolio_doctor_live import IST, expected_doctor_session, doctor_trading_session
    now=datetime.now(IST)
    expected=expected_doctor_session(now)
    if type(session) is not date or session>expected or not doctor_trading_session(session):
        return None
    dsn=os.getenv("MSK_INDEX_DATABASE_URL","")
    _database_identity(dsn)
    import psycopg
    store=PostgresArchiveStore(lambda:psycopg.connect(dsn,connect_timeout=5))
    cold = None
    if role=="writer":
        store.initialize()
        if os.getenv("MSK_V4_COLD_ENABLED") == "1":
            from msk_central_archive_backup_v4 import PostgresColdArchive
            cold_dsn = cold_database_dsn(dsn,
                explicit=os.getenv("MSK_V4_COLD_DATABASE_URL",""),
                logical_name=os.getenv("MSK_V4_COLD_DATABASE_NAME",""))
            cold = PostgresColdArchive(lambda:psycopg.connect(cold_dsn,connect_timeout=5))
            cold.initialize()
            store.enable_archival()
    return acquire(store,session,observed_on=now.date(),
                   completed=lambda day:day<=expected and doctor_trading_session(day),
                   role=role,cold=cold)


def _database_identity(dsn):
    parsed = urlsplit(dsn)
    query = parse_qs(parsed.query)
    database = unquote(parsed.path.removeprefix("/"))
    if (parsed.scheme not in ("postgres", "postgresql") or not parsed.hostname
            or not parsed.hostname.endswith(".neon.tech")
            or not database or "/" in database
            or query.get("sslmode") != ["require"]
            or set(query).intersection({"host", "hostaddr", "port", "dbname", "service"})):
        raise ValueError("dedicated TLS research Neon connection required")
    endpoint, separator, suffix = parsed.hostname.partition(".")
    return endpoint.removesuffix("-pooler") + separator + suffix, database


def require_completed_archive(product, session, *, now=None, retrieve=None):
    """Mandatory producer preflight in enabled mode, before any output or scan.

    A missed writer run withholds the exact session even when legacy provider
    data or an earlier archive exists. This is not Telegram delivery proof.
    """
    role=mode()
    if role=="off":
        return None
    roles={"stocks_buzz":"writer","market_health":"reader","sector_report":"reader"}
    if roles.get(product)!=role:
        raise RuntimeError("V4 producer role mismatch; output withheld")
    from datetime import datetime
    from portfolio_doctor_live import IST, expected_doctor_session
    stamp=now or datetime.now(IST)
    if type(session) is not date or session!=expected_doctor_session(stamp):
        raise RuntimeError("V4 completed session mismatch; output withheld")
    source=(retrieve or scheduled_archive)(session)
    if (not isinstance(source,SourceArchive) or source.session!=session
            or source.observed_on>stamp.astimezone(IST).date()):
        raise RuntimeError("V4 exact-session archive unavailable; output withheld")
    LOG.info("MSK_V4_PRODUCER_READY product=%s session=%s sha=%s",product,session,source.digest[:12])
    return source
