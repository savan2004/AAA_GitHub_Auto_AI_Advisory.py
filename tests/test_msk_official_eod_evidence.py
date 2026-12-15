"""Verify hosted public evidence retries without accepting incomplete inputs."""
import unittest
from datetime import datetime
from urllib.error import HTTPError

from msk_central_security_master_v4 import SOURCES
from portfolio_doctor_live import IST, previous_doctor_session
from scripts.msk_central_500_evidence import ARCHIVES
from scripts.msk_official_eod_evidence import load_official_eod
from test_msk_central_pdf_evidence_v4 import archive, DAY, IDENTITIES


class OfficialEodEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 1, 12, tzinfo=IST)
        self.previous = previous_doctor_session(DAY)
        self.sleeps = []
        identities = {**IDENTITIES, **{f"FIX{i}": f"IN{i:010d}" for i in range(400)}}
        self.master = (
            "SYMBOL,NAME OF COMPANY,SERIES,DATE OF LISTING,ISIN NUMBER\n"
            + "".join(f"{s},{s},EQ,01-Jan-2020,{i}\n" for s, i in identities.items())
        ).encode()

    def test_fresh_retry_recovers_failed_master_and_uses_required_sessions(self):
        seen = []

        def transport(url, limit):
            seen.append(url)
            if url in SOURCES:
                if len(seen) <= len(SOURCES):
                    raise HTTPError(url, 503, "unavailable", None, None)
                return self.master
            for day in (DAY, self.previous):
                if url == ARCHIVES[0].format(day=day.strftime("%Y%m%d")):
                    return archive(day)
            self.fail(f"Unexpected source: {url}")

        current, prior = load_official_eod(IDENTITIES, self.now, transport=transport,
                                          pause=self.sleeps.append)
        self.assertEqual(set(current), set(IDENTITIES))
        self.assertEqual(set(prior), set(IDENTITIES))
        self.assertEqual(current["ONE"]["PreviousClose"], prior["ONE"]["Close"])
        self.assertEqual(self.sleeps, [1])
        self.assertEqual(seen[:len(SOURCES)], list(SOURCES))

    def test_wrong_session_and_partial_identity_never_pass(self):
        def transport(url, limit):
            if url in SOURCES:
                return self.master
            return archive(DAY, wrong=True)

        with self.assertRaisesRegex(RuntimeError, "no release approval"):
            load_official_eod(IDENTITIES, self.now, transport=transport, pause=self.sleeps.append)
        self.assertEqual(self.sleeps, [1, 2])

    def test_both_dates_reacquired_after_transient_archive_failure(self):
        calls = []
        counts = {}

        def transport(url, limit):
            calls.append(url)
            if url in SOURCES:
                return self.master
            for day in (DAY, self.previous):
                if url in [template.format(day=day.strftime("%Y%m%d")) for template in ARCHIVES]:
                    counts[day] = counts.get(day, 0) + 1
                    if day == self.previous and counts[day] <= len(ARCHIVES):
                        raise HTTPError(url, 503, "temporary", None, None)
                    return archive(day)
            self.fail(f"Unexpected source: {url}")

        current, prior = load_official_eod(IDENTITIES, self.now, transport=transport,
                                          pause=self.sleeps.append)
        self.assertEqual(set(current), set(IDENTITIES))
        self.assertEqual(set(prior), set(IDENTITIES))
        self.assertEqual(self.sleeps, [1])
        self.assertEqual(counts[DAY], 2)
        self.assertEqual(counts[self.previous], len(ARCHIVES) + 1)
        self.assertEqual(sum(url in SOURCES for url in calls), 2)

    def test_incremental_job_uses_shared_bounded_official_loader(self):
        from pathlib import Path
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/msk-central-public-data-evidence.yml").read_text(encoding="utf-8")
        job = workflow.split("  incremental-evidence:", 1)[1]
        self.assertIn("latest_rows, prior_rows = load_official_eod(symbols, now)", job)
        self.assertIn("official = {prior: prior_rows, session: latest_rows}", job)
        self.assertNotIn("reference = DoctorDailyRows(symbols, now)", job)
        self.assertIn("certified + recovered != len(symbols)", job)
