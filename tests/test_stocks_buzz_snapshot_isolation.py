"""Regression: V4 archive rollout must not block Stocks Buzz snapshot creation."""
import os
import sys
import types
import unittest
from unittest.mock import Mock, patch

import stocks_buzz_snapshot as snapshot


class StocksBuzzSnapshotIsolationTests(unittest.TestCase):
    def test_scheduled_buzz_scan_uses_product_path_without_v4_transport(self):
        result = {"data_session": "2026-12-09", "downloaded": 900,
                  "universe_size": 1000}
        scan = Mock(return_value=result)
        save = Mock(return_value="digest")
        missing = Mock(return_value=None)
        fake_buzz = types.SimpleNamespace(run_scan=scan)
        with patch.dict(os.environ, {"MSK_V4_ARCHIVE_MODE": "writer",
                                     "MSK_RESEARCH_ONLY": "1"}), \
             patch.dict(sys.modules, {"msk_central_archive_transport_v4": None,
                                      "stocks_buzz": fake_buzz}), \
             patch.object(snapshot, "load_verified_scan", missing), \
             patch.object(snapshot, "save_verified_scan", save):
            snapshot.main()
        missing.assert_called_once_with()
        scan.assert_called_once_with(save_snapshot=False)
        save.assert_called_once_with(result)


if __name__ == "__main__":
    unittest.main()
