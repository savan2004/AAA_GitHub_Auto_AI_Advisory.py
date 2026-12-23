"""
chart_integration.py — Integration bridge for gen_smart_stock_chart.py
Fixes in this version:
  1. self._period used before assigned — now passed directly in cmd build
  2. period arg correctly forwarded to subprocess
  3. send_to_telegram accepts period arg
  4. Telegram caption capped at 1020 chars
  5. Fallback message sends proper text on failure
"""

import os, sys, subprocess, logging, time, html, re
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

CHART_SCRIPT     = "gen_smart_stock_chart.py"
CHART_OUTPUT_DIR = "output"
CHART_CACHE_TTL  = 3600   # 1 hour per symbol


def _safe_chart_failure_message(diagnostic: Optional[str]) -> str:
    """Map internal chart diagnostics to a small, safe Telegram message set."""
    value = str(diagnostic or "").strip().lower()
    if "no confirmed smart chart" in value:
        return (
            "⚠️ <b>No confirmed Smart Chart available</b> for the current "
            "completed session. A verified qualifying setup is required; "
            "if none exists, no chart will be published. Try again after the EOD scan."
        )
    if "timed out" in value or "timeout" in value:
        return "⚠️ Chart generation timed out. Please try again shortly."
    if "identity, session or score" in value:
        return "⚠️ Chart verification failed. No chart was published."
    if "metadata" in value or "output" in value or "png" in value:
        return "⚠️ Chart output could not be verified. No chart was published."
    return "⚠️ Chart temporarily unavailable. Please try again shortly."


class ChartGenerator:

    def __init__(self, script_path=CHART_SCRIPT, output_dir=CHART_OUTPUT_DIR):
        self.script_path = script_path
        self.output_dir  = output_dir
        self.cache       = {}
        os.makedirs(output_dir, exist_ok=True)

    def generate(
        self,
        symbol:       Optional[str] = None,
        company_name: Optional[str] = None,
        period:       Optional[str] = None,
    ) -> Tuple[bool, str, Optional[str]]:
        """
        Returns (success, meta_text, png_path).
        period: one of 1mo/3mo/6mo/1y/2y — forwarded to subprocess.
        """
        # ── Cache check ───────────────────────────────────────────────────────
        cache_key = None
        if symbol:
            # Cross-session reuse could serve yesterday's pre-close PNG for up
            # to an hour after a new completed EOD becomes available.
            from market_breadth import expected_completed_session
            cache_key = "|".join((symbol.upper(), period or "6mo",
                                  str(expected_completed_session())))
            cached = self.cache.get(cache_key)
            if (cached and os.path.isfile(cached["path"]) and
                    time.time() - cached["ts"] < CHART_CACHE_TTL):
                logger.info(f"[Chart] Cache hit: {cache_key}")
                return True, cached["meta"], cached["path"]

        if not symbol:
            # The automatic Chart button must always respond promptly.
            # Read the actual pre-generated, hash-verified completed EOD PNG.
            from market_breadth import expected_completed_session
            from smart_chart_snapshot import load_verified_daily_chart
            expected_session = str(expected_completed_session())
            day_key = "__verified_daily__" + expected_session
            cached_day = self.cache.get(day_key)
            if (cached_day is not None and os.path.exists(cached_day["path"])):
                return True, cached_day["meta"], cached_day["path"]
            stored = load_verified_daily_chart(expected_session, self.output_dir)
            if stored is not None:
                meta_text, png_path = stored
                self.cache[day_key] = {
                    "ts": time.time(), "meta": meta_text, "path": png_path
                }
                logger.info("[Chart] MSK_SMART_CHART_VERIFIED_SNAPSHOT session=%s", expected_session)
                return True, meta_text, png_path
            logger.warning("[Chart] MSK_SMART_CHART_SNAPSHOT_NOT_READY session=%s",
                           expected_session)
            return (False,
                    "⚠️ <b>No confirmed Smart Chart available</b> for the current "
                    "completed session. A verified 12+/20 breakout or bullish trend "
                    "confirmation is required. If the market has no qualifying "
                    "setup, no chart will be published. Try again after the EOD scan.",
                    None)

        try:
            # ── Build subprocess command ──────────────────────────────────────
            # FIX: period passed directly here — no self._period needed
            script_abs = os.path.abspath(self.script_path)
            cmd = [sys.executable, script_abs]
            if symbol:
                cmd.extend([symbol, company_name or symbol])
                if period and period in {"1mo","3mo","6mo","1y","2y"}:
                    cmd.append(period)

            cwd = os.path.dirname(script_abs)
            logger.info(f"[Chart] Running: {' '.join(cmd[-3:])} cwd={cwd}")

            result = subprocess.run(
                cmd,
                capture_output=True,
                timeout=60,   # Fix 11: reduced from 90s (Render web timeout ~30s, but chart runs in bg)
                text=True,
                cwd=cwd,
            )

            stdout = result.stdout.strip()
            stderr = result.stderr.strip()

            if result.returncode != 0:
                # Provider stdout/stderr may contain signed URLs or credentials.
                # Do not include it in Telegram text or application logs.
                logger.error("[Chart] Subprocess failed (return_code=%s)",
                             result.returncode)
                return False, "Chart subprocess failed.", None

            # ── Parse and validate one versioned, current-session result ──────
            from msk_chart_release import rounded_levels
            from pathlib import Path
            from PIL import Image
            outputs = [line.split(":", 1)[1].strip() for line in stdout.splitlines()
                       if line.startswith("OUTPUT:")]
            records = [line.split(":", 1)[1].strip() for line in stdout.splitlines()
                       if line.startswith("META:")]
            if len(outputs) != 1 or len(records) != 1:
                return False, "Chart output or metadata missing or ambiguous.", None
            parts = records[0].split("|")
            if len(parts) != 9:
                return False, "Chart metadata invalid.", None
            sym, name, signal, score, ltp, sl, t1, t2, scope = parts
            expected = str(expected_completed_session())
            if (sym.upper() != symbol.upper() or scope != f"EOD {expected}; Chart V8"
                    or not re.fullmatch(r"[+-]?\d{1,2}/20", score)
                    or abs(int(score.split("/")[0])) > 20):
                return False, "Chart identity, session or score not verified.", None
            levels = rounded_levels(signal, ltp, sl, t1, t2)
            meta_text = (
                f"<b>{html.escape(sym)} — {html.escape(name)}</b>\n"
                f"Technical score: <b>{html.escape(signal if levels else 'OBSERVATION ONLY')}</b>  {html.escape(score)}\n"
                f"Reference close: ₹{html.escape(ltp)} | {html.escape(scope)}\n"
            )
            if levels:
                _, _, second, rr1, rr2 = levels
                meta_text += f"SL: ₹{html.escape(sl)} | T1: ₹{html.escape(t1)} (1:{rr1:.1f})"
                meta_text += (f" | T2: ₹{html.escape(t2)} (1:{rr2:.1f}; conditional)"
                              if second is not None else " | T2: unavailable")
            else:
                meta_text += "No-Trade Zone — no verified chart levels"
            path = (Path(cwd) / outputs[0]).resolve()
            if (path.parent != (Path(cwd) / "output").resolve()
                    or not path.is_file() or not 25000 <= path.stat().st_size <= 8*1024*1024):
                return False, "Chart PNG missing or invalid.", None
            with Image.open(path) as checked:
                if checked.format != "PNG" or not (800 <= checked.width <= 8000 and 500 <= checked.height <= 5000):
                    return False, "Chart PNG dimensions invalid.", None
                checked.verify()
            png_path = str(path)

            # ── Cache ─────────────────────────────────────────────────────────
            if cache_key:
                self.cache[cache_key] = {
                    "path": png_path,
                    "meta": meta_text,
                    "ts":   time.time(),
                }

            logger.info(f"[Chart] OK: {png_path}")
            return True, meta_text, png_path

        except subprocess.TimeoutExpired:
            logger.error("[Chart] Timeout >90s")
            return False, "Chart timed out (>90s). Try again or use /chart SYMBOL for a single stock.", None
        except FileNotFoundError as exc:
            logger.error("[Chart] Script unavailable (error_type=%s)",
                         type(exc).__name__)
            return False, "Chart script unavailable.", None
        except Exception as exc:
            logger.error("[Chart] Unexpected failure (error_type=%s)",
                         type(exc).__name__)
            return False, "Chart generation failed.", None

    def send_to_telegram(
        self,
        bot,
        chat_id:      int,
        symbol:       Optional[str] = None,
        company_name: Optional[str] = None,
        period:       Optional[str] = None,
    ):
        """Generate chart and send to Telegram. Run inside executor."""
        success, meta_text, png_path = self.generate(symbol, company_name, period)

        try:
            if success and png_path and os.path.exists(png_path):
                with open(png_path, "rb") as f:
                    caption = f"📈 Technical Analysis\n\n{meta_text}"
                    # Telegram hard limit = 1024 chars
                    if len(caption) > 1020:
                        caption = caption[:1017] + "…"
                    bot.send_photo(
                        chat_id, f,
                        caption=caption,
                        parse_mode="HTML",
                    )
            else:
                # Treat every failure result as untrusted: generator diagnostics
                # may contain provider URLs, tokens, filesystem paths or headers.
                msg = _safe_chart_failure_message(meta_text)
                bot.send_message(chat_id, msg, parse_mode="HTML")
        except Exception as exc:
            logger.error("[Chart] Telegram delivery failed (error_type=%s)",
                         type(exc).__name__)
            try:
                bot.send_message(chat_id, "⚠️ Could not send chart. Please try again.")
            except Exception:
                pass


# ── Singleton ──────────────────────────────────────────────────────────────────
_chart_gen: Optional[ChartGenerator] = None

def get_chart_generator() -> ChartGenerator:
    global _chart_gen
    if _chart_gen is None:
        _chart_gen = ChartGenerator()
        logger.info("[Chart] Generator initialized")
    return _chart_gen
