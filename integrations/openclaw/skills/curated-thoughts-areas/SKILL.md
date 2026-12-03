---
name: curated-thoughts-areas
description: Use when setting up or maintaining a repo's Curated Thoughts areas file (.ct-areas.yaml), or when a change moves, adds or renames files in a repo that has one.
---

# Curated Thoughts Areas File

Create and keep current a repo's `.ct-areas.yaml` — the file that maps areas
of the repository to file patterns so Curated Thoughts (CT) can scope wisdom
statements to the right part of the codebase. This skill is instructions
only: the matching and the checks live in CT, and you never reimplement them.

## What the areas file is

`.ct-areas.yaml` lives at the checkout root. It is a YAML mapping `areas:` of
area name → an ORDERED list of glob patterns:

- the first area whose pattern matches a path wins, so order carries meaning;
- patterns match relative to the checkout root;
- an empty area name or a malformed glob is a parse error.

An example sized to a small repo (tests before source — the first area
whose pattern matches wins, so `src/foo_test.go` routes to `tests`):

```yaml
areas:
  tests:
    - "tests/**"
    - "**/*_test.go"
  source:
    - "src/**"
  docs:
    - "docs/**"
    - "*.md"
  ci:
    - ".github/workflows/**"
```

One warning about the walk: `ct wisdom areas check`'s walk does not see
symlinked files or symlinked directories, the hard-skipped
subtrees (`.git/`, `node_modules/`, `target/`, `.cargo-shared-target/`),
gitignored paths, or files past its 50,000-file cap — a pattern matching only
skipped paths reports dead (exit 3). Dot-entries ARE walked (`.github/`
included), so a CI area over `.github/workflows/**` is safe. Never give an
area a pattern whose only targets could be symlinks, and never an empty
pattern list (`areas set` refuses it at authoring time).

## Writing the first file

Derive candidate areas from the repo's actual layout: the top-level
structure, where the tests live, where the docs live. Draft the candidate
YAML and show it in chat — never write it to disk first. Then ask the
developer to confirm BOTH the candidate areas AND the hub id before any
`ct wisdom areas set --yes` runs, because `--yes` writes the developer's
file and, on a first registration, mutates brain-side `config.json`.
Unconfirmed area names must never reach that write.

Fixed order: draft and show in chat → developer confirms areas + hub id →
register (below) → check (below). If the file already exists on disk and
this session ALSO moves files, register the existing file first (next
section), then make your edits, then check — do not interleave them.

## Registering it

Through CT's own command:

```
ct wisdom areas set --hub <id> --stdin --file <checkout>/.ct-areas.yaml --yes
```

with the confirmed YAML piped in on stdin (the bytes are used verbatim —
comments survive). The hub id is a brain-side entity id from the developer's
CT setup; ask the developer when it is not known, and never guess one.

Input and destination are different arguments: the candidate travels on
`--stdin` (or as inline `--area`/`--pattern` pairs); `--file` is never the
candidate source — it is only the destination and, on a first registration,
the registered location. The path must be absolute. Because the target does
not exist yet on a first-time setup, this exits cleanly with no `--force`;
writing `.ct-areas.yaml` to disk first and then running `areas set` would
trip the existing-target refusal. For an already-registered hub, `--file`
must equal the configured path — set refuses to re-point a registered hub.

If the file already exists but is NOT registered on this machine — a fresh
clone, or a second developer after the first registered theirs — register
the EXISTING file rather than proposing new content: show the developer the
file as it stands, confirm the hub id, then run

```
ct wisdom areas set --hub <id> --stdin --file <checkout>/.ct-areas.yaml --force --yes
```

piping the file's own bytes unchanged. `--force` is mechanically required
here (the target exists) even though nothing is modified — CT has no
register-only flag, and the bytes are written verbatim. One caveat to
surface first: if the existing file is a SYMLINK, this write replaces it
with a regular file (CT's rename does not follow links), breaking the
link to its shared target — tell the developer and get explicit approval,
or stop without registering. Never propose replacement content for this case.

## Keeping it current

When a change moves, adds or renames files that area patterns cover, update
`.ct-areas.yaml` in the same pull request — the file is part of the change,
not a follow-up. Two maintenance paths:

1. Pattern edits — tightening, widening, adding or renaming areas in an
   already-registered file — are a direct `.ct-areas.yaml`
   edit plus `areas check`. No `areas set` re-run is needed: CT reads
   the file fresh at match/check time and `set` stores nothing to
   refresh. One expected finding after a RENAME: statements already
   deposited carry the old area name, so `areas check` reports stored
   area names the file does not define (exit 3) — that is the rename
   showing up, not a broken file; do not start "fixing" the file over it,
   and report the orphaned old names to the developer.
2. `ct wisdom areas set --hub <id> --stdin --file <abs> --force --yes` is
   for replacing the whole file through CT's validated authoring path —
   restructurings, or redoing a failed registration. The same
   confirmation gate as a first-time write applies, and more: show the
   replacement YAML in chat and get the developer to confirm the areas
   and the hub id BEFORE running `--force --yes` — it overwrites the
   developer's existing file wholesale. `--force` is required here (the
   target exists), and the new candidate again travels on stdin or
   inline pairs — never hand-edit the file and then call `areas set`.

## Checking

Run `ct wisdom areas check --hub <id>` and interpret:

- files matching no area pattern (uncovered),
- patterns matching nothing on disk (dead),
- stored area names the file does not define (mismatches).

Exit codes: clean → 0, findings → 3, refusal → 1. Run it after writing or
editing the file, and before claiming an areas-related change is done.

## Failure posture

If `ct` lacks the `wisdom areas` subcommands, the local CT build is too old —
tell the developer, change nothing locally, and work around nothing. A
check refusal with the message "no hub to check against", or an unknown-hub
refusal that lists the configured keys, means the file or hub is not
registered on this machine — both shapes use `areas set` as the next step.
Other refusals have other causes (an unusable areas file, a dead hub, a
schema older than V30, a configured-hub collision): read the message before
choosing a next step.
A wrong areas file is fixed by
editing the file — never by working around CT.
