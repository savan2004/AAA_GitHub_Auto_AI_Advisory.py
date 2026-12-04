"""Default-off additional Builder evidence gate; never replaces issuer approval."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from msk_central_consumer_v4 import DailyConsumer, MAX_SYMBOLS_PER_READ

@dataclass(frozen=True)
class BuilderCentralGate:
    reader: DailyConsumer
    as_of: date
    revision: str

    def require_match(self, candidates, *, session):
        if not isinstance(self.reader, DailyConsumer) or type(self.as_of) is not date:
            raise ValueError("explicit central reader required")
        candidates=tuple(candidates)
        if not 1<=len(candidates)<=20 or len({c.symbol for c in candidates})!=len(candidates):
            raise ValueError("invalid candidate batch")
        for start in range(0,len(candidates),MAX_SYMBOLS_PER_READ):
            batch=candidates[start:start+MAX_SYMBOLS_PER_READ]
            try:
                results=self.reader.read("builder",[c.symbol for c in batch],
                      session=session,as_of=self.as_of,revision=self.revision)
                for candidate in batch:
                    result=results[candidate.symbol]
                    bar=result.bar
                    if (result.status!="verified_shadow_bar" or bar is None
                            or bar.symbol!=candidate.symbol or bar.isin!=candidate.isin
                            or bar.session!=session or candidate.close_date!=session
                            or not isinstance(candidate.close_rupees,Decimal)
                            or bar.close!=candidate.close_rupees):
                        raise ValueError("central price evidence disagrees")
            except Exception:
                raise ValueError("central price evidence unavailable or disagrees") from None
