# Activity targets: hardening batch (#108, carries #106) — Implementation Plan (draft r0)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** End the flag-call failure loop on the three Python hosts with a check probe and a time-limited "flags failed" mark (D1), retire `forget_targets` (D2), send `--path=` targets untrimmed (D4), fix the `scoping.sh` / `TestMatchKindCwd` nits (D5), give `test_archive` honest per-`it` timeouts (D6.5), and make the Docker Agent exactly-once test replay per seed (D6.1-D6.4).

**Spec (authority):** `docs/superpowers/specs/2026-12-01-activity-targets-hardening-design.md` at `65f4065` (Status: Reviewed).

**Owner rulings (binding; verbatim record PR #116 comment 7316185358):**
- **Q1 APPROVED** — the marker is Python-only (Claude Code, Docker Agent, Hermes). TS hosts (DeepSeek, OpenCode, OpenClaw) → follow-up **#117**, same TTL. Not in this plan.
- **Q2 (author's call, owner read)** — `TARGETS_FAIL_TTL = 3600` s stands.
- **Q3 APPROVED** — D4 ships now; the builder's pre-resolution argument trim stays as documented residual.
- **Q4 APPROVED** — the mark keeps its full 3600 s TTL; the bounded ~36-charge/hour double-event window is accepted; the cheaper mark-drop option is **not** taken; breaker state is **not** coupled to the mark.

**Intent:** `INTENT.md` rules 1, 4, 7, 8, 9 (spec "Alignment with INTENT.md"). No INTENT.md edit in this lane (AGENTS.md rule 3).

**Status:** draft r0 — complete (Tasks 0-21 + CONTROLLER CHECK list). Not committed; not yet reviewed.

## Task outline (dependency order)

PR A (product; closes #108) — branch `impl/108-activity-targets-hardening` off `main`:

- **Task 0 — Step 0:** re-verify every spec citation; run the D2 and D5-item-2 greps; list every `it` / spawning call in `test_archive.ts` (D6.5). No code.
- **Task 1 — Red-gate scaffolding:** make every test-side save of a D1 name (`settle_flag_exit`, `probe_match_help`, `targets_failed`) tolerate its absence on all three hosts (Testing item 4, "Sequencing"). Suites stay green.
- **Task 2 — Hermes tests for D1/D2 (written red):** Testing item 1 (shared memo), item 3 Hermes cases, item 4 Hermes rewrites.
- **Task 3 — Claude Code tests for D1/D2 (written red):** Testing item 2 (CC), item 3 CC cases, item 4 CC rewrites (`Base` fake `probe_match_help`, `seed()`).
- **Task 4 — Docker Agent tests for D1/D2 (written red):** `_support.py` fakes (`settled`, `marked`, `new_hook`, `targets_failed`, `probe_match_help`), new `test_ct_cache_da.py` (item 2), item 3 DA cases, item 4 DA rewrites.
- **Task 5 — THE RED RUN (gate only):** all three host suites with Tasks 1-4 in place and no D1 code; record failures; every listed test red, no unlisted existing test red.
- **Task 6 — D1/D2 shared memo:** `ct_wisdom_live.py` (Hermes first, then `cp` to CC/DA); parity.
- **Task 7 — D1 Hermes call site:** `_run_prefetch` provisional mark + post-`_finish` check probe.
- **Task 8 — D1 Claude Code `ct.json` marker + call site + `find_ct` guard.**
- **Task 9 — D1 Docker Agent `ct.json` marker + call site + `find_ct` guard + `TRANSFORM_CT_BUDGET` deadline.**
- **Task 10 — D1/D2 green gate:** all three host suites green; `forget_targets` grep finds only CHANGELOG lines.
- **Task 11 — D4 `--path=` untrimmed:** equality check + whitespace-only unit tests → new vector (red in six suites) → code change (TS `activityQuery`, Python `query_for` Hermes-first) → green.
- **Task 12 — D5 `scoping.sh` items 1-4** + the direct checks of Testing item 7.
- **Task 13 — D5 item 5 `TestMatchKindCwd._vanishing_root`.**
- **Task 14 — D6.5 `test_archive.ts` timeouts** (provisional `TSC_TIMEOUT = 60_000`) + throwaway margin check.
- **Task 15 — D7 releases:** CC / DA / Hermes bumps (D1, D2, D4); DeepSeek / OpenCode / OpenClaw bumps (D4 via `ct-wisdom-core`); policy-job check.
- **Task 16 — PR A: draft push, Step M (D6.5 `tsc`/`tar` timings), full suites, PR body (D3 note, D4 six-suite record, D5 checks, D6.5 map).**
- **Task 17 — Pointer only: TS-host marker = #117.** No work in this plan.

PR B (test-only; references #106, does not close it) — branch `impl/106-exactly-once-replay`, rebased on `main` **after PR A merges**:

- **Task 18 — D6.1 "before" coverage counts on the pre-D6.1 tree** (Step M input), then **D6.1** answers without the shared `rng` + `FakeCT.match_wisdom` `kind` pass-through + `run_session` comment.
- **Task 19 — D6.2 `SeededScheduler`** + its self-tests (Testing item 8).
- **Task 20 — D6.3 free-running test, `CI_SCHED_SEEDS`, scheduled randomized tests; D6.4 env-var seed ranges.**
- **Task 21 — PR B: draft push, Step M (coverage counts, `SCHED_STALL` gap, CI wall-time budget, D6.4 search), PR body.**

- **CONTROLLER CHECK list** — end of file.

---

## Global Constraints

- **Spec is authority.** Every task traces to a D-number. Nothing outside the spec. TS-host marker work is #117, not this plan.
- **Branches:** PR A `impl/108-activity-targets-hardening` off `main`; PR B `impl/106-exactly-once-replay` off `main` **after PR A merges** (D8). No force-push, ever. Commits use explicit `git add <paths>` (no `-A`). Merge commits only (CONTRIBUTING rule 2).
- **Push form (every task that commits):** `git push origin <branch>` (first push: `git push -u origin <branch>`). The PR opens as a **draft** (`gh pr create --draft`) at the task that says so; the `ci.yml` `pull_request` trigger has no `types` filter, so drafts run the 3-runner matrix (`.github/workflows/ci.yml:11-15`, verified).
- **Shared-script byte parity.** `integrations/hermes/scripts/` is the reference copy. `ct_wisdom_live.py` and `ct_wisdom_activity.py` are on the parity `IDENTICAL` list (`tests/tools/test_shared_script_parity.py:66` = `"ct_wisdom_activity.py"`, verified; `ct_wisdom_live.py` per spec P2). **Edit the Hermes copy, then `cp` byte-for-byte** to `integrations/claude-code/scripts/` and `integrations/docker-agent/scripts/`. Never edit the copies. Every task that touches a shared script carries the `cmp` pair and the parity test in its gate.
- **Hooks are not under parity.** `ct_wisdom_cc.py` / `ct_wisdom_da.py` get the same D1 edit made twice, by hand.
- **Fail open.** No new code path in a hook may raise (CONTRIBUTING rule 5). `settle_ct_flag_exit` / `mark_ct_targets_failed` never raise.
- **Q4 binding:** do **not** implement the mark-drop-after-`BREAKER_FAILS` option; do **not** couple breaker state to the mark. The residual (item 3, sixth case) is pinned as accepted behaviour.
- **Rewritten tests are never loosened.** A test that turns red after D1 and is not on the spec's list is a missed reference: add it to the list with its new expected value (Testing item 4).

**Gate recipes (verbatim; each line is one bare command; the line above it names the cwd):**

| ID | cwd | Command | Baseline / adjudication |
|---|---|---|---|
| G-TOOLS | repo root | `python3 -m unittest discover -s tests/tools` | 145 tests OK, exit 0 (count grows by the D4 tests) |
| G-PARITY | repo root | `python3 -m unittest discover -s tests/tools -p test_shared_script_parity.py` | OK |
| G-CMP-LIVE | repo root | `cmp integrations/hermes/scripts/ct_wisdom_live.py integrations/claude-code/scripts/ct_wisdom_live.py` and `cmp integrations/hermes/scripts/ct_wisdom_live.py integrations/docker-agent/scripts/ct_wisdom_live.py` | no output, exit 0 |
| G-CMP-ACT | repo root | `cmp integrations/hermes/scripts/ct_wisdom_activity.py integrations/claude-code/scripts/ct_wisdom_activity.py` and `cmp integrations/hermes/scripts/ct_wisdom_activity.py integrations/docker-agent/scripts/ct_wisdom_activity.py` | no output, exit 0 |
| G-TMP | any | `mkdir -p /tmp/t9tmp` | run once before G-CC / G-DA |
| G-CC | `integrations/claude-code` | `TMPDIR=/tmp/t9tmp env -u CT_WISDOM_VERBOSE -u CT_WISDOM_VERBOSE_LOG python3 -m unittest discover -s tests` | OK, exit 0 |
| G-DA | `integrations/docker-agent` | `TMPDIR=/tmp/t9tmp env -u CT_WISDOM_VERBOSE -u CT_WISDOM_VERBOSE_LOG python3 -m unittest discover -s tests` | OK, exit 0 |
| G-HERMES | `integrations/hermes` | `TMPDIR=/tmp/t9tmp env -u CT_WISDOM_VERBOSE -u CT_WISDOM_VERBOSE_LOG python3 -m unittest discover -s tests` | OK, exit 0 — **CONTROLLER CHECK #1** (recipe not in the brief) |
| G-CORE | `packages/ct-wisdom-core` | `npx vitest run` then `npm run typecheck` | both pass |
| G-OPENCODE | `integrations/opencode` | `npx vitest run` then `npm run typecheck` | 4 known host-environment isolation failures: **adjudicate by failure NAMES** against the Task 0 baseline list, never by count |
| G-DEEPSEEK | `integrations/deepseek` | `npx vitest run` then `npm run typecheck` | same: 4 known, adjudicate by NAMES |
| G-OPENCLAW | `integrations/openclaw` | `npx vitest run` then `npm run typecheck` | pass (baseline names recorded in Task 0) |
| G-POLICY | repo root | `python3 tools/ct_ci.py policy --base origin/main` | pass (D7; mirrors `.github/workflows/ci.yml:278-284`, verified) |

`npm run typecheck` as the TS typecheck entry is taken from the format-model plan; **CONTROLLER CHECK #2**.

---

### Task 0: Step 0 — citation re-verification, reference greps, `test_archive` listing (no code)

**Spec:** header "Two plan steps" (Step 0), D2, D5 item 2, D6.5 last paragraph.
**Runs first.** Nothing in Tasks 1-21 starts before this task's record exists.

**Files:** read-only. Output is a Step 0 record that goes into the PR A body (not committed).

- [ ] **Step 1: Re-verify every spec citation** at the PR A base commit. For each `[V]` file:line in the spec, read it and mark ✓ / ✗. Any ✗ → stop and report to the controller (do not "fix" the cite in code or in the spec). Plan-time pre-verification (done while writing this plan at `65f4065`, all ✓ unless noted): Hermes `ct_wisdom_live.py:43,46-47,93-98,106-108,109-118,119,120-126,243,267-269,272`; `ct_wisdom_activity_delivery.py:171-172,298,311,319-322,323,333-334,338-339,346-347,350-352`; `ct_wisdom_cc.py:75,80,502,701,704,737-752,755-784,787-813,830,852-854,871-875,890-905,916,974-979,1022,1026,1058-1062,1082,1106-1112`; `ct_wisdom_da.py:74,75,298,311,335,374,389,422,456-478,481-507,758,774,799,960,993,1031,1044-1047,1050-1060,1090-1097,1107-1113`; `_support.py:74,100-130,105-108,120-128,141-159,162-166`; `test_activity_delivery_cc.py:93,95,102-105,111,603-608,618-629,677,752`; `test_fail_closed.py:432,447,458,482,485,500`; `test_ct_wisdom_activity.py:1102,2433-2472,2474-2495,2497,2511-2519`; `test_ct_wisdom_live.py:225,246-252,264,285,286,289,376,398,417`; `test_wisdom_cc.py:525,600`; `activity.ts:128,780,781,1032,1037-1038,1046`; `ct_wisdom_activity.py:104,936-937,960,967-969`; `test_activity_target_vectors.py:48,142,155,179,185,191`; `activity_vectors.test.ts:179,199,205`; `make_activity_targets.py:8,9,15,18`; `scoping.sh:38,67-69,76,95,96,101-102,223,225,272,405-406,412,427-428`; `test_archive.ts:48-49,134,187,191,192,198,200,238,249,257,266,279,284`; `test_exactly_once_da.py:62-63,89,93-96,117,128,142,164-172,175,176`; `ct_ci_policy.py:30-38,128,155`; `ci.yml:11-15,278-284`. Not pre-verified at plan time (verify here): `ct_wisdom_da.py:405-409` (merge), `:956-966`; `ct_hook_store.py:92-94,131,207-258,214,220-231,239-246`; `match.ts:167-173`; `constants.ts:57-60`; `ledger.ts:31-37`; `activity.ts:764,1017-1021`; `install.sh:149-155`; `ct_wisdom.py:61,203-215`; `docs/ci.md:47`; `ct_ci_policy.py:154`; `test_wisdom_cc.py:528,582-596`; `test_hook_events.py:308-371`; `test_fail_closed.py:400`; `test_activity.py:207,220,397,405`; `test_review2.py:155,172`; `test_activity_cc.py:258,271`; opencode/openclaw vector suites `:209,:190,:236,:148,:139`; Hermes `test_exactly_once.py:79-146,188,238,261,358-369`; `INTENT.md:154-155,220-221`.
- [ ] **Step 2: D2 grep** (repo root): `grep -rn -e forget_targets -e drop_ct_targets integrations/ tests/` — record every hit; each must map to an entry in Testing item 4 / D2, or to a production caller that Tasks 7-9 move. An unmapped hit → add it to the Task 2-4 rewrite lists before Task 5.
- [ ] **Step 3: D5 item 2 grep** (repo root): `grep -rn -e "| grep -q" integrations/claude-code/tests/e2e/ integrations/docker-agent/tests/e2e/ integrations/hermes/tests/e2e/` (drop dirs that do not exist; widen to every `integrations/*/tests/e2e/*.sh` found by `ls -d integrations/*/tests/e2e`). For each hit: does the script `set -o pipefail`, and can the producer still be writing when `grep -q` exits? List all in the PR A body; only sites where both hold are fixed (in Task 12). Known at plan time: `scoping.sh:102` (`delivered_marker`, fixed by D5 item 2); `scoping.sh:307` `tap_has_argv` is `grep -qF -- "$1" "$TAP"` (a file, not a pipe — not a site).
- [ ] **Step 4: D6.5 listing** (repo root): `grep -n -e "it(" -e "run(" -e execFileSync -e spawnSync -e "timeout:" integrations/opencode/tests/test_archive.ts`. Map every `it` to whether it spawns a child (directly or via `run()`), the child's limit, and its current test timeout. Plan-time listing: `it` at `:165,:169,:176,:187,:198,:214,:238,:257,:279`; spawning children inside `it`: `:191` (`tsc`, `spawnSync`, no timeout), `:200` (`tar` via `run()`, no timeout), `:241/:249`, `:262/:266`, `:281/:284` (each `timeout: 60_000`); `beforeAll` (`}, 120_000)` at `:134`) also spawns (`:95` `python3 -c "import yaml"`, plus `run()` callers). Confirm `:165,:169,:176,:214` spawn nothing; if any does, it joins Task 14's list.
- [ ] **Step 5: Baselines.** Run G-TOOLS, G-CC, G-DA, G-HERMES, G-CORE, G-OPENCODE, G-DEEPSEEK, G-OPENCLAW on the untouched base. Record pass counts and, for the TS hosts, the **names** of the known failures (adjudication list for every later TS gate).

**Gate:** the Step 0 record exists (cite table, three grep listings, baseline names). No commit.

---

### Task 1: Red-gate scaffolding — tolerant saves for the names D1 adds (all three hosts)

**Spec:** Testing item 4, "Sequencing: the patch scaffolding lands before the red run"; D2 (`_support.py` saves via `getattr(ct_wisdom_live, name, None)`).
**Order:** must land (committed) **before** any test that installs a fake for `settle_flag_exit`, `probe_match_help` or `targets_failed`, and before the Task 5 red run.

**Files:**
- Modify: `integrations/docker-agent/tests/_support.py` — `patched()` (`:139-159`): keep today's tuple save/install/restore for existing names; add a tolerant save/restore path for the D1 names: `saved_new = {n: getattr(ct_wisdom_live, n, None) for n in ("settle_flag_exit", "probe_match_help", "targets_failed")}`; restore in the same `finally`: `setattr` when the saved value is not `None`, else `delattr` if present (the module ends as it began). Install of fakes for those names comes in Task 4 (only when `fake` has the attribute).
- Modify: `integrations/claude-code/tests/test_activity_delivery_cc.py` — `Base._patch` (`:102-105`): `orig = getattr(mod, name, None)`; cleanup restores, or deletes the name when `orig is None`. Add a module-level save **after the imports** (`:28-34`) and before any `Base` setUp: `_REAL_HAS_TARGET_FLAGS = ct_wisdom_live.has_target_flags` (used by Task 3's `seed()`; see CONTROLLER CHECK #3).
- Modify: `integrations/hermes/tests/test_ct_wisdom_activity.py` — add a helper `_restore_or_delete(mod, name, orig)` and a module-level `_REAL_HAS_MATCH_CAPABILITY = ct_wisdom_live.has_match_capability` (after the imports at `:28-33`). The class setUp patches `has_match_capability` to `lambda p: True` (`:1100`), so Task 2's rewrites must re-install the real one to make the real expiry run (CONTROLLER CHECK #4).

- [ ] **Step 1:** make the three edits. No fake is installed for a D1 name yet; behaviour is unchanged.
- [ ] **Step 2: Gate** — G-TMP; G-CC; G-DA; G-HERMES: all equal to the Task 0 baselines (no new red, no new error).
- [ ] **Step 3: Commit + push**

```bash
git add integrations/docker-agent/tests/_support.py integrations/claude-code/tests/test_activity_delivery_cc.py integrations/hermes/tests/test_ct_wisdom_activity.py
git commit -m "test(scaffold): tolerant save/restore for the names D1 adds (#108, spec 2026-12-01 Testing item 4 sequencing)"
git push -u origin impl/108-activity-targets-hardening
```

---

### Task 2: Hermes tests for D1/D2 (written red)

**Spec:** Testing items 1, 3 (Hermes), 4 (Hermes); D1 "Expiry lives in `has_match_capability`", "The mark holds `_capability`", "Hermes runs the check probe after the query is settled".
**Depends on:** Task 1.

**Files:**
- Modify: `integrations/hermes/tests/test_ct_wisdom_live.py` — Testing item 1, injected `clock`: every bullet of item 1 as its own test (mark → `has_target_flags` False + `_capability[path] is True`; before-TTL no spawn; **at-TTL** `has_target_flags(CT, clock=t0+TTL)` is `None` and memo-read-only, then `has_match_capability(CT, clock=t0+TTL)` drops and spawns exactly once in the same call; mark holds `_capability` (empty / pre-set); **probe-already-running** thread B blocked on an `Event` (bounded join); `targets_failed` window; `settle_flag_exit` one case per answer `(True, True)`, `(True, False)`, `(False, False)`, `None`, and settle-replaces-provisional; `probe_match_help` writes no memo; `reset_capability_cache` clears the mark; `hasattr(ct_wisdom_live, "forget_targets")` is false). `test_forget_targets_pops_both` (`:246-252`) becomes the `settle_flag_exit(CT, None)` case. `test_has_target_flags_is_memo_read_only` (`:225`) keeps its name.
- Modify: `integrations/hermes/tests/test_ct_wisdom_activity.py`:
  - **Item 4 rewrites** (patch `ct_wisdom_live.probe_match_help` with a counting fake answering `(True, True)`, saved via Task 1's `getattr(..., None)` + `_restore_or_delete`; re-install `_REAL_HAS_MATCH_CAPABILITY` so the real expiry runs):
    - `test_exit_on_a_flag_call_forgets_and_reprobes` (`:2433-2472`) → renamed `test_exit_on_a_flag_call_marks_and_stays_positional`; new expected values exactly as spec Testing item 4 (`_targets[FAKE_CT] is False`; `len(probes) == 2` after the exit; second prefetch no re-probe, `kind`/`cwd` `None`; after the TTL (age `_targets_failed[FAKE_CT]` by `TARGETS_FAIL_TTL` under `_capability_lock`) third prefetch re-probes in the same call (`len(probes) == 3`, `kind == "path"`); fourth served by memo). Keep the breaker-charge and delivery assertions.
    - `test_exit_after_positional_fallback_keeps_the_memos` (`:2474-2495`): last step asserts `_targets.get(FAKE_CT) is False` (was `assertNotIn`, `:2494`).
    - `test_reaction_consumes_a_reported_true_form` (`:2511-2519`): `_targets.get(FAKE_CT) is False` (was `assertNotIn`, `:2519`).
  - **Item 3, Hermes** (one memo, long-lived process; age state, never patch the clock — spec "Moving time"; breaker aged via `_BREAKER._open_until`): new test class with the six cases + the out-of-order check: (1) loop gone over 10 prefetches; (2) positional calls fail too; (3) downgrade to no `wisdom match` before the flag call; (4) downgrade to no flags; (5) check probe says nothing (timeout); (6) residual downgrade after the mark (Q4 accepted: three charges in that window, then TTL re-probe → `capability_missing`, no charge); plus **the check probe runs after the query is settled**: case 3's prefetch 1 on a real thread (override the inline `_spawn` of `:1102` for this test), patched `--help` blocks on an `Event`, transform returns and records `exit` while the provisional mark holds; then set, bounded join, `_capability[ct] is False`, no mark.

- [ ] **Step 1:** write the tests.
- [ ] **Step 2: Run (expect red)** — cwd `integrations/hermes`: `TMPDIR=/tmp/t9tmp env -u CT_WISDOM_VERBOSE -u CT_WISDOM_VERBOSE_LOG python3 -m unittest discover -s tests`. Expected: the new item-1/item-3 tests error/fail (names D1 adds are absent); the three item-4 rewrites **fail on assertions** (not `AttributeError` — Task 1's tolerant save makes that so); every other test passes. Record names.
- [ ] **Step 3: Commit + push**

```bash
git add integrations/hermes/tests/test_ct_wisdom_live.py integrations/hermes/tests/test_ct_wisdom_activity.py
git commit -m "test(hermes): pin the flag-failure mark, check probe and TTL expiry (red; spec 2026-12-01 D1/D2)"
git push origin impl/108-activity-targets-hardening
```

---

### Task 3: Claude Code tests for D1/D2 (written red)

**Spec:** Testing items 2 (CC), 3 (CC), 4 (CC); D1 "`ct.json` marker", "`find_ct` never stores a mark as `targets: false`", "Which store answers".
**Depends on:** Task 1.

**Files:**
- Modify: `integrations/claude-code/tests/test_wisdom_cc.py`:
  - `CtTargetsTests` (`:525`), beside the `drop_ct_targets` tests (unchanged): marker-record cases (merge keeps `at`/`capable`/`brief`, removes `targets`, sets `targets_failed_at`); **no matching record** (no file / other `path` / past `CT_CACHE_MAX_AGE`) → fresh record reading `capable: True, targets: False, brief: None`; binary removed → nothing, no raise; **`sig` guard** (rewrite binary with new size before `mark_ct_targets_failed(..., sig)` → byte-identical file, both with no file and with an old-`sig` record; same `sig` writes; `sig=None` writes nothing); **`settle_ct_flag_exit`** one case per answer against a `capable: true, targets: true` record, plus `sig=None` writes nothing, never raises; **lost mark** (`_atomic_write` raises `OSError`) no raise, next `activity_targets` (fresh memo) probes once; **`find_ct` with a live memo mark** (brief-only record) writes `capable: true` and no `targets` key; `read_ct_cache` window semantics (in TTL → False; after → None; future timestamp → None; `targets: true` beside in-window marker → False; `targets_failed_at` of `true`/`false`/string ignored); brief write keeps marker; probe write with new `targets` drops it; older-CTI merge (copy only `capable`/`brief`/`targets`) → no marker, no `targets`; `sig` change drops the record.
  - `ActivityTargetsTests` (`:600`): the two-stores-disagree cases (a) and (b), injected clocks, probe patched to count.
- Modify: `integrations/claude-code/tests/test_activity_delivery_cc.py`:
  - `Base` (`:93-95`): add `self.check_answer = (True, True)` and `self._patch(ct_wisdom_live, "probe_match_help", self._check)` where `_check` appends `("check", None, None, None)` to `self.calls` and returns `self.check_answer` (Task 1's tolerant `_patch` makes this safe pre-D1).
  - `TargetFlagTests.seed()` (`:618-629`): stop installing `flags_of` (`:625-629`); install `_REAL_HAS_TARGET_FLAGS` instead; keep the `_targets` write and cleanup (`:621-623`). Docstrings at `:604-608` and `:619` name the check probe and the mark, not "drops", "forgets", `forget_targets`.
  - `test_exit_on_a_flag_call_drops_targets_forgets_and_reprobes` (`:677`) → renamed `test_exit_on_a_flag_call_marks_targets_failed_and_goes_positional`, new expected values exactly as Testing item 4 (one charge kept; one `"check"`; `cache()["targets"] is False`; `capable` True; `_targets[self.ct] is False`; next batch after `reset_capability_cache()` → no re-probe, positional, `ct-fact:b1` delivered; after the TTL (age `targets_failed_at` in `ct.json`, fresh memo) exactly one re-probe, `["probe", "match"]` tail, `targets` True, `kind` `"path"`).
  - `test_reaction_consumes_a_reported_true_form` (`:752-765`): one `"check"`; `cache()["targets"] is False`; `_targets.get(self.ct) is False`; charge assertion kept.
  - **Hook-level item 2 cases** (through `post_tool_batch`): `activity_targets`' budget return and probe-said-nothing return → positional exit keeps today's path (one charge, no `"check"`, `ct.json` byte-identical); flag-form exit with < `PROBE_TIMEOUT` left (`cc._clock` patched) → no `"check"`, drop, memo forgets, one charge; check probe times out / raises `OSError` → same drop, next hook probes once; **hook passes the pre-probe `sig`** (swap inside check probe → nothing written; swap inside `match_wisdom` → answer stored under new `sig`; control writes the mark; one charge each). Placement in this file is a plan decision (CONTROLLER CHECK #5).
  - **Item 3, CC** (new class, `reset_capability_cache()` at the start of every simulated hook; TTL aged in `ct.json` and memo; breaker aged by rewriting the breaker file's `open_until`; when the breaker is open, age both): cases 1-6 and the out-of-time fallback, as Testing item 3; case 1 has the **control run** with `cc.mark_ct_targets_failed` patched to a no-op, which must fail the 1-flag-call check.

- [ ] **Step 1:** write the tests.
- [ ] **Step 2: Run (expect red)** — G-TMP; then cwd `integrations/claude-code`: `TMPDIR=/tmp/t9tmp env -u CT_WISDOM_VERBOSE -u CT_WISDOM_VERBOSE_LOG python3 -m unittest discover -s tests`. Expected: new tests red; the two rewrites fail on assertions; nothing else red. Record names.
- [ ] **Step 3: Commit + push**

```bash
git add integrations/claude-code/tests/test_wisdom_cc.py integrations/claude-code/tests/test_activity_delivery_cc.py
git commit -m "test(claude-code): pin the ct.json flag-failure marker and check probe (red; spec 2026-12-01 D1/D2)"
git push origin impl/108-activity-targets-hardening
```

---

### Task 4: Docker Agent tests for D1/D2 (written red)

**Spec:** Testing items 2 (DA, new file), 3 (DA), 4 (DA); D2 `_support.py` list; D1 "Docker Agent's time guard".
**Depends on:** Task 1.

**Files:**
- Modify: `integrations/docker-agent/tests/_support.py`:
  - `FakeCT`: `self.forgotten` (`:74`) → `self.settled = []`; add `self.marked = set()`, `self.check_answer = (True, True)`. Replace fake `forget_targets` (`:105-108`) with `settle_flag_exit(self, path, answer)`: append `(path, answer)`; `self.flags = None` if `answer is None` else `False` (for `path == self.PATH`); `marked.add(path)` only on `(True, True)`. Add `targets_failed(self, path)` → `path in self.marked and self.flags is False`; `probe_match_help(self, path)` → append `("check", None, None, None)`, return `self.check_answer`; `new_hook(self)` → `flags = None`, `marked.clear()`.
  - `patched()` (`:139-159`): remove `forget_targets` from the saved/installed/restored tuple (it is deleted in Task 10); install `settle_flag_exit`, `probe_match_help`, `targets_failed` through Task 1's tolerant path; restore puts each back or deletes it.
- Create: `integrations/docker-agent/tests/test_ct_cache_da.py` — every Testing item 2 case listed in Task 3 (`test_wisdom_cc.py` part), mirrored against `ct_wisdom_da` (`read_ct_cache` `:374`, `write_ct_cache` `:389`, `drop_ct_targets` `:422`, `find_ct` `:456`, `activity_targets` `:481`).
- Modify: `integrations/docker-agent/tests/test_fail_closed.py`:
  - `test_exit_on_a_flag_call_drops_targets_forgets_and_reprobes` (`:432-456`) → renamed `..._marks_targets_failed_and_goes_positional`; expected values per Testing item 4 (one `"check"`; `cache()["targets"] is False`; `fake.settled == [(FakeCT.PATH, (True, True))]`; `fake.flags is False`; `fake.new_hook()`; recovery positional with **no** new probe; after the TTL exactly one probe).
  - `test_reaction_consumes_a_reported_false_form` (`:458-483`): `fake.settled == []`, no `"check"` (was `:482`).
  - `test_reaction_consumes_a_reported_true_form` (`:485-500`): `cache()["targets"] is False`; `fake.settled == [(FakeCT.PATH, (True, True))]` (was `:500`).
  - **Hook-level item 2 cases and item 3 DA cases** (cases 1-6, out-of-time with `da._clock` patched so `deadline - _clock() < PROBE_TIMEOUT` at the flag exit — the hook still renders the `pending_live` result claimed in Phase A): new class here (CONTROLLER CHECK #5). Every simulated hook calls `fake.new_hook()`. Case 1 control: `da.mark_ct_targets_failed` patched to a no-op must fail the 1-flag-call check.

- [ ] **Step 1:** write the tests and fakes.
- [ ] **Step 2: Run (expect red)** — G-TMP; then cwd `integrations/docker-agent`: `TMPDIR=/tmp/t9tmp env -u CT_WISDOM_VERBOSE -u CT_WISDOM_VERBOSE_LOG python3 -m unittest discover -s tests`. Expected: new tests red; three rewrites fail on assertions; nothing else red (the pre-D1 hook now calls the real, unfaked `forget_targets` — harmless to unlisted tests; if one turns red, it is a missed reference → Task 5 rule).
- [ ] **Step 3: Commit + push**

```bash
git add integrations/docker-agent/tests/_support.py integrations/docker-agent/tests/test_ct_cache_da.py integrations/docker-agent/tests/test_fail_closed.py
git commit -m "test(docker-agent): ct.json marker unit tests, check-probe fakes, flag-failure loop cases (red; spec 2026-12-01 D1/D2)"
git push origin impl/108-activity-targets-hardening
```

---

### Task 5: THE RED RUN — all three host suites, D1 not yet written (gate only)

**Spec:** Testing item 4 ("runs all three hosts' suites **before** the D1 code change with the rewritten tests in place and records which fail"), "Sequencing".
**Depends on:** Tasks 1-4 committed. **No production file changed yet** (`git diff --stat main -- integrations/*/hooks integrations/*/scripts` is empty).

- [ ] **Step 1:** G-TMP; G-HERMES; G-CC; G-DA. Save each output to `/tmp/cti108-red-<host>.txt`.
- [ ] **Step 2: Adjudicate.** Expected red = (a) every new item 1/2/3 test, (b) every item-4 rewrite listed in Tasks 2-4 (each failing **on an assertion**, not on `AttributeError` at patch entry) **except** `test_reaction_consumes_a_reported_false_form`, which Task 4 Step 2 expected to stay green (only two of the item-4 rewrites were expected to fail). Any other red test = **missed reference**: add it to the relevant Task 2-4 list with its new expected value (never loosen), commit on top, re-run this task.
- [ ] **Step 3:** paste the per-host red list into the PR A body draft ("fails before" record). No commit.

**Gate:** the red list equals the expected list exactly.

---

### Task 6: D1/D2 shared memo — `ct_wisdom_live.py` (Hermes first, then byte-copy)

**Spec:** D1 "Constant", "In-process memo" (the code block is normative), "The mark holds `_capability`"; D2.
**Depends on:** Task 5.

**Files:**
- Modify: `integrations/hermes/scripts/ct_wisdom_live.py`:
  - add `TARGETS_FAIL_TTL = 3600` beside `BREAKER_PAUSE` (`:47`) and `_targets_failed = {}` beside the `_capability` / `_targets` memos;
  - `reset_capability_cache` also clears `_targets_failed`;
  - add `_forget_probe_locked`, `probe_match_help`, `_mark_expired_locked`, `mark_targets_failed`, `settle_flag_exit`, `targets_failed` exactly as the spec block;
  - `has_target_flags` (ends `:88-90`) gains `clock=time.monotonic` and the expired-mark `None`;
  - `has_match_capability` (`:101-126`) gains `clock=time.monotonic`, the expiry at its top, the spawn and returncode-gated answer moved to `probe_match_help` (`:109-119`), memo write kept under `if ct_path not in _capability:` (`:120-126`), plus the one docstring sentence;
  - **keep `forget_targets` (`:93-98`) for now** — its callers move in Tasks 7-9 and it is deleted in Task 10, so every commit on the branch runs (plan sequencing; CONTROLLER CHECK #6).
- Copy: `cp integrations/hermes/scripts/ct_wisdom_live.py integrations/claude-code/scripts/ct_wisdom_live.py` and `cp integrations/hermes/scripts/ct_wisdom_live.py integrations/docker-agent/scripts/ct_wisdom_live.py`.

- [ ] **Step 1:** implement in the Hermes copy; `cp` to both.
- [ ] **Step 2: Gate** —
  - G-CMP-LIVE (both `cmp`, silent);
  - G-PARITY;
  - cwd `integrations/hermes`: `TMPDIR=/tmp/t9tmp env -u CT_WISDOM_VERBOSE -u CT_WISDOM_VERBOSE_LOG python3 -m unittest discover -s tests -p test_ct_wisdom_live.py` → every item-1 test green **except** `forget_targets no longer exists` (green at Task 10);
  - G-TOOLS → OK.
- [ ] **Step 3: Commit + push**

```bash
git add integrations/hermes/scripts/ct_wisdom_live.py integrations/claude-code/scripts/ct_wisdom_live.py integrations/docker-agent/scripts/ct_wisdom_live.py
git commit -m "feat(live): flag-failure mark with TTL, probe_match_help, settle_flag_exit (spec 2026-12-01 D1)"
git push origin impl/108-activity-targets-hardening
```

---

### Task 7: D1 Hermes call site — provisional mark, check probe after `_finish`

**Spec:** D1 "Call sites" (Hermes row), "Hermes runs the check probe after the query is settled".
**Depends on:** Task 6.

**Files:**
- Modify: `integrations/hermes/scripts/ct_wisdom_activity_delivery.py`, `_run_prefetch` (`:298-347`):
  - `check = False` beside `result, failure, outcome = None, None, None` (`:303`);
  - `:338-339`: `ct_wisdom_live.forget_targets(path)` → `ct_wisdom_live.mark_targets_failed(path)` and `check = True`;
  - `finally` (`:346-347`): `_finish(p, result, failure, outcome)` first, then `if check:` → `try: ct_wisdom_live.settle_flag_exit(path, ct_wisdom_live.probe_match_help(path))` / `except Exception: logger.debug("wisdom-activity: check probe failed", exc_info=True)`;
  - update the comment at `:325-329` ("forget only on an exit of a flag call") to name the mark and the check probe.
- Before editing, confirm this file is Hermes-only (not on the parity list): `grep -n ct_wisdom_activity_delivery tests/tools/test_shared_script_parity.py` → expect no hit; if it hits, apply the Hermes-first + `cp` rule and add `cmp` to the gate.

- [ ] **Step 1:** implement.
- [ ] **Step 2: Gate** — G-HERMES: all green except `forget_targets no longer exists`. G-PARITY.
- [ ] **Step 3: Commit + push**

```bash
git add integrations/hermes/scripts/ct_wisdom_activity_delivery.py
git commit -m "feat(hermes): mark a failed flag call and settle it with a check probe after the query (spec 2026-12-01 D1)"
git push origin impl/108-activity-targets-hardening
```

---

### Task 8: D1 Claude Code — `ct.json` marker, `settle_ct_flag_exit`, `find_ct` guard, call site

**Spec:** D1 "`ct.json` marker", "When the marker write is lost", "Calls already in flight", "Older CTI", "`find_ct` never stores a mark as `targets: false`", "Call sites" (CC row).
**Depends on:** Task 6.

**Files:** `integrations/claude-code/hooks/ct_wisdom_cc.py`
- `read_ct_cache` (`:737-752`): read `targets_failed_at`; when `isinstance(v, (int, float)) and not isinstance(v, bool)`, it decides `targets` (`False` iff `0 <= now - v < ct_wisdom_live.TARGETS_FAIL_TTL`, else `None`) and any `targets` field is ignored; any other value is ignored as absent.
- `write_ct_cache` (`:755-784`): new keyword `targets_failed_at=None`. Given → record gets the marker and **no** `targets` field, even in a merge. Not given → the merge (`:770-774`) carries an old numeric `targets_failed_at` over only when `targets is None`; a new `targets` value drops it.
- New `mark_ct_targets_failed(wdir, view, path, sig)` after `drop_ct_targets` (`:787-813`, unchanged): `write_ct_cache(wdir, view, path, capable=True, sig=sig, targets_failed_at=time.time())`; `sig is None` → nothing. Docstring states the lost-write bound (one more probe/flag call/charge per lost write; breaker opens from this cause only if two marks in a row are lost), the age-out case, and the in-flight-calls case, replacing `drop_ct_targets`' "healed by the next probe write" wording for this function. Never raises.
- New `settle_ct_flag_exit(wdir, view, path, answer, sig)`: `answer is None` → `drop_ct_targets(wdir, view, path)`; `sig is None` → nothing; `(True, True)` → `mark_ct_targets_failed`; else → `write_ct_cache(wdir, view, path, capable, targets=False, sig=sig)`. Never raises.
- `find_ct` (`:872-875`): `targets=None if ct_wisdom_live.targets_failed(path) else ct_wisdom_live.has_target_flags(path)`.
- Call site (`:1106-1112`): `if deadline - _clock() >= ct_wisdom.PROBE_TIMEOUT: sig = _file_sig(path); answer = ct_wisdom_live.probe_match_help(path)` else `answer = sig = None`; then `settle_ct_flag_exit(wdir, view, path, answer, sig)`, `ct_wisdom_live.settle_flag_exit(path, answer)`, `breaker.record_failure()`. Rewrite the comment at `:1107-1109`. `deadline` is the one taken at `:1082`.

- [ ] **Step 1:** implement.
- [ ] **Step 2: Gate** — G-TMP; G-CC: all green except anything asserting `forget_targets` is gone. G-TOOLS.
- [ ] **Step 3: Commit + push**

```bash
git add integrations/claude-code/hooks/ct_wisdom_cc.py
git commit -m "feat(claude-code): ct.json flag-failure marker and check probe on a failed flag call (spec 2026-12-01 D1)"
git push origin impl/108-activity-targets-hardening
```

---

### Task 9: D1 Docker Agent — same marker + `TRANSFORM_CT_BUDGET` deadline

**Spec:** as Task 8, plus D1 "Docker Agent's time guard" and Call sites (DA row).
**Depends on:** Task 6 (and Task 8 as the reference shape; the two hook files are edited separately — not under parity).

**Files:** `integrations/docker-agent/hooks/ct_wisdom_da.py`
- `read_ct_cache` (`:374`), `write_ct_cache` (`:389`, merge block — spec cites `:405-409`, verify in Task 0), new `mark_ct_targets_failed` and `settle_ct_flag_exit` after `drop_ct_targets` (`:422`, unchanged) — same contract as Task 8.
- `find_ct` (`:469-473`): same `targets_failed` guard.
- `TRANSFORM_CT_BUDGET = 12.0  # seconds of ct time per tool_response_transform (hook timeout 15 s)` beside `PROMPT_BUDGET` (`:74`).
- `tool_response_transform` (`:993`): `deadline = _clock() + TRANSFORM_CT_BUDGET` at entry (`_clock` is `:75`).
- Call site (`:1090-1097`): check probe only when `deadline - _clock() >= ct_wisdom.PROBE_TIMEOUT`; else `answer = sig = None` → `settle_ct_flag_exit(wdir, view, path, None, None)` + `settle_flag_exit(path, None)` (today's drop and forget); one charge either way. The guard covers only the new spawn; `find_ct` / `activity_targets` keep their signatures (no deadline today: `:456`, `:481`).

- [ ] **Step 1:** implement.
- [ ] **Step 2: Gate** — G-TMP; G-DA: all green. G-TOOLS.
- [ ] **Step 3: Commit + push**

```bash
git add integrations/docker-agent/hooks/ct_wisdom_da.py
git commit -m "feat(docker-agent): ct.json flag-failure marker, check probe, transform ct budget (spec 2026-12-01 D1)"
git push origin impl/108-activity-targets-hardening
```

---

### Task 10: D2 — delete `forget_targets`; D1/D2 green gate

**Spec:** D2; Testing items 1 (last bullet), 4 (final grep), 5.
**Depends on:** Tasks 7-9.

- [ ] **Step 1:** delete `forget_targets` from `integrations/hermes/scripts/ct_wisdom_live.py`; `cp` to the CC and DA copies (as Task 6).
- [ ] **Step 2: Grep** (repo root): `grep -rn forget_targets integrations/ tests/` → only CHANGELOG lines (none until Task 15 adds them, which is fine).
- [ ] **Step 3: Gate** — G-CMP-LIVE; G-PARITY; G-TOOLS; G-TMP; G-HERMES; G-CC; G-DA — **all green**. Record the per-host "passes after" list next to Task 5's "fails before" list.
- [ ] **Step 4: Commit + push**

```bash
git add integrations/hermes/scripts/ct_wisdom_live.py integrations/claude-code/scripts/ct_wisdom_live.py integrations/docker-agent/scripts/ct_wisdom_live.py
git commit -m "refactor(live): remove forget_targets; settle_flag_exit(path, None) replaces it (spec 2026-12-01 D2)"
git push origin impl/108-activity-targets-hardening
```

---

### Task 11: D4 — `--path=` carries the computed target, untrimmed

**Spec:** D4 (code blocks normative), Testing item 6, Q3 ruling.
**Order inside the task (red-first):** equality check + whitespace unit tests (green on today's 290) → new vector (red in six suites, recorded) → code → green.

**Files:**
- Test: `tests/tools/test_activity_target_vectors.py` — in `test_every_vector` (`:179`), after `a = built[0]` (`:185`) and the `expected_query` check (`:191`): for every case whose activity verb is `read`/`write`/`edit`, `self.assertEqual(act.query_for(a), a.query, msg)` where `msg` says the `--path=` value would differ from the computed target (INTENT rule 9) and points to spec 2026-12-01 D4. No exemptions. Plus a whitespace-only unit test: an `Activity` with verb `read`, query `"   "` → `query_for` returns `''`.
- Test: `packages/ct-wisdom-core/tests/activity_vectors.test.ts` — same equality (`activityQuery(a) === a.query`) beside `:205`; whitespace-only unit test.
- Fixture: `tests/fixtures/make_activity_targets.py` — one `v(...)` call: name `"P4: a leading space on the first folder under the root is sent as is"`, tool `read_file`, args `{"path": P + "/ lead/x.md"}` (arg key per the file's other `read_file` vectors), `q=" lead/x.md"`, defaults `cwd=P`, `fs=PFS` (`:8-9`, `:15`), no `line=` (default `VERB[tool] + " " + q`, `:18`, gives `"read  lead/x.md"`). Regenerate `tests/fixtures/activity_targets.json` by the generator's documented command (read `test_vector_file_is_generated`, `:155`, for it — CONTROLLER CHECK #7).
- Code: `packages/ct-wisdom-core/src/activity.ts:1037-1039` (`activityQuery`) per spec block; `integrations/hermes/scripts/ct_wisdom_activity.py:967-969` (`query_for`) per spec block, then `cp` to `integrations/claude-code/scripts/` and `integrations/docker-agent/scripts/`.

- [ ] **Step 1:** add the equality checks + whitespace tests. Run G-TOOLS and G-CORE → **green** (passes on the 290 vectors before the code change, Testing item 6).
- [ ] **Step 2:** add the vector; regenerate. Run the six vector suites and record each red (fails on `expected_query`; the two shared suites also on the equality check):
  - repo root: `python3 -m unittest discover -s tests/tools -p test_activity_target_vectors.py`
  - `packages/ct-wisdom-core`: `npx vitest run tests/activity_vectors.test.ts`
  - `integrations/opencode`: `npx vitest run tests/test_wisdom_activity_vectors.ts`
  - `integrations/openclaw`: `npx vitest run tests/test_activity_vectors.ts`
  - `integrations/claude-code`: `TMPDIR=/tmp/t9tmp env -u CT_WISDOM_VERBOSE -u CT_WISDOM_VERBOSE_LOG python3 -m unittest discover -s tests -p test_activity_cc.py`
  - `integrations/docker-agent`: `TMPDIR=/tmp/t9tmp env -u CT_WISDOM_VERBOSE -u CT_WISDOM_VERBOSE_LOG python3 -m unittest discover -s tests -p test_activity.py`
- [ ] **Step 3: Commit the red state + push** (test-only; the branch is red only on this vector):

```bash
git add tests/tools/test_activity_target_vectors.py packages/ct-wisdom-core/tests/activity_vectors.test.ts tests/fixtures/make_activity_targets.py tests/fixtures/activity_targets.json
git commit -m "test(vectors): every path vector sends its computed target; edge vector 291 (red; spec 2026-12-01 D4)"
git push origin impl/108-activity-targets-hardening
```

- [ ] **Step 4:** the code change (TS + Hermes Python, then `cp`). If the TS hosts consume `ct-wisdom-core` through a build/vendor step, run it (CONTROLLER CHECK #8).
- [ ] **Step 5: Gate** — the six vector commands above → all green (record "passes after" suite by suite); G-CMP-ACT; G-PARITY; G-TOOLS (incl. `test_vector_file_is_generated`); G-CORE; G-OPENCODE, G-OPENCLAW, G-DEEPSEEK (by names); G-TMP; G-HERMES; G-CC; G-DA.
- [ ] **Step 6: Commit + push**

```bash
git add packages/ct-wisdom-core/src/activity.ts integrations/hermes/scripts/ct_wisdom_activity.py integrations/claude-code/scripts/ct_wisdom_activity.py integrations/docker-agent/scripts/ct_wisdom_activity.py
git commit -m "fix(activity): send path targets untrimmed — the --path= value is the computed target (INTENT rule 9; spec 2026-12-01 D4)"
git push origin impl/108-activity-targets-hardening
```

---

### Task 12: D5 items 1-4 — `scoping.sh` fixes

**Spec:** D5 items 1-4 (bash blocks normative), Testing item 7; Task 0 Step 3 listing.

**Files:** `integrations/claude-code/tests/e2e/scoping.sh` (plus any other site Task 0 Step 3 flagged as "producer can still be writing")
- Item 1 (`:405-418`): replace with the spec's nullglob / `streams` / `leak-grep.err` block; `elif`/`else` branches moved one level in, text unchanged.
- Item 2 (`:101-103`): `delivered_marker` captures then tests; no pipe.
- Item 3 (`:67-69`, `:95`, `:426-429`): `cleanup()` prints `failure evidence kept in: $WORK` when `KEEP_WORK` is 1; remove the `echo` from `die` (`:95`) and from the final failure branch (`:428`).
- Item 4 (`:96-100`): `fixture_count` with the trust comment, `^[a-z_]+$` check, `local n` on its own line, `|| { ...; return 2; }`.

- [ ] **Step 1:** implement.
- [ ] **Step 2: Gate** — repo root: `bash -n integrations/claude-code/tests/e2e/scoping.sh` (exit 0). Then the Testing item 7 direct checks, each run from a scratch harness in `/tmp/cti108-d5/` that sources or extracts the function under test (never committed); record each result for the PR body: missing-dir leak grep prints grep's error; planted hit + unreadable input prints error **and** hit; no `s*.out`/`s*.err` → the "no captured hook stdout/stderr" FAIL; `delivered_marker` on > 64 KiB context, marker on line 1, passes 50/50 under `pipefail`; injected unbound variable after `$WORK` exists prints the kept path once; `fixture_count db "x; drop"` returns 2 without running `sqlite3`; missing table returns 2 with its own message, no "integer expression expected".
- [ ] **Step 3:** the real run (`CT_E2E_REAL_CT` against a real `ct` on a scratch profile, CONTRIBUTING step 5) is done in Task 16; its log must show the `.out` and `.err` counts, each > 0.
- [ ] **Step 4: Commit + push**

```bash
git add integrations/claude-code/tests/e2e/scoping.sh
git commit -m "test(e2e): scoping.sh leak-grep reason and globs, SIGPIPE-free marker check, kept-path on every exit, fixture_count guard (spec 2026-12-01 D5)"
git push origin impl/108-activity-targets-hardening
```

---

### Task 13: D5 item 5 — `TestMatchKindCwd._vanishing_root`

**Spec:** D5 item 5 (helper block normative), Testing item 7 last line.

**Files:** `integrations/hermes/tests/test_ct_wisdom_live.py`, class `TestMatchKindCwd` (`:264`)
- add `_vanishing_root(self, tag, with_ct=False)` per the spec block (uses `_mkdtemp`, `:289`);
- use it in `test_removed_root_is_cwd_gone_when_ct_is_a_file` (`:376`), `test_removed_root_with_missing_ct_is_spawn` (`:398`), `test_match_wisdom_reports_sent_flag_form` (`:417`), replacing their hand-built blocks;
- `self.fancy` (`:286`) is `realpath`-ed like `self.root` (`:285`);
- after the change every `tempfile.mkdtemp` in the class is `_mkdtemp` or a child of a `_mkdtemp` parent. `TestVerbose`'s own `mkdtemp` (`:798` per spec) is out of scope.

- [ ] **Step 1:** implement.
- [ ] **Step 2: Gate** —
  - `mkdir -p /tmp/t9tmp-d5` (empty dir);
  - cwd `integrations/hermes`: `TMPDIR=/tmp/t9tmp-d5 env -u CT_WISDOM_VERBOSE -u CT_WISDOM_VERBOSE_LOG python3 -m unittest discover -s tests -p test_ct_wisdom_live.py` → OK;
  - `find /tmp/t9tmp-d5 -maxdepth 1 -name 'ct-live-*'` → no output.
- [ ] **Step 3: Commit + push**

```bash
git add integrations/hermes/tests/test_ct_wisdom_live.py
git commit -m "test(hermes): one managed helper for the vanishing-root block; realpath fancy root (spec 2026-12-01 D5)"
git push origin impl/108-activity-targets-hardening
```

---

### Task 14: D6.5 — `test_archive.ts` explicit timeouts (provisional `TSC_TIMEOUT = 60_000`)

**Spec:** D6.5, Testing item 9. Final `TSC_TIMEOUT` (and possibly `tar`'s limit) is set by Step M in Task 16.

**Files:** `integrations/opencode/tests/test_archive.ts`
- constants: `IT_MARGIN = 10_000`, `TSC_TIMEOUT = 60_000` (provisional; comment: measured by Step M, ≥ 3× slowest, rounded up to 10 s, never < `60_000`, capped at the `beforeAll` budget `120_000`).
- `run()` (`:48-55`): optional `timeout` in `opts`, passed to `execFileSync` only when given; `beforeAll` callers unchanged.
- `:187` `it`: `spawnSync` options (`:191`) gain `timeout: TSC_TIMEOUT`; `expect(tsc.status, ...)` (`:192`) message gains `tsc.error`; third argument `TSC_TIMEOUT + IT_MARGIN`; one `console.log` timing line for the `tsc` child.
- `:198` `it`: `run('tar', ['-tzf', packedNpm], { timeout: 60_000 })` (`:200`); third argument `60_000 + IT_MARGIN`; one `console.log` timing line.
- `:238`, `:257`, `:279` `it`s: third argument `60_000 + IT_MARGIN` (children at `:249`, `:266`, `:284` are `60_000`).
- Any other spawning `it` found in Task 0 Step 4 gets the same rule.

- [ ] **Step 1:** implement.
- [ ] **Step 2: Throwaway margin check (not committed).** In a scratch copy, one `it` whose child has a 2 s limit and sleeps 1.9 s, run once under a 2 s test timeout and once under 2 s + `IT_MARGIN`; record both results for the PR body; delete it.
- [ ] **Step 3: Gate** — cwd `integrations/opencode`: `npx vitest run` three times in a row (full-suite parallel load) → only the Task 0 baseline failure **names**, and `test_archive` green each time; `npm run typecheck` passes.
- [ ] **Step 4: Commit + push**

```bash
git add integrations/opencode/tests/test_archive.ts
git commit -m "test(opencode): explicit per-it timeouts for spawning archive cases; tsc/tar child limits (spec 2026-12-01 D6.5)"
git push origin impl/108-activity-targets-hardening
```

---

### Task 15: D7 — releases

**Spec:** D7; CONTRIBUTING step 7 (version bump, CHANGELOG entry, README row).

**Files:**
- Claude Code (D1, D2, D4): `integrations/claude-code/integration.yaml` `version: 0.6.0` → next, mirror `.claude-plugin/plugin.json#version`, `CHANGELOG.md`.
- Docker Agent (D1, D2, D4): `integration.yaml` `0.3.0` → next, mirror `plugin.json#version`, `CHANGELOG.md`.
- Hermes (D1, D2, D4): `integration.yaml` `0.9.0` → next, mirror `plugin.yaml#version`, `CHANGELOG.md`.
- DeepSeek `0.8.0`, OpenCode `0.6.1`, OpenClaw `0.5.0` (D4 via `ct-wisdom-core` — D4's own cost, Q3): `integration.yaml` + `package.json#version` + `CHANGELOG.md`.
- README status row(s) for each bumped integration.
- `packages/ct-wisdom-core/package.json`: bump only if repo convention versions it (CONTROLLER CHECK #9).
- Bump size (patch vs minor) per repo convention (CONTROLLER CHECK #9).
- CHANGELOG text: D1 (mark + check probe, TTL 3600 s, Q4 residual named), D2 (`forget_targets` removed), D4 (untrimmed `--path=`; argument trim remains, Q3). No README behaviour line for D4 (spec: not user-visible). D5/D6 are test-only → no bump expected (`EXEMPT_PATTERNS` `integrations/*/tests/**`, `ct_ci_policy.py:36`).

- [ ] **Step 1:** bump + CHANGELOG + README rows.
- [ ] **Step 2: Gate** — `git fetch --no-tags origin main` then G-POLICY (`python3 tools/ct_ci.py policy --base origin/main`) → pass; G-TOOLS.
- [ ] **Step 3: Commit + push**

```bash
git add integrations/claude-code/integration.yaml integrations/claude-code/.claude-plugin/plugin.json integrations/claude-code/CHANGELOG.md integrations/docker-agent/integration.yaml integrations/docker-agent/plugin.json integrations/docker-agent/CHANGELOG.md integrations/hermes/integration.yaml integrations/hermes/plugin.yaml integrations/hermes/CHANGELOG.md integrations/deepseek/integration.yaml integrations/deepseek/package.json integrations/deepseek/CHANGELOG.md integrations/opencode/integration.yaml integrations/opencode/package.json integrations/opencode/CHANGELOG.md integrations/openclaw/integration.yaml integrations/openclaw/package.json integrations/openclaw/CHANGELOG.md README.md
git commit -m "chore(release): bumps and changelogs for the activity-targets hardening batch (#108)"
git push origin impl/108-activity-targets-hardening
```

(Adjust the `git add` list to the mirror paths that actually exist; verify each with `git status` first.)

---

### Task 16: PR A — draft, Step M (D6.5 timings), full suites, e2e, body

**Spec:** header "Step M", D6.5 measurement rules, D8 PR A, Testing items 6, 7, 9, 10; D3 (PR-body note only).

- [ ] **Step 1: Open the draft** — `gh pr create --draft --base main --head impl/108-activity-targets-hardening --title "Activity targets hardening: flag-failure mark, untrimmed --path=, harness nits (#108)"` with a body stub (completed in Step 6). The 3-runner CI matrix runs.
- [ ] **Step 2: Step M for PR A.** From the job logs on all three runners (`windows-latest` included) read the `tsc` and `tar` timing lines; also time them on the developer machine under full-suite load. `TSC_TIMEOUT` = max(60_000, 3 × slowest, rounded up to the next 10 s), capped at 120_000 (above the cap → stop, report: the `tsc` child needs its own fix). `tar`: if 3 × slowest > 60 s, apply the `tsc` rule. A provisional value that times out on a runner is itself a measurement: raise within the caps and re-run. A changed value lands as a follow-up commit (Task 14's file), pushed; that CI run is the one the PR body quotes.
- [ ] **Step 3: Full suites** — G-TOOLS; G-TMP; G-HERMES; G-CC; G-DA; G-CORE; G-OPENCODE; G-DEEPSEEK; G-OPENCLAW (TS failures adjudicated by **names** vs Task 0); G-PARITY; G-CMP-LIVE; G-CMP-ACT; G-POLICY. Quote real counts.
- [ ] **Step 4: e2e on a scratch profile** (CONTRIBUTING step 5; Testing item 7): one `scoping.sh` run against a real `ct` (`CT_E2E_REAL_CT`), record CT build, the `.out`/`.err` counts (each > 0), result.
- [ ] **Step 5: Final greps** — `grep -rn forget_targets integrations/ tests/` → CHANGELOG lines only.
- [ ] **Step 6: PR A body** must contain: `Closes #108`; spec pin `65f4065` and rulings record PR #116 comment 7316185358; Step 0 record (Task 0); D2/Testing-item-4 "fails before / passes after" lists (Tasks 5, 10); **D3 note**: PR #110 resolved the `match.ts` bullet, quoting `packages/ct-wisdom-core/src/match.ts:167-173`; D4 six-suite "fails before / passes after" record (Task 11); D5 direct-check results + e2e run (Tasks 12, 16); D5 item 2 `| grep -q` listing (Task 0); D6.5 map (each spawning `it` → child limit → test timeout) with Step M times, the 3× check and the throwaway margin result; D7 policy-job result; "#108's #106 item moves to PR B"; "TS-host flag-failure marker: #117 (Q1)"; Q4 residual stated as accepted.
- [ ] **Step 7:** independent reviews per CONTRIBUTING step 6; mark ready only on owner ask. Never force-push.

---

### Task 17: Pointer — TS-host flag-failure marker is #117

**Spec:** Q1 ruling. No work in this plan. DeepSeek, OpenCode, OpenClaw keep today's flag-form reset rule; the PR A body links #117 (Task 16 Step 6). Any review comment asking for TS marker work is answered with "#117".

---

## PR B (test-only, #106) — starts only after PR A has merged

Branch: `git fetch origin main` then `git switch -c impl/106-exactly-once-replay origin/main`. All files are under `integrations/docker-agent/tests/` (exempt from the version gate; G-POLICY confirms). `_support.py` regions: PR A touched the fake memo functions and the `patched()` tuple; PR B touches `FakeCT.match_wisdom` (`:120-128` at the plan's base — re-locate after the rebase) and adds `SeededScheduler` as new code.

### Task 18: D6.1 — "before" coverage counts, then answers without the shared `rng`

**Spec:** D6.1, "Seeds name new sessions after D6.1", "Coverage check (plan Step M)", Testing item 8 (vacuity guards).

**Files:** `integrations/docker-agent/tests/test_exactly_once_da.py`, `integrations/docker-agent/tests/_support.py`

- [x] **Step 1: Coverage instrumentation (first commit, before D6.1).** Each randomized test (`test_randomized_sessions`, `test_no_fact_twice_with_a_target_capable_share`; at base `:128`, `:142`) prints one log line at its end with, per vacuity guard (flag share, `from_recall`, `from_brief`, `flag_facts & delivered`), how many sessions satisfied it, plus the test's wall time. Mechanism is a plan choice (CONTROLLER CHECK #10).
- [x] **Step 2: "Before" run on today's tree** (no D6.1): Step 1's instrumentation commit is committed and pushed **before** this step (it precedes the "before" run and the PR B open, so CI runs on the instrumented baseline). cwd `integrations/docker-agent`: `TMPDIR=/tmp/t9tmp env -u CT_WISDOM_VERBOSE -u CT_WISDOM_VERBOSE_LOG python3 -m unittest discover -s tests -p test_exactly_once_da.py` → record the counts and wall time (developer machine); push and open the draft PR B (`gh pr create --draft --base main --head impl/106-exactly-once-replay --title "Exactly-once: reproducible seeded sessions and a lock-boundary search (#106)"`), so CI records the per-runner "before" wall time (D6.3 budget baseline).
- [x] **Step 3: D6.1.** In `run_session` (`:164`): `epoch = [0]`, bumped on the main thread before each user turn and each batch; `match(query, kind=None)` uses `r = random.Random("%d:%d:%s" % (seed, epoch[0], query))` and never touches `rng` (today `:175`); the F4 guard uses the `kind` argument, not `fake.kinds[-1]` (`:176`). `FakeCT.match_wisdom` (`_support.py`) passes `kind=` to the callable only when it accepts a `kind` keyword (`inspect.signature`); one-argument callables keep working. Rewrite the comment at `:168-170` (D6.1 changed the `rng` sequence; pre-D6.1 seeds, #106's seed 3 among them, name different sessions now; with D6.2 a `(seed, sched_seed)` pair replays one run exactly *while neither the wall-clock budget branch nor the stall watchdog (`SCHED_STALL`) fires* — the conditional-exactness bound, documented in the PR body's D6.2 section). `share_rng` (`:171`) stays.
- [x] **Step 4: "After" counts** — same command as Step 2; each guard must still fire on the CI seed set. If one does not: add the main-thread-assigned batch position to the key (D6.1), re-run. Record both count sets.
- [x] **Step 5: Gate** — G-TMP; G-DA green.
- [x] **Step 6: Commit + push** (only the D6.1 changes — `test_exactly_once_da.py` + `_support.py`; the instrumentation commit was already committed and pushed in Steps 1-2, before the "before" run)

> **DONE 2026-12-01 (controller-verified):** instrumentation `65a3c71`, D6.1
> `37cf805` (2 files +20/-6), messages byte-exact, tree clean, ls-remote ==
> HEAD. Before counts: randomized_sessions sessions=40 from_brief=80
> from_recall=75 flag_share=0 positional=435 wall=5.57s; capable_share
> sessions=40 flag_share=22 positional=278 from_brief=80 from_recall=75
> flag_facts&delivered=14 wall=5.32s. After (controller re-run): 82 / 75 /
> flag_share=22 / flag_facts&delivered=14 — every fired guard still fires; no
> fallback (batch position in key) needed. G-DA 230 tests OK exit 0 at
> `37cf805`. NOTE: the informational `positional` count (a `fake.kinds`
> call-tally, not a guard) wobbles run-to-run in the free-running harness
> (448–452 / 283–286 observed across 5 controller runs) — async-delivery call
> timing, expected pre-D6.2; guards and decisions are run-stable. D6.2's
> scheduled replay must be count-stable; this wobble is the contrast baseline.

```bash
git add integrations/docker-agent/tests/test_exactly_once_da.py integrations/docker-agent/tests/_support.py
git commit -m "test(exactly-once): fact answers keyed by (seed, epoch, query), never the shared rng (#106, spec 2026-12-01 D6.1)"
git push origin impl/106-exactly-once-replay
```

---

### Task 19: D6.2 — `SeededScheduler` and its self-tests

**Spec:** D6.2 (all bullets normative), Testing item 8 (pass-through, determinism, injected delay, watchdog, holder that never returns).

**Files:** `integrations/docker-agent/tests/_support.py` (new `SeededScheduler`, `SCHED_STALL = 120`), `integrations/docker-agent/tests/test_exactly_once_da.py` (`Host.batch`, `:89-100`; new self-tests)

- [x] **Step 1: Self-tests first (red).** Main-thread pass-through (no `batch_index` → real lock, no token, no trace event; a full session's user-turn requests run with no stall); determinism (same `(seed, sched_seed)` twice → equal `(thread, event, lock)` traces and `kinds`); determinism under injected 0-50 ms unseeded sleeps before the start yield (3 runs equal); watchdog (holder sleeping past a stubbed `SCHED_STALL` between yields fails with the trace; slow-but-yielding holder over `SCHED_STALL` in total does not; a raising thread passes the token on); holder that never returns (blocks on an unset `Event` while holding the real lock; stubbed `SCHED_STALL = 2` s; fails with the dump in < 10 s, no hang). Run → red (no scheduler yet).
- [x] **Step 2: Implement** per D6.2: patch `da.locked` (`ct_wisdom_da.py:298`) with the wrapper; yields at start / outermost enter / outermost exit / end (nested `locked` does not yield); batch index assigned on the main thread before any start; `threading.local()` `batch_index` set as `run(i)`'s first statement (`:93-96`) and cleared in the `finally` that yields at end; pass-through for non-batch callers; pick only when `parked + ended == n`, candidates sorted by index, `rng = random.Random("%d:%d:sched:%d" % (seed, sched_seed, batch_no))`, one draw per pick; trace tuples + separate `time.monotonic()` stamps; lock = base name of the locked path; daemon watchdog per batch checking every 1 s for progress (time since last event) ≥ `SCHED_STALL` → `stalled` + abort mode; batch threads `daemon=True`; main thread loops `join(timeout=1.0)` checking `stalled` and watchdog liveness; failure message prints `seed`, `sched_seed`, `batch_no`, trace tuples; stall dump adds stamps, store state, token holder, parked/ended/neither.
- [x] **Step 3: Gate** — G-TMP; G-DA green.
- [x] **Step 4: Commit + push**

```bash
git add integrations/docker-agent/tests/_support.py integrations/docker-agent/tests/test_exactly_once_da.py
git commit -m "test(exactly-once): seeded cooperative scheduler at lock boundaries, progress watchdog, bounded joins (#106, spec 2026-12-01 D6.2)"
git push origin impl/106-exactly-once-replay
```

> **DONE 2026-12-01 (controller-verified):** commit `c0edae7` (2 files
> +479/-5, message byte-exact, tree clean, ls-remote == HEAD). RED first:
> 5 SeededSchedulerTests failed with ImportError (no `SeededScheduler` in
> `_support`), pre-existing randomized tests stayed green (7 tests, 5
> errors, exit 1). Green: G-DA **235 OK** exit 0 (230 baseline + 5 new;
> controller re-run 30.7s). Controller conformance sweep: scheduler `run(i)`
> sets `threading.local().batch_index` as first statement; rng key
> `%d:%d:sched:%d` per batch_no; picks gated on parked+ended==n, candidates
> index-sorted, one draw per pick; trace tuples + monotonic stamps; watchdog
> 1 s tick on stamp staleness vs SCHED_STALL; daemon threads; bounded
> `join(timeout=1.0)` loop checking `stalled` + watchdog liveness; dump
> carries seed/sched_seed/batch_no/stalled; free-running pass-through lane
> unchanged (`_SCHEDULER = None` default). Scheduler self-tests green twice
> consecutively (5 tests × 2 runs, 7.5s each).
>
> **Fold notes (rungs 1-3):** rung 1 added the raising-thread self-test
> (`test_lock_body_exception_keeps_yields` → 6 SeededSchedulerTests) and
> de-flaked the watchdog stall assertion; rung 2 folded 5-of-6 review
> fixes (per-shape vacuity guards, `locked` pass-through signature,
> `_uninstall` restore, `FakeCT._call_match` signature inspection; the
> deterministic-clock-in-real-lanes minor was adjudicated dropped —
> behavior-breaking). Rung 3 fold: free-running `Host.batch` error
> propagation (per-thread exceptions re-raised with index + completion
> order; new focused test in `ExactlyOnceTests`), `gate.set()` in the
> holder test's `finally`, `store_state` at the real-lane
> `sched.run_batch` call site, non-vacuous `clock_reads` assertion,
> thread-1 end assertion relaxed to ran-and-ended, watchdog + thread
> starts moved inside `run_batch`'s `try`. G-DA now **238 tests OK**
> (237 + the rung-3 red-first test); SeededSchedulerTests = 6.
> **Fold note (T3c 2026-12-01, counts current):** SeededSchedulerTests is
> now **7** (rung 1 added the lock-body-exception test; T3b added the
> never-entered test) and G-DA is **239 OK** (235 at Task 19, 236 at
> Task 20, 237 at rung-1, 238 at rung-3, 239 at T3b).

---

### Task 20: D6.3 / D6.4 — scheduled randomized tests, free-running stress test, env seed ranges

**Spec:** D6.3 ("CI seed set", "CI budget"), D6.4 (env vars), Testing item 8.

**Files:** `integrations/docker-agent/tests/test_exactly_once_da.py`

- [x] **Step 1:** `CI_SCHED_SEEDS = (0, 1)` class attribute; both randomized tests run session seeds `range(SESSIONS)` (`SESSIONS = 40`, `:117`, unchanged) × schedule seeds under the scheduler. `CT_EO_SCHED_SEEDS` / `CT_EO_SESSION_SEEDS` (inclusive `a-b`) read once at class setup; unset → `CI_SCHED_SEEDS` / `range(SESSIONS)`; an unparsable value fails at once.
- [x] **Step 2:** new `test_free_running_batches_exactly_once`: today's free threads (D6.1 answers), session seeds `0-39` in each of the two session shapes = 80 sessions, every runner; failure prints the seed and each batch's completion order. Its count is never cut.
- [x] **Step 3:** each measured test prints its wall time as one log line (`print`).
- [x] **Step 4: Gate** — G-TMP; G-DA green; one env-var parse check: cwd `integrations/docker-agent`: `CT_EO_SCHED_SEEDS=x TMPDIR=/tmp/t9tmp env -u CT_WISDOM_VERBOSE -u CT_WISDOM_VERBOSE_LOG python3 -m unittest discover -s tests -p test_exactly_once_da.py` → fails at class setup with a parse error.
- [x] **Step 5: Commit + push**

```bash
git add integrations/docker-agent/tests/test_exactly_once_da.py
git commit -m "test(exactly-once): CI schedule seeds, free-running stress test, env seed ranges for the search (#106, spec 2026-12-01 D6.3/D6.4)"
git push origin impl/106-exactly-once-replay
```

> **DONE 2026-12-01 (controller-verified):** commit `e691809` (1 file
> +143/-33, byte-exact msg, ls-remote == HEAD). Controller re-runs: G-DA
> **236 OK** exit 0 (239 as of the T3c fold 2026-12-01); scheduled-lane
> determinism BYTE-EQUAL across two
> controller runs (sched_seed 0/1 → 77/75·14·23 and 114/112; aggregates
> 152/226 identical); free-running lane wobbles as designed (285/282).
> Env-parse gate: `CT_EO_SCHED_SEEDS=x` → ValueError at setUpClass.
> **Fold (Task 19 de-flake) `40f2ac5`:** watchdog stall assertion read
> `stamps` raw while a still-recording holder raced it — root-caused
> controller-side (NOT a scheduler defect; `_record` appends paired under
> `_cond`); fix = cond-guarded `stamps_snapshot()`. G-DA 236 OK + 15/15 and
> 10/10 watchdog bursts clean (child + controller). Acceptance granted after
> the fold: new-flake bar held acceptance until it landed.

---

### Task 21: PR B — Step M (coverage, `SCHED_STALL` gap, CI budget, search), body

**Spec:** Step M; D6.1 coverage; D6.2 `SCHED_STALL` rule; D6.3 CI budget; D6.4 search, budget, outcomes; D8 PR B.

- [x] **Step 1: Coverage counts** from the draft PR's CI run (and locally): each guard fires on the CI seed set (Task 18 Step 4 rule if not).
- [x] **Step 2: `SCHED_STALL`** — longest gap between two trace events on all three runners; `SCHED_STALL` ≥ 10 × that gap, else raise it; never below 60 s. Change → follow-up commit, push.
- [x] **Step 3: CI budget** — new `test_exactly_once_da.py` wall time ≤ 4 × the Task 18 "before" time on the slowest runner; else `CI_SCHED_SEEDS = (0,)` and re-run the coverage check; still over → **stop, report times to the owner**. The free-running count is never cut.
- [x] **Step 4: D6.4 search** (developer machine, POSIX): time 40 sessions under one schedule seed → mean `t`; full search `test_no_fact_twice_with_a_target_capable_share` seeds `0-39` × schedule seeds `0-199` (8,000 sessions), sharded by session seed if needed, cap **2 h** wall (cut the schedule range to fit, never below `0-49`); `test_randomized_sessions` schedule seeds `0-19` inside the same cap. Example shard (cwd `integrations/docker-agent`): `CT_EO_SESSION_SEEDS=0-9 CT_EO_SCHED_SEEDS=0-199 TMPDIR=/tmp/t9tmp env -u CT_WISDOM_VERBOSE -u CT_WISDOM_VERBOSE_LOG python3 -m unittest discover -s tests -p test_exactly_once_da.py -k test_no_fact_twice_with_a_target_capable_share` (bare `python3 -m unittest test_exactly_once_da...` fails from the docker-agent cwd — CHECK #11 resolution, verified empirically).
  - **Violation found** → it replays exactly; **stop D6.1-D6.4 work**, report to the owner (product fix lane is the owner's call). PR A is unaffected.
  - **None found** → PR body records "**no lock-boundary window found (POSIX)**", search size actually run, `t`, and the two classes it cannot cover (Windows lock path; true simultaneity — covered only by the free-running test).
- [x] **Step 5: Gate** — G-TMP; G-DA; G-POLICY (no bump expected); CI green on all three runners incl. `windows-latest`.
- [x] **Step 6: PR B body:** `Refs #106` (**not** `Closes`); D6.1 seed-shift statement (#106's seed 3 no longer names its family; the search replaces it); coverage before/after counts; `SCHED_STALL` gap; CI before/after wall times per runner; every search shard's full command line incl. env vars; outcome wording per D6.4; does not call #106 a test-determinism flake. Reviews per CONTRIBUTING step 6; ready only on owner ask.

> **DONE 2026-12-01 (controller-verified):** Step 4 search NO_VIOLATION (6/6
> shards rc=0, 324 s, full 0-199 + 0-19, log `d64-search.log`). Step 5:
> G-TMP/G-DA green; G-POLICY ok (no bump); **CI green on 5e46820 — 15/15
> checks completed, 0 failures, all three runners incl. windows-latest**
> (watcher-script crash in the background shell was a broken snap PATH, not
> CI). Step 6: PR body applied via REST (5,173 chars) and read back — carries
> Refs-not-Closes, seed-shift statement, before/after coverage, SCHED_STALL
> gap + 10× rule result, per-runner budget table, verbatim shard commands,
> "no lock-boundary window found (POSIX)" + the two uncovered classes,
> honesty ledger (both CI flakes + fixes). TASK 21 COMPLETE → PR B ready for
> its review ladder (ready-flip stays with the owner).

---


## CONTROLLER RESOLUTIONS (recorded at lane open, 2026-12-01 — these supersede any inline CHECK marker)

1. **RESOLVED — G-HERMES recipe + baseline:** `integrations/hermes` suite run at lane open with the sanitized env (`TMPDIR=/tmp/t9tmp env -u CT_WISDOM_VERBOSE -u CT_WISDOM_VERBOSE_LOG python3 -m unittest discover -s tests`): **655 tests OK, exit 0**. The sanitized env IS required for Hermes too. Baseline: 655.
2. **RESOLVED — TS typecheck entry:** `typecheck` = `tsc --noEmit` exists in all four packages (core, opencode, deepseek, openclaw) — recipe confirmed as written. Package manager: `packages/ct-wisdom-core` uses **pnpm** (pnpm-lock.yaml); the three integrations use npm/esbuild.
3. **RESOLVED — CC `seed()` save:** confirmed — no module-level save exists today (`:95` is `Base`'s patch line). Task 1 adding `_REAL_HAS_TARGET_FLAGS` is the approved mechanism satisfying Testing item 4's "saved at module import".
4. **RESOLVED — Hermes setUp patch:** confirmed — setUp replaces `has_match_capability` with `lambda p: True` at `test_ct_wisdom_activity.py:1100`; the module-save + re-install approach in Tasks 1-2 is approved.
5. **RESOLVED (controller ruling, ledgered):** hook-level item-2 and item-3 case placement as drafted — CC → `test_activity_delivery_cc.py`, DA → new classes in `test_fail_closed.py`.
6. **RESOLVED:** `forget_targets` deletion deferred to Task 10 — approved; every intermediate commit's production code must run, and the item-1 `hasattr` test stays red Tasks 6-10 by design (red-gate sequencing).
7. **RESOLVED:** vector regeneration command is read by the implementer from `test_vector_file_is_generated` (`:155`), as drafted.
8. **RESOLVED — D7/gate_versions impact:** opencode AND openclaw build via `scripts/vendor_core.mjs` (verified in both package.json build scripts) — TS hosts consume a VENDORED copy of ct-wisdom-core. Task 11 Step 4 MUST run the vendor step for opencode + openclaw after the core change. Vendored copies live under `integrations/<name>/` and therefore COUNT in `gate_versions` — Task 15's D7 bump list covers them.
9. **TASK-TIME:** bump size (patch vs minor) and core package.json versioning decided at Task 15 from CONTRIBUTING step 7 + `ct_ci_policy.py` `EXEMPT_PATTERNS` on the then-current tree.
10. **RESOLVED (controller ruling):** D6.1 coverage counts via committed one-line `print` per randomized test; the "before" baseline is PR B's base (post-PR-A `main`, pre-D6.1) — the intended reading of "today's tree".
11. **TASK-TIME:** D6.4 shard command form resolved by the implementer at Task 20; the PR body quotes the real lines.
12. **ACKNOWLEDGED:** plan-time cite verification — every file:line in Tasks 1-21 read at `65f4065` and matched; Task 0 re-verifies all cites before code.

## CONTROLLER CHECK list

1. **G-HERMES recipe** — the brief gives sanitized-env recipes for CC/DA only. The plan uses the same form for `integrations/hermes` (`python3 -m unittest discover -s tests`). Confirm the Hermes suite runner and whether it needs the sanitized env.
2. **TS typecheck entry** — `npm run typecheck` is taken from the format-model plan, not from the brief; confirm per package (`ct-wisdom-core`, opencode, deepseek, openclaw), and whether `pnpm` should replace `npx`/`npm` here.
3. **CC `seed()` "saved at module import"** — spec Testing item 4 says `seed()` installs "the real `ct_wisdom_live.has_target_flags`, saved at module import before `Base` patches it (`:95`)". `test_activity_delivery_cc.py:95` is `Base`'s patch line; **no module-level save exists today** (imports `:28-34`, no `_REAL*` name in the file). The plan adds `_REAL_HAS_TARGET_FLAGS` in Task 1. Confirm that reading.
4. **Hermes rewrites vs the setUp patch** — spec says the rewrite of `test_exit_on_a_flag_call_forgets_and_reprobes` "patches `probe_match_help` instead … so the real `has_match_capability` runs". But that class's setUp replaces `has_match_capability` with `lambda p: True` (`test_ct_wisdom_activity.py:1100`). The spec does not say how the real one is restored; the plan saves it at module import (`_REAL_HAS_MATCH_CAPABILITY`, Task 1) and re-installs it in each rewritten test. Confirm.
5. **Placement of hook-level item 2 cases and item 3 cases** on CC/DA — the spec names `test_wisdom_cc.py` (cache tests), `ActivityTargetsTests` and new `test_ct_cache_da.py`, but not the file for the through-the-hook cases (returns with no probe answer, pre-probe `sig`, item 3 loop cases). Plan: CC → `test_activity_delivery_cc.py`, DA → `test_fail_closed.py` new classes. Confirm.
6. **Deletion of `forget_targets` deferred to Task 10** — the spec deletes it as part of D1/D2; the plan keeps it through Tasks 6-9 so every intermediate commit's production code runs (the hooks still call it until their own task). The item-1 `hasattr` test stays red from Task 6 to Task 10. Confirm this sequencing.
7. **Vector regeneration command** — spec says the vector file "is generated and checked" (`test_activity_target_vectors.py:154-165`; `test_vector_file_is_generated` verified at `:155`) but does not state the regenerate command. Implementer reads it from that test.
8. **How TS hosts consume `ct-wisdom-core`** — if opencode/openclaw/deepseek import a built or vendored copy, Task 11 Step 4 needs a build/sync step, and a vendored copy under `integrations/<name>/` would also change D7's `gate_versions` reasoning (spec D7 assumes only `packages/ct-wisdom-core/` changes). Not verified at plan time.
9. **Release mechanics** — bump size (patch vs minor) and whether `packages/ct-wisdom-core/package.json` is versioned by convention are not stated in the spec; README row format per CONTRIBUTING step 7. Mirror files read from `integration.yaml` `version_mirror` (verified: CC `.claude-plugin/plugin.json`, DA `plugin.json`, Hermes `plugin.yaml`, TS `package.json`).
10. **D6.1 coverage-count instrumentation** — the spec requires per-guard session counts "before and after D6.1" on the CI seed set but does not say how they are produced. Plan: a committed one-line `print` per randomized test (Task 18 Step 1). Also: the "before" run happens on PR B's base (post-PR-A `main`), which the spec calls "today's tree" — confirm that is the intended baseline.
11. **Search shard command form** — exact `unittest` target (class name, discovery root) for single-test env-var runs in `integrations/docker-agent/tests` is not given by the spec; implementer resolves it and the PR body quotes the real lines.
12. **Plan-time cite verification** — every file:line carried into Tasks 1-21 was read at `65f4065` and matched the spec, except the items listed as "not pre-verified" in Task 0 Step 1 (those are carried only into Task 0, plus `ct_wisdom_da.py:405-409` in Task 9, flagged there). No spec cite was found to disagree with the tree; the only wording gap is item 3 above.

> **Task 21 progress note 2026-12-01 (controller-verified):** Steps 1-4 done.
> **T3c fold:** the final D6.4 search was re-run at `9390700` — 6/6 shards
> rc=0, 370 s, NO_VIOLATION, counts byte-identical to the `606b258`
> pre-hardening run (the scheduler fixes are non-path-changing at search
> scale); log `.superpowers/sdd/106-exactly-once/d64-search.log`.
> Step 2: longest trace gap 0.172s (windows-3.13) -> 10x = 1.72s; SCHED_STALL=120
> passes (no raise, no follow-up commit). Step 3: slowest before macos-3.9
> 32.51s -> budget 130.04s; after 36.36s — every runner under 4x, no seed cut.
> Step 4: D6.4 search NO_VIOLATION — 6/6 shards rc=0, 324s of the 2h cap, full
> range 0-199 + 0-19 (no cut), capable-share 8000 sessions + randomized 800,
> POSIX dev machine, head 606b258, log `.superpowers/sdd/106-exactly-once/
> d64-search.log`. Shard form (CHECK #11 resolved empirically): bare
> `python3 -m unittest test_exactly_once_da...` fails from the docker-agent
> cwd — use `discover -s tests -p test_exactly_once_da.py -k <test>`.
> CI-flake ledger: run 46757584377 (9bcd7fb) failed once, windows-3.9 only,
> strict >3.0 elapsed on coarse timers -> fold `53c1f88` (>2.9 + comment);
> the earlier stamps-read race was de-flaked in `40f2ac5`. Fold 1 maxgap
> instrumentation `ad3ca04` (Step 2's CI input).

> **PR B LADDER COMPLETE 2026-12-02 (controller-verified):** T1.5 ×3 (haiku-high
> / sonnet-xhigh / haiku-max) → T3 Opus → T4 Fable cycle 1 → delta cycle 2 →
> **delta cycle 3: CONVERGED** (fable session resumed; $3.05 — over cap,
> ledgered). Folds: rung-1 `3ab95b8`+`f781ae0` (scheduler exit-yield finally +
> 8 minors), rung-2 `cdffa41` (per-shape guards + watchdog baseline + tolerant
> signature; minor 2 dropped per ruling), rung-3 `2ed84e0` (Host.batch error
> propagation red-first + 6 minors), T3b `9390700` (depth-CM pairing +
> determinism-guard comment scope), T3c `ceadca5` (by-construction stall
> check + claim scoping + cites/counts), T4 `7093b93` (lane-level
> hook-failure logger guard red-first + narrowed-range replay + 5 minors),
> N1/N2 `5a12c7f` (guards keyed to session-seed set + conditional suffix).
> G-DA now **240 OK**; SeededSchedulerTests **8**. DEFINITIVE D6.4 search at
> `7093b93`: NO_VIOLATION, 6/6 shards, 518 s, counts byte-identical to the
> pre-hardening run — with the lane-level hook-failure logger guard active
> (zero search sessions logged a hook failure). Delta cycle 3 explicitly
> leaves CI-at-final-head and the plan-note refresh to the controller; both
> done in the same close-out.
