from pathlib import Path
import tarfile
import subprocess
from collections import namedtuple
from tempfile import TemporaryDirectory
import unittest
from isolated_verifier import unpack, replace_files, file_hash, PodmanRunner, fingerprint, make_verifier, REPRODUCED_EXIT


class VerifierTests(unittest.TestCase):
    def test_archive_traversal_and_symlink(self):
        for name, kind in (("../escape", tarfile.REGTYPE), ("link", tarfile.SYMTYPE), (".git/config", tarfile.REGTYPE)):
            with TemporaryDirectory() as d:
                root = Path(d); archive = root/"a.tar"; dest = root/"out"; dest.mkdir()
                with tarfile.open(archive, "w") as t:
                    x = tarfile.TarInfo(name); x.type = kind; x.linkname = "/etc/passwd"
                    t.addfile(x)
                with self.assertRaises(ValueError):
                    unpack(archive, dest)

    def test_exact_hash_and_no_partial_replacement(self):
        with TemporaryDirectory() as d:
            root = Path(d); a = root/"a.py"; b = root/"test_a.py"
            a.write_text("old"); b.write_text("test")
            scope = {p.name:file_hash(p) for p in (a,b)}
            items = [{"path":p,"before_sha256":h,"content":"new"} for p,h in scope.items()]
            items[1]["before_sha256"] = "0"*64
            with self.assertRaises(ValueError):
                replace_files(root,{"files":items},scope)
            self.assertEqual(a.read_text(),"old")
            items[1]["before_sha256"] = scope[b.name]
            replace_files(root,{"files":items},scope)
            self.assertEqual(a.read_text(),"new"); self.assertEqual(b.read_text(),"new")

    def test_duplicate_replacement(self):
        with TemporaryDirectory() as d:
            root=Path(d); p=root/"a.py"; p.write_text("old")
            item={"path":"a.py","before_sha256":file_hash(p),"content":"new"}
            with self.assertRaises(ValueError):
                replace_files(root,{"files":[item,item]},{"a.py":file_hash(p)})

    def test_runner_denies_unapproved(self):
        with self.assertRaises(ValueError):
            PodmanRunner("sha256:"+"a"*64)
        with self.assertRaises(ValueError):
            PodmanRunner("python:latest",approved=True)

    def test_command_isolation_contract(self):
        r=object.__new__(PodmanRunner); r.executable="/usr/bin/podman"; r.image="sha256:"+"a"*64
        command=r.command("test",Path("/tmp/source"),Path("/tmp/checks"),("/usr/bin/python3","/checks/regression.py"))
        for flag in ("--remote=false","--pull=never","--network=none","--read-only","--cap-drop=all","--http-proxy=false","--memory=512m","--pids-limit=64","--userns=keep-id","--image-volume=ignore"):
            self.assertIn(flag,command)
        self.assertIn("/tmp/source:/work:ro",command)
        self.assertIn("/tmp/checks:/checks:ro",command)
        with self.assertRaises(ValueError):
            r.command("test",Path("/tmp/source"),Path("/tmp/checks"),("python",))

    def test_exact_git_snapshot_and_independent_checks(self):
        with TemporaryDirectory() as d:
            root=Path(d); repo=root/"repo"; repo.mkdir(); trusted=root/"trusted"; trusted.mkdir()
            def git(*args):
                return subprocess.check_output(["git","-C",str(repo),*args],stderr=subprocess.DEVNULL,text=True).strip()
            git("init"); git("config","user.name","Test"); git("config","user.email","test@example.invalid")
            (repo/"a.py").write_text("old"); (repo/"test_a.py").write_text("test")
            git("add","."); git("commit","-m","fixture"); base=git("rev-parse","HEAD")
            scope={p:file_hash(repo/p) for p in ("a.py","test_a.py")}
            proposal={"files":[{"path":p,"before_sha256":h,"content":"new"} for p,h in scope.items()]}
            (repo/"a.py").write_text("dirty"); (trusted/"regression.py").write_text("trusted")
            class FakeRunner(PodmanRunner):
                def __init__(self): self.image="sha256:"+"a"*64; self.calls=[]
                def run(self,source,checks,argv):
                    self.calls.append((source.name,argv))
                    if (checks/"regression.py").read_text()!="trusted": raise AssertionError("wrong checks")
                    return REPRODUCED_EXIT if (source/"a.py").read_text()=="old" else 0
            runner=FakeRunner(); Result=namedtuple("Result","base candidate evidence before after suite")
            verify=make_verifier("msk",repo,scope,trusted,("/python","/checks/regression.py"),("/python","/checks/suite.py"),runner,Result)
            candidate=fingerprint({"base":base,"project":"msk","proposal":proposal})
            result=verify(base,candidate,proposal)
            self.assertEqual(result[3:],(True,True,True))
            self.assertEqual([x[0] for x in runner.calls],["baseline","candidate","candidate"])
            self.assertEqual((repo/"a.py").read_text(),"dirty")
            with self.assertRaises(ValueError): verify(base,"0"*64,proposal)

    def test_digest_contract(self):
        self.assertEqual(fingerprint({"a":1,"b":2}),fingerprint({"b":2,"a":1}))
        self.assertNotEqual(fingerprint({"a":1}),fingerprint({"a":2}))

if __name__ == "__main__":
    unittest.main()
