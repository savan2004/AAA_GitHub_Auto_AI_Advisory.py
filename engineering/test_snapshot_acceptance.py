"""Trusted synthetic fixture only: subprocess runner is NOT a code sandbox."""
from collections import namedtuple
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys
import unittest
from isolated_verifier import PodmanRunner, REPRODUCED_EXIT, file_hash, fingerprint, make_verifier

Result = namedtuple("Result", "base candidate evidence baseline_reproduced regression_passed suite_passed")


class FixtureRunner(PodmanRunner):
    def __init__(self, baseline_override=None):
        self.image = "sha256:" + "a" * 64
        self.calls = []
        self.baseline_override = baseline_override

    def run(self, source, trusted, argv):
        # Only fixed, test-authored source is executed. Never use with model output.
        if source.name == "baseline" and self.baseline_override is not None:
            rc = self.baseline_override
        else:
            rc = subprocess.run([sys.executable, "-I", str(trusted / argv[1]), str(source)],
                                capture_output=True, timeout=5).returncode
        self.calls.append(rc)
        return rc


class SnapshotAcceptance(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.repo = root / "repo"
        self.trusted = root / "checks"
        self.repo.mkdir(); self.trusted.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        (self.repo / "math_logic.py").write_text("def add(a, b):\n    return a - b\n")
        (self.repo / "test_math_logic.py").write_text("# fixture test\n")
        (self.repo / "unrelated.txt").write_text("exact tree witness\n")
        (self.trusted / "regression.py").write_text(
            "import runpy, sys\nfrom pathlib import Path\n"
            "add = runpy.run_path(str(Path(sys.argv[1]) / 'math_logic.py'))['add']\n"
            "sys.exit(0 if add(2, 3) == 5 else " + str(REPRODUCED_EXIT) + ")\n")
        (self.trusted / "suite.py").write_text(
            "import runpy, sys\nfrom pathlib import Path\n"
            "add = runpy.run_path(str(Path(sys.argv[1]) / 'math_logic.py'))['add']\n"
            "sys.exit(0 if all(add(a,b)==a+b for a,b in [(2,3),(-2,2),(0,4)]) else 1)\n")
        self.scope = {n: file_hash(self.repo / n) for n in ("math_logic.py", "test_math_logic.py")}
        self.proposal = {"root_cause": "synthetic wrong arithmetic operator", "files": [
            {"path": "math_logic.py", "before_sha256": self.scope["math_logic.py"], "content": "def add(a, b):\n    return a + b\n"},
            {"path": "test_math_logic.py", "before_sha256": self.scope["test_math_logic.py"], "content": "# fixture regression updated\n"}]}

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], stderr=subprocess.DEVNULL, text=True).strip()

    def commit(self):
        self.git("add", "."); self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def verify(self, runner, base):
        candidate = fingerprint({"base": base, "project": "msk", "proposal": self.proposal})
        return make_verifier("msk", self.repo, self.scope, self.trusted,
                             ("/python", "regression.py"), ("/python", "suite.py"), runner, Result)(base, candidate, self.proposal)

    def test_real_fixture_failure_repair_and_suite(self):
        base = self.commit(); runner = FixtureRunner()
        result = self.verify(runner, base)
        self.assertEqual(runner.calls, [REPRODUCED_EXIT, 0, 0])
        self.assertEqual(result[3:], (True, True, True))
        self.assertIn("a - b", (self.repo / "math_logic.py").read_text())

    def test_generic_error_cannot_pass_baseline(self):
        base = self.commit()
        for exit_code in (0, 1, 125, 126, 127, 137, -9):
            runner = FixtureRunner(exit_code)
            self.assertEqual(self.verify(runner, base)[3:], (False, False, False))
            self.assertEqual(runner.calls, [exit_code])

    def test_export_ignore_rejected_before_execution(self):
        (self.repo / ".gitattributes").write_text("unrelated.txt export-ignore\n")
        runner = FixtureRunner()
        with self.assertRaisesRegex(ValueError, "missing Git blob"):
            self.verify(runner, self.commit())
        self.assertEqual(runner.calls, [])

    def test_export_subst_rejected_before_execution(self):
        (self.repo / ".gitattributes").write_text("unrelated.txt export-subst\n")
        (self.repo / "unrelated.txt").write_text("$Format:%H$\n")
        runner = FixtureRunner()
        with self.assertRaisesRegex(ValueError, "Git blob mismatch"):
            self.verify(runner, self.commit())
        self.assertEqual(runner.calls, [])


if __name__ == "__main__":
    unittest.main()
