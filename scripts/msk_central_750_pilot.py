"""MSK phase 4: bounded 750-security Total Market shadow pilot.

Keep 500/700 operational admission limits unchanged. Official membership is
current at retrieval, not a historical index reconstruction. No customer
output, paid API, or database writes.
"""
import argparse
from datetime import date
import hashlib
import json
import os

from scripts.msk_central_100_pilot import run, daily_shadow_coverage, summarize
from scripts.msk_central_250_pilot import discover_priority, free_ai_discover
from scripts.msk_central_500_pilot import load_membership as load_core
from scripts.msk_central_500_evidence import fetch, _roster_details, probe
from msk_central_missing_v4 import build_recovery_bank, write_recovery_bank

ROSTERS = (
    "https://nsearchives.nseindia.com/content/indices/ind_niftytotalmarket_list.csv",
    "https://www.niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv",
    "https://archives.nseindia.com/content/indices/ind_niftytotalmarket_list.csv",
)


def parse_total(raw):
    return _roster_details(raw, allowed_counts=tuple(range(750, 761)))


def select_shadow(core, total):
    if len(core) != 500 or not 750 <= len(total) <= 760:
        raise ValueError("invalid shadow universe size")
    if len(set(total.values())) != len(total) or any(total.get(s) != i for s,i in core.items()):
        raise ValueError("official core and total-market identity mismatch")
    extra = sorted(set(total)-set(core))
    # Preserve the previous 500 and record every excluded transitional member.
    selected = dict(core)
    selected.update((s,total[s]) for s in extra[:250])
    return selected, {s:total[s] for s in extra[250:]}


def load_membership(*, get=fetch):
    core, core_receipt = load_core(get=get)
    for url in ROSTERS:
        try:
            raw = get(url, 2_000_000)
            total, series, placeholders = parse_total(raw)
            selected, overflow = select_shadow(core, total)
            return selected, {"core_receipt": core_receipt, "source_url": url,
                              "sha256": hashlib.sha256(raw).hexdigest(),
                              "official_roster_count": len(total),
                              "shadow_count": 750, "production_core_limit": 500,
                              "production_total_limit": 700,
                              "overflow_not_collected": overflow,
                              "nontradable_placeholders": placeholders,
                              "selection_policy": "preserve previous 500, then 250 sorted additional official members; disclose all overflow"}
        except Exception:
            continue
    raise ValueError("official Total Market roster unavailable or inconsistent")


def phase4_quality(gate):
    """Owner-approved 700 minimum; retain 735 as preferred, never promote to production."""
    matched = gate.get("matched", 0)
    eligible = (gate.get("target") == 750 and gate.get("exact_identity_audit_consistent") is True
                and type(matched) is int and 700 <= matched <= 750
                and gate.get("missing") == 750 - matched)
    return {"minimum_acceptable": 700, "preferred_minimum": 735,
            "minimum_met": eligible, "preferred_met": eligible and matched >= 735,
            "quality": ("preferred" if matched >= 735 else "acceptable") if eligible else "withheld",
            "production_ready": False}


def identity_audit(report, session, *, audit=None):
    if audit is None:
        audit = lambda day: probe(day, roster_urls=ROSTERS, roster_parser=parse_total)
    evidence = audit(session)
    meta = report.get("nifty100_source", {})
    stocks = report.get("stocks", {})
    consistent = (isinstance(meta, dict) and len(stocks) == 750
                  and evidence.get("status") in ("verified", "withheld_partial")
                  and evidence.get("roster_sha256") == meta.get("sha256") == report.get("roster_sha256")
                  and evidence.get("roster_count") == meta.get("official_roster_count")
                  and isinstance(evidence.get("missing"), list)
                  and isinstance(evidence.get("rejected"), list))
    excluded = (set(evidence["missing"]) | set(evidence["rejected"])) if consistent else set(stocks)
    rows = {s: dict(r, latest_raw_ohlcv_match=r.get("latest_raw_ohlcv_match") is True and s not in excluded)
            for s,r in stocks.items()}
    gate = daily_shadow_coverage(rows, completed=report.get("completed",0), target=750)
    gate["exact_identity_audit_consistent"] = bool(consistent)
    gate["unverified_symbols"] = sorted(s for s,r in rows.items()
                                        if r.get("batch_status") != "observed" or not r["latest_raw_ohlcv_match"])
    gate["phase4_quality"] = phase4_quality(gate)
    return gate, evidence


def apply_non_eq_recovery(report, session, *, recover=None):
    """Join only independently matched exact-series daily receipts to shadow QA.

    Preserve the full denominator and original EQ gate. Full-history,
    technical and production approval must remain separate.
    """
    import re
    from datetime import datetime, timezone
    if recover is None:
        from scripts.msk_central_non_eq_recovery import recover_non_eq
        recover = recover_non_eq
    stocks = report["stocks"]
    missing = [s for s,r in stocks.items() if r.get("series") in ("BE","BZ","RR","IV")
               and r.get("batch_status") == "observed"
               and r.get("latest_raw_ohlcv_match") is not True]
    recovered=[]
    # At most ten unique securities per bounded recovery request.
    for offset in range(0,len(missing),10):
        batch=missing[offset:offset+10]
        try:
            evidence=recover(session,datetime.now(timezone.utc).date(),batch)
        except Exception:
            continue
        if (not isinstance(evidence,dict) or evidence.get("status")!="observed_only"
            or evidence.get("production_ready") is not False
            or evidence.get("session")!=session.isoformat()
            or evidence.get("roster_sha256")!=report.get("roster_sha256")
            or not re.fullmatch(r"[a-f0-9]{64}",str(evidence.get("roster_sha256","")))
            or not isinstance(evidence.get("stocks"),dict)):
            continue
        for s in batch:
            row=stocks[s]
            receipt=evidence["stocks"].get(s,{})
            if (not isinstance(receipt,dict) or receipt.get("isin")!=row.get("isin")
                or receipt.get("series")!=row.get("series")
                or receipt.get("official_daily_receipt") is not True
                or receipt.get("independent_latest_match") is not True
                or receipt.get("publication_allowed") is not False
                or receipt.get("history_shape_valid") is not True
                or type(receipt.get("history_bars")) is not int or receipt["history_bars"]<1
                or not re.fullmatch(r"[a-f0-9]{64}",str(receipt.get("document_sha256","")))):
                continue
            from msk_central_evidence_v4 import official_url
            if not official_url(receipt.get("source_url","")):
                continue
            row.update(latest_raw_ohlcv_match=True,history_shape_valid=True,
                       history_bars=receipt["history_bars"],
                       history_recovery="non_eq_exact_series_independent_latest_match",
                       non_eq_daily_receipt=receipt)
            # Technical checks are separately validated; no financial or
            # independently verified full-history promotion is permitted.
            if receipt.get("corporate_action_suspected") is True:
                row.update(corporate_action_suspected=True,technical_calculated=False,
                           technical_status="corporate_action_review")
            elif receipt.get("corporate_action_suspected") is False:
                from msk_central_technical_v4 import MIN_BARS
                checks=receipt.get("indicator_checks")
                if (isinstance(checks,dict) and set(checks)==set(MIN_BARS)
                    and all(v in ("reference_match","insufficient_bars","reference_unavailable",
                                  "primary_unavailable","reference_mismatch") for v in checks.values())):
                    bars=receipt["history_bars"]
                    all_match=bars>=200 and all(v=="reference_match" for v in checks.values())
                    row.update(corporate_action_suspected=False,indicator_checks=checks,
                               technical_calculated=all_match,
                               technical_status=("calculated" if all_match else
                                   "insufficient_bars_for_sma200" if bars<200 else "indicator_validation_failed"))
            recovered.append(s)
    return {"attempted":missing,"recovered":sorted(recovered),
            "remaining":sorted(set(missing)-set(recovered)),
            "production_ready":False}


def operating_700_status(report):
    """Exact ordered operational subset of the shadow roster, no promotion."""
    from msk_central_admission_v4 import audited_daily_coverage
    rows=report.get("stocks",{})
    if len(rows)!=750 or report.get("exact_identity_daily_coverage",{}).get("exact_identity_audit_consistent") is not True:
        return {"target":700,"status":"withheld_roster","production_ready":False}
    chosen=dict(list(rows.items())[:700])
    counts,_=summarize(chosen,completed=sum(r.get("batch_status")=="observed" for r in chosen.values()),target=700)
    pending={k:sorted(s for s,r in chosen.items() if r.get(k) is not True) for k in
             ("latest_raw_ohlcv_match","history_shape_valid","technical_calculated")}
    fresh_or_primary=sum(r.get("financial_status")=="fresh_secondary_candidate" or
        r.get("primary_quarter_recovery",{}).get("status")=="reviewed_primary_quarter_matched"
        for r in chosen.values())
    return {"target":700,"status":"shadow_only","production_ready":False,
            "counts":counts,"latest_quarter_candidate_or_reviewed_primary":fresh_or_primary,
            "release_coverage":audited_daily_coverage(chosen, target=700),
            "full_fundamentals_independently_verified":False,
            "full_history_independently_verified":False,"pending":pending,
            "membership_sha256":hashlib.sha256(json.dumps(list((s,r.get("isin")) for s,r in chosen.items()),
                  separators=(",",":")).encode()).hexdigest()}


def recovery_bank(report, session):
    bank = build_recovery_bank(report, session, shadow_750=True)
    meta = report.get("nifty100_source", {})
    bank["roster_overflow_pending_admission"] = meta.get("overflow_not_collected", {}) if isinstance(meta, dict) else {}
    bank["shadow_only"] = True
    return bank


def daily_stage_pass(report):
    return (all(report.get(key, {}).get("stage_eligible") is True for key in
                ("first_100_gate", "first_250_gate", "first_500_gate"))
            and phase4_quality(report.get("exact_identity_daily_coverage", {}))["minimum_met"]
            and report.get("daily_shadow_coverage") == report.get("exact_identity_daily_coverage"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", required=True, type=date.fromisoformat)
    args = parser.parse_args()

    def checkpoint(report):
        write_recovery_bank("msk_750_pilot_report.json", report)
        write_recovery_bank("msk_750_missing_data.json", recovery_bank(report, args.session))

    report = run(args.session, target=750, membership_loader=load_membership,
                 roster_urls=ROSTERS, roster_parser=parse_total, checkpoint=checkpoint)
    report["non_eq_daily_recovery"] = apply_non_eq_recovery(report, args.session)
    report["exact_identity_daily_coverage"], report["official_archive_audit"] = identity_audit(report, args.session)
    excluded = set(report["exact_identity_daily_coverage"]["unverified_symbols"])
    for sym,row in report["stocks"].items():
        row["pre_identity_raw_ohlcv_match"] = row.get("latest_raw_ohlcv_match") is True
        if sym in excluded:
            row["latest_raw_ohlcv_match"] = False
    report["counts"], report["status"] = summarize(report["stocks"], completed=report["completed"], target=750)
    report["pre_identity_daily_shadow_coverage"] = report.get("daily_shadow_coverage")
    report["daily_shadow_coverage"] = report["exact_identity_daily_coverage"]
    report["phase4_quality"] = phase4_quality(report["exact_identity_daily_coverage"])
    if len(report["stocks"]) == 750:
        for n in (100,250,500):
            first = dict(list(report["stocks"].items())[:n])
            report[f"pre_identity_first_{n}_gate"] = report.get(f"first_{n}_gate")
            report[f"first_{n}_gate"] = daily_shadow_coverage(first, completed=sum(r.get("batch_status") == "observed" for r in first.values()), target=n)
    report["operating_700_status"] = operating_700_status(report)
    report["ai_daily_recovery"] = discover_priority(report, discover=free_ai_discover,
        free_confirmed=os.environ.get("MSK_AI_RECOVERY_FREE_CONFIRMED") == "1")
    checkpoint(report)
    print("MSK_750_PILOT " + json.dumps({k:v for k,v in report.items() if k!="stocks"},sort_keys=True),flush=True)
    raise SystemExit(0 if daily_stage_pass(report) else 1)


if __name__ == "__main__":
    main()
