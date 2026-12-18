"""Lightweight one-page MSK equity research PDF.

This path deliberately reuses the existing verified data collection and research
calculations but skips every chart renderer, peer-history expansion, AI narrative,
and optional visual asset. It is intended for the memory-constrained channel
publisher; it does not weaken the source/freshness/financial evidence gates.
"""
from __future__ import annotations

import hashlib
import html
import os
import re
from datetime import datetime, timezone, timedelta
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable
from pypdf import PdfReader

IST = timezone(timedelta(hours=5, minutes=30))
NAVY = colors.HexColor("#0B2545")
TEAL = colors.HexColor("#137C8B")
INK = colors.HexColor("#1A1F27")
MUTED = colors.HexColor("#5A6472")
PALE = colors.HexColor("#F2F4F7")
BORDER = colors.HexColor("#D6DBE3")


def _e(value) -> str:
    return html.escape(str(value if value is not None else "—"), quote=True)


def _num(value, digits=2, suffix=""):
    try:
        number = float(value)
        if number != number or abs(number) == float("inf"):
            return "—"
        return f"{number:,.{digits}f}{suffix}"
    except (TypeError, ValueError, OverflowError):
        return "—"


def _source_label(stm, key):
    sources = (stm or {}).get("sources") or {}
    value = sources.get(key) if isinstance(sources, dict) else None
    return value or (stm or {}).get("source") or "Source not identified"


def _safe_link(url):
    value = str(url or "").strip()
    return value if value.startswith("https://") and len(value) <= 500 else None


def build_single_page_research_pdf(symbol: str, output_path: str, *, central_evidence=None) -> dict:
    """Collect and render a strictly one-page report without generating charts."""
    symbol = str(symbol or "").upper().replace(".NS", "").replace(".BO", "").strip()
    if not re.fullmatch(r"[A-Z0-9&._-]{1,30}", symbol):
        raise ValueError("invalid_symbol")

    import report_generator as rg

    # The bridge has its own request lock. Also respect the normal MSK report
    # lock so two independent PDF paths cannot run expensive collection together.
    if not rg._REPORT_GENERATION_LOCK.acquire(blocking=False):
        raise RuntimeError("report_generator_busy")
    try:
        original_peer = rg._find_peers
        try:
            # Peers and their bulk price histories add network/memory cost but
            # are not required for this compact evidence snapshot.
            from nifty500_collector import get_stock_sector
            rg._find_peers = lambda *_a, **_k: (get_stock_sector(symbol), [])
            inputs = rg.collect_inputs(symbol, central_evidence=central_evidence)
        finally:
            rg._find_peers = original_peer

        # Enforce the same evidence floor as the established institutional bridge.
        df = inputs.get("df")
        stm_input = inputs.get("stm") or {}
        years_input = [v for v in (stm_input.get("years") or []) if isinstance(v, dict) and isinstance(v.get("revenue"), (int, float)) and v["revenue"] > 0 and isinstance(v.get("net_profit"), (int, float))]
        quarters_input = [v for v in (stm_input.get("quarters") or []) if isinstance(v, dict) and isinstance(v.get("revenue"), (int, float)) and v["revenue"] > 0 and isinstance(v.get("net_profit"), (int, float))]
        if df is None or len(df) < 200:
            raise ValueError("need_200_completed_price_sessions")
        if len(years_input) < 3:
            raise ValueError("need_three_verified_annual_statements")
        if len(quarters_input) < 3:
            raise ValueError("need_three_verified_quarterly_statements")
        if (stm_input.get("freshness") or {}).get("status") in ("STALE", "MISSING"):
            raise ValueError("financial_statements_stale")

        # Keep the shared calculations and filing reconciliations; replace all
        # chart entry points with no-ops for this single request only.
        originals = {
            "setup": rg.build_setup_charts,
            "technical": rg.charts.chart_technical,
            "relative": rg.charts.chart_relative_and_drawdown,
            "score": rg.charts.chart_scorecard,
            "financials": rg.charts.chart_financials,
            "quarterly": rg.render_quarterly_chart,
            "shareholding": rg.charts.chart_shareholding,
        }
        try:
            rg.build_setup_charts = lambda *_a, **_k: None
            rg.charts.chart_technical = lambda *_a, **_k: None
            rg.charts.chart_relative_and_drawdown = lambda *_a, **_k: None
            rg.charts.chart_scorecard = lambda *_a, **_k: None
            rg.charts.chart_financials = lambda *_a, **_k: None
            rg.render_quarterly_chart = lambda *_a, **_k: None
            rg.charts.chart_shareholding = lambda *_a, **_k: None
            R = rg.assemble(inputs, use_ai=False)
        finally:
            rg.build_setup_charts = originals["setup"]
            rg.charts.chart_technical = originals["technical"]
            rg.charts.chart_relative_and_drawdown = originals["relative"]
            rg.charts.chart_scorecard = originals["score"]
            rg.charts.chart_financials = originals["financials"]
            rg.render_quarterly_chart = originals["quarterly"]
            rg.charts.chart_shareholding = originals["shareholding"]

        if (R.get("filing_evidence") or {}).get("status") == "mismatch":
            raise ValueError("quarter_filing_mismatch")
        if (R.get("annual_evidence") or {}).get("status") == "mismatch":
            raise ValueError("annual_filing_mismatch")
        if (R.get("sc") or {}).get("insufficient_evidence"):
            raise ValueError("insufficient_verified_financial_evidence")

        t, fv, rk, sc = R["t"], R["fv"], R["rk"], R["sc"]
        stm = R.get("stm") or {}
        styles = {
            "title": ParagraphStyle("sp_title", fontName="Helvetica-Bold", fontSize=15, leading=17, textColor=colors.white),
            "sub": ParagraphStyle("sp_sub", fontName="Helvetica", fontSize=7, leading=9, textColor=colors.HexColor("#DCE7F2")),
            "h": ParagraphStyle("sp_h", fontName="Helvetica-Bold", fontSize=8, leading=9, textColor=NAVY),
            "body": ParagraphStyle("sp_body", fontName="Helvetica", fontSize=6.5, leading=8, textColor=INK),
            "small": ParagraphStyle("sp_small", fontName="Helvetica", fontSize=5.6, leading=6.7, textColor=MUTED),
            "right": ParagraphStyle("sp_right", fontName="Helvetica-Bold", fontSize=8, leading=9, alignment=TA_RIGHT, textColor=colors.white),
            "th": ParagraphStyle("sp_th", fontName="Helvetica-Bold", fontSize=6, leading=7, textColor=colors.white),
            "cell": ParagraphStyle("sp_cell", fontName="Helvetica", fontSize=6, leading=7, textColor=INK),
            "cellb": ParagraphStyle("sp_cellb", fontName="Helvetica-Bold", fontSize=6, leading=7, textColor=INK),
        }
        P = lambda value, style="body": Paragraph(str(value), styles[style])
        story = []

        banner = Table([[
            [P(_e(R["name"]), "title"), P(f"NSE: {_e(symbol)}  |  {_e(R.get('sector') or 'Sector unavailable')}  |  EDUCATIONAL RESEARCH", "sub")],
            [P("CMP ₹" + _num(t.get("ltp")), "right"), P("EOD " + _e(R.get("price_session")), "sub")],
        ]], colWidths=[126 * mm, 52 * mm])
        banner.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), NAVY), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]))
        story += [banner, Spacer(1, 4),
                  P(f"Generated { _e(R.get('generated')) }  |  Price session { _e(R.get('price_session')) }  |  {int(t.get('bars') or 0)} verified daily bars", "small"),
                  HRFlowable(width="100%", thickness=0.8, color=TEAL, spaceBefore=2, spaceAfter=4)]

        core = [
            ("P/E (TTM)", _num(fv.get("pe"), 1) + "x"),
            ("Forward P/E", _num(fv.get("fwd_pe"), 1) + "x"),
            ("P/B", _num(fv.get("pb"), 1) + "x"),
            ("EPS", "₹" + _num(fv.get("eps"))),
            ("ROE", _num(fv.get("roe"), 1, "%")),
            ("ROCE", _num(fv.get("roce"), 1, "%")),
            ("Debt / Equity", _num(fv.get("de"), 2)),
            ("Market cap", _num((fv.get("mcap") or 0) / 1e7, 0) + " Cr" if fv.get("mcap") else "—"),
        ]
        metrics = [[P("<b>VALUATION & FUNDAMENTALS</b>", "h"), P("<b>RISK & TECHNICAL SNAPSHOT</b>", "h")],
                   [P("  |  ".join(f"{_e(k)}: <b>{_e(v)}</b>" for k, v in core[:4])), P(f"Risk: <b>{_e(rk.get('level'))}</b>  |  Annual vol: <b>{_num(rk.get('ann_vol'),1,'%')}</b>  |  Beta: <b>{_num(rk.get('beta'))}</b>")],
                   [P("  |  ".join(f"{_e(k)}: <b>{_e(v)}</b>" for k, v in core[4:])), P(f"RSI14: <b>{_num(t.get('rsi'),1)}</b>  |  Trend: <b>{_e(t.get('trend'))}</b>  |  52W: <b>₹{_num(t.get('w52l'),0)}–₹{_num(t.get('w52h'),0)}</b>")]]
        mt = Table(metrics, colWidths=[89 * mm, 89 * mm])
        mt.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"TOP"),("BACKGROUND",(0,0),(-1,0),PALE),
                                ("BOX",(0,0),(-1,-1),0.4,BORDER),("INNERGRID",(0,0),(-1,-1),0.3,BORDER),
                                ("LEFTPADDING",(0,0),(-1,-1),5),("RIGHTPADDING",(0,0),(-1,-1),5),
                                ("TOPPADDING",(0,0),(-1,-1),4),("BOTTOMPADDING",(0,0),(-1,-1),4)]))
        story += [mt, Spacer(1, 4)]

        years = (stm.get("years") or [])[-3:]
        quarters = (stm.get("quarters") or [])[-4:]
        fin_rows = [[P("PERIOD", "th"), P("REVENUE", "th"), P("NET PROFIT", "th"), P("EPS", "th"), P("OPM", "th")]]
        for row in years:
            fin_rows.append([P(_e(row.get("label")), "cellb"), P(_num(row.get("revenue"),1), "cell"),
                             P(_num(row.get("net_profit"),1), "cell"), P(_num(row.get("eps")), "cell"),
                             P(_num(row.get("opm"),1,"%"), "cell")])
        for row in quarters[-2:]:
            fin_rows.append([P(_e(row.get("label")) + " Q", "cellb"), P(_num(row.get("revenue"),1), "cell"),
                             P(_num(row.get("net_profit"),1), "cell"), P(_num(row.get("eps")), "cell"),
                             P(_num(row.get("opm"),1,"%"), "cell")])
        ft = Table(fin_rows, colWidths=[32*mm, 36*mm, 36*mm, 30*mm, 34*mm], repeatRows=1)
        ft.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),NAVY),("VALIGN",(0,0),(-1,-1),"MIDDLE"),
                                ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,PALE]),("BOX",(0,0),(-1,-1),0.4,BORDER),
                                ("INNERGRID",(0,0),(-1,-1),0.25,BORDER),("LEFTPADDING",(0,0),(-1,-1),4),
                                ("RIGHTPADDING",(0,0),(-1,-1),4),("TOPPADDING",(0,0),(-1,-1),2.4),
                                ("BOTTOMPADDING",(0,0),(-1,-1),2.4)]))
        story += [P("REPORTED FINANCIAL HISTORY (source periods; values in source-reported units)", "h"), ft, Spacer(1, 4)]

        strengths = (R.get("flags") or {}).get("strengths") or []
        risks = (R.get("flags") or {}).get("risks") or []
        sr = Table([[P("STRENGTHS", "h"), P("RISKS / LIMITATIONS", "h")],
                    [P("<br/>".join("• " + _e(x) for x in strengths[:3]) or "Not established from available evidence"),
                     P("<br/>".join("• " + _e(x.get("title")) + ": " + _e(x.get("evidence")) for x in risks[:3]) or "No model risk flag; this is not proof of no risk")]],
                   colWidths=[89*mm,89*mm])
        sr.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"TOP"),("BACKGROUND",(0,0),(-1,0),PALE),
                                ("BOX",(0,0),(-1,-1),0.4,BORDER),("INNERGRID",(0,0),(-1,-1),0.3,BORDER),
                                ("LEFTPADDING",(0,0),(-1,-1),5),("RIGHTPADDING",(0,0),(-1,-1),5),
                                ("TOPPADDING",(0,0),(-1,-1),3),("BOTTOMPADDING",(0,0),(-1,-1),3)]))
        story += [sr, Spacer(1, 3)]

        source_items = [
            f"Price: verified completed NSE EOD series, session {R.get('price_session')}; exact-session validation applied.",
            f"Annual statements: {_source_label(stm, 'years')} ({len(stm.get('years') or [])} periods).",
            f"Quarterly statements: {_source_label(stm, 'quarters')} ({len(stm.get('quarters') or [])} periods).",
            f"Quarterly filing reconciliation: {(R.get('filing_evidence') or {}).get('status','not available')}; annual exchange comparison: {(R.get('annual_evidence') or {}).get('status','not available')}.",
        ]
        urls = []
        for evidence in (R.get("filing_evidence") or {}, R.get("annual_evidence") or {}):
            link = _safe_link(evidence.get("source_url"))
            if link and link not in urls:
                urls.append(link)
        src_html = "<br/>".join("• " + _e(x) for x in source_items)
        if urls:
            src_html += "<br/>Primary evidence: " + " | ".join(f'<link href="{_e(u)}" color="#0B2545">source {i+1}</link>' for i,u in enumerate(urls))
        story += [P("SOURCE & EVIDENCE REGISTER", "h"), P(src_html, "small"), Spacer(1, 3),
                  HRFlowable(width="100%", thickness=0.4, color=BORDER, spaceAfter=2),
                  P("<b>Important:</b> Model scores are screening outputs, not calibrated probabilities or price forecasts. Missing or unreconciled fields remain unverified. This automatically generated report is educational information, not investment advice or a solicitation. The author is not a SEBI-registered Research Analyst or Investment Adviser. Verify issuer filings, consolidated/standalone scope and corporate actions before acting. Equity investments carry risk of loss.", "small")]

        doc = SimpleDocTemplate(output_path, pagesize=A4, topMargin=7*mm, bottomMargin=7*mm,
                                leftMargin=16*mm, rightMargin=16*mm,
                                title=f"{R['name']} — MSK Single-page Research", author="MSK Bot Automated Research")
        doc.build(story)
        reader = PdfReader(output_path, strict=True)
        if len(reader.pages) != 1:
            raise ValueError("single_page_layout_overflow")
        with open(output_path, "rb") as handle:
            raw = handle.read()
        if not raw.startswith(b"%PDF-") or len(raw) > 2_000_000:
            raise ValueError("single_page_pdf_integrity_failed")
        return {"symbol": symbol, "pages": 1, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                "price_session": R.get("price_session"), "company_name": R.get("name")}
    finally:
        rg._REPORT_GENERATION_LOCK.release()
