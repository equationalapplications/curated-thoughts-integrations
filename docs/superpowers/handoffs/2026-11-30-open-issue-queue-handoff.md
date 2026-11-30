# Handoff — open issue queue, prioritized (issues #94, #97, #98, #104–#108)

Written 2026-11-30 by a prep session that investigated the queue and set up —
but executed nothing. Read this before picking up any open issue in this repo.
**This file is uncommitted** (the checkout sat on a stale branch when it was
written); commit it to `main` as your first action.

## Where things stand

- **`main` @ `1021e33`** — PR #103 (activity target flags, "PR B") merged
  2026-11-27. No open PRs. Nothing of the 2026-11-30 prep session landed.
- The local checkout sits on the **stale `feat/activity-targets` branch**
  (fully merged into main; the spec/plan docs ride in main via the #103
  merge). `git checkout main && git pull` before anything else.
- **Issue #96 was CLOSED by the prep session** (disposition comment: items 1–3
  landed in PR #99/#101; item 4 blocked upstream on curated-thoughts#343).
  The closure is factually sound; reopen if the owner prefers it open as the
  pack-work record.
- A worktree + branch from the prep session were deleted; no commits, no
  subagents ran, no other side effects.

## How work is done here (binding conventions)

- `AGENTS.md`: read `INTENT.md` first; every spec gets an "Alignment with
  INTENT.md" section; INTENT changes only at the owner's direction.
- `CONTRIBUTING.md`: spec first (`docs/superpowers/specs/`, Step-0
  investigation with `[V]` evidence — PR #22 is the model), then a plan
  (`docs/superpowers/plans/`), then code. **Merge commits only** (no squash).
  Scripts are stdlib-only. Fail open. Never open the brain's DB directly.
  Review gate: **two independent AI reviews (GLM and Opus) until neither
  finds a blocker or major**. Per-integration release hygiene: bump
  `integration.yaml` `version` **and** the `version_mirror` target, add the
  `## <version> — YYYY-MM-DD` CHANGELOG section, run
  `python tools/ct_ci.py readme`, tag `<id>-v<version>` after merge. CI is
  the single `ci-ok` check (`python tools/ct_ci.py validate | generate --check
  | policy --base origin/main | discover --all` run the gates locally).
- Working method for the queue: subagent-driven development — controller
  writes the spec+plan, dispatches a **low-reasoning implementer subagent**
  (Sonnet-low) per task in a worktree, task-review after each, whole-branch
  final review at the end. One issue = one branch = one PR, in the PR #103
  shape (spec + plan + implementation commits together).

## The queue, in priority order

### 1. Issue #94 (bug) — ct_doctor embedding-backend check ignores brain config
The Step-0 investigation is DONE; findings below are the spec's raw material.

**Bug:** all six doctors' `embedding-backend` check inspect only process env
keys then probe Ollama; an install whose brain config carries a working
external embedder gets a false `[WARN]` with backwards remediation ("start
Ollama").

**Check sites:** `integrations/claude-code/scripts/ct_doctor.py:625`
(`check_embedding`), `hermes:570`, `docker-agent:600`;
`integrations/deepseek/scripts/ct_doctor.ts:600` (`checkEmbedding`),
`opencode:616`, `openclaw:596` (opencode/openclaw mirror deepseek). All three
TS `runChecks` already compute `brainPaths` (`ctEnvResolveBrainPaths(env)`) —
thread it in like `checkVault`/`checkImportPreflight` do.

**CT evidence ([V]):** the key-resolution rule is documented in each
`ct_env.py` (hermes lines ~176–184): `src-tauri/src/embedder/mod.rs`,
`ExternalEmbedProfile::resolved_api_key` — profile's own `api_key`, else
`EMBED_API_KEY`, else `OPENROUTER_API_KEY` when base_url names openrouter,
else `OPENAI_API_KEY`; blank = unset at every step; default base_url is
OpenRouter's. **CT's `EmbedProfile::Cloud` is not implemented**
("cloud embed not implemented", embedder/mod.rs ~242) — so only
`embed_profile.type == "external"` with a non-blank inline `api_key` may
PASS from config. Reusable helpers already exist in every `ct_env`:
`read_brain_config`/`readBrainConfig` (never raises),
`resolve_brain_paths`/`resolveBrainPaths`, `embed_profile_kind`.

**Fix shape:** prepend one branch to the check — brain config first:
`embed_profile.type == "external"` with non-blank inline `api_key` → PASS
`external embedder configured: <model> @ <host-of-base_url>` (model/base_url
from the profile; **never print or echo the key**). Otherwise fall through to
the existing env-keys branch (it already covers profile-without-inline-key +
env key, via CT's same resolution order), then the Ollama probe, then WARN.
Rewrite the WARN hint to mention `embed_profile.api_key` in the brain config
(print the resolved config path) before env keys / Ollama. Keep the check
WARN-only and fail-open; config unreadable/malformed → silent fall-through
(other checks already report config errors).

**Tests (per integration, following each suite's tmp-dir fixtures):**
config PASS (assert the key substring appears nowhere in output);
whitespace-only `api_key` → fall-through; config + env key → config branch
wins; no config / `CURATED_BRAIN_CONFIG` override respected; local/absent
profile → WARN hint names the config option. Python suites:
`python -m unittest discover -s tests`; TS: pnpm vitest.

**Release hygiene:** all six integrations change shipped code → PATCH bump
each (0.5.0→0.5.1 claude-code & opencode, 0.8.0→0.8.1 hermes, 0.2.0→0.2.1
docker-agent, 0.7.0→0.7.1 deepseek, 0.4.0→0.4.1 openclaw) + CHANGELOG +
`ct_ci.py readme`.

### 2. Issue #106 (bug) — windows-runner exactly-once flake
Observed once: docker-agent `test_no_fact_twice_with_a_target_capable_share`
(seed=3) on windows-latest/3.13 @ 271014f; re-run passed; intervening diff was
comments-only → timing nondeterminism in the randomized concurrency test.
Stabilize (shrink the concurrency window / deterministic per-seed scheduling)
or prove the window real. Also seen: opencode `test_archive` 5s-timeout flake
under full-suite parallel load (passes 9/9 in isolation). Verification needs
CI round-trips (windows legs run in the matrix). Systematic-debugging skill
applies.

### 3. Issue #105 — align CC/DA activity-key lifecycle on `capability_missing`
Divergence: Claude Code RELEASES the exactly-once key on a capability_missing
skip (Task 9 r1-verified) while Docker Agent keeps it SPENT, fail-closed
(Task 10 fold pinned actual behavior rather than changing fenced code).
**A decision is needed first**: align DA to CC's release, or document the
fail-closed difference as intentional — read both implementations and the
Hermes precedent, make the call with a recorded ruling, then align tests.
The DA randomized test's flake (#106) interacts; do #106 first or together.

### 4. Issue #108 — small hardening batch (independent items; decide each)
(a) upgrade-in-place wrapper loop charges the breaker per hook until it opens
(bounded, plan-intended) — options: short-lived "flags failed" marker in
ct.json, or stay positional for the record's TTL; (b) `forget_targets` also
pops `_capability` (correct per Hermes spec 6.1) but the name hides it —
rename or split; (c) `match.ts` flag-form condition → named `useFlagForm`
boolean; (d) `--path` sends processed query vs raw target — speculative,
lean park-with-ruling; (e) harness/test nits: scoping.sh leak-grep stderr on
rc≥2, `delivered_marker` capture-then-grep (SIGPIPE under pipefail), print
kept evidence path on every KEEP_WORK abort, `fixture_count` comment,
TestMatchKindCwd tmpdir hygiene.

### 5. Issue #107 — leak-pin coverage (tests only)
Field-wise privacy pins (the `root` exclusion was deliberate — `root` never
reaches a delivered surface; field-wise variants catch a renamed-root field
and the Windows `repr` backslash-doubling blind spot) at
`tests/tools/test_activity_target_vectors.py:190` and
`integrations/opencode/tests/test_wisdom_activity_vectors.ts`
(`{ ...a, root: undefined }`). Per-adapter test that each TS adapter passes
`env`/`cwd` for a safe root (`rootCwdOk` fails closed on `env === undefined`).
Item 2 (re-run deepseek/opencode suites in a clean environment — 4 host-env
isolation failures each locally, CI clean) is a **manual check for the
owner**, never a blocker.

### 6. Issue #104 — report the sent form from match_wisdom / TS match (TOCTOU)
Call sites recompute `root_cwd_ok` separately from the check inside
`match_wisdom` / TS `matchArgs` (flag_call TOCTOU; bounded cost: one spurious
re-probe or one missed forget + extra breaker charge). Fix shape: third
return value / `sentFlagForm` field, call sites consume it. **Frozen-interface
change (Task 7 shapes) — its own spec+plan mini-lane with per-host parity.**
Keep host rules: DeepSeek resets on ANY timeout-or-exit; opencode/openclaw
only on flag-form; Python hosts gate on `flag_call`. Do last among the
activity-targets cluster.

### 7. Issue #97 — areas-file skill (UNBLOCKED 2026-11-26)
curated-thoughts#345 closed 11-26, so the areas feature (format, matching,
check command) exists. Ship an instructions-only skill beside `ops`/`sidecar`/
`usage` per integration: write the first areas file from repo layout (ask the
developer to confirm), update it in the same PR when files move, run CT's
check command. Software pack only (INTENT rule 15). Pull the format + check
command names from the CT repo (checked out at `../curated-thoughts`) — do
not invent them.

### 8. Issue #98 — usage deposits (unblocked) + executive digest (blocked)
curated-thoughts#347 closed 11-14 → the three deposit instructions (session
records/handoffs → working-memory folder; lessons/decisions as their own
notes at session end; person corrections as correction notes naming what they
replace) are implementable now in each integration's `usage` skill. The
executive digest stays **blocked on curated-thoughts#346** (open). Split the
issue: implement deposits, comment that the digest waits on #346.

## Cross-repo dependency states (curated-thoughts, checked out at
`../curated-thoughts`)

- #343 (guidance setting + command): **open** — blocks #96 item 4.
- #346 (contradiction handling / report): **open** — blocks #98 digest.
- #345 (areas): **closed 2026-11-26** — #97 unblocked.
- #347 (working memory): **closed 2026-11-14** — #98 deposits unblocked.

## Environment notes (this Mac, verified 2026-11-30)

- Python suites: `python3 -m unittest discover -s tests` per integration —
  claude-code/hermes/docker-agent all green at main @ 1021e33. **hermes is
  slow (>2 min, real-time probes)** — run it in the background.
- TS integrations (deepseek/opencode/openclaw): pnpm 9.15.9, node v24.22.1,
  `pnpm install` per integration (each depends on
  `file:../../packages/ct-wisdom-core`), `pnpm test` = vitest run,
  `pnpm build` = tsc. The local host shows 4 pre-existing host-environment
  isolation failures per deepseek/opencode wisdom suite (CI is clean; see
  #107 item 2).
- Zero-dependency rule applies to shipped scripts; tests may use the CI
  requirements (`tools/requirements-ci.txt`).

## First moves

1. Commit this handoff to `main`; `git checkout main && git pull`.
2. Issue #94: write the spec (`docs/superpowers/specs/2026-11-30-ct-doctor-embedding-backend-design.md`,
   mirror the 2026-11-14 ct-doctor spec's shape) + plan, then SDD with a
   Sonnet-low implementer in a worktree off `main`.
3. Run the GLM + Opus two-review gate on the PR; six PATCH bumps before
   merge; tag each `<id>-v<version>` after merge.
4. Then #106 → #105 → #108 → #107 → #104, and #97/#98 in parallel lanes when
   capacity allows. Ask the owner only what the issues mark as a decision
   (#105's lifecycle call is the likely one — but try to settle it from the
   Hermes precedent and record a ruling first).
