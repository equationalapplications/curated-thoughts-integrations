# The areas-file skill: teach each integration's agent to create and maintain a repo's `.ct-areas.yaml` — design

**Date:** 2026-12-02
**Status:** Approved — 2026-12-02 (owner ruling: approve with amendments; Discord msg 1577834403454001287)
**Branch:** spec/97-areas-file-skill
**Priority:** normal
**Issue:** #97

Evidence marks: `[V]` = read on disk in this lane tree at `3721d46`
(branch base, `origin/main` at lane open, PR #119 merged; main has since
moved to cf31aff — PR #122 — and the lane merged it at f5da89d; the
CT-side citations are unaffected by that merge). Citations into
curated-thoughts are marked `[CT]` and were verified live at that repo's
`origin/main` @ `d0886cdc` (v3.26.1) on 2026-12-02 — the areas walk/set
rules are identical back through v3.25.0 (no commit between v3.25.0 and
main touches an areas source file), so the owner-cited v3.25.0 behavior
and current main agree. The plan's Step 0 re-verifies each citation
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
  (--stdin | --area/--pattern pairs) --file <path> [--yes]` — the
  candidate travels on `--stdin` or as inline pairs, never via `--file`
  (see Addendum 6): it resolves the hub first, validates the full
  candidate through the same parser, writes the areas file atomically
  (write-to-temp + rename), and — on a first registration — records
  `wisdom.areas_paths[<hub>] = <abs path>` through `BrainConfig::write`
  (`src-tauri/src/db/areas_set.rs:1-58, 340-400` [CT]). It writes **no
  brain DB state** — no db write, no audit row, no stored area names; the
  connection stays read-only (collision/dead-hub guards only)
  (`areas_set.rs:35-38` [CT]; an earlier draft of this spec said set
  "stores the area names in the brain" — wrong, superseded: check's
  finding (c) reads stored values from `llm_wiki_entries.area`, i.e.
  deposited statements, never from `set`, `areas_check.rs:269-311` [CT]).
  Refusals that shape the skill's workflow: an EMPTY pattern list refuses
  at authoring time (`areas_set.rs:300-305` [CT]); an existing target
  refuses without `--force` — whole-file replace, never merge
  (`areas_set.rs:349-352` [CT]); a registered hub is never re-pointed —
  `--file` must match the configured path or set refuses
  (`areas_set.rs:210-224` [CT]); a symlinked target is replaced by a
  regular file (rename does not follow links, `areas_set.rs:529` [CT]).
  This is CT's own write path; the agent running it is the same situation
  as an agent depositing through CT's tools (INTENT rule 7's exception).
- **The check command** is `ct wisdom areas check --hub <id> [--json]`,
  read-only (SQLITE_OPEN_READ_ONLY, never migrates, no `--yes`). It
  reports: (a) files matching no area pattern, (b) patterns matching
  nothing on disk, (c) stored area names the file does not define
  (`tools/src/cmds.rs:2913-2926`, `src-tauri/src/db/areas_check.rs:1-75`
  [CT]). Exit codes: clean → 0, findings → 3, refusal → 1 (§5.3 contract,
  `cmds.rs:2919-2934` [CT]). The walk honors `.gitignore`, hard-skips
  `.git/`, `node_modules/`, `target/`, `.cargo-shared-target/` subtrees
  and the areas file itself, and caps at 50,000 files with `truncated:
  true` (`areas_check.rs:27-51, 45` [CT]). What the walk does NOT see —
  a pattern covering only these reports dead (exit 3): symlinked files
  are never enumerated and symlinked directories are not descended
  (`follow_links(false)`, `areas_check.rs:129-131`, pinned by test at
  `areas_check.rs:712+` [CT]). What the walk DOES see, pinned: dot-files
  AND dot-directories — `.hidden(false)` walks everything git tracks, and
  a pattern targeting e.g. `.github/workflows/**` is LIVE, not dead
  (`areas_check.rs:121`; test `dot_dir_pattern_live_not_dead`,
  `areas_check.rs:687-707` [CT]). CT's earlier dot-invisibility ruling
  was REVERTED at the T5 delta review precisely because pruning any file
  class the matcher still routes makes patterns report dead while
  `match_area` routes them (`areas_check.rs:13-14, 40-43`; CT areas-cli
  spec §13) — an earlier draft of this spec repeated the reverted
  behavior; corrected here and reported to the owner.
- **Refusal posture.** With `wisdom.areas_paths` empty or absent, check
  refuses with "no hub to check against" (a hub known to CT but missing
  from `areas_paths` refuses as an unknown hub listing the configured keys) (`cmds.rs:2988-2999` [CT]) — the
  file is not registered yet; `areas set` is the registration step.

## Design

### D1. One new skill, shipped to five integrations

The skill ships wherever the existing three skills ship, in each host's
naming convention:

| Integration | New skill directory | Current versions |
|---|---|---|
| hermes | `integrations/hermes/skills/curated-thoughts-areas/` | 0.10.0 |
| deepseek | `integrations/deepseek/skills/curated-thoughts-areas/` | 0.8.2 |
| opencode | `integrations/opencode/skills/curated-thoughts-areas/` | 0.6.3 |
| openclaw | `integrations/openclaw/skills/curated-thoughts-areas/` | 0.5.2 |
| claude-code | `integrations/claude-code/skills/areas/` | 0.7.0 |

Claude Code keeps its unprefixed directory names because its plugin is
already called `curated-thoughts`; a prefixed name would namespace to
`/curated-thoughts:curated-thoughts-areas` (same reason as the existing
three, `integrations/claude-code/tests/test_skills_content.py:48-53` [V]).

The names are owner-confirmed (approve-with-amendments ruling,
2026-12-02): `curated-thoughts-areas`, claude-code `areas`.

**docker-agent ships no skill** (D6). The four prefixed integrations
register the fourth skill the same way they register the existing three
(deepseek `apply()` registration in `integrations/deepseek/src/index.ts`
[V], openclaw via its `manifest.skills` parent-directory declaration
[V], hermes via its plugin `SKILLS` tuple + `register()` loop in
`integrations/hermes/__init__.py` [V — T1.5-r1 correction: hermes does
NOT discover skills from the on-disk tree alone; the tuple is the
registration surface], opencode on-disk `skills/` discovery plus its
installer/doctor runtime lists [V]).

### D2. The skill body: instructions only, CT-anchored

One canonical body (authored at the Hermes copy) with five copies, under
the existing byte-parity regime (D5). Sections:

1. **What the areas file is.** `.ct-areas.yaml` at the checkout root;
   `areas:` mapping; ordered name → glob patterns; first match wins;
   patterns relative to the checkout root. An example block with 3-4
   areas (source / tests / docs / CI) sized to a small repo, followed by
   a warning the skill carries verbatim: `areas check`'s walk does not
   see symlinked files or symlinked directories, the hard-skipped
   subtrees (`.git/`, `node_modules/`, `target/`,
   `.cargo-shared-target/`), gitignored paths, or files past the
   50,000-file cap — a pattern matching only skipped paths reports dead
   (exit 3). Dot-entries ARE walked (`.github/` included), so a CI area
   over `.github/workflows/**` is safe. Never give an area a pattern
   whose only targets could be symlinks, and never an empty pattern
   list (`areas set` refuses it at authoring time).
2. **Writing the first file.** Derive candidate areas from the repo's
   actual layout (top-level structure, where tests and docs live), draft
   the candidate YAML and SHOW it **in chat — never write it to disk
   first** — then **ask the developer to confirm BOTH the candidate
   areas AND the hub id BEFORE any `areas set --yes` runs** — the owner
   ruling's "ask the developer to confirm it", made ordering-explicit
   (owner amendment 3, 2026-12-02): `areas set --yes` writes the
   developer's file and, on a first registration, mutates brain-side
   `config.json`, so unconfirmed area names must never reach that write.
   Fixed order: draft and show in chat → developer confirms areas + hub
   id → `areas set` with the candidate on `--stdin` and
   `--file <abs> --yes` → `areas check`.
3. **Registering it.** Through CT's own command:
   `ct wisdom areas set --hub <id> --stdin --file <abs path> --yes`. The hub id is
   a brain-side entity id from the developer's CT setup — the skill says
   to ask the developer when it is not known, and never to guess one.
   Input and destination are DIFFERENT arguments, pinned from the CLI
   surface (owner-directed Task 0 verification, 2026-12-02): the
   candidate travels on `--stdin` (bytes used VERBATIM — comments
   survive) or as inline `--area`/`--pattern` pairs; **`--file` is never
   the candidate source** — it is only the destination and, on a first
   registration, the registered location (`cmds.rs:2678, 2739-2755`
   [CT]). So the first-time sequence is
   `ct wisdom areas set --hub <id> --stdin --file <checkout>/.ct-areas.yaml --yes`
   with the confirmed YAML piped in — the target does not exist yet, so
   this exits 0 cleanly with NO `--force`; writing `.ct-areas.yaml` to
   disk first and then running `set` would self-trip the existing-target
   refusal (`areas_set.rs:349-352` [CT]). The path must be ABSOLUTE; for
   an already-registered hub, `--file` must equal the configured path or
   set refuses (set never re-points).
   **Register-existing path** (T4-c1 M1): a file committed to the repo
   but unregistered on this machine (fresh clone, second developer) is
   registered, not rewritten — show the file as it stands, confirm the
   hub id, then `set --stdin --file <abs> --force --yes` piping the
   file's own bytes unchanged (`--force` is mechanical: the target
   exists; CT has no register-only flag, `areas_set.rs:96-104` [CT];
   bytes verbatim, so a regular file is untouched — a SYMLINK target is
   replaced by a regular file, so the skill surfaces that caveat and
   requires explicit developer approval first, per `areas_set.rs:529`
   [CT]).
4. **Keeping it current.** When a change moves, adds or renames files that
   area patterns cover, update `.ct-areas.yaml` **in the same pull
   request** — the file is part of the change, not a follow-up. Two
   maintenance paths, stated so the agent never runs `set` when a plain
   edit suffices (owner amendment 3, 2026-12-02; mechanics per ground
   truth): (i) pattern edits — tightening, widening, adding or renaming
   areas in an already-registered file — are a direct `.ct-areas.yaml`
   edit plus `areas check`; no `set` re-run is needed, because CT reads
   the file fresh at match/check time and `set` stores nothing to
   refresh; (ii) `ct wisdom areas set --hub <id> --stdin --file <abs>
   --force --yes` is for replacing the whole file through CT's validated
   authoring path — restructurings, or redoing a failed registration.
   The same confirmation gate as a first-time write applies, and more:
   show the replacement YAML in chat and get the developer to confirm
   the areas and the hub id BEFORE running `--force --yes` — it
   overwrites the developer's existing file wholesale (T1.5-r3 MAJOR:
   amendment 3's confirm-first principle covers every `--yes` write,
   not only the first-time path). `--force` is REQUIRED here (the
   target exists), and the new candidate again travels on `--stdin` or
   inline pairs, never by hand-editing then calling set.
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
a one-line `description`: "Use when setting up or maintaining a repo's
Curated Thoughts areas file (.ct-areas.yaml), or when a change moves,
adds or renames files in a repo that has one." (T4-c1 M2: duty 2 must
trigger) — plus a `name` key equal
to its directory name (D1) on the four prefixed hosts; the claude-code
copy OMITS the `name` key entirely (Claude Code falls back to the
directory name, and its parity suite asserts `name` is dropped —
`test_skills_content.py:113-123` [V]). No new tool registration and no hook — the skill itself is a code
path nowhere; the only host-side code in this PR is the sanctioned
registration/check list entries (Test plan 5). The deliverable is five SKILL.md files
plus the test and version mechanics below.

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
skill" and carries no cross-references to the other skills' invocation
names). The parity tests then extend by list membership only:

- `integrations/claude-code/tests/test_skills_content.py` — `SKILLS` tuple
  gains `("areas", "curated-thoughts-areas")` [V:48-53].
- `integrations/deepseek/tests/test_skills_content.ts` — same extension of
  its skills list (ported from the same contract [V]).
- **All five copies, not two** (owner amendment 4, 2026-12-02): the
  opencode and openclaw suites currently assert only that the fourth
  SKILL.md EXISTS; they gain a byte-parity assertion reading the hermes
  canonical copy (same empty normalization), so every one of the five
  shipped bodies is verified identical to the hermes copy and none can
  drift silently. Mechanics in the plan.

### D6. Version mechanics: five minor bumps, one PR

A new shipped skill is added functionality → minor bump for each touched
integration, all in this one PR (the independent-versioning regime,
`docs/superpowers/specs/2026-09-06-monorepo-ci-and-independent-versioning-design.md`
[V]; the README version table mirrors `integration.yaml`:

| Integration | From → to | Files touched |
|---|---|---|
| hermes | 0.10.0 → 0.11.0 | `integration.yaml`, `plugin.yaml` (mirror), `CHANGELOG.md` |
| deepseek | 0.8.2 → 0.9.0 | its manifests + `CHANGELOG.md` |
| opencode | 0.6.3 → 0.7.0 | its manifests + `CHANGELOG.md` |
| openclaw | 0.5.2 → 0.6.0 | its manifests + `CHANGELOG.md` |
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
- MOD `integrations/hermes/__init__.py` — the plugin `SKILLS` tuple gains
  the fourth name (the hermes runtime registration surface — a list
  entry; T1.5-r1 BLOCKER fix)
- MOD `integrations/opencode/scripts/ct_doctor.ts` — the doctor's
  `SKILL_NAMES` check list gains the fourth name (a list entry), plus
  its stale 'three skill directories' comments
- MOD `integrations/opencode/scripts/registration.ts` — the installer's
  `SKILL_NAMES` gains the fourth name (T1.5 sweep)
- MOD `integrations/opencode/scripts/install.sh` — stale header comment
- MOD `integrations/{opencode,openclaw}/skills/curated-thoughts-ops/SKILL.md`
  — stale 'three skill directories' text in harness-specific regions
- MOD `integrations/openclaw/src/index.ts` — stale header comment
- MOD `integrations/claude-code/tests/test_skills_content.py` (D5)
- MOD `integrations/deepseek/tests/test_skills_content.ts` (D5)
- MOD `integrations/deepseek/src/index.ts` — the `apply()` skill
  registration array gains the fourth name (D1's "deepseek `apply()`
  registration" is a src touch, not test-only [V])
- MOD `integrations/deepseek/tests/test_index.ts` — the
  `registers three skills` pin becomes four [V:332-344]
- MOD `integrations/deepseek/tests/test_index_resilience.ts` — its
  `registers all three skills` / `toHaveLength(3)` pin becomes four
  (sweep-discovered Task 1 addition: the resilience suite carries its own
  count pin)
- MOD `integrations/deepseek/tests/test_build_output.ts` — its built-
  package skill list gains the fourth name (T1.5-r1)
- NEW `integrations/opencode/tests/host/fixtures/skills/curated-thoughts-areas/SKILL.md`
  — the install-sandbox fixture skill joins the fixture tree (sweep-
  discovered Task 1 addition: `install_sandbox.ts`'s `makePackage` reads
  one fixture per SKILLS entry)
- MOD `integrations/openclaw/tests/test_manifest.ts` — its `SKILLS` list
  gains the fourth name [V:17-27]; areas parity rides
  `test_skills_content.ts`'s SKILL_NAMES parity loop (T4-c2).
  `openclaw.plugin.json` needs NO edit: its `manifest.skills` is the
  single parent `skills` directory, which the fourth skill joins
  automatically.
- MOD `integrations/openclaw/tests/test_skills_content.ts` — its
  `SKILL_NAMES` list gains the fourth name (T1.5-r1), adding the areas
  parity pins
- MOD `integrations/opencode/tests/install_sandbox.ts` (`SKILLS` [V:33])
  and `integrations/opencode/tests/test_archive.ts` (the shipped-tree
  list [V:173-175]); opencode's areas parity rides
  `test_skills_content.ts`'s byte-identical-to-Hermes pin (T4-c2)
- MOD `integrations/opencode/tests/test_registration.ts`,
  `integrations/opencode/tests/test_skills_content.ts`,
  `integrations/opencode/tests/test_ct_doctor.ts`,
  `integrations/opencode/tests/test_install.ts` — remaining three-pins
  become four (T1.5-r1)
- MOD `integrations/opencode/tests/e2e/e2e.sh` — the installed-skills
  loop gains the fourth name (T1.5-r1)
- MOD `integrations/opencode/tests/host/contract.test.ts` — its
  `SKILL_NAMES` gains the fourth name (T1.5-r1)
- NEW `integrations/hermes/tests/test_plugin_registration.py` — pins
  that `register()` hands all four skills to the host and that the
  `SKILLS` tuple matches the shipped tree (T1.5-r1 BLOCKER regression
  pin)
- MOD `integrations/hermes/tests/test_install.py` — one more shipped-skill
  assertion beside the usage-skill one [V:129-130]
- MOD `.github/workflows/ci.yml` — the Hermes stub-host contract step's
  inline `assert len(ctx.skills) == 3` becomes 4, with its comment
  (T1.5-r2 BLOCKER: the assert lives inline in the workflow, outside
  every test directory — the Step 0 grep did not cover workflow files)
- MOD five integrations' manifests/changelogs + `README.md` (D6), plus
  the four hosts' README skill-list lines (hermes ships no README) plus
  the root README, and the opencode doctor
  strings (`all three` → `all four`) with their test pin (T1.5-r2)

The plan re-verifies every pin above at its Step 0 (symbol-level grep for
the skills lists — registration arrays, fixture trees and manifest
`skills` arrays never contain the word "skill" the same way, so the sweep
names each file).

## Test plan

1. **Parity gate (D5).** The skills-content parity suites pass with the
   fourth skill in the tuple/list — byte-identical bodies after the (now
   empty) normalization regions; frontmatter parses; the four prefixed copies' `name`
   equals its directory name (the claude-code copy omits the key, D3); and the opencode/openclaw byte-parity
   assertions (D5) verify all five copies against the hermes canonical.
2. **Registration pins.** deepseek registers exactly the four names
   (`test_index.ts`), openclaw's declared skill directories contain all
   four SKILL.md files, opencode's install sandbox and archive lists
   include the new path, hermes' install test sees the new SKILL.md land.
3. **Frontmatter lint.** Each new SKILL.md has `name` + `description`
   frontmatter, matching its host's existing skill shape (asserted in the
   parity suites).
4. **Full per-integration suites** (each `integration.yaml` `checks.test`
   command) pass on all three CI runners via the draft PR matrix.
5. **No runtime logic.** The `src/` touches in this PR are exactly the
   sanctioned registration/check surfaces — a list entry or an `existsSync` conjunct each, no new logic:
   `integrations/deepseek/src/index.ts` (the `apply()` skill-registration
   arrays), `integrations/opencode/scripts/registration.ts`
   (`SKILL_NAMES`, the installer's copy-plan source),
   `integrations/opencode/scripts/ct_doctor.ts` (the doctor's present-
   skills check list), and `integrations/hermes/__init__.py` (the plugin
   `SKILLS` tuple — the registration surface itself) — plus
   `.github/workflows/ci.yml`'s inline stub-host assert, opencode
   `scripts/install.sh`'s header comment, and openclaw
   `src/index.ts`'s header comment (comment/assert-only; all enumerated
   in Files changed). The PR carries no new runtime logic. (Supersedes
   the earlier "no code deltas" wording, which contradicted D1 — owner
   amendment 4, 2026-12-02.)

## Alignment with INTENT.md

- **Rule 7 (integrations never write to the brain; only CT's commands).**
  The skill instructs the agent to write a file in the developer's repo
  — not the brain — and to register/check through CT's own `areas set` /
  `areas check` commands. Integration *code* still writes nothing; the
  write path is CT's, invoked by the agent in the same spirit as CT's
  deposit tools — rule 7's written exceptions cover agent deposits and
  install-time pack settings, so this is an extension BY ANALOGY,
  stated as such and approved by the owner (INTENT.md [V]).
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

## Addendum — owner amendments (2026-12-02, approve-with-amendments ruling)

Four amendments folded; two of the owner's cited mechanisms were verified
against CT `origin/main` @ `d0886cdc` (v3.26.1) and found to differ from
the cited behavior. The spec follows the code; the corrections were
reported to the owner with this revision and are called out inline.

1. **Naming confirmed** (D1) — `curated-thoughts-areas` / claude-code
   `areas` approved.
2. **Walk rules** (Ground truth, D2 §1) — the cited "dot-directories like
   `.github/` are invisible to `areas check`'s walk" is REVERSED on the
   shipped code: CT's dot-invisibility ruling was reverted at the T5
   delta review and `dot_dir_pattern_live_not_dead` pins dot-dir patterns
   as LIVE (identical at v3.25.0 and main). The CI example stays in D2
   §1; the warning now names what IS skipped (symlinks, hard-skip
   subtrees, gitignored paths, past-cap files). The `areas set` empty-list
   refusal and symlinked-target replacement fold exactly as cited.
3. **Confirmation ordering + `--file`/maintenance workflow** (D2 §2–4) —
   the confirm-before-`set --yes` ordering folds as directed. Two
   mechanism corrections: (a) `set --yes` mutates the developer's file
   and, on first registration, brain `config.json`, but writes NO brain
   DB state and registers no area names — the spec's own earlier "stores
   the area names in the brain" line was wrong and is corrected;
   (b) adding a NEW area name does NOT require a `set` re-run — all
   pattern edits on a registered file are direct edits + `areas check`;
   `set --force --yes` is the whole-file replacement path. The
   confirm-first ordering protects against the real mutation surface
   (the developer's file + config.json registration).
4. **Files changed / parity** (D1, D5, Files changed, Test plan 5) —
   `integrations/deepseek/src/index.ts` joins Files changed; Test plan 5
   is narrowed from "no code deltas" to "no runtime code" (the
   registration-array entry is the one allowed exception); D5 parity now
   verifies all five copies against the hermes canonical — opencode and
   openclaw gain byte-parity assertions, not just existence checks.
   OpenClaw's `openclaw.plugin.json` needs no edit (its `manifest.skills`
   is the parent `skills` directory).
5. **Sweep-discovered Files-changed additions** (Task 1 red/green
   cascade, 2026-12-02): deepseek's `test_index_resilience.ts` carries
   its own three-count registration pins (now four), opencode's install
   sandbox reads one fixture skill per SKILLS entry — the fixture tree
   gains `curated-thoughts-areas/SKILL.md` (stub, matching the existing
   fixture shape) — opencode's `test_registration.ts` and
   `test_skills_content.ts` carry further three-pins (now four), and
   **opencode's installer carries its own runtime skill list**:
   `scripts/registration.ts:73` `SKILL_NAMES` feeds the install
   proposal (`registration.ts:692`) and gains the fourth name — a list
   entry, no logic. Test plan 5's src-touch allowance therefore covers
   FOUR files (extended at T1.5-r1): `integrations/deepseek/src/index.ts`,
   `integrations/opencode/scripts/registration.ts`,
   `integrations/opencode/scripts/ct_doctor.ts`, and
   `integrations/hermes/__init__.py` (the plugin `SKILLS` tuple — the
   registration surface itself; the r1 BLOCKER: without it the hermes
   skill ships to disk but never registers). The no-runtime-logic
   rule is unaffected. Opencode's skills-content suite also pins
   MCP-tool-surface terms (`shared/compat.yaml`, `curated_add_wisdom`)
   per skill; the areas skill is consultative (CLI-pointing, no MCP
   tools) and is exempt from that pin with an in-test comment.
   T1.5-r2 additions: the Hermes stub-host CI step's inline
   `assert len(ctx.skills) == 3` (ci.yml:328) was the r2 BLOCKER — now
   4, and ci.yml joins Files changed; the hosts' READMEs and the
   opencode doctor strings carried stale "three skills" wording (now
   four, with the doctor's test pin updated in the same commit).
   T1.5-r3 additions: the `--force --yes` whole-file replacement path in
   D2 §4(ii) now carries the same confirm-first gate as the first-time
   write (MAJOR 1 — amendment 3's principle covers every `--yes`
   write); stale "three" comments in hermes `__init__.py` and deepseek
   `src/index.ts` updated; opencode carries an upgrade note (re-run
   install.sh so the doctor's four-skill check passes on pre-upgrade
   installs). The sweep additions beyond the owner's original four
   amendments are presented explicitly at the merge gate for
   acknowledgment (MAJOR 2) — the plan's constraint and CONTROLLER
   CHECK text now match what shipped. REJECTED: MINOR 5 (empty
   `## Unreleased` heading) — the repo convention keeps the heading
   across bumps (present before this PR in all five changelogs, e.g.
   deepseek at bump e583c8b).
   **2026-12-05 note — this rejection is superseded:** the changelog
   convention changed — changelogs no longer carry an `Unreleased`
   section; a bump adds a `## <version> — <date>` section as the first
   `##` heading (PR #126, owner-directed; rule recorded in
   CONTRIBUTING.md Release hygiene). The text above stands as the
   record of the 2026-12-02 decision.
6. **First-time setup sequence pinned** (owner-directed Task 0
   verification, 2026-12-02): `areas set`'s candidate travels on
   `--stdin` or inline `--area/--pattern` pairs; `--file` is destination
   only (`cmds.rs:2678, 2739-2755` [CT]). The skill's first-time
   sequence is therefore show-YAML-in-chat → confirm areas + hub id →
   `set --stdin --file <abs> --yes` (exits 0, no `--force`); writing the
   file to disk first would self-trip the existing-target refusal.
7. **T4 Fable c1 (head 8260162, $4.46) — verdict NOT READY; all findings
   adjudicated:**
   - **B1 (real, blocking):** the branch was stale against main's
     cf31aff (PR #122's 0.8.2/0.6.3/0.5.2 bumps) and conflicted in 11
     files. RESOLVED: main merged at f5da89d; version targets kept
     (0.9.0/0.7.0/0.6.0 — still valid minors); changelogs stack both
     same-day sections; README table keeps our rows; D6 table corrected.
   - **M1 (real, design gap):** "file exists but this machine is
     unregistered" (fresh clone / second developer) had no skill path —
     the failure posture pointed at `areas set`, whose only no-`--force`
     form self-trips the existing-target refusal, inviting an overwrite
     proposal. FIXED in D2 §3 + the body: register the EXISTING file
     (confirm hub id → `set --stdin --file <abs> --force --yes` piping
     the file's own bytes unchanged; `--force` is mechanical, content
     untouched — CT has no register-only flag, verified in areas_set.rs).
   - **M2 (real):** the trigger description missed duty (2) (update the
     file when files move). FIXED: description + deepseek registration
     description extended.
   - MINORs 1-4, 6 folded (rename caveat reports orphaned names;
     refusal conditional on the actual text; "carry it verbatim"
     authoring directive removed; remaining stale "three" spots;
     changelog note reworded with the real doctor command). MINOR 5
     (redundant parity blocks) folded the clean way: the duplicated
     assertion blocks in openclaw test_manifest / opencode test_archive
     were REMOVED and the existing SKILL_NAMES-driven parity loops cover
     areas (supersedes the T3-c1 MINOR 7 rejection — Fable's stricter
     form wins). MINOR 7 wording folded ("list entry or existsSync
     conjunct"). MINOR 8 spec/plan contradictions folded. MINOR 9:
     rule-7 alignment now stated as an extension by analogy.

## Open questions for the owner

None. The skill name (`curated-thoughts-areas` / claude-code `areas`, D1)
was confirmed by the owner in the approve-with-amendments ruling
(2026-12-02).
