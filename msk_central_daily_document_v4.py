"""Exact-date official archive -> independently rechecked shadow receipts.

An observation day is a conservative availability bound, not an inferred
original publication time. The input transport must authenticate HTTPS and
refuse redirects. The caller supplies the separately verified roster identity.
No live production writes or AI-generated values.
"""
from datetime import date
from decimal import Decimal
from hashlib import sha256
from types import MappingProxyType
import csv
import io
import zipfile

from msk_central_consumer_v4 import daily_keys, FIELDS
from msk_central_evidence_v4 import Receipt, Resolution, official_url
from scripts.msk_central_500_evidence import ARCHIVES, archive_rows

COLUMNS = ("OPNPRIC","HGHPRIC","LWPRIC","CLSPRIC","TTLTRADGVOL")


class OfficialDailyDocument:
    def __init__(self, raw, url, *, session, observed_on, identities, series, total_shadow=False):
        if (type(session) is not date or type(observed_on) is not date
                or session > observed_on or not isinstance(raw,bytes)
                or not 0 < len(raw) <= 4_000_000 or not official_url(url)
                or url not in {x.format(day=session.strftime("%Y%m%d")) for x in ARCHIVES}
                or not 1 <= len(identities) <= 10):
            raise ValueError("invalid dated official document")
        identities,series=dict(identities),dict(series)
        accepted,bad=archive_rows(raw,identities,session,series=series,total_shadow=total_shadow)
        # The complete archive parser above rejects malformed dates, identity,
        # duplicate rows and invalid OHLCV. Extract only accepted exact rows.
        receipts={}
        previous_closes={}
        digest=sha256(raw).hexdigest()
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            member=next(m for m in archive.infolist()
                        if not m.is_dir() and m.filename.lower().endswith(".csv"))
            with archive.open(member) as stream, io.TextIOWrapper(stream,encoding="utf-8-sig") as text:
                for line,row in enumerate(csv.DictReader(text),start=2):
                    row={str(k).strip().upper():str(v).strip() for k,v in row.items()}
                    symbol=row["TCKRSYMB"].upper()
                    if symbol not in accepted or row["SCTYSRS"].upper()!=series[symbol]:
                        continue
                    # Prior close is part of the same exact official row.
                    # It is required for price-basis continuity when repairing PDFs.
                    try:
                        previous=Decimal(row.get("PRVSCLSGPRIC",""))
                        if previous.is_finite() and previous>0:
                            previous_closes[symbol]=previous
                    except (ArithmeticError,ValueError,TypeError):
                        pass
                    locator=f"{member.filename}:row:{line}"
                    for key,column in zip(daily_keys(symbol,identities[symbol],session),COLUMNS):
                        receipts[key]=Receipt(key,Decimal(row[column]),url,digest,observed_on,locator)
        self._receipts=MappingProxyType(receipts)
        self._previous_closes=MappingProxyType(previous_closes)
        self.rejected=tuple(sorted(bad))
        self.missing=tuple(sorted(set(identities)-accepted))

    def previous_close(self,symbol):
        """Exact source-row prior close, never derived from a secondary series."""
        return self._previous_closes.get(symbol)

    def resolve(self,key):
        receipt=self._receipts.get(key)
        return Resolution("verified",(receipt,)) if receipt is not None else Resolution("withheld_missing")

    def verify(self,receipt,key):
        # Compare against the exact row independently parsed from original
        # bytes, not an AI output or a stored label claiming verification.
        return self._receipts.get(key)==receipt
