"""Official daily breadth, with Central V4 identity, series and OHLCV gates."""
import csv
import io
import os
import zipfile
from decimal import Decimal, InvalidOperation

from scripts.msk_central_500_evidence import ARCHIVES, ROSTERS, _roster_details, archive_rows, fetch


def official_breadth_changes(symbols, session, *, get=fetch):
    wanted = set(symbols)
    for url in ROSTERS:
        try:
            identities, series, _ = _roster_details(get(url, 2_000_000))
            if wanted == set(identities):
                break
        except (OSError, ValueError, TypeError, csv.Error):
            continue
    else:
        return {}

    shared = os.getenv("MSK_V4_ARCHIVE_MODE", "off") == "reader"
    if shared:
        from msk_central_archive_transport_v4 import scheduled_archive
        source = scheduled_archive(session)
        if source is None or source.session != session:
            raise ValueError("V4 exact-session breadth archive unavailable")
        sources = (lambda: source.raw,)
    else:
        sources = (lambda url=template.format(day=session.strftime("%Y%m%d")):
                   get(url, 4_000_000) for template in ARCHIVES)

    best = {}
    for load in sources:
        try:
            raw = load()
            accepted, _ = archive_rows(raw, identities, session, series=series)
            changes = _changes(raw, accepted, series)
        except (OSError, ValueError, TypeError, KeyError, csv.Error, zipfile.BadZipFile):
            if shared:
                raise
            continue
        if len(changes) > len(best):
            best = changes
        if len(best) == len(wanted):
            break
    return best


def _changes(raw, accepted, series):
    changes = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        member = next(item for item in archive.infolist()
                      if not item.is_dir() and item.filename.lower().endswith(".csv"))
        with archive.open(member) as stream, io.TextIOWrapper(stream, encoding="utf-8-sig") as rows:
            for raw_row in csv.DictReader(rows):
                row = {k.strip().upper(): v.strip() for k, v in raw_row.items()}
                symbol = row["TCKRSYMB"]
                if symbol not in accepted or row["SCTYSRS"] != series[symbol]:
                    continue
                try:
                    prior = Decimal(row["PRVSCLSGPRIC"])
                    # Equal previous and current close is genuine unchanged.
                    # A no-trade member must remain explicitly missing.
                    if prior.is_finite() and prior > 0 and Decimal(row["TTLTRADGVOL"]) > 0:
                        changes[symbol] = float((Decimal(row["CLSPRIC"]) / prior - 1) * 100)
                except InvalidOperation:
                    continue
    return changes
