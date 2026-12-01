# Activity targets: hardening batch (flag-failure backoff, probe-forget naming, readability, harness nits, the exactly-once flake) — design

**Date:** 2026-12-01
**Status:** Draft
**Branch:** spec/108-activity-targets-hardening
**Priority:** normal
**Issue:** #108 (carries #106)

Evidence marks: `[V]` = read on disk in this worktree at `f2ac3d2` (branch
base, `origin/main`). Every file:line below was re-read for this draft. The
plan's Step 0 re-verifies each one before code is written.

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
    `ct_wisdom_cc.py:1022`, `ct_wisdom_da.py:1031` [V]). The only work the
    trim does for a path is to turn a whitespace-only target (a folder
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
(`integrations/hermes/tests/test_exactly_once.py`, `threading.Thread` [V]).

**The opencode `test_archive` timeout.** `integrations/opencode/vitest.config.ts`
sets no `testTimeout` (grep [V]), so each `it` has vitest's 5 s default.
`beforeAll` has 120 s (`integrations/opencode/tests/test_archive.ts:134` [V]). Several `it` cases
spawn child processes with their own 60 s limit (`:249`, `:266`, `:284` [V])
but run under the 5 s test limit. One more (`:198-210` [V]) spawns `tar`
through `run()`, which sets no child timeout at all (`:48-55` [V]). Under
full-suite parallel load, a child
that takes longer than 5 s fails the test. In isolation it passes.

## Alignment with INTENT.md

- **Rule 4 (failing quietly beats failing the session).** Item 1 is a rule 4
  fix. Rule 4 says a CT that keeps failing "may cost the session a short
  wait only a few times; after that it goes quiet until something changes."
  Today a flag path that keeps failing opens the shared breaker every five
  minutes and silences user-turn delivery too. After item 1, it costs one
  failed call per hour, and the breaker never opens from this cause alone.
  This bound has two conditions. First, the `ct.json` marker write must
  land. Each lost write (a concurrent hook's write in between, or a failed
  file write) costs one more probe, flag call and charge, and the breaker
  opens from this cause only if two marks in a row are lost (D1, "When the
  marker write is lost"). Second, the positional form must succeed. If positional calls fail too,
  CT itself is failing, and the breaker behaves as it does today for that
  failure: it opens after three charges in a row (D1, "Call sites"). A
  changed binary (`sig`) re-probes at once: "until something changes".
- **Rule 1 (a fact appears at most once).** Item 6 makes the randomized
  exactly-once test reproducible per seed, as CONTRIBUTING step 4 requires
  ("exactly-once delivery across randomized sessions"). It also adds a way to
  search for a real window instead of re-running until green.
- **Rule 9 (send CT only what the agent actually did).** Rule 9 says "A query
  names only the target of an action the agent really took"
  (`INTENT.md:220-221` [V]). Item 4 stops trimming the `--path=` value, so
  it is exactly the target the builder computed, and pins that with an
  equality check on every path vector, with no exceptions. On the 290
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
| 1 | Flag-call loop | A time-limited **"flags failed" marker**: after a flag-form `exit`, record a timestamp (`targets_failed_at`) that reads as "no flags". Honour it for `TARGETS_FAIL_TTL = 3600` s, then re-probe. Python hosts. | (a) Drop and re-probe (today): the loop. (b) Stay positional for the record's whole life (up to 24 h): a single transient exit costs a day of unscoped matching. (c) Rate-limit the probe only: the probe is cheap; the failed call and its breaker charge are the cost. (d) Stop charging the breaker for a flag-form exit: a real CT failure must still count (rule 4's pause). |
| 2 | `forget_targets` name | **Remove it from the public interface.** Item 1 leaves no production caller. Its body becomes the private `_forget_probe_locked`, whose name and docstring say it drops the whole probe answer. | Rename to `forget_probe` and keep it public: a public function with no caller. Split into `forget_targets` (targets only) + `forget_capability`: a targets-only forget is a trap, because `has_match_capability` never re-probes while `_capability` holds, so the host would stay positional for the process's life. |
| 3 | `match.ts` readability | **No code change.** PR #110's `sentFlagForm` is the named boolean the issue asks for. Close the bullet as done. | A second local `useFlagForm`: two names for one value. Renaming `sentFlagForm`: it is returned to three adapters; churn for no gain. |
| 4 | `--path=` value | **Stop trimming path queries** (reviewer option b). For read/write/edit, `activityQuery` / `query_for` send the target the builder computed, unchanged; a whitespace-only target still yields `''`, so nothing is sent. Pin it: for **every** path vector, the sent value equals the raw target, no exceptions. One new vector covers the edge. | (a) Reject a relative target with edge whitespace in the builder, so nothing is sent: rule-9-safe, but it drops an action the agent really took, and it changes the target contract (`a.query`, `a.line`, the dedup key) in the builder, which the vectors and three hosts share. (b) is narrower: one function per language, the target unchanged. Keep the trim and pin it as a known limit (the earlier draft): it sends a path the agent never touched (rule 9). A runtime assertion: a hook must never throw (CONTRIBUTING rule 5). |
| 5 | Harness nits | Minimal, local fixes, specified line by line below. | Rewriting `scoping.sh`. |
| 6 | #106 flake | **Make each seed replay exactly**: draw fact answers without the shared `rng`, and run each batch's threads under a seeded cooperative scheduler. Keep one free-running stress test. Use the scheduler to search for a real window. | Shrink the concurrency window (fewer threads): hides the race, still not reproducible. Retry-on-fail: masks a possible rule 1 bug. Run batches sequentially: loses the concurrency the test exists to check. |
| 6b | `test_archive` 5 s | Give each `it` that spawns a child an explicit timeout equal to the child's own limit. | Raising `testTimeout` for the whole suite: hides slow tests elsewhere. |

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


def mark_targets_failed(ct_path, clock=time.monotonic):
    """A flag-form call to `ct_path` exited non-zero: use the positional form
    for TARGETS_FAIL_TTL seconds. Keeps the capability answer (positional
    matching still works); after the TTL, has_target_flags() forgets the
    whole probe answer so the next capability check re-probes."""
    with _capability_lock:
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

**`has_match_capability` gets one line.** Where it stores a fresh probe
answer (`ct_wisdom_live.py:121-125` [V], the `if ct_path not in
_capability:` block that writes `_targets[ct_path]`), it also pops
`_targets_failed[ct_path]`, under the same lock. This keeps one invariant:
**a failed mark exists only while `_targets[ct_path]` is the `False` that
`mark_targets_failed` wrote.** Without it, the memo could disagree with
itself in the Claude Code and Docker Agent processes:

- `activity_targets` can take its answer from `ct.json` without probing
  (`ct_wisdom_cc.py:893-895`, `ct_wisdom_da.py:493-495` [V]). So
  `_capability` can be empty when a hook calls `mark_targets_failed`.
- A probe later in that process would then find `path not in _capability`,
  write `_targets[path] = True`, and leave the failed mark behind
  (`ct_wisdom_live.py:121-125` [V]). `targets_failed` would say "failed"
  while `has_target_flags` says "flags".

No path reaches this today after a flag failure, because the hook returns
`_act_skip`. It is a latent fault in shared code, so it is closed here.
A fresh probe answer always wins over a mark: that is the same rule as the
`ct.json` side, where a write with a new `targets` value drops the marker.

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
`ct_wisdom_live.targets_failed(path)` is true. `targets_failed` is read
**after** `has_match_capability`, so a probe in the same call has already
popped the mark, and its fresh answer is written as today. With
`targets=None`, the `ct.json` merge carries the marker over (next bullet
list).

**`ct.json` marker** (Claude Code `ct_wisdom_cc.py`, Docker Agent
`ct_wisdom_da.py`; the two hook files are not under the parity gate, so the
same edit is made in each):

- `drop_ct_targets` (`ct_wisdom_cc.py:787-813`, `ct_wisdom_da.py:422` [V]) is
  replaced by `mark_ct_targets_failed(wdir, view, path)`. It never returns
  early for want of a record. **Decision: when no record matches, it writes
  a fresh one.** It goes through `write_ct_cache`, with a new keyword
  `targets_failed_at`:
  `write_ct_cache(wdir, view, path, capable=True, targets_failed_at=time.time())`.
  - **A matching record** (same `path`, `sig` and `view`, unexpired) is
    merged, as for any write: `at` and `brief` are kept, and `capable`
    stays `true`. The `targets` field is **not** carried over, and
    `targets_failed_at` is set.
  - **No matching record** (no file; a record for another `path`, `sig` or
    `view`; or one past `CT_CACHE_MAX_AGE`) is replaced by a fresh one:
    `path`, the current `sig`, `at` = now, `view`, `capable: true`,
    `targets_failed_at`. `capable: true` is safe: a flag-form call is only
    made after the hook found `ct` capable in this process. No `brief`
    field, so the next SessionStart probes the brief, as it does for any
    new record. Replacing a record for another view is what any
    `write_ct_cache` call already does (one record per workspace,
    `ct_wisdom_cc.py:755-784` [V]).
  - **The binary is gone** (`_file_sig` is `None`): nothing is written, as
    for any `write_ct_cache` call. Discovery runs again anyway.
  - The `sig` is the current one. A binary replaced in the moment between
    the failed call and the mark is marked under its new `sig`. The cost
    is at most one hour of positional matching, the same as a transient
    failure.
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

  A lost mark costs exactly what the loop costs today, once: the next hook
  finds no answer, probes, makes one flag call, pays one charge, and marks
  again. The in-process mark still covers the rest of the hook that made
  it. So the bound "one failed flag call per hour" **holds only when the
  marker write lands**. Each lost write adds one probe, one flag call and
  one charge. The breaker opens from this cause only if marks are lost
  **twice in a row**: three flag charges with no positional success
  between them. `mark_ct_targets_failed`'s docstring says this, in place
  of the "healed by the next probe write" bounds of today's
  `drop_ct_targets`. Testing item 3's loop test runs the hooks one after
  another, so it cannot show a lost write; Testing item 2 covers it
  directly.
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
  The same probe pops any in-process mark (`has_match_capability`, above),
  so the memo never holds a mark beside a fresh probe answer.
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
| Claude Code `ct_wisdom_cc.py:1106-1112` | `drop_ct_targets` + `forget_targets` + one charge | `mark_ct_targets_failed` + `mark_targets_failed` + one charge |
| Docker Agent `ct_wisdom_da.py:1090-1097` | same | same as Claude Code |
| Hermes `ct_wisdom_activity_delivery.py:338-339` | `forget_targets` (charge via `outcome = "failure"`) | `mark_targets_failed` (charge unchanged) |

Every other failure class keeps its path. The failing flag call is still
charged once.

**Precondition: the positional form works.** The claim "the breaker never
opens from this cause alone" holds only when the marker write lands (see
"When the marker write is lost" above) and the positional calls that
follow succeed. Each one calls `record_success`, which resets the
consecutive count (`ct_wisdom_live.py:267-269` [V]), so three charges in a
row cannot come from the flag failure. If the positional calls also exit
non-zero, CT itself is failing. Each such call is charged as today
(`_after_ct_failure`, `ct_wisdom_cc.py:974-976` [V]; Hermes `outcome =
"failure"`, `ct_wisdom_activity_delivery.py:333-334` [V]). One flag charge
plus two positional charges reach `BREAKER_FAILS = 3`, and the breaker
opens, as it does today for a CT whose every match fails. That is rule 4's
intended pause, not a loop. The marker still holds through the pause, so
the hooks after it stay positional: no extra probe and no extra flag call
inside the TTL.

**Downgrade case (spec 2026-11-28 6.1) still holds.** A `ct` replaced by a
build without the flags fails one flag call, is marked, and goes
positional. After the TTL, the re-probe finds no flags and stores
`targets: false` without a mark. Cost: one charge, as today.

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
  the monkeypatch that installs it **and restores it** from `saved`;
- `integrations/docker-agent/tests/test_fail_closed.py:447`, `:482`,
  `:500`, which assert on `fake.forgotten`;
- `integrations/claude-code/tests/test_activity_delivery_cc.py:619`;
- `integrations/claude-code/tests/test_wisdom_cc.py:528`, `:582-596`
  (`drop_ct_targets` tests).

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
(`tests/tools/test_activity_target_vectors.py:47` [V]). In the assertion
below, `a` is **not** the vector. It is the `Activity` the builder returns
for the vector (`a = built[0]`, `:184` [V]). `a.query` is the raw
root-relative target the builder computed (`activity.ts:1032` [V]).
`query_for(a)` / `activityQuery(a)` is the processed value that `--path=`
sends. The existing check compares the processed value with the vector's
`expected_query` (`:190` [V]; TS `activity_vectors.test.ts:205` [V]). The
new check compares the processed value with the raw target, which is the
edge P4 is about.

In both shared vector suites:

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
both suites (`expected_query` and the equality check), which is how the
plan shows the test sees the edge.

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
   streams=("$OUT"/s[0-9]*.out "$OUT"/s[0-9]*.err)
   shopt -u nullglob
   if [ "${#streams[@]}" -eq 0 ]; then
     echo "FAIL  7 no captured hook stdout/stderr in $OUT; cannot prove the privacy rule"
     fails=$((fails + 1))
   else
     echo "      7 leak grep over ${#streams[@]} hook stream files and $DATA"
     grep -R -F "$CHECKOUT" "$DATA" "${streams[@]}" \
       2>"$OUT/leak-grep.err" >"$OUT/leak-hits.txt"
     rc=$?
     if [ "$rc" -ge 2 ]; then
       echo "FAIL  7 leak grep errored (rc=$rc); cannot prove the privacy rule:"
       sed 's/^/      /' "$OUT/leak-grep.err" | head -5
       fails=$((fails + 1))
     # … today's elif (a hit) and else (pass) branches, unchanged …
     fi
   fi
   ```

   `"${streams[@]}"` is expanded only when the array is non-empty, so
   `set -u` cannot trip on it on older bash. `$DATA` is a directory the
   script creates (`:76`, `:78` [V]), so a missing `$DATA` is still a grep error (rc 2) whose
   reason is now printed. The count line lets the plan's real run show that
   both globs matched. `leak-grep.err` is not in the grep's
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

   The three tests at `:376`, `:398` and `:417` use it. `self.fancy` is
   `realpath`-ed like `self.root`. After the change, every `tempfile.mkdtemp`
   in the class is either `_mkdtemp` or a child of a `_mkdtemp` parent.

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

**Coverage check (plan Step 0).** Today each `match` call draws fresh facts,
so two calls with the same query in one batch can get different answers.
After D6.1, repeated queries in one epoch always get the same facts. That
could make a vacuity guard stop firing: the flag share, `from_recall`,
`from_brief`, or `flag_facts & delivered` (Testing item 8). Step 0 runs the
CI seed set (defined under D6.4; before D6.2 lands, its session seeds
`0-39` only) before and after D6.1 and records, per guard, how many sessions
satisfy it. Each guard must still fire on the CI seed set. If one no longer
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
  the scheduler, once per pick. `sched_seed` is the schedule seed (D6.4);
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
- `SCHED_STALL` is set well above observed CI latency. Step 0 measures the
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
D6.1's answers) over 10 sessions. Its failure message prints the seed and
each batch's completion order. A failure here that the scheduled tests
cannot reproduce means a race inside an unlocked section. That is a rule 1
candidate bug. It gets its own issue and is never re-run until green.

**The CI seed set (defined).** Both randomized tests
(`test_randomized_sessions`, `test_no_fact_twice_with_a_target_capable_share`,
`test_exactly_once_da.py:128`, `:142` [V]) run session seeds `0-39`
(`SESSIONS = 40`, `:117` [V]; unchanged), each under schedule seeds
`CI_SCHED_SEEDS = (0, 1)`, a new class attribute. That is 80 scheduled
sessions per test, 160 in all, against 80 sessions today. The free-running
test (D6.3) runs session seeds `0-9`. This is the set the D6.1 coverage
check and Testing item 8 mean by "the CI seed set".

**CI budget.** Step 0 measures the current wall time of
`test_exactly_once_da.py` on each of the three runners, and the new time
with the CI seed set. The new time must stay within 3 times the current
one on the slowest runner (the scheduled sessions run their batches one
thread at a time, and there are twice as many). If it does not,
`CI_SCHED_SEEDS` drops to `(0,)`, and the D6.1 coverage check is re-run on
that smaller set. Both times go in the PR body.

**D6.4 The search (plan Step 0).** With D6.1 and D6.2 in place, run
`test_no_fact_twice_with_a_target_capable_share` (the test that failed in
#106) for every session seed `0-39` under schedule seeds `0-199`, on the
developer machine: 40 × 200 = **8,000 sessions**. The test method takes the
schedule-seed range from `CI_SCHED_SEEDS`, which Step 0 overrides, so CI
runs the small fixed set and Step 0 the wide one.

- **Budget.** Step 0 first times 40 sessions under one schedule seed and
  computes the mean session time `t`. The full search costs about
  `8,000 × t` (for example, 0.5 s a session gives about 67 minutes). The
  cap is **2 hours** of wall time. The search may be sharded by session
  seed across processes; each session already has its own temp data dir.
  If `8,000 × t / shards` exceeds the cap, the schedule-seed range is cut
  to fit, never below `0-49`, and the PR body states the size actually
  run.
- `test_randomized_sessions` gets a smaller search, schedule seeds `0-19`
  (800 sessions), inside the same cap.

Outcomes:

- No violation found: #106 is recorded as a test-determinism flake. The PR
  body gives the search size and the measured `t`.
- A violation found: it now replays exactly. The plan stops. The owner
  decides whether the product fix joins this lane or gets its own issue.
  It touches delivery code under rule 1.

**Hermes.** `integrations/hermes/tests/test_exactly_once.py` also starts
threads. Step 0 checks whether it draws a shared `rng` off the main thread.
If it does, D6.1 applies there too. D6.2 is Docker Agent only in this lane,
because the flake was seen there.

**D6.5 `test_archive` timeouts.** In `integrations/opencode/tests/test_archive.ts`,
each `it` that spawns a child process gets an explicit test timeout as its
third argument, equal to the child's own limit (`60_000` for the cases at
`:238`, `:257` and `:279` [V]). The child's own timeout then fires first
and reports the real cause.

A fourth site: `it('pnpm pack carries the same payload …')` (`:198-210`
[V]) runs `tar -tzf` through the file's `run()` helper (`:200` [V]).
`run()` calls `execFileSync` with no `timeout` (`:48-55` [V]), so this
child has no limit of its own, and the `it` has the 5 s default. The fix:

- `run()` gains an optional `timeout` in its `opts`, passed to
  `execFileSync` only when given. Its `beforeAll` callers stay as they are
  (no timeout, under the `beforeAll` 120 s budget).
- The call at `:200` passes `timeout: 60_000`, and the `it` gets `60_000`
  as its third argument, like the other three.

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
test-only change (`docs/ci.md`). The plan checks
that before the PR opens.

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
   - **a probe clears a mark** (D1, the `has_match_capability` line): with
     `_capability` empty, `mark_targets_failed(CT)`, then a probe whose
     `--help` advertises the flags. After it, `targets_failed(CT)` is
     false, `has_target_flags(CT)` is `True`, and `CT not in
     _targets_failed`;
   - `targets_failed` is true inside the TTL, false at it, and never
     changes the memo;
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
     `CT_CACHE_MAX_AGE`, `mark_ct_targets_failed` writes a fresh record;
     `read_ct_cache` then returns `capable: True`, `targets: False`,
     `brief: None`. With the binary removed, nothing is written and it
     does not raise;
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
   - after the TTL (clock moved), exactly one re-probe and one flag call.

   A second case per host, **positional calls fail too** (the D1
   precondition does not hold): `--help` advertises the flags, every flag
   call and every positional call exits 1, `sig` never changes. Expected:
   - hook 1: one flag call, one charge, marked;
   - hooks 2 and 3: one positional call each, one charge each; the breaker
     opens after hook 3 (`BREAKER_FAILS = 3`), as today for a CT whose
     every match fails;
   - while it is open, no CT call, no probe;
   - after `BREAKER_PAUSE` (clock moved, still inside the TTL): the next
     hook makes a positional call, not a probe and not a flag call;
   - over the whole run inside the TTL: exactly one flag call, zero
     re-probes.
4. **Downgrade still works, and every old reference moved (D1, D2)** — the
   existing in-place downgrade tests stay green. They assert the new
   reaction names. These references to `forget_targets` /
   `drop_ct_targets` move to the new names:
   - `integrations/hermes/tests/test_ct_wisdom_live.py:246-252`
     (`test_forget_targets_pops_both` becomes a `_forget_probe_locked` /
     expiry test under item 1);
   - `integrations/docker-agent/tests/_support.py:74`, `:105-108`,
     `:144-159`: the fake, the install **and the restore from `saved`**
     all switch to `mark_targets_failed`, so a later test never sees a
     leftover fake;
   - `integrations/docker-agent/tests/test_fail_closed.py:447`, `:482`,
     `:500` (`fake.forgotten` assertions);
   - `integrations/claude-code/tests/test_activity_delivery_cc.py:619`;
   - `integrations/claude-code/tests/test_wisdom_cc.py:528`, `:582-596`.
   After the change, a grep for `forget_targets` and `drop_ct_targets`
   over `integrations/` and `tests/` finds only CHANGELOG lines.
5. **Parity (D2, D4)** — `tests/tools/test_shared_script_parity.py` passes
   unchanged.
6. **`--path=` value (D4)** — the equality assertion on every path vector,
   in both suites, with no exemptions. It passes on the current 290 vectors
   before and after the code change. The new vector (291 in all) fails both
   suites before the change and passes after it; the plan records both runs.
   The whitespace-only unit test returns `''` in both languages. The
   generated-file check (`test_vector_file_is_generated`) passes after
   regeneration. Parity (item 5) passes with the three `ct_wisdom_activity.py`
   copies byte-identical.
7. **Harness (D5)** — `scoping.sh` is opt-in (`CT_E2E_REAL_CT`). The PR
   records one run against a real `ct`, with the CT build. Each fix also
   gets a direct check in the PR body:
   - the leak grep pointed at a missing directory prints grep's error;
   - with no `s*.out` / `s*.err` file in `$OUT`, scenario 7 prints the
     "no captured hook stdout/stderr" FAIL, not a grep error;
   - the real run's log shows how many stream files the globs matched;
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
     seed set (D6.4) after D6.1 (the D6.1 coverage check; counts in the PR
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
   - the CI wall-time budget (D6.4) holds; both times go in the PR body;
   - the free-running test passes;
   - the Step 0 search result goes in the PR body.
   CI must pass on all three runners, including `windows-latest`.
9. **`test_archive` (D6.5)** — the opencode suite passes under full-suite
   parallel load three times in a row on the developer machine, and in CI.
10. **Full suites.** Python: the repo's pytest run over `tests/` and the
    touched integration suites. TS: vitest for `ct-wisdom-core` and
    opencode. Read real output, and quote the counts in the PR.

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

**Q3. Untrimmed `--path=` values (needs approval: a departure from spec
2026-11-28's frozen target strings).** D4 sends a path target exactly as
the builder computed it, so a target with edge whitespace is no longer
trimmed into another path. No existing vector changes.
*Recommendation:* approve. The frozen form sends a path the agent never
touched, which INTENT rule 9 forbids. The other fix, rejecting such targets
in the builder, drops a real action and touches the shared builder
contract (Approach row 4).

**Out of scope:**

- Any change to the target strings the builder computes, or to the 290
  existing vectors (item 4 changes only the sent value for path targets
  with edge whitespace, and adds one vector).
- The trim on run and search queries (D4 keeps it).
- The Hermes exactly-once test's scheduling (D6.2 is Docker Agent only),
  unless Step 0 finds the same shared-`rng` pattern (D6.1 then applies).
- A product fix for an exactly-once window, if the D6.4 search finds one
  (owner decides the lane).
- `TestVerbose`'s own `tempfile.mkdtemp()` (`test_ct_wisdom_live.py:798` [V]):
  outside the class the issue names.
