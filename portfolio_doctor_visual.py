"""Four-page, evidence-bounded private Portfolio Doctor PDF. RAM only."""
import io
import math
from datetime import datetime, timedelta, timezone

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas
from portfolio_doctor_diagnostics import (diagnose_portfolio, industry_exposure,
                                          weighted_secondary_portfolio_ratios)

IST = timezone(timedelta(hours=5, minutes=30))
NAVY = HexColor('#0B2545')
BLUE = HexColor('#1769A9')
INK = HexColor('#1A1F27')
MUTED = HexColor('#5A6472')
PANEL = HexColor('#F2F4F7')
BORDER = HexColor('#D6DBE3')
GREEN = HexColor('#1B8A5A')
RED = HexColor('#C62828')
WHITE = HexColor('#FFFFFF')



def _trend_label(close, ema20, ema50=None, ema200=None):
    """Describe independently verified price/EMA relationships; no trade signal."""
    try:
        close, ema20 = float(close), float(ema20)
        if not all(math.isfinite(v) and v > 0 for v in (close, ema20)):
            return "Trend levels unavailable"
        def position(short, level):
            if level is None:
                return None
            value = float(level)
            if not math.isfinite(value) or value <= 0:
                return None
            return ("above " if close > value else "below " if close < value else "at ") + short
        e50 = float(ema50) if ema50 is not None else None
        if e50 is not None and math.isfinite(e50) and e50 > 0:
            if close > ema20 and close > e50:
                parts = ["Above EMA20/50"]
            elif close < ema20 and close < e50:
                parts = ["Below EMA20/50"]
            else:
                parts = [position("EMA20", ema20).capitalize(),
                         position("EMA50", e50)]
            parts.append("EMA20" + (">" if ema20 > e50 else "<" if ema20 < e50 else "=") + "EMA50")
        else:
            parts = [position("EMA20", ema20).capitalize()]
        e200 = position("EMA200", ema200)
        if e200 is not None:
            parts.append("Close " + e200)
        return " | ".join(parts)
    except (TypeError, ValueError, OverflowError):
        return "Trend levels unavailable"


def _financial_metric_label(metric):
    """A null or 'not supplied' period is not a financial reporting date."""
    base = '{}: {:,.2f} {}'.format(metric["label"], metric["value"], metric["unit"])
    period = metric.get("period")
    if period is None or str(period).strip().lower() in (
            "", "not supplied", "unknown", "none", "null", "n/a"):
        return base
    return base + " ({})".format(str(period).strip()[:22])


def _flag_reason(row, details):
    """Compact, factual explanation adjacent to each technical flag badge."""
    weight = float(details.get("weight", row["weight"]))
    close, ema20 = float(row["close"]), float(row["ema20"])
    ema50 = row.get("ema50")
    if weight > 40:
        return "HIGH FLAG: {:.1f}% concentration".format(weight)
    if weight > 25 and ema50 is not None and close < float(ema50):
        return "HIGH FLAG: {:.1f}% concentration; below EMA50".format(weight)
    if row.get("rsi14") is not None and float(row["rsi14"]) > 70:
        return "WATCH FLAG: RSI14 > 70"
    if weight > 25:
        return "WATCH FLAG: {:.1f}% concentration".format(weight)
    if ema50 is not None and close < float(ema50):
        return "WATCH FLAG: Close < EMA50"
    if close < ema20:
        return "WATCH FLAG: Close < EMA20"
    if float(row["pnl"]) < 0:
        return "WATCH FLAG: Unrealised loss"
    return "No threshold flag"


def render_pdf(holdings, peers=None, risk=None, companies=None, max_bytes=5 * 1024 * 1024):
    """Use already validated records; never fetch market data or persist files."""
    peers = peers or {}
    risk = risk if isinstance(risk, dict) else None
    has_risk = bool(risk and risk.get("status") == "VERIFIED" and
                    len(risk.get("chart_portfolio") or []) >= 65)
    # Only currently submitted verified symbols may produce company pages.
    held = {row["symbol"] for row in holdings}
    unique_companies = []
    seen_company_symbols = set()
    for row in companies or []:
        if (not isinstance(row, dict) or row.get("symbol") not in held
                or row.get("symbol") in seen_company_symbols):
            continue
        seen_company_symbols.add(row["symbol"])
        unique_companies.append(row)
    # At most one company dossier may contribute a page for each submitted
    # holding; duplicate research records must not expand the PDF envelope.
    companies = unique_companies[:10]
    holding_pages = (len(holdings) + 4) // 5
    total_pages = (5 if has_risk else 4) + holding_pages - 1 + len(companies)
    from portfolio_doctor_allocation import UNKNOWN, allocation_review
    preferences = peers.get("doctor_preferences")
    review = allocation_review(holdings, peers, preferences)
    appendix = bool(peers.get("roster_observed") or preferences)
    model_keys = sorted(review["stocks"].keys() | review["proposed"].keys()) if review["cash"] is not None else []
    total_pages += int(appendix) + (len(model_keys) + 14) // 15
    out = io.BytesIO()
    pdf = canvas.Canvas(out, pagesize=A4, pageCompression=1)
    w, h = A4
    left, right = 42, w - 42
    y, page_no = 0, 0

    def text_fit(text, x, baseline, width, size=10, bold=False, color=INK):
        font = 'Helvetica-Bold' if bold else 'Helvetica'
        s = str(text).replace('\n', ' ').replace('\r', ' ')
        current = float(size)
        while current >= 6.5 and stringWidth(s, font, current) > width:
            current -= 0.5
        pdf.setFillColor(color)
        pdf.setFont(font, current)
        if stringWidth(s, font, current) <= width:
            pdf.drawString(x, baseline, s)
        else:
            # Cards abbreviate only the decorative number; full totals below.
            ellipsis = '...'
            while s and stringWidth(s + ellipsis, font, current) > width:
                s = s[:-1]
            pdf.drawString(x, baseline, s + ellipsis)

    def metric_card(x, top, width, height, label, value, note, accent=BLUE):
        """Draw one aligned dashboard metric with a clear reading order."""
        pdf.setFillColor(WHITE)
        pdf.setStrokeColor(BORDER)
        pdf.setLineWidth(0.6)
        pdf.roundRect(x, top - height, width, height, 6, stroke=1, fill=1)
        pdf.setFillColor(accent)
        pdf.roundRect(x, top - height, 5, height, 3, stroke=0, fill=1)
        text_fit(label.upper(), x + 13, top - 16, width - 20, 7.2, True, MUTED)
        value_y = top - 36 if height >= 52 else top - 27
        note_y = top - height + 8
        text_fit(value, x + 13, value_y, width - 20, 13.5, True, accent)
        text_fit(note, x + 13, note_y, width - 20, 7.1, False, MUTED)

    def panel(x, top, width, height, title, accent=BLUE):
        """Draw a light panel and return its content origin."""
        pdf.setFillColor(WHITE)
        pdf.setStrokeColor(BORDER)
        pdf.setLineWidth(0.6)
        pdf.roundRect(x, top - height, width, height, 6, stroke=1, fill=1)
        pdf.setFillColor(accent)
        pdf.roundRect(x, top - 4, width, 4, 2, stroke=0, fill=1)
        text_fit(title, x + 12, top - 18, width - 24, 8.4, True, NAVY)
        return top - 35

    def sector_bars(x, top, width, height, rows):
        """Render ranked sector exposure with one shared numeric alignment."""
        if not rows:
            text_fit('No verified sector exposure', x, top, width, 8, color=MUTED)
            return
        max_value = max(float(amount) for _, amount in rows) or 1
        step = min(19, (height - 8) / max(1, len(rows)))
        bar_x = x + 112
        bar_width = width - 158
        for index, (name, amount) in enumerate(rows):
            yy = top - index * step
            pct = 100 * float(amount) / float(review['total'])
            text_fit(name, x, yy, 106, 7.5, True if index == 0 else False, INK)
            pdf.setFillColor(PANEL)
            pdf.roundRect(bar_x, yy - 7, bar_width, 8, 3, stroke=0, fill=1)
            pdf.setFillColor(BLUE if name != 'Financial Services' else RED)
            pdf.roundRect(bar_x, yy - 7, max(1, bar_width * float(amount) / max_value),
                          8, 3, stroke=0, fill=1)
            text_fit('{:.1f}%'.format(pct), x + width - 43, yy, 43, 7.7, True,
                     RED if name == 'Financial Services' else NAVY)

    def mini_benchmark_chart(x, top, width, height, details):
        """Compact dashboard benchmark visual. The full chart remains in risk pages."""
        values = details.get('chart_portfolio') or []
        benchmark = details.get('chart_nifty') or []
        if len(values) < 2 or len(values) != len(benchmark):
            text_fit('Matched benchmark unavailable', x, top, width, 8, color=MUTED)
            return
        low = min(values + benchmark) - 2
        high = max(values + benchmark) + 2
        if high <= low:
            high = low + 1
        left_axis, right_axis = x + 28, x + width - 10
        top_axis, bottom_axis = top - 20, top - height + 22
        pdf.setStrokeColor(BORDER)
        pdf.setLineWidth(0.5)
        for fraction in (0, .5, 1):
            yy = bottom_axis + (top_axis - bottom_axis) * fraction
            pdf.line(left_axis, yy, right_axis, yy)
        def trace(points, color):
            pdf.setStrokeColor(color)
            pdf.setLineWidth(1.35)
            previous = None
            for index, point in enumerate(points):
                px = left_axis + (right_axis - left_axis) * index / (len(points) - 1)
                py = bottom_axis + (top_axis - bottom_axis) * (point - low) / (high - low)
                if previous is not None:
                    pdf.line(previous[0], previous[1], px, py)
                previous = (px, py)
        trace(values, BLUE)
        trace(benchmark, MUTED)
        text_fit('Portfolio', x + 8, top - 17, 66, 7.1, True, BLUE)
        text_fit('Nifty 50', x + width - 66, top - 17, 58, 7.1, True, MUTED)
        text_fit('Start', left_axis, bottom_axis - 13, 34, 6.8, color=MUTED)
        text_fit('Latest', right_axis - 34, bottom_axis - 13, 34, 6.8, color=MUTED)

    def mini_price_chart(x, top, width, height, details):
        """Draw one compact normalized price path; no repetitive EMA overlays."""
        values = [float(value) for value in (details.get('chart') or [])
                  if isinstance(value, (int, float)) and math.isfinite(float(value))]
        if len(values) < 2 or values[0] <= 0:
            text_fit('Verified price path unavailable', x, top, width, 8, color=MUTED)
            return
        normalized = [100 * value / values[0] for value in values]
        low, high = min(normalized), max(normalized)
        if high <= low:
            high = low + 1
        left_axis, right_axis = x + 28, x + width - 10
        top_axis, bottom_axis = top - 18, top - height + 20
        pdf.setStrokeColor(BORDER)
        pdf.setLineWidth(0.45)
        for fraction in (0, .5, 1):
            yy = bottom_axis + (top_axis - bottom_axis) * fraction
            pdf.line(left_axis, yy, right_axis, yy)
        pdf.setStrokeColor(BLUE)
        pdf.setLineWidth(1.35)
        previous = None
        for index, point in enumerate(normalized):
            px = left_axis + (right_axis - left_axis) * index / (len(normalized) - 1)
            py = bottom_axis + (top_axis - bottom_axis) * (point - low) / (high - low)
            if previous is not None:
                pdf.line(previous[0], previous[1], px, py)
            previous = (px, py)
        text_fit('Start = 100', x + 8, top - 15, 66, 7.1, True, BLUE)
        text_fit('Latest {:.1f}'.format(normalized[-1]), x + width - 72, top - 15, 64, 7.1, True, NAVY)
        text_fit('Low {:.1f}'.format(low), left_axis, bottom_axis - 12, 48, 6.8, color=MUTED)
        text_fit('High {:.1f}'.format(high), right_axis - 48, bottom_axis - 12, 48, 6.8, color=MUTED)

    def peer_table_header(x, top, width):
        pdf.setFillColor(NAVY)
        pdf.roundRect(x, top - 18, width, 18, 3, stroke=0, fill=1)
        for label, offset, column_width in (
                ('SYMBOL', 8, 58), ('INDUSTRY', 70, 170),
                ('20D RETURN', 245, 72), ('EVIDENCE', 325, 160)):
            text_fit(label, x + offset, top - 12, column_width, 6.9, True, WHITE)

    def peer_table_row(x, top, width, row, *, candidate=False, shade=False):
        pdf.setFillColor(PANEL if shade else WHITE)
        pdf.setStrokeColor(BORDER)
        pdf.setLineWidth(0.45)
        pdf.rect(x, top - 30, width, 30, stroke=1, fill=1)
        text_fit(row.get('symbol', ''), x + 8, top - 15, 58, 7.8, True, NAVY)
        text_fit(row.get('industry', ''), x + 70, top - 15, 165, 7.3, False, INK)
        change = row.get('return20')
        text_fit('{:+.1f}%'.format(float(change)) if change is not None else 'n/a',
                 x + 245, top - 15, 70, 7.8, True,
                 GREEN if change is not None and float(change) >= 0 else RED)
        evidence = row.get('_evidence')
        if evidence is None:
            if candidate:
                evidence = 'Qualified {:.0f}/100'.format(float(row.get('score', 0)))
            else:
                evidence = 'Verified; not qualified'
        text_fit(evidence, x + 325, top - 15, 160, 7.2, False, MUTED)

    def evidence_matrix(x, top, width, rows, headers=('CHECK', 'STATUS', 'NEXT VALIDATION'),
                        row_height=24):
        """Show a compact, aligned status table with an explicit next action."""
        header_height = 18
        columns = (145, 115, width - 260)
        pdf.setFillColor(NAVY)
        pdf.roundRect(x, top - header_height, width, header_height, 3, stroke=0, fill=1)
        for label, offset, column_width in (
                (headers[0], 8, columns[0]), (headers[1], 153, columns[1]),
                (headers[2], 275, columns[2])):
            text_fit(label, x + offset, top - 12, column_width, 6.9, True, WHITE)
        yy = top - header_height
        for index, (check, status, next_step) in enumerate(rows):
            pdf.setFillColor(PANEL if index % 2 else WHITE)
            pdf.setStrokeColor(BORDER)
            pdf.setLineWidth(0.45)
            pdf.rect(x, yy - row_height, width, row_height, stroke=1, fill=1)
            baseline = yy - 12 if row_height < 20 else yy - 15
            text_fit(check, x + 8, baseline, columns[0] - 12, 7.4, True, INK)
            text_fit(status, x + 153, baseline, columns[1] - 10, 7.2, True,
                     GREEN if status == 'Verified' else RED if status in ('Blocked', 'Missing') else MUTED)
            text_fit(next_step, x + 275, baseline, columns[2] - 12, 7.2, False, INK)
            yy -= row_height
        return yy - 8

    def footer():
        pdf.setStrokeColor(BORDER)
        pdf.line(left, 62, right, 62)
        pdf.setFillColor(MUTED)
        pdf.setFont('Helvetica', 7)
        pdf.drawString(left, 46, 'PRIVATE | Historical closes | Educational research | No automatic orders')
        pdf.drawRightString(right, 46, 'Page {} of {}'.format(page_no, total_pages))

    def new_page(title, desc):
        nonlocal y, page_no
        if page_no:
            footer()
            pdf.showPage()
        page_no += 1
        pdf.setFillColor(NAVY)
        # Same navy masthead and square institutional section styling as Stock Research.
        pdf.rect(0, h - 13, w, 13, stroke=0, fill=1)
        pdf.rect(left, h - 114, right - left, 78, stroke=0, fill=1)
        text_fit('MSK | PORTFOLIO DOCTOR', left + 5, h - 68, w - 112, 17, True, WHITE)
        text_fit(title.upper(), left + 5, h - 92, w - 112, 10, True, HexColor('#90D7FF'))
        y = h - 140
        line(desc, 8, color=MUTED, leading=14)
        y -= 10

    def line(value, size=9, bold=False, leading=15, color=INK):
        nonlocal y
        font = 'Helvetica-Bold' if bold else 'Helvetica'
        raw = str(value).replace('\n', ' ').replace('\r', ' ').strip()
        width = right - left
        for item in simpleSplit(raw, font, size, width) or ['']:
            if y < 74:
                # No silent content truncation: long narratives start a new page,
                # although normal 1-5 stock reports stay four pages.
                new_page('CONTINUED', 'Remaining verified portfolio content')
            pdf.setFillColor(color)
            pdf.setFont(font, size)
            pdf.drawString(left, y, item)
            y -= leading


    def risk_bullet(value, *, color=INK):
        """Identical dot geometry, indentation and baseline for every risk row."""
        nonlocal y
        pdf.setFillColor(color)
        pdf.circle(left + 4, y + 2.5, 1.7, stroke=0, fill=1)
        text_fit(value, left + 14, y, right - left - 15, 8.5, color=color)
        y -= 19

    def subhead(value):
        nonlocal y
        y -= 7
        text_fit(value, left, y, right - left, 11, True, NAVY)
        pdf.setStrokeColor(NAVY)
        pdf.setLineWidth(0.8)
        pdf.line(left, y - 5, right, y - 5)
        y -= 23

    def money(value):
        return 'Rs {:,.2f}'.format(value)

    def compact_money(value):
        n = float(value)
        if abs(n) >= 10_000_000:
            return 'Rs {:.2f} Cr'.format(n / 10_000_000)
        if abs(n) >= 100_000:
            return 'Rs {:.2f} L'.format(n / 100_000)
        return money(value)

    def draw_historical_chart(details):
        nonlocal y
        values = details['chart_portfolio']
        benchmark = details.get('chart_nifty')
        days = details['chart_dates']
        if len(values) < 2 or len(values) != len(days):
            return
        if benchmark is not None and len(benchmark) != len(values):
            benchmark = None
        all_values = values + (benchmark or [])
        low = min(all_values) - 4
        high = max(all_values) + 4
        if high <= low:
            high = low + 1
        x0, x1 = left + 40, right - 15
        top_y, bot_y = y - 16, y - 153
        pdf.setStrokeColor(BORDER)
        pdf.setLineWidth(0.6)
        for j in range(4):
            yy = bot_y + (top_y - bot_y) * j / 3
            pdf.line(x0, yy, x1, yy)
            text_fit('{:.0f}'.format(low + (high - low) * j / 3),
                     left, yy - 2, 36, 7.5, color=MUTED)
        def trace(points, color):
            pdf.setStrokeColor(color)
            pdf.setLineWidth(1.7)
            previous = None
            for i, value in enumerate(points):
                px = x0 + (x1 - x0) * i / (len(points) - 1)
                py = bot_y + (top_y - bot_y) * (value - low) / (high - low)
                if previous is not None:
                    pdf.line(previous[0], previous[1], px, py)
                previous = (px, py)
        trace(values, BLUE)
        if benchmark is not None:
            trace(benchmark, MUTED)
        text_fit(days[0], x0, bot_y - 16, 95, 7, color=MUTED)
        text_fit(days[-1], x1 - 95, bot_y - 16, 95, 7, color=MUTED)
        text_fit("Current holdings (rebased 100)", x0 + 6, top_y + 8, 190, 8, True, BLUE)
        if benchmark is not None:
            text_fit('Nifty 50 (same dates)', x1 - 150, top_y + 8,
                     150, 8, True, MUTED)
        y = bot_y - 35

    invested = sum(row['invested'] for row in holdings)
    value = sum(row['value'] for row in holdings)
    pnl = value - invested
    top = sorted(holdings, key=lambda r: (-r['weight'], r['symbol']))
    insights = diagnose_portfolio(holdings)
    exposures = industry_exposure(holdings, peers)
    ratios = weighted_secondary_portfolio_ratios(holdings, companies)
    biggest = top[0]
    sectors = sorted(((name, amount) for name, amount in review['sectors'].items() if amount),
                     key=lambda item: (-item[1], item[0]))
    benchmark_gap = None
    if has_risk and risk.get('chart_nifty_change_pct') is not None:
        benchmark_gap = round(risk['chart_portfolio_change_pct'] - risk['chart_nifty_change_pct'], 1)
    by_company = {entry['symbol']: entry for entry in companies}
    stamp = datetime.now(IST).strftime('%d %b %Y %H:%M IST')

    # PAGE 1: a dashboard with aligned metric cards, exposure bars and a compact benchmark visual.
    new_page('01 / PORTFOLIO DASHBOARD', 'Generated {} | As-of: completed daily closing prices'.format(stamp))
    subhead('YOUR MONEY AT A GLANCE | PORTFOLIO SUMMARY')
    metric_top = y
    card_gap = 8
    card_width = (right - left - 3 * card_gap) / 4
    metric_card(left, metric_top, card_width, 58, 'Unrealised P/L',
                'Rs {:+,.2f}'.format(pnl), '{:+.2f}% since purchase'.format(100 * pnl / invested),
                GREEN if pnl >= 0 else RED)
    metric_card(left + card_width + card_gap, metric_top, card_width, 58,
                'Current value', money(value), 'last verified close', NAVY)
    metric_card(left + 2 * (card_width + card_gap), metric_top, card_width, 58,
                'Largest holding', '{} {:.1f}%'.format(biggest['symbol'], biggest['weight']),
                'share of portfolio value', RED if biggest['weight'] > 25 else BLUE)
    sector_card_value = next((100 * amount / review['total'] for name, amount in sectors
                              if name == 'Financial Services'), None)
    metric_card(left + 3 * (card_width + card_gap), metric_top, card_width, 58,
                'Financial Services', 'Unknown' if any(name == UNKNOWN for name, _ in sectors) else '{:.1f}%'.format(sector_card_value or 0),
                'current value exposure', RED if sector_card_value and sector_card_value > 25 else BLUE)
    y = metric_top - 68
    # Keep exact audit strings available in a small aligned row below the cards.
    text_fit('You invested ' + money(invested), left, y, 165, 7.4, True, INK)
    text_fit('Value at last close ' + money(value), left + 175, y, 180, 7.4, True, INK)
    text_fit('Change in value Rs {:+,.2f} ({:+.2f}%)'.format(pnl, 100 * pnl / invested),
             left + 365, y, right - left - 365, 7.4, True, GREEN if pnl >= 0 else RED)
    y -= 15
    line('This is a paper gain/loss, not money received from selling. This report describes evidence; it does not choose investments for you.',
         7.5, leading=11, color=MUTED)
    subhead('WHAT NEEDS YOUR ATTENTION | EXECUTIVE DIAGNOSIS')
    if benchmark_gap is not None:
        direction = ('underperformance' if benchmark_gap < 0 else
                     'outperformance' if benchmark_gap > 0 else 'parity')
        line('Historical {} vs Nifty 50: {:.1f} percentage points.'.format(
            direction, abs(benchmark_gap)), 10, True, 15, RED if benchmark_gap < 0 else INK)
        line('Matched {} sessions: fixed holdings {:+.2f}% | Nifty 50 {:+.2f}% (price only).'.format(
            risk.get('chart_coverage', len(risk['chart_portfolio'])),
            risk['chart_portfolio_change_pct'], risk['chart_nifty_change_pct']), 8, leading=12)
        if benchmark_gap < 0:
            line('Review the historical drawdown and check corporate actions before attributing the gap.',
                 8, leading=12)
    else:
        line('Nifty 50 comparison unavailable on verified matching dates.', 8, leading=12, color=MUTED)
    line('Largest holding: {} at {:.1f}% | A 10% fall in this holding alone would reduce value by {:.2f}%.'.format(
        biggest['symbol'], biggest['weight'], insights['largest_stress_portfolio_pct']),
        8.8, True, 14, RED if biggest['weight'] > 40 else INK)
    if biggest['weight'] > 40:
        line('Single holding above the illustrative 40% concentration threshold.', 8, leading=12, color=RED)
    below50 = [row['symbol'] for row in top if row.get('ema50') is not None
               and float(row['close']) < float(row['ema50'])]
    losses = sum(float(row['pnl']) < 0 for row in top)
    line('Below EMA50: {} | Unrealised loss: {} of {} holdings.'.format(
        ', '.join(below50) or 'None', losses, len(top)), 8, leading=12)
    if below50:
        line('Check recent issuer disclosures for these positions, starting with {}.'.format(
            below50[0]), 8, leading=12)
    panel_top = y - 3
    panel_height = 112
    sector_panel_width = 250
    sector_origin = panel(left, panel_top, sector_panel_width, panel_height,
                          'CURRENT SECTOR ALLOCATION | SHARE OF PORTFOLIO VALUE', NAVY)
    sector_bars(left + 12, sector_origin, sector_panel_width - 24, 70, sectors[:5])
    largest_sector = next((name for name, _ in sectors if name != UNKNOWN), None)
    if largest_sector:
        amount = review["sectors"][largest_sector]
        text_fit('{} {:.1f}% | Review shared exposure.'.format(
            largest_sector, 100 * amount / review["total"]), left + 12,
                 panel_top - panel_height + 13, sector_panel_width - 24, 7.3, color=MUTED)
    chart_x = left + sector_panel_width + 10
    chart_width = right - chart_x
    chart_origin = panel(chart_x, panel_top, chart_width, panel_height,
                         'HISTORICAL BENCHMARK | MATCHED DATES', MUTED)
    if has_risk:
        mini_benchmark_chart(chart_x + 8, chart_origin + 8, chart_width - 16, 72, risk)
        if benchmark_gap is not None:
            text_fit('Gap {:+.1f} pp'.format(benchmark_gap), chart_x + 12,
                     panel_top - panel_height + 13, chart_width - 24, 7.5, True,
                     RED if benchmark_gap < 0 else GREEN)
    else:
        text_fit('Matched benchmark unavailable', chart_x + 12, chart_origin,
                 chart_width - 24, 8, color=MUTED)
        text_fit('Requires at least 65 common sessions.', chart_x + 12, chart_origin - 16,
                 chart_width - 24, 7.2, color=MUTED)
    y = panel_top - panel_height - 14
    line('CURRENT HOLDING ALLOCATION', 8, True, 12, NAVY)
    # Keep five rows at most so verified ratios and their source fit too.
    columns = 2 if len(top) > 5 else 1
    stride = (right - left + 12) / columns
    for i, row in enumerate(top):
        x = left + (i // 5) * stride
        baseline = y - 14 * (i % 5)
        pct = float(row['weight'])
        text_fit(row['symbol'], x, baseline, 85, 8.5, True, INK)
        bar_x, bar_w = x + 88, stride - 153
        pdf.setFillColor(PANEL)
        pdf.roundRect(bar_x, baseline - 2, bar_w, 9, 3, stroke=0, fill=1)
        pdf.setFillColor(RED if pct > 40 else BLUE)
        pdf.roundRect(bar_x, baseline - 2, max(.1, bar_w * min(100, pct) / 100), 9, 3, stroke=0, fill=1)
        text_fit('{:.1f}%'.format(pct), bar_x + bar_w + 6, baseline, 46, 8.5, True,
                 RED if pct > 40 else NAVY)
    y -= 14 * min(5, len(top))
    if len(top) > 5:
        line('WHAT IS DRIVING RESULTS', 8, True, 12, NAVY)
    else:
        subhead('WHAT IS DRIVING RESULTS')
    line('Top 2 holdings: {:.1f}% of value | Effective stock count: {:.2f} (from {} holdings).'.format(
        insights['top_two_pct'], insights['effective_positions'], len(holdings)), 8.5)
    if insights['top_gain'] or insights['top_loss']:
        gain = insights['top_gain']
        loss = insights['top_loss']
        line('Largest gain: {} | Largest loss: {}'.format(
            '{} (+{})'.format(gain[0], money(gain[1])) if gain else 'None',
            '{} ({})'.format(loss[0], money(loss[1])) if loss else 'None'), 8.2)

    if any(ratios.values()):
        subhead('VALUE-WEIGHTED PORTFOLIO FUNDAMENTALS (SECONDARY)')
        pe_ratio, roe_ratio = ratios.get('pe'), ratios.get('roe')
        pe = '{:.2f}x'.format(pe_ratio['value']) if pe_ratio else 'Unavailable'
        roe = '{:.2f}%'.format(roe_ratio['value']) if roe_ratio else 'Unavailable'
        line('Portfolio P/E: {} | Portfolio ROE: {}'.format(pe, roe), 9.2, True)
        pe_coverage = '{:.1f}%'.format(pe_ratio['coverage_pct']) if pe_ratio else '0%'
        roe_coverage = '{:.1f}%'.format(roe_ratio['coverage_pct']) if roe_ratio else '0%'
        line('Value coverage: P/E {} | ROE {}. Weighted arithmetic means.'.format(
            pe_coverage, roe_coverage), 8)
        proxy = ratios.get('pe_earnings_proxy')
        line('Earnings-yield P/E proxy: {} | Full positive P/E coverage required.'.format(
            '{:.2f}x'.format(proxy) if proxy is not None else 'Unavailable'), 8, leading=12)
        line('Screener.in secondary. Portfolio ratios lack issuer reconciliation.', 8, color=MUTED)

    # Five holding cards per page, no omitted stocks.
    for part in range(holding_pages):
        new_page('{:02d} / YOUR STOCKS, ONE BY ONE{}'.format(
            2 + part, ' (CONTINUED)' if part else ''),
            'Your stocks, one by one. Technicals use verified completed daily closing prices.')
        pdf.setFillColor(NAVY)
        pdf.roundRect(left - 2, y - 18, right - left + 4, 18, 3, stroke=0, fill=1)
        text_fit('HOLDING / COST / COMPLETED PRICE', left+8, y-12, 300, 8, True, WHITE)
        text_fit('NEXT REVIEW', right-115, y-12, 105, 8, True, WHITE)
        y -= 27
        for row in holdings[part * 5:(part + 1) * 5]:
            card_top = y
            pdf.setFillColor(PANEL)
            # Flat, ruled research rows instead of rounded portfolio cards.
            pdf.setFillColor(WHITE)
            pdf.rect(left - 2, card_top - 110, right - left + 4, 114, stroke=0, fill=1)
            pdf.setFillColor(PANEL)
            pdf.rect(left - 2, card_top - 6, right - left + 4, 10, stroke=0, fill=1)
            pdf.setStrokeColor(BORDER)
            pdf.setLineWidth(0.5)
            pdf.line(left, card_top - 110, right, card_top - 110)
            # Print the exact share count; no scientific notation or
            # rounded compact quantity. BSE must be visibly distinguished.
            holding_symbol = ('BSE:' if row.get('exchange') == 'BSE' else '') + row['symbol']
            label = '{} | Qty {:f} | Average purchase {}'.format(
                holding_symbol, row['qty'], money(row['buy']))
            line(label, 10, True, 17, NAVY)
            line('Last close Rs {:,.2f} ({}) | Value {}'.format(
                row['close'], row['date'], money(row['value'])), 9, leading=14)
            line('Gain/loss Rs {:+,.2f} ({:+.2f}%) | Weight {:.1f}%'.format(
                row['pnl'], row['pnl_pct'], row['weight']), 9, leading=14,
                color=GREEN if row['pnl'] >= 0 else RED)
            ema50 = row.get('ema50')
            ema200 = (by_company.get(row['symbol']) or {}).get('ema200')
            trend = _trend_label(row['close'], row['ema20'], ema50, ema200)
            rsi = 'N/A' if row['rsi14'] is None else '{:.1f}'.format(row['rsi14'])
            line('EMA20 Rs {:.2f} | EMA50 {} | RSI (momentum): {}'.format(
                row['ema20'], 'Rs {:.2f}'.format(ema50) if ema50 is not None else 'N/A',
                rsi), 8, leading=13)
            line('Trend: ' + trend, 7.8, leading=12)
            movement = row.get('return20')
            twenty = ' | 20-session change {:+.1f}%'.format(movement) if movement is not None else ''
            line('20-close high Rs {:.2f} | low Rs {:.2f}{}'.format(
                row['high20'], row['low20'], twenty), 8, leading=14)
            if str(row.get('price_source') or '').startswith('BSE:'):
                line('Source: BSE exact ticker; INR completed daily OHLCV.', 7.5, leading=12)
            elif str(row.get('price_source') or '').startswith('NSE EOD'):
                line('Source: NSE official daily file; historical OHLC cross-checked.', 7.5, leading=12)
            else:
                line('Source: ' + str(row.get('price_source') or 'verified completed daily prices'), 7.5, leading=12)
            # Colored review flag communicates *which rule fired*, not a trade.
            diagnostic = insights['by_symbol'][row['symbol']]
            priority = diagnostic['priority']
            label_color = RED if priority == 'HIGH FLAGS' else (BLUE if priority == 'WATCH FLAGS' else GREEN)
            # Use the free right column for a concrete review question.
            if row['weight'] > 40:
                checks = ('Concentration', 'Compare this weight with', 'your personal exposure limit.')
            elif ema50 and row['close'] < ema50:
                checks = ('Trend weakness', 'Review the latest filing', 'for a change in earnings.')
            elif row['pnl'] < 0:
                checks = ('Unrealised loss', 'Recheck the cost basis', 'and the original rationale.')
            else:
                checks = ('Evidence check', 'Compare operating cash', 'flow with reported profit.')
            for j, check in enumerate(checks):
                text_fit(check, right-115, card_top-26-13*j, 110, 7.6, j == 0, NAVY if j == 0 else MUTED)
            # Position the flag below the full numeric/technical/source lines.
            text_fit(_flag_reason(row, diagnostic), left + 3, card_top - 103,
                     right - left - 139, 7.8, True, label_color)
            pdf.setFillColor(label_color)
            pdf.rect(right - 120, card_top - 107, 111, 16, stroke=0, fill=1)
            text_fit(priority, right - 115, card_top - 103, 100, 7, True, WHITE)
            y = min(card_top - 118, y - 7)

    # Peer page: coverage, qualification and comparable history.
    new_page('{:02d} / NIFTY 500 INDUSTRY-PEER WATCHLIST'.format(2 + holding_pages),
             'Same-industry comparisons require official index membership and verified dated histories.')
    subhead('WHAT WAS ACTUALLY SCREENED')
    screen_status = peers.get('status')
    if screen_status == 'SCREENED':
        coverage_top = y
        coverage_gap = 7
        coverage_width = (right - left - 3 * coverage_gap) / 4
        for index, (label, value, color) in enumerate((
                ('Eligible pool', peers.get('pool', 0), NAVY),
                ('Attempted', peers.get('screened', 0), BLUE),
                ('Exchange matched', peers.get('official_matched', 0), GREEN),
                ('Qualified', peers.get('qualified', 0), BLUE if peers.get('qualified', 0) else MUTED),
        )):
            metric_card(left + index * (coverage_width + coverage_gap), coverage_top,
                        coverage_width, 42, label, str(value), 'verified peer count', color)
        y = coverage_top - 51
        line('Official constituents: {} | Same-industry pool: {} | Screened: {} | Fresh: {}'.format(
            peers['universe'], peers['pool'], peers['screened'], peers['fresh']), 9)
        line('Moderate technical screen qualified: {}; up to 3 per industry shown.'.format(
            peers['qualified']), 9)
        if peers.get('unattempted', 0):
            line('Partial scan: {} peers not attempted within resource limit.'.format(
                peers['unattempted']), 8, leading=12, color=MUTED)
        if not peers['fresh']:
            line('No fresh peer evidence received; no negative stock conclusion.', 8, leading=12, color=RED)
        if peers.get('official_required'):
            line('Latest exchange OHLCV matched: {} of {} fresh peers.'.format(
                peers.get('official_matched', 0), peers['fresh']), 8, leading=12)
        if peers.get('failure_counts', {}).get('PEER_OFFICIAL_MISMATCH_OR_MISSING'):
            line('Unmatched or missing official peer bars withheld.', 8, leading=12, color=RED)
        # Join coverage to the exposure by industry, never by rank. Keep the
        # table bounded even when a provider supplies only part of the roster.
        coverage = {r["industry"]: r for r in peers.get("industry_coverage") or []}
        weights = {r["industry"]: r["weight"] for r in exposures}
        groups = list(dict.fromkeys([*weights, *coverage]))
        if groups:
            subhead('OFFICIAL INDUSTRY EXPOSURE | SCREEN COVERAGE')
            rows = []
            for industry in groups[:5]:
                weight = f"{weights[industry]:.1f}%" if industry in weights else "Unknown"
                group = coverage.get(industry)
                details = ("{} attempted  /  {} fresh  /  {} qualified".format(
                    group["attempted"], group["fresh"], group["qualified"])
                    if group else "Coverage unavailable")
                rows.append((industry, weight, details))
            y = evidence_matrix(left, y, right-left, rows,
                                headers=("INDUSTRY", "CURRENT WEIGHT", "PEER EVIDENCE"),
                                row_height=17)
            if len(groups) > 5:
                line(f"{len(groups)-5} additional industries omitted from page summary.", 8, leading=12)
        subhead('QUALIFIED TECHNICAL WATCHLIST')
        candidates = peers.get('candidates') or []
        if candidates:
            peer_table_header(left, y, right - left)
            y -= 24
            for row in candidates[:6]:
                peer_table_row(left, y, right - left, row, candidate=True,
                               shade=(candidates.index(row) % 2 == 1))
                text_fit('Close {} | {}'.format(money(row['close']), row['date']),
                         left + 325, y - 26, 160, 7.0, False, MUTED)
                y -= 30
        else:
            line('No candidate passed the full moderate technical screen.' if peers.get('fresh')
                 else 'Screen incomplete; qualification cannot be determined.', 9)
            counts = peers.get('failure_counts') or {}
            if counts:
                line('Gate failures: {} moderate rules, {} missing/stale OHLCV, {} short histories.'.format(
                    counts.get('MODERATE_TREND_MOMENTUM_LIQUIDITY_RISK', 0),
                    counts.get('MISSING_OR_STALE_COMPLETED_OHLCV', 0),
                    counts.get('INSUFFICIENT_51_SESSION_HISTORY', 0)), 8, color=RED)
                if counts.get('PRICE_PROVIDER_UNAVAILABLE'):
                    line('Price provider unavailable for {} peers.'.format(
                        counts['PRICE_PROVIDER_UNAVAILABLE']), 8, leading=12, color=RED)
                if any(k not in ('PRICE_PROVIDER_UNAVAILABLE', 'MODERATE_TREND_MOMENTUM_LIQUIDITY_RISK',
                                 'MISSING_OR_STALE_COMPLETED_OHLCV',
                                 'INSUFFICIENT_51_SESSION_HISTORY') for k in counts):
                    line('Other failures: unverified scores, dates or technical inputs.',
                         7.8, color=RED)
        # Reserve the interpretation and footer before drawing optional rows.
        # Provider warnings and partial results change the available height.
        names = {r["symbol"] for r in candidates}
        comparisons = [r for r in peers.get("comparisons") or [] if r.get("symbol") not in names]
        visible_limit = max(0, min(4, int((y - 74 - 54 - 74) // 30)))
        visible = comparisons[:visible_limit]
        if visible:
            subhead('OTHER VERIFIED INDUSTRY COMPARISONS (NOT QUALIFIED)')
            peer_table_header(left, y, right-left)
            y -= 24
            for i, row in enumerate(visible):
                peer_table_row(left, y, right-left, row, shade=bool(i % 2))
                text_fit('Close {} | RSI14 {:.1f} | {}'.format(
                    money(row['close']), row['rsi14'], row['date']),
                    left + 325, y - 26, 160, 7.0, False, MUTED)
                y -= 30
        elif not comparisons and y >= 166:
            line('No additional verified peer history available.', 8)
    else:
        if screen_status == 'NO_SAME_INDUSTRY_PEERS':
            line('Official roster verified. No eligible peers in the classified industries.', 9)
        elif peers.get('roster_verified'):
            pool = peers.get('pool')
            coverage = '0 of {} peers attempted.'.format(pool) if pool else 'Peer pool count unavailable.'
            line('Official roster verified. Screening did not run. ' + coverage, 9)
        else:
            line('Unavailable: official membership could not be verified.', 9)
        status_top = y - 4
        status_gap = 8
        status_width = (right - left - 2 * status_gap) / 3
        roster_value = 'Verified' if peers.get('roster_verified') else 'Unavailable'
        pool_value = str(peers.get('pool')) if peers.get('pool') else 'n/a'
        screen_value = ('No eligible' if screen_status == 'NO_SAME_INDUSTRY_PEERS'
                        else 'Not run' if peers.get('roster_verified') else 'Blocked')
        for index, (label, value, note, color) in enumerate((
                ('Official roster', roster_value, 'Nifty 500 membership', GREEN if peers.get('roster_verified') else RED),
                ('Eligible peers', pool_value, 'same-industry pool', BLUE),
                ('Screen status', screen_value, 'no candidate inferred', MUTED),
        )):
            metric_card(left + index * (status_width + status_gap), status_top,
                        status_width, 46, label, value, note, color)
        y = status_top - 58
        subhead('CURRENT INDUSTRY ALLOCATION')
        if exposures:
            line('Official roster labels; weighted by verified current value, not target allocation.', 8)
            for group in exposures:
                line('{} | {:.1f}% of current value'.format(
                    group['industry'], group['weight']), 8, leading=14)
        else:
            line('Unclassified / no verified roster | 100% of current value', 8)
            line('Broad sector: Unknown / unclassified = 100% of current value ({}).'.format(
                money(review["total"])), 8, color=MUTED)
    if screen_status == 'SCREENED':
        if y >= 150:
            subhead('INTERPRETING THE SHORTLIST')
        line('{} of {} same-industry peers attempted. Showing {} qualified and {} other comparisons.'.format(
            peers['screened'], peers['pool'], min(6, len(candidates)), len(visible)), 8, leading=13)
        line('Candidates are for further research; no automatic replacement or order.', 8, leading=13)
        if y >= 92:
            line('Compare earnings and debt before acting. Industry labels alone do not establish suitability.', 8,
                 color=MUTED, leading=13)
    else:
        subhead('INTERPRETING THE SHORTLIST')
        if not appendix:
            line('Model portfolio: submit a risk preference and horizon, e.g. Model medium 36.', 8)
        line('Technical strength is not fundamental quality, suitability or expected returns.', 8)
        line('Candidates are for further research; no automatic replacement or order.', 8)

    # When peer screening is unavailable, use the otherwise empty lower half of
    # the page to make the evidence gap and next validation step actionable.
    if screen_status != 'SCREENED':
        subhead('EVIDENCE READINESS | WHAT CAN BE ACTED ON NOW')
        pool_status = ('No eligible' if screen_status == 'NO_SAME_INDUSTRY_PEERS'
                       else 'Not screened')
        evidence_rows = [
            ('Official Nifty roster', 'Verified' if peers.get('roster_verified') else 'Blocked',
             'Retain roster date and source URL'),
            ('Same-industry peer pool', pool_status,
             'Confirm eligible symbols and industry labels'),
            ('Peer completed OHLCV', 'Missing',
             'Collect 21+ matched sessions per peer'),
            ('Issuer fundamentals', 'Not reconciled',
             'Check filings before quality or valuation use'),
        ]
        y = evidence_matrix(left, y, right - left, evidence_rows)
        subhead('ACTIONABLE NEXT STEPS')
        for message in (
                'Reconfirm industry labels from the official roster before calling a stock a peer.',
                'Collect dated, exchange-matched peer closes before comparing returns or RSI.',
                'Reconcile issuer filings and corporate actions before any fundamental ranking.',
                'Re-run this screen after the evidence checks; do not infer a replacement today.',
        ):
            line(message, 8, leading=15)

    # PAGE 4: explicit evidence gaps, risk and scope.
    new_page('{:02d} / RISK, SOURCES AND LIMITS'.format(3 + holding_pages),
             'Risk flags are deterministic historical-price observations, never trade instructions.')
    subhead('CONCENTRATION SENSITIVITY (HYPOTHETICAL ONLY)')
    line('Top 2 holdings = {:.1f}% of value; effective stock count {:.2f}.'.format(
        insights['top_two_pct'], insights['effective_positions']), 8.7)
    line('If ONLY {} fell 10% with other prices fixed: approx -{} ({:.2f}% of portfolio).'.format(
        insights['largest_symbol'], money(insights['largest_ten_percent_stress']),
        insights['largest_stress_portfolio_pct']), 8.7)
    line('This is an arithmetic scenario, NOT a probability, price target or forecast.', 8, color=MUTED)
    subhead('RISK CHECKS')
    checks = [
        ("Above 40% weight", [f"{r['symbol']} concentration {r['weight']:.1f}%"
                              for r in holdings if r["weight"] > 40]),
        ("RSI above 70", [r["symbol"] for r in holdings if r["rsi14"] is not None and r["rsi14"] > 70]),
        ("Close below EMA50", below50),
    ]
    for label, symbols in checks:
        if symbols:
            line(label + " | " + ", ".join(symbols), 8, leading=12, color=RED)
    if not any(symbols for _, symbols in checks):
        risk_bullet("No threshold flags from this limited price-only check.")
    subhead('LIMITS & DISCLAIMER')
    for message in (
        'Last close is not a tradeable live price. Prices can change after the last session.',
        'Indicators are calculated from historical closes, not audited fundamentals.',
        'Cost and P/L use your entered current share count and average purchase cost.',
        'Use broker-adjusted quantities/costs after splits or bonuses; these are not inferred.',
        'Telegram processes your messages and PDF under its own storage policies.',
        'No BUY/SELL signal, guaranteed return or order is provided.',
        'Educational information only. Not SEBI-registered investment advice.',
    ):
        line('- ' + message, 8.5, leading=14)
    subhead('MISSING EVIDENCE FOR A TRUE QUALITY RANKING')
    line('Before selecting replacement shares: verify quarterly filings, debt, cash flow,', 8)
    line('valuation, corporate actions, business-model fit and sector overlap.', 8)
    line('No "best stock" label can be earned from 20-day momentum alone.', 8, color=RED)
    subhead('DATA QUALITY CHECKLIST')
    line('Market prices: dated completed OHLCV, checked for missing/stale/nonfinite values.', 8)
    line('Constituents: official Nifty 500 membership verified before peer comparison.', 8)
    secondary = sum(1 for item in companies
                    if (item.get('financial') or {}).get('status') == 'SECONDARY')
    if secondary:
        line('Fundamentals: Screener.in secondary data for {}/{} holdings. See company filing checks.'.format(
            secondary, len(holdings)), 8)
    else:
        line('Fundamentals: issuer and secondary financial facts unavailable.', 8)
    line('Company governance: NOT independently verified.', 8)
    line('Tax impact and an overall portfolio health score are not calculated.', 8)
    line('Privacy: PDF created in memory for one request; MSK does not store holdings.', 8)
    # Keep the risk-priority matrix in the lower whitespace instead of pushing
    # the source/disclaimer content onto an unintended continuation page.
    subhead('RISK REVIEW PRIORITIES')
    largest_sector = sectors[0] if sectors else None
    verified_research = sum(1 for item in companies if item.get('status') == 'VERIFIED')
    risk_rows = [
        ('Concentration', 'Top 2 = {:.1f}%'.format(insights['top_two_pct']),
         'Review {} first'.format(insights['largest_symbol'])),
        ('Sector / trend', '{} {:.1f}% | {} below EMA50'.format(
            largest_sector[0], 100 * largest_sector[1] / review['total'], len(below50))
         if largest_sector else 'Unavailable', 'Compare limits; monitor breaks'),
        ('Benchmark gap', '{:+.1f} pp'.format(benchmark_gap)
         if benchmark_gap is not None else 'Unavailable',
         'Obtain matched dates' if benchmark_gap is None else 'Explain the gap'),
        ('Research coverage', '{}/{} verified'.format(verified_research, len(companies)),
         'Prioritise issuer filings' if verified_research < len(companies) else 'Review disclosures'),
    ]
    y = evidence_matrix(left, y, right - left, risk_rows,
                        headers=('AREA', 'OBSERVATION', 'PRIORITY / NEXT CHECK'), row_height=18)

    if has_risk:
        new_page('{:02d} / HISTORICAL RISK & NIFTY 50'.format(4 + holding_pages),
                 "Reconstructed value of today's holdings; not your actual trade history.")
        subhead('VERIFIED HISTORY COVERAGE')
        line('All {} holdings | {} common observed sessions | {} to {}.'.format(
            risk['included'], risk['coverage'],
            risk['first_date'], risk['last_date']), 8.8)
        line('Only matching market dates; no missing-day interpolation or backfill.', 8,
             color=MUTED)
        subhead('RISK METRICS FOR STATIC SHARE COUNTS')
        line('Annualised volatility: {:.1f}% | Max historical drawdown: {:.1f}%'.format(
            risk['annual_vol_pct'], risk['max_drawdown_pct']), 9.2, True)
        line('Current drawdown: {:.1f}% | Observed window change: {:+.1f}%'.format(
            risk['current_drawdown_pct'], risk['static_change_pct']), 9.0)
        if risk.get('beta') is not None:
            line('Beta vs Nifty 50: {:.2f} | Paired price sessions: {}'.format(
                risk['beta'], risk['beta_coverage']), 9)
        else:
            line('Beta vs Nifty 50: not verified on enough matching index sessions.', 8.5)
        subhead('REBASED HISTORICAL PATH (START = 100)')
        line('Chart window: {} observed sessions | {} to {}.'.format(
            risk.get('chart_coverage', len(risk['chart_dates'])),
            risk.get('chart_first_date', risk['chart_dates'][0]),
            risk.get('chart_last_date', risk['chart_dates'][-1])), 8)
        if risk.get('chart_nifty_change_pct') is not None:
            line('Same chart dates: current holdings {:+.1f}% | Nifty 50 {:+.1f}%.'.format(
                risk['chart_portfolio_change_pct'], risk['chart_nifty_change_pct']),
                8, color=MUTED)
        draw_historical_chart(risk)
        subhead('STOCKS THAT MOVED TOGETHER')
        if risk.get('pairs'):
            for pair in risk['pairs'][:4]:
                line('{} / {} | daily-return correlation {:.2f}'.format(
                    pair['a'], pair['b'], pair['correlation']), 8.5)
        else:
            line('No pair reached correlation >=0.75 with sufficient daily variation.', 8.5)
        subhead('IMPORTANT INTERPRETATION')
        line('These are risk estimates for fixed current quantities, not realised P/L.', 8)
        line('Past results are not a forecast. Corporate actions can affect comparability.', 8)
        line('No BUY / SELL, asset allocation or risk tolerance has been assumed.', 8)
    # OPTIONAL COMPANY RESEARCH APPENDIX (one page for each held stock).
    # Full 8+ page standalone equity reports are delivered only on explicit
    # Telegram button tap, outside the private Doctor worker.
    by_symbol = {row['symbol']: row for row in holdings}
    for index, company in enumerate(companies):
        symbol = company['symbol']
        held_row = by_symbol[symbol]
        new_page('{:02d} / COMPANY RESEARCH: {}'.format(
            (5 if has_risk else 4)+holding_pages-1+index+1, symbol),
            'Completed-session technical facts and dated secondary research coverage.')
        company_top = y
        company_gap = 8
        company_width = (right - left - 2 * company_gap) / 3
        metric_card(left, company_top, company_width, 50, 'Current weight',
                    '{:.1f}%'.format(held_row['weight']), symbol, BLUE)
        metric_card(left + company_width + company_gap, company_top, company_width, 50,
                    'Unrealised P/L', '{:+,.0f}'.format(held_row['pnl']),
                    '{:+.1f}% against cost'.format(held_row['pnl_pct']),
                    GREEN if held_row['pnl'] >= 0 else RED)
        metric_card(left + 2 * (company_width + company_gap), company_top, company_width, 50,
                    'Last close', money(held_row['close']), company['date'], NAVY)
        y = company_top - 61
        line('Industry: {} | Cost basis {} | Current value {}'.format(
            company.get('industry') or 'Not verified', money(held_row['invested']),
            money(held_row['value'])), 8, leading=12)
        if company.get('status') == 'VERIFIED' and company.get('chart'):
            chart_top = y - 4
            panel(left, chart_top, right - left, 82,
                  'NORMALIZED PRICE PATH | VERIFIED COMPLETED CLOSES', BLUE)
            mini_price_chart(left + 10, chart_top - 29, right - left - 20, 54, company)
            y = chart_top - 94
        if company.get('status') != 'VERIFIED':
            subhead('TECHNICAL EVIDENCE UNAVAILABLE')
            line('Not enough independently verified completed candles for analysis.', 9)
        else:
            subhead('PRICE, TREND AND RISK')
            macd = company.get('macd_hist')
            line('20-session return: {:+.1f}% | RSI14: {:.1f} | MACD histogram: {}'.format(
                company['return20'], company['rsi14'],
                '{:+.3f}'.format(macd) if macd is not None else 'Unavailable'), 8.5)
            line('EMA20: {} | EMA50: {} | EMA200: {}'.format(
                money(company['ema20']) if company['ema20'] is not None else 'N/A',
                money(company['ema50']) if company['ema50'] is not None else 'N/A',
                money(company['ema200']) if company['ema200'] is not None else 'N/A'), 8.5)
            return60 = company.get('return60')
            line('5-session return: {:+.1f}% | 60-session return: {}'.format(
                company['return5'], '{:+.1f}%'.format(return60) if return60 is not None else 'Unavailable'), 8.5)
            line('{}-session close range: {} to {} | From peak: {:+.1f}%'.format(
                company['range_sessions'], money(company['year_close_low']),
                money(company['year_close_high']), company['drawdown_from_peak']), 8.5)
            line('60-session annualised volatility: {:.1f}%'.format(company['annual_vol_pct']), 8.5)
            atr = company.get('atr14_pct')
            volume = company.get('volume_ratio')
            line('ATR14: {} | Latest volume / previous 20-day mean: {}'.format(
                '{:.2f}% of price'.format(atr) if atr is not None else 'Unavailable',
                '{:.2f}x'.format(volume) if volume is not None else 'Unavailable'), 8.5)
            line('Avg buy {} | Individual EMA levels listed above.'.format(
                money(held_row['buy']).removesuffix('.00')), 8, color=MUTED)
        subhead('FUNDAMENTAL AND VALUATION FACTS')
        finance = company.get('financial') or {}
        if finance.get('status') == 'SECONDARY':
            line('Source: Screener.in (secondary); {} | FY: {}.'.format(
                finance.get('scope', 'unknown'), finance.get('annual_period','unknown')), 8)
            line('Retrieved UTC: {} | Annual figures and ratios are secondary.'.format(
                str(finance.get('retrieved_utc','unavailable'))[:24]), 8, color=MUTED)
            quarter = finance.get('latest_quarter')
            if quarter:
                line('Latest secondary quarter {} | Revenue Rs {:.2f} Cr | Profit Rs {:.2f} Cr'.format(
                    quarter['period'], quarter['revenue'], quarter['profit']), 8, leading=12)
                filing = finance.get('quarter_filing')
                if filing:
                    matched = filing['status'] == 'partial_match'
                    if matched:
                        line('Issuer filing match: quarterly revenue and profit (within Rs 0.55 Cr).',
                             8, True, 12)
                    else:
                        line('Issuer filing discrepancy: use the cited filing to review these secondary figures.',
                             8, True, 12, RED)
                    filing_label = 'NSE filing {} | {} | {} (open source)'.format(
                        filing['filed'], filing['scope'], filing['assurance'])
                    pdf.linkURL(filing['source_url'], (left, y - 2, left + 290, y + 8), relative=0)
                    line(filing_label, 8, leading=12, color=BLUE)
                else:
                    line('Issuer filing comparison unavailable for this quarter and reporting scope.',
                         8, leading=12, color=MUTED)
            metrics = (finance.get('metrics') or [])[:10]
            # Two balanced columns retain every printed figure without
            # overflowing the hard 10-page private-report envelope.
            for j in range(0, len(metrics), 2):
                first = metrics[j]
                text_fit(_financial_metric_label(first), left, y, 245, 7.8)
                if j + 1 < len(metrics):
                    second = metrics[j+1]
                    text_fit(_financial_metric_label(second), left+260, y, 245, 7.8)
                y -= 13
        else:
            line('Not verified: no usable dated comparable financial statement facts.', 8)
            line('P/E, sales, profit, margins, cash flow and debt are not guessed.', 8)
        window = company.get('return_window')
        # Page 3 gives two different buckets: qualified candidates AND
        # verified-but-not-qualified comparisons. Carry both into each dossier.
        peer_records = (list(peers.get('candidates') or []) +
                        list(peers.get('company_comparisons', peers.get('comparisons')) or []))
        matched_peers, used_symbols = [], set()
        for peer in peer_records:
            if (held_row.get('exchange') == 'BSE' or company.get('status') != 'VERIFIED'
                    or not isinstance(window, (tuple, list)) or len(window) != 21
                    or not isinstance(peer, dict) or peer.get('symbol') in used_symbols
                    or peer.get('symbol') == symbol
                    or peer.get('return_window') != window
                    or peer.get('date') != company.get('date')
                    or peer.get('industry') != company.get('industry')
                    or not isinstance(peer.get('return20'), (int, float))
                    or not math.isfinite(peer['return20'])):
                continue
            matched_peers.append(peer)
            used_symbols.add(peer['symbol'])
            if len(matched_peers) >= 2:
                break
        subhead('SAME-INDUSTRY MOMENTUM COMPARISON')
        if matched_peers:
            line('20-session return on identical 21 trading dates | {}: {:+.1f}%'.format(
                symbol, company['return20']), 8, bold=True, leading=12)
            for peer in matched_peers:
                score = peer.get('score')
                if isinstance(score, (int, float)) and math.isfinite(score):
                    provenance = 'Qualified moderate screen ({:.0f}/100)'.format(score)
                else:
                    provenance = 'Verified comparison; NOT qualified'
                line('{}: {:+.1f}% | Difference {:+.1f} pp | {}'.format(
                    peer['symbol'], peer['return20'],
                    peer['return20'] - company['return20'], provenance),
                    7.7, leading=12)
            line('Peer valuation and financial quality are unverified.',
                 8, color=MUTED, leading=12)
        else:
            line('No verified same-industry peer shares all 21 closing dates.', 8)
            line('Peer valuation and financial quality are unverified.', 8, color=MUTED)
        if company.get('status') != 'VERIFIED':
            subhead('EVIDENCE STATUS | HOLD / REVIEW')
            finance_status = 'Secondary only' if finance.get('status') == 'SECONDARY' else 'Missing'
            evidence_rows = [
                ('Completed OHLCV', 'Missing', 'Re-collect 60+ verified sessions'),
                ('Fundamentals', finance_status, 'Reconcile issuer filings'),
                ('Industry peer set', 'Missing', 'Confirm same-industry roster'),
                ('Corporate actions', 'Not checked', 'Review splits, bonuses and pledges'),
            ]
            y = evidence_matrix(left, y, right - left, evidence_rows,
                                headers=('EVIDENCE', 'STATUS', 'NEXT REVIEW'))
            subhead('RESEARCH ACTION')
            line('No quality or replacement conclusion is inferred from missing evidence.', 8)
            line('This holding remains in the portfolio until the evidence is independently verified.',
                 8, color=MUTED)
    if appendix:
        new_page('CURRENT AND PROPOSED ALLOCATION', 'Allocation uses the verified current value of the submitted holdings.')
        allocation_top = y
        allocation_gap = 8
        allocation_width = (right - left - 2 * allocation_gap) / 3
        allocation_status = 'Approved' if review['cash'] is not None else 'Unavailable'
        allocation_note = 'profile and session matched' if review['cash'] is not None else 'approved release required'
        metric_card(left, allocation_top, allocation_width, 54, 'Model status', allocation_status,
                    allocation_note, GREEN if review['cash'] is not None else RED)
        metric_card(left + allocation_width + allocation_gap, allocation_top, allocation_width, 54,
                    'Risk profile', '{}'.format(preferences[0]) if preferences else 'Not selected',
                    '{} month horizon'.format(preferences[1]) if preferences else 'submit a profile', BLUE)
        metric_card(left + 2 * (allocation_width + allocation_gap), allocation_top, allocation_width, 54,
                    'Holdings covered', str(len(holdings)), 'verified submitted positions', NAVY)
        y = allocation_top - 67
        if preferences:
            line(f'Selected profile: {preferences[0]} risk | {preferences[1]} months', 8)
        line(review["status"], 10, True)
        if not preferences:
            line('Submit Model medium 36 for a 36-month example. Risk choices: low, medium or high.', 8)
            line('Horizon choices: 6, 18, 36 or 60 months. A reviewed release is required.', 8)
        if review['cash'] is None:
            line('Decision gate: no proposed weights are shown until the approved research release is available.',
                 8, color=RED)
        subhead('CURRENT HOLDINGS AND ROSTER INDUSTRY')
        labels = (peers.get("held_industries") or {}) if peers.get("roster_verified") is True else {}
        for row in holdings:
            exchange = row.get("exchange", "NSE")
            label = labels.get(row["symbol"]) if exchange == "NSE" else None
            line(f'Current holding {exchange}:{row["symbol"]} | qty {row["qty"]:f} | '
                 f'{row["weight"]:.2f}% | {label or "Unclassified"}', 8, leading=13)
        subhead('BROAD SECTOR / NSE MACRO-ECONOMIC SECTOR')
        total = review["total"]
        allocation_sectors = sorted(((name, amount) for name, amount in review['sectors'].items() if amount),
                                    key=lambda item: (-item[1], item[0]))
        sector_panel_top = y
        sector_panel_width = (right - left - 10) / 2
        sector_origin = panel(left, sector_panel_top, sector_panel_width, 92,
                              'CURRENT EXPOSURE | WEIGHTED BY VALUE', NAVY)
        sector_bars(left + 10, sector_origin, sector_panel_width - 20, 54, allocation_sectors[:4])
        y = sector_panel_top - 105
        for sector in sorted(review["sectors"].keys() | review["targets"].keys()):
            current_amount = review["sectors"].get(sector, 0)
            current = 100 * current_amount / total
            value = f'{sector} | current {current:.2f}% ({money(current_amount)})'
            if review["cash"] is not None:
                target_amount = review["targets"].get(sector, 0)
                value += f' | proposed {100 * target_amount / total:.2f}% ({money(target_amount)})'
            line(value, 8, leading=12)
        line(f'Current total: {money(total)} (100.00%).', 8, True, leading=13)
        if review["cash"] is not None:
            line(f'Modeled cash {money(review["cash"])} ({100 * review["cash"] / total:.2f}%). '
                 f'Positions plus cash: {money(total)}.', 9, True)
        line('Current weights cover submitted holdings. Holding amounts rounded to paise (half up).', 8)
        if peers.get("roster_observed"):
            line('Nifty 500 roster retrieved ' + peers["roster_observed"] + ' | ' + peers["roster_url"], 7)
        line('Broad grouping: NSE Indices Industry Classification Structure, July 2023. '
             'An unmatched holding remains in the unknown bucket.', 8)
        if review['cash'] is None:
            gate_x = left + sector_panel_width + 10
            gate_y = panel(gate_x, sector_panel_top, sector_panel_width, 92, 'MODEL RELEASE GATE', NAVY)
            for j, (label, status) in enumerate((
                    ('Approved research', 'Missing'),
                    ('Risk preference', 'Captured' if preferences else 'Missing'),
                    ('Proposed weights', 'Withheld'))):
                text_fit(label, gate_x+12, gate_y-18*j, 125, 8, True, INK)
                text_fit(status, gate_x+144, gate_y-18*j, 90, 8, True,
                         GREEN if status == 'Captured' else RED)
        for start in range(0, len(model_keys), 15):
            new_page('ILLUSTRATIVE REBALANCING', review["status"])
            rebalance_top = y
            rebalance_gap = 8
            rebalance_width = (right - left - 2 * rebalance_gap) / 3
            metric_card(left, rebalance_top, rebalance_width, 54, 'Current positions',
                        str(len(review['stocks'])), 'submitted holdings', NAVY)
            metric_card(left + rebalance_width + rebalance_gap, rebalance_top, rebalance_width, 54,
                        'Model positions', str(len(review['proposed'])), 'approved targets', BLUE)
            metric_card(left + 2 * (rebalance_width + rebalance_gap), rebalance_top, rebalance_width, 54,
                        'Modeled cash', money(review['cash']), 'held outside equities', GREEN)
            y = rebalance_top - 68
            subhead('TARGET CHANGES | IMPLEMENTATION VIEW')
            line('Model prices use the approved completed session. Costs, brokerage, slippage and taxes are excluded.', 8)
            for key in model_keys[start:start+15]:
                qty, value, close = review["stocks"].get(key, (0, 0, 0))
                target, amount, price = review["proposed"].get(key, (0, 0, close))
                line(f'{key[0]}:{key[1]}  |  current {100*value/total:.2f}%  |  proposed {100*amount/total:.2f}%'
                     f'  |  target {target} shares / {money(amount)}', 8.5, True, leading=13)
                line(f'Illustrative change {target-qty:+f} shares at {money(price)}'
                     f'  |  amount {money(amount-value)}', 8, leading=17)
            line('Illustration only. No automatic orders.', 8)
            if len(model_keys) <= 6:
                subhead('IMPLEMENTATION CHECKS')
                implementation_rows = [
                    ('Price session', 'Verified', 'Use only the approved completed close'),
                    ('Target shares', 'Illustrative', 'Recheck lots, taxes and brokerage'),
                    ('Cash treatment', 'Modeled', 'Keep cash outside equity targets'),
                    ('Suitability', 'Not assessed', 'Confirm risk tolerance independently'),
                ]
                y = evidence_matrix(left, y, right - left, implementation_rows,
                                    headers=('CHECK', 'STATUS', 'IMPLEMENTATION NOTE'), row_height=20)
                subhead('MODEL LIMITS')
                line('This page is a research illustration, not a trade instruction or suitability assessment.',
                     8, color=MUTED)
    footer()
    pdf.save()
    data = out.getvalue()
    if not (1000 <= len(data) <= max_bytes and data.startswith(b'%PDF-')):
        raise ValueError('invalid_portfolio_pdf')
    return data
