"""Synthetic fixtures only: verify central PDF receipt reuse and withholding."""
import csv,io,tempfile,unittest,zipfile
from datetime import date
from pathlib import Path
from unittest.mock import Mock,patch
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
        self.assertEqual(get.call_count,2*len(ARCHIVES))
        self.assertEqual(b.reference(date(2026,12,1),["ONE"]),{})
        self.assertEqual(get.call_count,2*len(ARCHIVES))

    def test_shared_archive_rechecked_for_each_request(self):
        get = Mock(return_value=archive(DAY, wrong=True))
        cache = {}
        first = self.setup_bridge(get, cache)
        self.assertIn("TWO", first.reference(DAY, ["TWO"]))
        second = self.setup_bridge(get, cache)
        self.assertEqual(second.reference(DAY, ["ONE"]), {})
        self.assertIn("TWO", second.reference(DAY, ["TWO"]))
        get.assert_called_once()

    @patch("time.sleep", return_value=None)
    def test_transient_empty_master_recovered_without_identity_substitution(self,pause):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        listing={s:(i,date(2020,1,1)) for s,i in IDENTITIES.items()}
        master=Mock(side_effect=[({},{}),(listing,{"source":"fixture"})])
        get=Mock(return_value=archive(DAY))
        bridge=CentralPDFEvidence(tuple(IDENTITIES),workdir=Path(tmp.name),as_of=DAY,
            completed_session=lambda d:d==DAY,get=get,master=master)
        self.assertEqual(set(bridge.reference(DAY,tuple(IDENTITIES))),set(IDENTITIES))
        self.assertEqual(master.call_count,2)
        get.assert_called_once()

    @patch("time.sleep", return_value=None)
    def test_transient_archive_failure_retries_same_session_only(self,pause):
        get=Mock(side_effect=[OSError("temporary") for _ in ARCHIVES]+[archive(DAY)])
        bridge=self.setup_bridge(get)
        self.assertEqual(set(bridge.reference(DAY,tuple(IDENTITIES))),set(IDENTITIES))
        self.assertEqual(get.call_count,len(ARCHIVES)+1)
        self.assertTrue(all(DAY.strftime("%Y%m%d") in c.args[0] for c in get.call_args_list))
        bridge.reference(DAY,["ONE"])
        self.assertEqual(get.call_count,len(ARCHIVES)+1)

    @patch("time.sleep", return_value=None)
    def test_missing_master_is_bounded_and_never_downloads_archive(self,pause):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        master=Mock(return_value=({},{}))
        get=Mock()
        bridge=CentralPDFEvidence(tuple(IDENTITIES),workdir=Path(tmp.name),as_of=DAY,
            completed_session=lambda d:d==DAY,get=get,master=master)
        self.assertEqual(bridge.reference(DAY,tuple(IDENTITIES)),{})
        self.assertEqual(master.call_count,3)
        get.assert_not_called()
