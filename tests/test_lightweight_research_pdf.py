"""Offline acceptance for the chart-free single-page MSK research PDF."""
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch
from pypdf import PdfReader

from lightweight_research_pdf import build_single_page_research_pdf


def sample_report():
    return {
        "sym": "TESTCO", "name": "Test Company", "sector": "Industrials",
        "generated": "18-Dec-2026 15:00 IST", "price_session": "18-Dec-2026",
        "t": {"ltp": 123.45, "bars": 240, "rsi": 54.2, "trend": "UP",
              "w52l": 90.0, "w52h": 150.0},
        "fv": {"pe": 18.2, "fwd_pe": 16.1, "pb": 2.1, "eps": 6.78,
               "roe": 14.2, "roce": 17.3, "de": 0.3, "mcap": 1_250_000_000},
        "rk": {"level": "Moderate", "ann_vol": 22.1, "beta": 0.91},
        "sc": {"insufficient_evidence": False},
        "flags": {"strengths": ["Positive cash conversion"],
                  "risks": [{"title": "Valuation", "evidence": "P/E above peer median"}]},
        "stm": {
            "source": "Issuer statements",
            "sources": {"years": "Issuer annual filings", "quarters": "Issuer quarterly filings"},
            "years": [
                {"label": "FY24", "revenue": 100, "net_profit": 10, "eps": 5, "opm": 12},
                {"label": "FY25", "revenue": 110, "net_profit": 11, "eps": 5.5, "opm": 13},
                {"label": "FY26", "revenue": 120, "net_profit": 12, "eps": 6, "opm": 14},
            ],
            "quarters": [
                {"label": "Q1 FY26", "revenue": 25, "net_profit": 2, "eps": 1, "opm": 12},
                {"label": "Q2 FY26", "revenue": 27, "net_profit": 2.2, "eps": 1.1, "opm": 13},
                {"label": "Q3 FY26", "revenue": 29, "net_profit": 2.4, "eps": 1.2, "opm": 13},
                {"label": "Q4 FY26", "revenue": 31, "net_profit": 2.6, "eps": 1.3, "opm": 14},
            ],
        },
        "filing_evidence": {"status": "core_match", "source_url": "https://example.com/filing"},
        "annual_evidence": {"status": "core_match"},
    }


def fake_modules(report=None, inputs=None):
    rg = types.ModuleType("report_generator")
    rg._REPORT_GENERATION_LOCK = threading.Lock()
    rg.FONT, rg.BOLD, rg.HAS_RUPEE = "Helvetica", "Helvetica-Bold", False
    rg._rs = lambda value: str(value).replace("₹", "Rs ")
    rg._find_peers = lambda *_a, **_k: (None, [])
    rg.collect_inputs = lambda *_a, **_k: inputs if inputs is not None else {
        "df": list(range(200)), "stm": (report or sample_report())["stm"]}
    rg.build_setup_charts = lambda *_a, **_k: "chart-should-be-skipped"
    rg.render_quarterly_chart = lambda *_a, **_k: "chart-should-be-skipped"
    rg.charts = types.SimpleNamespace(**{
        name: (lambda *_a, **_k: "chart-should-be-skipped")
        for name in ("chart_technical", "chart_relative_and_drawdown", "chart_scorecard",
                     "chart_financials", "chart_shareholding")
    })
    def assemble(_inputs, use_ai=False):
        assert use_ai is False
        assert rg.build_setup_charts() is None
        assert rg.charts.chart_technical() is None
        return report or sample_report()
    rg.assemble = assemble
    sector = types.ModuleType("nifty500_collector")
    sector.get_stock_sector = lambda _symbol: "Industrials"
    return rg, sector


class SinglePageResearchPDF(unittest.TestCase):
    def run_with_fakes(self, report=None, inputs=None, output=None):
        rg, sector = fake_modules(report, inputs)
        with patch.dict("sys.modules", {"report_generator": rg, "nifty500_collector": sector}):
            return build_single_page_research_pdf("TESTCO", output)

    def test_generates_exactly_one_chart_free_pdf_with_sources_and_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = str(Path(tmp) / "report.pdf")
            meta = self.run_with_fakes(output=output)
            reader = PdfReader(output, strict=True)
            self.assertEqual(len(reader.pages), 1)
            text = reader.pages[0].extract_text()
            for expected in ("Test Company", "123.45", "18-Dec-2026", "P/E", "FY26",
                             "Issuer annual filings", "Issuer quarterly filings", "educational"):
                self.assertIn(expected.lower(), text.lower())
            self.assertEqual(meta["pages"], 1)
            self.assertLess(meta["bytes"], 2_000_000)
            self.assertEqual(len(meta["sha256"]), 64)

    def test_rejects_unreconciled_quarter_filing(self):
        report = sample_report()
        report["filing_evidence"] = {"status": "mismatch"}
        with tempfile.TemporaryDirectory() as tmp:
            rg, sector = fake_modules(report)
            with patch.dict("sys.modules", {"report_generator": rg, "nifty500_collector": sector}):
                with self.assertRaisesRegex(ValueError, "quarter_filing_mismatch"):
                    build_single_page_research_pdf("TESTCO", str(Path(tmp) / "report.pdf"))

    def test_rejects_insufficient_price_and_statement_coverage_before_assembly(self):
        for inputs, reason in [
            ({"df": [], "stm": sample_report()["stm"]}, "need_200_completed_price_sessions"),
            ({"df": list(range(200)), "stm": {"years": [], "quarters": []}},
             "need_three_verified_annual_statements"),
        ]:
            with tempfile.TemporaryDirectory() as tmp:
                rg, sector = fake_modules(inputs=inputs)
                called = []
                rg.assemble = lambda *_a, **_k: called.append(True)
                with patch.dict("sys.modules", {"report_generator": rg, "nifty500_collector": sector}):
                    with self.assertRaisesRegex(ValueError, reason):
                        build_single_page_research_pdf("TESTCO", str(Path(tmp) / "report.pdf"))
                self.assertEqual(called, [])


if __name__ == "__main__":
    unittest.main()
