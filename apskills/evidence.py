"""Assemble one logical whole into the versioned evidence document."""

import json
from dataclasses import asdict, dataclass, field

from . import claims as claim_text
from . import layout
from .gitsource import GitSource, SourceError

SCHEMA = "apskills.meta-evidence"
SCHEMA_VERSION = 1
MAX_FILE_BYTES = 1024 * 1024
MAX_WHOLE_BYTES = 16 * 1024 * 1024
MAX_CLAIMS_PER_WHOLE = 4096
MAX_FINDINGS = 8192
MAX_OUTPUT_BYTES = 16 * 1024 * 1024

VIOLATION = "violation"
UNKNOWN = "unknown"
NOTICE = "notice"

KINDS = {
    "missing-prompt": VIOLATION,
    "missing-companion": UNKNOWN,
    "duplicate-prompt": VIOLATION,
    "conflicting-companions": VIOLATION,
    "session-gap": UNKNOWN,
    "exchange-gap": UNKNOWN,
    "report-heading-nonstandard": VIOLATION,
    "metadata-collapsed": VIOLATION,
    "claim-missing": VIOLATION,
    "claim-duplicate": VIOLATION,
    "claim-value-nonstandard": VIOLATION,
    "coordinate-mismatch": VIOLATION,
    "companion-claim-mismatch": VIOLATION,
    "companion-added-separately": VIOLATION,
    "multiple-additions": NOTICE,
    "first-add-unproven": UNKNOWN,
    "unsupported-name": NOTICE,
    "nonstandard-whole-identity": NOTICE,
    "not-decoded": UNKNOWN,
    "file-too-large": UNKNOWN,
    "link-not-followed": NOTICE,
}

_COORDINATES = (
    "logical_whole_identity",
    "worker_session_ordinal",
    "worker_exchange_ordinal",
)
_COMPANION_FIELDS = (
    "worker_session_target",
    "native_planning_mode",
    "phase",
    "task_identity",
)


@dataclass
class Artifact:
    path: str
    role: str
    mode: str
    object: str
    size: int | None
    content: str
    heading: str | None
    claims: list
    first_add: dict


@dataclass
class Exchange:
    session: int
    exchange: int
    prompts: list = field(default_factory=list)
    reports: list = field(default_factory=list)
    interruptions: list = field(default_factory=list)
    coordinate_agreement: str = "incomplete"
    first_add_relation: str = "not-applicable"
    claimed_outcome: str | None = None


class _Findings:
    def __init__(self):
        self._items = []

    def add(self, code, path=None, line=None, exchange=None, **details):
        if len(self._items) >= MAX_FINDINGS:
            raise SourceError("too-many-findings")
        self._items.append(
            {
                "code": code,
                "kind": KINDS[code],
                "path": path,
                "line": line,
                "exchange": exchange
                and {"session": exchange[0], "exchange": exchange[1]},
                "details": details,
            }
        )

    def ordered(self):
        def key(item):
            path = (item["path"] or "").encode("utf-8")
            return path, item["line"] or 0, item["code"], json.dumps(item, sort_keys=True)

        return sorted(self._items, key=key)


def ingest(repo, commit, whole):
    """Return the evidence document for one parsed logical whole."""
    source = GitSource(repo, commit)
    tree = source.tree_at(whole.path)
    entries = source.entries(tree)
    additions = {} if source.shallow else source.additions(whole.path)
    findings = _Findings()

    if not layout.is_standard_identity(whole.identity):
        findings.add("nonstandard-whole-identity")
    if source.shallow:
        findings.add("first-add-unproven", reason="shallow-history")

    artifacts = []
    exchanges = {}
    decoded_bytes = 0
    claim_count = 0
    for entry in entries:
        path, name = _classify(entry, findings)
        coordinates = name.session and (name.session, name.exchange)
        content, heading, claims = "not-read", None, []
        if name.role in layout.EXCHANGE_ROLES + layout.SUPPORTING_ROLES:
            if entry.size > MAX_FILE_BYTES:
                content = "too-large"
                findings.add("file-too-large", path, exchange=coordinates)
            else:
                decoded_bytes += entry.size
                if decoded_bytes > MAX_WHOLE_BYTES:
                    raise SourceError("whole-too-large", whole.path)
                text, reason = _decode(source.read_blob(entry))
                if text is None:
                    content = "not-decoded"
                    findings.add(
                        "not-decoded", path, exchange=coordinates, reason=reason
                    )
                else:
                    content = "decoded"
                    if coordinates:
                        heading, claims = _read_header(
                            text, name, path, whole, findings
                        )
                        claim_count += len(claims)
                        if claim_count > MAX_CLAIMS_PER_WHOLE:
                            raise SourceError("too-many-claims", whole.path)
        artifacts.append(
            Artifact(
                path=path,
                role=name.role,
                mode=entry.mode,
                object=entry.oid,
                size=entry.size,
                content=content,
                heading=heading,
                claims=claims,
                first_add=_first_add(source, additions, entry, path, findings),
            )
        )
        if coordinates:
            exchange = exchanges.setdefault(coordinates, Exchange(*coordinates))
            members = {
                layout.PROMPT: exchange.prompts,
                layout.REPORT: exchange.reports,
                layout.INTERRUPTION: exchange.interruptions,
            }
            members[name.role].append(artifacts[-1])

    ordered = [exchanges[key] for key in sorted(exchanges)]
    for exchange in ordered:
        _relate(source, exchange, whole, findings)
    _find_gaps(exchanges, findings)

    return {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "source": {
            "commit": source.commit,
            "commit_tree": source.commit_tree,
            "whole_path": whole.path,
            "whole_tree": tree,
            "object_format": source.object_format,
            "meta_readme_blob": source.blob_at_root("README.md"),
            "history": "shallow" if source.shallow else "complete",
        },
        "whole": {
            "project": whole.project,
            "archive_sequence": whole.archive_sequence,
            "whole_sequence": whole.whole_sequence,
            "identity": whole.identity,
        },
        "artifacts": [asdict(artifact) for artifact in artifacts],
        "exchanges": [_exchange_record(exchange) for exchange in ordered],
        "findings": findings.ordered(),
    }


def render(document):
    """Render the canonical bytes of an evidence document."""
    text = json.dumps(document, sort_keys=True, ensure_ascii=True, indent=2)
    output = text.encode("ascii") + b"\n"
    if len(output) > MAX_OUTPUT_BYTES:
        raise SourceError("output-too-large")
    return output


def _classify(entry, findings):
    try:
        path, reason = entry.path.decode("utf-8"), "name-not-in-layout"
    except UnicodeDecodeError:
        path, reason = entry.path.decode("utf-8", "backslashreplace"), "name-not-utf-8"
    if not entry.mode.startswith("100"):
        target = "submodule" if entry.mode == "160000" else "symbolic-link"
        findings.add("link-not-followed", path, target=target)
        return path, layout.Name(layout.LINK)
    if reason == "name-not-utf-8":
        name = layout.Name(layout.UNSUPPORTED)
    else:
        name = layout.classify(path)
    if name.role == layout.UNSUPPORTED:
        findings.add("unsupported-name", path, reason=reason)
    return path, name


def _decode(data):
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None, "invalid-utf-8"
    return (None, "nul-byte") if "\0" in text else (text, None)


def _expected_coordinates(name, whole):
    return {
        "logical_whole_identity": whole.identity,
        "worker_session_ordinal": f"{name.session:02d}",
        "worker_exchange_ordinal": f"{name.exchange:02d}",
    }


def _read_header(text, name, path, whole, findings):
    where = {"path": path, "exchange": (name.session, name.exchange)}
    try:
        claims = claim_text.scan_header(text)
    except claim_text.ClaimsError as error:
        raise SourceError(error.code, path) from None

    heading = None
    if name.role == layout.REPORT:
        heading = "standard" if claim_text.has_report_heading(text) else "nonstandard"
        if heading == "nonstandard":
            findings.add("report-heading-nonstandard", line=1, **where)

    for line in sorted({item.line for item in claims if item.form == "collapsed"}):
        findings.add("metadata-collapsed", line=line, **where)

    by_field = {}
    for claim in claims:
        by_field.setdefault(claim.field, []).append(claim)
        if claim_text.is_constrained(claim.field) and claim.normalized is None:
            findings.add(
                "claim-value-nonstandard", line=claim.line, field=claim.field, **where
            )
    for name_of_field, items in by_field.items():
        if len(items) > 1:
            findings.add(
                "claim-duplicate",
                line=items[1].line,
                field=name_of_field,
                count=len(items),
                values_agree=len({item.normalized for item in items}) == 1,
                **where,
            )

    # The layout does not define the header of an interruption record.
    required = () if name.role == layout.INTERRUPTION else _COORDINATES
    if name.role == layout.REPORT:
        required += ("status",)
    for name_of_field in required:
        if name_of_field not in by_field:
            findings.add("claim-missing", field=name_of_field, **where)

    for name_of_field, expected in _expected_coordinates(name, whole).items():
        claimed = claim_text.agreed_value(claims, name_of_field)
        if claimed is not None and claimed != expected:
            findings.add(
                "coordinate-mismatch",
                line=by_field[name_of_field][0].line,
                field=name_of_field,
                expected=expected,
                claimed=claimed,
                **where,
            )
    return heading, claims


def _first_add(source, additions, entry, path, findings):
    if source.shallow:
        return {"status": "unproven", "commits": []}
    commits = additions.get(entry.path, [])
    if not commits:
        findings.add("first-add-unproven", path, reason="no-addition-found")
        return {"status": "unproven", "commits": []}
    if len(commits) > 1:
        findings.add("multiple-additions", path, count=len(commits))
    return {"status": "observed", "commits": commits}


def _relate(source, exchange, whole, findings):
    where = (exchange.session, exchange.exchange)
    companions = exchange.reports + exchange.interruptions
    members = exchange.prompts + companions

    if not exchange.prompts:
        findings.add("missing-prompt", companions[0].path, exchange=where)
    if len(exchange.prompts) > 1:
        findings.add(
            "duplicate-prompt",
            exchange.prompts[1].path,
            exchange=where,
            count=len(exchange.prompts),
        )
    if not companions:
        findings.add("missing-companion", exchange.prompts[0].path, exchange=where)
    if len(companions) > 1:
        findings.add("conflicting-companions", companions[0].path, exchange=where)
    if len(exchange.reports) == 1:
        exchange.claimed_outcome = claim_text.agreed_value(
            exchange.reports[0].claims, "status"
        )

    expected = _expected_coordinates(exchange, whole)
    claimed = [
        (claim_text.agreed_value(member.claims, name), value)
        for member in members
        for name, value in expected.items()
    ]
    if any(value is not None and value != wanted for value, wanted in claimed):
        exchange.coordinate_agreement = "mismatch"
    elif exchange.prompts and companions and all(value for value, _ in claimed):
        exchange.coordinate_agreement = "match"

    if len(exchange.prompts) != 1 or len(companions) != 1:
        return
    prompt, companion = exchange.prompts[0], companions[0]
    for name in _COMPANION_FIELDS:
        issued = claim_text.agreed_value(prompt.claims, name)
        echoed = claim_text.agreed_value(companion.claims, name)
        if issued is not None and echoed is not None and issued != echoed:
            findings.add(
                "companion-claim-mismatch",
                companion.path,
                exchange=where,
                field=name,
                prompt=issued,
                companion=echoed,
            )
    relation = _first_add_relation(source, prompt, companion)
    exchange.first_add_relation = relation
    if relation in ("prompt-first", "companion-first", "divergent"):
        findings.add(
            "companion-added-separately",
            companion.path,
            exchange=where,
            relation=relation,
            prompt_commit=prompt.first_add["commits"][0],
            companion_commit=companion.first_add["commits"][0],
        )


def _first_add_relation(source, prompt, companion):
    ours, theirs = prompt.first_add["commits"], companion.first_add["commits"]
    if not ours or not theirs:
        return "unproven"
    if len(ours) > 1 or len(theirs) > 1:
        return "ambiguous"
    if ours == theirs:
        return "same-commit"
    if source.is_ancestor(ours[0], theirs[0]):
        return "prompt-first"
    if source.is_ancestor(theirs[0], ours[0]):
        return "companion-first"
    return "divergent"


def _find_gaps(exchanges, findings):
    sessions = {}
    for session, exchange in exchanges:
        sessions.setdefault(session, set()).add(exchange)
    for session in range(1, max(sessions, default=0)):
        if session not in sessions:
            findings.add("session-gap", session=session)
    for session, present in sessions.items():
        for exchange in range(1, max(present)):
            if exchange not in present:
                findings.add("exchange-gap", exchange=(session, exchange))


def _exchange_record(exchange):
    return {
        "session": exchange.session,
        "exchange": exchange.exchange,
        "prompts": [item.path for item in exchange.prompts],
        "reports": [item.path for item in exchange.reports],
        "interruptions": [item.path for item in exchange.interruptions],
        "coordinate_agreement": exchange.coordinate_agreement,
        "first_add_relation": exchange.first_add_relation,
        "claimed_outcome": exchange.claimed_outcome,
    }
