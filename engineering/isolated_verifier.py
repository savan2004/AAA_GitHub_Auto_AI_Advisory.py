"""Independent, opt-in verification on a trusted secrets-free Podman host."""
from hashlib import sha1, sha256
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
import json
import os
import re
import shutil
import subprocess
import tarfile
import uuid

MAX_ARCHIVE = 64 * 1024 * 1024
MAX_FILES = 10000
REPRODUCED_EXIT = 42
GIT_ENV = {"PATH": os.defpath, "LC_ALL": "C", "GIT_NO_REPLACE_OBJECTS": "1",
           "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
HEX40 = re.compile(r"[0-9a-f]{40}")


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=True).encode("ascii")).hexdigest()


def file_hash(path):
    return sha256(path.read_bytes()).hexdigest()


def unpack(archive, target):
    """Reject links, traversal, special files, duplicate paths and oversized trees."""
    seen = set()
    total = 0
    with tarfile.open(archive, "r:") as tar:
        for item in tar:
            p = PurePosixPath(item.name)
            if (not p.parts or p.is_absolute() or ".." in p.parts
                    or any(x.lower() == ".git" for x in p.parts)
                    or p in seen or len(seen) >= MAX_FILES):
                raise ValueError("unsafe snapshot")
            seen.add(p)
            dest = target.joinpath(*p.parts)
            if item.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            elif item.isfile():
                total += item.size
                if total > MAX_ARCHIVE:
                    raise ValueError("snapshot too large")
                dest.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(item) as src, dest.open("xb") as out:
                    shutil.copyfileobj(src, out)
                dest.chmod(0o755 if item.mode & 0o111 else 0o644)
            else:
                raise ValueError("unsupported snapshot entry")


def verify_snapshot(repo, base, target):
    """Reject export-ignore, export-subst or any mismatch from the exact Git tree."""
    listing = subprocess.check_output(["git", "-C", str(repo), "ls-tree", "-r", "-z", "--full-tree", base],
                                      stderr=subprocess.DEVNULL, timeout=10, env=GIT_ENV)
    entries = listing.split(b"\0")
    if entries[-1] or len(entries) - 1 > MAX_FILES:
        raise ValueError("invalid Git tree")
    expected = set()
    for entry in entries[:-1]:
        meta, raw_name = entry.split(b"\t", 1)
        mode, kind, oid = meta.decode("ascii").split()
        name = raw_name.decode("utf-8")
        rel = PurePosixPath(name)
        if (kind != "blob" or mode not in ("100644", "100755") or not HEX40.fullmatch(oid)
                or not rel.parts or rel.is_absolute() or ".." in rel.parts or name != rel.as_posix()
                or any(x.lower() == ".git" for x in rel.parts) or name in expected):
            raise ValueError("unsupported Git tree entry")
        path = target.joinpath(*rel.parts)
        if not path.is_file() or path.is_symlink():
            raise ValueError("snapshot missing Git blob")
        data = path.read_bytes()
        actual = sha1(b"blob " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest()
        if actual != oid or bool(path.stat().st_mode & 0o111) != (mode == "100755"):
            raise ValueError("snapshot Git blob mismatch")
        expected.add(name)
    actual_paths = {p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()}
    if actual_paths != expected:
        raise ValueError("snapshot contains unexpected files")


def replace_files(root, proposal, scope):
    """Verify exact existing source bytes before any replacement in the copy."""
    items = proposal["files"]
    if not isinstance(items, list) or not 2 <= len(items) <= 5:
        raise ValueError("invalid replacement count")
    checked = []
    seen = set()
    for item in items:
        name = item["path"]
        p = PurePosixPath(name)
        if (name != p.as_posix() or name not in scope or name in seen or p.is_absolute() or ".." in p.parts
                or not p.parts or any(x.lower() == ".git" for x in p.parts)):
            raise ValueError("replacement outside scope")
        path = root.joinpath(*p.parts)
        if not path.is_file() or path.is_symlink() or any(x.is_symlink() for x in path.parents if x != root.parent):
            raise ValueError("unsafe replacement target")
        if file_hash(path) != scope[name] or item["before_sha256"] != scope[name]:
            raise ValueError("stale source")
        checked.append((path, item["content"].encode("utf-8")))
        seen.add(name)
    if sum(len(body) for _, body in checked) > 30000:
        raise ValueError("replacement too large")
    for path, body in checked:
        path.write_bytes(body)


class PodmanRunner:
    """No pull, no network, no host secrets, no writable source mount."""
    def __init__(self, image, *, approved=False, executable="/usr/bin/podman", timeout=120):
        if (approved is not True or not re.fullmatch(r"sha256:[0-9a-f]{64}", image)
                or not os.path.isabs(executable) or not os.path.isfile(executable)
                or not 1 <= timeout <= 300 or os.geteuid() == 0):
            raise ValueError("isolated runner unavailable")
        self.image, self.executable, self.timeout = image, executable, timeout
        info = subprocess.run([executable, "--remote=false", "info", "--format", "{{.Host.Security.Rootless}}"],
                              capture_output=True, text=True, timeout=10, check=True)
        if info.stdout.strip() != "true":
            raise ValueError("rootless runner required")

    def command(self, name, source, trusted, argv):
        if not argv or not isinstance(argv, tuple) or not all(isinstance(x, str) for x in argv) or not argv[0].startswith("/"):
            raise ValueError("trusted absolute test command required")
        return [self.executable, "--remote=false", "run", "--rm", "--name", name,
                "--pull=never", "--network=none", "--http-proxy=false", "--read-only",
                "--read-only-tmpfs=false", "--cap-drop=all", "--security-opt=no-new-privileges",
                "--userns=keep-id", f"--user={os.getuid()}:{os.getgid()}",
                "--image-volume=ignore", "--pids-limit=64", "--memory=512m", "--cpus=1",
                "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777", "--log-driver=none",
                "--env=PYTHONDONTWRITEBYTECODE=1", "--env=HOME=/tmp", "--workdir=/work",
                "--volume", str(source)+":/work:ro", "--volume", str(trusted)+":/checks:ro",
                "--entrypoint", argv[0], self.image, *argv[1:]]

    def run(self, source, trusted, argv):
        name = "engineering-" + uuid.uuid4().hex
        try:
            result = subprocess.run(self.command(name, source, trusted, argv),
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    stdin=subprocess.DEVNULL, timeout=self.timeout)
            return result.returncode
        finally:
            subprocess.run([self.executable, "--remote=false", "rm", "-f", "--ignore", name],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=True)


def make_verifier(project, repo, scope, trusted, regression, suite, runner, result_type):
    """Trusted operator selects read-only external checks and exact repo; model selects neither."""
    repo, trusted = Path(repo).resolve(strict=True), Path(trusted).resolve(strict=True)
    if project not in ("msk", "aiautoupdate") or not trusted.is_dir() or trusted.is_relative_to(repo) or repo.is_relative_to(trusted):
        raise ValueError("independent checks directory required")
    if not repo.is_dir() or not isinstance(runner, PodmanRunner):
        raise ValueError("isolated runner required")
    scope = dict(scope)

    def verify(base, candidate, proposal):
        if not isinstance(base, str) or not HEX40.fullmatch(base) or candidate != fingerprint({"base": base, "project": project, "proposal": proposal}):
            raise ValueError("candidate binding mismatch")
        with TemporaryDirectory(prefix="engineering-verify-") as tmp:
            root = Path(tmp)
            archive, baseline, patched = root/"snapshot.tar", root/"baseline", root/"candidate"
            baseline.mkdir(); patched.mkdir()
            kind = subprocess.check_output(["git", "-C", str(repo), "cat-file", "-t", base],
                                           stderr=subprocess.DEVNULL, timeout=10, text=True, env=GIT_ENV).strip()
            if kind != "commit":
                raise ValueError("base must be a commit")
            with archive.open("wb") as out:
                subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", base],
                               stdout=out, stderr=subprocess.DEVNULL, timeout=30, check=True, env=GIT_ENV)
            if archive.stat().st_size > MAX_ARCHIVE:
                raise ValueError("snapshot too large")
            unpack(archive, baseline); unpack(archive, patched)
            verify_snapshot(repo, base, baseline); verify_snapshot(repo, base, patched)
            replace_files(patched, proposal, scope)
            # Bind the independently reviewed check bundle, not just its command.
            check_files = sorted(trusted.rglob("*"))
            if any(p.is_symlink() or not (p.is_file() or p.is_dir()) for p in check_files):
                raise ValueError("unsafe check bundle")
            if len(check_files) > MAX_FILES or sum(p.stat().st_size for p in check_files if p.is_file()) > MAX_ARCHIVE:
                raise ValueError("check bundle too large")
            checks = {str(p.relative_to(trusted)): file_hash(p) for p in check_files if p.is_file()}
            check_copy = root/"checks"
            check_copy.mkdir()
            for p in check_files:
                dest = check_copy/p.relative_to(trusted)
                if p.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(p, dest)
                    dest.chmod(0o644)
            if any(file_hash(check_copy/p) != h for p,h in checks.items()):
                raise ValueError("check bundle changed")
            # Only the independently reviewed defect-specific exit code reproduces the baseline.
            before = runner.run(baseline, check_copy, regression)
            after = runner.run(patched, check_copy, regression) if before == REPRODUCED_EXIT else None
            full = runner.run(patched, check_copy, suite) if after == 0 else None
            evidence = fingerprint({"base":base,"candidate":candidate,"image":runner.image,
                                    "checks":checks,"regression":regression,"suite":suite,"exit_codes":[before,after,full]})
            return result_type(base, candidate, evidence, before == REPRODUCED_EXIT, after == 0, full == 0)
    return verify
