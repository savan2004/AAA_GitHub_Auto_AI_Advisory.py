"""Regression tests for safe market-data provider diagnostics."""
import unittest
from unittest.mock import patch

import pandas as pd

import market_data


class MarketDataResponseDiagnosticsTests(unittest.TestCase):
    @patch("yfinance.download", return_value=pd.DataFrame())
    @patch("market_data.logger.warning")
    def test_empty_yahoo_response_logs_shape_without_exposing_payload(self, warning, download):
        result = market_data._download_chunk(["DMART.NS"], "1y", retries=0)
        self.assertEqual(result, {})
        download.assert_called_once()
        warning.assert_called_once()
        message = str(warning.call_args.args[0])
        self.assertIn("yielded no ticker frames", message)
        self.assertIn("period=%s", message)
        self.assertNotIn("Close", message)


if __name__ == "__main__":
    unittest.main()
