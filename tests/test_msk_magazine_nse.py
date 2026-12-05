"""NSE primary-source archive collection: offline deterministic tests only."""
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import requests

from scripts.msk_magazine_nse import _decode_source, collect
from scripts.msk_magazine_monthly import generate, validate_evidence

HEADER = b"Index Name,Index Date,Open,High,Low,Closing,Points Change,Change(%),Volume\n"
DATA = HEADER + (
    b"Nifty 50,30-11-2026,25000,25200,24900,25100.25,100.25,0.4,0\n"
    b"Nifty Bank,30-11-2026,60000,61000,59000,60500.50,500.50,0.8,0\n"
    b"Nifty Midcap 150,30-11-2026,22000,22600,21900,22550.75,550.75,2.5,0\n"
    b"Nifty Smallcap 250,30-11-2026,17000,17500,16900,17300.20,300.20,1.7,0\n"
)


class FakeResponse:
    def __init__(self, url, body, bad=False):
        self.url = url
        self.content = body
        self.bad = bad

    def raise_for_status(self):
        if self.bad:
            raise requests.HTTPError("403 forbidden")


class FakeSession:
    def __init__(self, body=DATA, bad=False, redirect=None):
        self.body = body
        self.bad = bad
        self.redirect = redirect
        self.requests = []

    def get(self, url, **kwargs):
        self.requests.append(url)
        self.kwargs = kwargs
        return FakeResponse(self.redirect or url, self.body, self.bad)


class NseCollectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_official_csv_contains_four_required_indices(self):
        rows, meta = _decode_source(DATA)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["value"], "25100.25")
        self.assertEqual(rows[0]["observed"], date(2026, 11, 30))
        self.assertEqual(meta["total_rows"], 4)

    def test_valid_official_archive_creates_source_pack(self):
        session = FakeSession()
        result = collect("2026-12", self.folder, session=session,
                         now=date(2026, 12, 7), lookback_days=0)
        self.assertTrue(result["success"])
        self.assertEqual(result["observations"], 8)
        self.assertTrue((self.folder / "source_pack.json").exists())
        self.assertEqual(len(session.requests), 1)
        self.assertEqual(session.kwargs["timeout"], 15)

    def test_collected_pack_passes_local_byte_consistency(self):
        collect("2026-12", self.folder, session=FakeSession(),
                now=date(2026, 12, 7), lookback_days=0)
        import json
        pack = json.loads((self.folder / "source_pack.json").read_text())
        points, failures = validate_evidence(pack, "2026-12", self.folder,
                                             date(2026, 12, 7))
        self.assertEqual(sum(len(v) for v in points.values()), 8, failures)
        self.assertFalse(failures)

    def test_collected_pack_is_withheld_without_edition_handoff(self):
        collect("2026-12", self.folder, session=FakeSession(),
                now=date(2026, 12, 7), lookback_days=0)
        result = generate(
            "2026-12", self.folder / "out",
            source_pack=self.folder / "source_pack.json",
            source_root=self.folder,
            scheduled=True, now=datetime(2026, 12, 7, 2, 30, tzinfo=timezone.utc),
        )
        # Direct NSE bytes are archived and structurally matched, but the pack
        # has no approved edition-level handoff or independent reviewer receipt.
        # The renderer must therefore show no financial observations.
        self.assertEqual(result["source_consistency_rows"], 0, result["source_failures"])
        self.assertFalse(result["source_handoff_structurally_valid"])
        self.assertFalse(result["source_receipt_structurally_valid"])
        self.assertTrue(any("handoff" in failure.casefold()
                           for failure in result["source_failures"]))
        self.assertTrue(result["mechanical_pdf_checks"]["passed"])
        self.assertFalse(result["publication_allowed"])

    def test_network_403_blocks_figures_and_saves_failures(self):
        result = collect("2026-12", self.folder, session=FakeSession(bad=True),
                         now=date(2026, 12, 7), lookback_days=0)
        self.assertFalse(result["success"])
        self.assertEqual(result["observations"], 0)
        self.assertFalse((self.folder / "source_pack.json").exists())
        self.assertTrue((self.folder / "source_fetch_failures.json").exists())

    def test_failed_refresh_archives_stale_pack_and_removes_active_pointer(self):
        previous = b'{"issue":"2026-12","source_date":"2026-11-30","observations":[{"value":"25100.25"}]}'
        active = self.folder / "source_pack.json"
        active.write_bytes(previous)
        expected_sha = hashlib.sha256(previous).hexdigest()

        result = collect("2026-12", self.folder, session=FakeSession(bad=True),
                         now=date(2026, 12, 7), lookback_days=0)

        self.assertFalse(result["success"])
        self.assertEqual(result["observations"], 0)
        self.assertFalse(active.exists(), "stale pack must not remain the active input")
        archived = self.folder / "stale_source_packs" / f"source_pack_{expected_sha}.json"
        self.assertEqual(archived.read_bytes(), previous)
        failures = json.loads((self.folder / "source_fetch_failures.json").read_text())
        self.assertEqual(failures["stale_source_pack_archived_sha256"], expected_sha)
        self.assertEqual(len(result["failures"]), 2, "both official archive hosts must be recorded")

    def test_output_directory_symlink_rejected_before_network_or_writes(self):
        target = self.folder / "target"
        target.mkdir()
        link = self.folder / "linked-output"
        link.symlink_to(target, target_is_directory=True)
        session = FakeSession()

        with self.assertRaisesRegex(ValueError, "must not be a symlink"):
            collect("2026-12", link, session=session,
                   now=date(2026, 12, 7), lookback_days=0)

        self.assertEqual(session.requests, [], "symlink must fail before download")
        self.assertFalse((target / "source_pack.json").exists(),
                        "symlink target must remain untouched")

    def test_archive_redirect_to_unofficial_domain_rejected(self):
        result = collect("2026-12", self.folder,
                         session=FakeSession(redirect="https://example.com/evil.csv"),
                         now=date(2026, 12, 7), lookback_days=0)
        self.assertFalse(result["success"])
        self.assertEqual(result["observations"], 0)

    def test_index_date_mismatch_rejected(self):
        wrong = DATA.replace(b"30-11-2026", b"27-11-2026")
        result = collect("2026-12", self.folder, session=FakeSession(body=wrong),
                         now=date(2026, 12, 7), lookback_days=0)
        self.assertFalse(result["success"])

    def test_duplicate_names_rejected(self):
        bad = DATA + DATA.splitlines()[1] + b"\n"
        result = collect("2026-12", self.folder, session=FakeSession(body=bad),
                         now=date(2026, 12, 7), lookback_days=0)
        self.assertFalse(result["success"])

    def test_missing_index_rejected(self):
        bad = b"\n".join(DATA.splitlines()[:-1]) + b"\n"
        result = collect("2026-12", self.folder, session=FakeSession(body=bad),
                         now=date(2026, 12, 7), lookback_days=0)
        self.assertFalse(result["success"])

    def test_csv_missing_columns_rejected(self):
        with self.assertRaises(ValueError):
            _decode_source(b"name,close\nNifty 50,30000\n")

    def test_future_issue_rejected(self):
        with self.assertRaises(ValueError):
            collect("2027-01", self.folder, now=date(2026, 12, 7))


if __name__ == "__main__":
    unittest.main()
