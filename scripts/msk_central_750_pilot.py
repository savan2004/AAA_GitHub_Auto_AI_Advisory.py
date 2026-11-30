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
    report["ai_daily_recovery"] = discover_priority(report, discover=free_ai_discover,
        free_confirmed=os.environ.get("MSK_AI_RECOVERY_FREE_CONFIRMED") == "1")
    checkpoint(report)
    print("MSK_750_PILOT " + json.dumps({k:v for k,v in report.items() if k!="stocks"},sort_keys=True),flush=True)
    raise SystemExit(0 if daily_stage_pass(report) else 1)


if __name__ == "__main__":
    main()
