import unittest
from contextlib import contextmanager
from msk_host_authority import HostAuthority, AuthorityError, require_host, configured_host, authorize_startup

class FakeDB:
    def __init__(self):
        self.row = ("railway", 0)
        self.result = None
    @contextmanager
    def connect(self):
        yield self
    def execute(self, sql, args=()):
        if "UPDATE" in sql:
            target, host, epoch = args
            self.result = None
            if self.row == (host, epoch):
                self.row = (target, epoch + 1)
                self.result = (epoch + 1,)
        elif "pg_try_advisory_xact_lock" in sql:
            self.result = (True,)
        elif "SELECT host" in sql:
            self.result = self.row
        return self
    def fetchone(self):
        return self.result

class AuthorityTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.a = HostAuthority(self.db.connect)
    def test_only_owner(self):
        with self.a.guard("railway") as epoch:
            self.assertEqual(epoch, 0)
        with self.assertRaises(AuthorityError):
            with self.a.guard("render_new"):
                self.fail("standby admitted")
    def test_handoff_requires_evidence(self):
        for stopped, ready in [(False, True), (True, False)]:
            with self.assertRaises(AuthorityError):
                self.a.transition("railway", 0, "render_new", old_stopped=stopped, target_ready=ready)
        self.assertEqual(self.db.row, ("railway", 0))
    def test_stale_handoff_denied(self):
        self.assertEqual(self.a.transition("railway", 0, "render_new", old_stopped=True, target_ready=True), 1)
        with self.assertRaises(AuthorityError):
            self.a.transition("railway", 0, "render_old", old_stopped=True, target_ready=True)
        with self.assertRaises(AuthorityError):
            with self.a.guard("railway"):
                self.fail("old host admitted")
        with self.a.guard("render_new") as epoch:
            self.assertEqual(epoch, 1)
    def test_short_claim_authority(self):
        self.assertEqual(require_host(self.db, "railway"), 0)
        with self.assertRaises(AuthorityError):
            require_host(self.db, "render_new")
        self.db.row = ("render_new", 1)
        with self.assertRaises(AuthorityError):
            require_host(self.db, "railway")
        self.assertEqual(require_host(self.db, "render_new"), 1)

    def test_explicit_direct_host_configuration(self):
        env = dict(MSK_HOST_ID="railway", MSK_HOST_MODE="active",
                   MSK_STATE_DATABASE_URL="postgresql://example.invalid/db?sslmode=require",
                   MSK_DURABLE_UPDATES_ENABLED="true")
        self.assertEqual(configured_host(env), "railway")
        for change in ({"MSK_HOST_MODE": "standby"},
                       {"MSK_HOST_ID": ""},
                       {"MSK_STATE_DATABASE_URL": "postgresql://db-pooler.example.invalid/db"},
                       {"MSK_DURABLE_UPDATES_ENABLED": "false"}):
            with self.assertRaises(AuthorityError):
                configured_host(dict(env, **change))

    def test_startup_requires_webhook_and_authorized_ledger(self):
        from types import SimpleNamespace
        env = dict(MSK_HOST_ID="railway", MSK_HOST_MODE="active",
                   MSK_STATE_DATABASE_URL="postgresql://example.invalid/db?sslmode=require",
                   MSK_DURABLE_UPDATES_ENABLED="true")
        ledger = SimpleNamespace(authority_host="railway", _dsn="fixture",
                                 _connector=lambda _: self.db.connect())
        self.assertEqual(authorize_startup(env, ledger, "https://example.invalid"), 0)
        with self.assertRaises(AuthorityError):
            authorize_startup(env, ledger, "")
        self.db.row = ("render_new", 1)
        with self.assertRaises(AuthorityError):
            authorize_startup(env, ledger, "https://example.invalid")

    def test_missing_authority_denied(self):
        self.db.row = None
        with self.assertRaises(AuthorityError):
            with self.a.guard("railway"):
                self.fail("uninitialized authority admitted")

if __name__ == "__main__":
    unittest.main()
