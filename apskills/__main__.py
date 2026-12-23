"""Command line entry point: python3 -m apskills."""

import sys

# This file must stay parseable by older interpreters so that they reach the
# message below. Import nothing from the package before this check.
if sys.version_info < (3, 12):
    sys.stderr.write(
        "apskills: Python 3.12 or newer is required; this is Python %d.%d.%d\n"
        % sys.version_info[:3]
    )
    sys.exit(2)

import argparse

from . import evidence, gitsource, layout


def _parser():
    parser = argparse.ArgumentParser(prog="apskills", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser(
        "ingest",
        allow_abbrev=False,
        help="print one Meta logical whole as a JSON evidence document",
    )
    ingest.add_argument("--repo", required=True, help="local repository root")
    ingest.add_argument("--commit", required=True, help="full commit object ID")
    ingest.add_argument(
        "--whole",
        required=True,
        help="projects/<project>/<NN>/<NN>-<identity>",
    )
    return parser


def _fail(status, code, subject):
    detail = ": " + ascii(subject) if subject else ""
    sys.stderr.write("apskills: %s%s\n" % (code, detail))
    return status


def main(arguments=None):
    options = _parser().parse_args(arguments)
    if not options.repo or "\0" in options.repo:
        return _fail(2, "invalid-repository-path", options.repo)
    if not gitsource.is_full_oid(options.commit):
        return _fail(2, "commit-id-not-full", options.commit)
    whole = layout.parse_whole(options.whole)
    if whole is None:
        return _fail(2, "invalid-whole-path", options.whole)
    try:
        output = evidence.render(evidence.ingest(options.repo, options.commit, whole))
    except gitsource.SourceError as error:
        return _fail(3, error.code, error.subject)
    sys.stdout.buffer.write(output)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
