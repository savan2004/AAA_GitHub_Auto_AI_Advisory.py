"""MSK Phase 2: exact Nifty 100 + Midcap 150 shadow collection.

The 98% daily gate is not a financial or production release approval.
AI is source discovery only and never supplies market data or changes coverage.
"""
import argparse
import csv
from datetime import date
import hashlib
import io
import json
import os
from scripts.msk_central_100_pilot import run, daily_shadow_coverage
from scripts.msk_central_500_evidence import fetch
from msk_central_missing_v4 import build_recovery_bank, write_recovery_bank
from msk_central_evidence_v4 import parse_ai_leads
from msk_central_data_v4 import normalize_symbol
from msk_central_autorecovery_v4 import classify
import re

HOSTS = (
    "https://nsearchives.nseindia.com/content/indices/",
    "https://www.niftyindices.com/IndexConstituent/",
    "https://archives.nseindia.com/content/indices/",
)


def component(raw, count):
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    headers = {h.strip().upper(): h for h in reader.fieldnames or []}
    if len(headers) != len(reader.fieldnames or []) or "SYMBOL" not in headers:
        raise ValueError("invalid component headers")
    isin_col = headers.get("ISIN CODE") or headers.get("ISIN")
    if not isin_col:
        raise ValueError("component ISIN required")
    rows = {}
    for row in reader:
        if None in row or any(v is None for v in row.values()):
            raise ValueError("malformed component row")
        symbol = row[headers["SYMBOL"]].strip()
        isin = row[isin_col].strip()
        if symbol != normalize_symbol(symbol) or not re.fullmatch(r"IN[A-Z0-9]{9}[0-9]", isin) or symbol in rows:
            raise ValueError("invalid component identity")
        rows[symbol] = isin
        if len(rows) > count:
            raise ValueError("component count exceeds target")
    if len(rows) != count or len(set(rows.values())) != count:
        raise ValueError("exact component count and unique ISIN required")
    return dict(sorted(rows.items()))


def load_membership(*, get=fetch):
    merged = {}
    receipts = []
    for filename, count in (("ind_nifty100list.csv", 100), ("ind_niftymidcap150list.csv", 150)):
        for host in HOSTS:
            url = host + filename
            try:
                raw = get(url, 2_000_000)
                rows = component(raw, count)
                break
            except Exception:
                continue
        else:
            raise ValueError("official component unavailable")
        if set(merged) & set(rows) or set(merged.values()) & set(rows.values()):
            raise ValueError("component overlap")
        merged.update(rows)
        receipts.append({"url": url, "sha256": hashlib.sha256(raw).hexdigest(), "count": count})
    return merged, receipts


def recovery_scope(report):
    """Prioritize 2% of the target for AI discovery; retain all other gaps."""
    target = report.get("target", 250)
    if target not in (250, 500, 750):
        raise ValueError("unsupported AI recovery stage")
    budget = target // 50
    rows = report.get("stocks", {})
    missing = sorted(s for s, row in rows.items() if
                     row.get("batch_status") != "observed" or
                     row.get("latest_raw_ohlcv_match") is not True)
    attempted = [s for s in missing if rows[s].get("batch_status") == "observed" or rows[s].get("batch_error")]
    other = [s for s, row in sorted(rows.items()) if s not in missing and row.get("batch_status") == "observed"
             and (row.get("corporate_action_suspected") is True or row.get("financial_status") != "fresh_secondary_candidate"
                  or row.get("official_quarter_comparison") == "mismatch"
                  or (row.get("technical_calculated") is not True and row.get("sma200_applicability") != "not_yet_eligible"))]
    priority = (attempted + other)[:budget]
    return {"missing_daily_symbols": missing, "other_actionable_symbols": other,
            "remaining_actionable_symbols": [s for s in attempted + other if s not in priority],
            "ai_priority_symbols": priority,
            "remaining_daily_symbols": [s for s in missing if s not in priority], "publish_allowed": False}


def discover_priority(report, *, discover=None, free_confirmed=False):
    """Injected trusted, free-only AI adapter; source leads stay unverified."""
    scope = recovery_scope(report)
    outcomes = {}
    if free_confirmed is not True or not callable(discover):
        return scope | {"status": "awaiting_confirmed_free_ai", "leads": outcomes}
    for symbol in scope["ai_priority_symbols"]:
        row = report["stocks"][symbol]
        try:
            leads = parse_ai_leads(discover(symbol, row["isin"], report["session"]))
        except Exception:
            leads = ()
        outcomes[symbol] = {"source_urls": list(leads), "reasons": list(classify(row)), "verified": False}
    return scope | {"status": "source_discovery_only", "leads": outcomes}


def free_ai_discover(symbol, isin, session):
    """Use existing connector, only explicit free provider and entitlement flag."""
    from msk_ai_connector_v2 import request_ai, configured_providers
    provider = os.environ.get("MSK_AI_RECOVERY_FREE_PROVIDER", "").strip().lower()
    keys = {"groq": ("GROQ_API_KEY", "MSK_GROQ_MODEL"),
            "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY", "MSK_GEMINI_MODEL")}.get(provider)
    if not keys or os.environ.get("MSK_AI_RECOVERY_FREE_CONFIRMED") != "1":
        return {}
    safe_env = {k: os.environ[k] for k in keys if k in os.environ}
    if not configured_providers(safe_env):
        return {}
    response = request_ai([{"role": "user", "content":
        f"Find known original official NSE/BSE public evidence URLs for {symbol}, ISIN {isin}, completed session {session}. "
        "Return only JSON with source_urls (up to 3 exact URLs) or an empty list. Do not guess, supply prices or assert verification."}],
        system="Source discovery only. JSON object containing source_urls.", max_tokens=240,
        financial=False, env=safe_env)
    return json.loads(response.text) if response.ok else {}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    def checkpoint(report):
        write_recovery_bank("msk_250_pilot_report.json", report)
        write_recovery_bank("msk_250_missing_data.json", build_recovery_bank(report, args.session))
    def membership():
        return load_membership()
    report = run(args.session, target=250, membership_loader=membership, checkpoint=checkpoint)
    # Only actual gaps enter the bounded AI lane. All other evidence gaps
    # remain in the full separate recovery bank. No production use.
    report["ai_daily_recovery"] = discover_priority(report, discover=free_ai_discover,
        free_confirmed=os.environ.get("MSK_AI_RECOVERY_FREE_CONFIRMED") == "1")
    checkpoint(report)
    print("MSK_250_PILOT " + json.dumps({k:v for k,v in report.items() if k!="stocks"},sort_keys=True),flush=True)
    # Daily shadow success is separate from full research verification.
    raise SystemExit(0 if report.get("first_100_gate", {}).get("stage_eligible") is True
                     and report.get("daily_shadow_coverage", {}).get("stage_eligible") is True else 1)


if __name__ == "__main__":
    main()
