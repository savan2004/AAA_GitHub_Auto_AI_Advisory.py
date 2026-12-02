"""
report_generator.py — Institutional-style equity research PDF  (v2)
────────────────────────────────────────────────────────────────────────────────
Three stages, so each can be tested on its own:

  collect_inputs(sym)   network: price history, Nifty, fundamentals, statements,
                        shareholding, peers, consensus, news   (parallelised)
  assemble(inputs)      research_engine + report_charts → one `R` dict
  build_pdf(R, path)    reportlab presentation only

Report structure
  1  Executive summary  — stance, composite score, horizons, strengths/risks
  2  Investment view    — analyst commentary, bull/bear, valuation cross-check
  3  Technical analysis — chart, multi-timeframe, returns vs Nifty, key levels
  4  Risk & relative performance
  5  Fundamental analysis — valuation, growth, margins, cash flow, 10-yr table
  6  Ownership & peers
  7  Scenarios & trade plan
  8  Risk matrix & catalysts
  9  Appendix — methodology, data sources, glossary, disclaimer

Sections whose data could not be retrieved are omitted (never a page of "N/A").

Public entrypoint (unchanged):
    generate_stock_report_pdf(symbol) -> (ok, path_or_error, company_name)
"""

import os
import re
import html as _html
import logging
import math
import tempfile
import threading
from datetime import datetime, timezone, timedelta
from typing import Optional, Tuple, List
from concurrent.futures import ThreadPoolExecutor, wait

import matplotlib
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.enums import TA_RIGHT, TA_LEFT
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image as RLImage,
    HRFlowable, PageBreak, CondPageBreak, KeepTogether,
)

import research_engine as eng
from research_reasoning import build_reasoning
from research_filing_evidence import (repair_verified_quarter_eps, annual_exchange_comparison, official_four_quarter_eps)
import report_charts as charts
from pdf_technical_setup import build_setup_charts
from report_quarterly_charts import render_quarterly_chart

logger = logging.getLogger(__name__)

OUTPUT_DIR = os.path.join("output", "reports")
os.makedirs(OUTPUT_DIR, exist_ok=True)
# Bound the expensive on-demand report pipeline per bot process.
_REPORT_GENERATION_LOCK = threading.Lock()

# ══════════════════════════════════════════════════════════════════════════
# Fonts — DejaVu ships with matplotlib and has the ₹ glyph (Helvetica does not)
# ══════════════════════════════════════════════════════════════════════════
FONT, BOLD, OBLQ = "Helvetica", "Helvetica-Bold", "Helvetica-Oblique"
HAS_RUPEE = False
try:
    _fd = os.path.join(matplotlib.get_data_path(), "fonts", "ttf")
    pdfmetrics.registerFont(TTFont("DV", os.path.join(_fd, "DejaVuSans.ttf")))
    pdfmetrics.registerFont(TTFont("DV-B", os.path.join(_fd, "DejaVuSans-Bold.ttf")))
    pdfmetrics.registerFont(TTFont("DV-I", os.path.join(_fd, "DejaVuSans-Oblique.ttf")))
    pdfmetrics.registerFont(TTFont("DV-BI", os.path.join(_fd, "DejaVuSans-BoldOblique.ttf")))
    pdfmetrics.registerFontFamily("DV", normal="DV", bold="DV-B", italic="DV-I", boldItalic="DV-BI")
    FONT, BOLD, OBLQ, HAS_RUPEE = "DV", "DV-B", "DV-I", True
except Exception as _e:                                       # pragma: no cover
    logger.warning(f"[Report] DejaVu fonts unavailable, falling back to Helvetica: {_e}")

# ── palette ──────────────────────────────────────────────────────────────
NAVY = colors.HexColor("#0B2545")
GREEN, RED = colors.HexColor("#1B8A5A"), colors.HexColor("#C62828")
GREY, GREY_LT = colors.HexColor("#5A6472"), colors.HexColor("#F2F4F7")
BORDER, INK = colors.HexColor("#D6DBE3"), colors.HexColor("#1A1F27")
GREEN_H, RED_H, AMBER_H, GREY_H, NAVY_H = "#1B8A5A", "#C62828", "#B8860B", "#5A6472", "#0B2545"

W = 178 * mm                                                  # usable width


# ══════════════════════════════════════════════════════════════════════════
# text helpers
# ══════════════════════════════════════════════════════════════════════════
def esc(s) -> str:
    return _html.escape(str(s), quote=False)


def _rs(text: str) -> str:
    return text if HAS_RUPEE else text.replace("₹", "Rs ")


_EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\u2B50\u2705\u26A0\uFE0F]+")


def strip_emoji(s: str) -> str:
    return _EMOJI_RE.sub("", s or "").strip()


def n(v, nd=2, suf="", dash="—"):
    if v is None:
        return dash
    try:
        return f"{float(v):,.{nd}f}{suf}"
    except (TypeError, ValueError):
        return dash


def inr(v, nd=2, dash="—"):
    return dash if v is None else f"₹{float(v):,.{nd}f}"


def cr(v, dash="—"):
    if v is None:
        return dash
    return f"{v:,.0f}" if abs(v) >= 100 else f"{v:,.1f}"


def mcap_txt(v):
    try:
        v = float(v)
        if v <= 0:
            return "—"
        c = v / 1e7
        return f"₹{c / 100000:.2f} L Cr" if c >= 100000 else f"₹{c:,.0f} Cr"
    except (TypeError, ValueError):
        return "—"


def sgn_color(v, good_pos=True):
    if v is None:
        return GREY_H
    return GREEN_H if (v >= 0) == good_pos else RED_H


def colored(text, hexcol, bold=True):
    return f"<font color='{hexcol}'>{'<b>' if bold else ''}{text}{'</b>' if bold else ''}</font>"


# ══════════════════════════════════════════════════════════════════════════
# styles
# ══════════════════════════════════════════════════════════════════════════
def S():
    def ps(name, **kw):
        base = dict(fontName=FONT, fontSize=8.6, leading=12.4, textColor=INK)
        base.update(kw)
        return ParagraphStyle(name, **base)
    return {
        "body": ps("body"),
        "just": ps("just", alignment=4),
        "small": ps("small", fontSize=7.4, leading=10, textColor=GREY),
        "tiny": ps("tiny", fontSize=6.6, leading=9, textColor=GREY),
        "h1": ps("h1", fontName=BOLD, fontSize=12.5, leading=16, textColor=NAVY, spaceBefore=10, spaceAfter=2),
        "h2": ps("h2", fontName=BOLD, fontSize=9.4, leading=13, textColor=NAVY, spaceBefore=6, spaceAfter=2),
        "title": ps("title", fontName=BOLD, fontSize=19, leading=23, textColor=colors.white),
        "sub": ps("sub", fontSize=8.8, leading=12, textColor=colors.HexColor("#C6D4E8")),
        "px": ps("px", fontName=BOLD, fontSize=17, leading=21, textColor=colors.white, alignment=TA_RIGHT),
        "pxs": ps("pxs", fontSize=8.8, leading=12, textColor=colors.white, alignment=TA_RIGHT),
        "cell": ps("cell", fontSize=8, leading=10.6),
        "cellb": ps("cellb", fontName=BOLD, fontSize=8, leading=10.6),
        "cellr": ps("cellr", fontSize=8, leading=10.6, alignment=TA_RIGHT),
        "cellrb": ps("cellrb", fontName=BOLD, fontSize=8, leading=10.6, alignment=TA_RIGHT),
        "th": ps("th", fontName=BOLD, fontSize=7.8, leading=10, textColor=colors.white),
        "thr": ps("thr", fontName=BOLD, fontSize=7.8, leading=10, textColor=colors.white, alignment=TA_RIGHT),
        "lab": ps("lab", fontSize=7.4, leading=9.6, textColor=GREY),
        "big": ps("big", fontName=BOLD, fontSize=20, leading=24, textColor=NAVY),
        "stance": ps("stance", fontName=BOLD, fontSize=12, leading=15, textColor=NAVY),
        "bullet": ps("bullet", fontSize=8.4, leading=11.8, leftIndent=9, bulletIndent=0),
        "disc": ps("disc", fontSize=6.8, leading=9.2, textColor=GREY, alignment=TA_LEFT),
    }


ST = S()


def P(text, style="body"):
    return Paragraph(_rs(text), ST[style])


def img(path, width=W):
    try:
        iw, ih = ImageReader(path).getSize()
        return RLImage(path, width=width, height=width * ih / iw)
    except Exception as e:
        logger.warning(f"[Report] image embed failed: {e}")
        return None


def section(title, sub=None, *, min_space_mm=60):
    out = [CondPageBreak(min_space_mm * mm), P(esc(title), "h1"),
           HRFlowable(width="100%", thickness=1.2, color=NAVY, spaceAfter=5)]
    if sub:
        out += [P(esc(sub), "small"), Spacer(1, 3)]
    return out


def table(data, widths, header=True, zebra=True, extra=None):
    t = Table(data, colWidths=widths, repeatRows=1 if header else 0)
    st = [("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
          ("TOPPADDING", (0, 0), (-1, -1), 3.2), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.2),
          ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
          ("LINEBELOW", (0, 0), (-1, -1), 0.4, BORDER),
          ("BOX", (0, 0), (-1, -1), 0.5, BORDER)]
    if header:
        st += [("BACKGROUND", (0, 0), (-1, 0), NAVY)]
    if zebra:
        st += [("ROWBACKGROUNDS", (0, 1 if header else 0), (-1, -1), [colors.white, GREY_LT])]
    if extra:
        st += extra
    t.setStyle(TableStyle(st))
    return t


def kv(rows, widths=(38 * mm, 51 * mm, 38 * mm, 51 * mm)):
    data = [[P(a, "lab"), P(b, "cellb"), P(c, "lab"), P(d, "cellb")] for a, b, c, d in rows]
    return table(data, list(widths), header=False)


def callout(text, hexcol=NAVY_H, bg="#F2F6FC"):
    t = Table([[P(text)]], colWidths=[W])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(bg)),
                           ("LINEBEFORE", (0, 0), (0, -1), 3, colors.HexColor(hexcol)),
                           ("LEFTPADDING", (0, 0), (-1, -1), 9), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                           ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    return t


def bullets(items: List[str], color_hex=None):
    out = []
    for it in items:
        mark = f"<font color='{color_hex}'>●</font>" if color_hex else "•"
        out.append(Paragraph(_rs(f"{mark}&nbsp;&nbsp;{it}"), ST["bullet"]))
    return out


# ══════════════════════════════════════════════════════════════════════════
# Canvas — header / footer / "Page x of y"
# ══════════════════════════════════════════════════════════════════════════
def make_canvas(meta: dict):
    class NumberedCanvas(rl_canvas.Canvas):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self._saved = []

        def showPage(self):
            self._saved.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._saved)
            for st in self._saved:
                self.__dict__.update(st)
                self._chrome(total)
                super().showPage()
            super().save()

        def _chrome(self, total):
            w, h = A4
            self.saveState()
            self.setFillColor(NAVY)
            self.rect(0, h - 13, w, 13, fill=1, stroke=0)
            self.setFillColor(colors.white)
            self.setFont(BOLD, 7.6)
            self.drawString(16 * mm, h - 9, f"{meta.get('brand', 'AutoAI Advisory')}  |  {meta.get('kind', 'Equity Research')}")
            self.setFont(FONT, 7.6)
            self.drawRightString(w - 16 * mm, h - 9, meta.get("right") or f"{meta['name'][:40]}  ·  NSE: {meta['sym']}")
            self.setStrokeColor(BORDER)
            self.setLineWidth(0.5)
            self.line(16 * mm, 13 * mm, w - 16 * mm, 13 * mm)
            self.setFillColor(GREY)
            self.setFont(FONT, 6.8)
            self.drawString(16 * mm, 9 * mm, f"Generated {meta['generated']}  ·  Automated research for educational use. Not SEBI-registered advice.")
            self.drawRightString(w - 16 * mm, 9 * mm, f"Page {self._pageNumber} of {total}")
            self.restoreState()
    return NumberedCanvas


# ══════════════════════════════════════════════════════════════════════════
# STAGE 1 — collect (network)
# ══════════════════════════════════════════════════════════════════════════
def _safe(fn, *a, default=None, **k):
    try:
        return fn(*a, **k)
    except Exception as e:
        logger.warning(f"[Report] {getattr(fn, '__name__', 'call')} failed: {str(e)[:120]}")
        return default


def _find_peers(sym: str, max_peers: int = 5, timeout: int = 25):
    from nifty500_collector import get_stock_sector, SECTOR_STOCKS
    from fundamentals import get_fundamentals
    from market_data import bulk_history
    from research_peer_identity import verified_industry_candidates

    sector = get_stock_sector(sym)
    exact = verified_industry_candidates(sym)
    if exact is not None:
        # A time-limited official basic-industry identity screen takes priority
        # over the old heterogeneous "Retail & Lifestyle" hardcoded group.
        if exact["expired"]:
            logger.warning("[Report] official basic-industry peer identities expired for %s", sym)
            return sector, []
        candidates = list(exact["candidates"])[:max_peers]
        cands = [symbol for symbol, _name, _url in candidates]
        identities = {symbol: (name, url) for symbol, name, url in candidates}
    else:
        if not sector or "Others" in sector:
            return sector, []
        cands = [s for s in SECTOR_STOCKS.get(sector, []) if s != sym][:max_peers + 4]
        identities = {}

    if not cands:
        return sector, []

    peers = []
    pool = ThreadPoolExecutor(max_workers=min(6, max(1, len(cands))))
    try:
        futs = {pool.submit(_safe, get_fundamentals, c): c for c in cands}
        done, _ = wait(futs.keys(), timeout=timeout)
        for f in done:
            c = futs[f]
            d = f.result() or {}
            label, url = identities.get(c, (None, None))
            # Exact peers retain identity even when a downstream financial
            # provider fails: missing numbers are shown as dashes, not invented.
            if d.get("mcap") or label:
                peers.append({
                    "sym": c,
                    "name": d.get("name") or label or c,
                    "mcap": d.get("mcap"),
                    "pe": d.get("pe"),
                    "roe": d.get("roe"),
                    **({"industry": exact["industry"],
                        "industry_asof": exact["observed_date"],
                        "industry_source": url} if label else {}),
                })
    finally:
        pool.shutdown(wait=False)

    # Even a timed-out request has a documented industry identity; it may
    # appear with N/A metrics rather than silently disappearing.
    if identities:
        found = {p["sym"] for p in peers}
        for c in cands:
            if c not in found:
                label, url = identities[c]
                peers.append({
                    "sym": c, "name": label, "mcap": None, "pe": None, "roe": None,
                    "industry": exact["industry"],
                    "industry_asof": exact["observed_date"],
                    "industry_source": url,
                })
    peers.sort(key=lambda p: p["mcap"] or 0, reverse=True)
    peers = peers[:max_peers]
    if peers:
        hist = _safe(bulk_history, [p["sym"] for p in peers], "1y", default={}) or {}
        for p in peers:
            df = hist.get(p["sym"])
            p["ret_1y"] = (
                round((float(df["Close"].iloc[-1]) / float(df["Close"].iloc[0]) - 1) * 100, 1)
                if df is not None and len(df) > 100 else None
            )
    return sector, peers

def _real_news(sym: str) -> List[str]:
    """Fail closed: plain-text search results are not dated, attributable news.

    Keep news out of client PDFs until the provider supplies individually
    verified article URLs, publisher names and publication timestamps.
    """
    logger.info("[Report] unsourced text headlines withheld for %s", sym)
    return []


def _require_latest_completed_eod(market: dict, expected_session) -> str:
    """Reject current intraday and stale daily bars before publishing an EOD PDF.

    The central market_breadth calendar helper applies the 16:00 IST buffer
    and conservative weekend/holiday treatment. Never relabel an incomplete
    same-day candle as a completed close.
    """
    observed = market.get("candle_date") if isinstance(market, dict) else None
    expected = expected_session.isoformat() if hasattr(expected_session, "isoformat") else None
    if not expected or observed != expected:
        raise ValueError("Research report withheld: latest completed NSE EOD session not verified")
    return observed

def _expected_research_pdf_session(*, central_evidence=None, now=None):
    """Use the Doctor's 17:00 IST EOD buffer for the shared central evidence path."""
    if central_evidence is not None:
        from portfolio_doctor_live import IST, expected_doctor_session
        return expected_doctor_session(now or datetime.now(IST))
    from market_breadth import expected_completed_session
    return expected_completed_session()


def collect_inputs(sym: str, *, official_reference=None, central_evidence=None) -> dict:
    from data_engine import get_hist, get_info
    from fundamentals import get_fundamentals
    from market_data import index_history
    import research_data as rd

    # Apply the existing completed-session recovery to every NSE report.
    # It removes current incomplete bars and never splices separate sources.
    from research_pdf_fresh_history import verified_pdf_history
    expected_session = _expected_research_pdf_session(central_evidence=central_evidence)
    if central_evidence is not None:
        from msk_central_pdf_evidence_v4 import CentralPDFEvidence
        if not isinstance(central_evidence,CentralPDFEvidence) or official_reference is not None:
            raise ValueError("explicit central evidence required without competing reference")
        official_reference=central_evidence.reference(expected_session,[sym])
        df=verified_pdf_history(sym,get_hist,str(expected_session),
            official_reference=official_reference,prior_fetch=central_evidence.reference)
    elif official_reference is not None:
        df=verified_pdf_history(sym,get_hist,str(expected_session),official_reference=official_reference)
    else:
        df=verified_pdf_history(sym,get_hist,str(expected_session))
    if df is None or df.empty or len(df) < 60:
        raise ValueError(f"Not enough price history for {sym} (need at least 60 sessions).")
    # A complete-looking but year-old chart must never publish current
    # valuation/trade commentary. Refuse undated, future and stale OHLCV.
    from technical_price_safety import technical_price_context
    market = technical_price_context(df)
    if market is None:
        raise ValueError("Research report withheld: historical price session stale or unverified")
    _require_latest_completed_eod(market, expected_session)
    ltp = market["historical_close"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        f_nifty = pool.submit(_safe, index_history, "^NSEI", "1y")
        f_fund = pool.submit(_safe, get_fundamentals, sym, default={})
        f_info = pool.submit(_safe, get_info, sym, default={})
        f_stm = pool.submit(_safe, rd.get_statements, sym)
        f_ext = pool.submit(_safe, rd.get_screener_extras, sym, default={})
        f_peer = pool.submit(_safe, _find_peers, sym, default=(None, []))
        f_cons = pool.submit(_safe, rd.get_consensus, sym, ltp)
        f_news = pool.submit(_safe, _real_news, sym, default=[])
        inputs = dict(
            sym=sym, df=df, nifty=f_nifty.result(), fund=f_fund.result() or {},
            info=f_info.result() or {}, stm=f_stm.result(), extras=f_ext.result() or {},
            consensus=f_cons.result(), news=f_news.result() or [],
        )
        sector, peers = f_peer.result() or (None, [])
    inputs.update(sector=sector, peers=peers)
    inputs["name"] = inputs["fund"].get("name") or inputs["info"].get("name") or sym
    return inputs


# ══════════════════════════════════════════════════════════════════════════
# STAGE 2 — assemble (engine + charts)
# ══════════════════════════════════════════════════════════════════════════
def assemble(inp: dict, use_ai: bool = True) -> dict:
    sym, name, df = inp["sym"], inp["name"], inp["df"]
    nifty, fund, peers = inp.get("nifty"), inp.get("fund") or {}, inp.get("peers") or []
    sh = (inp.get("extras") or {}).get("shareholding") or []
    has_nifty = nifty is not None and not nifty.empty

    t = eng.compute_technicals(df, nifty)
    rk = eng.compute_risk(df, nifty)
    # Reconcile before any fundamentals, charts, model scores or narrative.
    statements, filing_evidence = repair_verified_quarter_eps(sym, inp.get("stm"))
    inp = {**inp, "stm": statements}
    eps_correction = filing_evidence.get("eps_correction")
    if eps_correction:
        # The raw provider TTM EPS has an unknown basis. Reuse the existing
        # four-consecutive-quarter / price-P/E check instead of patching TTM.
        fund = {**fund, "eps": None}
    fv = eng.compute_fundamentals(fund, statements, inp.get("extras") or {}, peers, inp.get("sector"), t["ltp"])
    if eps_correction:
        if fv.get("eps") is not None:
            fv["eps_basis"] = "mixed quarterly sum with latest basic EPS from official NSE filing"
        # P/E is a separate provider observation; do not build an implied
        # fair value from partly reconciled quarterly EPS.
        fv["implied_peer_value"] = None
        fv["implied_upside"] = None
    annual_evidence = annual_exchange_comparison(sym, inp.get("stm"))
    if filing_evidence.get("status") == "partial_match":
        exchange_ttm = official_four_quarter_eps(sym, filing_evidence.get("period_end"))
        if exchange_ttm is not None and fv.get("pe") and t["ltp"] > 0:
            if abs(exchange_ttm * float(fv["pe"]) / t["ltp"] - 1) <= 0.15:
                old_eps = fv.get("eps")
                fv["eps"] = exchange_ttm
                fv["eps_basis"] = (
                    "sum of four reported basic quarterly EPS from dated issuer filings; "
                    "weighted-average shares may differ"
                )
                fv["eps_secondary"] = old_eps
                # Previously derived peer equivalents (if any) used the old EPS.
                # Suppress rather than leave a mismatched mixed-source value.
                fv["implied_peer_value"] = None
                fv["implied_upside"] = None
    sc = eng.compute_scores(t, rk, fv)
    plan = eng.build_trade_plan(t, rk, sc)
    reasoning = build_reasoning(nifty, t, fv, sc, inp.get("sector"))
    fl = eng.build_flags(t, rk, fv, sh, inp.get("consensus"))
    if filing_evidence.get("status") == "partial_match":
        h1_cf = filing_evidence.get("h1_operating_cash_flow_crore")
        h1_profit = filing_evidence.get("h1_profit_crore")
        if h1_cf is not None and h1_profit and h1_profit > 0:
            h1_conversion = h1_cf / h1_profit
            if h1_conversion < 0.60:
                fl["risks"].append({
                    "sev": "Medium",
                    "title": "Low half-year cash conversion",
                    "evidence": (
                        f"FY27 H1 consolidated operating cash flow ₹{h1_cf:,.2f} Cr "
                        f"versus PAT ₹{h1_profit:,.2f} Cr ({h1_conversion:.2f}×). "
                        "Seasonal working capital can affect half-year figures."),
                })
    nar = eng.deterministic_narrative(name, sym, t, rk, fv, sc, plan, sh)
    # LLM commentary is opt-in until its qualitative claims can be verified.
    ai_note = eng.ai_analyst_note(name, sym, inp.get("sector"), t, rk, fv, sc, plan, sh) if (use_ai and
        os.getenv("ALLOW_UNVERIFIED_AI_NARRATIVE", "0") == "1" and
        not sc.get("insufficient_evidence")) else ""

    buzz = None
    try:
        import stocks_buzz
        buzz = stocks_buzz.analyze_stock(sym, df, nifty["Close"] if has_nifty else None)
    except Exception as e:
        logger.debug(f"buzz status skipped: {e}")

    years = (inp.get("stm") or {}).get("years") or []
    chart_pack = build_setup_charts(df, sym, t)
    ch = {
        "tech": charts.chart_technical(df, sym, t) if not chart_pack else None,
        "tech_price": chart_pack["price"] if chart_pack else None,
        "tech_momentum": chart_pack["momentum"] if chart_pack else None,
        "tech_setup": chart_pack["summary"] if chart_pack else None,
        "rel": charts.chart_relative_and_drawdown(df["Close"], nifty["Close"] if has_nifty else None, sym),
        "score": charts.chart_scorecard(sc["pillars"], sc["composite"], sym),
        "fin": charts.chart_financials(years, sym) if years else None,
        "quarters": render_quarterly_chart((inp.get("stm") or {}).get("quarters"), sym),
        "sh": charts.chart_shareholding(sh, sym) if sh else None,
    }
    # Internal RAG evidence only. Never replace a score, trade plan or PDF narrative.
    rag = None
    if os.getenv("MSK_RESEARCH_RAG_ENABLED", "0") == "1":
        try:
            from msk_research_rag import build_research_context
            rag = build_research_context(sym, statements, allow_ai=use_ai)
        except Exception:
            logger.warning("Research evidence retrieval unavailable")
    price_session = df.index[-1].strftime("%d-%b-%Y") if hasattr(df.index[-1], "strftime") else "undated"
    return dict(sym=sym, name=name, sector=strip_emoji(inp.get("sector") or ""), t=t, rk=rk, fv=fv, sc=sc, reasoning=reasoning,
                plan=plan, flags=fl, nar=nar, ai_note=ai_note, buzz=buzz, ch=ch, sh=sh,
                stm=inp.get("stm"), peers=peers, consensus=inp.get("consensus"),
                filing_evidence=filing_evidence, annual_evidence=annual_evidence, research_rag=rag,
                news=inp.get("news") or [], fund=fund, price_session=price_session,
                generated=datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%d-%b-%Y %H:%M IST"))


# ══════════════════════════════════════════════════════════════════════════
# STAGE 3 — build the PDF
# ══════════════════════════════════════════════════════════════════════════
def _stance_color(stance):
    return (GREEN_H if stance.startswith(("HIGH", "CONSTRUCTIVE")) else AMBER_H if stance.startswith("NEUTRAL")
            else RED_H)


def _bias_color(b):
    return GREEN_H if b in ("BULLISH", "FAVOURABLE") else RED_H if b in ("BEARISH", "UNFAVOURABLE") else AMBER_H


def _cover(R, story):
    t, sc, fv, rk = R["t"], R["sc"], R["fv"], R["rk"]
    chg_hex = "#7FE0B0" if t["chg"] >= 0 else "#FF9A9A"
    banner = Table([
        [P(esc(R["name"]), "title"), P(inr(t["ltp"]), "px")],
        [P(f"NSE: {esc(R['sym'])}" + (f"  ·  {esc(R['sector'])}" if R["sector"] else "") + "  ·  Equity Research", "sub"),
         P(f"<font color='{chg_hex}'>{t['chg']:+.2f}% session change</font>", "pxs")],
    ], colWidths=[W * 0.66, W * 0.34])
    banner.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), NAVY), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                ("TOPPADDING", (0, 0), (-1, 0), 13), ("BOTTOMPADDING", (0, 1), (-1, 1), 12),
                                ("LEFTPADDING", (0, 0), (-1, -1), 13), ("RIGHTPADDING", (0, 0), (-1, -1), 13)]))
    story += [banner, Spacer(1, 3),
              P(f"Prepared by: <b>MSK Bot Automated Research</b>  ·  "
                f"{R['generated']}  ·  Price: EOD session {esc(R.get('price_session') or 'unverified')}", "small"), Spacer(1, 8)]

    sc_hex = _stance_color(sc["stance"])
    score_display = ("N/R" if sc.get("insufficient_evidence") else f"{sc['composite']}<font size=11 color='{GREY_H}'> / 100</font>")
    core_keys = ("pe", "roe", "eps", "pb", "de", "mcap")
    core_count = sum(R.get("fv", {}).get(k) is not None for k in core_keys)
    left = [P("COMPOSITE SCORE", "lab"), P(score_display, "big"),
            P(f"Model pillar weight covered: {sc['coverage']}%", "tiny"),
            P(f"Core financial ratios available: {core_count}/6 (not audited)", "tiny")]
    mid = [P("MODEL STANCE", "lab"), P(colored(esc(sc["stance"]), sc_hex), "stance"), Spacer(1, 2), P(esc(sc["action"]))]
    box = Table([[left, mid]], colWidths=[W * 0.24, W * 0.76])
    box.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.8, NAVY), ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F7F9FC")),
                             ("LINEAFTER", (0, 0), (0, 0), 0.5, BORDER), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                             ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                             ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
    story += [box, Spacer(1, 5)]
    if sc.get("insufficient_evidence"):
        story += [P(colored("INSUFFICIENT VERIFIED FINANCIAL DATA:", RED_H) +
                    " No investment rating or trade plan. Review the underlying filings before action.", "small"), Spacer(1, 3)]
    elif sc["veto"]:
        story += [P(colored("Technical veto applied:", AMBER_H) + " composite would read constructive, but price is below key moving averages.", "small"), Spacer(1, 3)]
    if sc["tech_only"]:
        story += [P(colored("Technical-only view:", RED_H) + " fundamental data could not be retrieved for this stock.", "small"), Spacer(1, 3)]

    cells = []
    for k, (lab, score) in sc["horizons"].items():
        cells.append([P(k.upper(), "lab"), P(colored(lab, _bias_color(lab)), "stance"),
                      P(f"score {score}" if score is not None else "insufficient data", "tiny")])
    ht = Table([cells], colWidths=[W / 3] * 3)
    ht.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, BORDER), ("INNERGRID", (0, 0), (-1, -1), 0.5, BORDER),
                            ("LEFTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    story += [ht, Spacer(1, 6)]

    risk_hex = {"Low": GREEN_H, "Moderate": AMBER_H, "High": RED_H}.get(rk.get("level"), GREY_H)
    story.append(kv([
        ["Market cap", mcap_txt(fv.get("mcap")), "52-week range", f"{inr(t['w52l'], 0)} – {inr(t['w52h'], 0)}"],
        ["P/E (TTM)  /  Fwd P/E", f"{n(fv.get('pe'), 1)}  /  {n(fv.get('fwd_pe'), 1)}", "ROE  /  ROCE", f"{n(fv.get('roe'), 1, '%')}  /  {n(fv.get('roce'), 1, '%')}"],
        ["Risk level", colored(f"{rk.get('level', 'N/A')} ({n(rk.get('ann_vol'), 1, '%')} vol)", risk_hex), "Beta vs Nifty 50", n(rk.get("beta"), 2)],
    ]))
    story.append(Spacer(1, 6))

    fl = R["flags"]
    s_items = bullets([esc(x) for x in fl["strengths"][:4]], GREEN_H) or [P("No standout strengths identified in the available data.", "small")]
    r_items = bullets([f"<b>{esc(r['title'])}:</b> {esc(r['evidence'])}" for r in fl["risks"][:4]], RED_H) or \
        [P("No major red flags detected in the available data.", "small")]
    sr = Table([[P(colored("WHAT WE LIKE", GREEN_H), "h2"), P(colored("WHAT WORRIES US", RED_H), "h2")],
                [s_items, r_items]], colWidths=[W / 2, W / 2])
    sr.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOX", (0, 0), (-1, -1), 0.5, BORDER),
                            ("LINEAFTER", (0, 0), (0, -1), 0.5, BORDER), ("LEFTPADDING", (0, 0), (-1, -1), 8),
                            ("RIGHTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 4),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    story += [sr, Spacer(1, 6)]
    if R["ch"].get("score") and not sc.get("insufficient_evidence"):
        im = img(R["ch"]["score"], W)
        if im:
            story.append(im)
    story.append(Spacer(1, 4))
    story.append(P(R["nar"]["summary"], "just"))


def _investment_view(R, story):
    fv = R["fv"]
    story += section("Investment View", "Analyst commentary, bull vs bear case and valuation cross-check")
    # Keep business/fundamental evidence and timing in the SAME readable panel.
    # Technical breakout evidence does not override missing company financials.
    pillars = (R.get("sc") or {}).get("pillars") or {}
    setup = (R.get("ch") or {}).get("tech_setup") or {}
    def _pillar(label):
        x = pillars.get(label)
        return f"{x}/100 (model score)" if isinstance(x, (float, int)) else "Not verified"
    evidence_warning = bool((R.get("sc") or {}).get("insufficient_evidence"))
    timing = setup.get("status") or "Advanced chart not verified (using basic technical view)"
    last_date = setup.get("date") or "last available closing candle"
    combined = ("RESEARCH ONLY - insufficient verified financial evidence"
                if evidence_warning else
                "EDUCATIONAL RESEARCH / independent source verification pending")
    story += [P("FUNDAMENTAL + TECHNICAL | ONE-PAGE DECISION SNAPSHOT", "h2"),
              table([[P("Dimension", "th"), P("Evidence", "th")],
                     [P("Business quality", "cellb"), P(_pillar("Quality"), "cell")],
                     [P("Growth / valuation", "cellb"),
                      P(esc(_pillar("Growth") + " / " + _pillar("Valuation")), "cell")],
                     [P("Technical timing", "cellb"),
                      P(esc(timing + " (EOD " + str(last_date) + ")"), "cell")],
                     [P("Combined research", "cellb"), P(esc(combined), "cellb")]],
                    [43 * mm, 135 * mm]),
              P("Model scores are descriptive screening metrics, not calibrated win "
                "probabilities or price targets. Technical timing cannot prove company quality.", "tiny"),
              Spacer(1, 7)]
    reasoning = R.get("reasoning") or {}
    story.append(P(colored("RESEARCH METHOD: TOP-DOWN + BOTTOM-UP", NAVY_H), "h2"))
    story.append(P("<b>Top-down:</b> " + esc(reasoning.get("market_regime", "NOT VERIFIED")), "small"))
    for line in reasoning.get("top_down_evidence", [])[:5]:
        story.append(P("• " + esc(line), "small"))
    story.append(P("<b>Bottom-up:</b> observed company evidence", "small"))
    for line in reasoning.get("bottom_up_evidence", [])[:6]:
        story.append(P("• " + esc(line), "small"))
    for line in reasoning.get("counter_thesis", [])[:5]:
        story.append(P(colored("Risk: ", RED_H) + esc(line), "small"))
    gaps = reasoning.get("data_gaps") or []
    if gaps:
        story.append(P("<b>Unverified or missing:</b> " + esc("; ".join(gaps[:7])), "tiny"))
    story.append(P(colored("SOURCE REVIEW REQUIRED — EDUCATIONAL RESEARCH: ", RED_H) +
                   esc(reasoning.get("publication_reason", "source verification incomplete")), "tiny"))
    story.append(Spacer(1, 6))
    if R["sc"].get("insufficient_evidence"):
        story.append(P("<b>Investment conclusion withheld:</b> current verified financial coverage "
                       "is insufficient for a company recommendation. The evidence and missing "
                       "inputs above are provided for educational due diligence only.", "just"))
        return
    if R["ai_note"]:
        story.append(P(colored("Analyst commentary", NAVY_H) + "  <font size=7 color='#5A6472'>(AI-assisted; every figure verified against the data in this report)</font>", "h2"))
        for para in [p.strip() for p in R["ai_note"].split("\n") if p.strip()]:
            story += [P(esc(para), "just"), Spacer(1, 3)]
    else:
        story.append(P(colored("Analyst commentary", NAVY_H), "h2"))
        story += [P(R["nar"]["outlook"], "just"), Spacer(1, 3)]
        for k in ("technical", "fundamental"):
            if R["nar"].get(k):
                story += [P(R["nar"][k], "just"), Spacer(1, 3)]

    fl = R["flags"]
    if len(fl["strengths"]) > 4 or len(fl["risks"]) > 4:
        sr = Table([[P(colored("BULL CASE", GREEN_H), "h2"), P(colored("BEAR CASE", RED_H), "h2")],
                    [bullets([esc(x) for x in fl["strengths"][:8]], GREEN_H) or [P("No standout strengths in the available data.", "small")],
                     bullets([f"<b>{esc(r['title'])}:</b> {esc(r['evidence'])}" for r in fl["risks"][:8]], RED_H) or [P("No red flags triggered.", "small")]]],
                   colWidths=[W / 2, W / 2])
        sr.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOX", (0, 0), (-1, -1), 0.5, BORDER),
                                ("LINEAFTER", (0, 0), (0, -1), 0.5, BORDER), ("LEFTPADDING", (0, 0), (-1, -1), 8),
                                ("RIGHTPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
        story += [Spacer(1, 4), sr]

    rows = []
    if fv.get("implied_peer_value"):
        rows.append([P("Peer-multiple cross-check"),
                     P(f"EPS {inr(fv['eps'])} × peer-median P/E {fv['peer_pe']}× = <b>{inr(fv['implied_peer_value'])}</b>"),
                     P(colored(f"{fv['implied_upside']:+.1f}% vs CMP", sgn_color(fv["implied_upside"])))])
    cons = R.get("consensus")
    if cons:
        rng = f"  (range {inr(cons['low'], 0)} – {inr(cons['high'], 0)})" if cons.get("low") and cons.get("high") else ""
        rows.append([P("Street consensus (Yahoo)"), P(f"Mean target <b>{inr(cons['mean'], 0)}</b>{rng}"),
                     P(colored(f"{cons['upside']:+.1f}% vs CMP", sgn_color(cons["upside"])))])
    if rows:
        story += [Spacer(1, 6), P("Valuation reference points", "h2"),
                  table([[P("Method", "th"), P("Derivation", "th"), P("Implied", "th")]] + rows, [40 * mm, 98 * mm, 40 * mm]),
                  P("Illustrative references only — a peer-multiple value assumes the stock deserves the sector median multiple; it is not a price target.", "tiny")]


def _technical(R, story):
    t = R["t"]
    story += section("Technical Analysis", "Multi-timeframe trend, momentum, volume and key price levels", min_space_mm=115)
    # The standalone Telegram chart does its own download and is not safe to
    # embed: both views MUST be calculated from the report's same OHLCV.
    if R["ch"].get("tech_price") and R["ch"].get("tech_momentum"):
        for key in ("tech_price", "tech_momentum"):
            im = img(R["ch"][key], W)
            if im:
                story.append(im)
                story.append(Spacer(1, 3))
        obs = R["ch"].get("tech_setup") or {}
        story.append(P("<b>Technical setup observation:</b> " + esc(obs.get("status", "WAIT")) +
                       ". Strict conditions: previous 20-session high/low break, EMA 20/50 alignment, "
                       "at least 2x prior 20-session volume, ADX 20+ and directional index agreement. "
                       "No confirmed setup means WAIT, not a BUY/SELL call.", "small"))
    elif R["ch"].get("tech"):
        im = img(R["ch"]["tech"], W)
        if im:
            story.append(im)
    story += [Spacer(1, 5), P(R["nar"]["technical"], "just"), Spacer(1, 6)]

    def trend_cell(lab):
        return colored(lab, _bias_color("BULLISH" if "UP" in lab else "BEARISH" if "DOWN" in lab else "NEUTRAL"))
    story.append(P("Trend & momentum dashboard", "h2"))
    story.append(kv([
        ["Daily trend", trend_cell(t["trend"]), "Weekly trend", trend_cell(t["weekly_trend"]) if t.get("weekly_trend") else "—"],
        ["RSI (14) daily / weekly", f"{t['rsi']}  /  {n(t.get('weekly_rsi'), 1)}", "MACD  (signal, hist)", f"{t['macd']}  ({t['macd_sig']}, {t['macd_hist']})"],
        ["ADX  (+DI / −DI)", f"{t['adx']}  ({t['plus_di']} / {t['minus_di']})", "ATR (14)", f"{inr(t['atr'])}  ({t['atr_pct']}%)"],
        ["EMA 20 / 50", f"{inr(t['ema20'])} / {inr(t['ema50'])}", "EMA 200", inr(t.get("ema200"))],
        ["Bollinger band", f"{inr(t['bb_lo'])} – {inr(t['bb_up'])}", "%B / bandwidth", f"{n(t.get('pct_b'), 0)}%  /  {n(t.get('bandwidth'), 1)}%"],
        ["52W position", f"{n(t.get('pos52'), 0)}% of range  ({t['dist_high']:+.1f}% from high)", "Volume vs 20D avg", f"{n(t.get('vol_ratio'), 2)}×"],
        ["Up/down volume (20D)", f"{n(t.get('updown_vol'), 2)}× (up/down sessions)", "Avg daily turnover", f"₹{n(t.get('traded_cr'), 1)} Cr"],
    ]))

    rets = t.get("returns") or {}
    if rets:
        story += [Spacer(1, 6), P("Performance vs Nifty 50", "h2")]
        hdr = [P("Period", "th"), P("Stock", "thr"), P("Nifty 50", "thr"), P("Relative (pts)", "thr")]
        rows = []
        for lab, d in rets.items():
            rows.append([P(lab, "cellb"), P(colored(f"{d['stock']:+.1f}%", sgn_color(d["stock"])), "cellr"),
                         P(f"{d['nifty']:+.1f}%" if d["nifty"] is not None else "—", "cellr"),
                         P(colored(f"{d['rel']:+.1f}", sgn_color(d["rel"])) if d["rel"] is not None else "—", "cellr")])
        story.append(table([hdr] + rows, [30 * mm, 49 * mm, 49 * mm, 50 * mm]))

    story += [Spacer(1, 6), P("Key price levels", "h2")]
    hdr = [P("Type", "th"), P("Level", "thr"), P("Distance", "thr"), P("Basis", "th")]
    rows = []
    for r in reversed(t["resistances"]):
        rows.append([P(colored("Resistance", RED_H), "cell"), P(inr(r["price"]), "cellrb"), P(f"{r['dist']:+.1f}%", "cellr"), P(esc(r["src"]), "cell")])
    rows.append([P("<b>Current price</b>", "cell"), P(inr(t["ltp"]), "cellrb"), P("—", "cellr"), P("Last close", "cell")])
    for s_ in t["supports"]:
        rows.append([P(colored("Support", GREEN_H), "cell"), P(inr(s_["price"]), "cellrb"), P(f"{s_['dist']:+.1f}%", "cellr"), P(esc(s_["src"]), "cell")])
    story.append(table([hdr] + rows, [30 * mm, 38 * mm, 30 * mm, 80 * mm]))
    pv = t["pivots"]
    story.append(P(f"Classic pivots (last session): S3 {inr(pv['S3'])} · S2 {inr(pv['S2'])} · S1 {inr(pv['S1'])} · "
                   f"<b>P {inr(pv['P'])}</b> · R1 {inr(pv['R1'])} · R2 {inr(pv['R2'])} · R3 {inr(pv['R3'])}", "tiny"))

    b = R.get("buzz")
    if b and b["kind"] in ("BREAKOUT", "WATCH"):
        if b["kind"] == "BREAKOUT":
            when = "today" if b.get("age") == 0 else f"{b.get('age')} session(s) ago"
            txt = (f"<b>Breakout radar:</b> a {b['label']} breakout {when} on {b['vol_ratio']:.1f}× volume "
                   f"(Stocks Buzz score {b['score']:.0f}/100).")
        else:
            txt = f"<b>Breakout radar:</b> trading {b['dist']:.1f}% below its {b['label']} (₹{b['level']:,.2f}) — on the watchlist."
        story += [Spacer(1, 5), callout(txt, GREEN_H, "#F1FAF5")]


def _risk(R, story):
    rk = R["rk"]
    if not rk.get("ann_vol"):
        return
    story += section("Risk & Relative Performance", "How much the stock moves, how deep it falls, and how it tracks the market", min_space_mm=115)
    if R["ch"].get("rel"):
        im = img(R["ch"]["rel"], W)
        if im:
            story.append(im)
    story.append(Spacer(1, 5))
    story.append(kv([
        ["Annualised volatility", f"{rk['ann_vol']}%", "Downside volatility", n(rk.get("downside_vol"), 1, "%")],
        ["Max drawdown (1Y)", f"{rk['max_dd']}%", "Current drawdown", f"{rk['cur_dd']}%"],
        ["1-day VaR (95%, historical)", f"{rk['var95']}%", "Worst / best day", f"{rk['worst_day']}% / {rk['best_day']}%"],
        ["Beta vs Nifty 50", n(rk.get("beta"), 2), "Correlation", n(rk.get("corr"), 2)],
    ]))
    story.append(P("VaR: on 95% of days the 1-day loss was smaller than the figure shown (historical, last year). Beta above 1 means the stock tends to move more than the index.", "tiny"))


def _fin_table(rows_def, periods, label_w=40 * mm):
    hdr = [P("", "th")] + [P(esc(y["label"]), "thr") for y in periods]
    data = [hdr]
    for lab, key, fmt in rows_def:
        if all(y.get(key) is None for y in periods):
            continue
        data.append([P(lab, "cellb")] + [P(fmt(y.get(key)) if y.get(key) is not None else "—", "cellr") for y in periods])
    return data, [label_w] + [(W - label_w) / len(periods)] * len(periods)


def _fundamentals(R, story):
    fv, stm = R["fv"], R["stm"]
    if not (any(fv.get(k) is not None for k in ("pe", "roe", "pb", "eps")) or fv["has_statements"]):
        return
    story += section("Fundamental Analysis", "Valuation, growth, profitability, balance sheet and cash flow")
    proof = R.get("filing_evidence") or {}
    if proof.get("status") == "partial_match":
        matched = proof["matched"]
        details = "; ".join(
            f"{r['field'].replace('_', ' ').title()} "
            + (f"₹{r['official']:,.2f} Cr" if r["unit"] == "₹ Cr" else f"₹{r['official']:.2f}")
            for r in matched
        )
        story += [P("<b>NSE Q2 source cross-check:</b> " + esc(details) +
                    ". Matched " + str(len(matched)) + "/3 fields to the " +
                    esc(proof["period_end"]) +
                    " consolidated, unaudited issuer filing (limited review). "
                    "This is field-level comparison, not a full financial audit.", "small"),
                  P('<link href="' + esc(proof["source_url"]) +
                    '" color="#0B2545">Open official NSE iXBRL filing</link>' +
                    " · Reviewed " + esc(proof["reviewed_date"]), "tiny")]
        correction = proof.get("eps_correction")
        if correction:
            story.append(P(
                f"<b>Quarter EPS correction:</b> secondary INR {correction['reported']:.2f} "
                f"replaced by official basic EPS INR {correction['official']:.2f}. "
                "The exact quarter, revenue and profit reconcile. Other quarters are "
                "not independently verified; source P/E is a separate observation.", "tiny"))
        official_de, vendor_de = proof.get("exchange_debt_equity"), fv.get("de")
        if official_de is not None and vendor_de is not None and abs(official_de-vendor_de) > 0.02:
            story.append(P(
                f"<b>Debt/equity period difference:</b> Sep 2026 filing {official_de:.2f}× "
                f"versus secondary provider {vendor_de:.2f}× (FY26 year-end filing: 0.10×). "
                "Current and annual periods must not be presented as identical.", "tiny"))
        half_cf, half_pat = proof.get("h1_operating_cash_flow_crore"), proof.get("h1_profit_crore")
        if half_cf is not None and half_pat and half_pat > 0:
            story.append(P(
                f"<b>Half-year cash flow (NSE filing):</b> FY27 H1 consolidated "
                f"operating cash flow ₹{half_cf:,.2f} Cr / net profit ₹{half_pat:,.2f} Cr = "
                f"{half_cf/half_pat:.2f}×. Seasonality matters; this is not the 3Y cash-conversion ratio.",
                "tiny"))
        kpi = proof.get("operating_kpis") or {}
        if kpi.get("period_end") == proof.get("period_end"):
            story.append(P(
                f"<b>Operating KPIs, Sep 2026:</b> {kpi['stores']} stores "
                f"({kpi['stores_added_h1']} added in H1); Q2 like-for-like sales growth "
                f"{kpi['like_for_like_q2_pct']:.1f}% vs Q1 "
                f"{kpi['like_for_like_q1_pct']:.1f}%; "
                f"retail area {kpi['retail_area_million_sqft']:.1f} mn sq ft. "
                "Company-reported operational measures, not audited forecasts. "
                '<link href="' + esc(kpi["source_url"]) +
                '" color="#0B2545">Issuer investor presentation</link>.',
                "tiny"))
    if R["nar"].get("fundamental"):
        story += [P(R["nar"]["fundamental"], "just"), Spacer(1, 6)]

    story.append(P("Valuation & returns", "h2"))
    prem = fv.get("pe_prem")
    story.append(kv([
        ["P/E (TTM)", n(fv.get("pe"), 1, "×"), "Forward P/E", n(fv.get("fwd_pe"), 1, "×")],
        ["Peer-median P/E", n(fv.get("peer_pe"), 1, "×"), "Premium / (discount)",
         colored(f"{prem:+.0f}%", sgn_color(prem, good_pos=False)) if prem is not None else "—"],
        ["P/B", n(fv.get("pb"), 2, "×"), "PEG (P/E ÷ 3Y profit CAGR)", n(fv.get("peg"), 2)],
        ["EPS (TTM)", inr(fv.get("eps")), "Earnings yield", n(fv.get("earn_yield"), 1, "%")],
        ["ROE", n(fv.get("roe"), 1, "%"), "ROCE", n(fv.get("roce"), 1, "%")],
        ["Dividend yield", n(fv.get("div_y"), 2, "%"), "Debt / Equity", n(fv.get("de"), 2, "×") if not fv["fin"] else "n.m. (financial)"],
    ]))
    if proof.get("eps_correction"):
        story.append(P(
            "TTM EPS: " + ("four consecutive quarters including the corrected latest EPS; "
                           "approximation, not independently verified weighted-average TTM EPS."
                           if fv.get("eps") is not None else
                           "withheld because a consistent four-quarter sum could not be established.")
            + " P/E and its derived ratios are separate provider-based observations. "
              "EPS-based peer valuation withheld.", "tiny"))
    elif fv.get("eps_basis") and fv["eps_basis"].startswith("four consecutive"):
        story.append(P("TTM EPS is derived from four consecutive secondary-source quarters; "
                       "its price/P-E reconciliation is a consistency check, not independent audit.", "tiny"))
    elif fv.get("eps_basis") and fv["eps_basis"].startswith("sum of four"):
        story.append(P(
            "TTM EPS is the sum of four reported consolidated basic quarterly EPS "
            "(Dec 2025–Sep 2026) from two issuer filings. "
            "It is an approximation, not weighted-average 12-month basic EPS. "
            "P/E and market price are separate provider observations.", "tiny"))

    if fv["has_statements"] or fv["has_quarters"]:
        story += [Spacer(1, 6), P("Growth & earnings quality", "h2"), kv([
            ["Sales CAGR 3Y / 5Y", f"{n(fv.get('rev_cagr3'), 1, '%')}  /  {n(fv.get('rev_cagr5'), 1, '%')}",
             "Profit CAGR 3Y / 5Y", f"{n(fv.get('pat_cagr3'), 1, '%')}  /  {n(fv.get('pat_cagr5'), 1, '%')}"],
            ["Latest qtr revenue YoY / QoQ", f"{n(fv.get('q_rev_yoy'), 1, '%')}  /  {n(fv.get('q_rev_qoq'), 1, '%')}",
             "Latest qtr profit YoY / QoQ", f"{n(fv.get('q_pat_yoy'), 1, '%')}  /  {n(fv.get('q_pat_qoq'), 1, '%')}"],
            ["Operating margin (latest)", n(fv.get("opm"), 1, "%"), "Change vs 3 years ago",
             f"{fv['opm_delta']:+.1f} pts" if fv.get("opm_delta") is not None else "—"],
            ["Cash conversion (3Y OCF ÷ PAT)", n(fv.get("ocf_pat"), 2, "×") if not fv["fin"] else "n.m. (financial)",
             "Profit-decline years (last 5)", n(fv.get("down_years"), 0)],
        ])]

    if R["ch"].get("fin"):
        im = img(R["ch"]["fin"], W)
        if im:
            story += [Spacer(1, 6), im]
    if R["ch"].get("quarters"):
        im = img(R["ch"]["quarters"], W)
        if im:
            story.append(KeepTogether([
                Spacer(1, 6), P("Quarterly trends (latest EPS reconciled; other periods unverified)"
                                if proof.get("eps_correction") else
                                "Quarterly trends (provider-reported; not independently reconciled)", "h2"),
                im, P("Latest quarter EPS uses the dated NSE filing; remaining provider observations "
                      "are not independently matched." if proof.get("eps_correction") else
                      "Quarterly values and periods are secondary-source observations, "
                      "not independently matched to exchange filings or forecasts.", "tiny")
            ]))

    years = (stm or {}).get("years") or []
    annual = R.get("annual_evidence") or {}
    if len(years) >= 3:
        # Correct only an audited FY26 EPS if revenue and net profit match.
        # This is a presentation copy, not mutation of cached source statements.
        years_display = [dict(row) for row in years]
        replaced_annual_eps = None
        if annual.get("status") == "core_match":
            for row in years_display:
                if row.get("label") == "Mar 2026":
                    replaced_annual_eps = row.get("eps")
                    row["eps"] = annual["eps"]
        ann_head = [Spacer(1, 6), P(f"Annual financials ({stm['unit']}; source: {esc(stm['source'])}; FY26 EPS NSE-audited where reconciled)", "h2")]
        data, widths = _fin_table([("Revenue", "revenue", cr), ("Operating profit", "op_profit", cr),
                                   ("OPM %", "opm", lambda v: n(v, 1)), ("Net profit", "net_profit", cr),
                                   ("EPS (₹)", "eps", lambda v: n(v, 2)), ("Operating cash flow", "ocf", cr),
                                   ("Borrowings", "borrowings", cr), ("Net worth", "networth", cr),
                                   ("ROCE %", "roce", lambda v: n(v, 1))], years_display[-6:])
        story.append(KeepTogether(ann_head + [table(data, widths)]))
        if annual.get("status") == "core_match":
            secondary = n(replaced_annual_eps, 2)
            story.append(P(
                f"FY26 consolidated audited revenue ₹{annual['revenue']:,.2f} Cr and "
                f"PAT ₹{annual['net_profit']:,.2f} Cr agree after rounding. "
                f"Audited FY26 basic EPS ₹{annual['eps']:.2f} replaces "
                f"secondary figure ₹{secondary}. "
                '<link href="' + esc(annual["source_url"]) +
                '" color="#0B2545">Official 2 May 2026 audited results</link>.',
                "tiny"))

    qs = (stm or {}).get("quarters") or []
    if len(qs) >= 4:
        last6 = qs[-6:]
        data, widths = _fin_table([("Revenue", "revenue", cr), ("Operating profit", "op_profit", cr),
                                   ("OPM %", "opm", lambda v: n(v, 1)), ("Net profit", "net_profit", cr),
                                   ("EPS (₹)", "eps", lambda v: n(v, 2))], last6)
        for lab, key in (("Revenue YoY", "revenue"), ("Net profit YoY", "net_profit")):
            cells, ok = [], False
            for i, q in enumerate(last6):
                j = len(qs) - len(last6) + i - 4
                if j >= 0 and qs[j].get(key) and qs[j][key] > 0 and q.get(key) is not None:
                    v = (q[key] / qs[j][key] - 1) * 100
                    cells.append(P(colored(f"{v:+.0f}%", sgn_color(v)), "cellr"))
                    ok = True
                else:
                    cells.append(P("—", "cellr"))
            if ok:
                data.append([P(lab, "cellb")] + cells)
        story.append(KeepTogether([Spacer(1, 6), P("Quarterly trend", "h2"), table(data, widths)]))


def _ownership_peers(R, story):
    sh, peers, fv = R["sh"], R["peers"], R["fv"]
    if len(sh) >= 3:
        story += section("Ownership Pattern", "Who owns the stock and which way the institutional money is moving", min_space_mm=110)
        if R["ch"].get("sh"):
            im = img(R["ch"]["sh"], W)
            if im:
                story.append(im)
        if R["nar"].get("ownership"):
            story += [Spacer(1, 4), P(R["nar"]["ownership"], "just")]
        a, b = (sh[-5] if len(sh) >= 5 else sh[0]), sh[-1]
        hdr = [P("Holder", "th"), P(esc(a["label"]), "thr"), P(esc(b["label"]), "thr"), P("Change (pts)", "thr")]
        rows = []
        for key, lab in (("promoters", "Promoters"), ("fii", "FIIs"), ("dii", "DIIs"), ("public", "Public")):
            if a.get(key) is None or b.get(key) is None:
                continue
            d = b[key] - a[key]
            good = d >= 0 if key != "public" else d <= 0
            rows.append([P(lab, "cellb"), P(f"{a[key]:.1f}%", "cellr"), P(f"{b[key]:.1f}%", "cellr"),
                         P(colored(f"{d:+.1f}", GREEN_H if good else RED_H), "cellr")])
        story += [Spacer(1, 4), table([hdr] + rows, [50 * mm, 40 * mm, 40 * mm, 48 * mm])]

    if not peers:
        story.append(P("Peer comparison withheld: no comparable peers with usable sourced "
                       "financial data were supplied; no peer valuation conclusion is made.", "tiny"))
    if peers:
        industry = next((p.get("industry") for p in peers if p.get("industry")), None)
        source_asof = next((p.get("industry_asof") for p in peers if p.get("industry_asof")), None)
        story += section(
            f"Peer Comparison — NSE {esc(industry)}" if industry else
            (f"Peer Comparison — {R['sector']}" if R["sector"] else "Peer Comparison"),
            (f"Basic-industry identities checked {source_asof}; provider financials may be missing."
             if industry else "Same broad-sector companies ranked by market capitalisation")
        )
        hdr = [P("Company", "th"), P("Mkt cap", "thr"), P("P/E", "thr"), P("ROE %", "thr"), P("1Y return", "thr")]
        r1 = (R["t"].get("returns") or {}).get("1Y") or {}
        me = [P(f"<b>{esc(R['name'])}</b> (this stock)", "cell"), P(mcap_txt(fv.get("mcap")), "cellrb"),
              P(n(fv.get("pe"), 1), "cellrb"), P(n(fv.get("roe"), 1), "cellrb"),
              P(f"{r1['stock']:+.1f}%" if r1.get("stock") is not None else "—", "cellrb")]
        rows = [me]
        if industry:
            story.append(P(
                "Peer identities follow NSE basic-industry classification, not market-cap "
                "or business-model equivalence. Missing provider prices or ratios remain blank.",
                "tiny"))
        for p in peers:
            rows.append([P(esc(p["name"]), "cell"), P(mcap_txt(p["mcap"]), "cellr"), P(n(p.get("pe"), 1), "cellr"),
                         P(n(p.get("roe"), 1), "cellr"), P(f"{p['ret_1y']:+.1f}%" if p.get("ret_1y") is not None else "—", "cellr")])
        med_ret = eng._median([p.get("ret_1y") for p in peers])
        rows.append([P("<b>Peer median</b>", "cell"), P("—", "cellr"), P(n(fv.get("peer_pe"), 1), "cellrb"),
                     P(n(fv.get("peer_roe"), 1), "cellrb"), P(f"{med_ret:+.1f}%" if med_ret is not None else "—", "cellrb")])
        extra = [("BACKGROUND", (0, 1), (-1, 1), colors.HexColor("#E4ECF7")),
                 ("BACKGROUND", (0, len(rows)), (-1, len(rows)), colors.HexColor("#EEF1F6"))]
        story.append(table([hdr] + rows, [58 * mm, 30 * mm, 24 * mm, 26 * mm, 40 * mm], extra=extra))
        notes = []
        if fv.get("pe_prem") is not None:
            notes.append(f"trades at a {abs(fv['pe_prem']):.0f}% {'premium' if fv['pe_prem'] >= 0 else 'discount'} to the peer-median P/E")
        if fv.get("roe") is not None and fv.get("peer_roe") is not None:
            notes.append(f"its ROE is {'above' if fv['roe'] >= fv['peer_roe'] else 'below'} the peer median ({fv['roe']:.1f}% vs {fv['peer_roe']:.1f}%)")
        if notes:
            story += [Spacer(1, 4), P(f"{esc(R['name'])} " + " and ".join(notes) + ".", "just")]


def conditional_watch_levels(t, plan):
    """Mechanical WAIT-only levels. Never market orders, forecasts or a buy signal.

    Use the more demanding of the bullish pivot and 50EMA-reclaim threshold.
    The stop uses 2 ATR below that *future* trigger, not below stale CMP.
    """
    try:
        atr = float(t["atr"])
        trigger = max(float(plan.get("bull_trigger") or 0),
                      float(plan.get("reclaim") or 0))
        if not all(math.isfinite(x) and x > 0 for x in (atr, trigger)):
            return None
        risk = round(2 * atr, 2)
        entry = round(trigger, 2)
        stop = round(entry - risk, 2)
        if risk <= 0 or stop <= 0 or stop >= entry or risk / entry > 0.15:
            return None
        return {
            "entry": entry, "sl": stop,
            "t1": round(entry + 2 * risk, 2),
            "t2": round(entry + 3 * risk, 2),
            "risk_pct": round(risk / entry * 100, 1),
            "rr1": 2, "rr2": 3,
        }
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _report_plan_mode(plan):
    """Model trend is not a verified timing or independent filing approval."""
    mode = plan.get("mode")
    return "CONDITIONAL" if mode == "ACTIVE" else mode


def _plan(R, story):
    t, plan = R["t"], dict(R["plan"])
    plan["mode"] = _report_plan_mode(plan)
    if R["sc"].get("insufficient_evidence") or plan.get("mode") == "NO_TRADE":
        story += section("Research Eligibility", "Insufficient evidence — trading levels suppressed")
        story.append(P("<b>No trade recommendation.</b> At least two fundamental pillars and "
                       "70% weighted research coverage are required. Financial data must be independently "
                       "verified before publishing an actionable idea.", "just"))
        return
    story += section("Scenarios & Trade Plan", "Rule-based levels derived from ATR, support/resistance and realised volatility")
    label, hexcol, bg, msg = {
        "CONDITIONAL": ("Conditional model scenario — WAIT", AMBER_H, "#FFF9E8", "Illustrative only, not a BUY call. Require confirmed timing and independent financial verification."),
        "DEFENSIVE": ("Defensive — no fresh long setup", RED_H, "#FDF1F1", "Price structure and/or the composite score do not support new long positions. Wait for the reclaim level below."),
    }[plan["mode"]]
    story += [callout(f"<b>{label}.</b> {msg}", hexcol, bg), Spacer(1, 6)]

    if plan["mode"] != "DEFENSIVE":
        def rr(p):
            return f"{(p - t['ltp']) / (t['ltp'] - plan['sl']):.1f}R" if t["ltp"] > plan["sl"] else "—"

        def pct(p):
            return f"{(p / t['ltp'] - 1) * 100:+.1f}%"
        hdr = [P("Level", "th"), P("Price", "thr"), P("vs CMP", "thr"), P("Reward : risk", "thr")]
        rows = [
            [P("Illustrative entry zone", "cellb"), P(f"{inr(plan['entry_lo'])} – {inr(plan['entry_hi'])}", "cellrb"), P("—", "cellr"), P("—", "cellr")],
            [P(colored("Stop-loss", RED_H), "cellb"), P(inr(plan["sl"]), "cellrb"), P(pct(plan["sl"]), "cellr"), P("1R risk", "cellr")],
            [P(colored("Target 1", GREEN_H), "cellb"), P(inr(plan["t1"]), "cellrb"), P(pct(plan["t1"]), "cellr"), P(rr(plan["t1"]), "cellr")],
            [P(colored("Target 2", GREEN_H), "cellb"), P(inr(plan["t2"]), "cellrb"), P(pct(plan["t2"]), "cellr"), P(rr(plan["t2"]), "cellr")],
            [P(colored("Target 3", GREEN_H), "cellb"), P(inr(plan["t3"]), "cellrb"), P(pct(plan["t3"]), "cellr"), P(rr(plan["t3"]), "cellr")],
        ]
        story.append(table([hdr] + rows, [48 * mm, 52 * mm, 36 * mm, 42 * mm]))
        story.append(P(f"Stop sits below the nearest support (or 2×ATR where none is close). Targets are 1.5R / 2.5R / 4R. "
                       f"Daily ATR is {inr(t['atr'])} ({t['atr_pct']}% of price). Recalculate all levels after a fresh confirmed setup.", "tiny"))
        sz = plan["sizing"]
        if sz["qty"] > 0:
            story += [Spacer(1, 5), P("Position-sizing example", "h2"),
                      P(f"Capital {inr(sz['capital'], 0)}, risking {sz['risk_pct']}% = {inr(sz['risk_amt'], 0)}. "
                        f"Quantity = risk amount ÷ (entry − stop) = <b>{sz['qty']:,} shares</b> "
                        f"(≈ {inr(sz['value'], 0)}, {sz['pct_capital']}% of capital). Scale to your own capital and risk tolerance.", "just")]
    else:
        recl = plan.get("reclaim")
        story.append(P(f"<b>Re-entry condition:</b> a daily close above {inr(recl) if recl else 'the 50-day EMA'} "
                       f"with RSI back above 50 and above-average volume. <b>Further downside risk</b> opens below {inr(plan['bear_trigger'])}.", "just"))
        levels = conditional_watch_levels(t, plan)
        if levels:
            story.append(Spacer(1, 5))
            story.append(P("WAIT-ONLY mathematical scenario — NOT an active BUY trade", "h2"))
            story.append(table([
                [P("Conditional level", "th"), P("Price", "thr"),
                 P("Risk/reward", "thr"), P("Meaning", "th")],
                [P("Future entry trigger", "cellb"), P(inr(levels["entry"]), "cellrb"),
                 P("—", "cellr"), P("Requires close above trigger, RSI > 50 and confirming volume")],
                [P("Hypothetical stop-loss", "cellb"), P(inr(levels["sl"]), "cellrb"),
                 P(f"{levels['risk_pct']:.1f}% risk", "cellr"), P("2 ATR below future entry; gap risk remains")],
                [P("Target 1 (formula)", "cellb"), P(inr(levels["t1"]), "cellrb"),
                 P("1:2", "cellr"), P("2 times entry-to-stop distance")],
                [P("Target 2 (formula)", "cellb"), P(inr(levels["t2"]), "cellrb"),
                 P("1:3", "cellr"), P("3 times entry-to-stop distance")],
            ], [46*mm, 35*mm, 28*mm, 69*mm]))
            story.append(P("These hypothetical levels are calculated from ATR, not price forecasts. "
                           "Do not place a trade while the setup remains WAIT; a new close and fresh ATR "
                           "must be checked before recalculating entry, stop and targets.", "tiny"))

    story += [Spacer(1, 7), P("Decision triggers", "h2")]
    res, sup = t["resistances"], t["supports"]
    bull_obj = inr(res[1]["price"]) if len(res) > 1 else inr(plan["t2"])
    bear_obj = inr(sup[1]["price"]) if len(sup) > 1 else inr(t["ema200"] or t["w52l"])
    rows = [
        [P(colored("Bull", GREEN_H), "cellb"), P(f"Daily close above {inr(plan['bull_trigger'])} on ≥1.5× average volume"), P(f"Next resistance {bull_obj}")],
        [P(colored("Base", AMBER_H), "cellb"), P(f"Consolidation between {inr(plan['bear_trigger'])} and {inr(plan['bull_trigger'])}"), P("Range-bound; wait for resolution")],
        [P(colored("Bear", RED_H), "cellb"), P(f"Daily close below {inr(plan['bear_trigger'])}"), P(f"Next support {bear_obj}")],
    ]
    story.append(table([[P("Scenario", "th"), P("Condition", "th"), P("Objective", "th")]] + rows, [24 * mm, 94 * mm, 60 * mm]))
    r1 = plan.get("range_1m")
    if r1:
        story += [Spacer(1, 6), P("One-month statistical range (from realised volatility)", "h2"),
                  P(f"±1σ ({r1['sigma_pct']}%): <b>{inr(r1['s1_lo'])} – {inr(r1['s1_hi'])}</b>  ·  "
                    f"±2σ: <b>{inr(r1['s2_lo'])} – {inr(r1['s2_hi'])}</b>. "
                    "These arithmetic volatility bands are not forecasts or validated "
                    "probability/coverage intervals; returns can be non-normal.", "just")]


def _risks_catalysts(R, story):
    story += section("Risk Matrix & Catalysts", "Every flag below is triggered by a specific number in this report")
    risks = R["flags"]["risks"]
    if risks:
        rows = [[P(colored(r["sev"].upper(), RED_H if r["sev"] == "High" else AMBER_H), "cellb"),
                 P(f"<b>{esc(r['title'])}</b>"), P(esc(r["evidence"]))] for r in risks]
        story.append(table([[P("Severity", "th"), P("Risk", "th"), P("Evidence", "th")]] + rows, [22 * mm, 46 * mm, 110 * mm]))
    else:
        story.append(callout("No major red flags were triggered by the available price, risk and fundamental data.", GREEN_H, "#F1FAF5"))
    # Do not render undated search pages as news. Verified article provenance
    # must precede a future structured headline feature.


def _appendix(R, story):
    story += section("Appendix — Methodology, Data & Disclaimer")
    story.append(P("Scoring framework", "h2"))
    # Two-column three-row methodology keeps every model pillar readable
    # without wasting six full-width rows and orphaning the legal disclaimer.
    desc = {
        "Trend": "EMA 20/50/200, price structure and ADX",
        "Momentum": "RSI, MACD and relative strength",
        "Quality": "ROE/ROCE, cash conversion and leverage",
        "Valuation": "P/E, P/B and peer-relative value",
        "Growth": "3Y sales/profit and recent quarter",
        "Risk": "Volatility, beta and drawdown",
    }
    pillars = list(eng.WEIGHTS.items())
    method_rows = []
    for i in range(0, len(pillars), 2):
        pair = []
        for key, weight in pillars[i:i+2]:
            pair.append(P(f"<b>{esc(key)}: {int(weight*100)}%</b> — "
                          f"{esc(desc.get(key, key))}", "small"))
        if len(pair) == 1:
            pair.append(P("", "small"))
        method_rows.append(pair)
    story.append(table(method_rows, [89 * mm, 89 * mm], header=False))
    story.append(P("Missing pillars are omitted and remaining weights re-normalised; "
                   "coverage does not mean issuer facts independently verified. "
                   "Stance bands: 75+ strongly constructive, 62–74 constructive, "
                   "48–61 neutral/wait, 35–47 cautious, under 35 negative. "
                   "Trend below 35 vetoes a constructive stance. "
                   "This rule model is not a forecast or backtested win rate.", "tiny"))

    disclosures = [Spacer(1, 8), P("Data sources & completeness", "h2")]
    stm = R["stm"]
    n_core = sum(1 for k in ("pe", "roe", "eps", "pb", "de", "mcap") if R["fv"].get(k) is not None)
    # Compact publisher's appendix: preserve source/basis and the entire
    # financial-accuracy disclaimer without spilling a few lines onto a nearly
    # empty final page. Stacked source bullets previously produced an orphan.
    items = [
        (f"Prices &amp; volume: public Yahoo / NSE / Stooq daily candles "
         f"({R['t']['bars']} sessions); price as of {esc(R.get('price_session') or 'unverified')}; "
         f"Nifty 50 benchmark."),
        (f"Statements: {esc((stm.get('sources') or {}).get('years') or stm['source'])} annual "
         f"({len(stm.get('years') or [])} periods); "
         f"{esc((stm.get('sources') or {}).get('quarters') or stm['source'])} quarterly "
         f"({len(stm.get('quarters') or [])} periods)."
         + (" Latest quarter EPS: official NSE filing." if (R.get("filing_evidence") or {}).get("eps_correction") else "")
         if stm else "Financial statements: unavailable."),
        (f"Ratios: {n_core}/6 core fields available "
         "(availability is not independent accuracy verification). "
         f"Shareholding: {len(R['sh']) if R['sh'] else 0} quarters; "
         f"peers: {len(R['peers']) if R['peers'] else 0}."),
        ("Commentary: " +
         ("AI-assisted; financial facts require independent confirmation."
          if R["ai_note"] else "rule-generated, no AI text.")),
        ("News headlines: withheld unless individually sourced, dated and linked."),
        ("Financial figures and ratios were not independently reconciled "
         "to stock-exchange filings; verify consolidated/standalone scope, "
         "fiscal period and restatements before any client use."),
    ]
    disclosures += bullets(items)
    disclosures += [Spacer(1, 3), P("Glossary", "h2"),
              P("<b>ATR</b> average true range; <b>ADX</b> trend strength; "
                "<b>RSI</b> momentum; <b>EMA</b> exponential moving average; "
                "<b>OPM</b> operating profit margin; <b>ROCE/ROE</b> returns "
                "on capital/equity; <b>PEG</b> price/earnings to growth; "
                "<b>R-multiple</b> reward/risk; <b>VaR</b> value at risk.",
                "tiny")]
    disclosures += [Spacer(1, 5), HRFlowable(width="100%", thickness=0.5, color=BORDER, spaceAfter=3),
              P("<b>Disclaimer.</b> This report is generated automatically from public market data and, where indicated, AI-assisted text. "
                "It is for educational and informational purposes only and does not constitute investment advice, a recommendation, or an offer to buy or sell any security. "
                "The author is not a SEBI-registered Research Analyst or Investment Adviser. Data may be delayed, incomplete or inaccurate. "
                "Past performance and technical signals do not guarantee future results. Equity investments are subject to market risk, including loss of capital. "
                "Consult a SEBI-registered adviser before making investment decisions.", "disc")]
    # If the remaining frame is too short, move the sources and their
    # qualifications together instead of leaving only legal text on a new page.
    story.append(KeepTogether(disclosures))


def build_pdf(R: dict, output_path: str, *, compact=False) -> str:
    story: list = []
    _cover(R, story)
    story.append(PageBreak())
    _investment_view(R, story)
    _technical(R, story)
    _risk(R, story)
    _fundamentals(R, story)
    _ownership_peers(R, story)
    _plan(R, story)
    _risks_catalysts(R, story)
    _appendix(R, story)

    # A narrow reflow is used only after the strict gate detects an orphan
    # final page.  Keep the actual content and the independent PDF gate intact.
    # Footer rule is 13 mm above the bottom; maintain a 15 mm bottom margin.
    top_mm, bottom_mm, side_mm = (13, 15, 14) if compact else (19, 18, 16)
    doc = SimpleDocTemplate(output_path, pagesize=A4,
                            topMargin=top_mm * mm, bottomMargin=bottom_mm * mm,
                            leftMargin=side_mm * mm, rightMargin=side_mm * mm,
                            title=f"{strip_emoji(R['name'])} — Equity Research Report", author="MSK Bot Automated Research")
    meta = {"brand": "MSK Bot", "sym": R["sym"], "name": strip_emoji(R["name"]), "generated": R["generated"]}
    doc.build(story, canvasmaker=make_canvas(meta))
    return output_path


# ══════════════════════════════════════════════════════════════════════════
# Public entrypoint (signature unchanged)
# ══════════════════════════════════════════════════════════════════════════
def generate_stock_report_pdf(symbol: str, *, evidence_out=None, archive_cloud=True, official_reference=None, central_evidence=None, button_request=False) -> Tuple[bool, str, Optional[str]]:
    sym = str(symbol).upper().replace(".NS", "").replace(".BO", "").strip()
    if not re.fullmatch(r"[A-Z0-9&._-]{1,30}", sym):
        return False, "Invalid research symbol.", None
    if not _REPORT_GENERATION_LOCK.acquire(blocking=False):
        logger.info("MSK_RESEARCH_PDF_BUSY symbol=%s", sym)
        return False, "Research report busy; please retry later.", None
    out = None
    success = False
    stage = "collect_inputs"
    reason = "INPUTS_UNVERIFIED"
    try:
        if button_request:
            if official_reference is not None or central_evidence is not None:
                raise ValueError("Competing button evidence")
            from research_pdf_button_v4 import button_evidence
            with button_evidence(sym) as central:
                inputs = collect_inputs(sym, central_evidence=central)
        elif central_evidence is not None:
            inputs=collect_inputs(sym,official_reference=official_reference,central_evidence=central_evidence)
        else:
            inputs=collect_inputs(sym,official_reference=official_reference) if official_reference is not None else collect_inputs(sym)
        stage = "assemble"
        reason = "ASSEMBLY_FAILED"
        R = assemble(inputs)
        if (R.get("filing_evidence") or {}).get("status") == "mismatch":
            reason = "QUARTER_FILING_MISMATCH"
            raise ValueError(
                "Research report withheld: secondary quarter does not reconcile "
                "to the dated NSE issuer filing")
        if (R.get("annual_evidence") or {}).get("status") == "mismatch":
            reason = "ANNUAL_FILING_MISMATCH"
            raise ValueError(
                "Research report withheld: FY26 secondary statement does not "
                "reconcile to audited issuer filing")
        # CI-only provenance of the exact inputs used to draw the report.
        # Normal Telegram callers continue receiving the unchanged 3-tuple.
        if evidence_out is not None:
            if not isinstance(evidence_out, dict):
                raise ValueError("PDF evidence receiver must be a dict")
            evidence_out.clear()
            evidence_out.update(
                symbol=R["sym"], price_session=R["price_session"],
                historical_close=R["t"]["ltp"],
                price_bar={field: float(inputs["df"][field].iloc[-1])
                           for field in ("Open", "High", "Low", "Close", "Volume")},
                filing_evidence=R.get("filing_evidence") or {},
                latest_quarter_eps=((R.get("stm") or {}).get("quarters") or [{}])[-1].get("eps"))
        stage = "render"
        reason = "PDF_RENDER_FAILED"
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        fd, out = tempfile.mkstemp(prefix=f"{sym}_Report_", suffix=".pdf",
                                   dir=OUTPUT_DIR)
        os.close(fd)
        build_pdf(R, out)
        stage = "release_gate"
        reason = "PDF_RELEASE_REJECTED"
        # A successful ReportLab write is NOT enough for Telegram delivery:
        # assert readable pages, instrument identity and financial caveats.
        from pdf_release_gate import validate_research_pdf, ResearchPDFRefused
        try:
            try:
                inspected = validate_research_pdf(out, expected_symbol=sym)
            except ResearchPDFRefused as first:
                if str(first) != "Nearly blank trailing research PDF page":
                    raise
                # One bounded reflow fixes a valid-but-orphaned appendix.
                # Never weaken page count, issuer identity or disclaimer gates.
                logger.info("[Report] SBIN/issuer PDF orphan page detected for %s; "
                            "retrying with compact margins once", sym)
                build_pdf(R, out, compact=True)
                inspected = validate_research_pdf(out, expected_symbol=sym)
            logger.info("[Report] PDF release approved sym=%s pages=%d bytes=%d",
                        sym, inspected["pages"], inspected["bytes"])
        except ResearchPDFRefused as exc:
            logger.warning("[Report] PDF release withheld sym=%s reason=%s", sym, exc)
            try:
                os.unlink(out)
            except OSError:
                pass
            # The gate returns only fixed, non-sensitive rejection reasons.
            raise ValueError(f"Research report withheld: {exc}") from exc
        except Exception as exc:
            logger.error("[Report] PDF release checker crashed for %s (%s)",
                         sym, type(exc).__name__)
            try:
                os.unlink(out)
            except OSError:
                pass
            raise ValueError("Research report withheld: PDF validation unavailable") from exc
        name = R["name"]
        # Cache the unchanged validated file using its actual dated price session.
        # Cache failure cannot block an otherwise valid PDF.
        try:
            from research_pdf_snapshot import remember_local_report
            if R.get("price_session"):
                remember_local_report(sym, out, R["price_session"], inspected)
        except Exception as exc:
            logger.warning("MSK_RESEARCH_PDF_LOCAL_CACHE_FAILED type=%s",
                           type(exc).__name__)
        # Batch callers retain synchronous archive behavior. Interactive
        # Telegram requests defer it until after the document API attempt.
        if archive_cloud:
            try:
                from research_pdf_drive import store_cloud_report
                if R.get("price_session"):
                    store_cloud_report(sym, out, R["price_session"])
            except Exception as exc:
                logger.warning("MSK_RESEARCH_PDF_DRIVE_FAILED type=%s", type(exc).__name__)
        success = True
        return True, out, name
    except ValueError as e:
        # Only fixed stage/reason codes enter production logs; raw provider
        # errors may contain credentials, URLs or private filesystem paths.
        if stage == "collect_inputs" and str(e).startswith((
                "Research report withheld: historical price session stale",
                "Research report withheld: latest completed NSE EOD",
                "Not enough price history for ")):
            reason = "COMPLETED_EOD_UNVERIFIED"
        logger.warning("MSK_RESEARCH_PDF_FAILURE symbol=%s stage=%s reason=%s type=%s",
                       sym, stage, reason, type(e).__name__)
        return False, str(e), None
    except Exception as e:
        logger.error("MSK_RESEARCH_PDF_FAILURE symbol=%s stage=%s reason=%s type=%s",
                     sym, stage, reason, type(e).__name__)
        return False, f"Report generation failed: {e}", None
    finally:
        try:
            if out is not None and not success:
                try:
                    os.unlink(out)
                except FileNotFoundError:
                    pass
                except OSError:
                    logger.warning("MSK_RESEARCH_PDF_CLEANUP_FAILED symbol=%s", sym)
        finally:
            _REPORT_GENERATION_LOCK.release()
