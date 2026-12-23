"""Names used by the current Meta storage layout.

A name says where evidence was stored. It does not prove what happened.
"""

import re
from dataclasses import dataclass

PROMPT = "prompt"
REPORT = "report"
INTERRUPTION = "interruption"
NOTES = "notes"
HANDOUT = "handout"
CLOSURE = "closure"
LINK = "link"
UNSUPPORTED = "unsupported"

EXCHANGE_ROLES = (PROMPT, REPORT, INTERRUPTION)
SUPPORTING_ROLES = (NOTES, HANDOUT, CLOSURE)

_KEBAB = r"[a-z0-9]+(?:-[a-z0-9]+)*"
_WHOLE = re.compile(
    r"projects/([A-Za-z0-9][A-Za-z0-9._-]*)/([0-9]{2})/"
    r"([0-9]{2})-([A-Za-z0-9][A-Za-z0-9._-]*)"
)
_EXCHANGE = re.compile(rf"([0-9]{{2}})_({_KEBAB})_([0-9]{{2}})\.md")
_SUPPORTING = re.compile(r"[0-9]{2}_(handout|closure)\.md")
_IDENTITY = re.compile(_KEBAB)


@dataclass(frozen=True)
class Whole:
    path: str
    project: str
    archive_sequence: str
    whole_sequence: str
    identity: str


@dataclass(frozen=True)
class Name:
    role: str
    session: int | None = None
    exchange: int | None = None


def parse_whole(path):
    """Parse a logical-whole path, or return None when it is not exact."""
    match = _WHOLE.fullmatch(path)
    return Whole(path, *match.groups()) if match else None


def is_standard_identity(identity):
    return _IDENTITY.fullmatch(identity) is not None


def classify(path):
    """Classify a path relative to its logical whole."""
    if path == "00_notes.md":
        return Name(NOTES)
    match = _SUPPORTING.fullmatch(path)
    if match:
        return Name(match[1])
    match = _EXCHANGE.fullmatch(path)
    if match is None:
        return Name(UNSUPPORTED)
    phase = match[2]
    if phase in SUPPORTING_ROLES:
        return Name(UNSUPPORTED)
    # The stored index is zero-based; the Worker exchange ordinal is not.
    session, exchange = int(match[1]), int(match[3]) + 1
    if session == 0 or exchange > 99:
        return Name(UNSUPPORTED)
    role = phase if phase in (REPORT, INTERRUPTION) else PROMPT
    return Name(role, session, exchange)
