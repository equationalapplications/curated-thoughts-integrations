# Exactly-once evidence for the Windows lock path and true concurrency (#106 remainder) — design

**Date:** 2026-12-05
**Status:** Reviewed
**Branch:** spec/106-windows-lock-path
**Priority:** normal
**Issue:** #106 (the remainder after PR #119)

**Owner rulings folded (Kurt, msg 1578832875078418566, 2026-12-05).** Spec
approved. D8: O1-O4 keep the default "not in this lane". On O1, product
code stays untouched until W-T1 and W-T3's
`[evidence] windows _same_file(fresh lock)=...` output lands on
`windows-latest` (3.9 + 3.13). On O2/W2, the `CT_EO_FREE_CONTEND=1`
Windows legs measure real `os.replace`-vs-unlocked-`load_store` behavior
first; a real window there halts under D5. Three mechanical checks folded
into D1, D4 and Testing item 13 (see the dated notes there).

Evidence marks: `[V]` = read on disk in this worktree at `0d5af00` (the
branch base, `origin/main`). A claim about Windows or GitHub behavior that
this worktree cannot show carries no `[V]`. The text names it as platform
behavior, and the evidence run or the plan checks it.

**Terms, defined once.**

- A **window** is a real exactly-once failure: one request in which one
  fact id is visible twice. The harness checks this property on every
  request (`test_exactly_once_da.py:12-13` [V]).
- A **hook failure** is a `da.handle` call that logs `wisdom-da: hook
  failed` and returns `None` (`ct_wisdom_da.py:1268-1280` [V]). A hook
  failure is not a window.
- The **evidence workflow** is the new dispatch-only workflow (D1). An
  **evidence run** is one dispatch of it. A **leg** is one job of its
  matrix.
- **Contend mode** is the free-running lane with a start barrier and a
  short thread switch interval (D2).
- **Step 0** runs before the plan writes any code. It needs only the tree and
  the last `main` CI logs. **Step M** runs after the code is in place. It
  takes the numbers that need the new code. The two names keep their
  meaning from the 2026-12-01 spec.

**Scope.** This lane is test and CI only. It changes test files and adds
one workflow file. It changes no product code. Each product change appears
only as an owner-decision item (D8), and its default is "not in this
lane".

## Problem

PR #119 shipped D6.1-D6.4 of
`docs/superpowers/specs/2026-12-01-activity-targets-hardening-design.md`.
Its search found "no lock-boundary window (POSIX)". That spec names two
classes the search cannot cover (`2026-12-01-activity-targets-hardening-design.md:1412-1423`
[V]). It leaves #106 open for the owner to decide
(`:1427-1433` [V]). The #106 failure itself ran on `windows-latest` /
Python 3.13 (`:211-213` [V]). This spec designs the evidence for the two
classes and the verdict format that ends the lane.

### P1. The Windows lock path is not searched

**The lock call differs by platform.** On POSIX, `_try_lock` takes
`fcntl.flock` (`integrations/docker-agent/hooks/ct_hook_store.py:90-91`
[V]). On Windows, it takes `msvcrt.locking` on byte 0 (`:92-94` [V]).
The D6.4 search ran on POSIX only.

**The same-file re-check runs on POSIX only.** `locked()` keeps a lock
only when `fcntl is None or _same_file(fd, lock_path)` (`:131` [V]). On
Windows `fcntl` is `None` (`:45-48` [V]). So the first operand is true,
and `_same_file` never runs. The retry at `:133` [V] ("pruned under us")
never runs on Windows. The Windows path keeps a lock on whatever file its
descriptor names.

**The skip rests on one premise.** The module docstring states it: "On
Windows an open file cannot be unlinked, so the remove simply fails and the
file stays" (`:20-21` [V]). `_remove_free_lock` holds the lock file open
while it calls `os.remove` (`:155-162` [V]). It calls `os.remove` only
when `_same_file` is `True` (`:161` [V]). If that remove always fails on
Windows, no lock file is ever replaced there. Then the re-check has
nothing to catch. Commit `f05d5a5` (2026-10-17) added the skip together
with this prune rule. Its message gives no other reason
(`git show f05d5a5` [V]).

**No test pins the premise.** `test_prune_removes_old_stores_and_their_free_lock_files`
skips its lock-file assertion on Windows
(`integrations/docker-agent/tests/test_hook_store.py:55-56` [V]). The
two tests that pin the POSIX retry run on POSIX only (`:60`, `:69` [V]).
No test calls `_same_file` on Windows. So nobody knows whether it returns
`True` there for a lock file that was never replaced. That fact matters
for owner item O1 (D8).

**The store I/O has a Windows case of its own (W2).** The hook reads the
session store without the lock in three places
(`integrations/docker-agent/hooks/ct_wisdom_da.py:705`, `:824`, `:1076`
[V]). Writers replace the store under the lock with `os.replace`
(`save_store`, `ct_wisdom_da.py:297-299` [V]; `atomic_write`,
`ct_hook_store.py:76-84` [V]). On Windows, a replace onto a file that
another handle holds open can fail (platform behavior, no `[V]`).
`load_store` already retries the reverse case
(`ct_wisdom_da.py:268-271` [V]). A save that raises reaches `handle`,
which logs a hook failure (`:1278-1280` [V]). The harness fails the lane on
any logged hook failure (`integrations/docker-agent/tests/_support.py:196-207`
[V]). This spec does not decide whether W2 can deliver a fact without
recording it. The evidence run reports what it sees. The investigation
did not name W2; this spec adds it because it sits on the same Windows
store path.

**Claude Code shares the exposure.** `ct_hook_store.py` is byte-identical
in Claude Code and Docker Agent, and a parity test enforces that
(`tests/tools/test_shared_script_parity.py:71-76` [V]). So a Windows
lock-path finding applies to both integrations.

### P2. True simultaneity is not searched

**Production uses processes, the harness uses threads.** Each hook is
"its own short-lived process" (`ct_hook_store.py:6-7` [V]). So parallel
tool calls run as parallel processes. The harness runs each batch on
threads inside one process
(`integrations/docker-agent/tests/test_exactly_once_da.py:113-118` [V]).
CPython's global interpreter lock (GIL) lets one thread run Python code
at a time. Threads overlap only inside calls that release the GIL, such as
file I/O and lock calls (platform behavior, no `[V]`).

**The scheduled search never contends.** It runs one batch thread at a
time and yields only at outermost lock boundaries
(`2026-12-01-activity-targets-hardening-design.md:1412-1414` [V]). So the
real lock is never contended there.

**The free-running lane is thin.** `test_free_running_batches_exactly_once`
is the only repeated true-concurrency coverage of the full hook
(`test_exactly_once_da.py:329-377` [V]). It runs 80 sessions per CI leg.
Three limits apply:

1. Its session seeds are fixed at `range(self.SESSIONS)` (`:343` [V]).
   The lane ignores `CT_EO_SESSION_SEEDS`. So each CI run repeats the
   same 80 session contents; only thread timing differs.
2. Its threads start one after another, with no barrier (`:114-116`
   [V]). An early thread can finish before a late thread starts.
3. No test locks the store from more than one process.

**Other threaded tests are single-shot.** `test_parallel_batch_one_query`
starts 8 threads at a barrier, once
(`integrations/docker-agent/tests/test_activity.py:357-373` [V]).
`test_parallel_results_claim_once` starts 6, once
(`integrations/docker-agent/tests/test_deferred.py:109-125` [V]).
`test_lock_serializes_threads` checks the lock alone with 4 threads
(`test_hook_store.py:114-130` [V]). Each runs on every CI runner. None
repeats at scale, and none uses processes.

### P3. What #106 waits on

The opencode half of #106 is fixed (PR #118, D6.5 of the 2026-12-01
spec). The exactly-once half has the POSIX search result only. The
2026-12-01 spec's outcome text says: "the owner decides whether it stays
open for the Windows and true-concurrency classes"
(`2026-12-01-activity-targets-hardening-design.md:1432-1433` [V]). The
owner needs evidence for those two classes, and a fixed verdict format.
This spec supplies both.

## Alignment with INTENT.md

- **Rule 1 (a fact appears at most once).** Rule 1 is the property under
  test (`INTENT.md:116-126` [V]). This lane adds evidence on the two
  paths the POSIX search cannot reach. If the evidence finds a window,
  the stop rule (D5) records it and routes the fix to the owner. This also
  serves CONTRIBUTING step 4: "exactly-once delivery across randomized
  sessions" (`CONTRIBUTING.md:40-42` [V]).
- **Rule 4 (failing quietly beats failing the session).** Rule 4 says a
  failure must not break the session (`INTENT.md:148-157` [V]). In
  production, a hook failure returns `None` and the session goes on
  (`ct_wisdom_da.py:1268-1280` [V]). So this spec classes a hook failure as
  a rule 4 event, not a rule 1 window (D5). Rule 4 also bounds owner item
  O1. If `_same_file` is `False` on Windows, the O1 change would make every
  Windows lock attempt time out. Each session would then stay quiet, as
  rule 4 asks, but would lose every delivery. D3 measures this before
  anyone decides O1.
- **Rule 7 (only CT's commands).** The tests use the in-process fake CT
  (`_support.py`). The evidence workflow touches no brain. It has
  `contents: read` permission only.
- **No departure from INTENT.md.** This spec bends no rule.
- **Extension of a spec, not a departure.** D2 adds two environment knobs
  to the free-running lane that D6.3 of the 2026-12-01 spec defined. With
  both knobs unset, the lane runs exactly as it does today: the same 80
  sessions, no barrier, the same switch interval. The knobs can only grow
  the lane. So the D6.3 property "its count is never cut"
  (`2026-12-01-activity-targets-hardening-design.md:1358-1359` [V]) still
  holds.

## Approach

The investigation (`.superpowers/106-investigation.md`) asks four
questions, Q1-Q4. Each row gives the decision. The section "Rejected
alternatives" gives each rejected option with its reason.

| # | Question | Decision |
|---|---|---|
| Q1 | Evidence mechanism | **One new dispatch-only workflow**, `.github/workflows/exactly-once-evidence.yml` (D1). It runs the docker-agent lane on 4 Windows legs and 2 Linux legs, with the knobs set. `ci.yml` does not change. |
| Q2 | Free-running count | **Two test-only knobs** (D2). `CT_EO_FREE_SESSIONS` grows the lane above 40 seeds per shape; it never shrinks it. `CT_EO_FREE_CONTEND=1` adds a start barrier and a short switch interval. Unset, the lane is today's lane. |
| Q3 | Line 131 | **Three Windows-only tests that pin the asymmetry and its premise** (D3), skip-gated on POSIX. The product change (extend the re-check to `msvcrt`) is owner item O1, default **not in this lane** (D8). |
| Q4 | Close/keep shape | **A fixed verdict template** (D7) with exactly one of three outcomes: CLOSE, KEEP (narrowed), or KEEP (linked to a new issue). The owner decides. |
| — | Cross-process gap | **One cross-process lock test** on every runner (D4): worker processes contend for one lock while a pruner process runs. |

## Design

### D1. Evidence mechanism: one dispatch-only evidence workflow (Q1)

**The file.** The plan adds `.github/workflows/exactly-once-evidence.yml`.
Its only trigger is `workflow_dispatch`. It never runs on a push or a
pull request. So it costs no runner minutes until someone dispatches it.

**Why not `ci.yml`.** `ci.yml` says it "should not need to change again"
(`.github/workflows/ci.yml:8-9` [V]). Its `workflow_dispatch` trigger has
no inputs (`:15` [V]), so a re-run cannot set the knobs. A re-run also
runs every integration on every runner, not only this lane.

**Inputs.**

- `free_sessions`: a string, default `"400"`. It sets
  `CT_EO_FREE_SESSIONS` on plain legs. Contend legs get half of it,
  rounded down to a multiple of 40 (D6).
- `xproc_iters`: a string, default `"2000"`. It sets
  `CT_EO_XPROC_ITERS` for the D4 test.
- `session_seeds` and `sched_seeds`: strings, default empty. These are
  the replay inputs of the stop rule (D5). When both are set, each leg
  runs only step 3 below: the two scheduled tests, with
  `CT_EO_SESSION_SEEDS` and `CT_EO_SCHED_SEEDS` set to them. When either
  is empty, each leg runs steps 1 and 2 and skips step 3.

**Matrix.** `fail-fast: false`. Six legs:

| Leg | Runner | Python | Mode |
|---|---|---|---|
| 1 | `windows-latest` | 3.9 | plain |
| 2 | `windows-latest` | 3.13 | plain |
| 3 | `windows-latest` | 3.9 | contend |
| 4 | `windows-latest` | 3.13 | contend |
| 5 | `ubuntu-24.04` | 3.13 | plain |
| 6 | `ubuntu-24.04` | 3.13 | contend |

The Python versions are the manifest's range
(`integrations/docker-agent/integration.yaml:20-22` [V]). The Linux legs
use `ubuntu-24.04`, as `ci.yml` does, because `ubuntu-latest` has no 3.9
(`ci.yml:118-121` [V]). The Linux legs serve the true-concurrency class
(P2) on POSIX. The D6.4 search never contended the lock there either.
macOS gets no leg: it takes the same `fcntl.flock` path as Linux
(`ct_hook_store.py:90-91` [V]), and its CI legs already run the default
lane.

**Job settings.** Each leg has `timeout-minutes: 45` (D6). The workflow
has `permissions: contents: read` and a `concurrency` group per ref with
`cancel-in-progress: false`. Each step uses `shell: bash`, because the
Windows default shell is `pwsh` (`ci.yml:162-165` [V]). The checkout and
`setup-python` steps use the same pinned action SHAs as `ci.yml`
(`:130-137` [V]), with `persist-credentials: false`.

**Steps, in this order, in `integrations/docker-agent`.**

```bash
# 1. Lock primitives: D3 (Windows legs only run them) and D4.
CT_EO_XPROC_ITERS="$XPROC_ITERS" \
  python -m unittest discover -s tests -p "test_hook_store.py" -v
# 2. The free-running lane, grown and (on contend legs) contended.
CT_EO_FREE_SESSIONS="$N_FOR_THIS_LEG" CT_EO_FREE_CONTEND="$CONTEND" \
  python -m unittest discover -s tests -p "test_exactly_once_da.py" \
    -k test_free_running_batches_exactly_once -v
# 3. Replay only (D5): runs only when both replay inputs are set.
CT_EO_SESSION_SEEDS="$SESSION_SEEDS" CT_EO_SCHED_SEEDS="$SCHED_SEEDS" \
  python -m unittest discover -s tests -p "test_exactly_once_da.py" \
    -k test_no_fact_twice_with_a_target_capable_share \
    -k test_randomized_sessions -v
```

**Owner check (folded 2026-12-05, msg 1578832875078418566).** Step 3
passes two `-k` flags. The plan must confirm on Python 3.9 AND 3.13 that
`python -m unittest discover ... -k A -k B` runs BOTH tests (a repeated
`-k` ANDs/accumulates rather than overwriting). The plan verifies this
live on the CI runners (Step 0/D6 legs) or locally against both
interpreters. If 3.9 overwrites the second `-k`, step 3 becomes two
separate `unittest` invocations, one per test, and the plan records the
change.

Step 2 runs even when step 1 fails (`if: always()`), so one failure
does not hide the other class. Each step's log keeps the tests'
`[coverage]`, `[progress]` and `[evidence]` lines. The verdict (D7) reads
its numbers from those lines.

**Where it runs.** GitHub dispatches a `workflow_dispatch` workflow only
when the workflow file is on the default branch (GitHub behavior, no
`[V]`; the plan checks it). So the evidence run happens after the PR
merges, on `main`'s head (D9). That is also the right target: the verdict
is about the code on `main`.

### D2. Free-running lane knobs for evidence runs (Q2)

All D2 changes are in
`integrations/docker-agent/tests/test_exactly_once_da.py`. `setUpClass`
reads both knobs once, next to the D6.4 knobs (`:175-194` [V]). A value
that does not parse fails at class setup, before any session runs. CI
sets neither knob.

**`CT_EO_FREE_SESSIONS`.** An integer `N`. Unset means `SESSIONS` (40,
`:169` [V]). The free-running lane runs session seeds `0` to `N - 1` in
each of its two shapes, instead of `range(self.SESSIONS)` (`:343` [V]).
A value below `SESSIONS`, or a value that is not an integer, fails at
class setup. So the lane can grow, and it can never shrink below today's
80 sessions. The count assertion becomes `ran == 2 * N` (today `ran == 2 *
self.SESSIONS`, `:368-369` [V]), and its message still says "the
free-running stress count is never cut". The vacuity guards do not change:
seeds `0-39` are always in the set.

**`CT_EO_FREE_CONTEND`.** `"0"`, `"1"`, or unset. Unset and `"0"` both
mean today's lane, unchanged. Any other value fails at class setup. With
`"1"`:

- Each free-running batch thread waits on one `threading.Barrier(n)`
  before it calls `da.handle`. `n` is the batch size. The wait has a
  30 s timeout. The wait sits inside the `try` of `run(i)`
  (`:99-104` [V]), so a broken barrier lands in `errors` and fails the
  batch loudly through the existing path (`:119-130` [V]).
- The lane calls `sys.setswitchinterval(1e-5)` when it starts. It restores
  the old value in a `finally`. The shorter interval makes CPython switch
  threads more often, so more Python steps interleave (platform behavior,
  no `[V]`).
- The barrier applies only when no scheduler is live (`_SCHEDULER is None`,
  the branch at `:113-118` [V]). A barrier under the scheduler would wait
  for threads the scheduler never runs, so the scheduled lanes must never
  see it.

**Log lines.** The lane prints one `[progress]` line after each 40
sessions: the shape, the mode, `N` and the sessions done. So a leg that
hits its timeout still shows how far it got. The existing `[coverage]`
lines (`:356-360`, `:375-377` [V]) gain `N` and the mode. The failure
message (`:350-354` [V]) gains `N` and the mode too. With both knobs
unset, the lane prints two `[progress]` lines per shape and nothing
else new.

**Parse tests.** Two new tests call the parse helpers directly:
`CT_EO_FREE_SESSIONS` values `"39"`, `"abc"` and `""` fail, and `"40"` and
`"400"` pass; `CT_EO_FREE_CONTEND` values `"2"` and `"yes"` fail, and
`"0"` and `"1"` pass.

### D3. Windows lock-path tests (Q3, test part)

**Where.** One new class, `WindowsLockPathTests`, in
`integrations/docker-agent/tests/test_hook_store.py`. The same edit goes
into `integrations/claude-code/tests/test_hook_store.py`. The two files
are identical today (`diff` [V]), and they test one shared module (P1).
The class has one gate:

```python
WINDOWS_LOCK = hs.fcntl is None and hs.msvcrt is not None

@unittest.skipUnless(WINDOWS_LOCK, "msvcrt lock path (Windows only)")
class WindowsLockPathTests(unittest.TestCase):
    ...
```

On POSIX every test in the class reports as skipped. No existing test
changes, and no existing gate changes. So POSIX coverage stays exactly as
it is.

**W-T1. The premise: a free lock file is never removed on Windows.**
`test_free_lock_file_is_never_removed_on_windows`. The test takes and
releases `hs.locked(store)`, so the lock file exists. The store file does
not exist. The test then checks three things, in this order:

1. **The OS refusal.** The test opens the lock file with `os.open`. While
   that handle is open, `os.remove(lock_path)` must raise `OSError`. The
   test closes the handle in a `finally`.
2. **The remover.** `hs._remove_free_lock(lock_path)` runs, and the lock
   file must still exist.
3. **The pruner.** `hs.prune(dir, force=True)` runs, and the lock file
   must still exist.

Check 1 is needed on its own. `_remove_free_lock` calls `os.remove` only
when `_same_file` is `True` (`ct_hook_store.py:161-162` [V]). So checks 2
and 3 could pass only because `_same_file` is `False` on Windows. Check 1
pins the docstring premise itself (`:20-21` [V]), which makes the `:131`
skip safe.

**W-T2. A held lock survives prune and stays exclusive on Windows.**
`test_held_lock_survives_prune_and_stays_exclusive_on_windows`. The body
is the body of the POSIX test at `test_hook_store.py:61-67` [V]: hold
`hs.locked(store)`, run `hs.prune(dir, force=True)`, then the lock file
must exist, and a second `hs.locked(store, wait=0.1)` must raise
`LockTimeout`.

**W-T3. The asymmetry: Windows takes no same-file re-check.**
`test_locked_takes_no_same_file_recheck_on_windows`. The test replaces
`hs._same_file` with a spy. The spy records each call and returns
`False`. Then `hs.locked(store, wait=0.2)` must succeed, and the spy must
have no calls. The test restores `hs._same_file` in a `finally`. This pins
`:131` [V] as it reads today. If owner item O1 lands, this test fails on
purpose, and the O1 change must update it.

**The `_same_file` evidence line.** W-T3 also opens the lock file and
calls the real `_same_file(fd, lock_path)` once. It prints one line:
`[evidence] windows _same_file(fresh lock)=<True|False> python=<version>`.
The test asserts nothing about this value. The line is input for owner
item O1 (D8).

### D4. Cross-process lock test

**Where.** One new test,
`test_lock_excludes_across_processes_under_prune`, in `HookStoreTests`
(`test_hook_store.py:26` [V]), in both identical copies of the file
(D3). It has no gate, so it runs on every CI runner. It covers both
classes at the lock primitive: real processes, with no GIL between them,
and the Windows lock path on Windows runners.

**The setup.** A temp directory holds a store path `s1.json` that the
test never creates. So its lock file `s1.json.lock` is always a prune
candidate (`ct_hook_store.py:201-204` [V]). The test starts its
processes with `multiprocessing.get_context("spawn")`, the start method
Windows uses, on every platform.

**The workers.** `P = 4` worker processes run one module-level function.
Each worker loops `K` times. `K` is `CT_EO_XPROC_ITERS` when set, else
`50`. A value below 1 or not an integer fails the test at once. In each
loop the worker:

1. enters `hs.locked(store, wait=10)`;
2. creates an inside marker file with `O_CREAT | O_EXCL`. If the marker
   already exists, another worker is inside the lock: the worker counts
   one violation;
3. reads an integer from a counter file, and writes it back plus one;
4. closes and removes the marker, then leaves the lock.

**Owner check (folded 2026-12-05, msg 1578832875078418566): NTFS
`DELETE_PENDING` must not manufacture a violation.** Creating and
unlinking one `O_CREAT | O_EXCL` marker 8,000 times per leg lets a
Defender/indexer handle (`DELETE_PENDING`) make the NEXT holder's
`O_CREAT | O_EXCL` fail with `EACCES`/`EEXIST` even though mutual
exclusion held. The marker protocol therefore carries BOTH guards:

- **Holder state in the state file.** The marker mechanism tracks
  lock-holder state in one persistent state file alongside the counter:
  on entry a worker asserts `holder == none`, sets `holder = worker_id`,
  and clears it before unlock. A violation is a state file that does not
  say `holder == none` on entry (or a marker that already exists AND the
  state file says a holder is active). This removes the create/unlink
  churn as the sole violation signal.
- **Error classification.** Any `PermissionError` (`winerror 5`) or
  `EACCES`/`EEXIST` on the marker path is counted as
  `infra_errors`, never as a violation, unless the state file ALSO shows
  an active holder. The `[evidence]` line prints `infra_errors`
  alongside the violation count, so a Defender-lag burst stays visible
  but cannot fire the D5 stop rule on its own.

A `LockTimeout` counts as a timeout, not a violation.

**The pruner.** One more process loops `hs.prune(dir, force=True)` until
the workers end. On POSIX this unlinks the free lock file again and
again. That drives the same-file retry at `ct_hook_store.py:131-133`
[V]. On Windows the remove fails (W-T1), so the file stays.

**The assertions.** Violations must be 0. Timeouts must be 0. The final
counter must equal `P * K`. The failure message names the platform, `P`,
`K`, and each count. The test prints one `[evidence]` line with `P`,
`K`, the lock cycles done and the wall time.

**What D4 does not cover.** D4 tests the lock primitive only. It does
not drive `da.handle` from separate processes. That needs a fake CT
executable and a new harness; it is a residual (D7).

### D5. The stop rule

**Triggers.** Any one of these, in an evidence run or in a CI run, stops
the assurance work:

1. **A window.** Any exactly-once lane fails its property: one fact id
   visible twice in one request.
2. **A lock violation.** D4 counts a violation, or its final counter is
   wrong.
3. **A false premise.** W-T1 or W-T2 fails on a Windows leg. Then a
   Windows lock file can be removed or a held lock is not exclusive, and
   the `:131` skip is not safe.

**Actions, in this order.**

1. Stop. Dispatch no new evidence run, and draft no CLOSE verdict.
2. Record the case: the run URL, the head SHA, the leg (runner, Python,
   mode, `N`), the shape, the seed, the batch completion orders, and the
   full failure text.
3. Try one replay. Dispatch the workflow once with
   `session_seeds=<seed>-<seed>` and `sched_seeds=0-499`. If a scheduled
   lane fails, its `(seed, sched_seed)` pair replays the case exactly.
   Record the pair. If no scheduled lane fails, record "not replayable
   under the scheduler". By D6.3 of the 2026-12-01 spec, that points to a
   race in an unlocked section or on the Windows lock path
   (`2026-12-01-activity-targets-hardening-design.md:1359-1361` [V]).
   A D4 or W-T1/W-T2 failure needs no replay: the test itself is the
   replay.
4. Open a new issue with the record. Link it from #106.
5. Route the product fix to the owner. It touches rule 1 code, so this
   lane never makes it.

**Never re-run to green.** No one re-runs a failed leg to get a green
result. The 2026-12-01 spec states the same rule for the free-running lane
(`:1361-1362` [V]). The one replay dispatch above is a reproduction
attempt, not a re-run to green.

**A hook failure is not a trigger.** A hook failure (including a
`LockTimeout`) with no duplicate fact is a rule 4 event (Alignment). It
fails the lane, so the leg stops there. The verdict records the failure
kind, the traceback and the count. Only the sessions before the failing
seed count as evidence for that leg. The lane guard stays as it is: an
evidence run never tolerates hook failures. A W2 hook failure is input for
owner item O2 (D8).

**An infrastructure failure is not a trigger.** A lost runner, a failed
setup step, or a leg timeout with no test failure is an infrastructure
failure. The controller may re-run that leg once with "Re-run failed
jobs". A leg that fails a test is never re-run.

### D6. CI budget

**Default CI.** D2 adds no session while its knobs are unset. It adds two
`[progress]` lines per shape and two parse tests (well under 1 s). D3
adds three tests on Windows legs only, each under 1 s by design: no
sleeps longer than the 0.2 s lock wait. D4 runs on every leg of two
integrations: 3 runners × 2 Pythons × 2 integrations = **12 legs**
(`integrations/docker-agent/integration.yaml:20-22` [V]; the Claude Code
manifest has the same matrix, `integrations/claude-code/integration.yaml:24-27`
[V]). D4's cap is **15 s per leg** on the slowest runner. That bounds
the added default-CI time at 12 × 15 s = **3 runner-minutes per CI
run**. Step M measures D4 on all three runners from the draft PR's CI
run. If any leg takes over 15 s, the default `K` drops from 50 to 20.
`P` never drops below 2. If the time is still over 15 s, Step M stops and
reports the times to the owner.

**The evidence run, hard cap.** Six legs × 45 minutes = **270
runner-minutes per evidence run**: 180 Windows minutes and 90 Linux
minutes. GitHub bills Windows minutes at twice the Linux rate on a
private repository, and a public repository's standard runners are free
(GitHub behavior, no `[V]`). So the billed cap is 180 × 2 + 90 = **450
minutes** on a private repository. The plan records which case applies.

**The evidence run, target.** Each leg targets **30 minutes**. The
15-minute gap to the timeout is margin. Step 0 sets the session count from
the last green `main` CI run:

1. It reads this line from the docker-agent `windows-latest` legs (3.9
   and 3.13), and takes the larger `X`:

   ```text
   [coverage] test_free_running_batches_exactly_once: sessions=80 wall=<X>s
   ```

2. The time per session is `t_w = X / 80`.
3. The plain-leg count is `N = floor(1800 / (2 × t_w))`, rounded down to
   a multiple of 40, and at most 2,000.
4. If `N` is below 200, the Windows lane is too slow for useful evidence
   at this budget. Step 0 then stops and reports `t_w` to the owner.
5. If `N` is 400 or more, the workflow default stays `"400"`. If `N` is
   from 200 to 360, the plan sets the default `free_sessions` to `N`.
6. Contend legs run half the plain count, rounded down to a multiple of
   40 (D1). The short switch interval slows each session.

**The evidence size at the default.** With `free_sessions = 400`:

| Legs | Sessions per leg | Sessions |
|---|---|---|
| Windows plain (2) | 800 | 1,600 |
| Windows contend (2) | 400 | 800 |
| Linux plain (1) | 800 | 800 |
| Linux contend (1) | 400 | 400 |
| **Total** | | **3,600** |

That is 2,400 Windows sessions. One CI run's Windows legs give 160 today
(80 per Python). With `xproc_iters = 2000`, D4 runs 4 × 2,000 = 8,000
lock cycles per leg under the pruner, 48,000 in all.

**Expected number of evidence runs.** **One.** At most one leg re-run for
an infrastructure failure (D5), at most 45 minutes. At most one replay
dispatch under the stop rule (D5), at most 270 runner-minutes. So the
worst case for the lane is 270 + 45 + 270 = **585 runner-minutes**, of
which at most 405 are Windows minutes.

### D7. The #106 verdict format (Q4)

**Who writes, who decides.** The controller drafts the verdict from the
evidence-run logs. The owner reads it and decides. Only the owner closes
#106, or tells the controller to close it. Nothing in this lane closes
#106 on its own.

**The template.** The verdict is one issue comment with five parts, in
this order.

```markdown
## #106 verdict — Windows lock path and true concurrency

**Evidence.** Run <URL> on `main` at <SHA>, dispatched <date>.

| Leg | Runner | Python | Mode | N | Sessions done | Result | Wall |
|---|---|---|---|---|---|---|---|
| 1 | windows-latest | 3.9 | plain | ... | ... | pass/fail | ... |
(one row per leg)

- D4 cross-process: <cycles> lock cycles per leg, violations <n>, timeouts <n>.
- W-T1 / W-T2 / W-T3 on 3.9 and 3.13: <pass/fail each>.
- `_same_file(fresh lock)` on Windows: 3.9 <True/False>, 3.13 <True/False>.
- Hook failures (rule 4 events): <count, kind, leg> or "none".

**Covered.** <each class, with the numbers above>.

**Not covered.** <the residual list below, plus any leg that stopped early>.

**Recommendation.** <exactly one: CLOSE / KEEP (narrowed) / KEEP (linked)>,
because <one sentence>.

**Owner decisions still open.** O1 <...>, O2 <...>, O3 <...>.
```

The angle-bracket fields are the slots the controller fills from the
logs. They are part of the template, not open items of this spec.

**The three outcomes.** The recommendation must be exactly one of these:

- **CLOSE.** Every leg ran its full `N` with zero windows. D4 found zero
  violations and zero timeouts on every leg. W-T1 and W-T2 passed on both
  Pythons. No hook failure stopped a leg. A CLOSE does not claim proof.
  It claims that the stated sessions and lock cycles found no window, and
  it names the residuals the owner accepts by closing.
- **KEEP (narrowed).** No trigger fired, but the evidence is incomplete.
  For example, a leg stopped on a hook failure, or a leg timed out and its
  re-run failed for infrastructure reasons. The verdict names the missing
  part, and #106 stays open for that part only.
- **KEEP (linked).** The stop rule fired (D5). #106 stays open and links
  the new issue. It closes when the product fix for the new issue merges.

**The standing residuals.** Every verdict lists these under "Not
covered", whatever the outcome:

1. Real Docker Agent processes with a real CT under parallel tool calls.
   The harness threads stand in for hook processes (P2), and D4 covers
   the lock primitive only.
2. Claude Code's own adapter under concurrency. It shares only the lock
   primitive with Docker Agent (P1), and D4 covers that.
3. File systems other than the runner's local disk (for example, a
   network drive).
4. Free-threaded CPython builds. The manifest does not list them
   (`integration.yaml:22` [V]).

### D8. Owner-decision items

Each item is a decision for the owner. None is in this lane by default.

**O1. Extend the same-file re-check to the `msvcrt` path.**
*Default: not in this lane.* The change would make `:131` re-check on
Windows too. It is product code on the rule 1 surface. It lands in two
integrations, because the file is shared (P1), so each gets a version
bump. The evidence gives the owner two inputs:

- If W-T1 passes, no lock file is ever removed on Windows. Then the
  re-check would guard nothing there.
- If the `_same_file` evidence line shows `False` on either Python, the
  change as stated would make every Windows lock attempt time out (Rule 4
  bullet, Alignment).

This spec recommends no change when W-T1 passes. A W-T1 failure fires
the stop rule (D5) instead, and O1 then becomes part of that new issue.

**O2. The Windows store-replace case (W2).** *Default: not in this
lane.* If an evidence leg stops on a hook failure from a failed
`os.replace` in `save_store`, the owner decides whether a product fix gets
its own issue. Example fixes are a bounded retry in `atomic_write`, or
reads under the lock. Each is product code. If no leg shows it, the
verdict says so, and O2 needs no action.

**O3. Keep or delete the evidence workflow after #106 closes.**
*Default: keep it.* It runs only on dispatch, so it costs nothing while
idle. It is also the replay tool for any future Windows exactly-once
report.

**O4. Close or keep #106.** The D7 verdict supplies the recommendation.

### D9. PR plan

**One PR, test and CI only.** It carries D2 (the knobs, the log lines,
the parse tests), D3 and D4 (both copies of `test_hook_store.py`), and the
D1 workflow file. It references #106 and does not close it.

**No version bump, no CHANGELOG entry.** Every changed integration file is
under `integrations/<id>/tests/`. The `policy` job exempts
`integrations/*/tests/**` from the version gate
(`tools/ct_ci_policy.py:30-39` [V]). The version gate counts only paths
under `integrations/<name>/`, so the new workflow file does not count
either (`tools/ct_ci_policy.py:154-155` [V]). The plan confirms this on
the branch before the PR opens, with this command:

```bash
python tools/ct_ci.py policy --base origin/main
```

**The order of work.**

1. **Step 0.** Re-verify every `[V]` cite in this spec. Read the
   `t_w` line from the last green `main` CI run and set `N` (D6). Re-run
   the duplicate check (Testing, "No duplicate").
2. Write the tests and the workflow. Push the branch as a draft PR.
3. **Step M.** The draft PR's `ci.yml` run gives the D4 times on all
   three runners (D6). The docker-agent suite must show baseline parity
   with `main`: the same failure count, so zero new failures. The same
   run is the first Windows result for W-T1, W-T2 and W-T3. A W-T1 or
   W-T2 failure there fires the stop rule (D5) before merge.
4. Review and merge.
5. Dispatch the evidence workflow on `main` (D1, "Where it runs").
6. Apply D5 if a trigger fires. Otherwise draft the D7 verdict for the
   owner.

## Rejected alternatives

**Q1 (evidence mechanism).**

- *Re-run `ci.yml`.* We rejected it because its dispatch has no inputs
  (`ci.yml:15` [V]). A re-run cannot set the knobs, and it runs every
  integration on every runner.
- *Both a new workflow and `ci.yml` re-runs.* We rejected it because two
  mechanisms give two budgets and two kinds of log to read for one
  verdict.
- *An evidence job inside `ci.yml`.* We rejected it because `ci.yml`
  "should not need to change again" (`:8-9` [V]). A job there also runs
  on every pull request unless more conditions gate it.
- *A `push` trigger on an `evidence/**` branch pattern,* so the workflow
  runs before merge. We rejected it because it widens the trigger
  surface. A dispatch on `main` after merge needs no trigger change.

**Q2 (free-running count).**

- *Keep 80 fixed and loop the test N times in the workflow.* We rejected
  it because each loop repeats the same 80 session contents (P2, limit
  1). The knob grows content and timing variety in the same minutes.
- *A seed-range knob such as `CT_EO_FREE_SEEDS=a-b`.* We rejected it
  because a range can name fewer than 40 seeds. That would cut the lane,
  and D6.3 says its count is never cut.
- *Contend mode on by default in CI.* We rejected it because it changes
  the lane that PR #119 measured. Staggered starts are also a real host
  shape, so the plain mode stays the default.
- *Tolerate hook failures in evidence mode,* so a leg runs on past a
  rule 4 event. We rejected it because it weakens the lane guard
  (`_support.py:196-207` [V]). A hook failure must stay visible.

**Q3 (line 131).**

- *Extend the re-check to `msvcrt` in this lane.* We rejected it because
  it is product code on the rule 1 surface. Its effect on Windows is not
  known until the `_same_file` evidence line exists. It is owner item O1.
- *Remove the POSIX gates at `test_hook_store.py:60` and `:69`.* We
  rejected it because `:69` calls `fcntl.flock` directly (`:79` [V]) and
  cannot run on Windows. A new Windows-only class leaves every POSIX test
  as it is.
- *A fake `msvcrt` module on POSIX.* We rejected it because it tests the
  fake, not the Windows lock path.

**Q4 (verdict shape).**

- *Close #106 automatically after a clean run.* We rejected it because
  closing #106 is an owner decision (2026-12-01 spec,
  `:1430-1433` [V]).
- *A pass or fail verdict with no residual list.* We rejected it because
  it hides what the evidence does not cover.
- *Keep #106 open with no exit condition.* We rejected it because an
  issue with no exit condition never closes. Each D7 outcome names one.

**D4 (cross-process gap).**

- *A full cross-process harness that drives `da.handle` in subprocesses.*
  We rejected it for this lane because it needs a fake CT executable and a
  new harness. It is standing residual 1 (D7).
- *Legs on a free-threaded CPython build (3.13t).* We rejected it because
  the manifest does not list one (`integration.yaml:22` [V]). Production
  does not run on it.

## Testing

Each expectation below restates a decision. The drift check that follows
maps each one back to its source.

1. **Knob default (D2).** With `CT_EO_FREE_SESSIONS` and
   `CT_EO_FREE_CONTEND` unset, the free-running lane runs 80 sessions,
   starts its threads with no barrier, and leaves the switch interval
   unchanged.
2. **Knob growth (D2).** With `CT_EO_FREE_SESSIONS=N`, the lane runs
   session seeds `0` to `N - 1` in each shape, and `ran == 2 * N`.
3. **Knob parse (D2).** `CT_EO_FREE_SESSIONS` fails at class setup on
   `"39"`, `"abc"` and `""`. It passes on `"40"` and `"400"`.
   `CT_EO_FREE_CONTEND` fails on `"2"` and `"yes"`. It passes on `"0"`
   and `"1"`.
4. **Contend mode (D2).** With `CT_EO_FREE_CONTEND=1`, each free-running
   batch thread waits at a barrier of size `n`, with a 30 s timeout,
   before `da.handle`. The lane sets the switch interval to `1e-5` and
   restores the old value afterwards. A broken barrier fails the batch
   through the `errors` path.
5. **Scheduler untouched (D2).** Under a live scheduler, no barrier
   applies. The existing `SeededSchedulerTests` pass unchanged.
6. **Log lines (D2).** The lane prints one `[progress]` line per 40
   sessions. The `[coverage]` lines and the failure message carry `N` and
   the mode.
7. **W-T1 (D3).** On Windows, with the store absent: `os.remove` on the
   lock file raises `OSError` while the test holds a handle open on it.
   After `_remove_free_lock`, and again after `prune(force=True)`, the
   free lock file still exists.
8. **W-T2 (D3).** On Windows, a held lock file survives
   `prune(force=True)`, and a second `locked(wait=0.1)` raises
   `LockTimeout`.
9. **W-T3 (D3).** On Windows, `locked(wait=0.2)` succeeds with
   `_same_file` replaced by a spy that returns `False`, and the spy has no
   calls. The test prints one `[evidence]` line with the real `_same_file`
   result and the Python version, and asserts nothing about it.
10. **POSIX unchanged (D3).** On POSIX, W-T1, W-T2 and W-T3 report as
    skipped. No existing test or gate changes.
11. **D4.** With `P = 4` spawned workers and `K` loops each (50 by
    default, `CT_EO_XPROC_ITERS` when set), and one pruner process: zero
    violations, zero timeouts, and a final counter of `P * K`. It runs on
    every runner.
12. **D4 parse.** A `CT_EO_XPROC_ITERS` value below 1, or not an integer,
    fails the test at once.
13. **Copies identical (D3, D4).** After the change,
    `diff -u integrations/docker-agent/tests/test_hook_store.py
    integrations/claude-code/tests/test_hook_store.py` exits 0: the two
    copies are byte-for-byte identical. The plan pins this exact
    `diff -u` invocation as a plan checklist item and the implementation
    re-runs it before every push (owner check folded 2026-12-05, msg
    1578832875078418566).
14. **Budget (D6).** Step M records the D4 time on every default-CI leg.
    Each is at most 15 s, or `K` drops to 20.
15. **Baseline parity (D9).** The docker-agent suite on the draft PR has
    the same failure count as on `main`.
16. **No duplicate.** Step 0 greps both test trees for
    `_remove_free_lock`, `_same_file`, `msvcrt`, `multiprocessing` and
    `setswitchinterval`, and confirms that no existing test covers W-T1,
    W-T2, W-T3 or D4. At `0d5af00` the grep finds none: the only
    `_same_file` and `msvcrt` hits are in `ct_hook_store.py` itself, and
    the only lock-exclusivity tests are the thread test and the two POSIX
    tests (P1, P2) [V]. The grep also finds three single-shot barrier
    tests: the two in P2 and one in Claude Code
    (`integrations/claude-code/tests/test_activity_delivery_cc.py:425` [V]).
    None repeats at scale or uses processes.

## Drift check: Testing against the decisions

Each Testing item is set beside the decision sentence it restates. A
mismatch would be drift.

| Item | Source sentence | Match |
|---|---|---|
| 1 | D2: "Unset and `"0"` both mean today's lane, unchanged"; "Unset means `SESSIONS` (40)" | yes |
| 2 | D2: "runs session seeds `0` to `N - 1` in each of its two shapes"; "The count assertion becomes `ran == 2 * N`" | yes |
| 3 | D2, "Parse tests": the same values, the same results | yes |
| 4 | D2, `CT_EO_FREE_CONTEND` bullets: barrier of size `n`, 30 s timeout, inside the `try`; `setswitchinterval(1e-5)`, restored in a `finally` | yes |
| 5 | D2: "The barrier applies only when no scheduler is live" | yes |
| 6 | D2, "Log lines" | yes |
| 7 | D3, W-T1, checks 1-3 | yes |
| 8 | D3, W-T2 | yes |
| 9 | D3, W-T3 and "The `_same_file` evidence line" | yes |
| 10 | D3: "On POSIX every test in the class reports as skipped. No existing test changes, and no existing gate changes." | yes |
| 11 | D4, "The workers", "The pruner", "The assertions" | yes |
| 12 | D4: "A value below 1 or not an integer fails the test at once." | yes |
| 13 | D3: "The same edit goes into" the Claude Code copy | yes |
| 14 | D6, "Default CI": the 15 s cap and the drop of `K` to 20 | yes |
| 15 | D9, order of work, step 3 | yes |
| 16 | D9, order of work, step 1 | yes |

Two decisions have no Testing item, on purpose. D1 (the workflow) is
checked by its first dispatch, and D5 and D7 are procedures for the
controller and the owner, not code.

**Check against the 2026-12-01 spec.** No decision here contradicts its
D6 outcome text (`:1425-1439` [V]). #106 stays open until the owner
decides (D7). A found window stops the work and goes to the owner (D5).
The free-running lane's "never cut" property holds, because D2 can only
grow the lane (Alignment).

## Out of scope / Open questions for the owner

**Out of scope.**

- Any product code change: O1 and O2 (D8).
- Hermes. It keeps its session state in process and has no copy of
  `ct_hook_store.py` (`test_shared_script_parity.py:68-76` [V]).
- The TypeScript hosts. They do not use `ct_hook_store.py`.
- macOS evidence legs (D1, "Matrix").
- A cross-process harness for `da.handle` (standing residual 1, D7).

**Open questions for the owner.**

- **O1.** Extend the same-file re-check to `msvcrt`? Default: not in this
  lane; recommended only if evidence shows it guards something (D8).
- **O2.** If W2 shows in the evidence, give the store-replace case its
  own issue? Default: not in this lane (D8).
- **O3.** Keep the evidence workflow after #106 closes? Default: keep
  (D8).
- **O4.** Close or keep #106, per the D7 verdict.

## Errata (2026-12-05, recorded at implementation time — ladder T4 cycle 2)

1. `:331`/`:516` say two `[progress]` lines per shape. The progress
   counter is per shape and 40 is the first multiple, so at the default
   `N = 40` each shape prints ONE `[progress]` line, not two.
2. Step 2's `if:` in the evidence workflow ships as
   `!cancelled() && steps.knobs.outcome == 'success'`, not the literal
   `always()` — a cancelled run or a failed knob-validation step no
   longer burns runner minutes, while a step-1 failure still does not
   hide step 2's evidence class.
3. `:433-439` (holder protocol: set `holder = worker_id` on entry, clear
   before unlock) IS shipped as written — the implementation initially
   drifted from it twice and both drifts were caught and fixed in the
   review ladder (commits `dc68526`..`91caea8`).
4. Replay semantics (:221-224): a replay dispatch runs step 3 on PLAIN
   legs only (contend legs print an explicit "intentionally idle" note),
   and setting exactly ONE of the two seed inputs is rejected at knob
   validation rather than silently running the normal steps.
5. Replay vs the D5 window (#128): the scheduled replay exercises the
   SCHEDULED lane with fixed seeds — different thread interleavings from
   the free-running failure that produced the #128 window (plain mode,
   seed 21). A replay "did not reproduce" therefore says nothing about
   #128; characterizing that window needs the free-running lane (with
   the D2 contend knobs) on windows-latest 3.13.
