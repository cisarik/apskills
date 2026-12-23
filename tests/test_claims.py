import unittest

from apskills import claims


def values(text):
    return {item.field: item.normalized for item in claims.scan_header(text)}


class HeaderScanTest(unittest.TestCase):
    def test_one_field_per_line(self):
        found = claims.scan_header("# Title\n\nPhase: planning\nstatus: PASS\n")
        self.assertEqual(
            [(item.field, item.raw, item.line, item.form) for item in found],
            [("phase", "planning", 3, "line"), ("status", "PASS", 4, "line")],
        )

    def test_collapsed_line(self):
        found = claims.scan_header(
            "Report for ORCHESTRATOR_CHAT\n"
            "Worker session ordinal: 02 Worker exchange ordinal: 01 "
            "Phase: implementation status: PASS Start HEAD: unborn (no commits)"
        )
        self.assertEqual({item.form for item in found}, {"collapsed"})
        self.assertEqual({item.line for item in found}, {2})
        self.assertEqual(
            [item.normalized for item in found],
            ["02", "01", "implementation", "PASS", "unborn (no commits)"],
        )

    def test_non_breaking_space_and_emphasis(self):
        found = claims.scan_header("Phase:\u00a0correction Status:\u00a0**BLOCKED**")
        self.assertEqual(found[1].raw, "**BLOCKED**")
        self.assertEqual(found[1].normalized, "BLOCKED")

    def test_line_must_begin_with_a_known_label(self):
        self.assertEqual(values("The status: PASS\n- Phase: planning\n"), {})
        self.assertEqual(values("Unknown: x status: PASS\n"), {})

    def test_label_is_not_matched_inside_a_longer_label(self):
        self.assertEqual(values("Post-Phase: x\nPlanning cycle effect: none\n"), {})

    def test_scan_stops_at_a_later_heading(self):
        self.assertEqual(
            values("# Title\nPhase: planning\n## Body\nstatus: PASS\n"),
            {"phase": "planning"},
        )

    def test_scan_stops_after_the_line_limit(self):
        last = "\n" * (claims.MAX_HEADER_LINES - 1) + "status: PASS"
        self.assertEqual(values(last), {"status": "PASS"})
        self.assertEqual(values("\n" + last), {})

    def test_fenced_fields_are_ignored(self):
        text = (
            "````text\nstatus: PASS\n```\nstatus: PASS\n````\n"
            "~~~\nPhase: audit\n~~~\nPhase: planning\n"
        )
        self.assertEqual(values(text), {"phase": "planning"})

    def test_unclosed_fence_hides_the_rest(self):
        self.assertEqual(values("```\nstatus: PASS\n"), {})

    def test_carriage_returns(self):
        self.assertEqual(values("Phase: planning\r\n"), {"phase": "planning"})


class NormalizationTest(unittest.TestCase):
    def test_constrained_values_are_never_guessed(self):
        for line in (
            "status: PASS.",
            "status: pass",
            "status:",
            "Worker session ordinal: 1",
            "Worker session ordinal: 00",
            "Worker session ordinal: \u0660\u0661",
            "Worker session target: current-worker-session (as prompted)",
            "Native planning mode: required | not-used",
            "Logical whole identity: Demo Whole",
        ):
            with self.subTest(line=line):
                self.assertEqual(
                    [item.normalized for item in claims.scan_header(line)], [None]
                )

    def test_surrounding_marks_only(self):
        self.assertEqual(values("Phase: **`audit`**"), {"phase": "audit"})
        self.assertEqual(values("Phase: **a** b **c**"), {"phase": "**a** b **c**"})
        self.assertEqual(values("Phase: **"), {"phase": "**"})

    def test_long_value_is_cut_and_not_normalized(self):
        limit = claims.MAX_CLAIM_CHARACTERS
        exact, long = claims.scan_header(
            f"Phase: {'x' * limit}\nTask identity: {'x' * (limit + 1)}"
        )
        self.assertFalse(exact.truncated)
        self.assertEqual(exact.normalized, "x" * limit)
        self.assertTrue(long.truncated)
        self.assertEqual((long.raw, long.normalized), ("x" * limit, None))

    def test_agreed_value(self):
        same = claims.scan_header("Phase: audit\nPhase: `audit`\n")
        self.assertEqual(claims.agreed_value(same, "phase"), "audit")
        different = claims.scan_header("Phase: audit\nPhase: planning\n")
        self.assertIsNone(claims.agreed_value(different, "phase"))
        self.assertIsNone(claims.agreed_value([], "phase"))


class ReportHeadingTest(unittest.TestCase):
    def test_exact_first_line(self):
        self.assertTrue(claims.has_report_heading(claims.REPORT_HEADING))
        self.assertTrue(claims.has_report_heading(claims.REPORT_HEADING + "\nx"))
        for text in (
            "",
            "Report for ORCHESTRATOR_CHAT",
            "\n" + claims.REPORT_HEADING,
            claims.REPORT_HEADING + " extra",
        ):
            with self.subTest(text=text):
                self.assertFalse(claims.has_report_heading(text))


class ClaimLimitTest(unittest.TestCase):
    def collapsed(self, count):
        return " ".join(["status: PASS"] * count)

    def test_claim_limit_boundary(self):
        exact = claims.scan_header(self.collapsed(claims.MAX_CLAIMS_PER_ARTIFACT))
        self.assertEqual(len(exact), claims.MAX_CLAIMS_PER_ARTIFACT)
        with self.assertRaises(claims.ClaimsError) as caught:
            claims.scan_header(self.collapsed(claims.MAX_CLAIMS_PER_ARTIFACT + 1))
        self.assertEqual(caught.exception.code, "too-many-claims")

    def test_repeated_labels_do_not_grow_without_bound(self):
        text = ("status: PASS " * 20000).strip()
        self.assertGreater(len(text), 100000)
        with self.assertRaises(claims.ClaimsError) as caught:
            claims.scan_header(text)
        self.assertEqual(caught.exception.code, "too-many-claims")


if __name__ == "__main__":
    unittest.main()
