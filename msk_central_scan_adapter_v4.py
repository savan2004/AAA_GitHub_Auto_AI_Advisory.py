"""Opt-in daily evidence agreement for public scanner consumers, not signals."""
from dataclasses import dataclass
from datetime import date
from msk_central_consumer_v4 import DailyConsumer

@dataclass(frozen=True)
class ScanCentralGate:
    reader: DailyConsumer
    as_of: date
    revision: str

    def matches(self, product, symbol, frame, *, session):
        from portfolio_doctor_bhavcopy import official_daily_bar_matches
        try:
            if product not in ("top5","stocks_buzz","scanner") or not isinstance(self.reader,DailyConsumer):
                return False
            day=date.fromisoformat(str(session))
            record=self.reader.read(product,[symbol],session=day,as_of=self.as_of,revision=self.revision)[symbol]
            bar=record.bar
            if (record.status!="verified_shadow_bar" or bar is None or bar.symbol!=symbol
                    or bar.isin!=self.reader.identities[symbol] or bar.session!=day
                    or frame is None or frame.empty or frame.index[-1].date()!=day):
                return False
            return official_daily_bar_matches(frame.iloc[-1],{"Open":bar.open,"High":bar.high,
                   "Low":bar.low,"Close":bar.close,"Volume":bar.volume})
        except Exception:
            return False
