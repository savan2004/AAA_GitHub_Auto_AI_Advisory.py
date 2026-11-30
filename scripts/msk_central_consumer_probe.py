"""Public INFY-only central consumer shadow acceptance, no customer data."""
import argparse
from datetime import date, datetime, timezone
from pathlib import Path
import tempfile
import json

from msk_central_consumer_v4 import DailyConsumer, daily_keys, PRODUCTS
from msk_central_daily_document_v4 import OfficialDailyDocument
from msk_central_shadow_store_v4 import ShadowEvidenceStore, collect_batch
from scripts.msk_central_500_evidence import ROSTERS, ARCHIVES, fetch, _roster_details
from msk_central_evidence_v4 import official_url


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--session",required=True,type=date.fromisoformat)
    args=parser.parse_args()
    session=args.session
    observed=datetime.now(timezone.utc).date()
    # This is a retrospective, already reviewed session from #300's fixed
    # pilot, not a dynamic trading calendar or production availability gate.
    if session!=date(2026,11,27) or session>=observed:
        parser.error("only reviewed completed pilot session supported")
    identities,series={},{}
    for url in ROSTERS:
        try:
            rows,kinds,_=_roster_details(fetch(url,2_000_000))
            identities={"INFY":rows["INFY"]}
            series={"INFY":kinds["INFY"]}
            break
        except Exception:
            continue
    if not identities:
        raise SystemExit("MSK_CONSUMER_FAIL official_roster_unavailable")
    doc=None
    for template in ARCHIVES:
        url=template.format(day=session.strftime("%Y%m%d"))
        if not official_url(url):
            continue
        try:
            doc=OfficialDailyDocument(fetch(url,4_000_000),url,session=session,
                         observed_on=observed,identities=identities,series=series)
            break
        except Exception:
            continue
    if doc is None or doc.missing:
        raise SystemExit("MSK_CONSUMER_FAIL official_archive_unavailable_or_incomplete")
    keys=daily_keys("INFY",identities["INFY"],session)
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)/"central.sqlite"
        revision="public-shadow:"+session.isoformat()
        collect_batch(ShadowEvidenceStore(path),keys,revision=revision,as_of=observed,
                      verify=doc.verify,resolve_missing=doc.resolve)
        results={}
        for product in sorted(PRODUCTS):
            reader=DailyConsumer(ShadowEvidenceStore(path),identities=identities,
                      verify=doc.verify,completed_session=lambda d:d==session)
            results[product]=reader.read(product,["INFY"],session=session,
                      as_of=observed,revision=revision)["INFY"]
        first=next(iter(results.values()))
        if first.bar is None or any(r!=first for r in results.values()):
            raise SystemExit("MSK_CONSUMER_FAIL shared_bundle")
        bar=first.bar
        print("MSK_CONSUMER_PASS "+json.dumps({"session":session.isoformat(),
             "symbol":bar.symbol,"isin":bar.isin,"close":str(bar.close),
             "volume":bar.volume,"source_url":bar.source_url,"sha256":bar.document_sha256,
             "consumer_roles":sorted(results),"production_ready":False},sort_keys=True))
    return 0

if __name__=="__main__":
    raise SystemExit(main())
