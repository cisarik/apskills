import os
import unittest
from unittest import mock

from apskills import gitsource
from apskills.gitsource import GitSource, SourceError

from .support import (
    SUBMODULE,
    SYMLINK,
    WHOLE,
    Repository,
    RepositoryTestCase,
    snapshot,
)


class SourceSelectionTest(RepositoryTestCase):
    def refuse(self, code, repo, commit):
        with self.assertRaises(SourceError) as caught:
            GitSource(str(repo), commit)
        self.assertEqual(caught.exception.code, code)

    def test_only_the_repository_root_is_accepted(self):
        commit = self.repo.commit({"00_notes.md": "x"})
        inside = self.repo.path / "inside"
        inside.mkdir()
        plain = self.temporary / "plain"
        plain.mkdir()
        self.refuse("not-a-repository-root", inside, commit)
        self.refuse("not-a-repository-root", self.repo.path / ".git", commit)
        self.refuse("not-a-repository-root", plain, commit)
        self.refuse("repository-not-found", self.temporary / "absent", commit)
        self.assertEqual(GitSource(str(self.repo.path), commit).commit, commit)

    def test_redirected_worktree_is_refused(self):
        commit = self.repo.commit({"00_notes.md": "x"})
        other = self.temporary / "other"
        other.mkdir()
        self.repo.git("config", "core.worktree", str(other))
        self.refuse("not-a-repository-root", self.repo.path, commit)

    def test_ambient_git_environment_is_ignored(self):
        commit = self.repo.commit({"00_notes.md": "x"})
        other = Repository(self.temporary / "other")
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other.path / ".git")}):
            self.assertEqual(GitSource(str(self.repo.path), commit).commit, commit)

    def test_only_an_existing_commit_is_accepted(self):
        commit = self.repo.commit({"00_notes.md": "x"})
        tree = self.repo.git("rev-parse", "main^{tree}")
        self.repo.git("tag", "-a", "-m", "tag", "v1", commit)
        tag = self.repo.git("rev-parse", "v1")
        for oid in ("0" * 39 + "1", tree, tag):
            self.refuse("commit-not-found", self.repo.path, oid)
        self.refuse("commit-id-not-full", self.repo.path, "0" * 64)

    def test_sha256_repository(self):
        repo = Repository(self.temporary / "sha256", object_format="sha256")
        commit = repo.commit({"00_notes.md": "x"})
        source = GitSource(str(repo.path), commit)
        (entry,) = source.entries(source.tree_at(WHOLE))
        self.assertEqual(source.read_blob(entry), b"x")
        self.refuse("commit-id-not-full", repo.path, commit[:40])

    def test_full_oid_form(self):
        self.assertTrue(gitsource.is_full_oid("a" * 40))
        for value in ("main", "HEAD", "a" * 39, "A" * 40, "a" * 41, "a" * 40 + "\n"):
            with self.subTest(value=value):
                self.assertFalse(gitsource.is_full_oid(value))


class ReadingTest(RepositoryTestCase):
    def source(self, commit):
        return GitSource(str(self.repo.path), commit)

    def test_tree_selection(self):
        source = self.source(self.repo.commit({"00_notes.md": "x"}))
        for path, code in {
            WHOLE + "-absent": "whole-not-found",
            WHOLE + "/00_notes.md": "whole-not-a-directory",
        }.items():
            with self.assertRaises(SourceError) as caught:
                source.tree_at(path)
            self.assertEqual(caught.exception.code, code)

    def test_entries_keep_exact_names_and_modes(self):
        target = self.repo.commit({"00_notes.md": "x"})
        commit = self.repo.commit(
            {
                "link": (SYMLINK, "/etc/passwd"),
                "module": (SUBMODULE, target),
                b"bad\xff\n\tname": "y",
                "nested/file.md": "z",
            }
        )
        source = self.source(commit)
        entries = source.entries(source.tree_at(WHOLE))
        self.assertEqual(
            [(entry.path, entry.mode, entry.size) for entry in entries],
            [
                (b"00_notes.md", "100644", 1),
                (b"bad\xff\n\tname", "100644", 1),
                (b"link", "120000", 11),
                (b"module", "160000", None),
                (b"nested/file.md", "100644", 1),
            ],
        )
        added = source.additions(WHOLE)
        self.assertEqual(added[b"00_notes.md"], [target])
        for entry in entries[1:]:
            self.assertEqual(added[entry.path], [commit])

    def test_entry_limit(self):
        names = [f"file-{number:03d}" for number in range(gitsource.MAX_ENTRIES)]
        source = self.source(self.repo.commit(dict.fromkeys(names, "x")))
        tree = source.tree_at(WHOLE)
        self.assertEqual(len(source.entries(tree)), gitsource.MAX_ENTRIES)
        source = self.source(self.repo.commit({"one-more": "x"}))
        with self.assertRaises(SourceError) as caught:
            source.entries(source.tree_at(WHOLE))
        self.assertEqual(caught.exception.code, "too-many-entries")

    def test_missing_blob(self):
        commit = self.repo.commit({"00_notes.md": "missing content"})
        self.repo.remove_object(self.repo.blob("missing content"))
        source = self.source(commit)
        with self.assertRaises(SourceError) as caught:
            source.entries(source.tree_at(WHOLE))
        self.assertEqual(caught.exception.code, "object-missing")

    def test_partial_clone_is_not_completed(self):
        commit = self.repo.commit({"00_notes.md": "filtered content"})
        self.repo.git("config", "uploadpack.allowFilter", "true")
        clone = self.temporary / "partial"
        url = self.repo.path.as_uri()
        self.repo.git(
            "clone", "-q", "--no-checkout", "--filter=blob:none", url, str(clone)
        )
        before = snapshot(clone)
        source = GitSource(str(clone), commit)
        with self.assertRaises(SourceError) as caught:
            source.entries(source.tree_at(WHOLE))
        self.assertEqual(caught.exception.code, "object-missing")
        self.assertEqual(snapshot(clone), before)

    def test_content_must_match_its_id(self):
        source = self.source(self.repo.commit({"00_notes.md": "x"}))
        (entry,) = source.entries(source.tree_at(WHOLE))
        with mock.patch.object(source, "_run", return_value=b"y"):
            with self.assertRaises(SourceError) as caught:
                source.read_blob(entry)
        self.assertEqual(caught.exception.code, "object-id-mismatch")

    def test_replacement_objects_are_ignored(self):
        commit = self.repo.commit({"00_notes.md": "original"})
        self.repo.git("replace", self.repo.blob("original"), self.repo.blob("fake"))
        source = self.source(commit)
        (entry,) = source.entries(source.tree_at(WHOLE))
        self.assertEqual(source.read_blob(entry), b"original")

    def test_output_and_time_limits(self):
        source = self.source(self.repo.commit({"00_notes.md": "x"}))
        with self.assertRaises(SourceError) as caught:
            source._run("cat-file", "commit", source.commit, limit=10)
        self.assertEqual(caught.exception.code, "git-output-too-large")
        with mock.patch.object(gitsource, "TIMEOUT_SECONDS", 0):
            with self.assertRaises(SourceError) as caught:
                source._run("cat-file", "commit", source.commit)
        self.assertEqual(caught.exception.code, "git-timeout")


class AdditionsTest(RepositoryTestCase):
    def additions(self, commit):
        return GitSource(str(self.repo.path), commit).additions(WHOLE)

    def test_delete_and_add_again(self):
        first = self.repo.commit({"00_notes.md": "x"})
        self.repo.commit({"00_notes.md": None, "other": "x"})
        again = self.repo.commit({"00_notes.md": "x"})
        self.assertEqual(self.additions(again)[b"00_notes.md"], [first, again])

    def test_rename_counts_as_an_addition(self):
        self.repo.commit({"old.md": "same content\n" * 20})
        moved = self.repo.commit({"old.md": None, "new.md": "same content\n" * 20})
        self.assertEqual(self.additions(moved)[b"new.md"], [moved])

    def test_merges(self):
        base = self.repo.commit({"base": "x"})
        left = self.repo.commit({"left": "x"})
        right = self.repo.commit({"left": None, "right": "x"}, parents=[base])
        merge = self.repo.commit(
            {"left": "x", "only-in-merge": "x"}, parents=[left, right]
        )
        added = self.additions(merge)
        self.assertEqual(added[b"left"], [left])
        self.assertEqual(added[b"right"], [right])
        self.assertEqual(added[b"only-in-merge"], [merge])

    def test_repository_configuration_cannot_run_helpers_or_change_history(self):
        first = self.repo.commit({"00_notes.md": "x"})
        marker = self.temporary / "helper-ran"
        helper = self.temporary / "helper"
        helper.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        helper.chmod(0o755)
        signature = "gpgsig -----BEGIN PGP SIGNATURE-----\n \n x\n -----END PGP SIGNATURE-----\n"
        raw = self.repo.git("cat-file", "commit", first)
        head, message = raw.split("\n\n", 1)
        signed = self.repo.git(
            "hash-object", "-t", "commit", "-w", "--stdin",
            data=f"{head}\n{signature}\n{message}\n".encode(),
        )
        for name, value in {
            "log.showSignature": "true",
            "log.showRoot": "false",
            "log.follow": "true",
            "gpg.program": str(helper),
            "diff.external": str(helper),
            "core.fsmonitor": str(helper),
            "core.pager": str(helper),
        }.items():
            self.repo.git("config", name, value)
        self.repo.git("log", "--format=%H", signed)
        self.assertTrue(marker.exists(), "the control must run the helper")
        marker.unlink()
        self.assertEqual(self.additions(signed), {b"00_notes.md": [signed]})
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
