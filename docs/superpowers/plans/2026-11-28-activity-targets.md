# Activity targets (CTI PR B) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Activity calls on all six hosts send CT's `--path=` / `--command=` / `--pattern=` flags when `ct wisdom match --help` advertises them, with `--path=` calls spawned in the detected project root; everything else stays byte-identical to today.

**Architecture:** One `--help` probe gives two answers (capable, target flags). The decision "a path kind without a safe root goes positional in home" lives only in the two shared entry points: core `wisdomMatch` (TS) and `match_wisdom` (Python). The root travels on the in-memory `Activity`, taken from the same resolve call that made the relative path. A new `cwd_gone` outcome covers a root removed between the check and the spawn.

**Tech Stack:** TypeScript (vitest, pnpm 9.15.9; core is vendored into integrations by build), Python 3.9+ stdlib (unittest), bash e2e.

**Spec:** `docs/superpowers/specs/2026-11-28-activity-targets-design.md` (rev 4). Read it first; section numbers below refer to it. Owner rulings (spec section 7) are settled: do not reopen them.

## Global Constraints

- No absolute path or project root in CT's argv, a prompt, a log, a verbose record or a store. The root is only ever the child's process cwd (spec section 4).
- User-turn live matches stay `… -- <text>` with cwd = home, on every host.
- On a `ct` without the flags, every activity call is byte-identical to today (`… -- <q>`, cwd = home).
- Target strings are unchanged: `activityQuery(activity)` / `query_for(activity)`. A flag target is the last argv element, in the `=` form, with no `--`.
- `--command=` and `--pattern=` run with cwd = home. Only `--path=` runs in the root.
- Safety check for the root cwd: root is an absolute existing directory, `ct` path is absolute, and every `CURATED_BRAIN_DIR` / `CURATED_BRAIN_DB` / `CURATED_BRAIN_CONFIG` present in the child env is absolute (empty counts as present and fails). Failure → positional in home.
- `cwd_gone` = launch failure AND effective spawn cwd was the root AND `!isdir(root)` AND `isfile(ct)`. No breaker charge, no `ct.json` drop, no discovery/probe reset.
- Never format, `repr`, log or serialize a whole `Activity`. Never log the `OSError` text of a match spawn.
- Python shared scripts (`ct_wisdom.py`, `ct_wisdom_live.py`, `ct_wisdom_activity.py`): edit the Hermes copy in `integrations/hermes/scripts/`, then copy byte-for-byte to `integrations/claude-code/scripts/` and `integrations/docker-agent/scripts/`. `ct_wisdom_activity.py` must not import `ct_wisdom_live`, `ct_wisdom_verbose` or the delivery module (parity test).
- Tests that pin today's argv or cwd are updated deliberately, never deleted (spec section 8 "Unchanged pins").
- Rebuild core (`cd packages/ct-wisdom-core && pnpm run build`) before running any TS integration's tests: integrations vendor core's built `lib/`.

## Review Focus

1. **A project root whose path contains spaces or non-ASCII characters** → spawn cwd equals that root exactly, and argv contains no part of it. Pinned in Task 2 and Task 7.
2. **A target that looks like a flag** (`-weird`, `--max 999`) in flag form → stays one argv element `--path=-weird`, never split, never followed by `--`. Pinned in Task 2 and Task 7.
3. **`--help` output with CRLF line endings** (Windows) → flags still detected; `--path-prefix` still rejected. Pinned in Task 2 and Task 7.
4. **Two activity calls racing the first probe on a long-lived host** → one probe, both calls see the same target answer. Pinned in Task 6 (OpenClaw's shared `warming`) and Task 4.
5. **A session folder reached through a symlink** (macOS `/tmp` → `/private/tmp`) → cwd is the real root that `projectRoot` / `project_root` returned, and the relative path is relative to that same root. Pinned in Task 3 and Task 7.

## Latency gate (Task 1b, owner decision point)

Spec 6.5's latency check needs a `ct` built from CT `main` (`equationalapplications/curated-thoughts`) and an API key for the `external:qwen/qwen3-embedding-4b` profile (OpenRouter). Load the key from the owner's secret store into the environment; never print, log, commit or paste its value. If either the build or the key is unavailable, stop and ask the owner (spec 6.5). If target-flag p95 is close to the 3 s budget or above CT's 1.5 s `SKIP_AFTER`, stop and bring the numbers to the owner before Task 2. CTI does not retune the budget itself.

## Corrections to spec citations (found while planning)

- The DeepSeek e2e tap script is at `integrations/deepseek/tests/e2e/e2e.sh:678-690` (lines 609-611 are only its comment). OpenCode has its own tap at `integrations/opencode/tests/e2e/e2e.sh:272-288`.
- `integrations/openclaw/README.md` has no #282 note. Task 12 adds one line rather than rewriting one.
- Claude Code's user turn does not use `find_ct` or `ct.json` (`ct_wisdom_cc.py:490-538`); `find_ct` has one caller, the activity flow (`:1015`).

---

### Task 1: Re-verify the spec's code claims

**Files:** none changed (notes go in the task report).

- [ ] **Step 1:** For every `[V]` and `[R]` CTI citation in spec sections 6 and 8, open the cited lines and confirm the claim. CT citations: read with `git -C <curated-thoughts checkout> show origin/main:<path>` after a fetch if a checkout is available; otherwise mark them "not re-checked (no CT checkout)".
- [ ] **Step 2:** If any claim is wrong in a way that changes a task below, stop and report it to the orchestrator before Task 2. Line-number drift alone is not a stop.

### Task 1b: Build CT and time target-flag calls

**Files:** none in CTI. Results go in a PR comment and in the final report.

- [ ] **Step 1:** Clone or fetch CT, check out `origin/main`, and build the `ct` CLI in release mode (follow CT's README / CONTRIBUTING for the build command). Record the CT commit and `ct --version`. Keep the absolute binary path for Task 11 (`CT_E2E_REAL_CT`).
- [ ] **Step 2:** Make a scratch brain (scratch `HOME` / `CURATED_BRAIN_DIR`, never the live brain) embedded under `external:qwen/qwen3-embedding-4b` (raw scheme). Give it a realistic size, at least a few hundred facts, and one configured checkout (`wisdom.areas_paths`) pointing at a real local repo, for example this CTI checkout.
- [ ] **Step 3:** Time, with 20+ runs each, cold (first call after a fresh shell) and warm:
  - (a) `ct wisdom match --json --max 1 -- <q>` with cwd = home;
  - (b) `--command=<q>` with cwd = home;
  - (c) `--pattern=<q>` with cwd = home;
  - (d) `--path=<rel path>` with cwd = the bound checkout root.

  Report p50 and p95 per form.
- [ ] **Step 4: Gate.** If any target-flag p95 is above 1.5 s (CT's `SKIP_AFTER`; this also covers anything close to the 3 s budget), stop and report the table to the owner. Otherwise post the table as a PR comment and continue.

**Files:**
- Create: `packages/ct-wisdom-core/src/root_cwd.ts`
- Modify: `packages/ct-wisdom-core/src/match.ts` (`SpawnLike` :15-25, `SpawnOutcome` :27-37, `matchArgs` :48-59, `wisdomMatch` :100-119)
- Modify: `packages/ct-wisdom-core/src/spawn.ts` (`spawnOutcomeOf` :18-39, cwd :120, sync catch :131-135, `child.on('error')` :286-291)
- Modify: `packages/ct-wisdom-core/src/brief.ts` (`briefCwd` :98-112 delegates to `rootCwdOk`)
- Modify: `packages/ct-wisdom-core/src/types.ts:42` (`MatchOutcome`)
- Modify: `packages/ct-wisdom-core/src/index.ts` (export `root_cwd`)
- Test: `packages/ct-wisdom-core/tests/spawn.test.ts`, `tests/unit.test.ts:47-70`, new `tests/match_targets.test.ts`, `tests/brief.test.ts` (must stay green unchanged)

**Interfaces:**
- Produces:
  - `SpawnLike.cwd?: string`
  - `SpawnOutcome.launchError?: boolean`: true only when the child never started (sync throw, or `'error'` with no pid); never set on output overflow.
  - `export type TargetKind = 'path' | 'command' | 'pattern'` (match.ts)
  - `export interface MatchOpts { kind?: TargetKind; cwd?: string; env?: NodeJS.ProcessEnv }` (match.ts)
  - `matchArgs(query: string, max: number, exclude: string[], kind?: TargetKind): string[]`
  - `wisdomMatch(ctPath, query, max, exclude, spawnFn, signal?: AbortSignal, opts?: MatchOpts): Promise<{ outcome: MatchOutcome; result?: WisdomMatchResult }>`
  - `export function hasTargetFlags(helpStdout: string): boolean` (match.ts)
  - `export function rootCwdOk(dir: unknown, ctPath: unknown, env: NodeJS.ProcessEnv | undefined): boolean` (root_cwd.ts), plus `isDir(p: string): boolean` and `isFile(p: string): boolean` moved/added there
  - `MatchOutcome = 'ok' | 'timeout_or_exit' | 'spawn' | 'aborted' | 'cwd_gone'`

- [ ] **Step 1: Write failing tests**
  - `spawn.test.ts` (real `/bin/sh` fake-ct pattern already in the file; skip on win32 like its siblings): `cwd honoured`: spec `{cwd: tmpRoot}` → the child prints `$PWD` equal to `realpath(tmpRoot)`. `cwd absent → home`: no `cwd` → the child's `$PWD` is `HOME`. `missing cwd → launchError`: `cwd` a deleted dir → `spawnError: true, launchError: true`. `overflow → no launchError`: the existing overflow case also asserts `launchError` is not true.
  - `match_targets.test.ts`:
    - `matchArgs('src/x.ts', 1, ['a'], 'path')` → `['wisdom','match','--json','--max','1','--exclude=a','--path=src/x.ts']`; same for `'command'` → `--command=pnpm test` and `'pattern'` → `--pattern=TODO`; `matchArgs('--max 999', 1, [], 'pattern')` → last element `'--pattern=--max 999'`, no `'--'` anywhere.
    - `hasTargetFlags`: true for clap text `"      --path <PATH>\n      --command <COMMAND>\n      --pattern <PATTERN>\n"`, also with `\r\n`; true for `--path=…` forms; false when any one is missing; false for `"--path-prefix <P>\n--command-line <C>\n--pattern-file <F>\n"`; false for `''`.
    - `wisdomMatch` with a recording fake `SpawnFn`: `{kind:'path', cwd: safeRoot, env:{}}` → spec `cwd === safeRoot`, last arg `--path=q`. `{kind:'path'}` with no cwd, with relative cwd, with a missing dir, with `env` missing, with `env: {CURATED_BRAIN_DB: ''}`, with `env: {CURATED_BRAIN_DIR: 'rel'}`, or with relative `ctPath` → no `cwd` in spec and args end `['--','q']`. `{kind:'command', cwd: safeRoot, env:{}}` → flag `--command=q`, spec has no `cwd`. A root with a space and `é` in its name → spec `cwd` equals it; no arg contains it.
    - `cwd_gone`: fake returns `{spawnError:true, launchError:true}` for a path call whose root was removed after the check (fake deletes the dir before resolving) with `ctPath` an existing file → `'cwd_gone'`. Same with `ctPath` missing → `'spawn'`. Same with `launchError` absent (overflow) → `'spawn'`. A downgraded call (unsafe env) whose fake reports a launch error → `'spawn'`.
  - `unit.test.ts:47-70`: keep both existing `toEqual` pins unchanged (no `kind` → positional).
- [ ] **Step 2: Run** `cd packages/ct-wisdom-core && pnpm test`. Expected: the new cases FAIL (missing exports / wrong cwd).
- [ ] **Step 3: Implement.**
  - `root_cwd.ts`: `rootCwdOk` is exactly `briefCwd`'s checks (spec 6.2) as a predicate, with `env === undefined` → false. `briefCwd` becomes `return rootCwdOk(sessionCwd, ctPath, env) ? sessionCwd : home;` (its existing tests must pass unchanged).
  - `spawn.ts`: `cwd: typeof spec.cwd === 'string' && spec.cwd !== '' ? spec.cwd : (env.HOME || env.USERPROFILE || '.')`. Set `launchError: true` in the sync catch and in the no-pid `'error'` path. `spawnOutcomeOf` copies the raw launch flag into `launchError` before folding overflow into `spawnError`.
  - `hasTargetFlags`: for each of `path`, `command`, `pattern`, the multiline regex `(?:^|[\s\[,])--<flag>(?=[\s=<\]]|$)`.
  - `wisdomMatch`: `kind === 'path'` uses `cwd` only when `rootCwdOk(opts.cwd, ctPath, opts.env)`; otherwise it drops both kind and cwd (positional, home). Other kinds send the flag with no cwd. After `classify`, `'spawn'` becomes `'cwd_gone'` only when `raw.launchError === true`, the effective cwd was set, `!isDir(cwd)` and `isFile(ctPath)`.
- [ ] **Step 4: Run** `pnpm test && pnpm run typecheck`. Expected: all PASS.
- [ ] **Step 5: Commit** `feat(core): spawn cwd, target-flag argv, root safety check, cwd_gone outcome`

### Task 3: Core activity root, target threading, `cwd_gone` in `runActivityMatch`

**Files:**
- Modify: `packages/ct-wisdom-core/src/activity.ts` (`Activity` :65-77, `resolvePath` :752-779, `pathOf`/`buildActivity` :997-1026, `runActivityMatch` :1250-1293)
- Modify: `packages/ct-wisdom-core/src/types.ts` (`HostAdapter.wisdomMatch` :90-95)
- Test: `packages/ct-wisdom-core/tests/activity.test.ts`, `tests/exactly-once.test.ts` (fake host), `tests/engine.test.ts` (unchanged, must pass)

**Interfaces:**
- Consumes: `TargetKind` (Task 2).
- Produces:
  - `Activity.root?: string`, set only for `read`/`write`/`edit`, from the same `resolvePath` call.
  - `resolvePath(...)` returns `[target, hit, local, root]` where `root: string | null` (internal).
  - `export interface ActivityTarget { kind: TargetKind; root?: string }` (types.ts)
  - `HostAdapter.wisdomMatch(query, max, exclude, signal?: AbortSignal, target?: ActivityTarget)`
  - `export function activityTarget(activity: Activity): ActivityTarget`: read/write/edit → `{kind:'path', root}`, run → `{kind:'command'}`, search → `{kind:'pattern'}`.
  - `runActivityMatch` failure `'cwd_gone'`.

- [ ] **Step 1: Write failing tests** (`activity.test.ts`, temp-dir filesystem):
  - nested project (`/mono/.git/`, `/mono/packages/app/package.json`, cwd `/mono/packages/app/src`, read `/mono/packages/app/src/x.ts`) → `query === 'src/x.ts'` and `root === realpath(<tmp>/mono/packages/app)`;
  - symlinked session folder → `root` is the real path and `query` is relative to it;
  - run and search activities have no `root`;
  - `activityTarget` for each verb;
  - `runActivityMatch` with a fake host: it receives `target` as the 5th argument for each verb; on `'cwd_gone'` → `{failure:'cwd_gone'}`, `resetDiscoveryAndProbeCaches` not called, the breaker's failure count unchanged;
  - `JSON.stringify(reportedVerboseTurn)` never contains `root`.
  - `exactly-once.test.ts`: the fake host's `wisdomMatch` accepts and ignores `target`; the suite passes unchanged otherwise.
- [ ] **Step 2: Run** `pnpm test`. Expected: the new cases FAIL.
- [ ] **Step 3: Implement.** In `runActivityMatch`, pass `activityTarget(activity)` as the 5th argument in both branches (`undefined` signal when there is no control). Add `if (attempt.outcome === 'cwd_gone') return { failure: 'cwd_gone' };` after the `reason` checks and before the `'aborted'` check. Do not touch `engine.ts`: user turns pass no target.
- [ ] **Step 4: Run** `pnpm test && pnpm run typecheck && pnpm run build`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(core): activity root and target threading; cwd_gone skip`

### Task 4: DeepSeek adapter

**Files:**
- Modify: `integrations/deepseek/src/wisdom-live/adapter.ts` (fields :198-200, `wisdomMatch` :315-367, `resetDiscoveryAndProbeCaches` :411-419, `_resetForTests` :213)
- Modify: `integrations/deepseek/tests/e2e/e2e.sh:877-919` (the real-gate argv checks accept flag-form activity argv)
- Test: `integrations/deepseek/tests/test_wisdom_live_adapter.ts` (pin :261-264 stays for user turns), `tests/test_wisdom_activity.ts`

**Interfaces:**
- Consumes: `hasTargetFlags`, `MatchOpts`, `ActivityTarget` (Tasks 2-3).
- Produces: `private targetFlags = false` on `DshWisdomAdapter`; `wisdomMatch(query, max, exclude, signal?, target?)`.

- [ ] **Step 1: Write failing tests** with a fake `spawnFn` whose `--help` stdout is configurable:
  - flags in help: read → last arg `--path=<q>` and `spec.cwd === root`; run → `--command=<q>` with no cwd; search → `--pattern=<q>` with no cwd; user turn → `['--', text]`, no cwd;
  - no flags in help: every activity → `['--', q]`, no cwd;
  - **downgrade:** flags cached, then the fake starts returning exit 1 for flag calls and help without flags → the first flag call returns `timeout_or_exit` (charged once by core), the next call re-probes and goes positional, and three sequential calls never record three breaker failures from this cause;
  - an aborted flag call (`signal` aborted) does not clear `targetFlags`;
  - `cwd_gone` does not clear `targetFlags` or `probedPath`;
  - two concurrent first calls → exactly one `--help` spawn (if the adapter already dedups probes; otherwise assert today's count unchanged and note it);
  - `test_wisdom_live_exactly_once.test.ts`: a randomized share of sessions use a flag-capable stub, and exactly-once still holds.
- [ ] **Step 2: Run** `cd integrations/deepseek && pnpm run build && pnpm run test`. Expected: the new cases FAIL.
- [ ] **Step 3: Implement.** Set `targetFlags = hasTargetFlags(probe.stdout)` where `probedPath` is set. Pass opts `{kind: target.kind, ...(target.root ? {cwd: target.root} : {}), env: this.env}` only when `target && this.targetFlags`. Extend the existing `:362` line to also set `targetFlags = false`. Reset and `_resetForTests` clear it. `e2e.sh`: for `--max 1` (activity) argv, the query is the value after `--path=`/`--command=`/`--pattern=` when present, else after `--`. The "positional only" check applies to user-turn argv only.
- [ ] **Step 4: Run** `pnpm run build && pnpm run test && pnpm exec tsc --noEmit`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(deepseek): activity target flags with downgrade re-probe`

### Task 5: OpenCode adapter

**Files:**
- Modify: `integrations/opencode/src/wisdom-live/adapter.ts` (fields :353-355, `wisdomMatch` :643-666, reset :669-677)
- Modify: `integrations/opencode/src/wisdom-live/activity.ts:141` (`activityHost` forwards `target`)
- Modify: `integrations/opencode/tests/fixtures/ct-stub.mjs` (env knob `CT_STUB_MATCH_TARGETS=1`: `match --help` prints the three flags in clap form; the match query is the flag value when a flag target is present, else the value after `--`; it already logs `cwd`)
- Test: `tests/test_wisdom_live_adapter.ts`, `tests/test_wisdom_activity.ts` (pins :285, :414), `tests/test_wisdom_hooks.ts:299`

**Interfaces:** same as Task 4 (`private targetFlags = false`; `wisdomMatch(..., signal?, target?)`).

- [ ] **Step 1: Write failing tests:** the Task 4 list, through the stub (`CT_STUB_LOG` gives argv and cwd), plus: the `activityHost` wrapper forwards `target` (assert via a read activity reaching the stub as `--path=`); with `CT_STUB_MATCH_TARGETS` unset, the pins at `test_wisdom_activity.ts:285` and `:414` hold unchanged.
- [ ] **Step 2: Run** `cd integrations/opencode && pnpm run build && pnpm run test`. Expected: FAIL.
- [ ] **Step 3: Implement** as Task 4. The downgrade line is new here: `if (opts?.kind && res.outcome === 'timeout_or_exit' && !signal?.aborted) { this.probedPath = null; this.targetFlags = false; }`. Return core's result after it. The env is the adapter's spawn env (`deps.env ?? process.env`).
- [ ] **Step 4: Run** `pnpm run build && pnpm run test && pnpm exec tsc --noEmit`, plus `pnpm run test:host` if bun is available. Expected: PASS.
- [ ] **Step 5: Commit** `feat(opencode): activity target flags with downgrade re-probe`

### Task 6: OpenClaw adapter

**Files:**
- Modify: `integrations/openclaw/src/wisdom/adapter.ts` (`AdapterDeps` :161-166 gains `env?: () => NodeJS.ProcessEnv`; `capable` :216; `probe` :373-386; `wisdomMatch` :392-403; reset :452-459)
- Modify: `integrations/openclaw/src/index.ts:~162` (pass `env: () => state.env` into the adapter's deps)
- Modify: `integrations/openclaw/tests/e2e/stub-ct.cjs` (knob `CT_STUB_TARGETS=1`: help lists the flags; the query parses flag targets; log `cwd: process.cwd()`), `tests/fake_host.ts:52,67` (query from the flag value or after `--`)
- Modify: `integrations/openclaw/tests/e2e/run.sh` / `run_activity.sh` (spec section 8 OpenClaw e2e bullets)
- Test: `tests/test_adapter.ts` (pin :160 stays for user turns), `tests/test_index.ts`, `tests/test_activity.ts`

**Interfaces:** `private targetFlags: boolean | null = null`; `wisdomMatch(..., signal?, target?)`.

- [ ] **Step 1: Write failing tests:** the Task 4 list, plus:
  - two concurrent first calls share the `warming` promise → one `--help` spawn, and both see the same `targetFlags`;
  - with no `env` dep, a read activity on a flag-capable ct goes positional (fails closed in core);
  - `resetDiscoveryAndProbeCaches` clears `targetFlags`;
  - downgrade: `capable = null` and `targetFlags = null` after a flag call's `timeout_or_exit` (not aborted), and the next `ready()` re-probes;
  - `test_exactly_once.test.ts`: a randomized share of sessions use a flag-capable fake, and exactly-once still holds.
- [ ] **Step 2: Run** `cd integrations/openclaw && pnpm run build && pnpm run test`. Expected: FAIL.
- [ ] **Step 3: Implement** as Task 4. `probe` sets `targetFlags = probe.code === 0 && hasTargetFlags(probe.stdout)` alongside `capable`. Opts take `env: this.deps.env?.()`, read per call.
- [ ] **Step 4: Run** `pnpm run build && pnpm run test && pnpm exec tsc --noEmit`. Run the stub e2e if `ZAI_API_KEY` is present; otherwise note that it was skipped. Expected: PASS.
- [ ] **Step 5: Commit** `feat(openclaw): activity target flags; env getter into adapter`

### Task 7: Python shared scripts (Hermes reference, copied ×3)

**Files:**
- Modify: `integrations/hermes/scripts/ct_wisdom.py:476-493` (`root_cwd_ok`, `brief_cwd` delegates to it)
- Modify: `integrations/hermes/scripts/ct_wisdom_live.py:56-86, 118-156`
- Modify: `integrations/hermes/scripts/ct_wisdom_activity.py` (`Activity` :53, `_resolve` :657-700, `activity_for` ~:901-952, new `target_kind` next to `query_for`)
- Copy all three byte-for-byte to `integrations/claude-code/scripts/` and `integrations/docker-agent/scripts/`
- Test: `integrations/hermes/tests/test_ct_wisdom_live.py` (pin :84-98 stays for no-kind calls), `tests/test_ct_wisdom_activity.py`, `tests/test_ct_wisdom.py`; repo-root `tests/tools/test_shared_script_parity.py`

**Interfaces:**
- Produces:
  - `ct_wisdom.root_cwd_ok(dir, ct_path, env) -> bool`
  - `ct_wisdom_live._targets = {}`, guarded by `_capability_lock` and cleared by `reset_capability_cache()`
  - `ct_wisdom_live.has_target_flags(ct_path) -> bool | None` (memo read only, never spawns; `None` = not probed)
  - `ct_wisdom_live._help_has_target_flags(text) -> bool` (the Task 2 regex)
  - `ct_wisdom_live.forget_targets(ct_path) -> None`: pops the path from `_capability` and `_targets`
  - `ct_wisdom_live.match_wisdom(ct_path, text, max_n, exclude, kind=None, cwd=None)` → `(result|None, class|None)`; the new class is `"cwd_gone"`
  - `Activity = namedtuple("Activity", "verb target key line query root", defaults=(None,))`
  - `_resolve(...)` returns `(target, hit, local, root)` (internal); `normalize_path` still returns `[0]`
  - `ct_wisdom_activity.target_kind(activity) -> "path" | "command" | "pattern"`

- [ ] **Step 1: Write failing tests:**
  - `has_match_capability`: a probe whose stdout has the three flags sets `_targets[path] = True` and `_capability[path] = True` from one `subprocess.run`; flags missing, or only `--path-prefix` / `--command-line` / `--pattern-file`, or CRLF clap text → the expected bool; timeout/OSError → neither memoized; `_ct_warm()` style read `_capability.get(p) is True` still works.
  - `match_wisdom`:
    - `kind="path", cwd=<safe tmp root>` → argv ends `"--path=q"` with no `"--"`, and `kwargs["cwd"] == root`;
    - `kind="command"` → `"--command=q"` with cwd home;
    - `kind="path"` with cwd `None`, relative, or missing, or with `os.environ` holding `CURATED_BRAIN_DB=""`, or with relative `ct_path` → today's exact argv and cwd home;
    - text `"-weird"` stays `"--path=-weird"`;
    - a root with a space and `é`;
    - `OSError` with the root removed and ct a file → `(None, "cwd_gone")`; ct missing → `"spawn"`; a downgraded (unsafe) call raising `OSError` → `"spawn"`;
    - with logging captured at DEBUG, no record contains the root.
  - The pin at `test_ct_wisdom_live.py:84-98` passes unchanged.
  - `activity_for`:
    - the nested-project layout (as in Task 3) → `.root` is the real nested root and `.query == "src/x.ts"`;
    - a session cwd through a symlink → the real root;
    - a session folder `repo/sub` with no marker of its own, inside `repo/.git/` → `.query` is relative to `repo` and `.root == realpath(repo)`, never `repo/sub` (spec section 8, Hermes root consistency);
    - run/search → `root is None`;
    - five-positional-arg `Activity(...)` constructions still work;
    - `target_kind` per verb.
  - `brief_cwd` tests pass unchanged.
- [ ] **Step 2: Run** `cd integrations/hermes && python -m unittest discover -s tests`. Expected: the new cases FAIL.
- [ ] **Step 3: Implement.**
  - `match_wisdom` computes the effective `(argv tail, cwd)` once: flag + root only if `kind == "path"` and `ct_wisdom.root_cwd_ok(cwd, ct_path, os.environ)`; flag + home for the other kinds; otherwise `["--", text]` + home. On `OSError`, return `"cwd_gone"` only when the effective cwd was the root, `not os.path.isdir(root)` and `os.path.isfile(ct_path)`.
  - Update every `_resolve` caller in the builder for the 4-tuple (`path_of`'s `None, False, None` default becomes a 4-tuple).
  - Copy the three files to the CC and DA `scripts/`.
- [ ] **Step 4: Run** the Hermes suite, `python -m unittest discover -s tests/tools -v` (repo root: parity, vectors and golden blocks), and `ruff check --select E9,F63,F7,F82,F401 .` in `integrations/hermes`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(py-shared): target-flag probe memo, match_wisdom kind/cwd, Activity.root`

### Task 8: Hermes activity delivery

**Files:**
- Modify: `integrations/hermes/scripts/ct_wisdom_activity_delivery.py:298-336` (`_run_prefetch`)
- Test: `integrations/hermes/tests/test_ct_wisdom_activity.py` (seeds at :1681-1685 keep working), `tests/test_exactly_once.py`

**Interfaces:** Consumes `has_target_flags`, `forget_targets`, `match_wisdom(..., kind, cwd)`, `target_kind`, `Activity.root` (Task 7).

- [ ] **Step 1: Write failing tests:**
  - with `_targets[path] = True` seeded: a read prefetch calls `match_wisdom` with `kind="path", cwd=activity.root`; run → `kind="command", cwd=None`; with targets unset/False → `kind=None`;
  - **downgrade:** `rclass == "exit"` on a flag call → `forget_targets(path)` called, outcome `"failure"` (charged once), and the next prefetch re-probes;
  - `"timeout"` on a flag call does not forget;
  - `"cwd_gone"` → failure `cwd_gone`, outcome `None`, no cache reset, `_mark_unusable` not called;
  - `test_exactly_once.py`: a randomized share of sessions run target-capable (seed `_targets`), and exactly-once holds.
- [ ] **Step 2: Run** `cd integrations/hermes && python -m unittest discover -s tests`. Expected: FAIL.
- [ ] **Step 3: Implement** in `_run_prefetch` after the capability check: `kind = builder.target_kind(p.activity) if ct_wisdom_live.has_target_flags(path) else None`; `cwd = p.activity.root if kind == "path" else None`. After the existing `rclass in ("timeout", "exit")` branch, add `if rclass == "exit" and kind is not None: ct_wisdom_live.forget_targets(path)`.
- [ ] **Step 4: Run** the Hermes suite + ruff. Expected: PASS.
- [ ] **Step 5: Commit** `feat(hermes): activity target flags with exit-class re-probe`

### Task 9: Claude Code activity flow and `ct.json` targets

**Files:**
- Modify: `integrations/claude-code/hooks/ct_wisdom_cc.py`:
  - `read_ct_cache` :737-741 adds `"targets"`;
  - `write_ct_cache` :744-771 gains `targets=None`, and its merge loop keys become `("capable", "brief", "targets")`;
  - new `drop_ct_targets`;
  - `find_ct` :814-840 takes a pre-probe `sig` and writes `targets`;
  - new `activity_targets`;
  - Phase B :1012-1034.
- Test: `integrations/claude-code/tests/test_wisdom_cc.py`, `tests/test_activity_delivery_cc.py`, `tests/test_exactly_once_cc.py`

**Interfaces:**
- Consumes: Task 7.
- Produces:
  - `drop_ct_targets(wdir, view, path) -> None`: rewrites a matching record without `targets`, keeping `at`, `capable` and `brief`;
  - `activity_targets(wdir, view, path, deadline) -> (bool, str | None)`, where a non-None class is a skip (`"capability_missing"`).

- [ ] **Step 1: Write failing tests:**
  - `ct.json`: `targets` persisted and merged with `capable`/`brief`; a `sig` change drops the record; a miss write drops it; a binary replaced during the `find_ct` probe stores neither `capable` nor `targets`; `drop_ct_targets` keeps `capable` and `brief`.
  - `activity_targets`, in order:
    1. the in-process `has_target_flags` memo;
    2. the `ct.json` `targets` field;
    3. otherwise a probe, and only if `deadline - _clock() >= ct_wisdom.PROBE_TIMEOUT + ct_wisdom_live.LIVE_TIMEOUT`.

    Outcomes: a capable probe writes `capable` and `targets` under the pre-probe sig and returns `(answer, None)`; a not-capable probe writes `capable: False` and returns `(False, "capability_missing")`; a timeout/OSError or no deadline returns `(False, None)` with no write and no breaker charge.
  - Phase B:
    - flag-capable → `match_wisdom(..., kind=target_kind(activity), cwd=activity.root if path kind)`;
    - `rclass == "exit"` on a flag call → `drop_ct_targets` + `forget_targets`, breaker charged once, and the next hook re-probes. This also covers a wrapper whose `sig` does not change;
    - `"cwd_gone"` → skip recorded as `cwd_gone`, no charge, no `ct.json` drop.
  - The user-turn path (:490-538) is unchanged: assert it never calls `activity_targets`.
  - `test_exactly_once_cc.py`: a randomized share of sessions run flag-capable, and exactly-once holds.
  - The leak check covers verbose records and debug logs.
- [ ] **Step 2: Run** `cd integrations/claude-code && python -m unittest discover -s tests`. Expected: FAIL.
- [ ] **Step 3: Implement.** In `find_ct`, take `sig = _file_sig(path)` before `has_match_capability` and call `write_ct_cache(wdir, view, path, capable, targets=ct_wisdom_live.has_target_flags(path), sig=sig)`. Phase B calls `activity_targets` after `find_ct` and before the `LIVE_TIMEOUT` deadline check.
- [ ] **Step 4: Run** the suite + ruff. Expected: PASS.
- [ ] **Step 5: Commit** `feat(claude-code): activity target flags, ct.json targets, downgrade drop`

### Task 10: Docker Agent activity flow and `ct.json` targets

**Files:**
- Modify: `integrations/docker-agent/hooks/ct_wisdom_da.py` (the same functions as Task 9: `read_ct_cache`, `write_ct_cache` :366-392, `find_ct` :405-425, Phase B :982-1000)
- Modify: `integrations/docker-agent/tests/_support.py:98` (`match_wisdom(self, path, text, max_n, exclude, kind=None, cwd=None)`, recording `kind`/`cwd` in a separate list so the existing 4-tuple `calls` stay unchanged; `has_target_flags`/`forget_targets` fakes patched in `patched()`)
- Modify: `integrations/docker-agent/tests/host/fake_ct.py` (knob `FAKE_CT_TARGETS=1`: help lists the flags in clap form; the query parses flag targets; log `{"argv", "cwd"}`)
- Test: `tests/test_activity.py`, `tests/test_exactly_once_da.py`, `tests/test_fail_closed.py`

**Interfaces:** `drop_ct_targets`, `activity_targets(wdir, view, path) -> (bool, str | None)`. There is **no deadline** parameter: the probe's own timeout is the bound.

- [ ] **Step 1: Write failing tests:**
  - everything in Task 9 except the deadline case;
  - `test_exactly_once_da.py`: a randomized share of sessions run flag-capable, and exactly-once holds;
  - **user turn and brief never probe for targets:** with `ct.json` `capable: True` and no `targets`, a user-prompt event makes zero `--help` spawns and spends nothing of `PROMPT_BUDGET`; only the activity call probes.
- [ ] **Step 2: Run** `cd integrations/docker-agent && python -m unittest discover -s tests`. Expected: FAIL.
- [ ] **Step 3: Implement** as Task 9. The `find_ct` callers at :500 and :783 are unchanged. Only Phase B (:987-992) calls `activity_targets`.
- [ ] **Step 4: Run** the suite + ruff, and `python tests/host/test_host_contract.py` if `DOCKER_AGENT_BIN` is set (otherwise note that it was skipped). Expected: PASS.
- [ ] **Step 5: Commit** `feat(docker-agent): activity target flags, ct.json targets, downgrade drop`

### Task 11: Claude Code opt-in scoping e2e (new harness)

**Files:**
- Create: `integrations/claude-code/tests/e2e/scoping.sh` and `integrations/claude-code/tests/e2e/README.md` (how to run it)

**Interfaces:**
- Consumes: the CC hook (`hooks/ct_wisdom_cc.py`), driven by synthetic PostToolBatch payloads on stdin.

- [ ] **Step 1: Write the harness.** It is gated on `CT_E2E_REAL_CT=<absolute path to a ct built from CT main>`; unset → print `SKIP` and exit 0. It does the following, all under `mktemp -d` (scratch HOME, scratch brain, `CURATED_EMBED_STUB=constant8`), never the live brain:
  1. **Brain setup:** a scratch brain with one configured checkout (`wisdom.areas_paths`; an area covering only `nested/`), an org hub, a repo fact, and a foreign-hub fact.
  2. **Tap:** a tap `ct` first on PATH, modelled on `integrations/deepseek/tests/e2e/e2e.sh:678-690`, that also records `PWD`.
  3. **Scoped read:** a read in the checkout. The tap's cwd is the checkout root, and every raw `entries` item carries `band` ∈ {`area`,`repo`,`org`}.
  4. **Unscoped control:** a separate session in an outside folder with its own marker, reading the same file name. Its `entries` items have no `band`.
  5. **Nested session:** a session folder under `nested/` with its own marker gives `band == "area"`.
  6. **Shell command:** `--command=` with the tap's cwd = `$HOME`.
  7. **Leak check:** grep the verbose and debug logs for the checkout path and expect no match.

  The hook is started from a cwd that is not the checkout.
- [ ] **Step 2: Run** it unset → `SKIP`, exit 0. Run `shellcheck` on it (a policy gate). Then run it with `CT_E2E_REAL_CT` set to the Task 1b build. It must pass. Paste the summary, with the CT commit, into a PR comment.
- [ ] **Step 3: Commit** `test(claude-code): opt-in real-ct scoping e2e`

### Task 12: Docs, versions, changelogs

**Files:**
- `README.md:283-332` (the root "Known limits" bullets, spec 6.6): replace the activity-mode bullet with the four 6.6 points, and extend the "Long-lived hosts … `ct wisdom brief`" bullet to the target-flag answer.
- Host READMEs: `integrations/opencode/README.md:77-80`, `integrations/claude-code/README.md:138-143`, `integrations/deepseek/README.md:136-138` (rewrite the #282 note); `integrations/openclaw/README.md` (add one line: scoping only when its workspace has a project marker).
- Minor bumps, each with a `## <version> — <date>` CHANGELOG entry (that heading format is load-bearing) and the version mirrors:
  - deepseek 0.6.12 → 0.7.0
  - opencode 0.4.12 → 0.5.0
  - openclaw 0.3.8 → 0.4.0
  - hermes 0.7.3 → 0.8.0
  - claude-code 0.4.5 → 0.5.0
  - docker-agent 0.1.4 → 0.2.0
- Regenerate the root README version table with `tools/ct_ci.py readme` (see its `--help` for the write mode).

- [ ] **Step 1:** Make the edits and bumps.
- [ ] **Step 2: Run** from the repo root: `python tools/ct_ci.py validate`, `python tools/ct_ci.py generate --check`, `python tools/ct_ci.py readme --check`, `python -m unittest discover -s tests/tools -v`. Expected: all PASS.
- [ ] **Step 3: Commit** `docs: activity target flags; bump six integrations`

### Final: whole-branch verification

- [ ] Run every suite: core (`pnpm test`, `typecheck`, `build`); for each TS integration, `pnpm run build && pnpm run test && pnpm exec tsc --noEmit`; each Python integration's `python -m unittest discover -s tests`; the repo-root `tests/tools`; ruff; and the policy commands from Task 12. Paste the pass counts into the final report.
- [ ] `git grep -n` for any new code path that formats an `Activity` whole, or that logs `exc_info` around a match call. Expected: none.
- [ ] Push to `feat/activity-targets` (the existing draft PR). Report the final SHA to the orchestrator. Do not mark the PR ready, merge it, or force-push.
