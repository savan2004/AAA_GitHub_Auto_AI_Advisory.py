"""Read-only V4 exact-session daily corroboration for a candidate admission cohort.

No database credentials, publication, synthetic bars or production flag changes.
The proposed extras are the first 200 sorted current Total Market EQ names
outside the reviewed core, checked against the official equity security master.
This is a candidate roster, not the owner's production admission configuration.
"""
import csv
import hashlib
import io
import json
import math
import zipfile
from datetime import datetime, timezone
from decimal import Decimal

from msk_central_admission_v4 import verified_coverage
from msk_central_security_master_v4 import load_master
from scripts.msk_central_500_evidence import ARCHIVES, archive_rows, fetch
from scripts.msk_central_500_pilot import load_membership as load_core
from scripts.msk_central_750_pilot import ROSTERS, parse_total

FIELDS = ("Open", "High", "Low", "Close", "Volume")
COLUMNS = ("OPNPRIC", "HGHPRIC", "LWPRIC", "CLSPRIC", "TTLTRADGVOL")


def select_candidate(core, total, series, master, session):
    if (len(core) != 500 or len(set(core.values())) != 500
            or any(total.get(s) != i for s, i in core.items())):
        raise ValueError("exact 500-core identity mismatch")
    used = set(core.values())
    extras = {}
    for s in sorted(total.keys() - core.keys()):
        i = total[s]
        if (series.get(s) != "EQ" or i in used or s not in master
                or master[s][0] != i or master[s][1] > session):
            continue
        extras[s] = i
        used.add(i)
        if len(extras) == 200:
            break
    if len(extras) != 200:
        raise ValueError("200 verified candidate extra identities unavailable")
    return dict(core), extras


def official_bars(raw, session, identities, series):
    accepted, rejected = archive_rows(raw, identities, session, series=series,
                                      total_shadow=True)
    bars = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        member = next(m for m in z.infolist()
                      if not m.is_dir() and m.filename.lower().endswith(".csv"))
        with z.open(member) as stream, io.TextIOWrapper(stream, encoding="utf-8-sig") as t:
            for original in csv.DictReader(t):
                row = {str(k).strip().upper(): str(v).strip() for k, v in original.items()}
                sym = row["TCKRSYMB"].upper()
                if sym in accepted and row["SCTYSRS"].upper() == series[sym]:
                    bars[sym] = {f: Decimal(row[c]) for f, c in zip(FIELDS, COLUMNS)}
    if set(bars) != accepted:
        raise ValueError("official accepted-row extraction mismatch")
    return bars, sorted(rejected)


def latest_matches(frame, day, reference):
    """Daily-only corroboration, not a full-history or technical certification."""
    import pandas as pd
    from portfolio_doctor_bhavcopy import official_daily_bar_matches
    try:
        if (frame is None or frame.empty or not frame.columns.is_unique
                or not all(f in frame.columns for f in FIELDS)
                or not isinstance(frame.index, pd.DatetimeIndex)
                or frame.index.hasnans or not frame.index.is_monotonic_increasing):
            return False
        dates = frame.index
        if dates.tz is not None:
            dates = dates.tz_convert("Asia/Kolkata").tz_localize(None)
        dates = dates.normalize()
        if not dates.is_unique:
            return False
        prior = frame.loc[dates <= pd.Timestamp(day)]
        if prior.empty or dates[dates <= pd.Timestamp(day)][-1].date() != day:
            return False
        row = prior.iloc[-1]
        o,h,l,c,v = (float(row[f]) for f in FIELDS)
        if (not all(math.isfinite(x) for x in (o,h,l,c,v))
                or min(o,h,l,c) <= 0 or not l <= min(o,c) <= max(o,c) <= h
                or v < 0 or v != int(v)):
            return False
        return official_daily_bar_matches(row, reference)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError):
        return False


def audit(session):
    from market_data import bulk_history
    from scripts.msk_central_non_eq_recovery import alternate_histories
    core, core_receipt = load_core()
    master, master_receipt = load_master()
    for roster_url in ROSTERS:
        try:
            roster_raw = fetch(roster_url, 2_000_000)
            total, series, _ = parse_total(roster_raw)
            core, extras = select_candidate(core, total, series, master, session)
            break
        except Exception:
            continue
    else:
        raise ValueError("single official cohort unavailable")
    admitted = {**core, **extras}
    kinds = {s: series[s] for s in admitted}
    for template in ARCHIVES:
        url = template.format(day=session.strftime("%Y%m%d"))
        try:
            raw = fetch(url, 4_000_000)
            official, rejected = official_bars(raw, session, admitted, kinds)
            break
        except Exception:
            continue
    else:
        raise ValueError("completed official archive unavailable")
    matched, routes = {}, {}
    # Unadjusted raw secondary data only: never call an NSE-based history repair.
    for offset in range(0, len(admitted), 50):
        batch = list(admitted)[offset:offset+50]
        frames = bulk_history(batch, period="5d", chunk_size=50, retries=0,
                              max_fallbacks=0, cache_ttl=0, adjusted=False,
                              download_timeout=12)
        for s in batch:
            if s in official and latest_matches(frames.get(s), session, official[s]):
                matched[s], routes[s] = admitted[s], "yahoo_bulk"
        print("MSK_V4_COHORT_PROGRESS checked=%d corroborated=%d" %
              (min(offset+50,len(admitted)),len(matched)), flush=True)
    # All unresolved non-EQ members first; then at most five EQ alternatives.
    # This is bounded even if the secondary provider is entirely unavailable.
    pending = [s for s in admitted if s in official and s not in matched]
    retry = [s for s in pending if kinds[s] != "EQ"][:10]
    retry += [s for s in pending if kinds[s] == "EQ"][:5]
    for s in retry:
        for route, load in alternate_histories(s, session):
            try:
                if latest_matches(load(), session, official[s]):
                    matched[s], routes[s] = admitted[s], route
                    break
            except Exception:
                continue
    report = {
        "session": session.isoformat(), "production": False,
        "candidate_only": True, "full_history_independently_verified": False,
        "core": verified_coverage(core, matched, target=500),
        "extended": verified_coverage(admitted, matched, target=700),
        "official_identity_core": len(set(core) & official.keys()),
        "official_identity_total": len(official),
        "missing_official": sorted(set(admitted)-official.keys()),
        "rejected_official": rejected,
        "missing_corroboration": sorted(set(admitted)-matched.keys()),
        "non_eq": {s: {"series":kinds[s], "corroborated":s in matched}
                   for s in core if kinds[s]!="EQ"},
        "routes": {r: list(routes.values()).count(r) for r in sorted(set(routes.values()))},
        "core_receipt": core_receipt, "master_receipt": master_receipt,
        "total_roster_sha256": hashlib.sha256(roster_raw).hexdigest(),
        "archive_sha256": hashlib.sha256(raw).hexdigest(),
        "archive_url": url,
        "candidate_extras": list(extras),
        "cohort_sha256": hashlib.sha256(json.dumps(list(admitted.items()),
                     separators=(",",":")).encode()).hexdigest(),
    }
    return report


if __name__ == "__main__":
    from portfolio_doctor_live import IST, expected_doctor_session
    day = expected_doctor_session(datetime.now(IST))
    result = audit(day)
    print("MSK_V4_COHORT_EVIDENCE " + json.dumps(result, sort_keys=True), flush=True)
    with open("msk_v4_candidate_cohort.json", "w", encoding="utf-8") as out:
        json.dump(result, out, indent=2, sort_keys=True)
    raise SystemExit(0 if result["core"]["eligible"] and result["extended"]["eligible"] else 1)
