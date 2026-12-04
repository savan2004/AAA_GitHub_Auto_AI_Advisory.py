"""Read-only Nifty 100 stage. Existing 10-stock pilot is reused per batch.

Full observed Nifty 100 membership, checked against the official Nifty 500
identity roster. The full 100-stock denominator is never reduced. Exchange
archive data are shared across batches; one logical fetch per session.
"""
import argparse
from datetime import date
import hashlib
import json

from msk_central_missing_v4 import build_recovery_bank, write_recovery_bank
from msk_central_autorecovery_v4 import retry_candidates, merge_retry, classify

TARGET = 100
BATCH = 10


def plan_batches(symbols, roster, *, target=TARGET, preserve_order=False):
    members = tuple(symbols)
    if target not in (100, 250, 500, 750) or len(members) != target or len(set(members)) != target:
        raise ValueError("exact unique official stage membership required")
    if any(s not in roster for s in members):
        raise ValueError("Nifty 100 identity not present in Nifty 500 roster")
    ordered = members if preserve_order else tuple(sorted(members))
    return tuple(ordered[i:i+BATCH] for i in range(0,target,BATCH))


def summarize(rows, *, completed, target=TARGET):
    counts = {k:sum(row.get(k) is True for row in rows.values()) for k in
              ("history_shape_valid","latest_raw_ohlcv_match","technical_calculated")}
    counts["partial_technical_reference_matches"] = sum(
        row.get("technical_calculated") is not True and
        "reference_match" in row.get("indicator_checks",{}).values() for row in rows.values())
    counts["post_event_technical_matches"] = sum(
        "reference_match" in row.get("post_event_technical",{}).get("checks",{}).values()
        for row in rows.values())
    counts["fresh_financial_candidates"] = sum(row.get("financial_status")=="fresh_secondary_candidate"
                                                for row in rows.values())
    counts["reviewed_primary_quarter_recovered"] = sum(
        row.get("primary_quarter_recovery",{}).get("status")=="reviewed_primary_quarter_matched"
        for row in rows.values())
    counts["partial_official_quarter_matches"] = sum(row.get("official_quarter_comparison")=="partial_match"
                                                     for row in rows.values())
    counts["conflicting_official_quarter_evidence"] = sum(
        row.get("official_quarter_comparison") == "mismatch" for row in rows.values())
    counts["sma200_not_yet_eligible"] = sum(
        row.get("technical_calculated") is not True and
        row.get("technical_status") == "insufficient_bars_for_sma200" and
        row.get("listing_status") == "current_master_identity_matched" and
        row.get("sma200_applicability") == "not_yet_eligible" for row in rows.values())
    counts["corporate_action_review_pending"] = sum(
        row.get("corporate_action_suspected") is True for row in rows.values())
    complete = (completed==target and len(rows)==target and
                counts["conflicting_official_quarter_evidence"] == 0 and
                counts["corporate_action_review_pending"] == 0 and
                all(counts[k]==target for k in ("history_shape_valid","latest_raw_ohlcv_match",
                                              "technical_calculated","fresh_financial_candidates")))
    return counts, "pilot_observed" if complete else "pilot_incomplete"


def daily_shadow_coverage(rows, *, completed, target=TARGET):
    """Only corroborated latest raw OHLCV; never a full-data or release gate."""
    if target not in (100, 250, 500, 750):
        raise ValueError("unsupported shadow stage")
    minimum = (98 * target + 99) // 100
    matched = sum(row.get("batch_status") == "observed" and
                  row.get("latest_raw_ohlcv_match") is True for row in rows.values())
    eligible = (len(rows) == target and type(completed) is int and
                matched <= completed <= target and matched >= minimum)
    return {"target": target, "minimum": minimum, "matched": matched,
            "missing": max(0, target - matched), "stage_eligible": eligible,
            "full_daily_match": eligible and matched == target,
            "production_ready": False}


def run(session, *, checkpoint=None, target=TARGET, membership_loader=None,
        roster_urls=None, roster_parser=None):
    if target not in (100, 250, 500, 750) or (target != 100 and membership_loader is None):
        raise ValueError("explicit official membership required")
    from scripts.msk_central_500_evidence import ROSTERS, fetch, _roster_details
    from scripts.msk_central_10_pilot import run as run_batch
    from smart_chart_universe import load_nifty100_universe
    from smart_chart_eod_recovery import final_archive_rows
    from msk_central_security_master_v4 import load_master, listing_evidence

    report = {"target":target,"session":str(session),"stocks":{},
              "status":"withheld_roster","completed":0,
              "full_history_independently_verified":False,
              "full_fundamentals_independently_verified":False}
    try:
        identities = None
        if membership_loader is None:
            members, source = load_nifty100_universe()
            if source not in ("NSE_NIFTY100_CONSTITUENTS_CSV","NSE_NIFTY50_PLUS_NEXT50"):
                raise ValueError("live official membership required")
            symbols = tuple(s for _,s in members)
        else:
            identities, source = membership_loader()
            symbols = tuple(identities)
        roster = {}
        for url in (roster_urls or ROSTERS):
            try:
                raw = fetch(url,2_000_000)
                roster, series, _ = (roster_parser or _roster_details)(raw)
                if identities is not None and any(roster.get(s) != i for s,i in identities.items()):
                    raise ValueError("component identity mismatch")
                batches = plan_batches(symbols,roster,target=target,preserve_order=target>100)
                roster_url = url
                break
            except Exception:
                continue
        else:
            raise ValueError("official roster identity match unavailable")
    except Exception as exc:
        report["error"] = type(exc).__name__
        if checkpoint: checkpoint(report)
        return report

    report.update(nifty100_source=source,roster_source=roster_url,
                  roster_sha256=hashlib.sha256(raw).hexdigest(),status="pilot_incomplete")
    for sym in symbols:
        report["stocks"][sym]={"isin":roster[sym],"series":series[sym],
            "history_shape_valid":False,"latest_raw_ohlcv_match":False,
            "technical_calculated":False,"financial_status":"not_attempted",
            "official_quarter_comparison":"not_attempted","batch_status":"not_attempted"}
    archive_cache = {}
    all_eq = tuple(s+".NS" for s in symbols if series[s]=="EQ")
    def cached_roster(url,limit):
        if url != roster_url:
            raise ValueError("use validated roster source")
        return raw
    def shared_archive(day,wanted):
        if day not in archive_cache:
            archive_cache[day] = final_archive_rows(day,all_eq)
        return {s:archive_cache[day][s] for s in wanted if s in archive_cache[day]}
    if checkpoint: checkpoint(report)
    for i,batch in enumerate(batches,1):
        try:
            part = run_batch(session,symbols=batch,fetch_roster=cached_roster,
                             fetch_archive=shared_archive, roster_urls=roster_urls,
                             roster_parser=roster_parser)
            for sym,row in part.get("stocks",{}).items():
                if sym in batch and row.get("isin")==roster[sym]:
                    report["stocks"][sym].update(row,batch_status="observed")
        except Exception as exc:
            for sym in batch:
                report["stocks"][sym]["batch_error"] = type(exc).__name__
        report["completed"] = sum(r["batch_status"]=="observed" for r in report["stocks"].values())
        report["counts"],report["status"] = summarize(report["stocks"],completed=report["completed"],target=target)
        print(f"MSK_{target}_BATCH "+json.dumps({"batch":i,"completed":report["completed"],
               "counts":report["counts"],"status":report["status"]},sort_keys=True),flush=True)
        if checkpoint: checkpoint(report)
        if (target >= 250 and i == 10) or (target >= 500 and i == 25) or (target == 750 and i == 50):
            size = i * BATCH
            first = {s:report["stocks"][s] for s in symbols[:size]}
            gate = daily_shadow_coverage(first,completed=sum(r["batch_status"]=="observed" for r in first.values()),target=size)
            report[f"first_{size}_gate"] = gate
            if not gate["stage_eligible"]:
                report["daily_shadow_coverage"] = daily_shadow_coverage(report["stocks"],completed=report["completed"],target=target)
                if checkpoint: checkpoint(report)
                return report
    # One bounded retry of only unresolved stocks. Do not drop the denominator,
    # alter listing history, or promote a conflicting financial observation.
    master, master_receipt = load_master()
    report["security_master_receipt"] = master_receipt
    for sym, row in report["stocks"].items():
        if row.get("technical_status") == "insufficient_bars_for_sma200":
            row.update(listing_evidence(sym,row["isin"],session,master,master_receipt,
                                        bars=row.get("history_bars",0)))
    retry = retry_candidates(report["stocks"])
    report["automatic_retry_symbols"] = list(retry)
    if retry:
        try:
            part = run_batch(session,symbols=retry,fetch_roster=cached_roster,
                             fetch_archive=shared_archive, roster_urls=roster_urls,
                             roster_parser=roster_parser)
            for sym in retry:
                row = part.get("stocks", {}).get(sym)
                if row is not None:
                    if row.get("isin") == roster[sym]:
                        report["stocks"][sym] = merge_retry(report["stocks"][sym],row)
                        report["stocks"][sym]["batch_status"] = "observed"
    
        except Exception as exc:
            report["automatic_retry_error"] = type(exc).__name__
    for sym, row in report["stocks"].items():
        if row.get("technical_status") == "insufficient_bars_for_sma200":
            row.update(listing_evidence(sym,row["isin"],session,master,master_receipt,
                                        bars=row.get("history_bars",0)))
        row["recovery_reasons"] = list(classify(row))
    report["completed"] = sum(r["batch_status"]=="observed" for r in report["stocks"].values())
    report["counts"],report["status"] = summarize(report["stocks"],completed=report["completed"],target=target)
    report["daily_shadow_coverage"] = daily_shadow_coverage(report["stocks"], completed=report["completed"],target=target)
    if checkpoint: checkpoint(report)
    return report


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--session",required=True,type=date.fromisoformat)
    args=p.parse_args()
    def checkpoint(report):
        write_recovery_bank("msk_100_pilot_report.json",report)
        write_recovery_bank("msk_ai_missing_data.json",build_recovery_bank(report,args.session))
    report=run(args.session,checkpoint=checkpoint)
    print("MSK_100_PILOT "+json.dumps({k:v for k,v in report.items() if k!="stocks"},sort_keys=True),flush=True)
    raise SystemExit(0 if report["status"]=="pilot_observed" else 1)


if __name__=="__main__":
    main()
