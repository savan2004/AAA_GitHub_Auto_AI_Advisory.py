"""Chart failures stay generic at the public boundary; provider diagnostics are never returned."""
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from chart_integration import ChartGenerator


class ChartRealFailureDiagnosticTests(unittest.TestCase):
    def test_provider_diagnostics_are_not_returned_to_customer(self):
        secret = "https://provider.invalid/private?token=DO_NOT_DISCLOSE"
        with tempfile.TemporaryDirectory() as folder:
            generator = ChartGenerator(script_path="gen_smart_stock_chart.py",
                                       output_dir=folder)
            process = subprocess.CompletedProcess(
                args=["python", "gen_smart_stock_chart.py"], returncode=1,
                stdout="SCAN: sample 60/501\n",
                stderr="7 Failed downloads:\nYahoo partial failure\n[ERROR] " + secret,
            )
            with patch("chart_integration.subprocess.run", return_value=process):
                ok, message, path = generator.generate("SBIN.NS", "SBIN")
            self.assertFalse(ok)
            self.assertIsNone(path)
            self.assertEqual(message, "Chart subprocess failed.")
            self.assertNotIn("provider.invalid", message)
            self.assertNotIn("DO_NOT_DISCLOSE", message)
            self.assertNotIn("7 Failed downloads", message)

    def test_missing_stderr_returns_generic_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            generator = ChartGenerator(script_path="gen_smart_stock_chart.py",
                                       output_dir=folder)
            process = subprocess.CompletedProcess(
                args=["python", "gen_smart_stock_chart.py"], returncode=1,
                stdout="", stderr="",
            )
            with patch("chart_integration.subprocess.run", return_value=process):
                ok, message, path = generator.generate("SBIN.NS", "SBIN")
            self.assertFalse(ok)
            self.assertEqual(message, "Chart subprocess failed.")
            self.assertIsNone(path)


if __name__ == "__main__":
    unittest.main()
