"""Extract known metadata claims from the header of a prompt or report.

A claim records what the text says. Whether it is true is a separate question.
"""

import re
from dataclasses import dataclass

REPORT_HEADING = "### Report for ORCHESTRATOR_CHAT"
MAX_HEADER_LINES = 80
MAX_CLAIM_CHARACTERS = 512
MAX_CLAIMS_PER_ARTIFACT = 128


class ClaimsError(Exception):
    """Claim extraction exceeded a documented bound."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code

LABELS = {
    "Logical whole identity": "logical_whole_identity",
    "Worker session ordinal": "worker_session_ordinal",
    "Worker exchange ordinal": "worker_exchange_ordinal",
    "Persistent role identity": "persistent_role_identity",
    "Worker session target": "worker_session_target",
    "Native planning mode": "native_planning_mode",
    "Worker session profile": "worker_session_profile",
    "Phase": "phase",
    "Task identity": "task_identity",
    "Requested client/model": "requested_model",
    "Cooperator-selected route": "selected_route",
    "Planning cycle": "planning_cycle",
    "status": "status",
    "Status": "status",
    "Phase-qualified result": "phase_qualified_result",
    "Result artifact or commit": "result_artifact_or_commit",
    "Result evidence": "result_evidence",
    "Start commit": "start_commit",
    "Start HEAD": "start_commit",
    "End commit": "end_commit",
    "End HEAD": "end_commit",
    "Report justification": "report_justification",
    "Logical-whole closure": "logical_whole_closure",
}

_ORDINAL = r"0[1-9]|[1-9][0-9]"
_CONSTRAINED = {
    "logical_whole_identity": r"[a-z0-9]+(?:-[a-z0-9]+)*",
    "worker_session_ordinal": _ORDINAL,
    "worker_exchange_ordinal": _ORDINAL,
    "worker_session_target": "fresh-worker-session|current-worker-session",
    "native_planning_mode": "required|not-used",
    "status": "PASS|PARTIAL|BLOCKED",
    "report_justification": (
        "new-mutation|new-evidence|new-material-risk|"
        "changed-external-state|final-acceptance|explicit-closure"
    ),
}

# In a str pattern, \s also matches the non-breaking space.
_LABEL = re.compile(
    r"(?<!\S)("
    + "|".join(re.escape(label) for label in sorted(LABELS, key=len, reverse=True))
    + r"):(?=\s|$)"
)
_HEADING = re.compile(r" {0,3}#{1,6}(?:\s|$)")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_WRAPPERS = ("**", "__", "`", "*", "_")


@dataclass(frozen=True)
class Claim:
    field: str
    label: str
    raw: str
    normalized: str | None
    line: int
    form: str
    truncated: bool


def has_report_heading(text):
    return text.split("\n", 1)[0].removesuffix("\r") == REPORT_HEADING


def scan_header(text):
    """Return known claims in reading order.

    The header ends at the first Markdown heading after line 1, or after
    MAX_HEADER_LINES. Fenced blocks are skipped. Only a line that begins with
    a known label is read; further known labels on it start further claims.
    """
    claims = []
    fence = None
    lines = text.split("\n", MAX_HEADER_LINES)[:MAX_HEADER_LINES]
    for number, line in enumerate(lines, 1):
        marker = _FENCE.match(line)
        if fence is not None:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = None
            continue
        if marker:
            fence = marker[1]
            continue
        if number > 1 and _HEADING.match(line):
            break
        labels = list(_LABEL.finditer(line))
        if not labels or labels[0].start() != 0:
            continue
        form = "collapsed" if len(labels) > 1 else "line"
        ends = [label.start() for label in labels[1:]] + [len(line)]
        for label, end in zip(labels, ends):
            if len(claims) >= MAX_CLAIMS_PER_ARTIFACT:
                raise ClaimsError("too-many-claims")
            value = line[label.end():end].strip()
            claims.append(_claim(label[1], value, number, form))
    return claims


def is_constrained(field):
    return field in _CONSTRAINED


def agreed_value(claims, field):
    """Return the one normalized value claimed for a field, else None."""
    values = {claim.normalized for claim in claims if claim.field == field}
    return values.pop() if len(values) == 1 else None


def _claim(label, value, line, form):
    field = LABELS[label]
    truncated = len(value) > MAX_CLAIM_CHARACTERS
    normalized = None if truncated else _normalize(field, value)
    raw = value[:MAX_CLAIM_CHARACTERS]
    return Claim(field, label, raw, normalized, line, form, truncated)


def _normalize(field, value):
    value = _unwrap(value)
    allowed = _CONSTRAINED.get(field)
    if not value or (allowed and not re.fullmatch(allowed, value)):
        return None
    return value


def _unwrap(value):
    for wrapper in _WRAPPERS:
        size = len(wrapper)
        inner = value[size:-size]
        if (
            len(value) > 2 * size
            and value.startswith(wrapper)
            and value.endswith(wrapper)
            and wrapper not in inner
        ):
            return _unwrap(inner.strip())
    return value
