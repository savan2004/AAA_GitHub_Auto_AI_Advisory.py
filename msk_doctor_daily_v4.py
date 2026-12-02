"""Request-local official V4 daily rows for the read-only Doctor worker."""
from msk_central_consumer_v4 import daily_keys, _assemble
from msk_central_daily_document_v4 import OfficialDailyDocument
from msk_central_security_master_v4 import load_master
from portfolio_doctor_live import expected_doctor_session, previous_doctor_session
from scripts.msk_central_500_evidence import ARCHIVES, fetch


class DoctorDailyRows:
    def __init__(self, symbols, now, *, get=fetch, master=load_master):
        self.symbols = tuple(dict.fromkeys(symbols))
        if not 1 <= len(self.symbols) <= 10:
            raise ValueError("Invalid Doctor evidence batch")
        current = expected_doctor_session(now)
        self.sessions = (current, previous_doctor_session(current))
        self.as_of = now.date()
        self.get = get
        rows, receipt = master(fetch=get)
        self.listings = {s: rows[s] for s in self.symbols if receipt and s in rows}
        self.cache = {}

    def __call__(self, session, wanted):
        if session not in self.sessions or not set(wanted).issubset(self.symbols):
            return {}
        if session not in self.cache:
            self.cache[session] = self._read(session)
        return {s: self.cache[session][s] for s in wanted if s in self.cache[session]}

    def _read(self, session):
        identities = {s: isin for s, (isin, listed) in self.listings.items() if listed <= session}
        if not identities or len(set(identities.values())) != len(identities):
            return {}
        # Mirrors can contain different partial snapshots. Prefer one archive
        # with the greatest complete identity coverage; never combine rows from
        # separate files. Continue to the next mirror when a valid file is partial.
        best_rows = {}
        for template in ARCHIVES:
            url = template.format(day=session.strftime("%Y%m%d"))
            try:
                doc = OfficialDailyDocument(self.get(url, 4_000_000), url, session=session,
                    observed_on=self.as_of, identities=identities, series={s: "EQ" for s in identities})
            except Exception:
                continue
            rows = {}
            for sym, isin in identities.items():
                keys = daily_keys(sym, isin, session)
                bar = _assemble(keys, {k: doc.resolve(k) for k in keys}, self.as_of).bar
                previous = doc.previous_close(sym)
                if bar is not None and previous is not None:
                    rows[sym] = dict(Open=bar.open, High=bar.high, Low=bar.low, Close=bar.close,
                                     Volume=bar.volume, PreviousClose=previous)
            if len(rows) > len(best_rows):
                best_rows = rows
            if len(rows) == len(identities):
                return rows
        return best_rows
