# The areas-file skill: teach each integration's agent to create and maintain a repo's `.ct-areas.yaml` — design

**Date:** 2026-12-02
**Status:** Draft — pending owner review
**Branch:** spec/97-areas-file-skill
**Priority:** normal
**Issue:** #97

Evidence marks: `[V]` = read on disk in this worktree at `3721d46`
(branch base, `origin/main`, PR #119 merged). Citations into
curated-thoughts are read at that repo's `origin/main` @ `99713606` on
2026-12-02 and are marked `[CT]`. The plan's Step 0 re-verifies each one
before code is written.

**Scope note (owner ruling, 2026-12-02, Discord thread
1576279384430481560).** This spec covers **#97 only**. Issue #98 (the
usage-skill deposit rules and the executive digest) is requeued whole for
when curated-thoughts#346 ships — CT ROADMAP Step 7 absorbs #346 and Steps
1–6 have not started (`docs/ROADMAP.md:224-237` [CT]). The one-PR-per-pass
precedent (#116) survives as "one PR per unblocked pass", not "one PR for
the whole queue".

## Problem

Curated Thoughts scopes wisdom statements to named areas of a repo
(curated-thoughts#345, shipped [CT]). The area → file-pattern mapping lives
in a small file at the checkout root, `.ct-areas.yaml`, kept by the repo's
developers — and someone has to write it and keep it current. That is this
repo's kind of work: helping a developer fit Curated Thoughts to an
existing coding setup. Issue #97 rules the shape (owner ruling,
2026-11-13, recorded on the issue): a skill shipped with each integration
beside the existing `ops`, `sidecar` and `usage` skills, instructing the
agent to (1) write the first areas file from the repo's layout and ask the
developer to confirm it, (2) update the file in the same pull request when
files move, and (3) run Curated Thoughts' check command. The skill is
instructions only — the matching and the check live in CT, so no
integration carries pattern-matching code.

Nothing is implemented yet; this spec is the first pass.

## Ground truth: what CT ships today (the skill only points at it)

All of the following exists on CT `origin/main` and is referenced by the
skill, never reimplemented:

- **The file** is `.ct-areas.yaml` at the checkout root: a YAML mapping
  `areas:` of area name → an ORDERED list of glob patterns; the first area
  whose pattern matches a path wins; patterns match relative to the
  checkout root; an empty area name or a malformed glob is a parse error
  (`parse_areas_file`, `src-tauri/src/config/hub_resolver.rs:80-123` [CT]).
- **The wiring** is CT-side: CT's config maps a repo hub entity id → the
  absolute path of that checkout's `.ct-areas.yaml`
  (`WisdomConfig.areas_paths`, `src-tauri/src/config/mod.rs:1356-1369`
  [CT]). The agent never edits CT's config by hand.
- **The registration command** is `ct wisdom areas set --hub <id>
  --file <path> [--yes]`: it resolves the hub first, validates the full
  candidate through the same parser, writes the areas file atomically,
  registers `wisdom.areas_paths[<hub>] = <abs path>`, and stores the area
  names in the brain (`src-tauri/src/db/areas_set.rs:1-58` [CT]). This is
  CT's own write path; the agent running it is the same situation as an
  agent depositing through CT's tools (INTENT rule 7's exception).
- **The check command** is `ct wisdom areas check --hub <id> [--json]`,
  read-only (SQLITE_OPEN_READ_ONLY, never migrates, no `--yes`). It
  reports: (a) files matching no area pattern, (b) patterns matching
  nothing on disk, (c) stored area names the file does not define
  (`tools/src/cmds.rs:2913-2926`, `src-tauri/src/db/areas_check.rs:1-75`
  [CT]). Exit codes: clean → 0, findings → 3, refusal → 1 (§5.3 contract,
  `cmds.rs:2919-2934` [CT]). The walk honors `.gitignore`, always skips
  `.git/`, `node_modules/`, `target/`, `.cargo-shared-target/` and the
  areas file itself, and caps at 50,000 files with `truncated: true`
  (`areas_check.rs:27-51` [CT]).
- **Refusal posture.** With `wisdom.areas_paths` empty or absent, check
  refuses with "no hub to check against" (`cmds.rs:2988-2999` [CT]) — the
  file is not registered yet; `areas set` is the registration step.

## Design

### D1. One new skill, shipped to five integrations

The skill ships wherever the existing three skills ship, in each host's
naming convention:

| Integration | New skill directory | Current versions |
|---|---|---|
| hermes | `integrations/hermes/skills/curated-thoughts-areas/` | 0.10.0 |
| deepseek | `integrations/deepseek/skills/curated-thoughts-areas/` | 0.8.1 |
| opencode | `integrations/opencode/skills/curated-thoughts-areas/` | 0.6.2 |
| openclaw | `integrations/openclaw/skills/curated-thoughts-areas/` | 0.5.1 |
| claude-code | `integrations/claude-code/skills/areas/` | 0.7.0 |

Claude Code keeps its unprefixed directory names because its plugin is
already called `curated-thoughts`; a prefixed name would namespace to
`/curated-thoughts:curated-thoughts-areas` (same reason as the existing
three, `integrations/claude-code/tests/test_skills_content.py:48-53` [V]).

**docker-agent ships no skill** (D6). The four prefixed integrations
register the fourth skill the same way they register the existing three
(deepseek `apply()` registration [V], openclaw `manifest.skills`
directories [V], hermes and opencode on-disk `skills/` discovery [V]).

### D2. The skill body: instructions only, CT-anchored

One canonical body (authored at the Hermes copy) with five copies, under
the existing byte-parity regime (D5). Sections:

1. **What the areas file is.** `.ct-areas.yaml` at the checkout root;
   `areas:` mapping; ordered name → glob patterns; first match wins;
   patterns relative to the checkout root. An example block with 3-4
   areas (source / tests / docs / CI) sized to a small repo.
2. **Writing the first file.** Derive candidate areas from the repo's
   actual layout (top-level structure, where tests and docs live), write
   the file, then **ask the developer to confirm before treating it as
   final** — the owner ruling's "ask the developer to confirm it", verbatim
   in behavior.
3. **Registering it.** Through CT's own command:
   `ct wisdom areas set --hub <id> --file <abs path> --yes`. The hub id is
   a brain-side entity id from the developer's CT setup — the skill says
   to ask the developer when it is not known, and never to guess one.
4. **Keeping it current.** When a change moves, adds or renames files that
   area patterns cover, update `.ct-areas.yaml` **in the same pull
   request** — the file is part of the change, not a follow-up.
5. **Checking.** Run `ct wisdom areas check --hub <id>` and interpret:
   uncovered files, dead patterns, stored-area mismatches; exit 0/3/1.
   Run it after writing or editing the file, and before claiming an
   areas-related change is done.
6. **Failure posture.** If `ct` lacks the `wisdom areas` subcommands, the
   local CT build is too old — tell the developer, change nothing locally,
   and work around nothing (INTENT rule 8's posture applied to matching).
   If check refuses "not configured", the file is not registered — `areas
   set` is the step, not a hand-edit of CT's config.

The body contains **no matching logic, no thresholds, no relevance
judgment** — it only points at CT's parser, `set` and `check`. Rule 8
holds: the integration decides nothing about which statements match; the
file feeds CT's matcher, and the check reads CT's own verdict.

### D3. Frontmatter and discovery

Each copy carries frontmatter in the shipped skills' existing shape:
`name` (the directory name, D1) and a one-line `description`: "Use when
setting up or maintaining a repo's Curated Thoughts areas file
(.ct-areas.yaml)". No new tool registration, no hook, no code path
anywhere — the deliverable is five SKILL.md files plus the test and
version mechanics below.

### D4. No compat surface changes

`shared/compat.yaml` gates the sidecar's MCP tool tiers; the areas
commands are `ct` CLI subcommands, not sidecar tools, so compat is
untouched. The skill's too-old-build posture (D2 §6) is the gate. No
`integration.yaml` / `plugin.yaml` structural change beyond the version
bump (D6); the skills directories are shipped trees.

### D5. Parity: the fourth skill joins the byte-parity contract

The shipped skills' only automated gate is the parity tests
(`tools/ct_ci.py` has no skills-aware check —
`test_skills_content.py:7-8` [V]). The contract: every shipped body is
byte-identical to the Hermes copy once a closed, named list of
harness-specific regions is normalized away (`test_skills_content.py:1-43`
[V]).

The areas skill is authored to need **zero** harness-specific regions: no
doctor-check list, no registration section, and cross-references worded so
the claude-code copy needs no rename (the skill refers to itself as "this
skill", and refers to the other skills by role — "the ops skill" — not by
invocation name). The parity tests then extend by list membership only:

- `integrations/claude-code/tests/test_skills_content.py` — `SKILLS` tuple
  gains `("areas", "curated-thoughts-areas")` [V:48-53].
- `integrations/deepseek/tests/test_skills_content.ts` — same extension of
  its skills list (ported from the same contract [V]).

### D6. Version mechanics: five minor bumps, one PR

A new shipped skill is added functionality → minor bump for each touched
integration, all in this one PR (the independent-versioning regime,
`docs/superpowers/specs/2026-09-06-monorepo-ci-and-independent-versioning-design.md`
[V]; the README version table mirrors `integration.yaml`:

| Integration | From → to | Files touched |
|---|---|---|
| hermes | 0.10.0 → 0.11.0 | `integration.yaml`, `plugin.yaml` (mirror), `CHANGELOG.md` |
| deepseek | 0.8.1 → 0.9.0 | its manifests + `CHANGELOG.md` |
| opencode | 0.6.2 → 0.7.0 | its manifests + `CHANGELOG.md` |
| openclaw | 0.5.1 → 0.6.0 | its manifests + `CHANGELOG.md` |
| claude-code | 0.7.0 → 0.8.0 | its manifests + `CHANGELOG.md` |

plus `README.md`'s version table (`README.md:29-36` [V]). Changelog
entries under `Added:` name the skill and #97; the `## Unreleased`
heading is filled per the changelog's load-bearing format (`## <version>
— <date>`, `integrations/hermes/CHANGELOG.md:5-9` [V]).

**docker-agent stays at its current version** — it ships no skills today
(its `skills/` is empty [V]) and this PR adds none to it: the issue's
"shipped with each integration beside the existing ops, sidecar and usage
skills" names skills docker-agent does not have.

### D7. docker-agent and rule 15, stated explicitly

Rule 15: a household pack must install with no software vocabulary. The
areas skill is pure software vocabulary (`.ct-areas.yaml`, hub ids, glob
patterns), so it belongs to the software pack and ships only inside these
developer-facing integrations — never in any pack surface that a
household installs. No pack code exists in this repo yet; this decision
records the placement for when packs land.

## Files changed (the whole PR)

- NEW `integrations/{hermes,deepseek,opencode,openclaw}/skills/curated-thoughts-areas/SKILL.md`
- NEW `integrations/claude-code/skills/areas/SKILL.md`
- MOD `integrations/claude-code/tests/test_skills_content.py` (D5)
- MOD `integrations/deepseek/tests/test_skills_content.ts` (D5)
- MOD `integrations/deepseek/tests/test_index.ts` — the
  `registers three skills` pin becomes four [V:332-344]
- MOD `integrations/openclaw/tests/test_manifest.ts` — its `SKILLS` list
  gains the fourth name [V:17-27]
- MOD `integrations/opencode/tests/install_sandbox.ts` (`SKILLS` [V:33])
  and `integrations/opencode/tests/test_archive.ts` (the shipped-tree
  list [V:173-175])
- MOD `integrations/hermes/tests/test_install.py` — one more shipped-skill
  assertion beside the usage-skill one [V:129-130]
- MOD five integrations' manifests/changelogs + `README.md` (D6)

The plan re-verifies every pin above at its Step 0 (symbol-level grep for
the skills lists — registration arrays, fixture trees and manifest
`skills` arrays never contain the word "skill" the same way, so the sweep
names each file).

## Test plan

1. **Parity gate (D5).** Both skills-content parity suites pass with the
   fourth skill in the tuple/list — byte-identical bodies after the (now
   empty) normalization regions; frontmatter parses; each copy's `name`
   equals its directory name.
2. **Registration pins.** deepseek registers exactly the four names
   (`test_index.ts`), openclaw's declared skill directories contain all
   four SKILL.md files, opencode's install sandbox and archive lists
   include the new path, hermes' install test sees the new SKILL.md land.
3. **Frontmatter lint.** Each new SKILL.md has `name` + `description`
   frontmatter, matching its host's existing skill shape (asserted in the
   parity suites).
4. **Full per-integration suites** (each `integration.yaml` `checks.test`
   command) pass on all three CI runners via the draft PR matrix.
5. **No code deltas.** `git diff --stat` shows no changes outside
   `skills/`, `tests/`, manifests, changelogs and `README.md` — the skill
   is instructions only, so the PR carries no runtime code.

## Alignment with INTENT.md

- **Rule 7 (integrations never write to the brain; only CT's commands).**
  The skill instructs the agent to write a file in the developer's repo
  — not the brain — and to register/check through CT's own `areas set` /
  `areas check` commands. Integration *code* still writes nothing; the
  write path is CT's, invoked by the agent exactly like CT's deposit
  tools (rule 7's stated exception, INTENT.md [V]).
- **Rule 8 (relevance is CT's job).** The skill carries no matching or
  ranking logic; the patterns feed CT's matcher and the check reports
  CT's own findings. A wrong areas file is fixed by editing the file —
  never by working around CT.
- **Rule 9 (send only what the agent did).** The skill triggers no
  queries at all; it is consultative. `areas check` is a local, read-only
  CLI call against the developer's own machine and brain.
- **Rule 15 (packs are generic; household installs with no software
  vocabulary).** D7 places the skill in the software pack only.
- **Out of scope stays out.** No review or signing surface, no pack, no
  areas *matching* in this repo; and per the scope note, #98's usage-skill
  changes are not touched here.

## Open questions for the owner

None blocking. One default to flag for review: the skill name
(`curated-thoughts-areas` / claude-code `areas`, D1) follows the existing
family naming; renaming later is a five-directory move, so a different
name is cheap to apply at review.
