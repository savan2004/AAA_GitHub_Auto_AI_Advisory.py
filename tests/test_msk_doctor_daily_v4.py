"""Doctor worker evidence contains public data and lives only for one request."""
import csv
import io
import zipfile
from datetime import date, datetime
import unittest
from unittest.mock import Mock

from msk_doctor_daily_v4 import DoctorDailyRows
from portfolio_doctor_live import IST
from scripts.msk_central_500_evidence import ARCHIVES
from test_msk_central_pdf_evidence_v4 import archive, DAY, IDENTITIES


def without_symbol(raw, symbol):
    with zipfile.ZipFile(io.BytesIO(raw)) as source:
        name = source.namelist()[0]
        rows = list(csv.DictReader(io.StringIO(source.read(name).decode("utf-8-sig"))))
    fields = list(rows[0])
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    writer.writerows(row for row in rows if row["TckrSymb"] != symbol)
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", zipfile.ZIP_DEFLATED) as target:
        target.writestr(name, output.getvalue())
    return result.getvalue()


class DoctorDailyTests(unittest.TestCase):
    def make_source(self, get):
        rows = {s: (isin, date(2020, 1, 1)) for s, isin in IDENTITIES.items()}
        return DoctorDailyRows(IDENTITIES, datetime(2026, 12, 1, 12, tzinfo=IST),
                               get=get, master=Mock(return_value=(rows, {"source": "fixture"})))

    def test_later_mirror_repairs_partial_first_archive_and_reuses_session_cache(self):
        # The middle mirror is not on the V4 host allowlist; the third is valid.
        get = Mock(side_effect=[archive(DAY, wrong=True), archive(DAY, wrong=True), archive(DAY)])
        source = self.make_source(get)
        self.assertEqual(source(DAY, ["ONE"])["ONE"]["PreviousClose"], 101)
        self.assertEqual(source(DAY, ["TWO"])["TWO"]["PreviousClose"], 101)
        self.assertEqual(source(date(2026, 12, 1), ["TWO"]), {})
        self.assertEqual(source(DAY, ["UNADMITTED"]), {})
        self.assertEqual(get.call_count, 3)

    def test_partial_mirrors_are_never_combined_into_a_fabricated_batch(self):
        full = archive(DAY)
        get = Mock(side_effect=[
            without_symbol(full, "ONE"),
            without_symbol(full, "TWO"),
            without_symbol(full, "ONE"),
        ])
        source = self.make_source(get)
        rows = source(DAY, ["ONE", "TWO"])
        self.assertEqual(set(rows), {"TWO"})
        self.assertEqual(get.call_count, len(ARCHIVES))
        self.assertEqual(source(DAY, ["ONE"]), {})
        self.assertEqual(get.call_count, len(ARCHIVES))
