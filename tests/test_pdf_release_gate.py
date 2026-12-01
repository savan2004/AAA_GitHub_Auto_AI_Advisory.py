"""Offline production PDF publication acceptance using synthetic financials.

Never treats PDF structure as proof that issuer accounting values were audited.
"""
import os
os.environ.setdefault("TELEGRAM_TOKEN", "123:synthetic-test")
os.environ.setdefault("MPLBACKEND", "Agg")

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fixtures import strong
import report_generator as rg
from pdf_release_gate import validate_research_pdf, ResearchPDFRefused


class PDFReleaseGateTests(unittest.TestCase):
    def test_pdf_cannot_claim_same_day_completed_eod_before_1600_ist(self):
        from pdf_release_gate import verify_eod_cover_timestamp
        invalid = "Prepared by: MSK Bot · 23-Nov-2026 15:27 IST · Price: EOD session 23-Nov-2026"
        with self.assertRaisesRegex(ResearchPDFRefused, "EOD timestamp"):
            verify_eod_cover_timestamp(invalid)
        with self.assertRaisesRegex(ResearchPDFRefused, "EOD timestamp"):
            verify_eod_cover_timestamp(
                "Prepared by: MSK Bot · 23-Nov-2026 16:20 IST · Price: EOD session 24-Nov-2026")
        verify_eod_cover_timestamp(
            "Prepared by: MSK Bot · 23-Nov-2026 16:01 IST · Price: EOD session 23-Nov-2026")
        verify_eod_cover_timestamp(
            "Prepared by: MSK Bot · 23-Nov-2026 15:27 IST · Price: EOD session 20-Nov-2026")

    def test_actual_nine_section_pdf_is_readable_and_financially_disclaimed(self):
        fixture = strong()
        assembled = rg.assemble(fixture, use_ai=False)
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "STRONGCO-report.pdf"
            try:
                rg.build_pdf(assembled, str(path))
                review = validate_research_pdf(path, expected_symbol="STRONGCO")
                self.assertGreaterEqual(review["pages"], 8)
                self.assertGreater(review["bytes"], 25000)
                self.assertEqual(review["status"], "structure_and_disclosure_only")
                self.assertFalse(review["issuer_filing_verified"])
                self.assertFalse(review["real_data_reconciled"])
                self.assertFalse(review["telegram_delivered"])
                with self.assertRaisesRegex(ResearchPDFRefused, "identity"):
                    validate_research_pdf(path, expected_symbol="WRONGCO")
                with self.assertRaisesRegex(ResearchPDFRefused, "identity"):
                    validate_research_pdf(path, expected_symbol="TRONGCO")
                with self.assertRaisesRegex(ResearchPDFRefused, "identity"):
                    validate_research_pdf(path, expected_symbol="STRONGCOX")
            finally:
                for key in ("tech_price", "tech_momentum", "tech",
                            "quarterly"):
                    f = (assembled.get("ch") or {}).get(key)
                    if isinstance(f, str):
                        Path(f).unlink(missing_ok=True)

    def test_invalid_empty_corrupt_or_too_short_pdf_never_released(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "bad.pdf"
            for payload in (b"", b"%PDF-1.5", b"not a document"):
                path.write_bytes(payload)
                with self.subTest(payload=payload):
                    with self.assertRaises(ResearchPDFRefused):
                        validate_research_pdf(path)
            with self.assertRaisesRegex(ResearchPDFRefused, "missing"):
                validate_research_pdf(Path(td) / "absent.pdf")

    def test_stale_price_series_cannot_start_live_research(self):
        from datetime import date
        import pandas as pd
        frame = pd.DataFrame({
            "Open": [100.] * 80, "High": [101.] * 80,
            "Low": [99.] * 80, "Close": [100.] * 80,
            "Volume": [1000] * 80,
        }, index=pd.bdate_range(end=date(2025, 7, 15), periods=80))
        with patch("data_engine.get_hist", return_value=frame), \
             patch("yfinance.download", return_value=pd.DataFrame()):
            with self.assertRaisesRegex(ValueError, "stale or unverified"):
                rg.collect_inputs("SBIN")

    def test_compact_reflow_produces_real_readable_eight_page_report(self):
        fixture = strong()
        assembled = rg.assemble(fixture, use_ai=False)
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "STRONGCO-compact.pdf"
            try:
                rg.build_pdf(assembled, str(path), compact=True)
                quality = validate_research_pdf(path, expected_symbol="STRONGCO")
                self.assertGreaterEqual(quality["pages"], 8)
                self.assertGreater(quality["bytes"], 25000)
            finally:
                for key in ("tech_price", "tech_momentum", "tech", "quarterly"):
                    f = (assembled.get("ch") or {}).get(key)
                    if isinstance(f, str):
                        Path(f).unlink(missing_ok=True)

    def test_appendix_overflow_keeps_sources_and_disclosure_on_final_page(self):
        from io import BytesIO
        from pypdf import PdfReader
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate, Spacer

        report = dict(stm=None, fv={}, t={"bars": 0}, sh=[], peers=[], ai_note=False)
        output = BytesIO()
        doc = SimpleDocTemplate(output, pagesize=A4, topMargin=13 * mm,
                                bottomMargin=15 * mm, leftMargin=14 * mm,
                                rightMargin=14 * mm)
        # Leave enough space to start the appendix, but not to finish it.
        story = [Spacer(1, 165 * mm)]
        rg._appendix(report, story)
        doc.build(story)
        pages = PdfReader(output).pages
        self.assertEqual(len(pages), 2)
        final = pages[-1].extract_text()
        self.assertIn("Data sources & completeness", final)
        self.assertIn("Glossary", final)
        self.assertIn("Disclaimer.", final)
        self.assertGreaterEqual(len(final.strip()), 1100)

    def test_orphan_last_page_is_reflowed_once_then_fully_rechecked(self):
        built = []
        def pdf_build(R, path, *, compact=False):
            built.append(compact)
            Path(path).write_bytes(b"%PDF-" + b"x" * 30000)
        with tempfile.TemporaryDirectory() as td, \
             patch.object(rg, "OUTPUT_DIR", td), \
             patch.object(rg, "collect_inputs", return_value={}), \
             patch.object(rg, "assemble", return_value={"name": "SBIN"}), \
             patch.object(rg, "build_pdf", side_effect=pdf_build), \
             patch("pdf_release_gate.validate_research_pdf",
                   side_effect=[ResearchPDFRefused("Nearly blank trailing research PDF page"),
                                {"pages": 8, "bytes": 30005}]) as gate:
            ok, report, name = rg.generate_stock_report_pdf("SBIN")
            self.assertTrue(ok)
            self.assertEqual(name, "SBIN")
            self.assertTrue(Path(report).exists())
            self.assertEqual(built, [False, True])
            self.assertEqual(gate.call_count, 2)

    def test_reflow_does_not_publish_when_second_gate_refuses(self):
        built = []
        def pdf_build(R, path, *, compact=False):
            built.append(compact)
            Path(path).write_bytes(b"%PDF-" + b"x" * 30000)
        with tempfile.TemporaryDirectory() as td, \
             patch.object(rg, "OUTPUT_DIR", td), \
             patch.object(rg, "collect_inputs", return_value={}), \
             patch.object(rg, "assemble", return_value={"name": "SBIN"}), \
             patch.object(rg, "build_pdf", side_effect=pdf_build), \
             patch("pdf_release_gate.validate_research_pdf",
                   side_effect=ResearchPDFRefused("Nearly blank trailing research PDF page")) as gate:
            ok, error, name = rg.generate_stock_report_pdf("SBIN")
            self.assertFalse(ok)
            self.assertIn("withheld", error)
            self.assertEqual(built, [False, True])
            self.assertEqual(gate.call_count, 2)
            self.assertFalse(list(Path(td).glob("*.pdf")))

    def test_invalid_generated_report_is_deleted_before_sender_receives_success(self):
        with tempfile.TemporaryDirectory() as td, \
             patch.object(rg, "collect_inputs", return_value={}), \
             patch.object(rg, "assemble", return_value={
                 "name": "STRONGCO"
             }), \
             patch.object(rg, "OUTPUT_DIR", td), \
             patch.object(rg, "build_pdf",
                          side_effect=lambda R, path: Path(path).write_bytes(
                              b"%PDF-1.5\ninvalid placeholder")):
            ok, message, name = rg.generate_stock_report_pdf("STRONGCO")
            self.assertFalse(ok)
            self.assertIn("withheld", message)
            self.assertIn("size outside delivery bounds", message)
            self.assertFalse(list(Path(td).glob("*.pdf")))

    def test_unique_files_for_same_symbol_and_partial_render_cleanup(self):
        def write_ok(R, path, **kwargs):
            Path(path).write_bytes(b"%PDF-" + b"x" * 30000)

        with tempfile.TemporaryDirectory() as td, \
             patch.object(rg, "OUTPUT_DIR", td), \
             patch.object(rg, "collect_inputs", return_value={}), \
             patch.object(rg, "assemble", return_value={"name": "SBIN"}), \
             patch.object(rg, "build_pdf", side_effect=write_ok), \
             patch("pdf_release_gate.validate_research_pdf",
                   return_value={"pages": 8, "bytes": 30005}):
            first = rg.generate_stock_report_pdf("SBIN")
            second = rg.generate_stock_report_pdf("SBIN")
            self.assertTrue(first[0] and second[0])
            self.assertNotEqual(first[1], second[1])
            self.assertTrue(Path(first[1]).exists() and Path(second[1]).exists())
            Path(first[1]).unlink()
            Path(second[1]).unlink()

            def partial_then_fail(R, path, **kwargs):
                write_ok(R, path)
                raise RuntimeError("synthetic render failure")
            with patch.object(rg, "build_pdf", side_effect=partial_then_fail):
                self.assertFalse(rg.generate_stock_report_pdf("SBIN")[0])
            self.assertFalse(list(Path(td).glob("*.pdf")))
            self.assertTrue(rg.generate_stock_report_pdf("SBIN")[0])

    def test_overlapping_generation_does_not_start_second_pipeline(self):
        self.assertTrue(rg._REPORT_GENERATION_LOCK.acquire(blocking=False))
        try:
            with patch.object(rg, "collect_inputs") as collect:
                ok, error, _ = rg.generate_stock_report_pdf("SBIN")
                self.assertFalse(ok)
                self.assertIn("busy", error)
                collect.assert_not_called()
        finally:
            rg._REPORT_GENERATION_LOCK.release()

    def test_invalid_ticker_never_opens_a_file(self):
        with patch.object(rg, "collect_inputs") as collect:
            self.assertFalse(rg.generate_stock_report_pdf("../bad/path")[0])
            collect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
