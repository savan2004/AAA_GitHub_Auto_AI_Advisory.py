"""Offline acceptance for the chart-free single-page MSK research PDF."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from pypdf import PdfReader

import report_generator as rg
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


class SinglePageResearchPDF(unittest.TestCase):
    def test_generates_exactly_one_chart_free_pdf_with_sources_and_digest(self):
        report = sample_report()
        with tempfile.TemporaryDirectory() as tmp:
            output = str(Path(tmp) / "report.pdf")
            with patch.object(rg, "collect_inputs", return_value={"df": list(range(200)), "stm": report["stm"]}), \
                 patch.object(rg, "assemble", return_value=report):
                meta = build_single_page_research_pdf("TESTCO", output)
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
            with patch.object(rg, "collect_inputs", return_value={"df": list(range(200)), "stm": report["stm"]}), \
                 patch.object(rg, "assemble", return_value=report):
                with self.assertRaisesRegex(ValueError, "quarter_filing_mismatch"):
                    build_single_page_research_pdf("TESTCO", str(Path(tmp) / "report.pdf"))

    def test_rejects_insufficient_price_and_statement_coverage_before_assembly(self):
        for df, stm, reason in [
            ([], sample_report()["stm"], "need_200_completed_price_sessions"),
            (object(), {"years": [], "quarters": []}, "need_three_verified_annual_statements"),
        ]:
            with tempfile.TemporaryDirectory() as tmp:
                with patch.object(rg, "collect_inputs", return_value={"df": df, "stm": stm}), \
                     patch.object(rg, "assemble") as assemble:
                    with self.assertRaisesRegex(ValueError, reason):
                        build_single_page_research_pdf("TESTCO", str(Path(tmp) / "report.pdf"))
                    assemble.assert_not_called()


if __name__ == "__main__":
    unittest.main()
