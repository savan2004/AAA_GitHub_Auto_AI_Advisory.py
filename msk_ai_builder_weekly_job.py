"""Opt-in weekly MSK research staging job -- never customer publication."""
import json
import os
import time
from collections import Counter

from msk_ai_builder_bank import BankError, build_weekly_bank
from msk_ai_builder_weekly import stage_week


# Owner-approved 15 December INTERNAL milestone. Never a public approval.
STAGING_HISTORY_MIN_MATCHED = 140
STAGING_HISTORY_REQUESTED = 160
_MATCHED = frozenset(("LATEST_QUARTER_MATCHED_ONLY","HISTORICAL_QUARTER_MATCHED_ONLY"))


def accepted_internal_history(records, *, matched, requested, source_stop_reason=None):
    """Accept partial research coverage, not a partial request or source outage."""
    if (source_stop_reason is not None or requested!=STAGING_HISTORY_REQUESTED
            or type(matched) is not int or not STAGING_HISTORY_MIN_MATCHED<=matched<=requested
            or not isinstance(records,list) or len(records)!=requested):
        return False
    keys=set()
    issuers={}
    for row in records:
        if (not isinstance(row,dict) or row.get("publication_status")!="WITHHELD"
                or row.get("status") in (None,"NOT_ATTEMPTED")):
            return False
        key=tuple(row.get(k) for k in ("symbol","isin","scope","period"))
        if any(not isinstance(v,str) or not v for v in key) or key in keys:
            return False
        keys.add(key)
        issuers.setdefault(key[:3],[]).append(row)
    if (len(issuers)!=20 or len({k[0] for k in issuers})!=20 or len({k[1] for k in issuers})!=20
            or any(len(rows)!=8 or sum(r["status"]=="LATEST_QUARTER_MATCHED_ONLY" for r in rows)!=1
                   for rows in issuers.values())):
        return False
    return sum(r["status"] in _MATCHED for r in records)==matched


def _audit_staged_history(bank, result, version, *, budget):
    """Persist staging diagnostics only, using the same reviewed adapters as CI."""
    from functools import partial
    from msk_ai_builder_diagnostics import audit_quarter_history
    from msk_ai_builder_quarter_check import check_historical_quarter
    from msk_ai_builder_discovery import discover_legacy_quarter, fetch_legacy_listing
    from msk_ai_builder_legacy_xml import verify_legacy_quarter, _download_diagnostic_xml
    from msk_ai_builder_historical_identity import (
        check_history_with_transition, historical_legacy_discovery, historical_legacy_verify)
    report = audit_quarter_history(result.companies, result.primary_checks,
        verify=partial(check_history_with_transition,
            verify=partial(check_historical_quarter,archive=bank.archived_filing)),
        legacy_discover=partial(historical_legacy_discovery, discover=discover_legacy_quarter),
        legacy_verify=partial(historical_legacy_verify, verify=partial(verify_legacy_quarter,
            exchange_listing=fetch_legacy_listing, diagnostic_download=_download_diagnostic_xml)),
        deadline_seconds=budget, environ={}, discovery_limit=0)
    digest=bank.save_recovery_memory(version,report)
    records=[dict(obs,symbol=row["symbol"],isin=row["isin"],scope=row["scope"],period=period)
             for row in report.get("companies",[]) for period,obs in row["periods"].items()]
    accepted=accepted_internal_history(records,matched=report["matched"],requested=report["requested"],
        source_stop_reason=report.get("source_stop_reason"))
    status=("MATCHED_ONLY" if report["matched"]==report["requested"] else
            "ACCEPTED_PARTIAL_INTERNAL" if accepted else "INCOMPLETE")
    return {"status":status,
            "matched":report["matched"],"requested":report["requested"],
            "recovery_digest":digest,"source_stop_reason":report.get("source_stop_reason"),
            "publication_status":"WITHHELD"}


def _resume_staged_history(bank, *, budget):
    """Recover the same immutable staging snapshot without reranking or moving head.

    Fresh secondary values and exact latest-quarter receipts are required.
    Historical memory is diagnostic, never an approval or a current price.
    """
    from datetime import date
    from decimal import Decimal
    from types import SimpleNamespace
    from msk_ai_builder_bank import StagedCompany
    from msk_ai_builder_primary import IndexMember
    from msk_ai_builder_evidence import collect_secondary
    from msk_ai_builder_diagnostics import diagnose_quarter

    version, snapshot = bank.read_for_review()
    if snapshot.get("publication_status") != "WITHHELD":
        raise BankError("RECOVERY_SNAPSHOT_INVALID")
    memory = bank.read_recovery_memory(version)
    if memory is not None:
        digest, stored = memory
        if (stored.get("publication_status") == "WITHHELD"
                and stored.get("requested") == stored.get("matched") == len(snapshot["companies"])*8
                and stored.get("production_ready") is False):
            return {"status":"ALREADY_MATCHED_ONLY","matched":stored["matched"],
                    "requested":stored["requested"],"recovery_digest":digest,
                    "publication_status":"WITHHELD"}
        if (stored.get("publication_status")=="WITHHELD" and stored.get("production_ready") is False
                and accepted_internal_history(stored.get("records"),matched=stored.get("matched"),
                    requested=stored.get("requested"),source_stop_reason=stored.get("source_stop_reason"))):
            return {"status":"ALREADY_ACCEPTED_PARTIAL_INTERNAL","matched":stored["matched"],
                    "requested":stored["requested"],"recovery_digest":digest,"publication_status":"WITHHELD"}
    started = time.monotonic()
    companies, checks = [], []
    expected = snapshot.get("companies")
    if not isinstance(expected,list) or not 1 <= len(expected) <= 20:
        raise BankError("RECOVERY_SNAPSHOT_INVALID")
    for row in expected:
        remaining = budget - (time.monotonic()-started)
        if remaining < 15:
            return {"status":"DEFERRED_BUDGET","publication_status":"WITHHELD"}
        member = IndexMember(row["symbol"],row["isin"])
        fresh = collect_secondary(member.symbol,timeout=min(9,max(1,remaining/3)))
        def values(periods):
            return [(p.end.isoformat(),Decimal(str(p.revenue_cr)),Decimal(str(p.profit_cr))) for p in periods]
        def stored_values(periods):
            return [(p["end"],Decimal(p["revenue_cr"]),Decimal(p["profit_cr"])) for p in periods]
        if (fresh.symbol != member.symbol or fresh.scope != row["scope"]
                or fresh.eligible_for_selection or fresh.source_url != row["financial_source_url"]
                or values(fresh.annual) != stored_values(row["annual"])
                or values(fresh.quarterly) != stored_values(row["quarterly"])):
            # Do not silently attach revised figures to a prior snapshot.
            return {"status":"SNAPSHOT_REVISION_REVIEW_REQUIRED","publication_status":"WITHHELD"}
        obs = diagnose_quarter(member,fresh,archive=bank.archived_filing)
        if obs.get("status") != "LATEST_QUARTER_MATCHED_ONLY":
            return {"status":"RECOVERY_LATEST_UNVERIFIED","reason":obs.get("status"),
                    "publication_status":"WITHHELD"}
        companies.append(StagedCompany(member,row["sector"],row["company_name"],fresh,
            date.fromisoformat(row["close_date"]),Decimal(row["close_rupees"]),row["price_source_url"]))
        checks.append(obs)
    remaining = int(budget - (time.monotonic()-started))
    if remaining < 1:
        return {"status":"DEFERRED_BUDGET","publication_status":"WITHHELD"}
    # Never attach results to a replacement head selected during recovery.
    if bank.read_for_review()[0] != version:
        return {"status":"RECOVERY_HEAD_CHANGED","publication_status":"WITHHELD"}
    return _audit_staged_history(bank,SimpleNamespace(companies=tuple(companies),
        primary_checks=tuple(checks)),version,budget=min(240,remaining))


def run_weekly_job(*, environ=None, bank_factory=build_weekly_bank, refresh=None,
                   resume_history=False):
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
        from functools import partial
        from msk_ai_builder_diagnostics import diagnose_quarter
        result, version = stage_week(bank, once_per_week=True,
            quarter_verifier=partial(diagnose_quarter,archive=bank.archived_filing))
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
    if resume_history and refresh is None and result.status=="SKIPPED_ALREADY_REVIEWED":
        try:
            history=_resume_staged_history(bank,budget=max(1,min(480,int(540-(time.monotonic()-started)))))
        except Exception:
            history={"status":"AUDIT_OR_STORAGE_FAILED","publication_status":"WITHHELD"}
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
        summary = run_weekly_job(resume_history=True)
    except Exception:
        # Connection/provider exceptions may contain private connection details.
        print(json.dumps({"status": "REFRESH_FAILED", "publication_status": "WITHHELD"}))
        return 1
    print(json.dumps(summary, sort_keys=True))
    history=summary.get("historical_audit")
    if history is not None and history.get("status") not in ("MATCHED_ONLY","ALREADY_MATCHED_ONLY","ACCEPTED_PARTIAL_INTERNAL","ALREADY_ACCEPTED_PARTIAL_INTERNAL"):
        return 1
    return 0 if summary["status"] in (
        "DISABLED", "SKIPPED_ALREADY_REVIEWED", "INTERNAL_SECONDARY_STAGING"
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
