import unittest

from apskills import layout


class WholePathTest(unittest.TestCase):
    def test_exact_path(self):
        whole = layout.parse_whole("projects/demo_app/02/07-some-whole")
        self.assertEqual(
            (whole.project, whole.archive_sequence, whole.whole_sequence),
            ("demo_app", "02", "07"),
        )
        self.assertEqual(whole.identity, "some-whole")

    def test_inexact_paths_are_refused(self):
        for path in (
            "",
            "projects/demo/00",
            "/projects/demo/00/01-whole",
            "projects/demo/00/01-whole/",
            "projects/demo/00/01-whole\n",
            "projects/demo//01-whole",
            "projects/../00/01-whole",
            "projects/demo/00/../01-whole",
            "projects/demo/00/01-..",
            "projects/demo/0/01-whole",
            "projects/demo/00/1-whole",
            "projects\\demo\\00\\01-whole",
            "projects/demo/00/01-whole:README.md",
            "projects/demo/\u0660\u0660/01-whole",
        ):
            with self.subTest(path=path):
                self.assertIsNone(layout.parse_whole(path))

    def test_identity_form(self):
        self.assertTrue(layout.is_standard_identity("light-v15"))
        self.assertFalse(layout.is_standard_identity("youtube_fixes"))


class NameTest(unittest.TestCase):
    def test_exchange_names(self):
        for path, expected in {
            "01_planning_00.md": layout.Name(layout.PROMPT, 1, 1),
            "02_re-acceptance_09.md": layout.Name(layout.PROMPT, 2, 10),
            "01_report_01.md": layout.Name(layout.REPORT, 1, 2),
            "99_interruption_98.md": layout.Name(layout.INTERRUPTION, 99, 99),
        }.items():
            with self.subTest(path=path):
                self.assertEqual(layout.classify(path), expected)

    def test_supporting_names(self):
        for path, role in {
            "00_notes.md": layout.NOTES,
            "00_handout.md": layout.HANDOUT,
            "02_closure.md": layout.CLOSURE,
        }.items():
            with self.subTest(path=path):
                self.assertEqual(layout.classify(path), layout.Name(role))

    def test_unsupported_names(self):
        for path in (
            "01_report.md",
            "01_planning.md",
            "00_planning_00.md",
            "01_planning_99.md",
            "01_handout_00.md",
            "01_closure_00.md",
            "01_notes_00.md",
            "01_notes.md",
            "1_planning_00.md",
            "01_Planning_00.md",
            "01_plan_sk_00.md",
            "x01_report_00.md",
            "01_report_00.md\n",
            "01_report_00.txt",
            "nested/01_report_00.md",
            "00_RUN_MAP.md",
        ):
            with self.subTest(path=path):
                self.assertEqual(
                    layout.classify(path), layout.Name(layout.UNSUPPORTED)
                )


if __name__ == "__main__":
    unittest.main()
