"""Synthetic fixtures only: verify central PDF receipt reuse and withholding."""
import csv,io,tempfile,unittest,zipfile
from datetime import date
from pathlib import Path
from unittest.mock import Mock
from msk_central_pdf_evidence_v4 import CentralPDFEvidence
from scripts.msk_central_500_evidence import ARCHIVES

DAY=date(2026,11,30)
IDENTITIES={"ONE":"INE009A01021","TWO":"INE002A01018"}

def archive(day,*,wrong=False):
    f=io.StringIO()
    w=csv.writer(f)
    w.writerow(("TradDt","TckrSymb","SctySrs","ISIN","OpnPric","HghPric","LwPric","ClsPric","TtlTradgVol","PrvsClsgPric"))
    for s,i in IDENTITIES.items():
        w.writerow((day.isoformat(),s,"EQ","INE000A01021" if wrong and s=="ONE" else i,100,104,98,102,1234,101))
    for n in range(400):
        w.writerow((day.isoformat(),f"FIX{n}","EQ",f"IN{n:010d}",10,11,9,10,100,10))
    b=io.BytesIO()
    with zipfile.ZipFile(b,"w",zipfile.ZIP_DEFLATED) as z:
        z.writestr("fixture.csv",f.getvalue())
    return b.getvalue()

class CentralPDFTests(unittest.TestCase):
    def setup_bridge(self,get,archive_cache=None):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        return CentralPDFEvidence(tuple(IDENTITIES),workdir=Path(tmp.name),as_of=DAY,
            completed_session=lambda d:d==DAY,get=get,archive_cache=archive_cache,
            master=lambda **kw:({s:(i,date(2020,1,1)) for s,i in IDENTITIES.items()},{"source":"fixture"}))
    def test_batch_reuse_no_independent_download(self):
        get=Mock(return_value=archive(DAY))
        b=self.setup_bridge(get)
        rows=b.reference(DAY,["ONE","TWO"])
        self.assertEqual(set(rows),set(IDENTITIES))
        self.assertEqual(rows["ONE"]["PreviousClose"],101)
        self.assertEqual(b.reference(DAY,["ONE"]),{"ONE":rows["ONE"]})
        get.assert_called_once_with(ARCHIVES[0].format(day=DAY.strftime("%Y%m%d")),4_000_000)
    def test_wrong_identity_withheld(self):
        get=Mock(return_value=archive(DAY,wrong=True));b=self.setup_bridge(get)
        self.assertEqual(set(b.reference(DAY,["ONE","TWO"])),{"TWO"})
        get.assert_called_once()
    def test_transport_failure_not_repeated_or_fabricated(self):
        get=Mock(side_effect=OSError);b=self.setup_bridge(get)
        self.assertEqual(b.reference(DAY,["ONE"]),{})
        self.assertEqual(b.reference(DAY,["TWO"]),{})
        self.assertEqual(get.call_count,len(ARCHIVES))
        self.assertEqual(b.reference(date(2026,12,1),["ONE"]),{})
        self.assertEqual(get.call_count,len(ARCHIVES))

    def test_shared_archive_rechecked_for_each_request(self):
        get = Mock(return_value=archive(DAY, wrong=True))
        cache = {}
        first = self.setup_bridge(get, cache)
        self.assertIn("TWO", first.reference(DAY, ["TWO"]))
        second = self.setup_bridge(get, cache)
        self.assertEqual(second.reference(DAY, ["ONE"]), {})
        self.assertIn("TWO", second.reference(DAY, ["TWO"]))
        get.assert_called_once()
