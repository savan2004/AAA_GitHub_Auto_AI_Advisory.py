"""Scheduled-only official Nifty 50 recovery; never synthesize benchmark prices."""
import csv
import io
import json
import logging
import math
from datetime import datetime, timedelta

LOG = logging.getLogger(__name__)
HIST = "https://www.niftyindices.com/Backpage.aspx/getHistoricaldatatabletoString"
ARCHIVE = "https://nsearchives.nseindia.com/content/indices/ind_close_all_{day}.csv"
MIRROR = ARCHIVE.replace("nsearchives.nseindia.com", "archives.nseindia.com")
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json,text/csv,*/*",
           "Referer": "https://www.niftyindices.com/reports/historical-data"}


def parse_history(payload, session, index_name="NIFTY 50"):
    items = json.loads(payload["d"]) if isinstance(payload["d"], str) else payload["d"]
    if not isinstance(items, list) or len(items) > 400:
        raise ValueError("Invalid index history size")
    rows = {}
    for item in items:
        if str(item["indexName"]).strip().upper() != index_name.strip().upper():
            raise ValueError("Wrong index")
        day = datetime.strptime(item["HistoricalDate"].strip(), "%d %b %Y").date()
        if day > session or day < session - timedelta(days=366) or day in rows:
            raise ValueError("Wrong, future or duplicate benchmark date")
        o, h, l, c = (float(str(item[k]).replace(",", "")) for k in ("OPEN", "HIGH", "LOW", "CLOSE"))
        if not all(math.isfinite(v) and v > 0 for v in (o, h, l, c)) or not l <= min(o, c) <= max(o, c) <= h:
            raise ValueError("Invalid benchmark candle")
        rows[day] = (day, o, h, l, c)
    if len(rows) < 130 or session not in rows:
        raise ValueError("Missing completed index history")
    return [rows[d] for d in sorted(rows)]


def archive_close(raw, session, index_name="NIFTY 50"):
    matches = []
    for original in csv.DictReader(io.StringIO(raw.lstrip("\ufeff"))):
        row = {k.strip(): v.strip() for k, v in original.items() if k and isinstance(v, str)}
        if row.get("Index Name", "").upper() != index_name.strip().upper():
            continue
        day = datetime.strptime(row["Index Date"], "%d-%m-%Y").date()
        if day != session:
            raise ValueError("Wrong archive session")
        value = float(row.get("Closing Index Value", row.get("Closing", "")).replace(",", ""))
        if not math.isfinite(value) or value <= 0:
            raise ValueError("Invalid index close")
        matches.append(value)
    if len(matches) != 1:
        raise ValueError("Missing or duplicate Nifty archive row")
    return matches[0]


def recover_index(index_name, session, *, http=None, archive_text=None):
    """Bounded exact-name index fallback; require independently archived close."""
    if http is None:
        import requests
        http = requests.Session()
    try:
        response = http.post(HIST, json={"cinfo": json.dumps({
            "name": index_name, "indexName": index_name,
            "startDate": (session - timedelta(days=365)).strftime("%d-%b-%Y"),
            "endDate": session.strftime("%d-%b-%Y"),
        })}, headers=HEADERS, timeout=(5, 15))
        response.raise_for_status()
        rows = parse_history(response.json(), session, index_name)
        if archive_text is not None:
            close = archive_close(archive_text, session, index_name)
            return rows if abs(rows[-1][-1] - close) <= .01 else None
        for endpoint in (ARCHIVE, MIRROR):
            try:
                report = http.get(endpoint.format(day=session.strftime("%d%m%Y")),
                                  headers=HEADERS, timeout=(5, 10))
                report.raise_for_status()
                close = archive_close(report.text, session, index_name)
                if abs(rows[-1][-1] - close) <= 0.01:
                    return rows
                LOG.warning("MSK_BUZZ_BENCHMARK_ARCHIVE_MISMATCH session=%s", session)
                return None
            except Exception as exc:
                LOG.warning("MSK_BUZZ_BENCHMARK_ARCHIVE_FAILED type=%s", type(exc).__name__)
    except Exception as exc:
        LOG.warning("MSK_BUZZ_BENCHMARK_HISTORY_FAILED type=%s", type(exc).__name__)
    return None


def recover_nifty(session, *, http=None):
    return recover_index("NIFTY 50", session, http=http)


def load_index_archive(session):
    from scripts.msk_central_500_evidence import fetch
    for endpoint in (ARCHIVE, MIRROR):
        try:
            return fetch(endpoint.format(day=session.strftime("%d%m%Y")), 2_000_000).decode("utf-8-sig")
        except Exception:
            continue
    return None
