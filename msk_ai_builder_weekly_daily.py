"""Opt-in daily price staging entrypoint. No customer publication or scheduler."""
import json
import os

from msk_ai_builder_bank import BankError, build_weekly_bank
from msk_ai_builder_weekly_sources import prepare_daily_price_review


def run_daily_price_job(*,environ=None,bank_factory=build_weekly_bank,prepare=prepare_daily_price_review):
    env=os.environ if environ is None else environ
    flag=env.get("MSK_BUILDER_DAILY_PRICE_JOB_ENABLED","0")
    if flag=="0":
        return {"status":"DISABLED","publication_status":"WITHHELD"}
    if flag!="1":
        raise BankError("INVALID_DAILY_JOB_FLAG")
    raw=env.get("MSK_BUILDER_V2_APPROVED_RESEARCH")
    # Verify the prior release and both source archives before storage.
    report=prepare(raw)
    if report.get("publication_status")!="WITHHELD" or report.get("status")!="PRICE_RECONCILED_ONLY":
        raise BankError("DAILY_RECEIPT_INVALID")
    bank=bank_factory(environ=env)
    if bank is None:
        raise BankError("WEEKLY_BANK_DISABLED")
    digest=bank.save_daily_price_review(report)
    return {"status":"PRICE_RECONCILED_ONLY","publication_status":"WITHHELD",
            "close_date":report["close_date"],"companies":len(report["companies"]),"receipt_sha256":digest}


def main():
    try:
        result=run_daily_price_job()
    except Exception:
        # Never log connection strings or raw financial source responses.
        print(json.dumps({"status":"DAILY_PRICE_REVIEW_FAILED","publication_status":"WITHHELD"}))
        return 1
    print(json.dumps(result,sort_keys=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
