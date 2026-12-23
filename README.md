# APSkills

APSkills is a planned Python tool that analyzes selected historical development
evidence and proposes project-specific, reusable skills for future iterations.

**Status:** project foundation only. There is nothing to install or run yet.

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
```
