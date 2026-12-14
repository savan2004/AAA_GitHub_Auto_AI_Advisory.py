"""Actual public-sector acceptance; no database writes or Telegram sends."""
import hashlib
import logging
import math
import statistics
import tempfile
from pathlib import Path
from decimal import Decimal
import os

def main():
    if os.getenv("MSK_RESEARCH_ONLY")!="1":
        raise RuntimeError("Public research-only acceptance required")
    logging.basicConfig(level=logging.INFO)
    from sector_report import collect, assemble, build_pdf, _last_completed_session, INDICES
    from sector_report_snapshot import _check_metadata, _check_file
    from pypdf import PdfReader
    session=_last_completed_session()
    histories=collect()
    report=assemble(histories)
    _check_metadata(report,expected=session)
    if not {"Nifty 50", "Nifty Bank"} <= report["tech"].keys() or not report["charts"]["nifty"]:
        raise ValueError("Nifty 50 and Bank Nifty technicals or Nifty chart missing")
    # Independent arithmetic cross-check on the admitted histories: latest
    # returns and EMA recurrence; no reuse of the report's calculation helpers.
    checked=0
    for name,row in report["idx"].items():
        c=[Decimal(str(x)) for x in histories[row["tkr"]]["Close"]]
        for period,field in ((1,"chg"),(5,"r1w"),(21,"r1m"),(63,"r3m")):
            expected=float((c[-1]/c[-period-1]-1)*100)
            if abs(float(row[field])-expected)>.050000001:
                raise ValueError("Independent return calculation mismatch: "+name+" "+field)
            checked+=1
        for period,field in ((50,"ema50"),(200,"ema200")):
            if len(c)<period:
                if row[field] is not None:
                    raise ValueError("Insufficient history indicator fabricated")
                continue
            alpha=Decimal(2)/Decimal(period+1)
            ema=c[0]
            for value in c[1:]:
                ema=alpha*value+(1-alpha)*ema
            if abs(float(ema)-float(row[field]))>max(.00001,abs(float(ema))*1e-10):
                raise ValueError("Independent EMA calculation mismatch: "+name+" "+field)
            checked+=1
    # Recalculate price-only indicators from the verified OHLC for both
    # broad indices. Wilder seeds use the first fourteen observations.
    def wilder_last(values):
        result = statistics.mean(values[:14])
        for value in values[14:]:
            result = (13 * result + value) / 14
        return result

    for name in ("Nifty 50", "Nifty Bank"):
        frame = histories[report["idx"][name]["tkr"]]
        high, low, close = (frame[k].tolist() for k in ("High", "Low", "Close"))
        ranges = [high[0] - low[0]] + [
            max(h - l, abs(h - p), abs(l - p)) for h, l, p in zip(high[1:], low[1:], close)
        ]
        moves = [b - a for a, b in zip(close, close[1:])]
        gain = wilder_last([max(change, 0.0) for change in moves])
        loss = wilder_last([max(-change, 0.0) for change in moves])
        rsi = 100 * gain / (gain + loss) if gain + loss else 50.0
        tech = report["tech"][name]
        estimates = {"atr": (wilder_last(ranges), 0.005000001), "rsi": (rsi, 0.050000001)}
        for field, (expected, tolerance) in estimates.items():
            if not math.isclose(tech[field], expected, rel_tol=0, abs_tol=tolerance):
                raise ValueError(f"Independent {field} calculation mismatch: {name}")
            checked += 1
        if "vol_ratio" in tech or not math.isfinite(tech["adx"]):
            raise ValueError(f"Unexpected volume or missing directional indicator: {name}")
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)/"sector_acceptance.pdf"
        build_pdf(report,str(path))
        pages,size=_check_file(path,session=session)
        reader=PdfReader(str(path),strict=True)
        combined=" ".join(" ".join((p.extract_text() or "").split()) for p in reader.pages)
        for heading in ("Sector rotation scorecard","Sector breadth","Top gainers","Top decliners","Methodology",
                        "Index Technical View", "Other broad indices"):
            if heading not in combined:
                raise ValueError("Missing report exhibit "+heading)
        print("MSK_SECTOR_RELEASE_ACCEPTANCE session=%s indices=%d/%d equities=%d/%d independent_calculations=%d pages=%d bytes=%d sha256=%s production=false" %
          (session,*report["index_coverage"],report["n_unique"],report["n_configured"],checked,pages,size,hashlib.sha256(path.read_bytes()).hexdigest()),flush=True)

if __name__=="__main__":
    main()
