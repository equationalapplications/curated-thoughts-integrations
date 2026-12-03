# The areas-file skill (#97) — Implementation Plan (r1)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the fourth skill — `curated-thoughts-areas` (claude-code
`areas`) — to hermes, deepseek, opencode, openclaw and claude-code as five
byte-identical bodies under the existing parity contract, with the test
extensions that pin it, five minor version bumps in one PR, and no runtime
logic beyond the four sanctioned registration/check list-entry files (spec
Test plan 5 + Addendum 5).

**Spec (authority):** `docs/superpowers/specs/2026-12-02-areas-file-skill-design.md`
on this branch (Status: **Approved** 2026-12-02; addendum records the four
owner amendments and the two ground-truth corrections). Every task below
traces to a D-number or a Files-changed line in that spec.

**Branch / PR:** ALL work lands on this lane branch
`spec/97-areas-file-skill` and PR **#121** (plan-on-same-branch
convention). No new branch. No force-push. Commits use explicit
`git add <paths>` (no `-A`).

**Owner rulings (binding):**
- **APPROVED with four amendments** (owner, 2026-12-02, Discord msg
  1577834403454001287); amendments are folded into the spec, and the
  spec-only round-trip was waived.
- **STOP before implementation** — this plan executes only on the
  owner's explicit go (standing gate; silence is not consent).
- **Merge only on the owner's explicit word** (standing).

**Intent:** `INTENT.md` rules 7, 8, 9, 15 (spec "Alignment with
INTENT.md"). No INTENT.md edit in this lane (AGENTS.md rule 3).

**Status:** executed — Tasks 0–6 complete (owner go received 2026-12-02,
msg 1577843837643137207); ladder CONVERGED: T1.5 r1-r3 folded, T3 c1
folded, T4 c1 NOT READY→folded, T4 c2 **APPROVE WITH MINORS** (minors
folded; `[CT]` claims verified live by the controller).

## Task outline (dependency order)

- **Task 0 — Step 0 (no code).** Re-verify, live: (a) every `[CT]`
  citation in the spec Ground truth at CT `origin/main` — including the
  two amended mechanisms (dot-entries walked / `dot_dir_pattern_live_not_dead`;
  `areas_set` writes no DB state) and the v3.25.0-vs-main identity claim;
  (b) every `[V]` pin in Files changed by symbol-level grep
  (`test_skills_content.py` SKILLS tuple, `test_skills_content.ts` list,
  `test_index.ts` `registers three skills`, `test_manifest.ts` SKILLS +
  `manifest.skills` parent-dir shape, `install_sandbox.ts` SKILLS,
  `test_archive.ts` shipped-tree list, `test_install.py` shipped-skill
  assertion); (c) the five current versions in D6's table against the
  manifests. Any drift → STOP and report before Task 1.
- **Task 1 — Test-side red gate.** Make every test-side edit the spec's
  Files changed names, BEFORE any skill file exists: claude-code
  `test_skills_content.py` SKILLS tuple; deepseek `test_skills_content.ts`
  list; deepseek `test_index.ts` registration pin → four; openclaw
  `test_manifest.ts` SKILLS list + the D5 byte-parity assertion vs the
  hermes canonical; opencode `install_sandbox.ts` + `test_archive.ts`
  lists + the D5 byte-parity assertion; hermes `test_install.py` shipped-
  skill assertion. Red run (gate): each named test red on the missing
  skill, no unlisted existing test red.
- **Task 2 — Author the canonical body.** NEW
  `integrations/hermes/skills/curated-thoughts-areas/SKILL.md`: frontmatter
  per D3 (`name: curated-thoughts-areas` + the D3 description line);
  sections per D2 §1–6, including the verbatim walk-warning (§1), the
  confirm-areas-AND-hub-before-`set --yes` ordering with the PINNED
  first-time sequence — show YAML in chat → confirm → `set --stdin
  --file <abs> --yes`, never write-then-set (§2–3, Addendum item 5) —
  the `--file` destination-only semantics (§3), and the two maintenance
  paths (§4). No matching logic, no thresholds (D2 tail).
- **Task 3 — Ship the four copies.** `cp` the canonical byte-for-byte to
  deepseek / opencode / openclaw `skills/curated-thoughts-areas/SKILL.md`;
  claude-code gets its own copy at `skills/areas/SKILL.md` that OMITS the
  frontmatter `name:` key entirely (directory-name fallback, per its
  suite's `test_frontmatter_drops_the_name_key`; D3) — everything after
  frontmatter byte-identical. `cmp` gates for
  the four prefixed copies + frontmatter diff gate for claude-code.
  Green run: parity + registration pins from Task 1 go green.
- **Task 4 — deepseek `apply()` registration.** MOD
  `integrations/deepseek/src/index.ts`: the skill-registration array
  gains the fourth name (list entry only, no logic). Gate: `test_index.ts`
  pin green; grep shows no `src/` change beyond the four sanctioned
  list-entry files.
- **Task 5 — Versions (D6).** Five minor bumps exactly per the D6 table:
  each touched integration's `integration.yaml` (+ `plugin.yaml` mirror
  where the host carries one), `CHANGELOG.md` `Added:` entries naming the
  skill and #97, and `README.md`'s version table. docker-agent untouched.
- **Task 6 — Full verification + PR presentation.** Run every touched
  integration's local suite (`integration.yaml` `checks.test`); push;
  watch #121's 3-runner CI matrix green; `git diff --stat` audit against
  Test plan item 5 (the ONLY src path: `integrations/deepseek/src/index.ts`);
  update the PR title/body via REST (GraphQL `pr edit` hits the
  Projects-classic bug) to present this plan; report to the owner.

- **CONTROLLER CHECK list** — end of file.

---

## Global Constraints

- **Spec is authority.** Nothing outside the spec's Files-changed list.
  docker-agent gets nothing (D6/D7). #98 is not touched (scope note).
- **Byte parity.** The hermes copy is canonical. The four prefixed copies
  are `cp`-identical — never hand-edited. The claude-code copy diverges
  ONLY by omitting the frontmatter `name:` key. The authored body carries zero
  harness-specific regions (D5), so the parity suites normalize nothing.
- **No runtime logic.** The `src/` touches in this PR are exactly the
  four sanctioned registration/check list-entry files (spec Test plan 5
  + Addendum 5, as extended at T1.5-r1/r2): deepseek's `apply()`
  registration arrays, opencode's `registration.ts` + `ct_doctor.ts`,
  and hermes' `__init__.py` SKILLS tuple. List entries only — anything
  beyond them under `src/` is a STOP-and-report defect.
- **Tests before bodies (TDD).** Task 1 writes every test-side pin red
  before Task 2/3 create the files; the red run names its failures.
- **Push form:** `git push origin spec/97-areas-file-skill`. PR #121
  stays a GitHub DRAFT until the owner's post-implementation review;
  drafts run the full CI matrix (no `types:` filter on `pull_request`).
- **Merges only on the owner's explicit word.** This plan does not merge.

---

## CONTROLLER CHECK (before reporting done)

- [ ] Step 0 found no citation drift (or drift was STOP-ped and reported)
- [ ] Red run output recorded before any SKILL.md existed
- [ ] `cmp` byte-parity green for deepseek/opencode/openclaw vs hermes
- [ ] claude-code copy: byte-identical body, frontmatter `name:` key
      omitted
- [ ] `test_index.ts` registers exactly four names; `src/` diff is only
      the four sanctioned registration/check list-entry files (spec
      Test plan 5 + Addendum 5)
- [ ] Five version bumps match D6's table; README table mirrors;
      docker-agent untouched
- [ ] All local suites green; #121 CI matrix green on the pushed head
- [ ] `git diff --stat` matches Files changed + Test plan 5's sanctioned
      surfaces exactly
- [ ] PR title/body updated via REST
- [ ] **GATE:** Tasks 0–6 executed on the owner's explicit go (received
      2026-12-02, msg 1577843837643137207). Merge gate: the ladder must
      be resolved and the sweep additions (Addendum 5) presented
      explicitly for the owner's acknowledgment before any merge word.
