"""Opt-in daily price staging; no customer publication or extra cloud runner."""
import json
import os
import time
import logging
from datetime import datetime, timezone
from research_cloud_daily import eligible as existing_daily_window, IST

LOG=logging.getLogger(__name__)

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


def scheduled_session(now):
    """Reuse the existing MSK after-close warmup window, capped at 18:00 IST."""
    if now.utcoffset() is None or not existing_daily_window(now):
        return None
    local=now.astimezone(IST)
    if local.hour>=18:
        return None
    from portfolio_doctor_live import expected_doctor_session
    session=expected_doctor_session(now)
    # Holiday, delayed pre-close data and stale sessions never start a job.
    return session if session==local.date() else None


def loop(*,environ=None,clock=None,sleep=time.sleep,run=run_daily_price_job):
    """Existing same-process worker pattern; one attempt per completed session.

    Durable receipt keys prevent duplicate records after a restart. A sleeping
    instance can miss the window; no fake catch-up or extra paid cron.
    """
    env=os.environ if environ is None else environ
    if env.get("MSK_BUILDER_DAILY_PRICE_JOB_ENABLED")!="1":
        return
    clock=clock or (lambda:datetime.now(timezone.utc))
    last=None
    while True:
        try:
            session=scheduled_session(clock())
            if session is not None and session!=last:
                last=session
                result=run(environ=env)
                LOG.info("MSK_BUILDER_DAILY_PRICE status=%s session=%s",result["status"],session)
        except Exception as exc:
            LOG.warning("MSK_BUILDER_DAILY_PRICE_WITHHELD type=%s",type(exc).__name__)
        sleep(60)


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
