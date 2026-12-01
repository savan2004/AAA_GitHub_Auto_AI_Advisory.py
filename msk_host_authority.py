"""Opt-in authority primitive; no provider calls or automatic schema writes.

All participants must use the same direct PostgreSQL database and lock key.
Hold the transaction throughout protected work, including external sends.
A lost database connection is not proof that an external send stopped:
controller must independently confirm old host stopped before switching.
"""
from contextlib import contextmanager

HOSTS = frozenset(("railway", "render_new", "render_old"))
LOCK_KEY = 628705164102
SCHEMA = """CREATE TABLE IF NOT EXISTS msk_bot_state.host_authority (
    singleton BOOLEAN PRIMARY KEY CHECK(singleton),
    host TEXT NOT NULL CHECK(host IN ('railway','render_new','render_old','none')),
    epoch BIGINT NOT NULL CHECK(epoch >= 0)
)"""

class AuthorityError(RuntimeError):
    pass

class HostAuthority:
    def __init__(self, connect):
        self.connect = connect

    @contextmanager
    def guard(self, host):
        if host not in HOSTS:
            raise ValueError("invalid host")
        with self.connect() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
            row = conn.execute(
                "SELECT host,epoch FROM msk_bot_state.host_authority WHERE singleton=TRUE"
            ).fetchone()
            if not row or row[0] != host:
                raise AuthorityError("host not authorized")
            yield row[1]

    def transition(self, expected_host, expected_epoch, target, *, old_stopped, target_ready):
        if expected_host not in HOSTS | {"none"} or target not in HOSTS | {"none"}:
            raise ValueError("invalid host")
        if type(expected_epoch) is not int or expected_epoch < 0:
            raise ValueError("invalid epoch")
        if target == expected_host:
            raise AuthorityError("no transition required")
        if old_stopped is not True or (target != "none" and target_ready is not True):
            raise AuthorityError("missing independent transition evidence")
        with self.connect() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
            row = conn.execute(
                """UPDATE msk_bot_state.host_authority SET host=%s,epoch=epoch+1
                   WHERE singleton=TRUE AND host=%s AND epoch=%s RETURNING epoch""",
                (target, expected_host, expected_epoch)
            ).fetchone()
            if not row:
                raise AuthorityError("stale or uninitialized authority")
            return row[0]
