"""Optional Stock Research PDF central evidence check. Never replaces history."""
from dataclasses import dataclass
from datetime import date
from msk_central_consumer_v4 import DailyConsumer

@dataclass(frozen=True)
class ResearchCentralGate:
    reader: DailyConsumer
    as_of: date
    revision: str

    def matches(self, symbol, frame, *, expected_session):
        from portfolio_doctor_bhavcopy import official_daily_bar_matches
        try:
            if not isinstance(self.reader,DailyConsumer) or type(self.as_of) is not date:
                return False
            session=date.fromisoformat(str(expected_session))
            result=self.reader.read("research_pdf",[symbol],session=session,
                      as_of=self.as_of,revision=self.revision)[symbol]
            bar=result.bar
            if (result.status!="verified_shadow_bar" or bar is None or bar.symbol!=symbol
                    or bar.isin!=self.reader.identities[symbol] or bar.session!=session
                    or frame is None or frame.empty or frame.index[-1].date()!=session):
                return False
            row={"Open":bar.open,"High":bar.high,"Low":bar.low,
                 "Close":bar.close,"Volume":bar.volume}
            return official_daily_bar_matches(frame.iloc[-1],row)
        except Exception:
            return False
