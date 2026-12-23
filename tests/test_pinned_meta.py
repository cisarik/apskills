"""Check one real Meta whole at a pinned commit.

Set APSKILLS_META_REPO to a local Meta checkout. Without it this test is
skipped, and a skip is not evidence about the real fixture. The expectations
are handwritten and contain no archive text.
"""

import json
import os
import unittest

from .support import run_ingest

META_REPO = os.environ.get("APSKILLS_META_REPO")
COMMIT = "e72f40daa496e2ec060d3ca7abb27db61afd62b9"
WHOLE = "projects/apskills/00/01-apskills-ap-bootstrap"

FIRST = "17270fed04fabd5d77824f43810d9761edd38604"
SECOND = "d67b5362a71698145ee04c864c45d4734ed6f1a0"

ARTIFACTS = [
    ("00_notes.md", "notes", "0124c9b3468fc02464ceb12c6c51eb7820f8644e", SECOND),
    ("01_planning_00.md", "prompt", "f0e94c901bb95ec008e9cc212d545d675277ff1b", FIRST),
    ("01_report_00.md", "report", "9a1d73e3bfbdb91913d60add7a3cb6206c106d6a", FIRST),
    (
        "02_correction_01.md",
        "prompt",
        "654de17b0b20956a53c8978cc6748e4861343af9",
        COMMIT,
    ),
    (
        "02_implementation_00.md",
        "prompt",
        "115f5fcc49fc05d5e02a2cf62a18806ab3d1cd3f",
        COMMIT,
    ),
    ("02_report_00.md", "report", "7538cec42fd781383c9ec901aa4eb0958e320653", SECOND),
    ("02_report_01.md", "report", "d3b378365223f90fe8ecf074b93fe93105d6c77c", COMMIT),
]

EXCHANGES = [
    (1, 1, ["01_planning_00.md"], ["01_report_00.md"], "PASS", "same-commit"),
    (2, 1, ["02_implementation_00.md"], ["02_report_00.md"], "PASS", "companion-first"),
    (2, 2, ["02_correction_01.md"], ["02_report_01.md"], "BLOCKED", "same-commit"),
]

FINDINGS = [
    (
        "02_report_00.md",
        None,
        "companion-added-separately",
        {
            "relation": "companion-first",
            "prompt_commit": COMMIT,
            "companion_commit": SECOND,
        },
    ),
    ("02_report_00.md", 1, "report-heading-nonstandard", {}),
    ("02_report_00.md", 2, "metadata-collapsed", {}),
    (
        "02_report_01.md",
        3,
        "claim-value-nonstandard",
        {"field": "worker_session_target"},
    ),
    ("02_report_01.md", 3, "metadata-collapsed", {}),
]


@unittest.skipUnless(META_REPO, "APSKILLS_META_REPO is not set")
class PinnedMetaTest(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.result = run_ingest(META_REPO, COMMIT, WHOLE)
        if cls.result.returncode != 0:
            raise AssertionError(cls.result.stderr)
        cls.document = json.loads(cls.result.stdout)

    def test_source(self):
        self.assertEqual(
            self.document["source"],
            {
                "commit": COMMIT,
                "commit_tree": "793fe7df4d767c3991b0b46a04ab647d248b6ef1",
                "whole_path": WHOLE,
                "whole_tree": "4b8448bb99b19a1e0b55f99be580281dff1497d5",
                "object_format": "sha1",
                "meta_readme_blob": "2d8ee5dce23b5db396e03370ccab37ac57da445a",
                "history": "complete",
            },
        )

    def test_artifacts(self):
        self.assertEqual(
            [
                (item["path"], item["role"], item["object"], *item["first_add"]["commits"])
                for item in self.document["artifacts"]
            ],
            ARTIFACTS,
        )

    def test_exchanges(self):
        self.assertEqual(
            [
                (
                    item["session"],
                    item["exchange"],
                    item["prompts"],
                    item["reports"],
                    item["claimed_outcome"],
                    item["first_add_relation"],
                )
                for item in self.document["exchanges"]
            ],
            EXCHANGES,
        )
        self.assertEqual(
            {item["coordinate_agreement"] for item in self.document["exchanges"]},
            {"match"},
        )

    def test_findings(self):
        self.assertEqual(
            [
                (item["path"], item["line"], item["code"], item["details"])
                for item in self.document["findings"]
            ],
            FINDINGS,
        )

    def test_repeated_read_is_identical(self):
        self.assertEqual(run_ingest(META_REPO, COMMIT, WHOLE).stdout, self.result.stdout)


if __name__ == "__main__":
    unittest.main()
