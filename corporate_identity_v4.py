"""Shadow-only corporate-event routing; no price or identity mutation."""
from dataclasses import dataclass
from datetime import date
import re
from urllib.parse import urlsplit

KINDS = {"listing", "name_change", "symbol_change", "split", "bonus",
         "merger", "demerger", "isin_change"}
HOSTS = {"nsearchives.nseindia.com", "archives.nseindia.com", "www.nseindia.com",
         "www.bseindia.com", "api.bseindia.com"}
SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9&._-]{0,29}")
ISIN = re.compile(r"IN[A-Z0-9]{9}[0-9]")
DIGEST = re.compile(r"[0-9a-f]{64}")


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def official_url(url):
    if not isinstance(url, str) or len(url) > 2048 or any(c.isspace() or ord(c) < 32 for c in url):
        return False
    try:
        p = urlsplit(url)
        return (p.scheme == "https" and p.hostname in HOSTS and p.netloc == p.hostname
                and bool(p.path.strip("/")) and not p.query and not p.fragment)
    except ValueError:
        return False


@dataclass(frozen=True)
class Event:
    kind: str
    symbol: str
    isin: str
    effective: date
    published: date
    url: str
    sha256: str
    previous_symbol: str = ""
    previous_isin: str = ""


def route(symbol, isin, session, events, *, verify, bars=None):
    """Require independently reviewed original evidence; return research actions only.

    verify must inspect original document bytes and establish the event and exact
    security identities. A callback result is not itself a document verifier.
    Multiple distinct events are withheld for chronology review.
    """
    if not matches(SYMBOL, symbol) or not matches(ISIN, isin) or type(session) is not date:
        raise ValueError("invalid security or session")
    if bars is not None and (type(bars) is not int or bars < 0):
        raise ValueError("invalid observed bar count")
    out = {"status": "WITHHELD", "action": "discover_original_evidence",
           "adjustment_verified": False, "publish_allowed": False,
           "sma200": "unverified"}
    if not isinstance(events, (list, tuple)) or len(events) > 20 or not callable(verify):
        return out
    accepted = set()
    for e in events:
        if (not isinstance(e, Event) or not isinstance(e.kind, str) or e.kind not in KINDS
                or e.symbol != symbol or e.isin != isin
                or type(e.effective) is not date or type(e.published) is not date
                or e.effective > session or e.published > session
                or not official_url(e.url) or not matches(DIGEST, e.sha256)
                or not isinstance(e.previous_symbol, str) or not isinstance(e.previous_isin, str)
                or (e.previous_symbol and not matches(SYMBOL, e.previous_symbol))
                or (e.previous_isin and not matches(ISIN, e.previous_isin))):
            continue
        try:
            if verify(e) is True:
                accepted.add((e.kind, e.effective, e.previous_symbol, e.previous_isin))
        except Exception:
            continue
    if not accepted:
        return out
    if len(accepted) != 1:
        return dict(out, action="review_event_chronology_and_conflicts")
    kind, effective, previous_symbol, previous_isin = next(iter(accepted))
    out.update(status="REVIEWED_EVENT", kind=kind, effective=effective.isoformat())
    if kind == "listing":
        out["action"] = "validate_listing_and_real_session_history"
        days = (session - effective).days + 1
        if bars is not None and bars <= days < 200:
            out["sma200"] = "not_yet_eligible"
        elif bars is not None and bars > days:
            out.update(status="WITHHELD", action="review_impossible_prelisting_history")
    elif kind in ("name_change", "symbol_change") and previous_symbol and previous_isin == isin:
        out["action"] = "review_same_isin_alias_and_revalidate_history"
    elif kind in ("split", "bonus"):
        out["action"] = "obtain_verified_factor_and_rebuild_history"
    else:
        out["action"] = "separate_price_basis_and_verify_security_mapping"
    return out
