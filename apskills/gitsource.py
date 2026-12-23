"""Bounded, read-only access to one exact commit of a local Git repository.

Everything is read from the object database by object ID. Worktree files are
never opened, links and submodules are never followed, and nothing is fetched.
Only an ordinary standalone worktree repository is accepted. Git metadata is
checked on the filesystem before the first repository-aware Git command.
"""

import hashlib
import os
import re
import select
import shutil
import stat
import subprocess
import time
from dataclasses import dataclass

TIMEOUT_SECONDS = 60
MAX_ENTRIES = 512
MAX_LISTING_BYTES = 4 * 1024 * 1024
MAX_HISTORY_BYTES = 64 * 1024 * 1024
MAX_REPLY_BYTES = 64 * 1024
MAX_CONFIG_BYTES = 1024 * 1024
MAX_OBJECT_BYTES = 4 * 1024 * 1024
MAX_METADATA_NAMES = 65536

_OID_LENGTH = {"sha1": 40, "sha256": 64}
_FULL_OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_FANOUT = re.compile(r"[0-9a-f]{2}")
_HEX = re.compile(r"[0-9a-f]+")
_TREE_MODES = {"40000", "040000"}

# Isolated Git still reads repository-local configuration, so every setting
# that could start a helper program or change what the log reports is
# overridden here. include.* is refused earlier by the filesystem preflight.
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
        self._git_dir = os.path.join(self._root, ".git")
        self._objects = os.path.join(self._git_dir, "objects")
        self._snapshot = None
        self._preflight()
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
        self._require_git_identity()
        self._require_root(repo)
        self.object_format = self._line("rev-parse", "--show-object-format")
        if self.object_format not in _OID_LENGTH:
            raise SourceError("unsupported-object-format", self.object_format)
        if len(commit) != _OID_LENGTH[self.object_format]:
            raise SourceError("commit-id-not-full", commit)
        if self._object_type(commit) != "commit":
            raise SourceError("commit-not-found", commit)
        commit_data = self._verified_object(commit, "commit")
        self.commit = commit
        self.commit_tree = _commit_tree_oid(commit_data, self.object_format)
        self._verified_tree(self.commit_tree)
        shallow = self._line("rev-parse", "--is-shallow-repository")
        self.shallow = shallow != "false"
        self._recheck_metadata()

    def tree_at(self, path):
        """Return the ID of the tree at an already validated path."""
        self._recheck_metadata()
        oid = self.commit_tree
        for segment in path.split("/"):
            entries = _parse_tree(self._verified_tree(oid), self.object_format)
            match = [entry for entry in entries if entry[1] == os.fsencode(segment)]
            if len(match) != 1:
                raise SourceError("whole-not-found", path)
            mode, _name, child = match[0]
            if mode not in _TREE_MODES:
                raise SourceError("whole-not-a-directory", path)
            oid = child
        self._verified_tree(oid)
        return oid

    def blob_at_root(self, name):
        """Return the ID of a regular root file, or None when it is absent."""
        self._recheck_metadata()
        wanted = os.fsencode(name)
        for mode, path, oid in _parse_tree(
            self._verified_tree(self.commit_tree), self.object_format
        ):
            if path == wanted and mode.startswith("100"):
                return oid
        return None

    def entries(self, tree):
        """List every entry below a tree, ordered by path bytes."""
        self._recheck_metadata()
        found = []
        listing = [0]
        self._walk(tree, b"", found, listing)
        if len(found) > MAX_ENTRIES:
            raise SourceError("too-many-entries")
        return sorted(found, key=lambda entry: entry.path)

    def read_blob(self, entry):
        """Read one blob and prove that its content matches its ID."""
        self._recheck_metadata()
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
        self._recheck_metadata()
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
        self._recheck_metadata()
        status = self._status("merge-base", "--is-ancestor", older, newer)
        if status not in (0, 1):
            raise SourceError("git-read-failed")
        return status == 0

    def _preflight(self):
        """Refuse unsupported layouts before any repository-aware Git command.

        The selected source is assumed to stay stable for the duration of one
        read. Detected metadata changes fail closed. This is not atomic
        protection against a concurrent hostile rewrite.
        """
        git_stat = _lstat(self._git_dir)
        if git_stat is None:
            raise SourceError("not-a-repository-root", self._root)
        if stat.S_ISLNK(git_stat.st_mode) or not stat.S_ISDIR(git_stat.st_mode):
            raise SourceError("unsupported-git-layout", ".git")
        if _lstat(os.path.join(self._git_dir, "commondir")) is not None:
            raise SourceError("unsupported-git-layout", "commondir")
        if _lstat(os.path.join(self._git_dir, "gitdir")) is not None:
            raise SourceError("unsupported-git-layout", "gitdir")
        self._require_regular(os.path.join(self._git_dir, "HEAD"), "HEAD")
        self._require_regular(os.path.join(self._git_dir, "config"), "config")
        packed = os.path.join(self._git_dir, "packed-refs")
        packed_stat = _lstat(packed)
        if packed_stat is not None:
            self._require_regular(packed, "packed-refs")
        self._require_directory(self._objects, "objects")
        self._inspect_config(os.path.join(self._git_dir, "config"))
        worktree_config = os.path.join(self._git_dir, "config.worktree")
        if _lstat(worktree_config) is not None:
            self._require_regular(worktree_config, "config.worktree")
            self._inspect_config(worktree_config)
        self._inspect_info()
        self._inspect_refs()
        self._inspect_objects()
        self._snapshot = self._metadata_snapshot()

    def _inspect_config(self, path):
        data = _read_regular(path, MAX_CONFIG_BYTES)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise SourceError("unsupported-git-config", os.path.basename(path)) from None
        if text.startswith("\ufeff"):
            text = text[1:]
        for section, key in _config_keys(text):
            section_key = section.lower()
            if section_key == "include" or section_key.startswith("includeif"):
                raise SourceError("config-include")
            if section_key == "core" and key.lower() == "worktree":
                raise SourceError("unsupported-git-layout", "core.worktree")
            if (
                section_key == "extensions"
                and key.lower() == "worktreeconfig"
            ):
                raise SourceError("unsupported-git-layout", "config.worktree")

    def _inspect_info(self):
        info = os.path.join(self._git_dir, "info")
        info_stat = _lstat(info)
        if info_stat is None:
            return
        self._require_directory(info, "info")
        if _lstat(os.path.join(info, "grafts")) is not None:
            raise SourceError("git-grafts")

    def _inspect_refs(self):
        refs = os.path.join(self._git_dir, "refs")
        refs_stat = _lstat(refs)
        if refs_stat is None:
            return
        self._require_directory(refs, "refs")
        self._reject_symlink_tree(refs, "refs")

    def _inspect_objects(self):
        info = os.path.join(self._objects, "info")
        info_stat = _lstat(info)
        if info_stat is not None:
            self._require_directory(info, "objects/info")
            for name in ("alternates", "http-alternates"):
                if _lstat(os.path.join(info, name)) is not None:
                    raise SourceError("git-alternates", name)
            self._reject_symlink_names(info, "objects/info")
        pack = os.path.join(self._objects, "pack")
        pack_stat = _lstat(pack)
        if pack_stat is not None:
            self._require_directory(pack, "objects/pack")
            self._reject_symlink_names(pack, "objects/pack")
        names = _bounded_names(self._objects)
        for name in names:
            path = os.path.join(self._objects, name)
            entry = _lstat(path)
            if entry is None:
                raise SourceError("git-metadata-changed", "objects")
            if stat.S_ISLNK(entry.st_mode):
                raise SourceError("git-metadata-symlink", "objects")
            if _FANOUT.fullmatch(name):
                if not stat.S_ISDIR(entry.st_mode):
                    raise SourceError("unsupported-git-layout", "objects")
                self._reject_symlink_names(path, "objects")

    def _reject_symlink_tree(self, root, label):
        pending = [root]
        seen = 0
        while pending:
            current = pending.pop()
            for name in _bounded_names(current):
                seen += 1
                if seen > MAX_METADATA_NAMES:
                    raise SourceError("git-metadata-too-large", label)
                path = os.path.join(current, name)
                entry = _lstat(path)
                if entry is None:
                    raise SourceError("git-metadata-changed", label)
                if stat.S_ISLNK(entry.st_mode):
                    raise SourceError("git-metadata-symlink", label)
                if stat.S_ISDIR(entry.st_mode):
                    pending.append(path)

    def _reject_symlink_names(self, directory, label):
        for name in _bounded_names(directory):
            entry = _lstat(os.path.join(directory, name))
            if entry is None:
                raise SourceError("git-metadata-changed", label)
            if stat.S_ISLNK(entry.st_mode):
                raise SourceError("git-metadata-symlink", label)

    def _require_directory(self, path, label):
        entry = _lstat(path)
        if entry is None or stat.S_ISLNK(entry.st_mode) or not stat.S_ISDIR(entry.st_mode):
            if entry is not None and stat.S_ISLNK(entry.st_mode):
                raise SourceError("git-metadata-symlink", label)
            raise SourceError("unsupported-git-layout", label)

    def _require_regular(self, path, label):
        entry = _lstat(path)
        if entry is None:
            raise SourceError("unsupported-git-layout", label)
        if stat.S_ISLNK(entry.st_mode):
            raise SourceError("git-metadata-symlink", label)
        if not stat.S_ISREG(entry.st_mode):
            raise SourceError("unsupported-git-layout", label)

    def _metadata_snapshot(self):
        paths = (
            self._root,
            self._git_dir,
            os.path.join(self._git_dir, "HEAD"),
            os.path.join(self._git_dir, "config"),
            self._objects,
        )
        snapshot = []
        for path in paths:
            entry = _lstat(path)
            if entry is None:
                raise SourceError("git-metadata-changed")
            snapshot.append(
                (
                    path,
                    entry.st_ino,
                    entry.st_dev,
                    entry.st_mode,
                    entry.st_size,
                    entry.st_mtime_ns,
                )
            )
        return tuple(snapshot)

    def _recheck_metadata(self):
        if self._snapshot is None:
            return
        if self._metadata_snapshot() != self._snapshot:
            raise SourceError("git-metadata-changed")
        alternates = os.path.join(self._objects, "info", "alternates")
        http_alternates = os.path.join(self._objects, "info", "http-alternates")
        if _lstat(alternates) is not None or _lstat(http_alternates) is not None:
            raise SourceError("git-alternates")
        if _lstat(os.path.join(self._git_dir, "commondir")) is not None:
            raise SourceError("unsupported-git-layout", "commondir")

    def _require_git_identity(self):
        git_dir = self._absolute_git_path(
            self._line("rev-parse", "--absolute-git-dir")
        )
        common = self._absolute_git_path(
            self._line("rev-parse", "--git-common-dir")
        )
        objects = self._absolute_git_path(
            self._line("rev-parse", "--git-path", "objects")
        )
        try:
            matches = (
                os.path.samefile(git_dir, self._git_dir)
                and os.path.samefile(common, self._git_dir)
                and os.path.samefile(objects, self._objects)
            )
        except OSError:
            matches = False
        if not matches:
            raise SourceError("unsupported-git-layout", "git-identity")

    def _absolute_git_path(self, value):
        if os.path.isabs(value):
            return value
        return os.path.join(self._root, value)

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

    def _verified_object(self, oid, kind):
        if self._object_type(oid) != kind:
            if kind == "commit":
                raise SourceError("commit-not-found", oid)
            raise SourceError("object-missing", oid)
        try:
            data = self._run("cat-file", kind, oid, limit=MAX_OBJECT_BYTES)
        except SourceError as error:
            if error.code != "git-read-failed":
                raise
            if kind == "commit":
                raise SourceError("commit-not-found", oid) from None
            raise SourceError("object-missing", oid) from None
        digest = hashlib.new(self.object_format, b"%s %d\0" % (kind.encode(), len(data)))
        digest.update(data)
        if digest.hexdigest() != oid:
            raise SourceError("object-id-mismatch", oid)
        return data

    def _verified_tree(self, oid):
        return self._verified_object(oid, "tree")

    def _blob_size(self, oid):
        try:
            text = self._line("cat-file", "-s", oid)
        except SourceError as error:
            if error.code != "git-read-failed":
                raise
            raise SourceError("object-missing", oid) from None
        if not text.isdigit():
            raise SourceError("object-missing", oid)
        return int(text)

    def _walk(self, tree, prefix, found, listing):
        data = self._verified_tree(tree)
        listing[0] += len(data)
        if listing[0] > MAX_LISTING_BYTES:
            raise SourceError("git-output-too-large")
        for mode, name, oid in _parse_tree(data, self.object_format):
            path = name if not prefix else prefix + b"/" + name
            if mode in _TREE_MODES:
                self._walk(oid, path, found, listing)
                continue
            size = None if mode == "160000" else self._blob_size(oid)
            found.append(Entry(path, mode.zfill(6), oid, size))
            if len(found) > MAX_ENTRIES:
                raise SourceError("too-many-entries")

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
        command = [
            self._git,
            "--no-pager",
            "--git-dir",
            self._git_dir,
        ]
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


def _lstat(path):
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise SourceError("unsupported-git-layout") from None


def _read_regular(path, limit):
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        raise SourceError("unsupported-git-config", os.path.basename(path)) from None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise SourceError("unsupported-git-config", os.path.basename(path))
        if info.st_size > limit:
            raise SourceError("git-config-too-large")
        data = os.read(descriptor, limit + 1)
    finally:
        os.close(descriptor)
    if len(data) > limit:
        raise SourceError("git-config-too-large")
    return data


def _bounded_names(directory):
    try:
        names = os.listdir(directory)
    except OSError:
        raise SourceError("unsupported-git-layout") from None
    if len(names) > MAX_METADATA_NAMES:
        raise SourceError("git-metadata-too-large")
    return names


def _commit_tree_oid(data, object_format):
    length = _OID_LENGTH[object_format]
    for line in data.split(b"\n"):
        if line.startswith(b"tree "):
            oid = line[5:].decode("ascii", "replace")
            if len(oid) != length or _HEX.fullmatch(oid) is None:
                raise SourceError("git-read-failed")
            return oid
        if not line:
            break
    raise SourceError("git-read-failed")


def _parse_tree(data, object_format):
    oid_length = 20 if object_format == "sha1" else 32
    entries = []
    index = 0
    total = len(data)
    while index < total:
        space = data.find(b" ", index)
        nul = data.find(b"\0", space + 1) if space != -1 else -1
        end = nul + 1 + oid_length
        if space == -1 or nul == -1 or end > total:
            raise SourceError("object-id-mismatch")
        mode = data[index:space].decode("ascii", "replace")
        name = data[space + 1:nul]
        oid = data[nul + 1:end].hex()
        if not mode or not name or b"/" in name or name in (b".", b".."):
            raise SourceError("object-id-mismatch")
        entries.append((mode, name, oid))
        index = end
    return entries


def _config_keys(text):
    """Yield (section, key) from a Git config file without opening includes."""
    continued = False
    logical = ""
    section = ""
    for raw in text.splitlines():
        line = raw if continued else raw
        if continued:
            logical += line
        else:
            logical = line
        if _continues(logical):
            continued = True
            logical = logical[:-1]
            continue
        continued = False
        parsed = _parse_config_line(logical, section)
        if parsed is None:
            continue
        section, key = parsed
        if key is not None:
            yield section, key
    if continued:
        raise SourceError("unsupported-git-config")


def _continues(line):
    count = 0
    for character in reversed(line):
        if character == "\\":
            count += 1
        else:
            break
    return count % 2 == 1


def _parse_config_line(line, section):
    stripped = line.lstrip()
    if not stripped or stripped[0] in "#;":
        return None
    if stripped[0] == "[":
        return _parse_section(stripped), None
    key = []
    index = 0
    while index < len(stripped) and stripped[index] not in " \t=":
        key.append(stripped[index])
        index += 1
    name = "".join(key)
    if not name:
        raise SourceError("unsupported-git-config")
    return section, name


def _parse_section(line):
    index = 1
    while index < len(line) and line[index] in " \t":
        index += 1
    start = index
    while index < len(line) and line[index] not in " \t]\"":
        index += 1
    name = line[start:index]
    if not name:
        raise SourceError("unsupported-git-config")
    rest = line[index:].lstrip()
    if rest.startswith('"'):
        close = _closing_quote(rest)
        rest = rest[close + 1:].lstrip()
    if not rest.startswith("]"):
        raise SourceError("unsupported-git-config")
    return name.split(".", 1)[0]


def _closing_quote(text):
    index = 1
    while index < len(text):
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == '"':
            return index
        index += 1
    raise SourceError("unsupported-git-config")
