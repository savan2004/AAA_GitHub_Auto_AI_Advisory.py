"""Private-review artifacts: synthetic holdings only, no user data or delivery."""
import hashlib
import io
import json
import os
from datetime import date
from decimal import Decimal
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from test_portfolio_doctor_ten_stock_csv import (
    candles, stock_record, NOW, ASOF, texts,
)
from portfolio_doctor_report import build_pdf_bytes
from portfolio_doctor_company_research import prepare_company_pages
from portfolio_doctor_risk_history import calculate_historical_risk
from msk_ai_builder_allocation import ApprovedCandidate, allocate_portfolio

def write_sample(folder, name, raw, required, pages):
    extracted = texts(raw)
    if len(extracted) != pages or any(term not in "\n".join(extracted) for term in required):
        raise AssertionError("Synthetic PDF acceptance failed: " + name)
    (folder / name).write_bytes(raw)
    return {"file": name, "pages": pages, "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(), "mode": "SYNTHETIC_QA_ONLY"}

def main():
    folder = ROOT / "doctor-pdf-qa"
    folder.mkdir(exist_ok=True)
    symbols = [f"SAMPLE{i:02}" for i in range(10)]
    frames = {s: candles(i) for i, s in enumerate(symbols)}
    rows = [stock_record(s, frames[s]) for s in symbols]
    rows[-1].update(exchange="BSE", qty=0.125)
    peers = dict(roster_verified=True, roster_observed="2026-11-23",
                 roster_url="synthetic roster fixture",
                 doctor_preferences=("medium", 36),
                 held_industries={s:"Capital Goods" for s in symbols[:-1]})
    with patch("msk_ai_builder_automatic.automatic_enabled", return_value=False):
        raw = build_pdf_bytes(rows, peers=peers,
            companies=prepare_company_pages(rows, frames, now=NOW),
            risk=calculate_historical_risk(rows, frames, now=NOW))
    manifest = [write_sample(folder, "01-synthetic-ten-holdings.pdf", raw,
        ["YOUR MONEY AT A GLANCE", "BSE:SAMPLE09 | Qty 0.125",
         "CURRENT AND PROPOSED ALLOCATION", "Unknown / unclassified",
         "You invested Rs 866.88", "Value at last close Rs 1,975.96",
         "Change in value Rs +1,109.08", "Gain/loss Rs +29.98",
         "Unavailable: no approved research"], 17)]
    # Test model rendering only; the injected fixture is NOT an approval.
    rec = stock_record("SAMPLE01", candles(0))
    rec.update(exchange="BSE", qty=1000, close=100.25)
    other = stock_record("SAMPLE02", candles(1))
    other.update(qty=1, close=50.47)
    session = date.fromisoformat(ASOF)
    def fixture_plan(profile, raw, *, latest_session):
        candidate = ApprovedCandidate("SAMPLE01", "IN0000000001", "Capital Goods",
            latest_session, Decimal("100"), Decimal("85"))
        return allocate_portfolio(profile, [candidate], expected_session=session), {}
    with patch("msk_ai_builder_automatic.automatic_enabled", return_value=True), \
         patch("portfolio_doctor_live.expected_doctor_session", return_value=session), \
         patch("msk_ai_builder_automatic.approved_plan", side_effect=fixture_plan):
        raw = build_pdf_bytes([rec, other], peers={"doctor_preferences": ("medium", 36)})
    manifest.append(write_sample(folder, "02-synthetic-model-fixture.pdf", raw,
        ["CURRENT AND PROPOSED ALLOCATION", "ILLUSTRATIVE REBALANCING",
         "Modeled cash", "NSE:SAMPLE01", "BSE:SAMPLE01"], 6))
    (folder / "manifest.json").write_text(json.dumps({
        "commit": os.getenv("GITHUB_SHA", "local"),
        "pr_head": os.getenv("MSK_QA_HEAD", "local"),
        "mode": "SYNTHETIC_ONLY_NOT_APPROVED_FOR_RELEASE",
        "telegram_delivery": "NOT_TESTED", "reports": manifest}, indent=2))
    (folder / "READ-ME.txt").write_text(
        "SYNTHETIC QA ONLY. All holdings, prices, and model approval are fixtures. "
        "Never send these samples to customers. Not evidence of production delivery.")
    print("MSK_DOCTOR_SYNTHETIC_PDF_QA_PASS", json.dumps(manifest))

if __name__ == "__main__":
    main()
