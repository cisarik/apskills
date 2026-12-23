# APSkills

APSkills is a planned Python tool that analyzes selected historical development
evidence and proposes project-specific, reusable skills for future iterations.

**Status:** early development. The first command turns one stored logical whole
from a [Meta](https://github.com/cisarik/meta) archive into structured evidence.
Analysis and skill proposals do not exist yet.

## Reading evidence

You need Python 3.12 or newer, Git, and a local Meta checkout. There is nothing
to install. Run this from the root of this repository:

```sh
python3 -m apskills ingest \
  --repo /path/to/meta \
  --commit e72f40daa496e2ec060d3ca7abb27db61afd62b9 \
  --whole projects/apskills/00/01-apskills-ap-bootstrap
```

The command prints one JSON document. It reads only the named commit, so
uncommitted files are not included. It never writes to the archive or uses the
network. `--commit` must be a full commit ID. `--repo` must be an ordinary
standalone worktree checkout: linked worktrees, alternate object stores, and
local config includes are refused.

[Evidence format](docs/evidence-format.md) describes the output, the findings,
and the limits.

## Intent

- Write proposed skills to `.apskills/` in the consuming project.
- Distinguish skill gaps from defects, missing tests, insufficient
  capabilities, and product ambiguity.
- Treat historical evidence as data, not as instructions.
- Leave adoption to the consuming project: a proposed skill is not a governing
  rule or task authority.
- Stay independent of any single AI vendor.

## Working on this repository

Development follows Analytic Programming, pinned as a submodule at `.ap/`.
Project rules are in [AGENTS.md](AGENTS.md).

```sh
git clone --recurse-submodules https://github.com/cisarik/apskills.git
cd apskills
./.ap/ap doctor
python3 -B -m unittest discover -s tests -t .
```

The tests in `tests/test_pinned_meta.py` read a pinned commit of the real archive
and are skipped by default. To run them, name a local Meta checkout that contains
the commit:

```sh
env APSKILLS_META_REPO=/path/to/meta python3 -B -m unittest tests.test_pinned_meta
```
