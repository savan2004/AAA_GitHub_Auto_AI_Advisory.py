"""Default-off Smart Chart daily evidence gate; no intraday or signal approval."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from msk_central_consumer_v4 import DailyConsumer

@dataclass(frozen=True)
class SmartChartCentralGate:
    reader: DailyConsumer
    as_of: date
    revision: str

    def matches(self, ticker, frame, *, session):
        import re
        from portfolio_doctor_bhavcopy import official_daily_bar_matches
        try:
            if (not isinstance(self.reader,DailyConsumer) or type(self.as_of) is not date
                    or not re.fullmatch(r"[A-Z0-9&._-]{1,25}\.NS",ticker)):
                return False
            symbol=ticker[:-3]
            expected=date.fromisoformat(str(session))
            result=self.reader.read("smart_chart",[symbol],session=expected,
                     as_of=self.as_of,revision=self.revision)[symbol]
            bar=result.bar
            if (result.status!="verified_shadow_bar" or bar is None or bar.symbol!=symbol
                    or bar.isin!=self.reader.identities[symbol] or bar.session!=expected
                    or frame is None or frame.empty or frame.index[-1].date()!=expected):
                return False
            row={"Open":bar.open,"High":bar.high,"Low":bar.low,
                 "Close":bar.close,"Volume":bar.volume}
            return official_daily_bar_matches(frame.iloc[-1],row)
        except Exception:
            return False
