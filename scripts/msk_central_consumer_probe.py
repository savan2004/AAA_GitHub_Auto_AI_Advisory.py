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
from msk_central_daily_recovery_v4 import DailyRecovery
from recovery_queue_v4 import RecoveryQueue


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
    original_bytes=None
    source_url=None
    for template in ARCHIVES:
        url=template.format(day=session.strftime("%Y%m%d"))
        if not official_url(url):
            continue
        try:
            raw=fetch(url,4_000_000)
            doc=OfficialDailyDocument(raw,url,session=session,
                         observed_on=observed,identities=identities,series=series)
            original_bytes,source_url=raw,url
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
        # Actual official bytes already retrieved above. Simulate an empty
        # consumer store and recover from retained authentic source bytes.
        # This is a shadow recovery test, not a live transport failure.
        recovery_store=ShadowEvidenceStore(Path(tmp)/"recovered.sqlite")
        queue=RecoveryQueue(Path(tmp)/"recovery.sqlite","MSK")
        recovery_revision="daily-shadow:"+session.isoformat()
        def retained_fetch(url,limit):
            if url!=source_url or len(original_bytes)>limit:
                raise ValueError("source unavailable")
            return original_bytes
        bridge=DailyRecovery(queue,recovery_store,identities=identities,series=series,
             fetch=retained_fetch,verify=doc.verify,completed_session=lambda d:d==session)
        if bridge.enqueue(["INFY"],session=session,as_of=observed,revision=recovery_revision)!=1:
            raise SystemExit("MSK_RECOVERY_FAIL enqueue")
        if bridge.recover(session=session,as_of=observed,revision=recovery_revision)!="VERIFIED_SHADOW_RECOVERY":
            raise SystemExit("MSK_RECOVERY_FAIL verification")
        for product,result in results.items():
            reader=DailyConsumer(ShadowEvidenceStore(recovery_store.path),identities=identities,
                      verify=doc.verify,completed_session=lambda d:d==session)
            if reader.read(product,["INFY"],session=session,as_of=observed,revision=recovery_revision)["INFY"]!=result:
                raise SystemExit("MSK_RECOVERY_FAIL consumer")
        print("MSK_RECOVERY_PASS actual_official_bytes=true simulated_missing_store=true ai_calls=0 production_ready=false")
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
