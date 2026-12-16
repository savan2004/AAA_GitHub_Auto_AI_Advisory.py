"""Bounded official NSE input acquisition for hosted public EOD verification."""
from time import sleep
from urllib.error import HTTPError

from msk_doctor_daily_v4 import DoctorDailyRows
from scripts.msk_central_500_evidence import fetch


def load_official_eod(symbols, now, *, transport=fetch, pause=sleep):
    """Retry the same master and archive dates without combining partial inputs."""
    wanted = set(symbols)

    def download(url, limit):
        try:
            raw = transport(url, limit)
        except (OSError, ValueError) as error:
            status = error.code if isinstance(error, HTTPError) else None
            print(f"MSK_OFFICIAL_FETCH url={url} error={type(error).__name__} status={status}", flush=True)
            raise
        print(f"MSK_OFFICIAL_FETCH url={url} bytes={len(raw)}", flush=True)
        return raw

    for attempt in range(1, 4):
        # The resolver caches empty reads. Retry with a fresh resolver, the
        # same as-of time, and the same required identities.
        reference = DoctorDailyRows(symbols, now, get=download)
        current, previous = reference.sessions
        official = reference(current, symbols)
        prior = reference(previous, symbols)
        print(
            f"MSK_OFFICIAL_EOD_ATTEMPT attempt={attempt} identities={len(reference.listings)}/{len(wanted)} "
            f"current={current} coverage={len(official)}/{len(wanted)} "
            f"previous={previous} coverage={len(prior)}/{len(wanted)}",
            flush=True,
        )
        if set(official) == set(prior) == wanted:
            # The current archive's PREV_CLOSE field is not a sufficient
            # session-continuity authority: some NSE archive variants expose
            # a stale/misaligned value. The independently loaded prior
            # session close is the exact reference for the current session.
            official = {
                symbol: dict(row, PreviousClose=prior[symbol]["Close"])
                for symbol, row in official.items()
            }
            return official, prior
        if attempt < 3:
            pause(attempt)
    raise RuntimeError("Incomplete V4 final archive identity/coverage; no release approval")
