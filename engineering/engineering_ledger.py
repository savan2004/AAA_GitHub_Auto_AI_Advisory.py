"""Private engineering ledger; no production database, network or default path."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from repair_engine import Solution, is_sha, DIGEST
from shared_intelligence import RULES, MAX_ATTEMPTS

PROJECTS = ("msk", "aiautoupdate")
class EngineeringLedger:
    def __init__(self, path, project, *, daily_limit=4):
        if (project not in PROJECTS or type(daily_limit) is not int
                or not 1 <= daily_limit <= 20):
            raise ValueError("invalid ledger policy")
        path = Path(path)
        if not path.is_absolute() or not path.parent.is_dir() or path.is_symlink():
            raise ValueError("explicit private ledger path required")
        self.path, self.project, self.daily_limit = path, project, daily_limit
        # Caller supplies a protected, durable directory outside source control.
        with self._connect() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS incident_budget(
                project TEXT NOT NULL, incident TEXT NOT NULL, used INTEGER NOT NULL,
                PRIMARY KEY(project, incident));
            CREATE TABLE IF NOT EXISTS daily_budget(
                project TEXT NOT NULL, day TEXT NOT NULL, used INTEGER NOT NULL,
                PRIMARY KEY(project, day));
            CREATE TABLE IF NOT EXISTS solution(
                project TEXT NOT NULL, code TEXT NOT NULL, revision TEXT NOT NULL,
                evidence TEXT NOT NULL, recipe TEXT NOT NULL,
                PRIMARY KEY(project, code, revision, evidence));
            """)
    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            with db:
                yield db
        finally:
            db.close()
    def reserve(self, incident, *, now=None):
        """Atomic reservation; failures consume budget, never automatically reset."""
        if not is_sha(incident,DIGEST):
            raise ValueError("incident digest required")
        now = datetime.now(timezone.utc) if now is None else now
        if not isinstance(now,datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("aware timestamp required")
        day = now.astimezone(timezone.utc).date().isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            incident_row = db.execute("SELECT used FROM incident_budget WHERE project=? AND incident=?",
                                      (self.project,incident)).fetchone()
            daily_row = db.execute("SELECT used FROM daily_budget WHERE project=? AND day=?",
                                   (self.project,day)).fetchone()
            if ((incident_row and incident_row[0]>=MAX_ATTEMPTS)
                    or (daily_row and daily_row[0]>=self.daily_limit)):
                return False
            db.execute("INSERT INTO incident_budget VALUES(?,?,1) ON CONFLICT(project,incident) DO UPDATE SET used=used+1",
                       (self.project,incident))
            db.execute("INSERT INTO daily_budget VALUES(?,?,1) ON CONFLICT(project,day) DO UPDATE SET used=used+1",
                       (self.project,day))
            return True
    def admit(self, record, *, independently_reviewed=False):
        """Only a trusted reviewer can admit a verified, shareable solution."""
        if (independently_reviewed is not True or not isinstance(record,Solution)
                or record.project != self.project or record.code not in RULES
                or not is_sha(record.commit) or not is_sha(record.evidence,DIGEST)
                or not isinstance(record.recipe,str) or not 0<len(record.recipe.strip())<=1000):
            raise ValueError("unverified or out-of-scope solution")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT recipe FROM solution WHERE project=? AND code=? AND revision=? AND evidence=?",
                (record.project,record.code,record.commit,record.evidence)).fetchone()
            if previous and previous[0]!=record.recipe:
                raise ValueError("immutable solution conflict")
            db.execute("INSERT OR IGNORE INTO solution VALUES(?,?,?,?,?)",
                (record.project,record.code,record.commit,record.evidence,record.recipe))
    def solutions(self, code):
        if code not in RULES:
            return (),frozenset()
        with self._connect() as db:
            rows = db.execute("SELECT project,code,revision,evidence,recipe FROM solution WHERE project=? AND code=? ORDER BY revision,evidence LIMIT 3",
                              (self.project,code)).fetchall()
        records=tuple(Solution(*row) for row in rows)
        return records,frozenset(r.evidence for r in records)
