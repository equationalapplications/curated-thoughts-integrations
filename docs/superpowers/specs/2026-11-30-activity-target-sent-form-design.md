# Activity targets: report the sent match form, align the key lifecycle, pin leaks field-wise — design

**Date:** 2026-11-30 · **Status:** Approved (owner, Discord 2026-11-30) · **Branch:** `spec/104-activity-target-sent-form` · **Issues:** #104 (carries #105, #107)

## Problem

PR #103 shipped activity target flags and deferred three follow-ups. This lane carries all three.

**#104 — the sent form is recomputed, not reported.** `match_wisdom` and the TS
`wisdomMatch` decide the call form internally, but return nothing about it. Each
delivery layer recomputes the decision before the call. If the session root
changes between the recompute and the internal check, a positional failure can
be classed as a flag-form failure. The cost is bounded: one spurious re-probe,
or one missed target forget plus an extra breaker charge. The duplicated
fallback rule can also drift when the rule changes.

**#105 — one skip class, two key lifecycles.** On a `capability_missing` skip,
Claude Code releases the activity key and Docker Agent keeps it spent. One
lifecycle must win. This needs an owner ruling; this spec recommends one below.

**#107 — the leak pins have blind spots.** The activity pins exclude only the
`root` field. A future rename of `root` could leak under a different field name
and pass every pin. The Python pin uses `repr(a._replace(root=None))`; on
Windows, `repr` doubles backslashes, so a leak can hide behind escaping. No TS
adapter test proves the adapter passes `env` and `cwd` for a safe root, yet
`rootCwdOk` fails closed on `env === undefined`.

## Root cause

**Python.** `match_wisdom` lives in three byte-for-byte copies:
`integrations/hermes/scripts/ct_wisdom_live.py`, `integrations/claude-code/scripts/ct_wisdom_live.py`,
and `integrations/docker-agent/scripts/ct_wisdom_live.py`. The internal form
check sits at lines 180–184 of the Hermes copy: `root_cwd_ok` decides between a
`--path=<text>` tail with `cwd` set and a positional `-- <text>` tail at home.
The return is a two-tuple `(result | None, failure_class | None)`.

Each delivery layer then recomputes the same decision before the call and
consumes it after:

- `integrations/claude-code/hooks/ct_wisdom_cc.py:1098–1107`
- `integrations/docker-agent/hooks/ct_wisdom_da.py:1062–1071`
- `integrations/hermes/scripts/ct_wisdom_activity_delivery.py:326–338`

All three compute `flag_call = kind is not None and (kind != "path" or
ct_wisdom.root_cwd_ok(cwd, path, os.environ))`. The check runs before the
child spawns; the internal check runs at spawn time. Two checks, one truth —
that is the time-of-check/time-of-use gap.

**TypeScript.** `wisdomMatch` in `packages/ct-wisdom-core/src/match.ts` checks
`rootCwdOk` internally (line 164) and downgrades `kind` in the argv (line 169),
but returns only `{ outcome, result }`. The adapters re-derive the flag-form
condition from `opts !== undefined`:

- `integrations/openclaw/src/wisdom/adapter.ts:445` (also 436–444)
- `integrations/opencode/src/wisdom-live/adapter.ts:698`

Both reset capability and target-flag state on any `timeout_or_exit` with
`opts` set. The openclaw comment (lines 436–439) states this includes a
positional fallback call — a deliberate over-reset that costs one `--help`
spawn. DeepSeek resets on any `timeout_or_exit` regardless of form
(`integrations/deepseek/src/wisdom-live/adapter.ts:381`), by host plan.

**#105.** Claude Code releases on any `find_ct` failure before the activity
call: `integrations/claude-code/hooks/ct_wisdom_cc.py:1083–1086` calls
`_release_key` (defined at line 960), which removes the key from the agent's
key set under the store lock, so a later step can retry. Hermes releases too
(`integrations/hermes/scripts/ct_wisdom_activity_delivery.py:295,547`). Docker
Agent has no release path: Phase A appends the key to the `recent_keys` ring
(`integrations/docker-agent/hooks/ct_wisdom_da.py:1040`), and the Phase B
`find_ct` failure skips without touching it (`ct_wisdom_da.py:1051–1053`). The
key stays spent, so the step's activity match never retries.

**#107 pins.** The adopted Python pin is `tests/tools/test_activity_target_vectors.py:190`
(`assertNotIn(world.tmp, repr(a._replace(root=None)))`). The opencode pin is
`integrations/opencode/tests/test_wisdom_activity_vectors.ts:196`
(`expect(JSON.stringify({ ...a, root: undefined })).not.toContain(tmp)`).

## Owner decision (resolved 2026-11-30, recorded in the Addendum)

**#105: which lifecycle wins on a `capability_missing` skip?**

Recommendation: **Docker Agent aligns to Claude Code — release the key.**

- `capability_missing` is transient: a CT install or upgrade fixes it.
- A spent key kills the step's activity match forever, with no retry path.
- Two of three hosts already release; DA is the outlier.
- The fail-closed alternative protects nothing real here: the skip records the
  class either way, and the step content still delivers without the match.

If the owner prefers to document fail-closed as intentional instead, the DA
code stays untouched and only the tests and docs change; items 1–3 of the Rule
below are unaffected by this ruling.

## Rule (proposed change)

1. **`match_wisdom` reports the form.** The function returns a three-tuple
   `(result | None, failure_class | None, sent_flag_form)`. `sent_flag_form` is
   true only when the spawned argv carried a `--<kind>=<text>` form. The
   internal `root_cwd_ok` check stays the single decision point. Edit the
   Hermes copy first, then copy byte-for-byte to the claude-code and
   docker-agent scripts.
2. **Call sites consume the report.** The three delivery layers delete their
   pre-call `flag_call` recompute and use `sent_flag_form`. The reaction stays
   unchanged: on `exit` with a true report, drop the stored targets, run the
   target forget command, and charge the breaker once. Every other failure
   class keeps its existing path.
3. **`wisdomMatch` reports the form.** The core returns `sentFlagForm: boolean`
   alongside `outcome`. The openclaw and opencode adapters reset capability and
   target-flag state only when `sentFlagForm` is true. This narrows the
   deliberate openclaw over-reset: a positional fallback call no longer resets
   on its own timeout. The cost is one extra failed flag call on a later safe
   root; the breaker and n3 paths still contain it. DeepSeek keeps its
   unconditional reset — host plan, unchanged.
4. **DA releases the key** per the owner ruling below: on a Phase B `find_ct`
   failure, remove the key from `recent_keys` under the store lock, mirroring
   CC's `_release_key`. The release re-reads state under the lock and removes
   only the target key, and only if still present: keys appended by concurrent
   steps between Phase A and Phase B stay intact. Never raises; a failed
   release logs and moves on.
5. **Field-wise leak pins.** The Python and TS vector tests iterate
   dynamically over every field of the activity object (`_asdict()` in Python,
   `Object.entries` in TypeScript) except `root`, so a newly added field is
   checked automatically; `str()` and `repr()` are checked on
   `a._replace(root=None)` only. To close the Windows `repr` escaping blind
   spot, the pins assert that none of three forms of a Windows root — raw
   (`C:\tmp\ww`), escaped (`\` doubled), and slash-normalized (`\` to `/`) —
   appears in any non-`root` field, in `repr(a._replace(root=None))`, or in
   the rendered block.
6. **Per-adapter env/cwd test.** Each TS adapter must pass `env` and `cwd` to
   `wisdomMatch` when the root is safe. The test asserts the spawn spec carries
   both, so an adapter that forgets them fails closed in the test, not in
   production.
7. **Releases.** One version bump and CHANGELOG entry per touched integration,
   per CONTRIBUTING step 7.

## Scope — files touched

Python (Hermes copy first, then byte-for-byte copies):

- `integrations/hermes/scripts/ct_wisdom_live.py`, `integrations/claude-code/scripts/ct_wisdom_live.py`, `integrations/docker-agent/scripts/ct_wisdom_live.py`
- `integrations/claude-code/hooks/ct_wisdom_cc.py`, `integrations/docker-agent/hooks/ct_wisdom_da.py`, `integrations/hermes/scripts/ct_wisdom_activity_delivery.py`

TypeScript:

- `packages/ct-wisdom-core/src/match.ts` (return field; `matchArgs` unchanged)
- `integrations/openclaw/src/wisdom/adapter.ts`, `integrations/opencode/src/wisdom-live/adapter.ts` (reset condition)
- `integrations/deepseek/src/wisdom-live/adapter.ts` (declared return type gains `sentFlagForm`; reset stays unconditional by host plan)

**Caller sweep (mandatory, done 2026-11-30).** Changing `match_wisdom` to a
three-tuple breaks every two-tuple unpack. Repo-wide grep for `match_wisdom(`
across `integrations/` and `tests/` found these production call sites, all of
which must move to the three-tuple in this lane:

- `integrations/claude-code/hooks/ct_wisdom_cc.py:515` (live message match) and `:1103` (activity)
- `integrations/docker-agent/hooks/ct_wisdom_da.py:867` (live message match) and `:1067` (activity)
- `integrations/hermes/scripts/ct_wisdom_activity_delivery.py:330` (activity)
- `ct_wisdom_live.py:453` in all three byte-for-byte copies (live turn match)

Plus the existing unit tests at `integrations/hermes/tests/test_ct_wisdom_live.py`
(`result, cls = ...` unpacks and bare calls throughout). Any site added before
this lane merges must be swept again with the same grep before the PR is
marked ready.

**DeepSeek scope ruling.** DeepSeek is not exempt from the env/cwd assertion:
its adapter builds target opts with `kind`, `cwd`, and `env`
(`integrations/deepseek/src/wisdom-live/adapter.ts:365–370`), so it runs
path-scoped activity calls exactly like opencode and openclaw. It joins
opencode and openclaw in item 6 of the Test plan.

Tests:

- `tests/tools/test_activity_target_vectors.py` (field-wise pins, Windows case)
- `integrations/opencode/tests/test_wisdom_activity_vectors.ts` (field-wise pins)
- `packages/ct-wisdom-core/tests/match_targets.test.ts` (`sentFlagForm` truth table)
- `packages/ct-wisdom-core/tests/activity.test.ts` and the per-host contract tests (`integrations/opencode/tests/host/contract.test.ts`, `integrations/openclaw/tests/host/contract.test.ts`) for the env/cwd spawn assertions — and the deepseek equivalent for the same spawn assertion
- `integrations/claude-code/tests/test_activity_cc.py`, `integrations/claude-code/tests/test_activity_delivery_cc.py`, `integrations/docker-agent/tests/test_activity.py`, `integrations/hermes/tests/test_ct_wisdom_activity.py` (reported-form consumption, DA release path)

Docs and release files: per-integration `CHANGELOG.md` and manifest versions touched by item 7.

## Test plan

1. **Core truth table.** `packages/ct-wisdom-core/tests/match_targets.test.ts`:
   a safe root reports true; a missing root, a relative root, and
   `env === undefined` report false; a missing kind reports false; non-`path`
   kinds (`command`, `pattern`) spawn `--<kind>=<text>` and report true
   unconditionally; a root removed between check and spawn reports false
   (force via a deleted temp dir). (Superseded — see Addendum: a root removed
   between check and spawn reports true with outcome `cwd_gone`.)
2. **Python parity.** Hermes live tests (`integrations/hermes/tests/test_ct_wisdom_live.py`)
   gain the same truth table for `match_wisdom`; the byte-for-byte copies are
   diffed in CI by the existing copy check if one exists, else asserted in the
   Hermes test run.
3. **Delivery layers.** Each host activity test drives a `find_ct`/match
   failure with the root mutated between the old recompute point and the call;
   the reaction must follow the reported form, not the pre-call guess. DA gains
   a release test: `capability_missing` skip leaves the key absent from
   `recent_keys`, and a later step retries.
4. **Reset narrowing.** openclaw and opencode adapter tests: positional
   fallback call plus `timeout_or_exit` keeps capability and target flags;
   true flag call plus `timeout_or_exit` resets both. DeepSeek: any
   `timeout_or_exit` resets (unchanged pin).
5. **Leak pins.** Run the extended vector suites with a Windows-style
   double-backslash root; every non-`root` field, `repr(a._replace(root=None))`,
   and the rendered block stay clean of the raw, escaped, and slash-normalized
   root forms.
6. **Env/cwd assertions.** Each TS adapter test asserts the spawn spec carries
   `env` and `cwd` for a safe root, and that an adapter-shaped call without
   them fails closed. (Superseded — see Addendum: the spawn spec carries no
   `env` field; assert `cwd` plus the `--path=` argv tail instead.)
7. **Full suites.** Python: the repo's pytest run over `tests/` and the touched
   integration tests. TypeScript: vitest suites for `ct-wisdom-core`, opencode,
   openclaw, deepseek. Read real output; quote counts in the PR.
8. **Clean-environment re-run (#107 item 2).** The deepseek and opencode
   vitest suites each show 4 host-environment isolation failures on this dev
   host (A/B-verified identical pre/post #103 merge; CI passes on all three
   runners). Re-run both suites in a clean environment (fresh HOME, no dev-host
   env) and record the counts. If the failures vanish, log the finding in the
   spec Addendum; if they persist, they are pre-existing and out of scope.
9. **Formatting.** If CI gates prettier, run `npx prettier --write` on every
   touched file before pushing.

## Rejected alternatives

- **Keep the recompute and reorder the checks.** Rejected: two checks still
  encode one rule; the drift risk stays, and the TOCTOU window only shrinks.
- **Pass a pre-computed flag into `match_wisdom`.** Rejected: it moves the
  decision out of the spawner and re-creates the same gap one level down.
- **Unify all TS hosts on one reset rule.** Rejected: DeepSeek's
  reset-on-any-failure is a deliberate host plan; the issue mandates keeping
  per-host rules while unifying the mechanism.
- **Keep the openclaw over-reset exactly as is.** Rejected for this lane: it
  exists to cover the fallback case the recompute could not see; once the
  report exists, the narrow rule is strictly more accurate. The fallback
  timeout still reaches the breaker and n3 paths.
- **Document DA fail-closed as intentional without a ruling.** Rejected for a
  spec that carries the decision: the owner rules at this gate; the spec ships
  the recommendation and both outcomes stay implementable.

## Alignment with INTENT.md

- **Rule 1 (a fact appears at most once):** a misclassified flag-form exit
  forgets targets that were never sent, or skips a needed forget and leaves a
  stale target answer feeding later matches. The report makes the reaction
  match reality.
- **Rule 4 (failing quietly beats failing the session):** the change removes a
  spurious breaker charge and a spurious re-probe; hosts keep delivering on
  bounded costs, and the DA release restores a retry path instead of a
  permanent skip.
- **Rule 6 (keep it small):** the report is one return field and three
  consumer edits per ecosystem; no new commands, no new surfaces.
- **Rule 7 (integrations never write to the brain; only CT's commands):** the
  target forget still goes through CT's command; the report changes only which
  failures trigger it.
- **Rule 8 (relevance is CT's job):** CT stays read-only behind the same
  single CLI call; the form contract is unchanged on CT's side.

## Addendum — 2026-11-30 (owner ruling + approval fixes)

- **#105 ruled:** Docker Agent aligns to Claude Code and Hermes — release the
  activity key under the store lock on the Phase B `find_ct` /
  `capability_missing` skip, so a later step can retry after an install or
  upgrade. The fail-closed alternative is rejected.
- **Fix 1:** Test plan item 1 corrected — non-`path` kinds report true; only a
  missing kind reports false.
- **Fix 2:** Rule 5 restated — pins iterate dynamically over every field
  except `root`; `str()`/`repr()` run on `a._replace(root=None)` only; the
  Windows assertion covers raw, escaped, and slash-normalized root forms.
- **Fix 3:** Scope gained the mandatory `match_wisdom(` caller sweep with the
  found sites; DeepSeek confirmed path-scoped and added to the env/cwd
  assertion list.
- **Fix 4:** Rule 4 gained the concurrency clause — the release re-reads state
  under the store lock and removes only the target key if still present.
- **r1 review correction (2026-11-30, Opus plan review):** Test plan item 1's
  "root removed between check and spawn" case is corrected — when the root
  vanishes between the check and the spawn, the argv still carries `--path=`,
  so the honest report is `true` with outcome `cwd_gone`. Only a root missing
  at check time reports `false`.
- **r1 review correction (2026-11-30):** the per-adapter env/cwd spawn
  assertions live in the adapter unit tests (recording `spawnFn`), not the
  real-binary `tests/host/contract.test.ts` release gates — the latter run the
  actual host binary and cannot assert core spawn specs. The fail-closed
  negative case (env unavailable → no `cwd`, positional tail) is required in
  the unit tests; the assertion is `spec.cwd` plus the `--path=` argv tail,
  which together prove `env` reached the core safety check (the spawn spec
  itself carries no `env` field — core consumes it for `rootCwdOk` only).
- **r1 review correction (2026-11-30):** the Windows-root leak-pin coverage is
  a synthetic unit case (activity object constructed directly with a
  `C:\tmp\ww`-style root), not a fixture vector — the shared
  `tests/fixtures/activity_targets.json` vectors use real POSIX temp roots and
  the TS vector runners skip on win32, so a fixture edit cannot carry the
  escaping cases. The openclaw TS twin (`integrations/openclaw/tests/test_activity_vectors.ts`)
  and the core vector runner get the same pins as opencode.

### Clean-environment vitest re-run (2026-12-01, #107 item 2)

Both suites re-run under a clean environment (`env -i HOME=$(mktemp -d)
PATH="$PATH" npx vitest run`, node/npx from the host nvm dir on PATH — the only
adjustment; no other dev-host env leaked). Trees differ by design: the baseline
was captured during Task 2 on its pre-change state; the clean run is release
head `2b8f7f2` — the passing-total deltas are the tests this lane added
(opencode +3, deepseek +2), not drift. Skipped counts for the Task 2 baseline
capture were not recorded; clean-run skips appear in the table.

| Suite | Baseline (dev host, Task 2 tree) | Clean env (release head `2b8f7f2`) | Verdict |
|---|---|---|---|
| integrations/deepseek | 4 failed / 388 passed (400 total) | 4 failed / 390 passed / 6 skipped (400) | persists clean |
| integrations/opencode | 12 failed / 400 passed (415 total) | 11 failed / 404 passed / 3 skipped (418) | shrinks by 1 clean |

The clean-run counts were measured at `2b8f7f2` — before the review-fold
commits that followed. The per-commit account below is pinned to `f3665ff`;
the commit carrying this table also touched test comments and `_support.py`
placements (cc/da):

| Commit | Touches |
|---|---|
| `76b93bd` | docs: spec/plan fold of the branch-review findings; deepseek CHANGELOG wording |
| `2cecc66` | release chores: six integrations' versions (integration.yaml + native manifests + package.json ×3), CHANGELOG entries, README rows |
| `be922e3` | docs: plan only (CodeRabbit fold) |
| `6234783` | test: docker-agent installer/doctor tests derive versions from `plugin.json` |
| `4385f2a` | **prod:** openclaw `src/index.ts` version resolution (scope entry below) |
| `887c592` | **prod:** openclaw `src/index.ts` hardening; da hook docstring; da shared test helper |
| `9121ee7` | **prod:** openclaw `src/index.ts` ENOENT-only climb + corrupt-manifest test |
| `1fad70e` | docs + **prod (behavior-preserving):** spec/CHANGELOG docs; the redundant `opts !== undefined` guard removed from the opencode and openclaw reset conditions; `types.ts` note |
| `f3665ff` | **prod:** `types.ts` comment placement; tests: cc/da comment updates + `_support` helper move; docs: spec per-commit account + #105 scope addendum, plan guard, openclaw CHANGELOG guarantee wording (T4 c2 fold) |

Production-code touches after `2b8f7f2` are therefore concentrated in
openclaw `src/index.ts` (three commits plus a doc comment), the
behavior-preserving guard removal in the opencode/openclaw adapters, and the
docker-agent hook docstring — not limited to docs/tests.

Failure-set detail:

- **deepseek (4 → 4, persists, set shifted by 1):** clean env fails
  `test_ct_doctor.ts` clean-machine, `test_ct_env.ts` findSidecar ×2, and
  `test_status.ts` probe-degraded; the baseline's `test_build_output.ts`
  skill-resolution failure passes clean while `test_status.ts` appears —
  count identical, composition host-dependent.
- **opencode (12 → 11, shrinks):** the baseline's `test_wisdom_hooks.ts`
  verbose-mode toast failure passes clean (HOME-dependent); archive ×7,
  doctor ×2, env ×2 persist byte-identical.

**Verdict: pre-existing, persist clean, out of scope (run date 2026-12-01 UTC;
the release CHANGELOGs in this lane are dated 2026-11-30).** No
production or test code changes were made for this re-run.

### Addendum — #105 ruling scope: the tclass-path divergence needs owner confirmation

The #105 ruling text ("release the activity key … on the Phase B `find_ct` /
`capability_missing` skip") is ambiguous about WHICH `capability_missing` skip
it covers. The implementation narrowed it to the `find_ct` failure path only:
DA releases there, but a `capability_missing` raised by the `activity_targets`
probe (the tclass path) still keeps the key spent — where Claude Code releases
on every Phase B miss. That narrowing was this agent's reading, disclosed
in-thread on 2026-12-01 (UTC), not a recorded owner decision. It is pinned by
`integrations/docker-agent/tests/test_fail_closed.py` (the "key stays spent"
test now carries the scope comment). **Owner-confirmed (Discord 2026-12-01): find_ct-only is the intended scope
for this release** — the tclass-path divergence is deliberate; parity there is
non-blocking backlog, tracked in
equationalapplications/curated-thoughts-integrations#111 (closed as pinned).


### Addendum — scope departure: openclaw load-time version resolution (CI fallout, T3/T4 review phases)

The version-bump CI fallout required a production change outside this spec's
original "Scope — files touched": `integrations/openclaw/src/index.ts` replaces
the stale `PLUGIN_VERSION` literal with `resolvePluginVersion(startDir)` — a
bounded walk (max 5 levels) from the module directory to the nearest
`package.json`. Semantics: the FIRST manifest found wins — a decoy parent is
never read past it. A nearest manifest with no version string or corrupt JSON
is a packaging bug that THROWS at module load; a manifest that is simply
MISSING at a level climbs (ENOENT/ENOTDIR), and a walk that finds no manifest
within five levels throws. The throw-on-broken guarantee therefore covers
versionless and corrupt manifests; an ABSENT plugin manifest can still end at
a parent's version (the packaging-bug throw covers only the no-manifest-
anywhere case). Roots: the value feeds the state key, so a
wrong version silently forks session state (hardened across T3 c2 —
decoy-parent tests, `887c592`; T3 c3 — corrupt-manifest test and the
ENOENT-only climb, `9121ee7`; T4 c1 — documentation of this departure,
`1fad70e`). Also in scope: the test changes that keep the manifest,
the reported version, and the state key in step
(`integrations/openclaw/tests/test_review3.ts` §§8/8b; docker-agent
`test_install.py`/`test_ct_doctor.py` now assert against `plugin.json` via the
shared `_support.manifest_version()`), and the CHANGELOG bullet documenting the
load-time behavior in openclaw 0.5.0.

**Approval: APPROVED (owner, Discord 2026-12-01).** The departure is
documented post-hoc — it departs from the spec-first order (CONTRIBUTING
"maintainer sign-off on scope before the implementation PR opens") because CI
broke on the release first, and the change was required to make the shipped
version mirrors truthful; the owner reviewed the finding and approved the
change and this record with the merge ask.


### Raw vitest tails (spec Test plan item 8)

- deepseek clean: `Test Files  3 failed | 15 passed (18)` —
  `Tests  4 failed | 390 passed | 6 skipped (400)` (9.27s)
- opencode clean: `Test Files  3 failed | 17 passed (20)` —
  `Tests  11 failed | 404 passed | 3 skipped (418)` (14.17s)
