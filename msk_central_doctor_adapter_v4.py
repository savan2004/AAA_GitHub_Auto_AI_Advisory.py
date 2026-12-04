"""Explicit, default-off Doctor consumer migration gate.

This does not collect or persist any private holdings. A caller supplies an
already populated public-only central reader; the existing Doctor checks
remain authoritative. In opted-in QA, central evidence must also agree.
"""
from dataclasses import dataclass
from datetime import date
from msk_central_consumer_v4 import DailyConsumer


@dataclass(frozen=True)
class DoctorCentralGate:
    reader: DailyConsumer
    as_of: date
    revision: str

    def reconcile(self, frames, symbols, *, now, legacy_result):
        from portfolio_doctor_live import expected_doctor_session
        from portfolio_doctor_bhavcopy import official_daily_bar_matches
        confirmed,repaired,conflicts=legacy_result
        confirmed,repaired,conflicts=set(confirmed),dict(repaired),dict(conflicts)
        # Do not fill gaps, reverse a legacy conflict or authorize an
        # unconfirmed provider frame. Central QA can only narrow acceptance.
        candidates=tuple(s for s in dict.fromkeys(symbols)
                         if s not in conflicts and (s in confirmed or s in repaired))
        if not candidates:
            return confirmed,repaired,conflicts
        expected=expected_doctor_session(now)
        try:
            central=self.reader.read("doctor",candidates,session=expected,
                          as_of=self.as_of,revision=self.revision)
        except Exception:
            central={}
        for sym in candidates:
            record=central.get(sym)
            bar=getattr(record,"bar",None)
            frame=repaired.get(sym,frames.get(sym))
            accepted=False
            if (getattr(record,"status",None)=="verified_shadow_bar" and bar is not None
                    and bar.symbol==sym and bar.session==expected):
                try:
                    row={"Open":bar.open,"High":bar.high,"Low":bar.low,
                         "Close":bar.close,"Volume":bar.volume}
                    accepted=(frame is not None and not frame.empty
                        and frame.index[-1].date()==expected
                        and official_daily_bar_matches(frame.iloc[-1],row))
                except (ValueError,TypeError,AttributeError,IndexError):
                    pass
            if not accepted:
                confirmed.discard(sym)
                repaired.pop(sym,None)
                # No safe prior/current pair supplied; Doctor must withhold,
                # not attempt a price patch or fall back to freshness alone.
                conflicts[sym]=(None,None)
        return confirmed,repaired,conflicts
