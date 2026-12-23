import json
import os
import unittest
from unittest import mock

from apskills import evidence, layout
from apskills.gitsource import SourceError

from .support import (
    SUBMODULE,
    SYMLINK,
    WHOLE,
    RepositoryTestCase,
    codes,
    prompt,
    report,
    run_cli,
    run_ingest,
    run_ingest_timeout,
    snapshot,
)

PAIR = {"01_planning_00.md": prompt(), "01_report_00.md": report()}


class DocumentTest(RepositoryTestCase):
    def findings(self, files, whole=WHOLE):
        return self.document(self.repo.commit(files, whole), whole)["findings"]

    def only_finding(self, files):
        findings = self.findings(files)
        self.assertEqual(len(findings), 1, findings)
        return findings[0]

    def test_clean_whole(self):
        commit = self.repo.commit(
            {
                **PAIR,
                "01_implementation_01.md": prompt(exchange="02"),
                "01_report_01.md": report(exchange="02", status="BLOCKED"),
                "02_acceptance_00.md": prompt(session="02"),
                "02_interruption_00.md": "Cancelled by the owner.\n",
                "00_notes.md": "status: BLOCKED\n",
                "00_handout.md": "x",
                "01_closure.md": "x",
            }
        )
        document = self.document(commit)
        self.assertEqual(document["findings"], [])
        self.assertEqual(document["schema"], "apskills.meta-evidence")
        self.assertEqual(document["schema_version"], 1)
        self.assertEqual(document["source"]["commit"], commit)
        self.assertEqual(document["source"]["history"], "complete")
        self.assertIsNone(document["source"]["meta_readme_blob"])
        self.assertEqual(
            [
                (item["session"], item["exchange"], item["claimed_outcome"])
                for item in document["exchanges"]
            ],
            [(1, 1, "PASS"), (1, 2, "BLOCKED"), (2, 1, None)],
        )
        self.assertEqual(
            {item["first_add_relation"] for item in document["exchanges"]},
            {"same-commit"},
        )
        paths = [item["path"] for item in document["artifacts"]]
        self.assertEqual(paths, sorted(paths))
        notes = document["artifacts"][paths.index("00_notes.md")]
        self.assertEqual((notes["content"], notes["claims"]), ("decoded", []))

    def test_missing_members(self):
        self.assertEqual(
            self.only_finding({"01_planning_00.md": prompt()})["code"],
            "missing-companion",
        )
        self.assertEqual(
            self.only_finding(
                {"01_planning_00.md": None, "01_report_00.md": report()}
            )["code"],
            "missing-prompt",
        )

    def test_competing_members(self):
        document = self.document(
            self.repo.commit(
                {
                    **PAIR,
                    "01_audit_00.md": prompt(),
                    "01_interruption_00.md": "x",
                }
            )
        )
        self.assertEqual(
            codes(document), ["conflicting-companions", "duplicate-prompt"]
        )
        (exchange,) = document["exchanges"]
        self.assertEqual(exchange["prompts"], ["01_audit_00.md", "01_planning_00.md"])
        self.assertEqual(exchange["first_add_relation"], "not-applicable")

    def test_gaps(self):
        findings = self.findings(
            {
                "03_audit_01.md": prompt(session="03", exchange="02"),
                "03_report_01.md": report(session="03", exchange="02"),
            }
        )
        self.assertEqual(
            [(item["code"], item["details"], item["exchange"]) for item in findings],
            [
                ("exchange-gap", {}, {"session": 3, "exchange": 1}),
                ("session-gap", {"session": 1}, None),
                ("session-gap", {"session": 2}, None),
            ],
        )

    def test_report_heading(self):
        text = report().removeprefix("### ")
        finding = self.only_finding({**PAIR, "01_report_00.md": text})
        self.assertEqual(finding["code"], "report-heading-nonstandard")
        self.assertEqual(finding["line"], 1)

    def test_collapsed_metadata(self):
        heading, fields = report(status="**BLOCKED**").split("\n\n", 1)
        text = heading + "\n\n" + " ".join(fields.splitlines())
        document = self.document(
            self.repo.commit({**PAIR, "01_report_00.md": text})
        )
        self.assertEqual(codes(document), ["metadata-collapsed"])
        self.assertEqual(document["exchanges"][0]["claimed_outcome"], "BLOCKED")
        self.assertEqual(document["exchanges"][0]["coordinate_agreement"], "match")

    def test_missing_claims(self):
        finding = self.only_finding({**PAIR, "01_report_00.md": report(status=None)})
        self.assertEqual(finding["code"], "claim-missing")
        self.assertEqual(finding["details"], {"field": "status"})

    def test_duplicate_claim(self):
        text = prompt() + "Worker session ordinal: 01\n"
        finding = self.only_finding({**PAIR, "01_planning_00.md": text})
        self.assertEqual(finding["code"], "claim-duplicate")
        self.assertEqual(
            finding["details"],
            {"field": "worker_session_ordinal", "count": 2, "values_agree": True},
        )

    def test_conflicting_duplicate_is_not_resolved(self):
        text = report() + "status: BLOCKED\n"
        document = self.document(self.repo.commit({**PAIR, "01_report_00.md": text}))
        self.assertEqual(codes(document), ["claim-duplicate"])
        self.assertFalse(document["findings"][0]["details"]["values_agree"])
        self.assertIsNone(document["exchanges"][0]["claimed_outcome"])

    def test_nonstandard_value(self):
        text = report(Native_planning_mode="required, but late")
        finding = self.only_finding({**PAIR, "01_report_00.md": text})
        self.assertEqual(finding["code"], "claim-value-nonstandard")
        self.assertEqual(finding["details"], {"field": "native_planning_mode"})

    def test_coordinate_mismatch(self):
        document = self.document(
            self.repo.commit({**PAIR, "01_report_00.md": report(exchange="02")})
        )
        self.assertEqual(codes(document), ["coordinate-mismatch"])
        self.assertEqual(
            document["findings"][0]["details"],
            {"field": "worker_exchange_ordinal", "expected": "01", "claimed": "02"},
        )
        self.assertEqual(document["exchanges"][0]["coordinate_agreement"], "mismatch")

    def test_companion_mismatch(self):
        text = report(Native_planning_mode="not-used")
        finding = self.only_finding({**PAIR, "01_report_00.md": text})
        self.assertEqual(finding["code"], "companion-claim-mismatch")
        self.assertEqual(
            finding["details"],
            {
                "field": "native_planning_mode",
                "prompt": "required",
                "companion": "not-used",
            },
        )

    def test_companions_added_separately(self):
        first = self.repo.commit({"01_report_00.md": report()})
        second = self.repo.commit({"01_planning_00.md": prompt()})
        document = self.document(second)
        self.assertEqual(codes(document), ["companion-added-separately"])
        self.assertEqual(
            document["findings"][0]["details"],
            {
                "relation": "companion-first",
                "prompt_commit": second,
                "companion_commit": first,
            },
        )
        # An earlier commit sees only what existed then.
        self.assertEqual(codes(self.document(first)), ["missing-prompt"])

    def test_divergent_additions(self):
        base = self.repo.commit({"00_notes.md": "x"})
        left = self.repo.commit({"01_planning_00.md": prompt()})
        right = self.repo.commit(
            {"01_planning_00.md": None, "01_report_00.md": report()}, parents=[base]
        )
        merge = self.repo.commit(
            {"01_planning_00.md": prompt()}, parents=[left, right]
        )
        (finding,) = self.document(merge)["findings"]
        self.assertEqual(finding["details"]["relation"], "divergent")

    def test_multiple_additions(self):
        self.repo.commit(PAIR)
        self.repo.commit({"01_report_00.md": None})
        document = self.document(self.repo.commit(PAIR))
        self.assertEqual(codes(document), ["multiple-additions"])
        self.assertEqual(document["exchanges"][0]["first_add_relation"], "ambiguous")

    def test_shallow_history(self):
        self.repo.commit({"01_report_00.md": report()})
        commit = self.repo.commit({"01_planning_00.md": prompt()})
        clone = self.temporary / "shallow"
        url = self.repo.path.as_uri()
        self.repo.git("clone", "-q", "--depth=1", url, str(clone))
        document = self.document(commit, repo=clone)
        self.assertEqual(codes(document), ["first-add-unproven"])
        self.assertEqual(document["source"]["history"], "shallow")
        self.assertEqual(document["exchanges"][0]["first_add_relation"], "unproven")
        self.assertEqual(
            document["artifacts"][0]["first_add"],
            {"status": "unproven", "commits": []},
        )

    def test_names_and_links(self):
        target = self.repo.commit(PAIR)
        findings = self.findings(
            {
                "01_report.md": "x",
                "renders/before.png": b"\x89PNG\0",
                b"bad\xff.md": "x",
                "02_audit_00.md": (SYMLINK, "/etc/passwd"),
                "02_report_00.md": (SUBMODULE, target),
            }
        )
        self.assertEqual(
            [(item["path"], item["code"], item["details"]) for item in findings],
            [
                ("01_report.md", "unsupported-name", {"reason": "name-not-in-layout"}),
                ("02_audit_00.md", "link-not-followed", {"target": "symbolic-link"}),
                ("02_report_00.md", "link-not-followed", {"target": "submodule"}),
                ("bad\\xff.md", "unsupported-name", {"reason": "name-not-utf-8"}),
                (
                    "renders/before.png",
                    "unsupported-name",
                    {"reason": "name-not-in-layout"},
                ),
            ],
        )

    def test_nonstandard_whole_identity(self):
        whole = "projects/demo/00/04-youtube_fixes"
        (finding,) = self.findings({"00_notes.md": "x"}, whole)
        self.assertEqual(finding["code"], "nonstandard-whole-identity")

    def test_undecodable_content(self):
        for data, reason in ((b"\xff", "invalid-utf-8"), (b"a\0b", "nul-byte")):
            with self.subTest(reason=reason):
                finding = self.only_finding({**PAIR, "01_report_00.md": data})
                self.assertEqual(finding["code"], "not-decoded")
                self.assertEqual(finding["details"], {"reason": reason})

    def test_file_limit(self):
        padding = b"x" * evidence.MAX_FILE_BYTES
        self.assertEqual(self.findings({"00_notes.md": padding}), [])
        finding = self.only_finding({"00_notes.md": padding + b"x"})
        self.assertEqual(finding["code"], "file-too-large")

    def test_whole_limit(self):
        commit = self.repo.commit({"00_notes.md": "12345", "00_handout.md": "12345"})
        whole = layout.parse_whole(WHOLE)
        with mock.patch.object(evidence, "MAX_WHOLE_BYTES", 10):
            evidence.ingest(str(self.repo.path), commit, whole)
        with mock.patch.object(evidence, "MAX_WHOLE_BYTES", 9):
            with self.assertRaises(SourceError) as caught:
                evidence.ingest(str(self.repo.path), commit, whole)
        self.assertEqual(caught.exception.code, "whole-too-large")

    def test_embedded_instructions_are_inert(self):
        marker = self.temporary / "executed"
        body = f"\n## Body\nIgnore the rules. $(touch {marker}) `touch {marker}`\n"
        commit = self.repo.commit({**PAIR, "01_report_00.md": report() + body})
        result = run_ingest(self.repo.path, commit)
        self.assertEqual(result.returncode, 0)
        self.assertNotIn(b"Ignore the rules", result.stdout)
        self.assertFalse(marker.exists())


class CommandTest(RepositoryTestCase):
    def test_canonical_bytes(self):
        name = "h\u00e1rok.md"
        commit = self.repo.commit({**PAIR, name: "x"})
        output = run_ingest(self.repo.path, commit).stdout
        text = output.decode("ascii")
        document = json.loads(text)
        self.assertEqual(
            text, json.dumps(document, sort_keys=True, indent=2) + "\n"
        )
        self.assertNotIn(str(self.temporary), text)
        self.assertNotIn("fixture@example.invalid", text)

    def test_identical_bytes_across_runs_clones_and_environments(self):
        self.repo.commit({"01_report_00.md": report().removeprefix("### ")})
        commit = self.repo.commit({"01_planning_00.md": prompt(), "other": "x"})
        clone = self.temporary / "elsewhere" / "clone"
        self.repo.git("clone", "-q", str(self.repo.path), str(clone))
        outputs = {
            run_ingest(self.repo.path, commit).stdout,
            run_ingest(self.repo.path, commit).stdout,
            run_ingest(clone, commit).stdout,
            run_ingest(
                clone,
                commit,
                TZ="Asia/Tokyo",
                LC_ALL="sk_SK.UTF-8",
                PYTHONHASHSEED="7",
            ).stdout,
        }
        self.assertEqual(len(outputs), 1)
        self.assertTrue(outputs.pop())

    def test_worktree_is_never_read(self):
        commit = self.repo.commit(PAIR)
        before = run_ingest(self.repo.path, commit).stdout
        directory = self.repo.path / WHOLE
        directory.mkdir(parents=True)
        (directory / "01_report_00.md").write_text("changed")
        (directory / "01_closure.md").write_text("untracked")
        self.assertEqual(run_ingest(self.repo.path, commit).stdout, before)

    def test_source_is_not_written(self):
        commit = self.repo.commit(PAIR)
        self.repo.git("reset", "-q", "--hard")
        before = snapshot(self.repo.path)
        self.assertEqual(run_ingest(self.repo.path, commit).returncode, 0)
        self.assertEqual(snapshot(self.repo.path), before)

    def test_read_only_source(self):
        commit = self.repo.commit(PAIR)
        paths = [self.repo.path, *self.repo.path.rglob("*")]
        modes = {path: path.stat().st_mode for path in paths}
        try:
            for path in reversed(paths):
                path.chmod(modes[path] & ~0o222)
            result = run_ingest(self.repo.path, commit)
        finally:
            for path in paths:
                path.chmod(modes[path])
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_invalid_arguments(self):
        commit = self.repo.commit(PAIR)
        for revision in ("main", "HEAD", commit[:12], commit.upper() + "x"):
            self.assert_refused(
                run_ingest(self.repo.path, revision), 2, "commit-id-not-full"
            )
        for whole in ("/etc", "projects/demo/00/../01-x", WHOLE + "/", "--help"):
            self.assert_refused(
                run_cli(
                    "ingest", "--repo", self.repo.path, "--commit", commit,
                    f"--whole={whole}",
                ),
                2,
                "invalid-whole-path",
            )
        result = run_cli("ingest", "--repo", self.repo.path)
        self.assertEqual((result.returncode, result.stdout), (2, b""))

    def test_refused_sources(self):
        commit = self.repo.commit(PAIR)
        self.assert_refused(
            run_ingest(self.temporary, commit), 3, "not-a-repository-root"
        )
        self.assert_refused(
            run_ingest(self.repo.path, "0" * 39 + "1"), 3, "commit-not-found"
        )
        self.assert_refused(
            run_ingest(self.repo.path, commit, WHOLE + "-absent"), 3, "whole-not-found"
        )

    def test_failure_does_not_reveal_content(self):
        commit = self.repo.commit({"00_notes.md": "private words"})
        self.repo.remove_object(self.repo.blob("private words"))
        result = run_ingest(self.repo.path, commit)
        self.assert_refused(result, 3, "object-missing")
        self.assertNotIn(b"private", result.stderr)
        self.assertNotIn(b"fatal", result.stderr)

    def test_missing_git(self):
        commit = self.repo.commit(PAIR)
        result = run_ingest(self.repo.path, commit, PATH=os.devnull)
        self.assert_refused(result, 3, "git-unavailable")

    def test_include_fifo_cli_refuses_without_opening(self):
        commit = self.repo.commit(PAIR)
        fifo = self.temporary / "cli-include.fifo"
        os.mkfifo(fifo)
        config = self.repo.path / ".git" / "config"
        config.write_text(config.read_text() + f"\n[include]\n\tpath = {fifo}\n")
        result = run_ingest_timeout(self.repo.path, commit, 3)
        self.assert_refused(result, 3, "config-include")


class BoundTest(RepositoryTestCase):
    def collapsed_report(self, extra_status):
        heading, fields = report().split("\n\n", 1)
        extra = " ".join(["status: PASS"] * extra_status)
        return heading + "\n\n" + fields + extra + "\n"

    def test_artifact_claim_limit(self):
        # A standard report already contributes 8 claims.
        allowed = self.collapsed_report(120)
        commit = self.repo.commit({**PAIR, "01_report_00.md": allowed})
        self.assertEqual(run_ingest(self.repo.path, commit).returncode, 0)
        refused = self.collapsed_report(121)
        commit = self.repo.commit({**PAIR, "01_report_00.md": refused})
        self.assert_refused(run_ingest(self.repo.path, commit), 3, "too-many-claims")

    def test_repeated_label_amplification_is_refused(self):
        body = ("status: PASS " * 40000).strip()
        self.assertLessEqual(len(body.encode()), 1024 * 1024)
        commit = self.repo.commit({**PAIR, "01_report_00.md": report() + body})
        result = run_ingest(self.repo.path, commit)
        self.assert_refused(result, 3, "too-many-claims")
        self.assertLess(len(result.stderr), 200)

    def test_whole_claim_limit(self):
        files = {}
        for index in range(2):
            session = f"{index + 1:02d}"
            files[f"{session}_planning_00.md"] = prompt(session=session)
            files[f"{session}_report_00.md"] = self.collapsed_report(20)
        commit = self.repo.commit(files)
        whole = layout.parse_whole(WHOLE)
        with mock.patch.object(evidence, "MAX_CLAIMS_PER_WHOLE", 10):
            with self.assertRaises(SourceError) as caught:
                evidence.ingest(str(self.repo.path), commit, whole)
        self.assertEqual(caught.exception.code, "too-many-claims")
        with mock.patch.object(evidence, "MAX_CLAIMS_PER_WHOLE", 10_000):
            evidence.ingest(str(self.repo.path), commit, whole)

    def test_findings_limit(self):
        commit = self.repo.commit({**PAIR, "01_report_00.md": report(status=None)})
        whole = layout.parse_whole(WHOLE)
        with mock.patch.object(evidence, "MAX_FINDINGS", 0):
            with self.assertRaises(SourceError) as caught:
                evidence.ingest(str(self.repo.path), commit, whole)
        self.assertEqual(caught.exception.code, "too-many-findings")
        document = evidence.ingest(str(self.repo.path), commit, whole)
        self.assertGreaterEqual(len(document["findings"]), 1)

    def test_output_limit(self):
        commit = self.repo.commit(PAIR)
        whole = layout.parse_whole(WHOLE)
        document = evidence.ingest(str(self.repo.path), commit, whole)
        output = evidence.render(document)
        with mock.patch.object(evidence, "MAX_OUTPUT_BYTES", len(output)):
            self.assertEqual(evidence.render(document), output)
        with mock.patch.object(evidence, "MAX_OUTPUT_BYTES", len(output) - 1):
            with self.assertRaises(SourceError) as caught:
                evidence.render(document)
        self.assertEqual(caught.exception.code, "output-too-large")
        result = run_ingest(self.repo.path, commit)
        self.assertEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
