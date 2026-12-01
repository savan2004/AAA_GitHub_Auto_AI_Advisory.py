"""Process-local public NSE documents for cold interactive PDF requests."""
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from market_breadth import expected_completed_session
from msk_central_pdf_evidence_v4 import CentralPDFEvidence
from msk_central_security_master_v4 import load_master
from portfolio_doctor_live import IST, doctor_trading_session, expected_doctor_session

# Accessed inside the existing nonblocking report generation lock. Only public
# documents are shared. Each request verifies its own identity and receipts.
_session_key = None
_master = None
_archives = {}


@contextmanager
def button_evidence(symbol):
    global _session_key, _master
    now = datetime.now(IST)
    session = expected_completed_session()
    key = (now.date(), session)
    if key != _session_key:
        _session_key = key
        _master = None
        _archives.clear()
    if session != expected_doctor_session(now):
        raise ValueError("Completed session calendars disagree")
    if _master is None:
        rows, receipt = load_master()
        if not rows or not receipt:
            raise ValueError("Official security master unavailable")
        _master = rows, receipt
    with TemporaryDirectory() as scratch:
        yield CentralPDFEvidence(
            [symbol], workdir=Path(scratch), as_of=now.date(),
            completed_session=lambda day: day <= session and doctor_trading_session(day),
            master=lambda **kwargs: _master, archive_cache=_archives,
        )
