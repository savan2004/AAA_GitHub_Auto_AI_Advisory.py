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
from urllib.parse import urlsplit, parse_qs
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


def acquire(store, session, *, observed_on, completed, role, get=fetch):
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
        state=store.retain(source)
        if state not in ("stored","reused"):
            LOG.warning("MSK_V4_ARCHIVE_WITHHELD session=%s state=%s",session,state)
            return None
        saved=store.load(session)
        if saved is None or saved.digest!=source.digest:
            return None
        LOG.info("MSK_V4_ARCHIVE_READY session=%s sha=%s state=%s",session,saved.digest[:12],state)
        return saved
    return None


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
    parsed=urlsplit(dsn)
    if (parsed.scheme not in ("postgres","postgresql") or not parsed.hostname
            or not parsed.hostname.endswith(".neon.tech")
            or parse_qs(parsed.query).get("sslmode")!=["require"]):
        raise ValueError("dedicated TLS research Neon connection required")
    import psycopg
    store=PostgresArchiveStore(lambda:psycopg.connect(dsn,connect_timeout=5))
    if role=="writer":
        store.initialize()
    return acquire(store,session,observed_on=now.date(),
                   completed=lambda day:day<=expected and doctor_trading_session(day),
                   role=role)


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
