"""Shadow daily collection planner; no network, database or production writes."""
from dataclasses import dataclass
from datetime import date
import re


@dataclass(frozen=True)
class Receipt:
    symbol: str
    isin: str
    session: date
    basis: str
    digest: str


def plan(roster, sessions, receipts, *, basis, verify, batch_size=50):
    """Only reuse independently validated receipts for the exact identity and basis."""
    if (not isinstance(roster, dict) or not 1 <= len(roster) <= 700
            or len(set(roster.values())) != len(roster)
            or any(not re.fullmatch(r'[A-Z0-9][A-Z0-9&._-]{0,29}', s)
                   or not re.fullmatch(r'IN[A-Z0-9]{9}[0-9]', i) for s, i in roster.items())):
        raise ValueError('invalid roster')
    if (not isinstance(sessions, (list, tuple)) or not 1 <= len(sessions) <= 250
            or any(type(d) is not date for d in sessions)
            or list(sessions) != sorted(set(sessions))):
        raise ValueError('ordered verified calendar required')
    if (not isinstance(basis, str) or not re.fullmatch(r'[0-9a-f]{64}', basis)
            or type(batch_size) is not int or not 1 <= batch_size <= 50 or not callable(verify)):
        raise ValueError('invalid collection policy')
    # Caller supplies a basis fingerprint and independently confirmed completed dates.
    # A changed corporate-action basis invalidates reuse, never rescales a price.
    known = set()
    conflicted = set()
    digests = {}
    days = set(sessions)
    for count, r in enumerate(receipts):
        if count >= 350000:
            raise ValueError('receipt bound exceeded')
        if (not isinstance(r, Receipt) or r.symbol not in roster or roster[r.symbol] != r.isin
                or type(r.session) is not date or r.session not in days or r.basis != basis
                or not isinstance(r.digest, str) or not re.fullmatch(r'[0-9a-f]{64}', r.digest)):
            continue
        try:
            if verify(r) is not True:
                continue
        except Exception:
            continue
        key = (r.session, r.symbol)
        if key in digests and digests[key] != r.digest:
            conflicted.add(key)
        digests[key] = r.digest
        known.add(key)
    known.difference_update(conflicted)
    for day in sessions:
        missing = [s for s in sorted(roster) if (day, s) not in known]
        for offset in range(0, len(missing), batch_size):
            yield day, tuple(missing[offset:offset + batch_size])
