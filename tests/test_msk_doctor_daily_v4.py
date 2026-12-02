"""Doctor worker evidence contains public data and lives only for one request."""
from datetime import date, datetime
import unittest
from unittest.mock import Mock

from msk_doctor_daily_v4 import DoctorDailyRows
from portfolio_doctor_live import IST
from test_msk_central_pdf_evidence_v4 import archive, DAY, IDENTITIES


class DoctorDailyTests(unittest.TestCase):
    def test_shared_document_checks_each_identity_and_reuses_rejections(self):
        get = Mock(return_value=archive(DAY, wrong=True))
        rows = {s: (isin, date(2020, 1, 1)) for s, isin in IDENTITIES.items()}
        source = DoctorDailyRows(IDENTITIES, datetime(2026, 12, 1, 12, tzinfo=IST),
                                 get=get, master=Mock(return_value=(rows, {"source": "fixture"})))
        self.assertEqual(source(DAY, ["ONE"]), {})
        self.assertEqual(source(DAY, ["TWO"])["TWO"]["PreviousClose"], 101)
        self.assertEqual(source(date(2026, 12, 1), ["TWO"]), {})
        self.assertEqual(source(DAY, ["UNADMITTED"]), {})
        get.assert_called_once()
