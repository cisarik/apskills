import os
import time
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
    run_ingest,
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
        self.refuse("unsupported-git-layout", self.repo.path, commit)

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


class ContainmentTest(RepositoryTestCase):
    def donor(self):
        other = Repository(self.temporary / "donor")
        commit = other.commit({"00_notes.md": "CANARY-FROM-DONOR"})
        return other, commit

    def refuse_before_git(self, repo, commit, code):
        with mock.patch.object(
            GitSource, "_execute", side_effect=AssertionError("git ran")
        ):
            with self.assertRaises(SourceError) as caught:
                GitSource(str(repo), commit)
        self.assertEqual(caught.exception.code, code)

    def test_gitdir_file_is_refused_before_git(self):
        donor, commit = self.donor()
        victim = self.repo.path
        self.repo.commit({"00_notes.md": "local"})
        git_dir = victim / ".git"
        git_dir.rename(victim / ".git.real")
        (victim / ".git").write_text(f"gitdir: {donor.path / '.git'}\n")
        self.refuse_before_git(victim, commit, "unsupported-git-layout")

    def test_gitdir_symlink_is_refused_before_git(self):
        donor, commit = self.donor()
        victim = self.repo.path
        self.repo.commit({"00_notes.md": "local"})
        git_dir = victim / ".git"
        git_dir.rename(victim / ".git.real")
        (victim / ".git").symlink_to(donor.path / ".git")
        self.refuse_before_git(victim, commit, "unsupported-git-layout")

    def test_commondir_redirection_is_refused_before_git(self):
        donor, commit = self.donor()
        self.repo.commit({"00_notes.md": "local"})
        (self.repo.path / ".git" / "commondir").write_text(str(donor.path / ".git"))
        self.refuse_before_git(self.repo.path, commit, "unsupported-git-layout")

    def test_symlinked_object_store_is_refused_before_git(self):
        donor, commit = self.donor()
        self.repo.commit({"00_notes.md": "local"})
        objects = self.repo.path / ".git" / "objects"
        objects.rename(self.repo.path / ".git" / "objects.real")
        objects.symlink_to(donor.path / ".git" / "objects")
        self.refuse_before_git(self.repo.path, commit, "git-metadata-symlink")

    def test_alternates_declaration_is_refused_without_opening_target(self):
        donor, commit = self.donor()
        self.repo.commit({"00_notes.md": "local"})
        info = self.repo.path / ".git" / "objects" / "info"
        info.mkdir(exist_ok=True)
        missing = self.temporary / "absent-alternate-objects"
        (info / "alternates").write_text(str(missing) + "\n")
        self.assertFalse(missing.exists())
        self.refuse_before_git(self.repo.path, commit, "git-alternates")
        self.assertFalse(missing.exists())

    def test_http_alternates_are_refused_before_git(self):
        commit = self.repo.commit({"00_notes.md": "local"})
        info = self.repo.path / ".git" / "objects" / "info"
        info.mkdir(exist_ok=True)
        (info / "http-alternates").write_text("https://example.invalid/objects\n")
        self.refuse_before_git(self.repo.path, commit, "git-alternates")

    def test_alternate_only_blob_is_refused(self):
        donor, commit = self.donor()
        blob = donor.blob("CANARY-FROM-DONOR")
        self.repo.commit({"00_notes.md": "placeholder"})
        victim_blob = self.repo.blob("placeholder")
        if self.repo.loose_path(victim_blob).exists():
            self.repo.remove_object(victim_blob)
        info = self.repo.path / ".git" / "objects" / "info"
        info.mkdir(exist_ok=True)
        (info / "alternates").write_text(str(donor.path / ".git" / "objects") + "\n")
        self.assertTrue(donor.loose_path(blob).exists())
        self.refuse_before_git(self.repo.path, commit, "git-alternates")
        result = run_ingest(self.repo.path, commit)
        self.assertEqual(result.returncode, 3)
        self.assertEqual(result.stdout, b"")
        self.assertTrue(result.stderr.startswith(b"apskills: git-alternates"))

    def test_grafts_are_refused_before_git(self):
        commit = self.repo.commit({"00_notes.md": "local"})
        info = self.repo.path / ".git" / "info"
        info.mkdir(exist_ok=True)
        (info / "grafts").write_text(commit + "\n")
        self.refuse_before_git(self.repo.path, commit, "git-grafts")

    def test_symlinked_config_is_refused_before_git(self):
        donor, _commit = self.donor()
        commit = self.repo.commit({"00_notes.md": "local"})
        config = self.repo.path / ".git" / "config"
        config.unlink()
        config.symlink_to(donor.path / ".git" / "config")
        self.refuse_before_git(self.repo.path, commit, "git-metadata-symlink")

    def test_ordinary_standalone_repository_still_opens(self):
        commit = self.repo.commit({"00_notes.md": "x"})
        source = GitSource(str(self.repo.path), commit)
        self.assertEqual(source.commit, commit)
        (entry,) = source.entries(source.tree_at(WHOLE))
        self.assertEqual(source.read_blob(entry), b"x")


class IncludeConfigTest(RepositoryTestCase):
    def append_config(self, text):
        path = self.repo.path / ".git" / "config"
        path.write_text(path.read_text() + text)

    def refuse_include(self, commit):
        with mock.patch.object(
            GitSource, "_execute", side_effect=AssertionError("git ran")
        ):
            with self.assertRaises(SourceError) as caught:
                GitSource(str(self.repo.path), commit)
        self.assertEqual(caught.exception.code, "config-include")

    def test_include_path_does_not_open_external_config(self):
        commit = self.repo.commit({"00_notes.md": "x"})
        external = self.temporary / "external.cfg"
        marker = self.temporary / "opened"
        external.write_text(f"[core]\n\tfsmonitor = touch '{marker}'\n")
        self.append_config(f"\n[include]\n\tpath = {external}\n")
        self.refuse_include(commit)
        self.assertFalse(marker.exists())

    def test_include_forms_are_refused(self):
        commit = self.repo.commit({"00_notes.md": "x"})
        cases = (
            "\n[INCLUDE]\n\tpath = missing.cfg\n",
            "\n[ include ]\n\tpath = missing.cfg\n",
            '\n[includeIf "gitdir:foo"]\n\tpath = missing.cfg\n',
            "\n[includeIf \"onbranch:main\"]\n\tpath = \"missing.cfg\"\n",
        )
        original = (self.repo.path / ".git" / "config").read_text()
        for text in cases:
            with self.subTest(text=text):
                (self.repo.path / ".git" / "config").write_text(original + text)
                self.refuse_include(commit)

    def test_malformed_and_missing_include_targets_are_not_opened(self):
        commit = self.repo.commit({"00_notes.md": "x"})
        malformed = self.temporary / "malformed.cfg"
        malformed.write_text("[[[not a config")
        original = (self.repo.path / ".git" / "config").read_text()
        (self.repo.path / ".git" / "config").write_text(
            original + f"\n[include]\n\tpath = {malformed}\n"
        )
        self.refuse_include(commit)
        missing = self.temporary / "no-such.cfg"
        (self.repo.path / ".git" / "config").write_text(
            original + f"\n[include]\n\tpath = {missing}\n"
        )
        self.assertFalse(missing.exists())
        self.refuse_include(commit)
        self.assertFalse(missing.exists())

    def test_include_fifo_is_not_opened(self):
        commit = self.repo.commit({"00_notes.md": "x"})
        fifo = self.temporary / "include.fifo"
        os.mkfifo(fifo)
        self.append_config(f"\n[include]\n\tpath = {fifo}\n")
        started = time.monotonic()
        with self.assertRaises(SourceError) as caught:
            GitSource(str(self.repo.path), commit)
        elapsed = time.monotonic() - started
        self.assertEqual(caught.exception.code, "config-include")
        self.assertLess(elapsed, 2)

    def test_ordinary_local_config_is_accepted(self):
        commit = self.repo.commit({"00_notes.md": "x"})
        self.repo.git("config", "core.bare", "false")
        self.assertEqual(GitSource(str(self.repo.path), commit).commit, commit)


class TreeIntegrityTest(RepositoryTestCase):
    def tamper(self, oid, donor_tree):
        body = self.repo.read_raw("tree", donor_tree)
        self.repo.overwrite_loose(oid, "tree", body)

    def test_tampered_intermediate_trees_are_refused(self):
        first = self.repo.commit({"00_notes.md": "original", "01_report_00.md": "status: PASS\n"})
        second = self.repo.commit({"00_notes.md": "changed-outcome"})
        source = GitSource(str(self.repo.path), first)
        original = source.tree_at(WHOLE)
        levels = {
            "projects": self.repo.git("rev-parse", f"{first}:projects"),
            "projects/demo": self.repo.git("rev-parse", f"{first}:projects/demo"),
            "projects/demo/00": self.repo.git("rev-parse", f"{first}:projects/demo/00"),
            WHOLE: original,
        }
        donor = {
            "projects": self.repo.git("rev-parse", f"{second}:projects"),
            "projects/demo": self.repo.git("rev-parse", f"{second}:projects/demo"),
            "projects/demo/00": self.repo.git("rev-parse", f"{second}:projects/demo/00"),
            WHOLE: self.repo.git("rev-parse", f"{second}:{WHOLE}"),
        }
        for path, oid in levels.items():
            with self.subTest(path=path):
                snapshot_bytes = self.repo.loose_path(oid).read_bytes()
                self.tamper(oid, donor[path])
                with self.assertRaises(SourceError) as caught:
                    GitSource(str(self.repo.path), first).tree_at(WHOLE)
                self.assertEqual(caught.exception.code, "object-id-mismatch")
                result = run_ingest(self.repo.path, first)
                self.assertEqual((result.returncode, result.stdout), (3, b""))
                self.assertTrue(result.stderr.startswith(b"apskills: object-id-mismatch"))
                self.repo.loose_path(oid).write_bytes(snapshot_bytes)

    def test_correct_nested_lookup(self):
        commit = self.repo.commit({"nested/file.md": "z", "00_notes.md": "x"})
        source = GitSource(str(self.repo.path), commit)
        tree = source.tree_at(WHOLE)
        entries = source.entries(tree)
        self.assertEqual(
            [entry.path for entry in entries],
            [b"00_notes.md", b"nested/file.md"],
        )
        self.assertEqual(source.read_blob(entries[1]), b"z")


if __name__ == "__main__":
    unittest.main()
