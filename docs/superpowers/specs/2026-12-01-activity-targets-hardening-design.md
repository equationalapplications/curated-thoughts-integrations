# Activity targets: hardening batch (flag-failure backoff, probe-forget naming, readability, harness nits, the exactly-once flake) — design

**Date:** 2026-12-01
**Status:** Draft
**Branch:** spec/108-activity-targets-hardening
**Priority:** normal
**Issue:** #108 (carries #106)

Evidence marks: `[V]` = read on disk in this worktree at `a9a821e` (branch
base, `origin/main`, PR #113 merged). Earlier drafts were checked at
`f2ac3d2`. Between the two, only two files changed (`git diff --stat
f2ac3d2 a9a821e` [V]): `tests/tools/test_activity_target_vectors.py` and
`integrations/opencode/tests/test_wisdom_activity_vectors.ts`. Every
citation into those two was re-read at `a9a821e`, and so was every
file:line this draft adds. The plan's Step 0 re-verifies each one before
code is written.

**Two plan steps, named here once.** **Step 0** runs **before any code is
written** and needs only the tree: it re-verifies the citations, runs the
reference greps (D2, D5 item 2) and lists the spawning `it` cases (D6.5).
**Step M** (measurement) runs **after the implementation is in place**,
because each of its numbers needs the new code: the D6.1 coverage counts
(the "before" run on today's tree, the "after" run with D6.1), the
`SCHED_STALL` gap (D6.2), the CI wall-time budget (D6.3), the D6.4 search
and the `tsc` / `tar` timings (D6.5). The code first lands with starting
values (`SCHED_STALL = 120` s, `TSC_TIMEOUT = 60_000`, `CI_SCHED_SEEDS =
(0, 1)`). Step M gets numbers off the three CI runners **before the PR is
ready for review**: the branch is pushed as a **draft PR**, so the `ci.yml`
matrix runs it on all three runners (the `pull_request` trigger has no
`types` filter, so drafts run too: `.github/workflows/ci.yml:11-15` [V]);
each measured test prints its timing as one log line (`print` /
`console.log`, no flag needed), and Step M reads those lines from the job
logs. A value Step M changes lands as a follow-up commit
on the same branch, and its CI run is the one the PR body quotes. A
provisional value that times out on a runner is itself a measurement: Step
M raises it (within the caps of D6.2 and D6.5) and re-runs.

## Problem

PR #103 shipped activity target flags. PR #110 (#104) added the sent-form
report. Reviews of both left small follow-ups. Issue #108 collects seven of
them. Issue #106 is one flaky exactly-once run. None blocks a merge. Each is
checked against the tree below.

### P1. A flag call that keeps failing loops until the breaker opens

After a flag-form call exits non-zero, each Python host forgets the target
answer, so the next call re-probes:

- Claude Code: `drop_ct_targets` + `forget_targets` + one breaker charge
  (`integrations/claude-code/hooks/ct_wisdom_cc.py:1106-1112` [V]).
- Docker Agent: the same three steps
  (`integrations/docker-agent/hooks/ct_wisdom_da.py:1090-1097` [V]).
- Hermes: `forget_targets` only; the outcome is already `"failure"`, so the
  breaker is charged once
  (`integrations/hermes/scripts/ct_wisdom_activity_delivery.py:333-339` [V]).

This rule exists for an in-place **downgrade**: `ct` replaced at the same
path by a build without the flags (spec 2026-11-28 section 6.1). There, the
re-probe finds no flags, and the loop ends after one charge.

The rule loops when `--help` still advertises the flags but flag calls keep
exiting non-zero. One example is a wrapper at the `ct` path whose `--help`
reaches a new build while its match calls fail (a half-done in-place
upgrade). `_file_sig` is `[st_size, int(st_mtime)]` of the `ct` path
(`ct_wisdom_cc.py:704-709` [V]), so a wrapper keeps its `sig` and its
`ct.json` record. Each activity hook then does this:

1. `activity_targets` finds no `targets` in `ct.json` and probes
   (`ct_wisdom_cc.py:890-905` [V]).
2. The probe answers "flags": `targets: true` is written.
3. The flag call exits non-zero: the drop, the forget, one charge.

The breaker opens after `BREAKER_FAILS = 3` consecutive failures and stays
open for `BREAKER_PAUSE = 300` s (`integrations/hermes/scripts/ct_wisdom_live.py:46-47` [V]).
The breaker is shared, so an open breaker also pauses user-turn delivery,
which works on this `ct`. After the pause the cycle repeats. Each cycle costs
three probes, three failed calls and five minutes of silence on every
channel. That is anti-goal 3 of spec 2026-11-28 ("breaker charges caused by
CTI"), bounded per window but never ending.

The TypeScript hosts reset their probe state on a flag-form
`timeout_or_exit` too (spec 2026-11-30, Rule 3), so the same loop can occur
there, per call, inside a long-lived process.

### P2. `forget_targets` does more than its name says

`forget_targets(ct_path)` pops the path from `_capability` **and** `_targets`
(`ct_wisdom_live.py:93-98` [V], byte-identical in
`integrations/claude-code/scripts/` and `integrations/docker-agent/scripts/`).
Popping `_capability` is required: `has_match_capability` returns early on a
`_capability` hit (`ct_wisdom_live.py:106-108` [V]), so without it nothing
would re-probe. Hermes spec 6.1 says so. The name says only "targets", so a
reader of a call site (`ct_wisdom_activity_delivery.py:339`,
`ct_wisdom_cc.py:1111`, `ct_wisdom_da.py:1096` [V]) cannot see that the
capability memo goes too. On Claude Code and Docker Agent this is harmless,
because `ct.json` keeps `capable`. The file is under the shared-script
parity gate (`tests/tools/test_shared_script_parity.py`, `IDENTICAL` list
includes `ct_wisdom_live.py` [V]), so any change lands in three copies.

### P3. `match.ts` flag-form condition — already resolved

The issue quotes `kind !== 'path' || cwd !== undefined ? kind : undefined`.
That expression is gone. PR #110 replaced it with a named boolean:

```ts
const sentFlagForm = kind !== undefined && (kind !== 'path' || cwd !== undefined);
...
args: matchArgs(query, max, exclude, sentFlagForm ? kind : undefined),
```

(`packages/ct-wisdom-core/src/match.ts:170`, `:173` [V]). A comment above it
explains the fallback (`:167-169` [V]). `match_targets.test.ts` pins the
truth table (spec 2026-11-30, Test plan item 1). The `useFlagForm` name the
issue suggests would duplicate `sentFlagForm`.

### P4. `--path=` carries the processed query, not the raw target

The value sent is `activityQuery(activity)` =
`cpSlice(stripForged(activity.query).trim(), 0, ACTIVITY_QUERY_CHARS)`
(`packages/ct-wisdom-core/src/activity.ts:1037-1039` [V]); Python
`query_for` is the same (`integrations/hermes/scripts/ct_wisdom_activity.py:967-969` [V]).
For a path activity, `query` is the root-relative target
(`activity.ts:1032` [V]). Each of the three transforms is an identity on
that target today, with one edge:

- **Cap:** a target over `ACTIVITY_TARGET_CHARS = 200` is never sent
  (`activity.ts:781` [V]), and the query cap is 300
  (`packages/ct-wisdom-core/src/constants.ts:57-60` [V]). The cap never cuts a path.
- **`stripForged`:** it removes `ct-fact:` tokens
  (`packages/ct-wisdom-core/src/ledger.ts:31-37` [V]). A path with a `:`
  is rejected before it becomes a target, except a Windows drive prefix,
  which a relative target never carries (`activity.ts:764` [V]). So no path
  target can contain `ct-fact:`.
- **`trim()`:** the edge, but a narrower one than it first looks.
  - Whitespace at the edge of the **argument** never reaches the target.
    `pathOf` passes the raw `args.path` through `cleanTarget` before
    `resolvePath` (`activity.ts:1017-1021`, the call at `:1018` [V]), and
    `cleanTarget` trims it (`:128-134`, the `trim()` at `:130` [V]). The
    Python builder does the same: `path_of` calls `_clean_target`
    (`integrations/hermes/scripts/ct_wisdom_activity.py:936-940` [V]),
    which strips the value (`:104-113`, the `strip()` at `:107` [V]). So a
    `read_file` of `notes.md ` reaches the builder as `notes.md`.
  - Whitespace **inside** the argument survives that step. When it sits at
    the start of the first component under the root, it ends up at the
    edge of the target. Example: `read_file` of `/proj/ lead/x.md` with
    root `/proj` gives the target ` lead/x.md` (`rel.join('/')`,
    `activity.ts:780` [V]). `activityQuery`'s `trim()` (`:1038` [V]) then
    sends `lead/x.md`, so `--path=` names a different path: a file the
    agent never touched. CT can return facts about that file. That breaks
    INTENT rule 9: "A query names only the target of an action the agent
    really took" (`INTENT.md:220-221` [V]).
  - The trim is not load-bearing for path queries. `stripForged` and the
    cap are identities on a path target (above). Every caller tests the
    processed value only for emptiness before it sends: TS adapters
    `activityQuery(activity) === ''`
    (`integrations/opencode/src/wisdom-live/activity.ts:236`,
    `integrations/openclaw/src/wisdom/activity.ts:203`,
    `integrations/deepseek/src/wisdom-live/activity.ts:318` [V]); Python
    `not query_for(activity)` (`ct_wisdom_activity_delivery.py:516`,
    `ct_wisdom_da.py:1031` [V]) or the positive form `activity is not None
    and cc_activity.query_for(activity)` (`ct_wisdom_cc.py:1022` [V]).
    The only work the trim does for a path is to turn a whitespace-only target (a folder
    named ` ` under the root) into `''`, so nothing is sent.

None of the 290 shared vectors has an `expected_query` with edge whitespace
(`tests/fixtures/activity_targets.json`, grep [V]).

### P5. Harness and test nits

All in `integrations/claude-code/tests/e2e/scoping.sh` (`set -uo pipefail`
at `:38` [V]) unless named otherwise.

- **Leak-grep stderr.** Scenario 7 runs `grep -R -F "$CHECKOUT" … 2>/dev/null
  >"$OUT/leak-hits.txt"` (`:405-406` [V]). On `rc >= 2` it prints
  `leak-hits.txt` (`:408-410` [V]). That file holds stdout, which is empty
  on a grep error. The reason went to `/dev/null`.
- **`delivered_marker` SIGPIPE.** `jq -r … "$1" | grep -qF 'ct-fact:a-area-fact'`
  (`:101-103` [V]). `grep -q` exits at the first match. If `jq` is still
  writing, it gets SIGPIPE and exits 141. Under `pipefail` the pipeline then
  fails, and `check` reports FAIL on a pass.
- **Kept evidence path.** `KEEP_WORK=1` keeps `$WORK` on every non-pass exit
  (`:67-69` [V]). Only `die` (`:95`) and the final failure branch
  (`:426-429`) print the path. An exit by `set -u` (an unbound variable) or
  a signal keeps the folder silently.
- **`fixture_count`.** `sqlite3 "$1" "select count(*) from $2"` interpolates
  the table name into SQL (`:96-100` [V]). Both callers pass literals
  (`:223`, `:225` [V]), but nothing says the argument must stay a literal.
- **`TestMatchKindCwd` tmpdir hygiene**
  (`integrations/hermes/tests/test_ct_wisdom_live.py:264-470` [V]). The class
  has a managed `_mkdtemp` helper (`:289-293`). Three tests repeat the same
  hand-built "managed parent, unmanaged children, fake `ct` file" block
  (`:380-385`, `:399-400`, `:445-450` [V]). `self.root` is `realpath`-ed
  (`:285`) but `self.fancy` is not (`:286`), so on macOS (`/var` →
  `/private/var`) the two differ in form.

### P6. The exactly-once flake on the Windows runner (#106)

`test_no_fact_twice_with_a_target_capable_share` failed once, seed 3, on
`windows-latest` / Python 3.13 at `271014f`: f06 and f13 visible twice in
session `s3`. A re-run passed. The diff since the last green run was
comments only.

The test cannot reproduce a seed. Two causes, both in
`integrations/docker-agent/tests/test_exactly_once_da.py` [V]:

1. **The shared `rng` is drawn from worker threads.** `Host.batch` runs each
   tool call's `da.handle` on its own `threading.Thread` (`:89-100`). The
   FakeCT `match` callable draws `rng.sample(UNIVERSE, rng.randint(0, 3))`
   (`:174-175`) on whichever thread calls it. OS scheduling decides the
   order of those draws. So the facts each call gets, and **every later
   draw in the session** (turn events, branches, batch sizes), depend on
   thread timing. "seed=3" names a family of runs, not one run.
2. **Lock order decides the outcome.** Only the first thread through Phase A
   takes the step's activity slot (`ct_wisdom_da.py:1050-1060` [V]). Phase C
   renders against the ledger "as it is NOW" (`:1107-1113` [V]). Recall
   dedup is one locked section (`:956-966` [V]). Which thread wins each
   section is scheduling, not seed.

So the failure cannot be replayed, and the test cannot tell a timing flake
from a real exactly-once window. Every ledger write named above happens
under the session lock, which argues for a flake. But a real window is not
ruled out, and the test as written cannot settle it.

Hermes runs threads in its exactly-once test too
(`integrations/hermes/tests/test_exactly_once.py`, `threading.Thread` [V]),
but its threaded fakes draw no shared `rng` (D6, "Hermes").

**The opencode `test_archive` timeout.** `integrations/opencode/vitest.config.ts`
sets no `testTimeout` (grep [V]), so each `it` has vitest's 5 s default.
`beforeAll` has 120 s (`integrations/opencode/tests/test_archive.ts:134` [V]). Several `it` cases
spawn child processes with their own 60 s limit (`:249`, `:266`, `:284` [V])
but run under the 5 s test limit. Two more have no child limit at all:
`:187-196` [V] runs a full `tsc --noEmit` type-check through `spawnSync`
with no `timeout` (`:191` [V]), and `:198-210` [V] spawns `tar` through
`run()`, which sets no child timeout either (`:48-55` [V]). The `tsc`
check is the slowest child in the file, so it is the most likely cause of
the flake. Under full-suite parallel load, a child
that takes longer than 5 s fails the test. In isolation it passes.

## Alignment with INTENT.md

- **Rule 4 (failing quietly beats failing the session).** Item 1 is a rule 4
  fix. Rule 4 says a CT that keeps failing "may cost the session a short
  wait only a few times; after that it goes quiet until something changes."
  Today a flag path that keeps failing opens the shared breaker every five
  minutes and silences user-turn delivery too. After item 1, it costs one
  failed call per hour, and the breaker never opens from this cause alone.
  This bound has three conditions. First, the `ct.json` marker write must
  land, and its record must last until the TTL ends. Each lost write (a
  concurrent hook's write in between, or a failed file write), and each
  mark cut short when its record ages out, costs one more probe, flag call
  and charge, and the breaker opens from this cause only if two marks in a
  row are lost (D1, "When the marker write is lost"). Second, it counts
  calls made after the mark.
  Calls already in flight when the first flag call fails (concurrent hooks
  or subagents on the same `wdir`, or Hermes prefetch threads) have each
  read "flags" already, so each may fail once and be charged once. Three
  in flight at once can open the breaker one time. The parent spec admits
  the same limit for the downgrade rule
  (`2026-11-28-activity-targets-design.md:249` [V]). After those calls end,
  the bound holds (D1, "When the marker write is lost"). Third, the
  positional form must succeed. If positional calls fail too,
  CT itself is failing, and the breaker behaves as it does today for that
  failure: it opens after three charges in a row (D1, "Call sites"). A
  changed binary (`sig`) re-probes at once: "until something changes".
  An in-place downgrade, under the same `sig`, to a build with no `wisdom
  match` goes quiet after two charges on all three hosts, against one
  today: while a mark lives, a positional `exit` re-probes capability
  (D1, "Downgrade to a build with no `wisdom match`"). What that re-probe
  costs on a CT that keeps failing is the departure in the next bullet.
- **Departure from INTENT.md rule 4.** Rule 4 allows "a short wait only a
  few times" (`INTENT.md:154-155` [V]). Item 1 adds waits in two cases.
  The first goes beyond "a few times"; the second stays within it but
  costs more than today. Both need the owner's ruling (Q4) before a plan
  is written:
  - **A CT that fails positional calls while a mark lives, but still
    answers `--help` as capable.** Each charged positional `exit` inside
    the mark's TTL also spawns one `ct wisdom match --help` (up to
    `PROBE_TIMEOUT = 3` s, `ct_wisdom.py:61` [V]). The re-probe has no
    "once per mark" bookkeeping (D1), so this repeats until the TTL ends.
    Failures in a row are capped by the breaker: 3 per 300 s pause window,
    up to about 36 probes in the hour. Failures that alternate with
    successes never open the breaker, so they are capped only by the call
    rate: one probe per failed call, never more. On Claude Code and Docker
    Agent the hook waits for that probe. On Hermes it runs after the query
    is settled, so no turn waits for it (D1, "Call sites").
  - **The same-`sig` downgrade to a build with no `wisdom match`** costs
    two charges and two `--help` spawns, against one charge today (D1,
    "Downgrade to a build with no `wisdom match`").

  Today neither case costs a probe per failed call. Without the re-probe,
  the second case would cost far more on Claude Code and Docker Agent: up
  to about 36 charged calls in the hour (Q4).
- **Rule 1 (a fact appears at most once).** Item 6 makes the randomized
  exactly-once test reproducible per seed, as CONTRIBUTING step 4 requires
  ("exactly-once delivery across randomized sessions"). It also adds a way to
  search for a real window instead of re-running until green.
- **Rule 9 (send CT only what the agent actually did).** Rule 9 says "A query
  names only the target of an action the agent really took"
  (`INTENT.md:220-221` [V]). Item 4 stops trimming the `--path=` value, so
  it is exactly the target the builder computed, and pins that with an
  equality check on every path vector, with no exceptions. The check pins
  the sent value against the computed target; it does not cover the
  builder's own trim of the tool argument (`activity.ts:130`, P4), which
  stays, as Q3 explains. On the 290
  existing vectors the sent value does not change. It changes only for a
  target with whitespace at its edge, which today is sent as a path the
  agent never touched.
- **Rule 8 (relevance is CT's job).** No item adds scoring or filtering. Item
  1 picks the call **form** (flag or positional), not which facts to keep.
- **Rule 7 (only CT's commands).** `ct.json` is CTI's own cache file, not the
  brain. The only CT command involved stays `ct wisdom match --help`.
- **Departure (from a spec, not from INTENT.md).** Item 1 covers the three
  Python hosts only. Spec 2026-11-28 section 6.1 made the downgrade rule
  "one rule on six hosts". The TypeScript hosts keep today's rule in this
  lane. Why, and the follow-up, are under Open questions (Q1). This needs
  the owner's approval before implementation starts.
- **Departure (from a spec, not from INTENT.md).** Item 4 changes the sent
  `--path=` value for a target with edge whitespace. Spec 2026-11-28 froze
  the target strings as "exactly today's (`activityQuery` / `query_for`)"
  (section 2, goal 1, and section 3 [V]). The change serves rule 9 and
  alters no existing vector. It is listed here so the owner approves it
  with Q1 (Q3).

## Approach

| # | Item | Decision | Rejected |
|---|---|---|---|
| 1 | Flag-call loop | A time-limited **"flags failed" marker**: after a flag-form `exit`, record a timestamp (`targets_failed_at`) that reads as "no flags". Honour it for `TARGETS_FAIL_TTL = 3600` s, then re-probe. While a mark lives (the memo on Hermes, `ct.json` on Claude Code and Docker Agent), each positional `exit` re-probes capability and stores `capable: False` on a not-capable answer, so a build with no `wisdom match` still goes quiet. No new `ct.json` field and no "once per mark" bookkeeping: the breaker bounds the re-probes. Python hosts. | (a) Drop and re-probe (today): the loop. (b) Stay positional for the record's whole life (up to 24 h): a single transient exit costs a day of unscoped matching. (c) Rate-limit the probe only: the probe is cheap; the failed call and its breaker charge are the cost. (d) Stop charging the breaker for a flag-form exit: a real CT failure must still count (rule 4's pause). |
| 2 | `forget_targets` name | **Remove it from the public interface.** Item 1 leaves no production caller. Its body becomes the private `_forget_probe_locked`, whose name and docstring say it drops the whole probe answer. | Rename to `forget_probe` and keep it public: a public function with no caller. Split into `forget_targets` (targets only) + `forget_capability`: a targets-only forget is a trap, because `has_match_capability` never re-probes while `_capability` holds, so the host would stay positional for the process's life. |
| 3 | `match.ts` readability | **No code change.** PR #110's `sentFlagForm` is the named boolean the issue asks for. Close the bullet as done. | A second local `useFlagForm`: two names for one value. Renaming `sentFlagForm`: it is returned to three adapters; churn for no gain. |
| 4 | `--path=` value | **Stop trimming path queries** (reviewer option b). For read/write/edit, `activityQuery` / `query_for` send the target the builder computed, unchanged; a whitespace-only target still yields `''`, so nothing is sent. Pin it: for **every** path vector, the sent value equals the raw target, no exceptions. One new vector covers the edge. | (a) Reject a relative target with edge whitespace in the builder, so nothing is sent: rule-9-safe, but it drops an action the agent really took, and it changes the target contract (`a.query`, `a.line`, the dedup key) in the builder, which the vectors and three hosts share. (b) is narrower: one function per language, the target unchanged. Keep the trim and pin it as a known limit (the earlier draft): it sends a path the agent never touched (rule 9). A runtime assertion: a hook must never throw (CONTRIBUTING rule 5). |
| 5 | Harness nits | Minimal, local fixes, specified line by line below. | Rewriting `scoping.sh`. |
| 6 | #106 flake | **Make each seed replay exactly**: draw fact answers without the shared `rng`, and run each batch's threads under a seeded cooperative scheduler. Keep one free-running stress test. Use the scheduler to search for a real window. | Shrink the concurrency window (fewer threads): hides the race, still not reproducible. Retry-on-fail: masks a possible rule 1 bug. Run batches sequentially: loses the concurrency the test exists to check. |
| 6b | `test_archive` 5 s | Give each `it` that spawns a child an explicit timeout: the child's own limit plus a 10 s margin (`IT_MARGIN`). A child with no limit (`tsc`, `tar`) gets one, measured in Step M and set to at least 3 times the slowest observed time, never below 60 s; its `it` gets that plus the margin (D6.5). | Raising `testTimeout` for the whole suite: hides slow tests elsewhere. |

## Design

### D1. "Flags failed" marker (item 1)

**Constant.** `TARGETS_FAIL_TTL = 3600` (seconds), in the shared
`ct_wisdom_live.py`, beside `BREAKER_PAUSE`. One value for all three Python
hosts.

Why one hour: the breaker pause is 300 s, and `ct.json` lives up to 24 h
(`CT_CACHE_MAX_AGE = 86400`, `ct_wisdom_cc.py:80` [V]). One hour caps a
persistent failure at one failed call and one breaker charge per hour. It
also caps a transient failure at one hour of positional (unscoped, but
still delivered) activity matching. A `sig` change clears it at once.

**In-process memo** (`ct_wisdom_live.py`, Hermes copy first, then byte-for-byte
to the Claude Code and Docker Agent copies):

```python
TARGETS_FAIL_TTL = 3600  # seconds a failed flag form stays off (spec 2026-12-01 D1)

_targets_failed = {}  # ct_path -> monotonic time of the last flag-form exit


def reset_capability_cache():
    with _capability_lock:
        _capability.clear()
        _targets.clear()
        _targets_failed.clear()


def _forget_probe_locked(ct_path):
    """Drop everything the `--help` probe said about `ct_path`: the
    capability answer as well as the target-flag answer, so the next
    has_match_capability() call re-probes. Caller holds _capability_lock."""
    _capability.pop(ct_path, None)
    _targets.pop(ct_path, None)
    _targets_failed.pop(ct_path, None)


def probe_match_help(ct_path):
    """Spawn `ct wisdom match --help` once: (capable, flags), or None on a
    timeout or spawn failure. Reads and writes no memo. Public because the
    Claude Code and Docker Agent hooks' ct.json recheck calls it too
    (spec 2026-12-01 D1)."""
    try:
        proc = subprocess.run(
            [ct_path, "wisdom", "match", "--help"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=ct_wisdom.PROBE_TIMEOUT,
            cwd=os.path.expanduser("~"),
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    flags = _help_has_target_flags(proc.stdout.decode("utf-8", errors="replace"))
    # Gate on returncode too: a non-zero --help that still prints the
    # flags must not set _targets=True while _capability is False.
    return proc.returncode == 0, flags and proc.returncode == 0


def has_match_capability(ct_path):
    # Docstring unchanged. Same behaviour as today; the spawn moved to
    # probe_match_help so both rechecks can share it.
    with _capability_lock:
        if ct_path in _capability:
            return _capability[ct_path]
    answer = probe_match_help(ct_path)
    if answer is None:
        return None
    with _capability_lock:
        if ct_path not in _capability:
            _capability[ct_path], _targets[ct_path] = answer
        return _capability[ct_path]


def recheck_capability(ct_path, clock=time.monotonic):
    """A positional call to `ct_path` exited non-zero while a failed mark is
    live: re-probe `wisdom match --help` (spec 2026-12-01 D1, "Downgrade to
    a build with no `wisdom match`"). A not-capable answer replaces the
    whole probe answer with `_capability[ct_path] = False` and drops the
    mark, so later calls skip as capability_missing with no charge. A
    capable answer, a timeout or a spawn failure changes nothing, so the
    next positional exit under the mark probes again; each such exit is
    also a breaker charge, which bounds the probes. Returns True when it
    spawned a probe. Never raises."""
    if not targets_failed(ct_path, clock):
        return False
    answer = probe_match_help(ct_path)
    if answer is not None and not answer[0]:
        with _capability_lock:
            if ct_path in _targets_failed:  # a mark still lives
                _forget_probe_locked(ct_path)
                _capability[ct_path] = False
                _targets[ct_path] = False
    return True


def mark_targets_failed(ct_path, clock=time.monotonic):
    """A flag-form call to `ct_path` exited non-zero: use the positional form
    for TARGETS_FAIL_TTL seconds. Keeps the capability answer (positional
    matching still works); after the TTL, has_target_flags() forgets the
    whole probe answer so the next capability check re-probes. Holds
    `_capability[ct_path]` while the mark lives, so a probe that started
    before the mark cannot overwrite it."""
    with _capability_lock:
        _capability.setdefault(ct_path, True)
        _targets[ct_path] = False
        _targets_failed[ct_path] = clock()


def has_target_flags(ct_path, clock=time.monotonic):
    """The target-flag answer for `ct_path`: True/False, or None when it has
    not been probed. Never spawns. Not a pure read: when a failed mark is
    older than TARGETS_FAIL_TTL, it first drops the whole probe answer for
    `ct_path` (`_capability` too, via _forget_probe_locked), so the next
    has_match_capability() call re-probes, and returns None."""
    with _capability_lock:
        failed = _targets_failed.get(ct_path)
        if failed is not None and clock() - failed >= TARGETS_FAIL_TTL:
            _forget_probe_locked(ct_path)
            return None
        return _targets.get(ct_path)


def targets_failed(ct_path, clock=time.monotonic):
    """True while a failed mark for `ct_path` is younger than
    TARGETS_FAIL_TTL. Memo read only, never spawns, never forgets."""
    with _capability_lock:
        failed = _targets_failed.get(ct_path)
        return failed is not None and clock() - failed < TARGETS_FAIL_TTL
```

`forget_targets` is deleted. A probe that runs after `_forget_probe_locked`
fills `_capability` and `_targets` afresh, with no failed mark.

`has_match_capability` keeps today's behaviour, return values and lock
holds. Its spawn (today `ct_wisdom_live.py:109-118` [V]) and the
returncode-gated answer (`:119`, `:122-125` [V]) move into `probe_match_help`, which
`recheck_capability` and the hooks' `recheck_ct_capability` share (D1,
"Downgrade to a build with no `wisdom match`"). The memo write stays in `has_match_capability`, under the same
`if ct_path not in _capability:` check.

**`mark_targets_failed` holds `_capability`.** The mark sets
`_capability[ct_path] = True` when the path is absent, and leaves a present value alone. This keeps one invariant: **a
failed mark exists only while `_targets[ct_path]` is the `False` that
`mark_targets_failed` wrote.** The probe writes `_targets` only inside its
`if ct_path not in _capability:` block (`ct_wisdom_live.py:120-126` [V]).
While a mark lives, `_capability` holds the path, so no probe can write
`_targets` over it. The only code that removes the path from `_capability`
is `_forget_probe_locked` and `reset_capability_cache`, and both remove
the mark with it. Two ways the memo could otherwise disagree with itself:

- **Claude Code and Docker Agent.** `activity_targets` can take its answer
  from `ct.json` without probing (`ct_wisdom_cc.py:893-895`,
  `ct_wisdom_da.py:493-495` [V]). So `_capability` can be empty when a hook
  calls `mark_targets_failed`. A probe later in that process would then
  find `path not in _capability`, write `_targets[path] = True`, and leave
  the failed mark behind (`ct_wisdom_live.py:120-126` [V]).
  `targets_failed` would say "failed" while `has_target_flags` says
  "flags". No path reaches this today after a flag failure, because the
  hook returns `_act_skip`. It is a latent fault in shared code, so it is
  closed here.
- **Hermes, a probe already running.** Thread B's probe spawns while
  `_capability` is empty (`ct_wisdom_live.py:106-118` [V]: the memo check
  and the spawn are outside one lock hold). Thread A then fails a flag call
  and marks. B finishes afterwards. If the mark left `_capability` empty,
  B would find `ct_path not in _capability`, write `_targets = True`, and
  erase A's newer mark. With the mark holding `_capability`, B's answer is
  discarded, and B returns the memo's `True`.

*Rejected:* popping `_targets_failed` when a probe stores its answer (an
earlier draft). It closes the first case but opens the second: B's answer
is older than A's failure, yet it would win. *Rejected:* stamping each
probe's start time and popping only older marks. It also closes both, but
it adds a clock read and a comparison to the parity-gated probe, where
one `setdefault` in the mark is enough.

`setdefault(…, True)` is not an unchecked capability answer. A flag-form
call is made only after this process found `ct` capable (Hermes:
`has_match_capability` at `ct_wisdom_activity_delivery.py:311` [V]; Claude
Code and Docker Agent: `find_ct`). It lives only as long as the mark: at
the TTL, `has_target_flags` forgets the whole probe answer, and the next
capability check re-probes.

A probe that runs after the mark expires stores a fresh answer with no
mark. That matches the `ct.json` side, where a write with a new `targets`
value drops the marker.

**`find_ct` never stores a mark as `targets: false`.** `find_ct` writes
`targets=ct_wisdom_live.has_target_flags(path)` after its capability check
(`ct_wisdom_cc.py:872-875`, `ct_wisdom_da.py:470-473` [V]). If it ran in a
process that holds a live mark and has `_capability` set, the memo would
answer `False`, and `find_ct` would write `targets: false` to `ct.json`.
That drops the marker and turns a one-hour "no flags" into up to 24 h.
`find_ct` only reaches that write when `ct.json` has no `capable` answer
(`ct_wisdom_cc.py:852-854`, `ct_wisdom_da.py:458-462` [V]), so this needs a
lost marker write first (see "When the marker write is lost" below). It is
still closed: in both hooks, `find_ct` passes `targets=None` when
`ct_wisdom_live.targets_failed(path)` is true. While a mark lives, it holds
`_capability` (above), so `has_match_capability` answers from the memo and
does not probe; `targets_failed` is then true. When no mark lives, a probe
in the same call writes its fresh answer as today. With `targets=None`,
the `ct.json` merge carries the marker over (next bullet list).

**`ct.json` marker** (Claude Code `ct_wisdom_cc.py`, Docker Agent
`ct_wisdom_da.py`; the two hook files are not under the parity gate, so the
same edit is made in each):

- `drop_ct_targets` (`ct_wisdom_cc.py:787-813`, `ct_wisdom_da.py:422` [V]) is
  replaced by `mark_ct_targets_failed(wdir, view, path, sig)`. It never
  returns early for want of a record. **Decision: when no record matches, it
  writes a fresh one.** It goes through `write_ct_cache`, with a new keyword
  `targets_failed_at`:
  `write_ct_cache(wdir, view, path, capable=True, sig=sig, targets_failed_at=time.time())`.
  - **`sig` is the one the flag-form answer was settled under.** The hook
    sends the flag form on two answers: `capable`, settled by `find_ct`,
    and `targets`, settled by `activity_targets`. Either may come from
    `ct.json` with no probe at all (`ct_wisdom_cc.py:852-854`, `:893-895`;
    `ct_wisdom_da.py:458-462`, `:493-495` [V]). So a `sig` taken just
    before `match_wisdom` (`ct_wisdom_cc.py:1102`, `ct_wisdom_da.py:1086`
    [V]) is taken too late: a binary swapped after the answer and before
    that capture passes the guard, and the "no matching record" branch
    would store an unchecked `capable: true` for it (the case rejected
    below, reached through the earlier window). Instead, each step reports
    the `sig` its answer stands on, and the hook passes that one through:
    - `read_ct_cache`'s body moves into a private
      `_read_ct_cache_signed(wdir, view, now=None)` that returns
      `(cached, sig, marked)`: the same dict, plus the record's `sig`,
      which it has just checked against the binary on disk
      (`ct_wisdom_cc.py:746-748`, `ct_wisdom_da.py:381` [V]), plus
      `marked`, true when `cached["targets"]` is `False` because of an
      in-window `targets_failed_at` (not a stored `targets: false`). The
      ct.json recheck needs that difference (D1, "Downgrade to a build
      with no `wisdom match`"). `read_ct_cache` returns the first
      element. Its return value does not change, because tests compare it
      whole (`test_wisdom_cc.py:457-459`, `:466-468`, `:650-652` [V]).
    - `find_ct`'s body moves into `_find_ct_signed`, which returns
      `(path, fclass, sig)`: on a cache hit, the record's verified `sig`;
      on a probe, the pre-probe `sig` (`ct_wisdom_cc.py:871`,
      `ct_wisdom_da.py:469` [V]); `None` beside a failure class. `find_ct`
      returns the first two.
    - `activity_targets`' body moves into `_activity_targets_signed(…,
      sig)`, which takes `find_ct`'s `sig` and returns
      `(flags, skip_class, sig)`. `activity_targets` returns the first
      two. The returned `sig` depends on where the answer came from:
      - **memo hit** (`ct_wisdom_cc.py:890-892`, `ct_wisdom_da.py:490-492`
        [V]): the `sig` it was given. Each hook is its own process, and on
        the activity path the only probe before `activity_targets` is
        `find_ct`'s (Claude Code `_post_tool_batch` calls `find_ct` once,
        `:1083`; Docker Agent `tool_response_transform` once, `:1070`;
        neither probes anywhere else first [V]). The plan pins this order
        with a test: any probe added before `activity_targets` would make
        the returned `sig` wrong. That probe sets
        `_targets` to `True` only beside `_capability` `True`
        (`ct_wisdom_live.py:121-125` [V]).
      - **`ct.json` hit**: the record's verified `sig`, from
        `_read_ct_cache_signed`. A record's `targets` is only written
        beside `capable`, in the same call (`ct_wisdom_cc.py:874-875`,
        `:905` [V]), and a probe reports flags only on exit 0
        (`ct_wisdom_live.py:123-125` [V]). So `targets: true` under that
        `sig` means `capable: true` under it too.
      - **probe**: the pre-probe `sig` (`ct_wisdom_cc.py:898`,
        `ct_wisdom_da.py:498` [V]).
    - The activity hook (Claude Code `:1083`, `:1091`; Docker Agent
      `:1070`, `:1075` [V]) calls the two signed forms and passes the
      returned `sig` to `mark_ct_targets_failed`. The public
      `read_ct_cache`, `find_ct` and `activity_targets` keep their return
      shapes, so their existing tests and other callers (Docker Agent
      `recall_bootstrap` `:583`, `user_prompt_submit` `:866` [V]) do not
      change. Two Docker Agent tests patch `da.find_ct` on the activity
      path (`test_activity.py:397`, `:405` [V]); they move to
      `_find_ct_signed` with a 3-tuple (Testing item 4).

    `write_ct_cache` already writes nothing when the `sig` it is given
    differs from the current one (`ct_wisdom_cc.py:759-766`, the check at
    `:763-765` [V]). So a mark is written only while the binary on disk is
    still the one the flag-form answer was settled for. A swap anywhere
    after that point (before `match_wisdom`, inside it, or after it)
    writes nothing. If the `sig` is `None`, `mark_ct_targets_failed`
    writes nothing and returns. It never passes `sig=None` on, because
    `write_ct_cache` reads `sig=None` as "no check" (`:764` [V]) and would
    write under whatever binary is there by then.
  - **A matching record** (same `path`, `sig` and `view`, unexpired) is
    merged, as for any write: `at` and `brief` are kept, and `capable`
    stays `true`. The `targets` field is **not** carried over, and
    `targets_failed_at` is set.
  - **No matching record** (no file; a record for another `path`, `sig` or
    `view`; or one past `CT_CACHE_MAX_AGE`) is replaced by a fresh one:
    `path`, the `sig` the answer was settled under, `at` = now, `view`,
    `capable: true`, `targets_failed_at`. `capable: true` is safe: the
    flag form is sent only on a `targets: true` answer, which implies
    `capable: true` under the same `sig` (previous bullet), and the `sig`
    guard means the binary on disk is still that one.
    No `brief`
    field, so the next SessionStart probes the brief, as it does for any
    new record. Replacing a record for another view is what any
    `write_ct_cache` call already does (one record per workspace,
    `ct_wisdom_cc.py:755-784` [V]).
  - **The binary is gone** (`_file_sig` is `None`): nothing is written, as
    for any `write_ct_cache` call. Discovery runs again anyway.
  - **The binary was replaced after the answer was settled** (`sig`
    differs): nothing is written. *Rejected:* writing under the current
    `sig` (an earlier draft), or under a `sig` taken just before
    `match_wisdom` (the previous draft, which misses a swap between the
    answer and that capture). For a fresh record, that stores an unchecked
    `capable: true` for a binary that was never probed. `find_ct` trusts a
    record's `capable` answer (`ct_wisdom_cc.py:853-854` [V]) until
    `CT_CACHE_MAX_AGE` (24 h), not for `TARGETS_FAIL_TTL`. If the new build
    has no `wisdom match`, every positional call would exit and be charged,
    so the breaker would open and close for up to a day. With the guard,
    the old record no longer matches the new `sig`, so `read_ct_cache`
    returns `None`, and the next hook's `find_ct` probes the new binary and
    records `capability_missing` with no charge, as a fresh discovery does
    today. The in-process `mark_targets_failed` is still called: it only
    covers the rest of this one hook.
  - It does not write `targets: false` (see the older-CTI bullet below).
    Never raises.

  *Rejected:* returning early when no record matches, as `drop_ct_targets`
  does today (`:801-808` [V]). Today that is safe, because a lost drop is
  "healed by the next probe write" (`:792-798` [V]). A lost mark has no
  such repair. It just means the next hook probes and pays one more flag
  call and one more charge. Writing a fresh record closes three of the
  ways a mark is lost: no record at all, a record skipped by the
  `sig`-guarded write, and a record that has just aged past 24 h.
- **When the marker write is lost.** The write is still an unlocked
  read-modify-write, like every `ct.json` write today. Two ways remain to
  lose it:
  - a concurrent hook's `write_ct_cache` reads the record before the mark
    lands and writes after it;
  - `_atomic_write` fails (`OSError`, swallowed, `ct_wisdom_cc.py:781-784`
    [V]).

  One more way ends a mark early without losing the write: **the record
  ages out after the mark.** A merge keeps the old record's `at`
  (`ct_wisdom_cc.py:770-771`, `ct_wisdom_da.py:405-406` [V]), so a mark
  merged into a record close to `CT_CACHE_MAX_AGE` dies with the record,
  before its TTL ends. `find_ct` then re-discovers, and its probe writes
  `targets: true` with no marker. The cost is the same as a lost write: one
  probe, one flag call, one charge. (A record already past the age when
  the mark is made is the "no matching record" case above: a fresh record
  with `at` = now.)

  A lost or shortened mark costs exactly what the loop costs today, once:
  the next hook finds no answer, probes, makes one flag call, pays one
  charge, and marks again. The in-process mark still covers the rest of the
  hook that made it. So the bound "one failed flag call per hour" **holds
  only when the
  marker write lands**. Each lost write adds one probe, one flag call and
  one charge. The breaker opens from this cause only if marks are lost
  **twice in a row**: three flag charges with no positional success
  between them. `mark_ct_targets_failed`'s docstring says this, in place
  of the "healed by the next probe write" bounds of today's
  `drop_ct_targets`. Testing item 3's loop test runs the hooks one after
  another, so it cannot show a lost write; Testing item 2 covers it
  directly.
- **Calls already in flight.** The bound above counts calls that start
  after a mark lands. A call that read "flags" before the first failure
  (from `ct.json` or the memo) still makes its flag call. On Claude Code
  and Docker Agent that is a concurrent hook or subagent on the same
  `wdir`; on Hermes, another prefetch thread (`_run_prefetch` runs on its
  own thread, `ct_wisdom_activity_delivery.py:171-172`, `:298-299` [V]).
  Each such call may fail once, be charged once, and mark again. So `k`
  calls in flight at the first failure cost up to `k` charges, and three
  can open the breaker once. That is the same limit the parent spec states
  for the downgrade rule ("calls already in flight may each fail once",
  `2026-11-28-activity-targets-design.md:249` [V]). It is bounded by the
  calls in flight at that moment and does not repeat: every call that
  starts after a mark has landed reads `False` and goes positional.
  `mark_ct_targets_failed`'s docstring names this case too. A **probe**
  in flight at the mark is not such a cost: its answer is discarded,
  because the mark holds `_capability` (D1, above).
- `read_ct_cache` (`ct_wisdom_cc.py:737-752`, `ct_wisdom_da.py:374` [V];
  `write_ct_cache` is at `ct_wisdom_cc.py:755`, `ct_wisdom_da.py:389` [V])
  reads the marker. When `targets_failed_at` is a number, it decides
  `targets` and any `targets` field is ignored. Inside the window
  `0 <= now - targets_failed_at < TARGETS_FAIL_TTL`, `targets` is `False`.
  Outside it, `targets` is `None` (unknown), so the activity path re-probes
  once. A clock that moved backwards counts as expired, as in `read_ct_miss`
  (`:830` [V]).
- `write_ct_cache` (`:755-784` [V]) gains the `targets_failed_at` keyword.
  When it is given, the record gets the marker and no `targets` field,
  even in a merge. Otherwise the merge carries an old `targets_failed_at`
  over only when the call passes `targets=None`. A call that writes a new
  `targets` value drops the marker. So a brief write cannot erase the
  marker, and a fresh probe answer always replaces it.
- **Older CTI.** An older build reads the record with today's
  `read_ct_cache`. It does not know `targets_failed_at`, sees no `targets`
  field, and gets `targets: None`. So it re-probes and behaves exactly as
  it does today: the drop-and-re-probe loop of P1, no worse. Its merge
  copies only `capable`, `brief` and `targets` (`ct_wisdom_cc.py:772-774`,
  `ct_wisdom_da.py:407-409` [V]), so its next write drops the marker. A
  new build then sees the older build's probe answer and marks again on
  the next failed flag call. Rejected form: writing `targets: false` with
  the marker. An older build would honour that as "no flags" for the
  record's whole life, up to `CT_CACHE_MAX_AGE = 86400` s (24 h), not one
  hour. No schema version is needed for either form.

**Which store answers, per host.** The two stores run on different clocks:
the in-process memo on `time.monotonic`, `ct.json` on `time.time`. Each
host has one authoritative store; the other is never consulted or is inert.

- **Hermes** has no `ct.json` (no match in `integrations/hermes/scripts/`,
  grep [V]). Its process is long-lived, so the in-process memo is the only
  store and is authoritative. Call order is unchanged:
  `has_match_capability` (`ct_wisdom_activity_delivery.py:311` [V]), then
  `has_target_flags` (`:323` [V]). On the flag-call exit, the delivery
  calls `mark_targets_failed` (`:338-339` [V]). When the mark expires,
  `has_target_flags` forgets the probe answer and returns `None`, so that
  call is positional and the next call's `has_match_capability`
  re-probes.
- **Claude Code and Docker Agent.** Each hook is its own short process, so
  `ct.json` is authoritative across hooks. The hook calls **both**
  `mark_ct_targets_failed` and `mark_targets_failed`. The in-process mark
  only covers the rest of that one process, which keeps the shared module
  consistent. Call order in `activity_targets` is unchanged
  (`ct_wisdom_cc.py:890-895`, `ct_wisdom_da.py:490-495` [V]):
  `has_target_flags` first, then `read_ct_cache`, then a probe. The memo
  can only hold an answer written in the same process, by
  `mark_targets_failed` or by a probe. A probe runs only when `ct.json` has
  no usable answer, and its `write_ct_cache(targets=…)` drops any marker.
  A probe never overwrites an in-process mark, because the mark holds
  `_capability` (above), so the memo never holds a mark beside a
  different probe answer.
  So when the two stores disagree, the outcome is still positional or
  correct:
  - memo mark expired, `ct.json` mark in window: `has_target_flags`
    forgets and returns `None`, then `read_ct_cache` returns `False`. No
    probe, positional.
  - memo mark in window, `ct.json` mark expired: the memo answers `False`
    for the rest of the process. The next hook process starts with an
    empty memo, finds `targets: None` in `ct.json`, and re-probes once.

**Call sites.** The reaction to `rclass == "exit" and flag_call` becomes:

| Host | Today | After |
|---|---|---|
| Claude Code `ct_wisdom_cc.py:1106-1112` | `drop_ct_targets` + `forget_targets` + one charge | `mark_ct_targets_failed(…, sig)` + `mark_targets_failed` + one charge; `sig` from `_activity_targets_signed` (`:1091`), the one the answer was settled under |
| Docker Agent `ct_wisdom_da.py:1090-1097` | same | same as Claude Code; `sig` from `_activity_targets_signed` (`:1075`) |
| Hermes `ct_wisdom_activity_delivery.py:338-339` | `forget_targets` (charge via `outcome = "failure"`) | `mark_targets_failed` (charge unchanged) |

Each host gains one more reaction, on `rclass == "exit"` with `flag_call`
false (a positional exit). The charge is unchanged. The reaction is a
no-op unless a mark lives (D1, "Downgrade to a build with no `wisdom
match`"):

| Host | Where | Reaction |
|---|---|---|
| Claude Code | the `else` branch after `_after_ct_failure` (`ct_wisdom_cc.py:1113-1114` [V]) | `recheck_ct_capability(wdir, view, path, sig, deadline)`; `sig` from `_activity_targets_signed` |
| Docker Agent | the same branch (`ct_wisdom_da.py:1098-1099` [V]) | `recheck_ct_capability(wdir, view, path, sig)`; Docker Agent's activity path has no deadline (`activity_targets(wdir, view, path)`, `:1075` [V]) |
| Hermes | after `_finish` (`ct_wisdom_activity_delivery.py:346-347` [V]) | `recheck_capability(path)` |

**Hermes runs the recheck after the query is settled.** `_run_prefetch`
calls `_finish(p, result, failure, outcome)` in its `finally`
(`ct_wisdom_activity_delivery.py:346-347` [V]), and the transform waits on
`p.done` (`:350-352` [V]). If the recheck ran inside the `try`, the
transform would wait up to `PROBE_TIMEOUT = 3` s (`ct_wisdom.py:61` [V])
for a result that has already failed, and the recorded class could turn
from `exit` into a budget miss. So the positional-exit branch only sets a
local `recheck = True`. The `finally` calls `_finish` first, and then,
when `recheck` is set, `recheck_capability(path)` inside its own
`try`/`except Exception` with a debug log. The prefetch thread
(`_spawn`, `:171-172` [V]) runs it; no turn waits for it. Testing item 3
pins this order.

Every other failure class keeps its path. The failing flag call is still
charged once.

**Precondition: the positional form works.** The claim "the breaker never
opens from this cause alone" holds only when the marker write lands (see
"When the marker write is lost" above) and the positional calls that
follow succeed. Each one calls `record_success`, which resets the
consecutive count, so three charges in a row cannot come from the flag
failure. Claude Code and Docker Agent use `PersistedBreaker`, the same
rules over a JSON file on `clock=time.time`
(`ct_hook_store.py:207-258`, `record_success` at `:255-258` [V], identical
in both hosts' copies; built at `ct_wisdom_cc.py:502`, `:1026` and
`ct_wisdom_da.py:334-335` [V]). Hermes uses the in-process `Breaker`
(`ct_wisdom_live.py:267-269` [V]). If the positional calls also exit
non-zero, CT itself is failing. Each such call is charged as today
(`_after_ct_failure`, `ct_wisdom_cc.py:974-976` [V]; Hermes `outcome =
"failure"`, `ct_wisdom_activity_delivery.py:333-334` [V]). One flag charge
plus two positional charges reach `BREAKER_FAILS = 3`, and the breaker
opens, as it does today for a CT whose every match fails. That is rule 4's
intended pause, not a loop. The marker still holds through the pause, so
the hooks after it stay positional: no extra flag call inside the TTL.
Each failing positional call does cost one recheck probe (next section),
which the breaker bounds; that is the rule 4 departure (Alignment).

**Downgrade case (spec 2026-11-28 6.1) still holds.** A `ct` replaced by a
build without the flags fails one flag call, is marked, and goes
positional. After the TTL, the re-probe finds no flags and stores
`targets: false` without a mark. Cost: one charge, as today.

**Downgrade to a build with no `wisdom match`.** Today a flag-form exit
drops the capability memo, so the next call re-probes, finds no `wisdom
match`, and goes quiet with no further charge (Hermes:
`ct_wisdom_live.py:93-98` [V], then the `capability_missing` return at
`ct_wisdom_activity_delivery.py:319-322` [V]; Claude Code: the
`activity_targets` probe writes `capable: False` and returns
`capability_missing`, `ct_wisdom_cc.py:899-907` [V]; Docker Agent the same,
`ct_wisdom_da.py:499-505` [V]). A mark alone would break this: it holds
`_capability` (`setdefault`), and `ct.json` keeps `capable: true`, so
nothing re-probes until the TTL ends, and every positional call exits and
is charged. Hence a **recheck** on every positional `exit` while a mark
lives, on all three hosts. It is fieldless: no new `ct.json` field and no
"once per mark" bookkeeping. Each re-probe follows a charged positional
exit, so the breaker bounds it: 3 in a row open the breaker for the
300 s pause, with no CT call, and so no re-probe, until it ends.

- **Hermes** (`recheck_capability`, in the shared memo). It is a no-op
  unless `targets_failed(path)` is true. It spawns one `--help` probe
  (`probe_match_help`). A not-capable answer stores
  `_capability = False` and drops the mark, so every later call returns
  `capability_missing` with no charge, as today. A capable answer, a
  timeout or a spawn failure changes nothing, so the next positional exit
  under the mark probes again. A probe that said nothing therefore uses
  nothing up: there is no latch. It runs after the query is settled (D1,
  "Call sites").
- **Claude Code and Docker Agent** (`recheck_ct_capability`, a new
  function in each hook file). A memo mark exists only in the hook process
  that made the failed flag call, and that process makes no further match
  call. Claude Code returns `_act_skip` right after the reaction
  (`ct_wisdom_cc.py:1106-1116` [V]). Docker Agent records the skip and
  sets `act_result = None` (`ct_wisdom_da.py:1090-1101` [V]), and
  `tool_response_transform` holds no other `match_wisdom` call (its only
  one is `:1086`; the user-turn call at `:886` is another hook event, so
  another process [V]). So a memo recheck could never fire there. The
  `ct.json` mark is the one that lives across hooks, so the recheck reads
  it:
  1. `_read_ct_cache_signed(wdir, view)` gives `(cached, rsig, marked)`.
     It goes on only when `cached` is for `path`, `rsig == sig` (the `sig`
     from `_activity_targets_signed`, D1, "`sig` is the one the flag-form
     answer was settled under") and `marked` is true. A stored
     `targets: false` (a build without the flags) is not a mark, so a
     positional exit there probes nothing, as today.
  2. Claude Code only: it goes on only while `PROBE_TIMEOUT` still fits
     before `deadline`, as for every other probe in that hook
     (`ct_wisdom_cc.py:858`, `:867` [V]). A skipped recheck uses nothing
     up; the next positional exit tries again.
  3. `answer = ct_wisdom_live.probe_match_help(path)`. On a not-capable
     answer it calls `write_ct_cache(wdir, view, path, False,
     targets=False, sig=sig)`, the same write the `activity_targets` probe
     makes for a not-capable answer (`ct_wisdom_cc.py:905` [V]). The new
     `targets` value drops the marker (D1, `write_ct_cache` bullet), and
     the `sig` guard writes nothing if the binary changed after the answer
     was settled. On a capable answer, a timeout or a spawn failure it
     writes nothing, so the marker survives.
  4. It never raises.

  The next hook's `find_ct` reads `capable: False` and returns
  `capability_missing` with no charge (`ct_wisdom_cc.py:852-854`,
  `ct_wisdom_da.py:458-462` [V]), on the activity path and the user-turn
  path alike, as after today's re-probe.

**Cost of the downgrade, on all three hosts:** **two** charges (the flag
call and the first positional call) and two `--help` spawns (the first
probe and the recheck), against one charge today. With `BREAKER_FAILS =
3`, the breaker does not open from this cause alone. Calls already in
flight add their own charges, as for the mark itself (D1, "Calls already
in flight"), and each in-flight positional exit may also spawn its own
recheck. A capable answer (CT works, but this call failed) leaves the mark
as it is, and positional failures are charged as CT failures (D1,
"Precondition"); each one now also costs one probe. That repeated probe
is the INTENT rule 4 departure (Alignment, "Departure from INTENT.md
rule 4"; Q4).

### D2. `forget_targets` removal (item 2)

Covered by D1. The plan's Step 0 greps `forget_targets` and
`drop_ct_targets` across `integrations/` and `tests/` and moves every
reference: production callers to the `mark_*` functions, tests to the new
names. Known test references today (grep [V]); Testing item 4 lists them
too:

- `integrations/hermes/tests/test_ct_wisdom_live.py:246-252`
  (`test_forget_targets_pops_both`);
- `integrations/docker-agent/tests/_support.py:74`, `:105-108` and
  `:144-159`: the `FakeCT.forgotten` list, the fake `forget_targets`, and
  the monkeypatch that installs it **and restores it** from `saved`. The
  fake set also gains a fake `targets_failed` and a fake
  `probe_match_help` in the same install and restore tuple (Testing item
  4), because D1's `find_ct` and `recheck_ct_capability` call them;
- `integrations/docker-agent/tests/test_fail_closed.py:447`, `:482`,
  `:500`, which assert on `fake.forgotten`;
- `integrations/claude-code/tests/test_activity_delivery_cc.py:619`;
- `integrations/claude-code/tests/test_wisdom_cc.py:528`, `:582-596`
  (`drop_ct_targets` tests).

Other existing tests assert today's **behaviour** after a flag-call exit
(a re-probe inside the TTL, `targets` read back as `None`, the memo
popped) without naming either function. A grep for the old names cannot
find them. D1 changes that behaviour on purpose, so they are rewritten
with new expected values. Testing item 4 lists each one.

The parity test (`tests/tools/test_shared_script_parity.py`) needs no
edit: the three `ct_wisdom_live.py` copies stay byte-identical.

### D3. `match.ts` (item 3)

No change to `match.ts`. The PR body states that PR #110 resolved this
bullet, and quotes `match.ts:167-173`.

### D4. `--path=` value is the computed target (item 4)

**Decision: stop trimming path queries** (reviewer option b, Approach row
4). One function per language changes, plus one new vector and one new
assertion. Run and search queries keep today's processing exactly.

TS, `packages/ct-wisdom-core/src/activity.ts:1037-1039` [V]:

```ts
/** The text sent to CT: the bare target (A6), never the verb. A path target
 * is sent exactly as the builder computed it, with no trim (INTENT rule 9;
 * spec 2026-12-01 D4). A whitespace-only target still sends nothing. */
export function activityQuery(activity: Activity): string {
  if (activityTarget(activity).kind === 'path') {
    const q = cpSlice(stripForged(activity.query), 0, ACTIVITY_QUERY_CHARS);
    return q.trim() === '' ? '' : q;
  }
  return cpSlice(stripForged(activity.query).trim(), 0, ACTIVITY_QUERY_CHARS);
}
```

Python, `ct_wisdom_activity.py:967-969` [V], Hermes copy first, then
byte-for-byte to the Claude Code and Docker Agent copies (the file is on
the parity gate's `IDENTICAL` list, `test_shared_script_parity.py:66` [V]):

```python
def query_for(activity):
    """The text sent to CT: the bare target (A6), never the verb. A path
    target is sent exactly as the builder computed it, with no strip
    (INTENT rule 9; spec 2026-12-01 D4). A whitespace-only target still
    sends nothing."""
    q = ct_ledger.strip_forged(activity.query)
    if target_kind(activity) == "path":
        q = q[:ACTIVITY_QUERY_CHARS]
        return q if q.strip() else ""
    return q.strip()[:ACTIVITY_QUERY_CHARS]
```

`target_kind` maps read, write and edit to `"path"` (`:63-64`, `:960-964`
[V]); `activityTarget` does the same in TS (`activity.ts:1046-1050` [V]).
Notes:

- **The target is untouched.** `a.query`, `a.target`, `a.line` and the
  dedup key come from the builder, which does not change. So no vector's
  `expected_line` changes, and on every existing path vector
  `expected_query` already equals the target (P4), so no
  `expected_query` changes either.
- **The emptiness guard still holds.** Callers send nothing when the value
  is empty (P4). A whitespace-only path target still returns `''`. The
  test for "whitespace-only" uses each language's own `trim()` /
  `strip()`, as the guard does today.
- **The positional form.** An older `ct` without the flags gets the same
  value as a positional argument, so a path with edge whitespace reaches
  CT as the agent's path there too.
- **Run and search** keep the trim. Their values are not filesystem paths,
  and this lane has no evidence about them (out of scope).

**Which field is which.** A vector has no raw-target field; its fields are
`name, tool, args, cwd, env, fs, expected_query, expected_line`
(`tests/tools/test_activity_target_vectors.py:48` [V]). In the assertion
below, `a` is **not** the vector. It is the `Activity` the builder returns
for the vector (`a = built[0]`, `:185` [V]). `a.query` is the raw
root-relative target the builder computed (`activity.ts:1032` [V]).
`query_for(a)` / `activityQuery(a)` is the processed value that `--path=`
sends. The existing check compares the processed value with the vector's
`expected_query` (`:191` [V]; TS `activity_vectors.test.ts:205` [V]). The
new check compares the processed value with the raw target, which is the
edge P4 is about. The Python assertion lands in `test_every_vector`
(`:179-192` [V]), the loop PR #113 just refactored, so the plan writes it
against that loop as it is at `a9a821e`.

**Six suites read the vector file.** Each runs every vector through its
own binding and checks `expected_query`:

| Suite | Query check | Count check |
|---|---|---|
| `tests/tools/test_activity_target_vectors.py` | `:191` [V] | `>= 100` (`:142` [V]) |
| `packages/ct-wisdom-core/tests/activity_vectors.test.ts` | `:205` [V] | `>= 290` (`:179` [V]) |
| `integrations/opencode/tests/test_wisdom_activity_vectors.ts` | `:209` [V] | `>= 290` (`:190`, `:236` [V]) |
| `integrations/openclaw/tests/test_activity_vectors.ts` | `:148` [V] | `>= 290` (`:139` [V]) |
| `integrations/claude-code/tests/test_activity_cc.py` | `:271` [V] | `>= 290` (`:258` [V]) |
| `integrations/docker-agent/tests/test_activity.py` | `:220` [V] | `>= 200` (`:207` [V]) |

Vector 291 breaks no count check. But the new vector's `expected_query`
(with its leading space) runs through every binding, so all six fail on it
before the D4 code change and pass after it (Testing item 6).

The new equality check goes in the two shared suites (the first two rows):

- Python `tests/tools/test_activity_target_vectors.py`: for **every**
  vector whose activity verb is `read`, `write` or `edit`, assert
  `query_for(a) == a.query`. No vector is exempt.
- TS `packages/ct-wisdom-core/tests/activity_vectors.test.ts`: the same, with
  `activityQuery(a) === a.query`.

The assertion message says that a failure means the `--path=` value would
differ from the computed target (INTENT rule 9), and points to this
section.

**The edge, covered.** On the current vectors the check above passes with
or without the D4 change, because no vector has the edge (P4). So one vector is
added through the generator, `tests/fixtures/make_activity_targets.py`
(the vector file is generated and checked, `:154-165` [V]).

The vector must put the whitespace **inside** the argument. A trailing
space on a bare file name (`notes.md `) cannot show the edge: `cleanTarget`
/ `_clean_target` trims the argument before `resolvePath` (P4, finding
checked for this draft [V]), so `a.query` would already be `notes.md`. The
vector uses an absolute path whose first component under the root starts
with a space:

- name `"P4: a leading space on the first folder under the root is sent
  as is"`;
- `read_file` of `P + "/ lead/x.md"`, with the generator's defaults
  `cwd=P` and `fs=PFS` (`make_activity_targets.py:8-9`, `:15` [V]), so the
  root is `P`;
- `expected_query: " lead/x.md"`, with its leading space: the sent value
  is the target;
- `expected_line: "read  lead/x.md"`, with two spaces. The generator's
  default `VERB[tool] + " " + q` (`:17-18` [V]) yields exactly that, so no
  `line=` is passed. The line is built from the raw target
  (`activity.ts:1032` [V]; `ct_wisdom_activity.py:946` [V]), so the two
  agree.

The every-path-vector equality check covers this vector like any other; it
needs no assertion of its own. Before the D4 code change, this vector fails
all six suites on `expected_query`, and the two shared suites on the
equality check too, which is how the plan shows the tests see the edge.

A leading space, not a trailing one, so the vector also holds on the
Windows runner: Windows strips trailing spaces from file names, but keeps
leading ones.

**Whitespace-only target.** A unit test in each suite, not a vector (a
folder named ` ` cannot exist on Windows): an `Activity` with verb `read`
and query `"   "` gives `''` from `activityQuery` / `query_for`, so
nothing is sent.

Not a README line: it is a correctness fix for a rare path shape, not a
behavior a user sets or sees.

### D5. Harness and test nits (item 5)

`integrations/claude-code/tests/e2e/scoping.sh`:

1. **Leak-grep stderr and its globs** (`:405-410`): expand the globs
   explicitly, then send stderr to a file and print it on an error.

   The globs `"$OUT"/s[0-9]*.out` and `"$OUT"/s[0-9]*.err` run without
   `nullglob` (none is set, grep [V]). When one matches nothing, bash
   passes the literal pattern, grep cannot open it, and returns rc 2: a
   FAIL with no reason shown. In a normal run both match: every hook call
   goes through `payload`, which writes `"$OUT/$tag.out"` and
   `"$OUT/$tag.err"` (`:269-273` [V]), and scenarios 1-6 run before
   scenario 7. So the guard is for an abnormal run, and it must say so
   plainly instead of failing as a grep error.

   ```bash
   shopt -s nullglob
   outs=("$OUT"/s[0-9]*.out)
   errs=("$OUT"/s[0-9]*.err)
   shopt -u nullglob
   streams=()
   [ "${#outs[@]}" -gt 0 ] && streams+=("${outs[@]}")
   [ "${#errs[@]}" -gt 0 ] && streams+=("${errs[@]}")
   if [ "${#streams[@]}" -eq 0 ]; then
     echo "FAIL  7 no captured hook stdout/stderr in $OUT; cannot prove the privacy rule"
     fails=$((fails + 1))
   else
     echo "      7 leak grep over ${#outs[@]} .out files, ${#errs[@]} .err files and $DATA"
     grep -R -F "$CHECKOUT" "$DATA" "${streams[@]}" \
       2>"$OUT/leak-grep.err" >"$OUT/leak-hits.txt"
     rc=$?
     if [ "$rc" -ge 2 ]; then
       echo "FAIL  7 leak grep errored (rc=$rc); cannot prove the privacy rule:"
       sed 's/^/      /' "$OUT/leak-grep.err" | head -5
       # rc 2 can hide a real hit: GNU grep returns 2 on any error, even
       # when it also matched. So show the hits too.
       if [ -s "$OUT/leak-hits.txt" ]; then
         echo "      … and grep also matched (a leak):"
         sed 's/^/      /' "$OUT/leak-hits.txt" | head -5
       fi
       fails=$((fails + 1))
     # … today's elif (a hit) and else (pass) branches, unchanged …
     fi
   fi
   ```

   Each array is expanded only when it is non-empty, so `set -u` cannot
   trip on an empty one on older bash. `$DATA` is a directory the
   script creates (`:76`, `:78` [V]), so a missing `$DATA` is still a grep error (rc 2) whose
   reason is now printed. The count line prints the `.out` and `.err`
   counts separately, so the plan's real run shows that each glob matched;
   one total could not tell a run with no `.err` files from a normal one. `leak-grep.err` is not in the grep's
   own input list, so it cannot match itself.

2. **`delivered_marker`** (`:101-103`): capture, then test. No pipe.

   ```bash
   delivered_marker() { # delivered_marker <out>: the directive's additionalContext carries the area-fact MARKER.
     local ctx
     ctx="$(jq -r '.hookSpecificOutput.additionalContext // empty' "$1")" || return 1
     [[ "$ctx" == *'ct-fact:a-area-fact'* ]]
   }
   ```

   Plan Step 0 also greps every `tests/e2e/*.sh` for `| grep -q` under
   `pipefail` and lists any other site in the PR body. Fixing those is in
   scope only where the producer can still be writing when `grep` exits.

3. **Kept evidence path** (`:67-69`, `:95`, `:426-429`): print it from the
   `EXIT` trap, so every exit with `KEEP_WORK=1` prints it once.

   ```bash
   cleanup() {
     if [ "$KEEP_WORK" -eq 1 ]; then
       echo "failure evidence kept in: $WORK"
     else
       rm -rf "$WORK"
     fi
   }
   ```

   Remove the `echo "failure evidence kept in: $WORK"` from `die` and from
   the final failure branch, so the line is not printed twice.

4. **`fixture_count`** (`:96-100`): state the trust rule and enforce it
   cheaply.

   ```bash
   fixture_count() { # fixture_count <db> <table> <expected> — prints the real count so a failure shows the number.
     # <table> is interpolated into SQL: callers pass a literal table name from
     # this script, never a value from outside. The pattern check enforces it.
     [[ "$2" =~ ^[a-z_]+$ ]] || { echo "fixture_count: bad table name: $2"; return 2; }
     local n; n=$(sqlite3 "$1" "select count(*) from $2") || { echo "fixture_count: sqlite3 failed on $2"; return 2; }
     printf 'got %s, expected %s\n' "$n" "$3"
     [ "$n" -eq "$3" ]
   }
   ```

   The `|| … return 2` matters: without it, a failed `sqlite3` leaves `n`
   empty, and `[ "" -eq "$3" ]` prints a bash error ("integer expression
   expected") instead of a clean FAIL. `local n` is declared on its own,
   so `$?` is the status of `sqlite3`, not of `local`.

`integrations/hermes/tests/test_ct_wisdom_live.py`, `TestMatchKindCwd`:

5. **One managed helper for the vanishing-root block.** Add:

   ```python
   def _vanishing_root(self, tag, with_ct=False):
       """(root, fake_ct | None) inside a managed parent: cleanup removes
       them even when the test removes `root` itself or fails first."""
       parent = self._mkdtemp("ct-live-%s-parent-" % tag)
       root = os.path.realpath(tempfile.mkdtemp(prefix="ct-live-%s-" % tag, dir=parent))
       fake_ct = None
       if with_ct:
           ct_dir = os.path.realpath(tempfile.mkdtemp(prefix="ct-live-%s-ct-" % tag, dir=parent))
           fake_ct = os.path.join(ct_dir, "ctbin")
           with open(fake_ct, "w") as handle:
               handle.write("#!/bin/sh\n")
       return root, fake_ct
   ```

   The three tests defined at `:376`
   (`test_removed_root_is_cwd_gone_when_ct_is_a_file`), `:398`
   (`test_removed_root_with_missing_ct_is_spawn`) and `:417`
   (`test_match_wisdom_reports_sent_flag_form`) use it [V]. Those are the
   `def` lines; the hand-built blocks inside them are the ones P5 cites.
   `self.fancy` is `realpath`-ed like `self.root`. After the change, every
   `tempfile.mkdtemp` in the class is either `_mkdtemp` or a child of a
   `_mkdtemp` parent.

### D6. Reproducible exactly-once runs (#106, item 6)

All changes are in tests: `integrations/docker-agent/tests/test_exactly_once_da.py`
and `integrations/docker-agent/tests/_support.py`.

**D6.1 Answers without the shared `rng`.** The `match` callable stops
drawing from the session `rng`. It derives its answer from its own
generator:

```python
def match(query):
    r = random.Random("%d:%d:%s" % (seed, epoch[0], query))
    return [fact(x) for x in r.sample(UNIVERSE, r.randint(0, 3))]
```

`epoch[0]` is a counter the main thread bumps before each user turn and each
batch. A `str` seed is hashed deterministically by `random.Random`, so the
answer depends only on (seed, epoch, query), never on thread order. The main
`rng` is then drawn only on the main thread. The F4 guard's reading of
`fake.kinds[-1]` (`:176`) is racy for the same reason. `FakeCT.match_wisdom`
(`_support.py:120-128` [V]) passes the call's `kind` to the callable instead,
when the callable accepts a `kind` keyword. Existing one-argument callables
keep working.

**Coverage check (plan Step M).** Today each `match` call draws fresh facts,
so two calls with the same query in one batch can get different answers.
After D6.1, repeated queries in one epoch always get the same facts. That
could make a vacuity guard stop firing: the flag share, `from_recall`,
`from_brief`, or `flag_facts & delivered` (Testing item 8). Step M runs the
CI seed set (defined under D6.3; on today's tree, which has no D6.2, its
session seeds `0-39` only) before and after D6.1 and records, per guard,
how many sessions satisfy it. Each guard must still fire on the CI seed set. If one no longer
does, the key gets one more deterministic part: the calling thread's
position in its batch, assigned on the main thread when the batch is built.
That varies answers inside an epoch without depending on thread order. The
counts go in the PR body.

**D6.2 A seeded cooperative scheduler.** A test-only `SeededScheduler` in
`_support.py` makes thread interleaving a function of the seed:

- The test patches `da.locked` (`ct_wisdom_da.py:298`, `locked =
  ct_hook_store.locked` [V]) with a wrapper. Each thread yields a run token
  at thread start, before each outermost lock entry, after each outermost
  lock exit, and at thread end. A nested `locked` entry does not yield, so a
  thread never waits for the token while it holds the real lock.
- **Batch index.** The main thread numbers a batch's threads `0 … n-1`
  when it builds the batch, before any starts. The scheduler knows `n`.
  Thread names and `threading.get_ident()` are never used to identify a
  thread, because they differ between runs.
- **How a batch thread is recognised.** The scheduler keeps a
  `threading.local()`. The thread's target function (the `run(i)` that
  `Host.batch` starts, `test_exactly_once_da.py:93-96` [V]) sets
  `local.batch_index = i` as its first statement, before the start yield,
  and clears it in the same `finally` that yields at thread end. A thread
  is a batch thread only while `local.batch_index` is set.
- **Every other caller passes straight through.** The main thread also
  calls `da.locked`: user-turn handling (`Host.request` calls `da.handle`
  for `before_llm_call` on the main thread, `test_exactly_once_da.py:62-65`
  [V]) locks `session_path` too (`ct_wisdom_da.py:758`, `:774`, `:799`
  [V]). When `local.batch_index` is not set, the wrapper calls the real
  `locked` and returns its context unchanged: no run token, no yield, no
  trace event, no stamp. Without this, the main thread would wait for a
  pick that never comes (no batch is live, or the main thread is not a
  candidate), and the run would end in a `SCHED_STALL` (120 s) watchdog
  stall. The main thread never runs while a batch is live (it is in its
  bounded join loop), so a pass-through call never races a batch thread
  for the real lock.
- **The pick rule (exact replay).** Exactly one batch thread runs at a
  time. A thread is **parked** when it waits at a yield, and **ended**
  when it has passed its end yield. A pick happens only when **every**
  batch thread of the batch is parked or ended: the scheduler waits on a
  condition variable until `parked + ended == n`. A thread that has started
  but not reached its start yield is neither, so the first pick waits for
  it, however long the OS takes to run it. The candidates are the parked
  threads, **sorted by batch index**. The pick is
  `rng.choice(candidates)`, where `rng = random.Random("%d:%d:sched:%d" %
  (seed, sched_seed, batch_no))` is made once per batch and drawn only by
  the scheduler, once per pick. `sched_seed` is the schedule seed (D6.3, D6.4);
  `seed` alone fixes the session's content, `sched_seed` picks one
  interleaving of it. So each candidate list depends only on earlier
  picks, and each pick only on `(seed, sched_seed, batch_no)` and that
  list. OS timing
  can delay a pick, never change it.
- The batch still uses real threads, real file locks and real store
  writes. Only the interleaving is chosen, at the boundaries where the
  at-most-once rules live (Phase A, Phase C, recall dedup).
- **The trace.** Each yield and each pick appends an event
  `(thread, event, lock)`: `thread` is the batch index; `event` is one of
  `start`, `enter`, `exit`, `end`, `pick`; `lock` is the base name of the
  locked path, or `None`. Every `locked` call in the hook locks
  `session_path(wdir, sid)` (`ct_wisdom_da.py:311`, `:960` [V]), so the
  base name comes from the seeded `sid`, while the full path holds the
  per-run temp folder and would never compare equal. A
  `time.monotonic()` stamp is kept **beside** each event, in a separate
  list. The stamps feed the watchdog and the failure dump only. Two traces
  are compared on the `(thread, event, lock)` tuples alone.
- **A progress watchdog, on its own thread.** A waiting thread's wait time
  says nothing on its own: the holder runs until its next lock boundary,
  and a slow stretch of real file-lock and store I/O on `windows-latest`
  (the runner where the flake was seen) is not a bug. So the watchdog
  measures **progress**: the time since the last trace event. Under the
  pick rule only one thread can make progress at a time (the holder, or a
  thread that has not reached its start yield), so this is the holder's
  progress. A `threading.Thread(daemon=True)` started per batch checks it
  every second. When no event has been recorded for `SCHED_STALL = 120` s
  while the batch is live, it sets a `stalled` event and puts the
  scheduler in abort mode: every parked thread is released with an
  exception, and no further pick is made. A thread that ends, normally or
  by an exception, yields at thread end from a `finally`, so a crash
  passes the token on and never looks like a stall.
- **Bounded joins.** The main thread never calls a bare `join()` on a
  batch thread. It loops `join(timeout=1.0)` until the thread has ended,
  checking `stalled` (and that the watchdog thread is alive) each time.
  When `stalled` is set, it stops joining and fails the test with the
  dump. Batch threads are started with `daemon=True`, so a holder that
  hangs inside a real lock or real I/O cannot keep the test process
  alive. Each session builds a fresh `Env()` with its own temp data dir
  (`test_exactly_once_da.py:172` [V]; `_support.py:162-166` [V]), so a
  lock left held by a hung thread cannot block a later session. So a scheduler bug, or a
  hang in the code under test, fails the test within about
  `SCHED_STALL` plus a few seconds, and never hangs CI.
- `SCHED_STALL` is set well above observed CI latency. Step M measures the
  longest gap between two trace events, on all three runners, and checks
  that `SCHED_STALL` is at least 10 times that gap. If it is not,
  `SCHED_STALL` is raised; it is never lowered below 60 s.
- On a stall, the failure dumps the full trace (events with their stamps,
  store state), which batch index holds the token, and which threads are
  parked, ended or neither, so it is diagnosable from the log.

On a failure, the assertion message prints `seed`, the schedule seed,
`batch_no` and the trace tuples. That is enough to replay the run.

**D6.3 Free-running stress test.** One new test,
`test_free_running_batches_exactly_once`, keeps today's free threads (with
D6.1's answers) over **80 sessions**, today's free-running count
(`SESSIONS = 40`, `test_exactly_once_da.py:117` [V], in each of the two
randomized tests): session seeds `0-39` in each of the two session shapes
(the plain randomized session and the target-capable share). It runs on
every CI runner, `windows-latest` included. This is the only test that
runs the batch threads truly at once, so it is the only CI coverage of the
Windows lock path under contention (D6.4, "What the search can and cannot
show"), and its count is never cut to meet the CI budget. Its failure
message prints the seed and each batch's completion order. A failure here
that the scheduled tests cannot reproduce means a race inside an unlocked
section, or one on the Windows lock path. That is a rule 1 candidate bug.
It gets its own issue and is never re-run until green.

**The CI seed set (defined).** Both randomized tests
(`test_randomized_sessions`, `test_no_fact_twice_with_a_target_capable_share`,
`test_exactly_once_da.py:128`, `:142` [V]) run session seeds `0-39`
(`SESSIONS = 40`, `:117` [V]; unchanged), each under schedule seeds
`CI_SCHED_SEEDS = (0, 1)`, a new class attribute. That is 80 scheduled
sessions per test, 160 in all, against 80 sessions today. The free-running
test (above) runs 80 more: session seeds `0-39` in each session shape. This
is the set the D6.1 coverage check and Testing item 8 mean by "the CI seed
set".

**CI budget.** Step M measures the current wall time of
`test_exactly_once_da.py` on each of the three runners (today's tree), and
the new time with the CI seed set (the draft PR's run). The new time must
stay within 4 times the current one on the slowest runner: the scheduled
sessions run their batches one thread at a time, there are twice as many,
and the 80 free-running sessions are kept. If it does not, `CI_SCHED_SEEDS`
drops to `(0,)`, and the D6.1 coverage check is re-run on that smaller set.
The free-running count is never the one cut. If the time is still over
the budget with `(0,)`, Step M stops and reports the times to the owner.
Both times go in the PR body.

**D6.4 The search (plan Step M).** With D6.1 and D6.2 in place, run
`test_no_fact_twice_with_a_target_capable_share` (the test that failed in
#106) for every session seed `0-39` under schedule seeds `0-199`, on the
developer machine (POSIX): 40 × 200 = **8,000 sessions**. CI runs the
small fixed set and Step M the wide one, chosen by **environment
variables**, with no edit to the test file:

- `CT_EO_SCHED_SEEDS`: the schedule seeds, an inclusive range `a-b` (for
  example `0-199`). When it is unset, the test uses `CI_SCHED_SEEDS`.
- `CT_EO_SESSION_SEEDS`: the session seeds, same form, for sharding (for
  example `0-9`). When it is unset, the test uses `range(SESSIONS)`.

The test reads both once, at class setup, and fails at once on a value
that does not parse. CI sets neither. The PR body quotes each shard's
full command line, variables included, so anyone can re-run the search.

- **Budget.** Step M first times 40 sessions under one schedule seed and
  computes the mean session time `t`. The full search costs about
  `8,000 × t` (for example, 0.5 s a session gives about 67 minutes). The
  cap is **2 hours** of wall time. The search may be sharded by session
  seed across processes; each session already has its own temp data dir.
  If `8,000 × t / shards` exceeds the cap, the schedule-seed range is cut
  to fit, never below `0-49`, and the PR body states the size actually
  run.
- `test_randomized_sessions` gets a smaller search, schedule seeds `0-19`
  (800 sessions), inside the same cap.

**What the search can and cannot show.** The scheduler runs one batch
thread at a time and yields only at outermost lock boundaries (D6.2). So
the real lock is never contended, and two unlocked sections never overlap.
The search runs on POSIX, where `_try_lock` takes `fcntl.flock`; on
Windows it takes `msvcrt.locking` instead
(`integrations/docker-agent/hooks/ct_hook_store.py:92-94` [V]), and
`locked` skips its same-file re-check when `fcntl is None` (`:131` [V]).
#106 was seen on `windows-latest`. So a clean search rules out one class
only: **a window that a lock-boundary interleaving opens, on POSIX.** It
says nothing about the Windows lock path, nor about a race that needs two
threads truly at once. Those stay covered only by the free-running test
(D6.3), at today's 80 sessions per CI run, on every runner.

Outcomes:

- No violation found: the PR body records "**no lock-boundary window
  found (POSIX)**", with the search size and the measured `t`, and states
  the two classes the search cannot cover (above). P6 cause 1 (the shared
  `rng`) is fixed by D6.1, so a seed now names one session's content. The
  PR body does not call #106 a test-determinism flake, and the PR does not
  close #106; the owner decides whether it stays open for the Windows and
  true-concurrency classes.
- A violation found: it now replays exactly. Work on D6.1-D6.4 stops.
  The owner decides whether the product fix joins this lane or gets its
  own issue. It touches delivery code under rule 1. The stop applies to
  D6.1-D6.4 only. They are test-only work with their own measurement
  loop and CI budget, so the plan puts them in **their own PR**. D1-D5
  and D6.5 ship in the other PR, and a stop here never holds them.

**Hermes (decided, no D6.1 change).** The review that prompted this
section read `test_exactly_once.py:97-101` as the same shared-`rng`
problem. Checked on disk, it is not:

- That fake (`:91-104` [V]) draws the shared `rng` (`rng.random()`,
  `rng.sample`, `rng.choice`), but it belongs to
  `TestExactlyOnce.test_no_fact_twice_in_current_context` (`:79-146` [V]).
  That test starts no threads and makes no activity call. Its only match
  caller is `on_pre_llm_call`, which calls `match_wisdom` inline on the
  calling (main) thread (`ct_wisdom_live.py:420`, the call at `:461` [V]).
  `_run_prefetch` is never reached there. So every draw is on the main
  thread, in seed order.
- The threaded class, `TestExactlyOnceWithActivity` (`:188` [V]), is where
  `_run_prefetch` runs on worker threads (`_spawn`,
  `ct_wisdom_activity_delivery.py:171-172`, called at `:534` [V]). Both of
  its fakes already use their own per-call generator,
  `random.Random(zlib.crc32("%s|%d" % (text, len(exclude))))` (`:238`,
  `:261` [V]), not the shared `rng`. The tool-call inputs are drawn on the
  main thread before the threads start (`rng_local`, `:358-361`; threads
  at `:363-369` [V]).

So the Hermes test already has D6.1's property: the shared `rng` is drawn
only on the main thread. D6.1 makes **no** change to Hermes. One limit
remains: the per-call key includes `len(exclude)`, which is ledger state,
and the ledger depends on which thread wins each lock. That is P6 cause 2
(lock order), not cause 1. D6.2 handles cause 2 for Docker Agent only in
this lane, because the flake was seen there.

**D6.5 `test_archive` timeouts.** In `integrations/opencode/tests/test_archive.ts`,
each `it` that spawns a child process gets an explicit test timeout as its
third argument: the child's own limit plus `IT_MARGIN = 10_000` ms, a new
constant in the file (`70_000` for the cases at `:238`, `:257` and `:279`
[V], whose children have `60_000`). The child's own timeout then fires
first and reports the real cause. The margin matters because `spawnSync`
blocks the worker, so vitest's test timer cannot fire during the call: a
child that succeeds just under its limit must not then fail the test on
elapsed time. (This rests on how vitest times a test, not a check. The
plan checks it once, with a throwaway `it` that is not kept: a child with
a 2 s limit that sleeps 1.9 s, under a 2 s and then a 2 s + margin test
timeout, and records the result in the PR body.)

**A child with no limit: the `tsc` type-check.**
`it('package.json#files does not disagree with the manifest archive')`
(`:187-196` [V]) runs `spawnSync(PNPM, ['exec', 'tsc', '--noEmit'], …)`
with no `timeout` (`:191` [V]), under the 5 s default. The rule above does
not cover it, because the child has no limit of its own to match. The
decision: the `spawnSync` options gain `timeout: TSC_TIMEOUT`, and the
`it` gets `TSC_TIMEOUT + IT_MARGIN` as its third argument. The value is measured,
not assumed, the same way Step M sets `SCHED_STALL` (D6.2):

- Step M times the `tsc` child (`pnpm exec tsc --noEmit`, with pnpm's
  `shell: true` start-up) under full-suite parallel load, on all three CI
  runners (`windows-latest` included) and on the developer machine.
- `TSC_TIMEOUT` is at least 3 times the slowest time observed, rounded up
  to the next 10 s, and never below `60_000`. It is also capped at the
  `beforeAll` budget (`120_000`): a measured value above that means the
  `tsc` child itself is too slow and needs its own fix, not a bigger
  timeout.
- The measurements and the chosen value go in the PR body. If CI later
  shows a run within a factor of 2 of the limit, the limit is raised, not
  the check dropped.

A real hang still fails within that bound instead of hanging the suite.
`spawnSync` reports a timeout as `status: null` with `error` set, so the
existing `expect(tsc.status, tsc.stderr).toBe(0)` (`:192` [V]) still
fails, and its message gains `tsc.error` so the log says "timed out"
rather than an empty stderr.

A fifth site: `it('pnpm pack carries the same payload …')` (`:198-210`
[V]) runs `tar -tzf` through the file's `run()` helper (`:200` [V]).
`run()` calls `execFileSync` with no `timeout` (`:48-55` [V]), so this
child has no limit of its own, and the `it` has the 5 s default. The fix:

- `run()` gains an optional `timeout` in its `opts`, passed to
  `execFileSync` only when given. Its `beforeAll` callers stay as they are
  (no timeout, under the `beforeAll` 120 s budget).
- The call at `:200` passes `timeout: 60_000`, and the `it` gets
  `60_000 + IT_MARGIN` as its third argument, like the three cases with a
  60 s child. Step M
  times this `tar` child too, under the same load; if 3 times its slowest
  time exceeds 60 s, it gets a measured limit by the `tsc` rule above.

Step 0 still lists every `it` and every `run()` / `execFileSync` /
`spawnSync` call in the file, and the PR body maps each spawning `it` to
its timeout, so the plan does not rely on this list being complete.

### D7. Releases

Claude Code, Docker Agent and Hermes get a version bump and a CHANGELOG
entry (CONTRIBUTING step 7) for D1 and D2. D4 changes shipped code too:
`ct_wisdom_activity.py` in the same three Python hosts, and
`ct-wisdom-core`, which the three TS hosts (DeepSeek, OpenCode, OpenClaw)
import (P4 [V]). Each host that ships the changed code gets a bump and a
CHANGELOG entry for D4. D5 and D6 change tests only. Their integrations get
a bump only if the `policy` job's versions gate requires one for a
test-only change. `docs/ci.md` has no text on a "test-only" change; its
gate table says only "Docs and tests are exempt from the bump"
(`docs/ci.md:47` [V]). The rule itself is code: the `policy` job runs
`tools/ct_ci.py policy` (`.github/workflows/ci.yml:278-284` [V]), whose
`gate_versions` (`tools/ct_ci_policy.py:128` [V]) counts only paths that
are not `is_exempt` (`:155` [V]), and `EXEMPT_PATTERNS` (`:30-39` [V])
covers `integrations/*/tests/**`. Every D5 and D6 file sits under an
`integrations/<id>/tests/` folder, so no bump is expected for them. The
plan confirms this against the policy job itself, by running `python
tools/ct_ci.py policy --base origin/main` on the branch before the PR
opens, not against `docs/ci.md`.

## Testing

Each change is tested in the suite that owns the code, following that
suite's conventions (stdlib `unittest` for Python, vitest for TS).

1. **Shared memo (D1, D2)** — `integrations/hermes/tests/test_ct_wisdom_live.py`,
   with an injected `clock`:
   - `mark_targets_failed` sets `has_target_flags` to `False` and keeps
     `_capability[path] is True`;
   - before the TTL: still `False`, and `has_match_capability` does not
     re-probe (the patched `subprocess.run` is not called);
   - at the TTL: `has_target_flags` returns `None`, and the next
     `has_match_capability` re-probes once;
   - a re-probe after expiry stores a fresh answer with no failed mark;
   - **a read after expiry clears `_capability`:** with `_capability[CT]`
     set and a mark at `t0`, `has_target_flags(CT, clock=t0 + TTL)` returns
     `None`, and then `CT not in _capability` and `CT not in _targets`; the
     patched `subprocess.run` is not called. This is the side effect the new
     docstring names. The existing `test_has_target_flags_is_memo_read_only`
     (`test_ct_wisdom_live.py:225` [V]) still passes, but its name is no
     longer true: it becomes `test_has_target_flags_never_spawns`;
   - **the mark holds `_capability`** (D1, "`mark_targets_failed` holds
     `_capability`"): with `_capability` empty, `mark_targets_failed(CT)`
     leaves `_capability[CT] is True`; with `_capability[CT]` already set,
     it leaves the value as it was. Then `has_match_capability(CT)` does
     not probe (the patched `subprocess.run` is not called), and
     `has_target_flags(CT)` stays `False`;
   - **a probe already running cannot erase a newer mark** (the Hermes
     case): with `_capability` empty, thread B calls `has_match_capability`
     with a patched `subprocess.run` that blocks on an `Event` and then
     returns a `--help` that advertises the flags. While B is blocked, the
     main thread calls `mark_targets_failed(CT)`; then it sets the
     `Event` and joins B (bounded join). After it: `_targets[CT] is
     False`, `targets_failed(CT)` is true, `has_target_flags(CT)` is
     `False`, and B returned `True`;
   - `targets_failed` is true inside the TTL, false at it, and never
     changes the memo;
   - **`recheck_capability`** (D1, "Downgrade to a build with no `wisdom
     match`"), with the patched `subprocess.run` counting spawns: with no
     mark, or a mark at or past the TTL, it returns `False` and does not
     spawn; with a live mark and a not-capable `--help` (exit 2), it
     spawns once, then `_capability[CT] is False`, `_targets[CT] is
     False`, `targets_failed(CT)` is false, and `has_match_capability(CT)`
     answers `False` without a spawn; with a live mark and a capable
     `--help`, the mark and `_capability[CT] is True` are unchanged; a
     timeout or `OSError` leaves the mark unchanged too; **no latch**: a
     second and a third call under the same mark, after a capable answer
     or after a timeout, each spawn once more (a probe that said nothing
     uses nothing up);
   - `has_match_capability` after the `probe_match_help` split: the
     existing probe tests pass unchanged; `probe_match_help` reads and
     writes no memo;
   - `reset_capability_cache` clears the mark;
   - `forget_targets` no longer exists (`hasattr` is false).
2. **`ct.json` marker (D1).**
   - **Claude Code:** in `integrations/claude-code/tests/test_wisdom_cc.py`,
     beside the existing cache tests. The marker-record tests go in
     `CtTargetsTests` (`:525` [V]), replacing the two `drop_ct_targets`
     tests (`:582-596` [V]). The two-store tests go in
     `ActivityTargetsTests` (`:600` [V]).
   - **Docker Agent:** these tests are **new**. Docker Agent has no unit
     tests for `drop_ct_targets` today, and no cache test class (grep [V];
     its `ct.json` reads and writes appear only inside other tests, such as
     `test_hook_events.py:308-371` and `test_fail_closed.py:400` [V]). They
     go in a new file, `integrations/docker-agent/tests/test_ct_cache_da.py`,
     which mirrors the Claude Code cases below against `ct_wisdom_da`.

   Cases, in both hosts:
   - `mark_ct_targets_failed` keeps `at`, `capable` and `brief`, removes
     `targets`, and sets `targets_failed_at`; the raw record has no
     `targets` key;
   - **no matching record** (the D1 decision): with no `ct.json` at all,
     with a record for another `path`, and with a record past
     `CT_CACHE_MAX_AGE` (`= 86400`, `ct_wisdom_cc.py:80` [V]),
     `mark_ct_targets_failed` writes a fresh record;
     `read_ct_cache` then returns `capable: True`, `targets: False`,
     `brief: None`. With the binary removed, nothing is written and it
     does not raise;
   - **the `sig` guard** (D1, "`sig` is the one the flag-form answer was
     settled under"): `sig` captured, then
     the fake binary rewritten with a new size before
     `mark_ct_targets_failed(…, sig)`. Nothing is written, both with no
     `ct.json` and with a matching record under the old `sig`; the file is
     byte-for-byte unchanged. Then `read_ct_cache` returns `None` (the old
     record no longer matches), so the next `find_ct` probes. With the
     same `sig`, the mark is written as in the cases above. With
     `sig=None`, nothing is written, even when a binary is present at the
     path;
   - **the signed steps report the answer's `sig`**:
     `_read_ct_cache_signed` returns the record's `sig` beside the same
     dict `read_ct_cache` returns, and `(None, None, False)` when the
     binary's `sig` no longer matches; its `marked` is true for an
     in-window `targets_failed_at`, false for a stored `targets: false`,
     and false for an expired marker; `_find_ct_signed` returns the record's `sig`
     on a cache hit and the pre-probe `sig` on a probe (the binary
     rewritten inside the patched probe: the returned `sig` is the old
     one); `_activity_targets_signed` returns the `sig` it was given on a
     memo hit, the record's `sig` on a `ct.json` hit, and the pre-probe
     `sig` on a probe. `read_ct_cache`, `find_ct` and `activity_targets`
     still return their old shapes (the existing tests pass unchanged);
   - **`recheck_ct_capability`** (D1, "Downgrade to a build with no
     `wisdom match`"), with the probe patched to count spawns: a record
     with an in-window marker and a not-capable answer: one spawn, then
     the record has `capable: false`, `targets: false` and no
     `targets_failed_at`, and `find_ct` returns `(None,
     "capability_missing")` with no probe; a capable answer, a timeout,
     or an `OSError`: one spawn, `ct.json` byte-for-byte unchanged, and a
     second call spawns once more (no latch); no spawn and no write for a
     record with no marker, a stored `targets: false`, an expired marker,
     a record for another `path`, or a `sig` that differs from the
     record's; a binary rewritten with a new size inside the patched
     probe that answers not-capable: nothing written (the `sig` guard);
     Claude Code only, with less than `PROBE_TIMEOUT` left before
     `deadline`: no spawn;
   - **the hook passes the settled `sig`** (one test per host, through the
     hook). Two swap points, each ending in a flag-form `exit` from the
     patched `match_wisdom`:
     - (a) the binary is replaced **inside** `match_wisdom`;
     - (b) the binary is replaced **between `activity_targets` and
       `match_wisdom`**: the swap is done by a patched
       `_activity_targets_signed` that calls the real one and then
       rewrites the binary with a new size before returning. Run it with
       the answer from each source: from `ct.json` with no probe at all (a
       record with `capable: true`, `targets: true` under the old `sig`),
       and from the memo (`ct.json` holds a brief-only record, so
       `find_ct` probes — a record with no `capable` field is a cache miss:
       `ct_wisdom_cc.py:852-854`, `ct_wisdom_da.py:458-462` [V] — and the
       memo answers `activity_targets`). The old
       record no longer matches the new binary, so this is the "no
       matching record" branch that wrote an unchecked `capable: true`
       before this fix.

     In both, after the hook: `ct.json` holds no `targets_failed_at` and
     no record with the new `sig`, so no `capable: true` is stored for the
     new binary; the breaker has one charge; the next hook (a fresh memo)
     re-discovers and probes the new binary. A control run with no swap
     writes the mark;
   - **a lost mark** (`_atomic_write` patched to raise `OSError`):
     `mark_ct_targets_failed` does not raise, and the next
     `activity_targets` call (a fresh memo) probes exactly once;
   - **`find_ct` with a live memo mark** (`_capability[CT]` set, a mark
     set, `ct.json` holding a brief-only record, so `find_ct` reaches its
     write): the record it writes has `capable: true` and no `targets`
     key; `read_ct_cache` never returns `targets: False` from it;
   - `read_ct_cache` returns `targets: False` inside the TTL, and `None` after
     it, and `None` for a timestamp in the future; a `targets: true` field
     next to an in-window marker still reads `False`;
   - a brief write (`targets=None`) keeps the marker; a probe write with a
     new `targets` drops it;
   - older-CTI form: a merge that copies only `capable`, `brief` and
     `targets` (today's loop, run against the marked record) yields a record
     with no marker and no `targets`, which reads as `targets: None`;
   - a `sig` change drops the whole record, as today;
   - **the two stores disagree** (`activity_targets`, injected clocks, the
     probe patched to count calls): (a) in-process mark expired, `ct.json`
     mark in window: returns `(False, None)`, no probe; (b) in-process mark
     in window, `ct.json` mark expired: returns `(False, None)`, no probe;
     then, with the memo reset (a new hook process), exactly one probe.
3. **The loop is gone (D1)** — one test per Python host, the wrapper case of
   spec 2026-11-28 section 8 turned around: `--help` advertises the flags,
   every flag call exits 1, positional calls succeed, `sig` never changes.
   Over 10 activity hooks inside the TTL:
   - exactly 1 flag call and 1 breaker charge;
   - the breaker never opens;
   - a user-turn match after the 10 hooks is not skipped as
     `breaker_open`;
   - after the TTL (marks aged, below), exactly one re-probe and one flag
     call.

   **Moving time in items 3 and 4.** A clock that a function takes as a
   **default argument** is bound when the function is defined, so
   patching `time.monotonic` or `time.time` does not move it. That holds
   for `has_target_flags`, `targets_failed` and `recheck_capability`
   (`clock=time.monotonic`, D1), for Hermes' `Breaker`
   (`clock=time.monotonic`, `ct_wisdom_live.py:243` [V]; the module's
   `_BREAKER = Breaker()` at `:272` [V]), and for `PersistedBreaker`
   (`clock=time.time`, `integrations/claude-code/hooks/ct_hook_store.py:214`
   [V]), which the hook builds with no clock (`ct_wisdom_cc.py:1026` [V]).
   So these tests **age the state** instead of moving a clock:
   - the TTL: subtract `TARGETS_FAIL_TTL` from `_targets_failed[ct]` under
     `_capability_lock`, and from `targets_failed_at` in `ct.json`; on
     Claude Code and Docker Agent the after-TTL step also starts a fresh
     memo (item 4);
   - `BREAKER_PAUSE`: Hermes subtracts it from `_BREAKER._open_until`;
     Claude Code and Docker Agent rewrite the breaker file's `open_until`
     (read by `_read`, `ct_hook_store.py:220-231` [V]) to a time already
     past.
   - **Both, when the breaker is open.** On Claude Code and Docker Agent,
     Phase A skips as `breaker_open` before Phase B ever reaches
     `activity_targets` (`ct_wisdom_cc.py:1058-1062`, `ct_wisdom_da.py:1055`
     [V]). So a step that ages the TTL while the breaker is open must age
     the breaker file too. Otherwise the hook tests the breaker skip, not
     the TTL. Each such step in items 3 and 4 says which it ages.

   A second case per host, **positional calls fail too** (the D1
   precondition does not hold): `--help` advertises the flags, every flag
   call and every positional call exits 1, `sig` never changes. Expected,
   on all three hosts:
   - hook 1: one flag call, one charge, marked;
   - hooks 2 and 3: one positional call each, one charge each; the breaker
     opens after hook 3 (`BREAKER_FAILS = 3`), as today for a CT whose
     every match fails;
   - each of those positional exits runs the recheck
     (`recheck_capability` on Hermes, `recheck_ct_capability` on Claude
     Code and Docker Agent): one `--help` spawn each, answering "capable,
     flags", so the mark stands and nothing is written;
   - while the breaker is open, no CT call, no probe;
   - after `BREAKER_PAUSE` (the breaker aged, above; the mark still inside
     the TTL): the next hook makes a positional call, not a flag call, and
     its exit runs one more recheck spawn;
   - over the whole run inside the TTL: exactly one flag call; re-probes:
     exactly one per positional exit (three here), and no other.

   A third case per host, **an in-place downgrade to a build with no
   `wisdom match`** (D1, "Downgrade to a build with no `wisdom match`"):
   the first probe answers "capable, flags"; then, with `sig` unchanged,
   `wisdom match --help` exits 2 and every match call exits 1. Expected,
   on all three hosts: hook (or prefetch) 1 makes one flag call (one
   charge, marked); hook 2 makes one positional call (one charge) and one
   recheck spawn, which stores the not-capable answer (Hermes:
   `_capability[ct] is False` and no mark; Claude Code and Docker Agent:
   `capable: false`, `targets: false` and no `targets_failed_at` in
   `ct.json`); hooks 3 to 10 make no CT call and no spawn and skip as
   `capability_missing` with no charge. In all: two charges, the breaker
   never opens, two `--help` spawns. No step waits for the TTL.

   **Hermes: the recheck runs after the query is settled** (D1, "Call
   sites"). In prefetch 2 of the third case, the recheck's patched
   `--help` blocks on an `Event`. The transform returns, and records the
   class `exit` (not a budget miss), while the `Event` is still unset.
   Then the test sets the `Event`, joins the prefetch thread with a
   bounded join, and checks `_capability[ct] is False`.

   **What the Docker Agent hook tests cover.** They replace
   `ct_wisdom_live` with `FakeCT` (`integrations/docker-agent/tests/_support.py:100-130`
   [V]), whose `mark_targets_failed` only sets `flags = False`, whose
   `targets_failed` only reads that state, and whose `probe_match_help`
   answers from the fake's own capability and flag state and counts as a
   probe (item 4), with no clock and no expiry. So on Docker Agent, items 3 and 4 check the real
   `ct.json` marker beside a **fake** memo. The real memo code
   (`has_target_flags` expiry, the mark holding `_capability`) is tested
   only in item 1, on the Hermes copy. That is enough because
   `ct_wisdom_live.py` is byte-identical across the three hosts under the
   parity gate (item 5). "One test per host" in items 3 and 4 therefore
   means three checks of each host's call sites and `ct.json`, not three
   independent checks of the shared memo.
4. **Downgrade still works, and every old reference moved (D1, D2).**
   The existing in-place downgrade tests do **not** stay green as they
   are. D1 changes what follows a flag-call exit on purpose: inside the
   TTL there is no re-probe, the memo holds `_targets[ct] is False`
   instead of popping the path, and `read_ct_cache` returns
   `targets: False` instead of `None`. Each test below is rewritten to the
   new expected values. None is weakened or deleted: each keeps its
   breaker-charge assertion and its "the call after the failure still
   delivers" assertion.

   **"After the TTL" in these tests.** The hosts call `has_target_flags`
   with its default clock, which is bound when the function is defined,
   so patching `time.monotonic` does not move it (item 3, "Moving time").
   `read_ct_cache` is different: it reads `time.time()` at call time
   (`ct_wisdom_cc.py:742` [V]), so a patch would move it. These tests
   still use one technique for both stores, the ageing of item 3:
   subtract `TARGETS_FAIL_TTL` from `_targets_failed[ct]` under
   `_capability_lock`, and from `targets_failed_at` in `ct.json`. On
   Claude Code and Docker Agent each hook is its own process (D1, "Which
   store answers"), so the after-TTL step also starts a fresh memo
   (`reset_capability_cache`, or the fake's `flags = None`).

   - `integrations/claude-code/tests/test_activity_delivery_cc.py`,
     `TargetFlagTests` (`:603` [V]):
     - `test_exit_on_a_flag_call_drops_targets_forgets_and_reprobes`
       (`:677-706` [V]), renamed `…_marks_targets_failed_and_goes_positional`.
       After the exit: one charge (`:688`, kept); `cache()["targets"] is
       False` (was `assertIsNone`, `:690`); `capable` still `True`
       (`:691`, kept); `_targets[self.ct] is False` (was `assertNotIn`,
       `:692-693`). The next batch: **no** re-probe (the probe count stays
       `probes_before`, was `+ 1` at `:701-702`), the match is positional
       (`calls[-1][4]` and `[5]` are `None`, was `"path"` and the root at
       `:705-706`), and `ct-fact:b1` is still delivered (`:695-696`,
       kept). Then, after the TTL: exactly one re-probe, the
       `["probe", "match"]` tail (`:703`), `cache()["targets"] is True`
       (`:704`) and `kind` `"path"` again.
     - `test_reaction_consumes_a_reported_true_form` (`:752-765` [V]):
       `cache()["targets"] is False` (was `assertIsNone`, `:763`) and
       `_targets.get(self.ct) is False` (was `assertNotIn`, `:765`). The
       charge assertion (`:762`) is kept.
     - The class docstring (`:604-608`) and `seed()`'s docstring (`:619`)
       stop saying "drops ct.json targets", "forgets" and
       `forget_targets`; they name the mark.
   - `integrations/docker-agent/tests/test_fail_closed.py`:
     - `test_exit_on_a_flag_call_drops_targets_forgets_and_reprobes`
       (`:432-456` [V]), renamed as above. After the exit:
       `cache()["targets"] is False` (was `assertIsNone`, `:445`);
       `fake.failed == [FakeCT.PATH]` (was `fake.forgotten`, `:447`);
       `fake.flags is False` (was `assertIsNone`, `:448`). The recovery
       call (`:450-454`) is positional, as today, but now because the mark
       says so: **no** new probe (was `assertGreater` on the probe count,
       `:455-456`; now equal). Then, after the TTL with a fresh fake memo:
       exactly one probe.
     - `test_reaction_consumes_a_reported_true_form` (`:485-500` [V]):
       `cache()["targets"] is False` (was `assertIsNone`, `:499`);
       `fake.failed == [FakeCT.PATH]` (was `fake.forgotten`, `:500`).
     - `test_reaction_consumes_a_reported_false_form` (`:458-483` [V]):
       `fake.failed == []` (was `fake.forgotten`, `:482`); the rest kept.
   - `integrations/hermes/tests/test_ct_wisdom_activity.py`:
     - `test_exit_on_a_flag_call_forgets_and_reprobes` (`:2433-2472` [V]),
       renamed `…_marks_and_stays_positional`. After the exit:
       `_targets[FAKE_CT] is False` (was `assertNotIn`, `:2458-2459`);
       `len(probes) == 1` (`:2460`, kept). The second prefetch: **no**
       re-probe, `len(probes)` stays 1 (was 2, `:2463-2465`), and
       `calls[1]["kind"]` and `["cwd"]` are `None` (was `"path"` and the
       root, `:2466-2468`). Then, after the TTL: the third prefetch's
       `has_target_flags` forgets and returns `None`, so it is positional;
       the fourth re-probes exactly once (`len(probes) == 2`) and is
       flag-form again (`kind` `"path"`).
     - `test_exit_after_positional_fallback_keeps_the_memos`
       (`:2474-2495` [V]): its last step, "a true flag call's exit still
       forgets", asserts `_targets.get(FAKE_CT) is False` (was
       `assertNotIn`, `:2493-2495`).
     - `test_reaction_consumes_a_reported_true_form` (`:2511-2519` [V]):
       `_targets.get(FAKE_CT) is False` (was `assertNotIn`, `:2519`).
   - The downgrade itself (D1, "Downgrade case"): one new test per host,
     `test_downgrade_after_the_ttl_stores_no_flags`. It runs the first
     test's steps up to the TTL, but the after-TTL re-probe answers
     "no flags". Expected: one flag call and one charge in all; the
     after-TTL call is positional; on Claude Code and Docker Agent the
     record then has `targets: false` and no `targets_failed_at`; on
     Hermes `_targets[ct] is False` and `ct not in _targets_failed`.

   These references to `forget_targets` / `drop_ct_targets` also move to
   the new names:
   - `integrations/hermes/tests/test_ct_wisdom_live.py:246-252`
     (`test_forget_targets_pops_both` becomes a `_forget_probe_locked` /
     expiry test under item 1);
   - `integrations/docker-agent/tests/_support.py:74`, `:105-108`,
     `:144-159`: the fake, the install **and the restore from `saved`**
     all switch to `mark_targets_failed`, so a later test never sees a
     leftover fake. The fake's list `forgotten` becomes `failed`, and the
     fake `mark_targets_failed(path)` sets `self.flags = False` (today's
     fake sets `None`, `:107-108` [V]), the way the real mark does. The
     same tuple also gains a fake **`targets_failed`**, installed and
     restored beside it (`saved` at `:141-143`, the restore at `:156-159`
     [V]). Without it, D1's `find_ct` would call the real
     `ct_wisdom_live.targets_failed`, which reads the real, empty memo
     and returns false, so a `find_ct` write after a fake mark would
     store `targets: false`: the fault D1 closes, unseen by the tests.
     The fake returns `path in self.failed and self.flags is False`, so
     a fresh fake memo (`flags = None`, the after-TTL step) reads as "no
     live mark". The tuple gains a fake **`probe_match_help`** too, for
     the same reason: without it, `recheck_ct_capability` would spawn the
     real `--help` of `FakeCT.PATH`;
   - `integrations/docker-agent/tests/test_fail_closed.py:447`, `:482`,
     `:500` (`fake.forgotten` assertions);
   - `integrations/claude-code/tests/test_activity_delivery_cc.py:619`;
   - `integrations/claude-code/tests/test_wisdom_cc.py:528`, `:582-596`.

   The signed steps (D1, "`sig` is the one the flag-form answer was
   settled under") move one more pair:
   `integrations/docker-agent/tests/test_activity.py:397` and `:405` patch
   `da.find_ct` on the activity path [V]. The activity hook now calls
   `_find_ct_signed`, so a patch of `find_ct` there would
   no longer take effect and the test would pass without testing
   anything. Both patch `_find_ct_signed` instead, with
   `(None, "capability_missing", None)` and `("/fake/ct", None, None)`.
   The `test_review2.py:155`, `:172` patches [V] stay: they patch
   `find_ct` on the user-turn path, which still calls it.
   After the change, a grep for `forget_targets` and `drop_ct_targets`
   over `integrations/` and `tests/` finds only CHANGELOG lines. That grep
   cannot find the behaviour tests listed first, so the plan also runs
   all three hosts' suites **before** the D1 code change with the rewritten
   tests in place and records which fail. Every test in the list above
   must fail there (it pins the new behaviour), and no other test may
   fail. A test outside the list that turns red after D1 is a missed
   reference: it is added to this list with its new expected value, never
   loosened.
5. **Parity (D2, D4)** — `tests/tools/test_shared_script_parity.py` passes
   unchanged.
6. **`--path=` value (D4)** — the equality assertion on every path vector,
   in both shared suites, with no exemptions. It passes on the current 290
   vectors before and after the code change. The new vector (291 in all)
   fails all six vector suites (D4, "Six suites read the vector file")
   before the change and passes them after it; the plan records both runs,
   suite by suite.
   The whitespace-only unit test returns `''` in both languages. The
   generated-file check (`test_vector_file_is_generated`) passes after
   regeneration. Parity (item 5) passes with the three `ct_wisdom_activity.py`
   copies byte-identical.
7. **Harness (D5)** — `scoping.sh` is opt-in (`CT_E2E_REAL_CT`). The PR
   records one run against a real `ct`, with the CT build. Each fix also
   gets a direct check in the PR body:
   - the leak grep pointed at a missing directory prints grep's error;
   - a planted hit plus one unreadable input (rc 2 with a match) prints
     both grep's error and the hit;
   - with no `s*.out` / `s*.err` file in `$OUT`, scenario 7 prints the
     "no captured hook stdout/stderr" FAIL, not a grep error;
   - the real run's log shows the `.out` count and the `.err` count, each
     above zero;
   - `delivered_marker` on a large `additionalContext` (over 64 KiB, the
     marker on the first line) passes 50 times in a row under `pipefail`;
   - an injected unbound variable after `$WORK` exists prints the kept path
     once;
   - `fixture_count db "x; drop"` returns 2 without running `sqlite3`;
   - `fixture_count` on a missing table returns 2 with its own message and
     no "integer expression expected" error.
   `TestMatchKindCwd` passes, and no `ct-live-*` folder is left in the temp
   directory after the class runs.
8. **Exactly-once (D6)** — `test_exactly_once_da.py`:
   - **main-thread pass-through** (D6.2): a `da.locked` call from a thread
     with no `batch_index` set (the main thread, with and without a batch
     object built) enters the real lock without waiting on the scheduler,
     adds no trace event, and takes no run token; a full session's user-turn requests run with no watchdog
     stall;
   - **determinism self-test:** running the same `(seed, sched_seed)`
     twice gives equal traces, compared on the `(thread, event, lock)`
     tuples only (never the stamps), and the same `kinds` counter;
   - **determinism under injected delay** (the D6.2 pick rule): the same
     `(seed, sched_seed)` run three times, the second and third with a
     random sleep of 0-50 ms injected in each batch thread before its start
     yield. The sleeps come from an unseeded `random.Random()`, so the
     timing differs on purpose between runs. All three traces (tuples)
     and `kinds` counters are equal. A scheduler that picked among
     whichever threads happened to be waiting would fail this;
   - the existing vacuity guards stay (`from_brief`, `from_recall`, the
     flag share, `flag_facts & delivered`), and each still fires on the CI
     seed set (D6.3) after D6.1 (the D6.1 coverage check; counts in the PR
     body);
   - the watchdog: a holder that sleeps past a stubbed `SCHED_STALL`
     between two yields fails with the trace; a holder that is slow but
     keeps yielding, with total time above `SCHED_STALL`, does not fail;
     a thread that raises passes the token on;
   - **a holder that never returns** (it blocks on an `Event` that is never
     set, while holding the real lock): with a stubbed `SCHED_STALL` of
     2 s, the test fails with the dump within a bounded time (asserted
     under 10 s) and does not hang; the watchdog ran on its own thread and
     the main thread's joins were bounded;
   - the CI wall-time budget (D6.3) holds; both times go in the PR body;
   - the free-running test passes its 80 sessions on every runner,
     `windows-latest` included;
   - the Step M search result goes in the PR body, worded as D6.4
     "Outcomes" requires ("no lock-boundary window found (POSIX)", with
     the two classes it cannot cover).
   CI must pass on all three runners, including `windows-latest`.
9. **`test_archive` (D6.5)** — the opencode suite passes under full-suite
   parallel load three times in a row on the developer machine, and in CI.
   All five spawning `it` cases (`:187`, `:198`, `:238`, `:257`, `:279`)
   carry an explicit third argument: `60_000 + IT_MARGIN` for the three
   60 s children and for `tar` (unless Step M measured otherwise),
   `TSC_TIMEOUT + IT_MARGIN` for `tsc`. Each `it`'s value is its child's
   limit plus `IT_MARGIN`, never equal to it. The PR body records the
   throwaway margin check (D6.5).
   The PR body's map shows each one, with Step M's measured times and the
   3× check (D6.5).
10. **Full suites.** Python: the repo's pytest run over `tests/` and the
    Claude Code, Docker Agent and Hermes suites (two of them read the
    vector file, D4). TS: vitest for `ct-wisdom-core`, opencode, openclaw
    and deepseek: all three TS hosts send `activityQuery` (P4), and
    opencode and openclaw read the vector file (D4). Read real output, and
    quote the counts in the PR. The PR body's "fails before / passes
    after" record for the new vector lists all six vector suites (D4).

## Out of scope / Open questions for Kurt

**Q1. TypeScript hosts and the flag-failure marker (needs approval: a
departure from spec 2026-11-28's "one rule on six hosts").**
DeepSeek, OpenCode and OpenClaw can loop the same way inside one process:
a flag-form `timeout_or_exit` resets the probe, the re-probe says "flags",
and the next flag call fails again (spec 2026-11-30, Rule 3). This lane
fixes the three Python hosts only.
*Recommendation:* approve the split, and open a follow-up issue for the TS
hosts with the same TTL. Why: each TS adapter stores its probe state
differently (`probedPath`, a `capable` latch, `capabilityAbsent`), and
DeepSeek resets on any `timeout_or_exit` by host plan. That is three
separate designs, which would double this "small batch". The Python hosts
are where the issue's evidence (T9, T10) comes from.

**Q2. The TTL value (my call, flagged for your read).** I chose 3600 s
(D1). A shorter TTL (300 s, like `CT_MISS_TTL`) gives back scoping sooner
after a transient failure, but costs up to twelve failed calls an hour on a
persistent one. Override if you prefer the other trade.

**What one mark turns off.** The mark is keyed by the `ct` path only: the
memo by `ct_path` (D1), and `ct.json` holds one record per data dir
(`wdir` is `<data dir>/wisdom`, the file `wdir/ct.json`,
`ct_wisdom_cc.py:700-701`, `:916-917` [V]). So one flag exit turns off
**all three flag forms** (one per target kind, `--path=` among them) for the
hour, even when the cause was specific to one root or one kind. On
Claude Code and Docker Agent that covers every hook that shares the data
dir. On Hermes the memo lives in the gateway process, so it covers
**every session** in that process. During the hour those calls are
positional: unscoped, still delivered. A per-root or per-kind key was not
chosen: one failed flag call already shows the binary may not handle the
flags, and a finer key would pay one more failed call and charge for each
new root or kind. This is my inference from the keying, not a reproduced
run. Weigh it with the TTL.

**Q3. Untrimmed `--path=` values (needs approval: a departure from spec
2026-11-28's frozen target strings).** D4 sends a path target exactly as
the builder computed it, so a target with edge whitespace is no longer
trimmed into another path. No existing vector changes.
*Recommendation:* approve. The frozen form sends a path the agent never
touched, which INTENT rule 9 forbids. The other fix, rejecting such targets
in the builder, drops a real action and touches the shared builder
contract (Approach row 4).
Why the builder's own trim of the **argument** (`activity.ts:130`,
`ct_wisdom_activity.py:107` [V]; P4) stays while the query trim goes: the
query trim cuts whitespace that the resolved target really holds, after
resolution, while the argument trim acts on the agent's raw text before
resolution and changes no inner path component; it differs from rule 9
only for a file whose own name begins or ends with whitespace, which this
lane accepts as a known residual because removing it changes the frozen
target contract (`a.query`, `a.line`, the dedup key; Out of scope, first
bullet), so it is left to a target-contract follow-up.

**Q4. The fieldless recheck (needs your ruling before a plan is written:
a departure from INTENT.md rule 4).** A flag-failure mark alone would hide
a same-`sig` downgrade to a build with no `wisdom match`: the mark keeps
`capable: true`, so nothing re-probes until the TTL ends. On Claude Code
and Docker Agent that would cost, worst case, about 36 charged calls in
the hour: up to 3 per pause window (`BREAKER_FAILS`), then 300 s with no
CT call, and `PersistedBreaker` resets its count after each pause
(`is_open`, `ct_hook_store.py:239-246` [V]), so up to 12 windows. Today
the same case costs one charge.

*The design in this spec* (D1, "Downgrade to a build with no `wisdom
match`"): on each positional `exit` while a mark is in window, re-probe
`--help`; on a not-capable answer, store not-capable (Hermes: the memo;
Claude Code and Docker Agent: `capable: false` in `ct.json`, under the
settled `sig`). A capable answer, a timeout or a spawn failure writes
nothing, so the mark survives. No new `ct.json` field and no "once per
mark" bookkeeping: the breaker bounds the probes, because each one follows
a charged call. The same rule runs on all three hosts.

What it costs, and why that is a rule 4 departure (Alignment, "Departure
from INTENT.md rule 4"):
- the downgrade: two charges and two `--help` spawns, against one charge
  today; the breaker does not open from it;
- a CT whose positional calls fail while `--help` still says capable: one
  extra `--help` (up to 3 s) per charged positional exit until the TTL
  ends. That is 3 per pause window when the failures come in a row (about
  36 in the hour), or one per failed call when they alternate with
  successes. On Claude Code and Docker Agent the hook waits for it; on
  Hermes no turn waits (it runs after the query is settled).

*Rejected:* (a) accepting the 36-charge cost on Claude Code and Docker
Agent (the earlier draft's recommendation): it is worse than the probes,
and it splits the hosts. (b) A "once per mark" latch: across processes it
needs a new `ct.json` field carried through D1's merge rules, which Q1's
TS follow-up would also have to match; in-process, a latch spent by a probe
that timed out would leave the downgrade charging for the rest of the
hour.
*Recommendation:* approve the fieldless recheck and its cost. Testing item
3 (second and third cases) pins both numbers.

**Out of scope:**

- Any change to the target strings the builder computes, or to the 290
  existing vectors (item 4 changes only the sent value for path targets
  with edge whitespace, and adds one vector).
- The trim on run and search queries (D4 keeps it).
- The Hermes exactly-once test's scheduling (D6.2 is Docker Agent only).
  Its fakes already draw no shared `rng` off the main thread, so D6.1
  needs no Hermes change (D6, "Hermes"). Its remaining lock-order
  dependence (P6 cause 2) is left for a follow-up if a Hermes flake is
  ever seen.
- A product fix for an exactly-once window, if the D6.4 search finds one
  (owner decides the lane).
- `TestVerbose`'s own `tempfile.mkdtemp()` (`test_ct_wisdom_live.py:798` [V]):
  outside the class the issue names.
