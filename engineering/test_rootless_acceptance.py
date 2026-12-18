"""Real isolation acceptance for fixed synthetic fixtures only, no AI output."""
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import subprocess
import unittest
import uuid
from isolated_verifier import PodmanRunner, REPRODUCED_EXIT, file_hash, fingerprint, make_verifier
from repair_engine import Verification

IMAGE=os.getenv("MSK_PHASE3_PODMAN_IMAGE")

class PublicFixtureRunner(PodmanRunner):
    """Diagnostic output ONLY for fixed public synthetic code, never model output."""
    def run(self,source,trusted,argv):
        name="engineering-fixture-"+uuid.uuid4().hex
        try:
            result=subprocess.run(self.command(name,source,trusted,argv),
                capture_output=True,stdin=subprocess.DEVNULL,timeout=self.timeout)
            print("ROOTLESS_FIXTURE_EXIT",source.name,argv[-1],result.returncode,flush=True)
            if result.returncode not in (0,REPRODUCED_EXIT):
                print("ROOTLESS_FIXTURE_DIAGNOSTIC",result.stderr[:2048].decode("utf-8","replace"),flush=True)
            return result.returncode
        finally:
            subprocess.run([self.executable,"--remote=false","rm","-f","--ignore",name],
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=15,check=True)


@unittest.skipUnless(IMAGE,"requires explicit disposable rootless fixture image")
class RootlessAcceptance(unittest.TestCase):
    def test_actual_container_repair_and_isolation(self):
        executable=shutil.which("podman")
        self.assertIsNotNone(executable)
        self.assertNotEqual(os.geteuid(),0)
        runner=PublicFixtureRunner(IMAGE,approved=True,executable=executable,timeout=90)
        self.assertEqual(os.getenv("MSK_PHASE3_HOST_SENTINEL"),"fixture-not-a-real-secret")
        with TemporaryDirectory(prefix="msk-rootless-fixture-") as tmp:
            root=Path(tmp)
            repo=root/"repo"; repo.mkdir()
            trusted=root/"checks"; trusted.mkdir()
            def git(*args):
                return subprocess.check_output(["git","-C",str(repo),*args],
                    stderr=subprocess.DEVNULL,text=True).strip()
            git("init","-q")
            git("config","user.name","Fixture")
            git("config","user.email","fixture@example.invalid")
            (repo/"math_logic.py").write_text("def add(a,b):\n    return a-b\n")
            (repo/"test_math_logic.py").write_text("# fixed fixture only\n")
            git("add","."); git("commit","-qm","synthetic fixture")
            base=git("rev-parse","HEAD")
            scope={p:file_hash(repo/p) for p in ("math_logic.py","test_math_logic.py")}
            proposal={"root_cause":"synthetic arithmetic defect","files":[
                {"path":"math_logic.py","before_sha256":scope["math_logic.py"],"content":"def add(a,b):\n    return a+b\n"},
                {"path":"test_math_logic.py","before_sha256":scope["test_math_logic.py"],"content":"# synthetic regression fixture\n"}]}
            # Check isolation before executing even the fixed arithmetic fixture.
            isolation="""import os, socket, runpy, sys
from pathlib import Path
assert os.getuid() != 0, "root identity"
assert os.getuid() == EXPECTED_UID, "mapped identity mismatch"
assert "MSK_PHASE3_HOST_SENTINEL" not in os.environ, "host environment leak"
assert {name for _,name in socket.if_nameindex()} <= {"lo"}, "network interface leak"
status=dict(line.split(":",1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
assert int(status["CapEff"].strip(),16)==0
assert status["NoNewPrivs"].strip()=="1"
# Require effective resource ceilings inside the actual cgroup namespace.
cg=Path("/sys/fs/cgroup")
assert int((cg/"memory.max").read_text().strip())==512*1024*1024, "memory limit missing"
assert int((cg/"pids.max").read_text().strip())==64, "PID limit missing"
quota,period=(cg/"cpu.max").read_text().split()
assert quota!="max" and int(quota)==int(period), "CPU limit missing"
for directory in ("/work","/checks"):
    try:
        Path(directory,"unexpected-write").write_text("fixture")
    except OSError:
        pass
    else:
        raise AssertionError("read-only mount violated")
add=runpy.run_path("/work/math_logic.py")["add"]
""".replace("EXPECTED_UID",str(os.getuid()))
            (trusted/"regression.py").write_text(isolation+"sys.exit(0 if add(2,3)==5 else 42)\n")
            (trusted/"suite.py").write_text(isolation+"sys.exit(0 if all(add(a,b)==a+b for a,b in [(0,0),(-4,2),(17,2)]) else 1)\n")
            candidate=fingerprint({"base":base,"project":"msk","proposal":proposal})
            verify=make_verifier("msk",repo,scope,trusted,
                ("/usr/local/bin/python","/checks/regression.py"),
                ("/usr/local/bin/python","/checks/suite.py"),runner,Verification)
            result=verify(base,candidate,proposal)
            self.assertTrue(result.baseline_reproduced,"baseline or isolation failed")
            self.assertTrue(result.regression_passed,"candidate or isolation failed")
            self.assertTrue(result.suite_passed,"independent suite failed")
            self.assertRegex(result.evidence,r"^[0-9a-f]{64}$")
            self.assertEqual(git("rev-parse","HEAD"),base)
            self.assertIn("a-b",(repo/"math_logic.py").read_text())
            print("MSK_ROOTLESS_FIXTURE_VERIFIED",result.evidence,flush=True)

if __name__=="__main__":
    unittest.main()
