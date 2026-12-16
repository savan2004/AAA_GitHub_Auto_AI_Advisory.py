"""MSK nightly full-index equity evidence ledger (no Telegram, no auto-BUY).

Each constituent is examined, and each failure is preserved separately. Uses
official NSE memberships, existing free price/fundamental collectors, a durable
PostgreSQL DB in production, or SQLite for tests/offline development. Never
requires a paid LLM; never turns preliminary figures into validated Top 5.

Usage (IST): python -m overnight_index_reports run --profile all
             python -m overnight_index_reports finalize --profile all
             python -m overnight_index_reports status --profile moderate
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import logging
import math
import os
import re
import sqlite3
import time
from collections import Counter
from datetime import date, datetime, time as clock_time, timedelta, timezone
from pathlib import Path

from index_constituents import INDEXES, get_index_universe, IST

LOG = logging.getLogger(__name__)
PROFILES = tuple(INDEXES)
PRICE_REQUIRED = 0.90
MAX_REPORT_CHARS = 3900
LIMITS = {"conservative": 8.0, "moderate": 11.0, "aggressive": 12.0}
TBL_ROWS = "msk_index_evidence_v1"
TBL_REPORTS = "msk_index_reports_v1"
TBL_MEMBERSHIP = "msk_index_membership_v1"
# NSE's 2026 HEG demerger includes a zero-priced, non-tradable dummy.
# Keep its official membership record, but never request a market candle or
# rate it as a tradeable company. No fabricated substitute symbol or price.
NONTRADABLE_INDEX_PLACEHOLDERS = frozenset({"DUMMYHEG"})


def _clean(value):
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if hasattr(value, "item"):
        return _clean(value.item())
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _json(value):
    return json.dumps(_clean(value), ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"), sort_keys=True)


def _session(value=None, *, now=None, scheduled_time=None):
    if value:
        return date.fromisoformat(str(value))
    from portfolio_doctor_live import expected_doctor_session

    now = now or datetime.now(IST)
    now = now.astimezone(IST) if now.tzinfo else now.replace(tzinfo=IST)
    if scheduled_time:
        created_at = os.environ.get("MSK_SCHEDULED_RUN_CREATED_AT")
        clock = clock_time.fromisoformat(scheduled_time)
        if created_at:
            created = datetime.fromisoformat(created_at)
            if created.tzinfo is None or created > now:
                raise ValueError("invalid scheduled run creation timestamp")
            created = created.astimezone(IST)
            slot = datetime.combine(created.date(), clock, tzinfo=IST)
            # GitHub can create runs hours away from the nominal cron slot.
            # Match across the date boundary using the original creation time,
            # which is stable when a job is delayed or rerun.
            slot = min((slot - timedelta(days=1), slot, slot + timedelta(days=1)),
                       key=lambda candidate: abs(created - candidate))
            session = expected_doctor_session(slot)
            if session > expected_doctor_session(now):
                raise ValueError("scheduled NSE session has not completed")
            return session
        # Legacy manual invocation has no immutable trigger timestamp.
        slot = datetime.combine(now.date(), clock, tzinfo=IST)
        now = slot - timedelta(days=1) if slot > now else slot
    return expected_doctor_session(now)


class EvidenceStore:
    """Small, auditable persistence API. Neon optional but required for cron.

    No fallback to /tmp in production: a Render restart would lose reports.
    SQL queries use parameters; symbols and source text are never SQL strings.
    """
    def __init__(self, url=None):
        self.url = url if url is not None else os.environ.get("MSK_INDEX_DATABASE_URL", "")
        if not self.url:
            raise RuntimeError("MSK_INDEX_DATABASE_URL missing: no durable overnight database")
        self.pg = self.url.startswith(("postgresql://", "postgres://"))
        if self.pg:
            import psycopg
            # Neon can briefly suspend/replace a compute. Retry only transient
            # connection failures; bad credentials/DB names must fail closed.
            self.db = None
            for attempt in range(1, 4):
                try:
                    self.db = psycopg.connect(self.url, connect_timeout=8)
                    self.prepare()
                    if attempt > 1:
                        LOG.info("MSK_INDEX_DB_RECOVERED attempt=%d/3", attempt)
                    break
                except psycopg.OperationalError as exc:
                    if self.db is not None:
                        try:
                            self.db.close()
                        except Exception:
                            pass
                        self.db = None
                    sqlstate = getattr(exc, "sqlstate", None)
                    permanent = sqlstate in ("28P01", "28000", "3D000")
                    LOG.warning(
                        "MSK_INDEX_DB_CONNECTION_FAILED attempt=%d/3 "
                        "type=%s sqlstate=%s permanent=%s",
                        attempt, type(exc).__name__, sqlstate or "unknown",
                        permanent,
                    )
                    if permanent or attempt == 3:
                        raise
                    time.sleep(0.4 * (2 ** (attempt - 1)))
        elif self.url.startswith("sqlite:///"):
            self.db = sqlite3.connect(self.url[10:], timeout=25)
            self.prepare()
        else:
            LOG.error("MSK_INDEX_DB_CONFIG_INVALID full PostgreSQL URL required")
            raise ValueError(
                "MSK_INDEX_DATABASE_URL must be a full postgres:// or "
                "postgresql:// URI (database name alone is invalid)"
            )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    def _execute(self, sql, args=()):
        # Same prepared SQL on two database adapters.
        return self.db.execute(sql.replace("?", "%s") if self.pg else sql, args)

    def prepare(self):
        self._execute(f"""CREATE TABLE IF NOT EXISTS {TBL_ROWS} (
            trade_date TEXT NOT NULL, profile TEXT NOT NULL, symbol TEXT NOT NULL,
            data TEXT NOT NULL, updated_utc TEXT NOT NULL,
            PRIMARY KEY(trade_date,profile,symbol))""")
        self._execute(f"""CREATE TABLE IF NOT EXISTS {TBL_REPORTS} (
            trade_date TEXT NOT NULL, profile TEXT NOT NULL,
            state TEXT NOT NULL, data TEXT NOT NULL, rendered TEXT NOT NULL,
            updated_utc TEXT NOT NULL,
            PRIMARY KEY(trade_date,profile))""")
        self.db.commit()

    def session_membership(self, day, profile):
        if self.pg:
            exists = self._execute("SELECT to_regclass(?)", (TBL_MEMBERSHIP,)).fetchone()[0]
        else:
            exists = self._execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (TBL_MEMBERSHIP,)).fetchone()
        if not exists:
            return None
        row = self._execute(
            f"SELECT data FROM {TBL_MEMBERSHIP} WHERE trade_date=? AND profile=?",
            (str(day), profile)).fetchone()
        return json.loads(row[0]) if row else None

    def save_session_membership(self, day, profile, value):
        if self.pg:
            # Different categories can reach first use concurrently.
            self._execute("SELECT pg_advisory_xact_lock(hashtext(?))", (TBL_MEMBERSHIP,))
        self._execute(f"""CREATE TABLE IF NOT EXISTS {TBL_MEMBERSHIP} (
            trade_date TEXT NOT NULL, profile TEXT NOT NULL, data TEXT NOT NULL,
            PRIMARY KEY(trade_date,profile))""")
        self._execute(f"""INSERT INTO {TBL_MEMBERSHIP} (trade_date,profile,data)
            VALUES(?,?,?) ON CONFLICT (trade_date,profile) DO NOTHING""",
            (str(day), profile, _json(value)))
        self.db.commit()

    def row(self, day, profile, sym):
        got = self._execute(f"SELECT data FROM {TBL_ROWS} WHERE trade_date=? AND profile=? AND symbol=?",
                            (str(day), profile, sym)).fetchone()
        return json.loads(got[0]) if got else None

    def write_row(self, day, profile, sym, value):
        self._execute(f"""INSERT INTO {TBL_ROWS}
            (trade_date,profile,symbol,data,updated_utc) VALUES(?,?,?,?,?)
            ON CONFLICT (trade_date,profile,symbol) DO UPDATE
            SET data=excluded.data,updated_utc=excluded.updated_utc""",
            (str(day),profile,sym,_json(value),datetime.now(timezone.utc).isoformat()))
        self.db.commit()

    def rows(self, day, profile):
        return {sym: json.loads(raw) for sym, raw in self._execute(
            f"SELECT symbol,data FROM {TBL_ROWS} WHERE trade_date=? AND profile=?",
            (str(day), profile)).fetchall()}

    def save_report(self, day, profile, state, data, rendered):
        self._execute(f"""INSERT INTO {TBL_REPORTS}
            (trade_date,profile,state,data,rendered,updated_utc) VALUES(?,?,?,?,?,?)
            ON CONFLICT (trade_date,profile) DO UPDATE
            SET state=excluded.state,data=excluded.data,rendered=excluded.rendered,
                updated_utc=excluded.updated_utc""",
            (str(day),profile,state,_json(data),rendered,
             datetime.now(timezone.utc).isoformat()))
        self.db.commit()

    def get_report(self, profile, day=None):
        if day:
            query=f"SELECT trade_date,state,data,rendered FROM {TBL_REPORTS} WHERE profile=? AND trade_date=?"
            params=(profile,str(day))
        else:
            query=(f"SELECT trade_date,state,data,rendered FROM {TBL_REPORTS} "
                   "WHERE profile=? ORDER BY trade_date DESC LIMIT 1")
            params=(profile,)
        record=self._execute(query,params).fetchone()
        return dict(day=record[0],state=record[1],stats=json.loads(record[2]),
                    text=record[3]) if record else None


def _fresh(row, session):
    return bool(row and row.get("asof")==str(session))


def _member_hash(universe):
    return hashlib.sha256(",".join(sorted(universe["symbols"])).encode()).hexdigest()[:16]


def _session_universe(profile, store, session):
    # Freeze a verified roster for the exact session across worker restarts.
    from index_constituents import validate_membership_snapshot

    saved = store.session_membership(session, profile)
    if saved is not None:
        return validate_membership_snapshot(saved, profile, session)
    universe = get_index_universe(profile)
    if universe.get("stale"):
        raise RuntimeError("stale NSE membership cannot produce an exact-session report")
    captured = datetime.now(IST)
    if not universe.get("cached") and captured.date() == session and universe.get("source_urls"):
        value = dict(universe, symbols=list(universe["symbols"]),
                     captured_at=captured.isoformat())
        validate_membership_snapshot(value, profile, session)
        store.save_session_membership(session, profile, value)
        return validate_membership_snapshot(store.session_membership(session, profile), profile, session)
    return universe


def collect_profile(profile, store, session=None, *, batch_size=20,
                    delay_s=0.8, max_seconds=4.5 * 3600):
    """Attempt the FULL official index, always checkpointing each symbol.

    Idempotent reruns skip fresh completed work and retry missing price bars.
    Financials are fetched at least once for EVERY member, not top 28 only.
    """
    if profile not in INDEXES:
        raise ValueError("Unknown index profile")
    from overnight_index_sources import collect_completed_index_histories
    from top5_company_ratings import fetch_company_evidence
    from top5_technical_ratings import technical_candidate

    session = _session(session)
    started=time.monotonic()
    universe=_session_universe(profile, store, session)
    symbols=tuple(universe["symbols"])
    identity=_member_hash(universe)
    saved=store.rows(session,profile)
    # Recover only missing histories with the proven Smart Chart route.
    # Financial review and trade qualification remain separate.
    pending_price=[s for s in symbols
                   if s not in NONTRADABLE_INDEX_PLACEHOLDERS and
                   (not _fresh(saved.get(s,{}).get("technical"),session)
                    or saved.get(s,{}).get("membership_hash")!=identity)]
    prices=collect_completed_index_histories(
        pending_price,session,batch_size=batch_size,
        max_seconds=min(240,max_seconds)) if pending_price else {}
    if not isinstance(prices,dict):
        prices={}
    examined=0
    for sym in symbols:
        old=saved.get(sym,{})
        if time.monotonic()-started >= max_seconds:
            LOG.warning("%s budget exhausted after %s; will resume",profile,examined)
            break
        fresh_member=(old.get("membership_hash")==identity)
        need_price=not fresh_member or not _fresh(old.get("technical"),session)
        need_fund=not fresh_member or not old.get("fund_attempted")
        # Rerun unverified providers once more on an overnight retry, bounded.
        # A previously missing Telegram-only configuration caused two
        # provider-unavailable attempts before the finance-only worker fix.
        # Allow one bounded recovery, never unlimited API retries.
        need_fund |= bool(old.get("fund_status")=="UNVERIFIED" and
                          int(old.get("fund_attempts",0))<3)
        if not need_price and not need_fund:
            examined+=1
            continue
        row=dict(old if fresh_member else {})
        row.update(symbol=sym,industry=universe["industries"].get(sym,"Unclassified"),
                   membership_hash=identity,index_source=universe["source"],
                   trade_date=str(session),price_checked=True)
        if sym in NONTRADABLE_INDEX_PLACEHOLDERS:
            row.update(technical=None, price_source="unavailable",
                       price_reason="official_nse_nonstradable_placeholder",
                       fund_attempted=True, fund_status="REJECTED",
                       fundamental={"fund_score":None,
                                    "fund_reason":"nonstradable_index_placeholder",
                                    "fund_source":"Official NSE membership"},
                       collected_utc=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
            store.write_row(session,profile,sym,row)
            examined+=1
            continue
        if need_price:
            frame=prices.get(sym)
            candidate_now=datetime.combine(session,datetime.min.time(),tzinfo=IST).replace(hour=16)
            tech=None
            if frame is not None and not frame.empty:
                try:
                    tech=technical_candidate(sym,frame,profile,candidate_now)
                except (TypeError,ValueError,KeyError,AttributeError):
                    tech=None
            source=(frame.attrs.get("history_source","Yahoo raw OHLCV")
                    if frame is not None and isinstance(getattr(frame,"attrs",None),dict)
                    else "Yahoo raw OHLCV")
            # The collector validates history separately from the technical
            # score. A valid history may still fail liquidity or scoring.
            if frame is not None and not frame.empty:
                row["history_asof"]=str(session)
                row["history_bars"]=len(frame) if hasattr(frame,"__len__") else None
            else:
                row["history_asof"]=None
                row["history_bars"]=None
            # Retry keyless bhavcopy after the nightly publication window.
            # No routine retries for already-fresh Yahoo prices.
            if (not _fresh(tech,session) and
                os.getenv("MSK_INDEX_TEJ_FALLBACK","0")=="1"):
                from overnight_index_sources import fetch_tej_history
                alternate=fetch_tej_history(sym,session)
                if alternate is not None:
                    try:
                        recovered=technical_candidate(sym,alternate,profile,candidate_now)
                        if _fresh(recovered,session):
                            tech=recovered
                            source="TejHQ / NSE bhavcopy (raw EOD)"
                            row["history_asof"]=str(session)
                            row["history_bars"]=len(alternate) if hasattr(alternate,"__len__") else None
                    except (TypeError,ValueError,KeyError,AttributeError):
                        pass
            if _fresh(tech,session):
                row["technical"]=_clean(tech)
                row["price_reason"]="ok"
                row["price_source"]=source
            else:
                row["technical"]=None
                row["price_reason"]=("stale_candle_"+str((tech or {}).get("asof"))
                                     if tech else "missing_or_rejected_ohlcv")
                row["price_source"]="unavailable"
        if need_fund:
            row["fund_attempted"]=True
            row["fund_attempts"]=int(row.get("fund_attempts",0))+1
            try:
                f=fetch_company_evidence(sym,row["industry"],profile,session)
                if not isinstance(f,dict):
                    raise ValueError("invalid_fundamental_payload")
                row["fundamental"]=_clean(f)
                row["fund_status"]=f.get("fund_status","UNVERIFIED")
                if row["fund_status"] not in (
                      "VALIDATED","PRELIMINARY","REJECTED","UNVERIFIED"):
                    row["fund_status"]="UNVERIFIED"
            except Exception as e:
                row["fundamental"]={}
                row["fund_status"]="UNVERIFIED"
                row["fundamental_error"]=type(e).__name__
        row["collected_utc"]=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        store.write_row(session,profile,sym,row)
        examined+=1
        if delay_s and need_fund:
            time.sleep(delay_s)
    current=store.rows(session,profile)
    history_count=sum(
        current.get(sym,{}).get("membership_hash")==identity and
        (current.get(sym,{}).get("history_asof")==str(session) or
         _fresh(current.get(sym,{}).get("technical"),session))
        for sym in symbols)
    return dict(profile=profile,session=str(session),
                expected=len(symbols),examined=examined,member_hash=identity,
                history_verified=history_count,
                elapsed_s=round(time.monotonic()-started,1))


def render_snapshot(profile, universe, records, session):
    """Build a READY-only verified research report. No provisional Top 5."""
    symbols=tuple(universe["symbols"])
    total=len(symbols)
    identity=_member_hash(universe)
    rows=[records.get(s) for s in symbols]
    reviewed=sum(bool(r and r.get("fund_attempted") and
                    r.get("membership_hash")==identity) for r in rows)
    complete=sum(bool(r and r.get("membership_hash")==identity and
                      r.get("technical") and _fresh(r.get("technical"),session))
                 for r in rows)
    verified=sum(bool(r and r.get("membership_hash")==identity and
                      r.get("fund_status")=="VALIDATED") for r in rows)
    provisional=sum(bool(r and r.get("membership_hash")==identity and
                         r.get("fund_status")=="PRELIMINARY") for r in rows)
    missing=[s for s,r in zip(symbols,rows)
             if not r or not r.get("fund_attempted")]
    stale=[s for s,r in zip(symbols,rows)
           if not r or not _fresh(r.get("technical"),session)]
    counts=Counter((r or {}).get("fund_status","NOT_ATTEMPTED") for r in rows)
    full_review=bool(total and reviewed==total)
    quote_coverage=complete/total if total else 0.0
    publishable=bool(full_review and quote_coverage>=PRICE_REQUIRED and
                     not universe.get("stale"))
    evaluated=[]
    if publishable:
        for r in rows:
            if (not r or r.get("membership_hash")!=identity or
                r.get("fund_status")!="VALIDATED" or
                not _fresh(r.get("technical"),session)):
                continue
            t=r["technical"]
            if t.get("risk_pct",float("inf"))>LIMITS[profile]:
                continue
            if t.get("signal")!="CONDITIONAL BUY":
                continue
            f=r.get("fundamental") or {}
            if f.get("fund_score") is None:
                continue
            evaluated.append(dict(t,sector=r.get("industry","Unclassified"),
                                  fundamentals=f,overall=.6*f["fund_score"]+
                                  .4*t["tech_score"]))
    selected=[];sectors=Counter()
    for row in sorted(evaluated,key=lambda x:(-x["overall"],-x["tech_score"],x["sym"])):
        sector=row["sector"]
        if sectors[sector]>=2:
            continue
        sectors[sector]+=1;selected.append(row)
        if len(selected)==5:
            break
    # A complete index audit is not the same as a publishable Top 5.
    # Smallcap READY must include at least one independently qualified setup.
    # Do not lower any fundamental, risk, or technical trading gate.
    state=("READY" if publishable and (profile!="aggressive" or selected)
           else "NO_CANDIDATES" if publishable and profile=="aggressive"
           else "PARTIAL")
    lines=[
        f"📊 <b>{html.escape(universe['cap'].upper())} | {html.escape(universe['name'])}</b>",
        f"📅 NSE completed session: <b>{session}</b> | Prepared overnight",
        f"🏛 Membership: {html.escape(universe['source'])} ({total} constituents)",
        f"🔍 Fundamental reviews attempted: <b>{reviewed}/{total}</b> ({reviewed/max(1,total):.1%})",
        f"📈 Fresh daily-chart analysis: <b>{complete}/{total}</b> ({quote_coverage:.1%})",
        f"🧾 Rule-complete evidence: <b>{verified}/{total}</b> | Provisional {provisional}",
        "📑 Issuer filing independently audited: <b>NOT CLAIMED</b>",
        # Distinguish completed research collection from an actionable entry.
        # Internal READY means verified *processing*, not a BUY recommendation.
        f"🧭 Data review: <b>{'COMPLETE' if publishable else 'INCOMPLETE'}</b>",
        f"🎯 Entry setups: <b>{len(selected)}/5 CONFIRMED</b>" if selected else
        "🎯 Entry setups: <b>0/5 — NO ENTRY CONFIRMED</b>",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    if not publishable:
        lines.append("🛑 Top 5 WITHHELD: incomplete index-wide review, price coverage,"
                     " or stale membership. No forced recommendations.")
        if missing:lines.append(f"⚠️ Not reviewed: {len(missing)} ({', '.join(missing[:7])})")
        if stale:lines.append(f"⚠️ Missing/stale EOD: {len(stale)} ({', '.join(stale[:7])})")
    elif not selected:
        lines.append("🛑 No fully rule-validated conditional setups. No Top 5 issued.")
        qualified=[r for r in rows if r and
                   r.get("membership_hash")==identity and
                   r.get("fund_status")=="VALIDATED" and
                   _fresh(r.get("technical"),session)]
        waits=sum(r["technical"].get("signal")=="WAIT" for r in qualified)
        if qualified and waits==len(qualified):
            lines.append(f"🧭 All {len(qualified)} financially rule-qualified stocks currently show WAIT. No entry confirmed.")
        elif qualified:
            lines.append(f"🧭 {waits}/{len(qualified)} qualified stocks show WAIT.")
        elif not verified:
            lines.append("⚠️ No companies passed the full fundamental rules.")
        # A separate research-only watchlist makes the product useful without
        # silently weakening breakout, volume, position risk, or issuer gates.
        # Live-bar entry still requires a fresh independent signal and risk check.
        watch=sorted(
            (r for r in qualified if r["technical"].get("signal")=="WAIT"
             and isinstance(r["technical"].get("tech_score"),(int,float))
             and math.isfinite(r["technical"]["tech_score"])
             and r["technical"].get("tech_score",0)>=70
             and isinstance(r["technical"].get("risk_pct"),(int,float))
             and math.isfinite(r["technical"]["risk_pct"])
             and 0<r["technical"]["risk_pct"]<=LIMITS[profile]),
            key=lambda r:(-r["technical"]["tech_score"],r["symbol"]))[:3]
        if watch:
            lines.append("👀 <b>RESEARCH WATCHLIST ONLY — NOT BUY SIGNALS</b>")
            for r in watch:
                t=r["technical"]
                risk=t.get("risk_pct")
                risk_text=(f"{risk:.1f}%" if isinstance(risk,(int,float)) and
                           math.isfinite(risk) else "unverified")
                reasons=t.get("signal_reasons") or []
                reason=(", ".join(str(x).replace("_"," ") for x in reasons[:2])
                        if reasons else "breakout / risk confirmation pending")
                lines.append(f"• {html.escape(r['symbol'])}: technical {t['tech_score']:.0f}/100, "
                             f"planned stop risk {risk_text}; {html.escape(reason)}")
            lines.append("⛔ Recheck completed market candles, volume and stop risk before any entry.")
        elif qualified:
            lines.append(f"⛔ No research watchlist passes the profile stop-risk cap "
                         f"({LIMITS[profile]:.0f}%) and technical quality filter.")
    else:
        lines.append(f"✅ <b>Verified-rule watchlist: {len(selected)} / 5 qualifying</b>")
        for i,t in enumerate(selected,1):
            f=t["fundamentals"]
            lines.extend([
                f"<b>{i}. {html.escape(t['sym'])}</b> | {html.escape(t['sector'])}",
                f"₹{t['ltp']:,.2f} | Technical {t['tech_score']:.0f}/100 |"
                f" Financial rule score {f['fund_score']:.0f}/100",
                f"RSI {t['rsi']:.1f} | ADX {t['adx']:.1f} | Stop distance {t['risk_pct']:.1f}%",
                f"Conditional entry ₹{t['entry']:,.2f} | SL ₹{t['sl']:,.2f}",
                "⚠️ Mathematical risk levels; NOT return forecasts or validated trade win rates.",
            ])
    lines.append("ℹ️ Financial evidence from public aggregators; not an audit of issuer filings.")
    lines.append("Educational research; no SEBI-registered personal advice.")
    output="\n".join(lines)
    if len(output)>MAX_REPORT_CHARS:
        output=output[:MAX_REPORT_CHARS-135].rsplit("\n",1)[0]+"\n⚠️ Output shortened; see ledger for stock-by-stock records."
    return state,dict(trade_date=str(session),expected=total,reviewed=reviewed,
                      price_fresh=complete,validated=verified,provisional=provisional,
                      breakdown=dict(counts),missing_review=missing,missing_price=stale,
                      membership_hash=identity,candidate_count=len(selected),
                      eligible_count=len(evaluated)),output


def _collected_conservative_membership(records, session):
    """Recover only an intact exact-session Nifty 100 collection from the ledger."""
    meta = INDEXES["conservative"]
    if len(records) != meta["count"] or any(
            not isinstance(sym, str) or not re.fullmatch(r"[A-Z0-9&_.-]{1,30}", sym)
            for sym in records):
        return None
    symbols = tuple(sorted(records))
    identity = _member_hash({"symbols": symbols})
    sources = {"Official NSE constituent CSV", "Official NSE Nifty 50 + Next 50",
               "Official NSE same-day constituent snapshot"}
    for sym, row in records.items():
        if (not isinstance(row, dict) or row.get("symbol") != sym
                or row.get("trade_date") != str(session)
                or row.get("membership_hash") != identity
                or row.get("index_source") not in sources):
            return None
    return dict(name=meta["name"], cap=meta["cap"], symbols=symbols,
                industries={s: records[s].get("industry") or "Unclassified" for s in symbols},
                source="Official NSE membership from session collection")


def finalize_profile(profile, store, session=None):
    session=_session(session)
    records=store.rows(session,profile)
    universe = None
    if profile == "conservative" and store.session_membership(session, profile) is None:
        universe = _collected_conservative_membership(records, session)
    if universe is None:
        universe = _session_universe(profile, store, session)
    state,stats,_internal=render_snapshot(profile,universe,records,session)
    # Scheduled report and on-demand report use the SAME investor presentation.
    # Internal pipeline status stays in Neon state/stats, never in client text.
    from msk_daily_reports import format_report
    body=format_report(profile,records,stats,session,no_candidates=state=="NO_CANDIDATES")
    store.save_report(session,profile,state,stats,body)
    return dict(profile=profile,state=state,stats=stats,text=body)


def load_prepared_report(profile, *, store=None, now=None):
    """Telegram-safe status from durable snapshot; never fetch on tap."""
    if profile not in INDEXES:
        raise ValueError("Unknown index profile")
    try:
        if store is not None:
            record=store.get_report(profile)
        else:
            with EvidenceStore() as owned:
                record=owned.get_report(profile)
    except Exception as e:
        LOG.warning("Prepared report DB unavailable (%s)",type(e).__name__)
        return "⚠️ Overnight index research database unavailable. No unverified Top 5 released."
    if not record:
        return "⏳ Overnight report not prepared yet. No substitute 28-company scan."
    date_loaded=date.fromisoformat(record["day"])
    now=now or datetime.now(IST)
    age=(now.date()-date_loaded).days
    expected=_session(now=now)
    if age<0 or age>4 or date_loaded!=expected:
        return (f"⏳ Latest report is dated {date_loaded}; expected completed "
                f"NSE session {expected}. Overnight report not ready. "
                "Old rankings will not be presented as fresh.")
    if record["state"] not in ("READY", "NO_CANDIDATES"):
        return record["text"]+"\n⏳ Awaiting next overnight retry."
    # Telegram must apply the same real-ledger gate as morning CI. A report
    # labelled READY is not proof that its official company rows still exist.
    try:
        if store is not None:
            check=readiness_check(store,expected,(profile,), allow_no_candidates=True)
        else:
            with EvidenceStore() as owned:
                check=readiness_check(owned,expected,(profile,), allow_no_candidates=True)
        if not check["ready"]:
            return ("🛑 Overnight report withheld: saved READY summary does not "
                    "match complete current-session company evidence.")
    except Exception as exc:
        LOG.warning("Telegram index readiness unavailable (%s)",type(exc).__name__)
        return "⚠️ Overnight research validation unavailable. Top 5 withheld."
    if record["state"]=="NO_CANDIDATES":
        return record["text"]+"\n⛔ No Top 5 issued; await a new verified market setup."
    return record["text"]


def readiness_check(store, session=None, profiles=PROFILES, *, allow_no_candidates=False):
    """Independent morning release gate based on durable report facts.

    No network calls, Telegram posts or guesses about companies are made.
    Raises on missing/partial/stale report; CI should mark this FAILED.
    """
    day=_session(session)
    items=[]
    for profile in profiles:
        if profile not in INDEXES:
            raise ValueError("Unrecognized profile")
        row=store.get_report(profile, day=day)
        stats=(row or {}).get("stats") or {}
        expected=stats.get("expected")
        reviewed=stats.get("reviewed")
        fresh=stats.get("price_fresh")
        valid_size=(type(expected) is int and
                    abs(expected-INDEXES[profile]["count"])<=INDEXES[profile]["tolerance"])
        valid_reviews=(valid_size and type(reviewed) is int and reviewed==expected)
        valid_prices=(valid_size and type(fresh) is int and
                      0 <= fresh <= expected and fresh/expected>=PRICE_REQUIRED)
        valid_hash=(isinstance(stats.get("membership_hash"), str) and
                    len(stats["membership_hash"])==16)
        # Verify the underlying same-session company ledger, not just summary
        # numbers. A stale, manually inserted or orphaned READY summary must
        # never make the morning launch gate pass.
        evidence=store.rows(day,profile) if row else {}
        matching=[v for v in evidence.values()
                  if isinstance(v,dict) and
                  v.get("membership_hash")==stats.get("membership_hash")]
        ledger_reviews=sum(v.get("fund_attempted") is True for v in matching)
        ledger_prices=sum(_fresh(v.get("technical"),day) for v in matching)
        # During Midcap150 / Smallcap250 -> 100 cutover, old rows may
        # remain stored. They cannot count toward the current membership hash,
        # but must not block a completely verified official 100-member audit.
        count_ok=(len(evidence)==expected or (
            profile in ("moderate","aggressive") and INDEXES[profile]["count"]==100
            and expected==100 and len(matching)==100))
        valid_ledger=(valid_size and count_ok and
                      len(matching)==expected and
                      ledger_reviews==reviewed and
                      ledger_prices==fresh)
        # An earlier READY text is not a current report if financial records
        # were subsequently repaired. Refuse to show stale validation counts
        # or old rankings until the report has been regenerated.
        ledger_validated=sum(v.get("fund_status")=="VALIDATED" for v in matching)
        ledger_provisional=sum(v.get("fund_status")=="PRELIMINARY" for v in matching)
        has_financial_counts=("validated" in stats and "provisional" in stats)
        valid_financial=(not has_financial_counts or (
            type(stats["validated"]) is int and
            type(stats["provisional"]) is int and
            stats["validated"]==ledger_validated and
            stats["provisional"]==ledger_provisional))
        valid_candidates=(
            "candidate_count" not in stats or
            (type(stats["candidate_count"]) is int and
             0<=stats["candidate_count"]<=min(5,ledger_validated)))
        # A client may show a verified no-setup result with a WAIT watchlist.
        # This state cannot pass the strict candidate-readiness gate. A caller
        # explicitly checking report availability may accept it with full ledger proof.
        state = (row or {}).get("state")
        state_ready = state == "READY"
        if profile=="aggressive":
            count = stats.get("candidate_count")
            state_ready = type(count) is int and (
                (state == "READY" and count > 0) or
                (allow_no_candidates and state == "NO_CANDIDATES" and count == 0
                 and has_financial_counts))
        ready=bool(row and state_ready and
                   row.get("day")==str(day) and valid_reviews and
                   valid_prices and valid_hash and valid_ledger and
                   valid_financial and valid_candidates)
        items.append({"session":str(day), "profile":profile,
                      "state":(row or {}).get("state","MISSING"),
                      "expected":expected, "reviewed":reviewed,
                      "fresh":fresh, "ready":ready})
    return {"ready":all(v["ready"] for v in items),
            "session":str(day), "profiles":items}


def main(argv=None):
    parser=argparse.ArgumentParser(description="Full-universe overnight equity research")
    parser.add_argument("action",choices=("run","finalize","status","check-readiness"))
    parser.add_argument("--profile",choices=("all",)+PROFILES,default="all")
    session_args = parser.add_mutually_exclusive_group()
    session_args.add_argument("--session",help="Expected completed NSE session YYYY-MM-DD")
    session_args.add_argument("--scheduled-time",help="Original job slot HH:MM in IST")
    parser.add_argument("--allow-no-candidates", action="store_true",
                        help="Check report availability, not entry qualification")
    parser.add_argument("--pause",type=float,default=.8)
    parser.add_argument("--budget-hours",type=float,default=4.5)
    opts=parser.parse_args(argv)
    if opts.allow_no_candidates and opts.action != "check-readiness":
        parser.error("--allow-no-candidates requires check-readiness")
    if not math.isfinite(opts.budget_hours) or opts.budget_hours <= 0:
        parser.error("--budget-hours must be finite and positive")
    profiles=PROFILES if opts.profile=="all" else (opts.profile,)
    day = _session(opts.session, scheduled_time=opts.scheduled_time) if opts.action != "status" else None
    with EvidenceStore() as store:
        if opts.action=="check-readiness":
            summary=readiness_check(store,day,profiles,
                                    allow_no_candidates=opts.allow_no_candidates)
            print(_json(summary),flush=True)
            return 0 if summary["ready"] else 2
        for profile in profiles:
            if opts.action=="run":
                if store.get_report(profile, day=day):
                    ready = readiness_check(store, day, (profile,))
                    if ready["ready"]:
                        print(_json({"session": str(day), "profile": profile,
                                     "report_state": "READY", "reused": True}), flush=True)
                        continue
                result=collect_profile(profile,store,day,
                    delay_s=max(0,opts.pause),
                    max_seconds=max(0.05,opts.budget_hours)*3600)
                # Keep the durable summary in sync with every completed
                # collection/retry; never wait for tomorrow's finalize slot.
                # Use the exact same session even if the clock crosses midnight.
                refreshed=finalize_profile(profile,store,result["session"])
                result["report_state"]=refreshed["state"]
                result["report_stats"]=refreshed["stats"]
            elif opts.action=="finalize":
                result=finalize_profile(profile,store,day)
            else:
                result=store.get_report(profile) or {"state":"NOT_READY"}
            print(_json(result),flush=True)


if __name__=="__main__":
    raise SystemExit(main())
