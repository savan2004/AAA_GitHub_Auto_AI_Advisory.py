import unittest
from contextlib import contextmanager
from msk_host_authority import HostAuthority, AuthorityError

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
    def test_missing_authority_denied(self):
        self.db.row = None
        with self.assertRaises(AuthorityError):
            with self.a.guard("railway"):
                self.fail("uninitialized authority admitted")

if __name__ == "__main__":
    unittest.main()
