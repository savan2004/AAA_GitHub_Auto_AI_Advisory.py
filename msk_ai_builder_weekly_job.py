"""Opt-in weekly MSK research staging job -- never customer publication."""
import json
import os
import time
from collections import Counter

from msk_ai_builder_bank import BankError, build_weekly_bank
from msk_ai_builder_weekly import stage_week


def _audit_staged_history(bank, result, version, *, budget):
    """Persist staging diagnostics only, using the same reviewed adapters as CI."""
    from functools import partial
    from msk_ai_builder_diagnostics import audit_quarter_history
    from msk_ai_builder_discovery import discover_legacy_quarter, fetch_legacy_listing
    from msk_ai_builder_legacy_xml import verify_legacy_quarter, _download_diagnostic_xml
    from msk_ai_builder_historical_identity import (
        check_history_with_transition, historical_legacy_discovery, historical_legacy_verify)
    report = audit_quarter_history(result.companies, result.primary_checks,
        verify=check_history_with_transition,
        legacy_discover=partial(historical_legacy_discovery, discover=discover_legacy_quarter),
        legacy_verify=partial(historical_legacy_verify, verify=partial(verify_legacy_quarter,
            exchange_listing=fetch_legacy_listing, diagnostic_download=_download_diagnostic_xml)),
        deadline_seconds=budget, environ={}, discovery_limit=0)
    digest=bank.save_recovery_memory(version,report)
    return {"status":"MATCHED_ONLY" if report["matched"]==report["requested"] else "INCOMPLETE",
            "matched":report["matched"],"requested":report["requested"],
            "recovery_digest":digest,"source_stop_reason":report.get("source_stop_reason"),
            "publication_status":"WITHHELD"}


def run_weekly_job(*, environ=None, bank_factory=build_weekly_bank, refresh=None):
    env = os.environ if environ is None else environ
    flag = env.get("MSK_BUILDER_WEEKLY_JOB_ENABLED", "0")
    if flag == "0":
        return {"status": "DISABLED", "publication_status": "WITHHELD"}
    if flag != "1":
        raise BankError("INVALID_WEEKLY_JOB_FLAG")
    bank = bank_factory(environ=env)
    if bank is None:
        raise BankError("WEEKLY_BANK_DISABLED")
    started=time.monotonic()
    history=None
    if refresh is None:
        from msk_ai_builder_diagnostics import diagnose_quarter
        result, version = stage_week(bank, once_per_week=True, quarter_verifier=diagnose_quarter)
        if result.status=="INTERNAL_SECONDARY_STAGING" and version:
            # Leave room for setup/cleanup in the existing 12-minute workflow.
            budget=min(240,int(540-(time.monotonic()-started)))
            if budget<1:
                history={"status":"DEFERRED_BUDGET","publication_status":"WITHHELD"}
            else:
                try:
                    history=_audit_staged_history(bank,result,version,budget=budget)
                except Exception:
                    history={"status":"AUDIT_OR_STORAGE_FAILED","publication_status":"WITHHELD"}
    else:
        result, version = refresh(bank, once_per_week=True)
    return {
        "status": result.status,
        "publication_status": "WITHHELD",
        "attempted": len(result.attempted),
        "selected": len(result.companies),
        "failure_counts": dict(Counter(result.failures.values())),
        "version": version,
        "primary_matched": len(getattr(result,"primary_checks",())),
        "primary_rejected": [r["symbol"] for r in getattr(result,"primary_rejections",())],
        "reserves": list(getattr(result,"reserves",())),
        "historical_audit": history,
    }


def main():
    try:
        summary = run_weekly_job()
    except Exception:
        # Connection/provider exceptions may contain private connection details.
        print(json.dumps({"status": "REFRESH_FAILED", "publication_status": "WITHHELD"}))
        return 1
    print(json.dumps(summary, sort_keys=True))
    if (summary.get("historical_audit") or {}).get("status") in ("AUDIT_OR_STORAGE_FAILED","DEFERRED_BUDGET"):
        return 1
    return 0 if summary["status"] in (
        "DISABLED", "SKIPPED_ALREADY_REVIEWED", "INTERNAL_SECONDARY_STAGING"
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
