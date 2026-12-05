"""MSK phase 3: 500-stock shadow pilot; never authorizes recommendations."""
import argparse
from datetime import date
import hashlib
import json
import os

from scripts.msk_central_100_pilot import run, daily_shadow_coverage, summarize
from scripts.msk_central_250_pilot import load_membership as load_first250, discover_priority, free_ai_discover
from scripts.msk_central_500_evidence import ROSTERS, fetch, _roster_details, probe
from msk_central_missing_v4 import build_recovery_bank, write_recovery_bank
from msk_central_admission_v4 import audited_daily_coverage


def select_core(first, roster):
    """Preserve the first 250; explicitly disclose any transitional overflow."""
    if len(first) != 250 or len(set(first.values())) != 250 or len(roster) not in (500, 501):
        raise ValueError("invalid official universe")
    if len(set(roster.values())) != len(roster) or any(roster.get(s) != i for s,i in first.items()):
        raise ValueError("official component identities disagree")
    remainder = sorted(set(roster) - set(first))
    core = dict(first)
    core.update((s, roster[s]) for s in remainder[:250])
    overflow = {s: roster[s] for s in remainder[250:]}
    return core, overflow


def load_membership(*, get=fetch):
    first, receipts = load_first250(get=get)
    for url in ROSTERS:
        try:
            raw = get(url, 2_000_000)
            roster, series, placeholders = _roster_details(raw)
            core, overflow = select_core(first, roster)
            return core, {"components": receipts, "official_roster_count": len(roster),
                          "source_url": url, "sha256": hashlib.sha256(raw).hexdigest(),
                          "regular_core_count": len(core), "nontradable_placeholders": placeholders,
                          "overflow_not_collected": overflow,
                          "selection_policy": "first 250 official members then sorted remaining symbols; any transitional overflow explicitly withheld"}
        except Exception:
            continue
    raise ValueError("official 500 roster unavailable or inconsistent")


def recovery_bank(report, session):
    bank = build_recovery_bank(report, session)
    metadata = report.get("nifty100_source", {})
    overflow = metadata.get("overflow_not_collected", {}) if isinstance(metadata, dict) else {}
    bank["roster_overflow_pending_admission"] = overflow
    return bank


def identity_audit(report, session, *, audit=probe):
    """Require exact ISIN/series match in a separate official archive audit."""
    evidence = audit(session)
    metadata = report.get("nifty100_source", {})
    stocks = report.get("stocks", {})
    consistent = (isinstance(metadata, dict) and len(stocks) == 500
                  and evidence.get("status") in ("verified", "withheld_partial")
                  and evidence.get("roster_sha256") == metadata.get("sha256") == report.get("roster_sha256")
                  and evidence.get("roster_count") == metadata.get("official_roster_count")
                  and isinstance(evidence.get("missing"), list)
                  and isinstance(evidence.get("rejected"), list))
    excluded = set(evidence.get("missing", ())) | set(evidence.get("rejected", ())) if consistent else set(stocks)
    rows = {s: dict(row, latest_raw_ohlcv_match=row.get("latest_raw_ohlcv_match") is True and s not in excluded)
            for s,row in stocks.items()}
    gate = daily_shadow_coverage(rows, completed=report.get("completed",0), target=500)
    gate["release_coverage"] = audited_daily_coverage(rows, target=500)
    gate["exact_identity_audit_consistent"] = bool(consistent)
    gate["unverified_symbols"] = sorted(s for s,r in rows.items()
                                        if r.get("batch_status") != "observed" or not r["latest_raw_ohlcv_match"])
    return gate, evidence


def daily_stage_pass(report):
    return all(report.get(key, {}).get("stage_eligible") is True for key in
               ("first_100_gate", "first_250_gate", "daily_shadow_coverage",
                "exact_identity_daily_coverage"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    def checkpoint(report):
        write_recovery_bank("msk_500_pilot_report.json", report)
        write_recovery_bank("msk_500_missing_data.json", recovery_bank(report, args.session))
    report = run(args.session, target=500, membership_loader=load_membership, checkpoint=checkpoint)
    report["exact_identity_daily_coverage"], report["official_archive_audit"] = identity_audit(report, args.session)
    # Preserve the preliminary cross-check, and separately record final audited results.
    for sym, row in report["stocks"].items():
        row["pre_identity_raw_ohlcv_match"] = row.get("latest_raw_ohlcv_match") is True
        if sym in report["exact_identity_daily_coverage"]["unverified_symbols"]:
            row["latest_raw_ohlcv_match"] = False
    report["counts"], report["status"] = summarize(report["stocks"], completed=report["completed"], target=500)
    report["pre_identity_daily_shadow_coverage"] = report.get("daily_shadow_coverage")
    report["daily_shadow_coverage"] = report["exact_identity_daily_coverage"]
    if len(report["stocks"]) == 500:
        for n in (100, 250):
            first = dict(list(report["stocks"].items())[:n])
            report[f"pre_identity_first_{n}_gate"] = report.get(f"first_{n}_gate")
            report[f"first_{n}_gate"] = daily_shadow_coverage(first, completed=sum(r.get("batch_status") == "observed" for r in first.values()), target=n)
    report["ai_daily_recovery"] = discover_priority(report, discover=free_ai_discover,
        free_confirmed=os.environ.get("MSK_AI_RECOVERY_FREE_CONFIRMED") == "1")
    checkpoint(report)
    print("MSK_500_PILOT " + json.dumps({k:v for k,v in report.items() if k!="stocks"},sort_keys=True),flush=True)
    raise SystemExit(0 if daily_stage_pass(report) else 1)


if __name__ == "__main__":
    main()
