"""Bounded, read-only access to one exact commit of a local Git repository.

Everything is read from the object database by object ID. Worktree files are
never opened, links and submodules are never followed, and nothing is fetched.
"""

import hashlib
import os
import re
import select
import shutil
import subprocess
import time
from dataclasses import dataclass

TIMEOUT_SECONDS = 60
MAX_ENTRIES = 512
MAX_LISTING_BYTES = 4 * 1024 * 1024
MAX_HISTORY_BYTES = 64 * 1024 * 1024
MAX_REPLY_BYTES = 64 * 1024

_OID_LENGTH = {"sha1": 40, "sha256": 64}
_FULL_OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

# Repository-local configuration still applies, so every setting that could
# start a helper program or change what the log reports is overridden here.
_OVERRIDES = (
    "advice.graftFileDeprecated=false",
    "core.commitGraph=false",
    "log.follow=false",
    "log.showRoot=true",
    "log.showSignature=false",
)


class SourceError(Exception):
    """The selected source is refused, unavailable, or over a limit."""

    def __init__(self, code, subject=""):
        super().__init__(code)
        self.code = code
        self.subject = subject


@dataclass(frozen=True)
class Entry:
    path: bytes
    mode: str
    oid: str
    size: int | None


def is_full_oid(value):
    return _FULL_OID.fullmatch(value) is not None


class GitSource:
    """One commit in one repository whose root was named explicitly."""

    def __init__(self, repo, commit):
        git = shutil.which("git")
        if git is None:
            raise SourceError("git-unavailable")
        self._git = os.path.abspath(git)
        self._root = os.path.realpath(repo)
        if not os.path.isdir(self._root):
            raise SourceError("repository-not-found", repo)
        self._env = {
            "PATH": os.pathsep.join(
                [os.path.dirname(self._git), "/usr/bin", "/bin"]
            ),
            "LC_ALL": "C",
            "GIT_ALLOW_PROTOCOL": "none",
            "GIT_CEILING_DIRECTORIES": os.path.dirname(self._root),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_GRAFT_FILE": os.devnull,
            "GIT_LITERAL_PATHSPECS": "1",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0",
        }
        self._require_root(repo)
        self.object_format = self._line("rev-parse", "--show-object-format")
        if self.object_format not in _OID_LENGTH:
            raise SourceError("unsupported-object-format", self.object_format)
        if len(commit) != _OID_LENGTH[self.object_format]:
            raise SourceError("commit-id-not-full", commit)
        if self._object_type(commit) != "commit":
            raise SourceError("commit-not-found", commit)
        self.commit = commit
        self.commit_tree = self._line("rev-parse", "--verify", commit + "^{tree}")
        shallow = self._line("rev-parse", "--is-shallow-repository")
        self.shallow = shallow != "false"

    def tree_at(self, path):
        """Return the ID of the tree at an already validated path."""
        try:
            oid = self._line("rev-parse", "--verify", f"{self.commit}:{path}")
        except SourceError as error:
            if error.code != "git-read-failed":
                raise
            raise SourceError("whole-not-found", path) from None
        if self._object_type(oid) != "tree":
            raise SourceError("whole-not-a-directory", path)
        return oid

    def blob_at_root(self, name):
        """Return the ID of a regular root file, or None when it is absent."""
        for entry in self._list(self.commit_tree):
            if entry.path == os.fsencode(name) and entry.mode.startswith("100"):
                return entry.oid
        return None

    def entries(self, tree):
        """List every entry below a tree, ordered by path bytes."""
        entries = self._list(tree, "-r")
        if len(entries) > MAX_ENTRIES:
            raise SourceError("too-many-entries")
        return sorted(entries, key=lambda entry: entry.path)

    def read_blob(self, entry):
        """Read one blob and prove that its content matches its ID."""
        data = self._run("cat-file", "blob", entry.oid, limit=entry.size)
        digest = hashlib.new(self.object_format, b"blob %d\0" % len(data))
        digest.update(data)
        if digest.hexdigest() != entry.oid:
            raise SourceError("object-id-mismatch", entry.oid)
        return data

    def additions(self, directory):
        """Map each path to the commits that added it, ancestors first.

        A merge counts only when the path is absent from all of its parents.
        """
        prefix = os.fsencode(directory) + b"/"
        output = self._run(
            "log",
            "--full-history",
            "--topo-order",
            "--reverse",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            "--no-relative",
            "--no-color",
            "--ignore-submodules=none",
            "--diff-merges=combined",
            "--diff-filter=A",
            "--format=%H",
            "--name-only",
            "-z",
            self.commit,
            "--",
            directory,
            limit=MAX_HISTORY_BYTES,
        )
        added = {}
        commit = None
        for token in output.split(b"\0"):
            token = token.removeprefix(b"\n")
            if token.startswith(prefix):
                added.setdefault(token[len(prefix):], []).append(commit)
            elif token:
                commit = token.decode("ascii")
        return added

    def is_ancestor(self, older, newer):
        status = self._status("merge-base", "--is-ancestor", older, newer)
        if status not in (0, 1):
            raise SourceError("git-read-failed")
        return status == 0

    def _require_root(self, repo):
        try:
            output = self._run("rev-parse", "--show-toplevel")
            top = os.fsdecode(output.removesuffix(b"\n"))
            matches = os.path.samefile(top, self._root)
        except (SourceError, OSError):
            matches = False
        if not matches:
            raise SourceError("not-a-repository-root", repo)

    def _object_type(self, oid):
        try:
            return self._line("cat-file", "-t", oid)
        except SourceError as error:
            if error.code != "git-read-failed":
                raise
            return None

    def _list(self, tree, *options):
        output = self._run(
            "ls-tree", "-l", "-z", *options, tree, limit=MAX_LISTING_BYTES
        )
        entries = []
        for record in output.split(b"\0")[:-1]:
            header, path = record.split(b"\t", 1)
            mode, kind, oid, size = header.decode("ascii").split()
            if kind == "blob" and not size.isdigit():
                raise SourceError("object-missing", oid)
            entries.append(
                Entry(path, mode, oid, int(size) if size.isdigit() else None)
            )
        return entries

    def _line(self, *arguments):
        return self._run(*arguments).decode("utf-8", "replace").strip()

    def _run(self, *arguments, limit=MAX_REPLY_BYTES):
        status, output = self._execute(arguments, limit)
        if status != 0:
            raise SourceError("git-read-failed")
        return output

    def _status(self, *arguments):
        return self._execute(arguments, MAX_REPLY_BYTES)[0]

    def _execute(self, arguments, limit):
        command = [self._git, "--no-pager"]
        for override in _OVERRIDES:
            command += ["-c", override]
        command += arguments
        deadline = time.monotonic() + TIMEOUT_SECONDS
        try:
            process = subprocess.Popen(
                command,
                cwd=self._root,
                env=self._env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            raise SourceError("git-unavailable") from None
        output = bytearray()
        try:
            while True:
                remaining = max(0, deadline - time.monotonic())
                if not select.select([process.stdout], [], [], remaining)[0]:
                    raise SourceError("git-timeout")
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    break
                output += chunk
                if len(output) > limit:
                    raise SourceError("git-output-too-large")
            try:
                status = process.wait(max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                raise SourceError("git-timeout") from None
            return status, bytes(output)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()
