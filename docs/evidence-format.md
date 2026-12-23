# Evidence format

`python3 -m apskills ingest` prints one JSON document that describes one Meta
logical whole at one Git commit. This page defines schema
`apskills.meta-evidence`, version `1`.

The document reports what was stored and what the text claims. It does not
decide whether a claim is true. All archive text is untrusted data.

## Document

| Field | Content |
|---|---|
| `schema`, `schema_version` | `apskills.meta-evidence`, `1` |
| `source` | where the evidence was read from |
| `whole` | `project`, `archive_sequence`, `whole_sequence`, `identity`, taken from the path |
| `artifacts` | every entry below the whole, ordered by path bytes |
| `exchanges` | prompts and their companions, ordered by session and exchange |
| `findings` | observations, ordered by path, line, and code |

The output is ASCII JSON with sorted keys, two-space indentation, and one final
newline. The same commit, history, and version of this tool give the same bytes.

The document contains no file bodies, local paths, run time, or commit author.
To read a body, use the artifact's Git object ID. Claims are copied from the
source, so handle the output with the same care as the archive itself.

### `source`

| Field | Content |
|---|---|
| `commit`, `commit_tree` | the selected commit and its tree |
| `whole_path`, `whole_tree` | the selected directory and its tree |
| `object_format` | `sha1` or `sha256` |
| `meta_readme_blob` | the archive's root `README.md` at that commit, or `null` |
| `history` | `complete`, or `shallow` when the local history is cut off |

### `artifacts`

| Field | Content |
|---|---|
| `path` | path relative to the whole; bytes that are not UTF-8 appear as `\xNN` |
| `role` | `prompt`, `report`, `interruption`, `notes`, `handout`, `closure`, `link`, or `unsupported` |
| `mode`, `object`, `size` | Git mode, object ID, and size; size is `null` for a submodule |
| `content` | `decoded`, `not-decoded`, `too-large`, or `not-read` |
| `heading` | for a decoded report, `standard` or `nonstandard`; otherwise `null` |
| `claims` | header claims of a prompt, report, or interruption |
| `first_add` | `status` (`observed` or `unproven`) and the `commits` that added the path, ancestors first |

Unsupported files and links are listed but never read.

### `claims`

| Field | Content |
|---|---|
| `field` | stable field name |
| `label` | label as written in the file |
| `raw` | value as written, without surrounding space, at most 512 characters |
| `normalized` | value without surrounding emphasis or backticks, or `null` when it is empty, cut, or not an allowed value |
| `line` | line number, starting at 1 |
| `form` | `line`, or `collapsed` when several labels share one line |
| `truncated` | whether `raw` was cut |

The scan covers at most 80 lines and stops at the first Markdown heading after
line 1. It skips fenced blocks. A line counts only when it begins with a known
label, so fields inside lists, tables, or bold labels are not extracted. On a
collapsed line, an unknown label stays part of the value before it. One
artifact may yield at most 128 claims, and one whole at most 4,096 claims.
Exceeding either bound fails the command; claims are not truncated.

### `exchanges`

| Field | Content |
|---|---|
| `session`, `exchange` | ordinals taken from the file name |
| `prompts`, `reports`, `interruptions` | artifact paths |
| `coordinate_agreement` | `match`, `mismatch`, or `incomplete` when a file or claim is missing |
| `first_add_relation` | see below |
| `claimed_outcome` | `PASS`, `PARTIAL`, or `BLOCKED` as claimed by the report, otherwise `null` |

`first_add_relation` compares commit ancestry, not dates:

- `same-commit`: both files were added together
- `prompt-first`, `companion-first`: one was added in an earlier commit
- `divergent`: they were added on separate lines of history
- `ambiguous`: at least one file was added more than once
- `unproven`: the available history cannot show it
- `not-applicable`: there is not exactly one prompt and one companion

## File names

| Name | Role |
|---|---|
| `NN_<phase>_XX.md` | prompt |
| `NN_report_XX.md` | report |
| `NN_interruption_XX.md` | interruption |
| `00_notes.md` | notes |
| `NN_handout.md`, `NN_closure.md` | handout, closure |

`NN` is the Worker session, from `01`. `XX` is a zero-based index, so the
exchange ordinal is `XX + 1`. The phase is lowercase kebab-case. Any other name
is `unsupported` and is never paired by resemblance.

## Findings

Each finding has `code`, `kind`, `path`, `line`, `exchange`, and `details`.
Fields that do not apply are `null`; `details` may be empty.

- `violation`: the content differs from the documented form
- `unknown`: the snapshot cannot establish the fact
- `notice`: context, not a defect

| Code | Kind | Meaning |
|---|---|---|
| `missing-prompt` | violation | a companion has no prompt |
| `missing-companion` | unknown | a prompt has no report or interruption; it may still be open |
| `duplicate-prompt` | violation | several prompts share one exchange |
| `conflicting-companions` | violation | a report and an interruption share one exchange |
| `session-gap`, `exchange-gap` | unknown | a lower ordinal is absent |
| `report-heading-nonstandard` | violation | line 1 is not the standard report heading |
| `metadata-collapsed` | violation | several fields share one line |
| `claim-missing` | violation | the header scan found no such coordinate, or no report status; the text may still state it in a form the scan skips |
| `claim-duplicate` | violation | a field is claimed more than once |
| `claim-value-nonstandard` | violation | a constrained field has another value |
| `coordinate-mismatch` | violation | a claimed coordinate differs from the path |
| `companion-claim-mismatch` | violation | prompt and companion differ in target, mode, phase, or task |
| `companion-added-separately` | violation | prompt and companion were first added in different commits |
| `multiple-additions` | notice | a path was added more than once |
| `first-add-unproven` | unknown | the available history does not show the addition |
| `unsupported-name` | notice | the name is outside the table above |
| `nonstandard-whole-identity` | notice | the whole's identity is not lowercase kebab-case |
| `not-decoded` | unknown | the file is not UTF-8 text, or contains a NUL byte |
| `file-too-large` | unknown | the file is over the limit and was not read |
| `link-not-followed` | notice | the entry is a symbolic link or submodule |

A `BLOCKED` outcome is an ordinary claim and never a finding. Older wholes used
other conventions, so they can produce many findings without anything being
wrong with the work they record.

## Limits and errors

| Limit | Value | When exceeded |
|---|---|---|
| one file | 1 MiB | `file-too-large` finding |
| all files read | 16 MiB | the command fails |
| entries in a whole | 512 | the command fails |
| claims in one artifact | 128 | the command fails |
| claims in one whole | 4,096 | the command fails |
| findings in one whole | 8,192 | the command fails |
| canonical JSON | 16 MiB, including the final newline | the command fails |
| one Git command | 60 seconds | the command fails |
| local Git config | 1 MiB | the command fails |

| Exit code | Meaning |
|---|---|
| `0` | a document was printed, with or without findings |
| `2` | invalid arguments, or Python older than 3.12 |
| `3` | the source was refused, unavailable, or over a limit |

On failure, standard output is empty and standard error has a short reason
without archive content. Limit failures use the codes `too-many-entries`,
`whole-too-large`, `too-many-claims`, `too-many-findings`, `output-too-large`,
`git-timeout`, `git-output-too-large`, and `git-config-too-large`.

`--repo` must be the root of an ordinary standalone worktree repository. The
`.git` path must be a real directory, not a file or symbolic link. Linked
worktrees, shared or reference clones, `commondir` redirection, a relocated
object store, `objects/info/alternates`, `http-alternates`, grafts, and
symbolic links in Git metadata are refused. Local `include.*` and
`includeIf.*` directives are refused. `core.worktree` and
`extensions.worktreeConfig` are refused. These checks inspect only contained
metadata and do not open include targets or alternate object stores.

The selected source is assumed to stay stable for one read. Detected metadata
changes fail closed. This is not atomic protection against a concurrent
hostile rewrite.

Git runs with an isolated environment and with network transports, lazy
fetching, prompts, optional locks, replacement refs, grafts, and system and
user configuration disabled. Ambient Git path, object, alternate, and config
overrides are not inherited.

The selected commit, its root tree, and every tree on the path to the whole,
including the whole itself and nested trees below it, are read as raw Git
objects and accepted only when the content-addressed hash matches. Blob
content is checked the same way.

## Versioning

Removing a field or changing its meaning increases `schema_version`. New
optional fields and new finding codes do not, so consumers must accept codes
they do not know.
