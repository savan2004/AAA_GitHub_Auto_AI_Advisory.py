"""Opt-in shadow recovery queue; source leads are never market-data approval."""
from contextlib import contextmanager
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

PROJECTS = {"MSK", "AiAutoUpdate"}
DATASETS = {"daily_ohlcv", "independent_daily_ohlcv", "historical_ohlcv",
            "technical_inputs", "fundamental_evidence", "corporate_action"}
HOSTS = {"nsearchives.nseindia.com", "archives.nseindia.com", "www.nseindia.com",
         "www.bseindia.com", "api.bseindia.com"}
HEX = re.compile(r"[0-9a-f]{64}")
MAX_ATTEMPTS = 2
MAX_BATCH = 10


def official_url(value):
    if not isinstance(value, str) or len(value) > 2048 or any(c.isspace() or ord(c)<32 for c in value):
        return False
    try:
        p = urlsplit(value)
        return (p.scheme == "https" and p.hostname in HOSTS and p.netloc == p.hostname
                and bool(p.path.strip("/")) and not p.query and not p.fragment)
    except ValueError:
        return False


def parse_leads(value):
    if not isinstance(value, dict) or set(value) != {"source_urls"}:
        return ()
    urls = value["source_urls"]
    if not isinstance(urls, list) or len(urls)>3 or not all(official_url(u) for u in urls):
        return ()
    return tuple(dict.fromkeys(urls))


def normalize(bank, project):
    if not isinstance(bank, dict) or bank.get("project") != project:
        raise ValueError("wrong project bank")
    session = date.fromisoformat(bank["session"]).isoformat()
    if session != bank["session"] or not isinstance(bank.get("items"), list) or len(bank["items"]) > 4200:
        raise ValueError("invalid recovery bank")
    tasks = {}
    for item in bank["items"]:
        symbol, isin, dataset = (item[k] for k in ("symbol", "isin", "dataset"))
        if (not isinstance(symbol,str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9&._-]{0,29}",symbol)
                or not isinstance(isin,str) or not re.fullmatch(r"IN[A-Z0-9]{9}[0-9]",isin)
                or dataset not in DATASETS or item.get("publish_allowed") is not False):
            raise ValueError("invalid recovery identity")
        period = item.get("period",item.get("session"))
        if period != session and not (dataset == "fundamental_evidence" and period == "latest_reported_quarter"):
            raise ValueError("invalid recovery period")
        # Relative quarter requests remain tied to the observation session.
        key = sha256(json.dumps([project,symbol,isin,dataset,period,session],separators=(",",":")).encode()).hexdigest()
        reason = item.get("reason", "")
        priority = 2 if reason == "secondary_check_not_attempted" else 0 if dataset == "corporate_action" else 1
        tasks[key] = (key,project,symbol,isin,dataset,period,session,priority)
    return list(tasks.values())


class RecoveryQueue:
    def __init__(self, path, project):
        path = Path(path)
        if project not in PROJECTS or not path.is_absolute() or not path.parent.is_dir() or path.is_symlink():
            raise ValueError("private explicit queue path required")
        self.path, self.project = path, project
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS recovery (
              id TEXT PRIMARY KEY, project TEXT NOT NULL, symbol TEXT NOT NULL, isin TEXT NOT NULL,
              dataset TEXT NOT NULL, period TEXT NOT NULL, session TEXT NOT NULL, priority INTEGER NOT NULL,
              attempts INTEGER NOT NULL DEFAULT 0, source_url TEXT, receipt TEXT)""")
            db.execute("CREATE TABLE IF NOT EXISTS recovery_ai_budget (project TEXT NOT NULL, session TEXT NOT NULL, used INTEGER NOT NULL, PRIMARY KEY(project,session))")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path,timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def ingest(self, bank):
        rows = normalize(bank,self.project)
        with self.connect() as db:
            db.executemany("INSERT INTO recovery(id,project,symbol,isin,dataset,period,session,priority) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET priority=min(priority,excluded.priority)",rows)
        return len(rows)

    def reserve(self, session, *, dataset=None):
        """Atomic claim; attempts survive failures and process restarts."""
        if date.fromisoformat(session).isoformat()!=session:
            raise ValueError("explicit session required")
        if dataset is not None and dataset not in DATASETS:
            raise ValueError("unknown recovery dataset")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            sql = "SELECT * FROM recovery WHERE project=? AND session=? AND attempts<? AND receipt IS NULL"
            args = (self.project,session,MAX_ATTEMPTS)
            if dataset is not None:
                sql += " AND dataset=?"
                args += (dataset,)
            row = db.execute(sql+" ORDER BY priority,attempts,id LIMIT 1",args).fetchone()
            if row is None:
                return None
            db.execute("UPDATE recovery SET attempts=attempts+1 WHERE id=?",(row["id"],))
            return {k:row[k] for k in ("id","project","symbol","isin","dataset","period","session")}

    def reserve_ai(self, session):
        """Atomic persistent 10-call cap (2% of 500 regular MSK stocks)."""
        if self.project != "MSK" or date.fromisoformat(session).isoformat()!=session:
            raise ValueError("MSK session required")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO recovery_ai_budget VALUES(?,?,0)",(self.project,session))
            return db.execute("UPDATE recovery_ai_budget SET used=used+1 WHERE project=? AND session=? AND used<10",
                              (self.project,session)).rowcount==1

    def remember_source(self, task, url, receipt):
        """Persist independently reviewed source receipt only, not recovered values."""
        if not official_url(url) or not isinstance(receipt,str) or not HEX.fullmatch(receipt):
            raise ValueError("invalid source receipt")
        with self.connect() as db:
            cur = db.execute("UPDATE recovery SET source_url=?,receipt=? WHERE id=? AND project=? AND attempts>0 AND receipt IS NULL",(url,receipt,task["id"],self.project))
            return cur.rowcount == 1

    def pending(self, session):
        with self.connect() as db:
            return [dict(row) | {"publish_allowed":False} for row in db.execute("SELECT * FROM recovery WHERE project=? AND session=? ORDER BY priority,id",(self.project,session))]


def recover_one(queue, session, *, retrieve, verify, discover=None, free_confirmed=False, reserve_ai=None, dataset=None):
    """Trusted callbacks: retrieve source URLs; verify original bytes + exact task.

    verify returns a SHA256 receipt after independent identity/period/source review.
    The caller must enforce fetch deadlines, redirect restrictions and quota.
    AI supplies URLs only. Even reviewed sources remain pending field verification.
    """
    task = queue.reserve(session,dataset=dataset)
    if task is None:
        return "NO_ELIGIBLE_TASK"
    def inspect(leads):
        for url in parse_leads(leads):
            try:
                receipt = verify(dict(task),url)
                if isinstance(receipt,str) and HEX.fullmatch(receipt):
                    if queue.remember_source(task,url,receipt):
                        return True
            except Exception:
                continue
        return False
    try:
        if inspect(retrieve(dict(task))):
            return "SOURCE_REVIEWED"
    except Exception:
        pass
    if free_confirmed is True and callable(discover) and callable(reserve_ai):
        try:
            if reserve_ai() is True and inspect(discover(dict(task))):
                return "SOURCE_REVIEWED"
        except Exception:
            pass
    return "PENDING_EVIDENCE"
