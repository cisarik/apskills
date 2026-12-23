"""Synthetic Git repositories and helpers shared by the tests."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WHOLE = "projects/demo/00/01-demo-whole"
IDENTITY = "demo-whole"

FILE = "100644"
SYMLINK = "120000"
SUBMODULE = "160000"


def prompt(session="01", exchange="01", **changes):
    fields = {
        "Logical whole identity": IDENTITY,
        "Worker session ordinal": session,
        "Worker exchange ordinal": exchange,
        "Worker session target": "fresh-worker-session",
        "Native planning mode": "required",
        "Phase": "planning",
        "Task identity": "DEMO-TASK",
    }
    return "# Demo task\n\n" + _header(fields, changes)


def report(session="01", exchange="01", **changes):
    fields = {
        "Logical whole identity": IDENTITY,
        "Worker session ordinal": session,
        "Worker exchange ordinal": exchange,
        "Worker session target": "fresh-worker-session",
        "Native planning mode": "required",
        "Phase": "planning",
        "Task identity": "DEMO-TASK",
        "status": "PASS",
    }
    return "### Report for ORCHESTRATOR_CHAT\n\n" + _header(fields, changes)


def _header(fields, changes):
    """Render fields; a change of None removes one, underscores mean spaces."""
    for name, value in changes.items():
        label = next(key for key in fields if key.replace(" ", "_") == name)
        if value is None:
            del fields[label]
        else:
            fields[label] = value
    return "".join(f"{label}: {value}\n" for label, value in fields.items())


class Repository:
    """A repository built through the index, so any path and mode is possible."""

    def __init__(self, path, object_format="sha1"):
        self.path = Path(path)
        self.path.mkdir(parents=True)
        self._clock = 1_700_000_000
        self.git("init", "-q", "-b", "main", f"--object-format={object_format}")

    def git(self, *arguments, data=None):
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.path),
            "LC_ALL": "C",
            "TZ": "UTC",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
            "GIT_AUTHOR_DATE": f"{self._clock} +0000",
            "GIT_COMMITTER_DATE": f"{self._clock} +0000",
        }
        result = subprocess.run(
            ["git", *arguments],
            cwd=self.path,
            env=env,
            input=data if data is not None else b"",
            capture_output=True,
            check=True,
        )
        return result.stdout.strip().decode()

    def blob(self, content):
        data = content.encode() if isinstance(content, str) else content
        return self.git("hash-object", "-w", "--stdin", data=data)

    def stage(self, files, whole=WHOLE):
        """Stage {name: content | (mode, content) | None for removal}."""
        records = b""
        for name, value in files.items():
            path = os.fsencode(whole) + b"/" if whole else b""
            path += name if isinstance(name, bytes) else name.encode()
            if value is None:
                zero = "0" * len(self.git("hash-object", "--stdin"))
                record = f"0 {zero}\t"
            else:
                mode, content = value if isinstance(value, tuple) else (FILE, value)
                oid = content if mode == SUBMODULE else self.blob(content)
                record = f"{mode} {oid}\t"
            records += record.encode() + path + b"\0"
        self.git("update-index", "-z", "--index-info", data=records)

    def commit(self, files, whole=WHOLE, parents=None):
        """Commit files on top of the given parents, by default on main."""
        self.stage(files, whole)
        self._clock += 60
        tree = self.git("write-tree")
        if parents is None:
            head = self.git("for-each-ref", "--format=%(objectname)", "refs/heads/main")
            parents = [head] if head else []
        flags = [word for parent in parents for word in ("-p", parent)]
        oid = self.git("commit-tree", tree, *flags, "-m", "fixture")
        self.git("update-ref", "refs/heads/main", oid)
        return oid

    def remove_object(self, oid):
        path = self.path / ".git" / "objects" / oid[:2] / oid[2:]
        path.chmod(0o644)
        path.unlink()

    def loose_path(self, oid):
        return self.path / ".git" / "objects" / oid[:2] / oid[2:]

    def overwrite_loose(self, oid, kind, body):
        """Replace a loose object with different bytes under the same ID."""
        raw = f"{kind} {len(body)}\0".encode() + body
        path = self.loose_path(oid)
        path.chmod(0o644)
        path.write_bytes(zlib.compress(raw))

    def read_raw(self, kind, oid):
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.path),
            "LC_ALL": "C",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        result = subprocess.run(
            ["git", "cat-file", kind, oid],
            cwd=self.path,
            env=env,
            capture_output=True,
            check=True,
        )
        return result.stdout


def snapshot(root):
    """Record the type, mode, modification time and content of every path."""
    state = {}
    for path in sorted(Path(root).rglob("*")):
        info = path.lstat()
        digest = None
        if path.is_file() and not path.is_symlink():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        state[str(path)] = (info.st_mode, info.st_mtime_ns, info.st_size, digest)
    return state


def run_cli(*arguments, **env):
    return subprocess.run(
        [sys.executable, "-B", "-m", "apskills", *map(str, arguments)],
        cwd=PROJECT_ROOT,
        env={**os.environ, **env},
        stdin=subprocess.DEVNULL,
        capture_output=True,
    )


def run_ingest(repo, commit, whole=WHOLE, **env):
    return run_cli(
        "ingest", "--repo", repo, "--commit", commit, "--whole", whole, **env
    )


def run_ingest_timeout(repo, commit, timeout, whole=WHOLE):
    return subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "apskills",
            "ingest",
            "--repo",
            str(repo),
            "--commit",
            commit,
            "--whole",
            whole,
        ],
        cwd=PROJECT_ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
    )


class RepositoryTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary = Path(tempfile.mkdtemp(prefix="apskills-test-"))
        self.addCleanup(shutil.rmtree, self.temporary)
        self.repo = Repository(self.temporary / "source")

    def document(self, commit, whole=WHOLE, repo=None):
        result = run_ingest(repo or self.repo.path, commit, whole)
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        return json.loads(result.stdout)

    def assert_refused(self, result, status, code):
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertEqual(result.stdout, b"")
        self.assertTrue(
            result.stderr.startswith(f"apskills: {code}".encode()), result.stderr
        )


def codes(document):
    return sorted(finding["code"] for finding in document["findings"])
