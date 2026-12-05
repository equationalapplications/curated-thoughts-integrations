# #106 Windows-class evidence — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Land the test/CI evidence machinery for the two exactly-once classes the POSIX D6.4 search cannot cover — the Windows lock path and true cross-thread concurrency — and the workflow that produces the #106 verdict input.

**Architecture:** Three test-file changes (D2 knobs in the docker-agent exactly-once harness; D3 Windows lock-path pins and D4 a cross-process lock test in BOTH byte-identical copies of `test_hook_store.py`) plus one new dispatch-only workflow (D1). No product code changes (D8: O1-O4 stay "not in this lane").

**Tech Stack:** Python 3.9/3.13 unittest + multiprocessing(spawn), GitHub Actions `workflow_dispatch`.

**Spec:** `docs/superpowers/specs/2026-12-05-exactly-once-windows-class-design.md` (Status: Reviewed; owner rulings msg 1578832875078418566 folded at `b0d8b01`). The plan argues from the spec; executors read both.

## Global Constraints (verbatim from the spec)

- Test and CI files ONLY: `integrations/*/tests/**` and one new `.github/workflows/exactly-once-evidence.yml`. No product file, no version bump, no CHANGELOG (tests are policy-exempt, `tools/ct_ci_policy.py:30-39` [V]).
- `CT_EO_FREE_SESSIONS` may only GROW the free-running lane: a value below `SESSIONS` (40) fails at class setup. The count assertion must keep the message "the free-running stress count is never cut".
- `CT_EO_FREE_CONTEND` accepts only unset, `"0"`, `"1"`; anything else fails at class setup. Unset/`"0"` = today's lane, byte-for-byte behavior.
- D3 tests are `skipUnless(WINDOWS_LOCK, ...)`; POSIX coverage must not change (no existing test or gate may be edited).
- D4 runs on EVERY runner (no gate). Marker errors classified `PermissionError`/`winerror 5`/`EACCES`/`EEXIST` count as `infra_errors`, never violations, unless the holder state file shows an active holder.
- Stop rule (D5): a window, a D4 violation, a wrong final counter, or a W-T1/W-T2 failure stops the lane — record, no re-run to green, route the product fix to the owner.
- Byte-identity: `diff -u integrations/docker-agent/tests/test_hook_store.py integrations/claude-code/tests/test_hook_store.py` must exit 0 after every task that touches either copy (owner check, folded 2026-12-05).
- Known broken: `gh pr edit` — patch PR bodies via `gh api repos/equationalapplications/curated-thoughts-integrations/issues/127 -X PATCH -f body=@file`.
- Merge and the post-merge D1 dispatch are HELD FOR OWNER WORD (Kurt, msg 1578832875078418566).
- Suite runs are judged by baseline parity: the docker-agent suite is green on main (`230 OK` at the PR-B baseline); any failure needs a proven pre-existing-cause receipt, not a shrug.

---

### Task 0: Step 0 verifications (no code)

**Files:** none (reads + one plan tick).

- [x] **Step 1: Verify dual `-k` runs BOTH tests on Python 3.9 AND 3.13 (owner check, M4)**

The authoritative check runs both interpreters locally via `uv`; a single
interpreter is NOT sufficient (plan round-1 finding M4). The narrowed seed
set keeps the check to seconds instead of the full 80-session lane:

```bash
cd integrations/docker-agent
for PY in 3.9 3.13; do
  uv run --python "$PY" -- python - <<PYEOF
import os, subprocess, sys
os.environ["CT_EO_SESSION_SEEDS"] = "0-0"
os.environ["CT_EO_SCHED_SEEDS"] = "0-0"
cmd = [sys.executable, "-m", "unittest", "discover", "-s", "tests",
       "-p", "test_exactly_once_da.py",
       "-k", "test_no_fact_twice_with_a_target_capable_share",
       "-k", "test_randomized_sessions", "-v"]
out = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
ran = [l for l in (out.stdout + out.stderr).splitlines() if "Ran " in l]
print(sys.version.split()[0], ran)
PYEOF
done
```

Expected on BOTH lines: `Ran 2 tests`. Record both interpreter versions +
counts in the Execution log. If 3.9 is unavailable locally (`uv` cannot
fetch it) OR either interpreter shows `Ran 1 test` (unittest prints
the singular), step 3 of the
workflow becomes TWO separate `unittest` invocations, one per test, and
that deviation is recorded here — the check does NOT wait for CI, because
PR CI (`ci.yml`) runs plain `unittest discover` with no `-k`
(`integration.yaml` `checks: test:`) and the evidence workflow runs only
post-merge, so CI cannot answer this before the code ships.

- [x] **Step 2: Compute the D6 budget from the last green main run (M3)**

The spec's formula (spec `:536-555`, quoted — do NOT re-derive):

1. From the docker-agent `windows-latest` legs (3.9 AND 3.13) of the last
   green main run, read
   `[coverage] test_free_running_batches_exactly_once: sessions=80 wall=<X>s`
   and take the larger `X`.
2. `t_w = X / 80` (seconds per session).
3. Plain-leg count `N = floor(1800 / (2 × t_w))`, rounded down to a
   multiple of 40, capped at 2,000.
4. `N < 200` → STOP and report `t_w` to the owner (not an adjust-and-go).
5. `N >= 400` → workflow default stays `"400"`. `N` in 200-360 → set the
   Task 5 `free_sessions` default to `N`.
6. Contend legs run half the plain count, floored to a multiple of 40.

```bash
RUN=$(gh run list -R equationalapplications/curated-thoughts-integrations \
  --workflow ci.yml --branch main --status success -L20 --json databaseId,headBranch \
  --jq '.[] | select(.headBranch == "main") | .databaseId')
for id in $RUN; do
  gh run view "$id" -R equationalapplications/curated-thoughts-integrations --log \
    | grep -E 'test_free_running_batches_exactly_once: sessions=80 wall=' \
    | grep -Ei 'windows' && break
done
```

(The `-L20` loop skips the case where the newest success run's discover
leg skipped docker-agent — round-2 finding m-a. Record which run id, both
`X` values, the computed `t_w` and `N`, and the resulting workflow default
in the Execution log.)

- [x] **Step 3: Record the billing case (m14, spec :534)**

```bash
gh repo view equationalapplications/curated-thoughts-integrations --json visibility --jq .visibility
```

Record `PUBLIC` or `PRIVATE` in the Execution log — the spec requires the
plan to record which case applies, because Windows runner-minute billing
differs between them and the D6 worst-case (585 runner-minutes, ≤405
Windows) is priced accordingly.

- [x] **Step 4: Duplicate-coverage grep with the spec's token list (m13)**

```bash
grep -rn "_remove_free_lock\|_same_file\|msvcrt\|multiprocessing\|setswitchinterval" \
  integrations/docker-agent/tests integrations/claude-code/tests
```

Expected: no existing test pins the Windows lock path, cross-process lock
contestation, or the contend interval (spec's self-check grep at
`2026-12-05-…-design.md` Testing preamble; round-1 review confirms none at
`0d5af00` — re-confirm on the branch head).

- [x] **Step 5: Re-verify the `[V]`-grade claims (M3b)**

Verify EVERY `[V]` cite in the SPEC (spec D9 step 1, not only the plan's
own anchors — round-2 finding m-a narrowed this once already): re-read
each `path:line-range [V]` in
`docs/superpowers/specs/2026-12-05-exactly-once-windows-class-design.md`
against the branch-head tree, then do the same for the plan's own anchors
(`test_exactly_once_da.py` :169, :174-194, :93-135, :329-377, :343,
:350-354, :356-360, :368-369, :375-377; `test_hook_store.py` :26, :61-67,
:6-12). Record "cites re-verified" here.

- [x] **Step 6: Commit nothing.** Tick the boxes, note the outcomes in the Execution log at the bottom of this file.

### Task 1: D2 parse helpers + class-knob reads (TDD)

**Files:**
- Modify: `integrations/docker-agent/tests/test_exactly_once_da.py` (module head + `setUpClass`, `:165-194`)
- Test: same file (new `KnobParseTests` class)

**Interfaces:**
- Produces: module globals `_CONTEND: bool`; class attrs `ExactlyOnceTests.free_sessions: int`, `ExactlyOnceTests.contend: bool`; helpers `_parse_free_sessions(raw: str) -> int`, `_parse_free_contend(raw: str) -> bool`. Task 2 consumes `_CONTEND`, `free_sessions`, `contend`.

- [x] **Step 1: Write the failing parse tests** (new class after `ExactlyOnceTests`' knob code lands; place the class BEFORE the `if __name__ == "__main__":` guard at the file's end, `:992-994`)

```python
class KnobParseTests(unittest.TestCase):
    def test_free_sessions_floor_and_garbage_fail(self):
        for raw in ("39", "abc", ""):
            with self.assertRaises((ValueError, TypeError)):
                _parse_free_sessions(raw)

    def test_free_sessions_floor_and_valid_pass(self):
        self.assertEqual(_parse_free_sessions("40"), 40)
        self.assertEqual(_parse_free_sessions("400"), 400)

    def test_free_contend_only_0_or_1(self):
        for raw in ("2", "yes"):
            with self.assertRaises(ValueError):
                _parse_free_contend(raw)
        self.assertIs(_parse_free_contend("0"), False)
        self.assertIs(_parse_free_contend("1"), True)
```

- [x] **Step 2: Run to verify failure**

Run: `cd integrations/docker-agent && python3 -m unittest discover -s tests -p test_exactly_once_da.py -k KnobParseTests -v`
Expected: FAIL/ERROR (`_parse_free_sessions` not defined).

- [x] **Step 3: Implement helpers + reads.** Add `import sys` to the module imports (`:16-24` list lacks it). Next to `_parse_seed_range`, add:

```python
def _parse_free_sessions(raw):
    # D2: the free-running lane may only GROW; the floor is SESSIONS.
    n = int(raw)
    if n < ExactlyOnceTests.SESSIONS:
        raise ValueError(
            "CT_EO_FREE_SESSIONS=%r is below the floor SESSIONS=%d"
            % (raw, ExactlyOnceTests.SESSIONS))
    return n


def _parse_free_contend(raw):
    if raw not in ("0", "1"):
        raise ValueError("CT_EO_FREE_CONTEND=%r is not '0' or '1'" % (raw,))
    return raw == "1"
```

ALSO add the module-level default next to the existing `_SCHEDULER = None`
(`:165`), so `batch()` can read `_CONTEND` before any `setUpClass` has run
(m7 — without it, `-k SeededSchedulerTests` alone raises `NameError`):

```python
_CONTEND = False
```

And declare the class-level defaults on `ExactlyOnceTests` (next to
`SESSIONS = 40` at `:169`), so knob-reading tests do not depend on
`setUpClass` having run (m8):

```python
    free_sessions = SESSIONS
    contend = False
```

In `setUpClass` after `cls.env_narrowed = ...` (`:194`), add:

```python
        # D2: evidence-run knobs. Unset -> today's lane. A bad value fails
        # here, at class setup, before any session runs.
        cls.free_sessions = cls.SESSIONS
        env_val = os.environ.get("CT_EO_FREE_SESSIONS")
        if env_val is not None:
            cls.free_sessions = _parse_free_sessions(env_val)
        env_val = os.environ.get("CT_EO_FREE_CONTEND")
        parsed = False
        if env_val is not None:
            parsed = _parse_free_contend(env_val)
        cls.contend = parsed
        global _CONTEND
        _CONTEND = parsed
```

Both knobs parse BEFORE the module global flips, so a bad `CONTEND` value
never half-configures the class.

- [x] **Step 4: Run to verify pass**

Run: `cd integrations/docker-agent && python3 -m unittest discover -s tests -p test_exactly_once_da.py -k KnobParseTests -v`
Expected: PASS (3 tests).

- [x] **Step 5: Unset-env equivalence spot-check** — run the free-running lane with no knobs for one quick sanity (it is the 80-session lane, ~30 s):

Run: `cd integrations/docker-agent && python3 -m unittest discover -s tests -p test_exactly_once_da.py -k test_free_running_batches_exactly_once -v`
Expected: PASS, output ends `Ran 1 test ... OK` (this also re-pins the lane before Task 2 edits it).

- [x] **Step 6: Commit**

```bash
git add integrations/docker-agent/tests/test_exactly_once_da.py
git commit -m "test(#106): D2 knob parse — free-sessions floor, contend flag (parse tests first)"
```

### Task 2: D2 free-running lane growth + contend mode + log lines

**Files:**
- Modify: `integrations/docker-agent/tests/test_exactly_once_da.py` (`batch()` threads branch `:113-118`, `run()` `:99-105`, free-running test `:329-377`)

**Interfaces:**
- Consumes: `_CONTEND`, `free_sessions`, `contend` (Task 1).
- Produces: barrier-gated free-running batches under `CT_EO_FREE_CONTEND=1`; `[progress]` lines; grown session range.

- [x] **Step 1: Write the failing growth/contend test** (add to `KnobParseTests`)

```python
    def test_free_lane_range_follows_knob(self):
        cls = ExactlyOnceTests
        # Construct with a REAL method name: TestCase(methodName) requires
        # the method to exist.
        inst = cls("test_free_running_batches_exactly_once")
        old = (cls.free_sessions, cls.contend)
        cls.free_sessions, cls.contend = 40, False
        try:
            self.assertEqual(list(inst._free_range()), list(range(40)))
            cls.free_sessions = 80
            self.assertEqual(len(inst._free_range()), 80)
        finally:
            cls.free_sessions, cls.contend = old
```

…which requires a tiny helper `_free_range` on `ExactlyOnceTests` returning `range(self.free_sessions)`. Write the helper test-first in `KnobParseTests` as above, run it (FAIL: no attribute), then add:

```python
    def _free_range(self):
        # D2: seeds 0..N-1 per shape. Vacuity guards keep seeds 0-39 fixed.
        return range(self.free_sessions)
```

- [x] **Step 2: Run to verify failure**

Run: `cd integrations/docker-agent && python3 -m unittest discover -s tests -p test_exactly_once_da.py -k test_free_lane_range_follows_knob -v`
Expected: FAIL (`_free_range` not defined).

- [x] **Step 3: Implement** — in `test_free_running_batches_exactly_once`:
  - `for seed in range(self.SESSIONS):` → `for seed in self._free_range():` (`:343`)
  - per-shape progress counter: initialize `done = 0` next to `kinds = Counter()`; after `ran += 1` and `done += 1`, print:

```python
                if done % 40 == 0:
                    print("[progress] test_free_running_batches_exactly_once "
                          "shape=%s mode=%s N=%d done=%d"
                          % (shape, "contend" if self.contend else "plain",
                             self.free_sessions, done))
```

  - count assertion `:368-369` → `self.assertEqual(ran, 2 * self.free_sessions, "the free-running stress count is never cut")`; final `[coverage]` line `:375-377` gains `mode=%s` and prints `2 * self.free_sessions`; failure message `:350-354` gains `mode=%s`; per-shape `[coverage]` `:356-360` gains `mode=%s` and prints `self.free_sessions` where it printed `self.SESSIONS`.
  - contend wrapper around the whole body after `t0 = time.monotonic()`:

```python
        old_interval = sys.getswitchinterval()
        try:
            if self.contend:
                # D2 contend: more frequent thread switches interleave more
                # Python steps (platform behavior).
                sys.setswitchinterval(1e-5)
            ...existing body indented one level...
        finally:
            sys.setswitchinterval(old_interval)
```

  - barrier in `batch()` (`:93-118`): AT FUNCTION SCOPE, immediately after
    `sched = _SCHEDULER` (`:108`) — NOT inside the `else:` branch (m6: a
    barrier variable created in the `else` branch leaves the scheduled
    path's `run` closure referencing an unbound name, and the
    `except BaseException` at `:102` converts that `NameError` into a
    silent per-call failure of every scheduled batch) —

```python
        barrier = None
        if _CONTEND and sched is None and n > 1:
            # D2 contend: align the batch's threads at one start line. The
            # wait sits inside run()'s try, so a broken barrier fails the
            # batch loudly through the existing errors path. The sched
            # guard keeps scheduled lanes barrier-free: a barrier under the
            # scheduler would wait for threads the scheduler never runs.
            barrier = threading.Barrier(n)
```

and inside `run(i)`, first line of its `try`:

```python
            try:
                if barrier is not None:
                    barrier.wait(timeout=30)
                results[i] = da.handle(payloads[i], self.env)
```

  The `sched is None` local guard is load-bearing (the module global is
  read once into `sched` at `:108`): a barrier under the scheduler would
  wait for threads the scheduler never runs, so the scheduled lanes must
  never see it. And the failure is LOUD, not silent: a `NameError` on an
  unbound barrier name would land in the `errors` path at `:119-130`
  and fail the batch visibly (round-2 n-b wording fix).

- [x] **Step 4: Run to verify pass**

Run: `cd integrations/docker-agent && python3 -m unittest discover -s tests -p test_exactly_once_da.py -k test_free_running_batches_exactly_once -k KnobParseTests -k test_free_lane_range_follows_knob -v`
Expected: PASS. With N=40 the lane prints one `[progress]` line per shape
(two total — the counter is per shape and 40 is the first multiple; spec
erratum recorded for the controller: the spec's "two `[progress]` lines
per shape" at :331/:516 overcounts by 2x at N=40), and both `[coverage]`
lines show mode=plain N=40.

- [x] **Step 5: Contend smoke locally** (POSIX exercises the barrier too — the barrier is not Windows-specific):

Run: `cd integrations/docker-agent && CT_EO_FREE_CONTEND=1 python3 -m unittest discover -s tests -p test_exactly_once_da.py -k test_free_running_batches_exactly_once -v`
Expected: PASS; `[coverage]` lines show `mode=contend`.

- [x] **Step 6: Commit**

```bash
git add integrations/docker-agent/tests/test_exactly_once_da.py
git commit -m "test(#106): D2 free-running lane — N growth knob, contend barrier + switch interval, progress lines"
```

### Task 3: D3 Windows lock-path tests (both copies, byte-identical)

**Files:**
- Modify: `integrations/docker-agent/tests/test_hook_store.py` (new class BEFORE the `if __name__ == "__main__":` guard at the file's end, `:148-149`)
- Modify: `integrations/claude-code/tests/test_hook_store.py` (SAME edit, byte-identical)

**Interfaces:**
- Consumes: `hs.fcntl`, `hs.msvcrt`, `hs.locked`, `hs.prune`, `hs._remove_free_lock`, `hs._same_file`, `hs.LockTimeout` (all module-level in `ct_hook_store.py`).
- Produces: `WINDOWS_LOCK` gate + `WindowsLockPathTests` (3 tests) in both copies. Task 4 appends to the same file and must keep byte-identity.

- [x] **Step 1: Write the class** in `integrations/docker-agent/tests/test_hook_store.py`, immediately BEFORE the `if __name__ == "__main__":` guard (`:148-149`, n16):

```python
WINDOWS_LOCK = hs.fcntl is None and hs.msvcrt is not None


@unittest.skipUnless(WINDOWS_LOCK, "msvcrt lock path (Windows only)")
class WindowsLockPathTests(unittest.TestCase):
    """D3: pin the Windows lock-path asymmetry and its premise. On POSIX
    every test here reports as skipped; no POSIX test changes."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ct-hook-store-win-")
        self.store = os.path.join(self.dir, "s1.json")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_free_lock_file_is_never_removed_on_windows(self):
        # W-T1. Check 1 pins the OS premise itself (an open file cannot be
        # unlinked); checks 2-3 pin our remover and the pruner against it.
        with hs.locked(self.store):
            pass
        lock_path = self.store + ".lock"
        self.assertTrue(os.path.exists(lock_path))
        self.assertFalse(os.path.exists(self.store))
        fd = os.open(lock_path, os.O_RDWR)
        try:
            with self.assertRaises(OSError):
                os.remove(lock_path)
        finally:
            os.close(fd)
        hs._remove_free_lock(lock_path)
        self.assertTrue(os.path.exists(lock_path))
        hs.prune(self.dir, force=True)
        self.assertTrue(os.path.exists(lock_path))

    def test_held_lock_survives_prune_and_stays_exclusive_on_windows(self):
        # W-T2: the body of the POSIX test at the top of this file, on the
        # msvcrt path.
        with hs.locked(self.store):
            hs.prune(self.dir, force=True)
            self.assertTrue(os.path.exists(self.store + ".lock"))
            with self.assertRaises(hs.LockTimeout):
                with hs.locked(self.store, wait=0.1):
                    pass

    def test_locked_takes_no_same_file_recheck_on_windows(self):
        # W-T3: pins ct_hook_store.py:131 as it reads today. If owner item
        # O1 ever lands, this test fails on purpose and O1 must update it.
        lock_path = self.store + ".lock"
        with hs.locked(self.store):
            pass
        calls = []
        real = hs._same_file

        def spy(fd, path):
            calls.append((fd, path))
            return False

        hs._same_file = spy
        try:
            with hs.locked(self.store, wait=0.2):
                pass
        finally:
            hs._same_file = real
        self.assertEqual(calls, [])
        fd = os.open(lock_path, os.O_RDWR)
        try:
            truth = hs._same_file(fd, lock_path)
        finally:
            os.close(fd)
        print("[evidence] windows _same_file(fresh lock)=%s python=%d.%d.%d"
              % (truth, sys.version_info[0], sys.version_info[1],
                 sys.version_info[2]))
```

- [x] **Step 2: Run to verify pass (as POSIX skips)**

Run: `cd integrations/docker-agent && python3 -m unittest discover -s tests -p "test_hook_store.py" -v`
Expected: existing tests PASS unchanged; `WindowsLockPathTests` shows `skipped` ×3 (the skip is the PASS condition on POSIX — the real runs happen on the Windows CI legs).

- [x] **Step 3: Mirror byte-identically** — copy the file over the claude-code copy:

```bash
cp integrations/docker-agent/tests/test_hook_store.py integrations/claude-code/tests/test_hook_store.py
diff -u integrations/docker-agent/tests/test_hook_store.py integrations/claude-code/tests/test_hook_store.py && echo IDENTICAL
```

Expected: `IDENTICAL`.

- [x] **Step 4: Run claude-code copy**

Run: `cd integrations/claude-code && python3 -m unittest discover -s tests -p "test_hook_store.py" -v`
Expected: same as Step 2 (skips ×3, rest PASS).

- [x] **Step 5: Commit**

```bash
git add integrations/docker-agent/tests/test_hook_store.py integrations/claude-code/tests/test_hook_store.py
git commit -m "test(#106): D3 Windows lock-path pins W-T1/W-T2/W-T3 + _same_file evidence line (both copies)"
```

### Task 4: D4 cross-process lock test (both copies, byte-identical)

> **SUPERSEDED (ladder T4c2/c3/T3-delta, commits `91caea8`-`e7218dc`):** the
> shipped `tests/test_hook_store.py` (both copies, byte-identical) is the
> source of truth — the worker self-writes on entry per spec :433-439, the
> marker classifier reads spec :440-445 at create-failure time, the exit
> guard + unreadable/infra rules differ, the pruner carries ready/pass
> stamps, and five classifier unit tests pin the detectors. Re-executing
> this plan from the block below rebuilds a superseded version.

**Files:**
- Modify: both `tests/test_hook_store.py` copies (module-level worker/pruner functions + one test in `HookStoreTests`)

**Interfaces:**
- Consumes: `hs.locked`, `hs.prune`, `hs.LockTimeout`, `hs.atomic_write` (unused here — writes are plain, all under the lock).
- Produces: `test_lock_excludes_across_processes_under_prune` in `HookStoreTests`; module-level `_xproc_worker`, `_xproc_pruner`, `_xproc_read_state`, `_xproc_write_state`, `_xproc_result_path`; env knob `CT_EO_XPROC_ITERS`.

- [x] **Step 1: Module-level functions** (before `HookStoreTests`; spawn pickles by module reference, so they MUST be module-level). FIRST add `errno`, `json` and `multiprocessing` to the TOP import block (`:6-12`) — imports live at the top, not mid-file (n19; `json` is new to this file, so no `_json` alias is needed):

```python
def _xproc_write_state(path, holder):
    # All reads/writes happen while the caller holds the lock, so plain
    # writes cannot interleave. One bounded retry rides out a transient
    # Windows sharing error (m10: an OSError here must not kill the worker).
    last = None
    for _ in range(3):
        try:
            with open(path, "w") as handle:
                json.dump({"holder": holder}, handle)
            return
        except OSError as exc:
            last = exc
            time.sleep(0.01)
    raise last


def _xproc_read_state(path):
    # Returns the holder id, "none", or "unreadable". ONLY a parsed holder
    # other than "none" counts as a violation (m10); "unreadable" is
    # classified infra by the caller.
    for _ in range(3):
        try:
            with open(path) as handle:
                return json.load(handle).get("holder", "none")
        except (OSError, ValueError):
            time.sleep(0.01)
    return "unreadable"


def _xproc_result_path(directory, wid):
    return os.path.join(directory, "worker-result-%d.json" % wid)


def _xproc_worker(store, marker, state_path, counter_path, directory, wid, k):
    # D4 worker: contend for the lock K times; classify errors per the
    # folded owner check (DELETE_PENDING infra vs real violation).
    violations = timeouts = infra = 0
    notes = []
    done = 0
    _worker_error = None
    try:
        for _ in range(k):
            try:
                # hs.locked(...) BUILDS a context manager; the wait loop and
                # LockTimeout fire inside the with (round-1 finding M1).
                with hs.locked(store, wait=10):
                    st = _xproc_read_state(state_path)
                    marker_exists = os.path.exists(marker)
                    if st not in ("none", "unreadable"):
                        violations += 1
                        notes.append("entry holder=%r wid=%d" % (st, wid))
                    elif st == "unreadable":
                        infra += 1
                        notes.append("state unreadable wid=%d" % wid)
                    elif marker_exists:
                        # leftover marker with no recorded holder: infra,
                        # never a violation
                        infra += 1
                        notes.append("leftover marker wid=%d" % wid)
                    _xproc_write_state(state_path, str(wid))
                    fd = None
                    try:
                        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    except FileExistsError:
                        infra += 1
                        notes.append("marker EEXIST wid=%d" % wid)
                    except OSError as exc:
                        if getattr(exc, "winerror", None) == 5 or exc.errno in (
                                errno.EACCES, errno.EEXIST):
                            infra += 1
                            notes.append("marker errno=%s wid=%d" % (exc.errno, wid))
                        else:
                            raise
                    if fd is not None:
                        os.close(fd)
                        try:
                            os.remove(marker)
                        except OSError as exc:
                            infra += 1
                            notes.append("remove errno=%s wid=%d" % (exc.errno, wid))
                    with open(counter_path) as handle:
                        n = int(handle.read().strip() or "0")
                    with open(counter_path, "w") as handle:
                        handle.write(str(n + 1))
                    _xproc_write_state(state_path, "none")
                    done += 1
                # R2: the sleep sits OUTSIDE the with (one indent level
                # out): it opens a gap AFTER release in which a 10 ms
                # poller can win. Inside the lock it only lengthens the
                # hold and starves waiters worse (Windows 3.9 rounds a
                # 1 ms sleep up to ~15 ms of hold time).
                time.sleep(0.001)
            except hs.LockTimeout:
                timeouts += 1
    except BaseException as exc:
        # n-d: record WHY the worker died; the re-raise still sets a
        # nonzero exitcode so the parent's exitcode check fires too.
        _worker_error = repr(exc)
        raise
    finally:
        # M1: the result file is written even if the worker dies mid-loop.
        # n-d: a dying worker records the exception repr, not a bare None.
        with open(_xproc_result_path(directory, wid), "w") as handle:
            json.dump({"violations": violations, "timeouts": timeouts,
                       "infra": infra, "done": done,
                       "error": _worker_error, "notes": notes[:20]}, handle)


def _xproc_pruner(directory, stop_path):
    # Drives the same-file retry on POSIX (unlink free lock files); on
    # Windows the removes fail (W-T1) and the files stay.
    while not os.path.exists(stop_path):
        hs.prune(directory, force=True)
        time.sleep(0.005)
```

- [x] **Step 2: The test (n17, honest label: this test CHARACTERIZES existing primitives — it passes on its first run; its TDD value is the parse-guard and the fixture, and its real evidence duty starts on the Windows CI legs)** — add `K` parsing and the test to `HookStoreTests`:

```python
    def test_lock_excludes_across_processes_under_prune(self):
        raw = os.environ.get("CT_EO_XPROC_ITERS")
        if raw is None:
            k = 50
        else:
            k = int(raw)  # not an integer -> the test fails right here
            self.assertGreaterEqual(k, 1, "CT_EO_XPROC_ITERS=%r is below 1" % raw)
        p = 4
        ctx = multiprocessing.get_context("spawn")
        marker = os.path.join(self.dir, "inside")
        state_path = os.path.join(self.dir, "holder-state.json")
        counter_path = os.path.join(self.dir, "counter")
        stop_path = os.path.join(self.dir, "workers-done")
        with open(counter_path, "w") as handle:
            handle.write("0")
        _xproc_write_state(state_path, "none")
        workers = [ctx.Process(target=_xproc_worker,
                               args=(self.store, marker, state_path,
                                     counter_path, self.dir, wid, k))
                   for wid in range(p)]
        pruner = ctx.Process(target=_xproc_pruner, args=(self.dir, stop_path))
        t0 = time.monotonic()
        pruner.start()
        hung = []

        def _stop_everything():
            # m-c: EVERY still-alive child gets terminated and reaped —
            # multiprocessing joins non-daemon children at interpreter
            # exit, so a single survivor would hold the CI leg until the
            # job limit. The stop file is written FIRST (a live pruner
            # would exit on seeing it), then we join briefly and
            # terminate any child that ignored it (round-3 n-1: the
            # terminate is deliberate, the comment no longer implies we
            # rely on the file alone).
            try:
                with open(stop_path, "w") as handle:
                    handle.write("done")
            except OSError:
                pass
            for child in [pruner] + workers:
                if child.pid is None:  # n-1: never started — join would raise
                    continue
                if child.is_alive():
                    child.terminate()  # terminate live children first,
                child.join(timeout=10)  # then reap (round-4 n-a wording)

        try:
            for proc in workers:
                proc.start()
            try:
                for wid, proc in enumerate(workers):
                    # m15: a hung worker must not hold a CI leg (ci.yml sets
                    # no timeout-minutes; GitHub's default is 360 min).
                    proc.join(timeout=300)
                    if proc.is_alive():
                        proc.terminate()
                        hung.append(wid)
            finally:
                _stop_everything()
            if hung:
                self.fail("worker(s) %r hung past 300 s" % (hung,))
            results = {}
            for wid, proc in enumerate(workers):
                # n-2 (round-4): read the result file IF IT EXISTS before
                # the exitcode assert, so the failure message carries the
                # worker's own error. A worker killed before its bootstrap
                # (spawn failure, unpickle error) writes no file — then
                # res is empty and the exitcode assertion fires.
                path = _xproc_result_path(self.dir, wid)
                if os.path.exists(path):
                    with open(path) as handle:
                        res = json.load(handle)
                else:
                    res = {"error": "no result file"}
                results[wid] = res
                self.assertEqual(proc.exitcode, 0,
                                 "worker %d died (exitcode=%r, error=%r)"
                                 % (wid, proc.exitcode, res.get("error")))
        except BaseException:
            # m15: a start() failure must not orphan live children.
            _stop_everything()
            raise
        violations = timeouts = infra = done = 0
        for wid in range(p):
            res = results[wid]
            violations += res["violations"]
            timeouts += res["timeouts"]
            infra += res["infra"]
            done += res["done"]
        with open(counter_path) as handle:
            final = int(handle.read().strip())
        wall = time.monotonic() - t0
        print("[evidence] xproc P=%d K=%d cycles=%d wall=%.2fs violations=%d "
              "timeouts=%d infra_errors=%d"
              % (p, k, done, wall, violations, timeouts, infra))
        self.assertEqual(
            (violations, timeouts, final, done), (0, 0, p * k, p * k),
            "platform=%s P=%d K=%d: violations=%d timeouts=%d final=%s "
            "done=%d infra=%d"
            % (sys.platform, p, k, violations, timeouts, final, done, infra))
```

Note: `int(raw)` raising `ValueError` on garbage fails the test at once (spec: "a value below 1 or not an integer fails the test at once") — keep it un-wrapped.

- [x] **Step 3: Run to verify pass locally**

Run: `cd integrations/docker-agent && python3 -m unittest discover -s tests -p "test_hook_store.py" -k test_lock_excludes_across_processes_under_prune -v`
Expected: PASS; one `[evidence] xproc P=4 K=50 cycles=200 wall=...` line.

- [x] **Step 4: Budget smoke (M5 correction: the 15 s cap applies to the DEFAULT K=50 on default-CI legs, not to K=2000)**

Step 3's run IS the default-K budget number: record its wall time in the
Execution log — it must be well under 15 s (D6 Testing item 14); if not,
stop and consult the spec's K-drop rule, do not silently shrink anything.
Also a K=2000 local smoke for the evidence workflow's own runtime
expectation:

Run: `cd integrations/docker-agent && CT_EO_XPROC_ITERS=2000 python3 -m unittest discover -s tests -p "test_hook_store.py" -k test_lock_excludes_across_processes_under_prune -v`
Expected: PASS; record the wall time in the Execution log (informational; the evidence leg budget is a Step M measurement).
Also verify the parse failure:

Run: `cd integrations/docker-agent && CT_EO_XPROC_ITERS=0 python3 -m unittest discover -s tests -p "test_hook_store.py" -k test_lock_excludes -v 2>&1 | tail -3`
Expected: FAIL with the "below 1" message.

- [x] **Step 5: Mirror byte-identically + verify**

```bash
cp integrations/docker-agent/tests/test_hook_store.py integrations/claude-code/tests/test_hook_store.py
diff -u integrations/docker-agent/tests/test_hook_store.py integrations/claude-code/tests/test_hook_store.py && echo IDENTICAL
cd integrations/claude-code && python3 -m unittest discover -s tests -p "test_hook_store.py" -v
```

Expected: `IDENTICAL`; claude-code copy PASSes the same way.

- [x] **Step 6: Commit**

```bash
git add integrations/docker-agent/tests/test_hook_store.py integrations/claude-code/tests/test_hook_store.py
git commit -m "test(#106): D4 cross-process lock test — holder-state protocol, infra classification, XPROC knob (both copies)"
```

### Task 5: D1 evidence workflow

> **SUPERSEDED (ladder T3-tail/T4, commits `91caea8`-`e7218dc`):** the
> shipped `.github/workflows/exactly-once-evidence.yml` is the source of
> truth — it adds the 9-digit/2^63 input guards, the 2000-cap on both
> budget knobs, the replay-pair rejection, the PYTHONUNBUFFERED setting,
> the replay-note step (after checkout), and the plain-only gate on
> step 3. Re-executing this plan from the block below rebuilds a
> superseded version.

**Files:**
- Create: `.github/workflows/exactly-once-evidence.yml`

**Interfaces:**
- Consumes: Task 1/2 knobs (`CT_EO_FREE_SESSIONS`, `CT_EO_FREE_CONTEND`), Task 4 knob (`CT_EO_XPROC_ITERS`), D6.4 knobs (`CT_EO_SESSION_SEEDS`, `CT_EO_SCHED_SEEDS`).
- Produces: dispatch-only workflow; replay mode via `session_seeds` + `sched_seeds` inputs.

- [x] **Step 1: The workflow** — copy the pinned action SHAs for actions/checkout and actions/setup-python from `.github/workflows/ci.yml` (`:130-137` region) verbatim; set `persist-credentials: false`.

```yaml
name: exactly-once-evidence

# D1: dispatch-only. Never runs on push or pull_request. Dispatching
# requires the file on the default branch, so evidence runs happen on
# main after the PR merges (D9).
on:
  workflow_dispatch:
    inputs:
      free_sessions:
        description: "CT_EO_FREE_SESSIONS for plain legs (contend legs get half, floored to a multiple of 40)"
        required: false
        default: "400"
      xproc_iters:
        description: "CT_EO_XPROC_ITERS for the cross-process lock test"
        required: false
        default: "2000"
      session_seeds:
        description: "Replay input (D5). Set together with sched_seeds to run ONLY step 3."
        required: false
        default: ""
      sched_seeds:
        description: "Replay input (D5)."
        required: false
        default: ""

# R1-b (round 3): concurrency at COLUMN 0 — a sibling of `on:` and
# `jobs:`. Round 2's fold put it under `workflow_dispatch:`, which accepts
# only `inputs`, so the unknown key made the file undispatchable. Per-ref
# group per spec :247-248.
concurrency:
  group: exactly-once-evidence-${{ github.ref }}
  cancel-in-progress: false

jobs:
  evidence:
    # M2: least privilege and the D6 hard cap (GitHub's default job limit
    # is 360 min, which would blow the 270-runner-minute budget).
    permissions:
      contents: read
    timeout-minutes: 45
    strategy:
      fail-fast: false
      matrix:
        include:
          - { os: windows-latest, python: "3.9", mode: plain }
          - { os: windows-latest, python: "3.13", mode: plain }
          - { os: windows-latest, python: "3.9", mode: contend }
          - { os: windows-latest, python: "3.13", mode: contend }
          - { os: ubuntu-24.04, python: "3.13", mode: plain }
          - { os: ubuntu-24.04, python: "3.13", mode: contend }
    runs-on: ${{ matrix.os }}
    defaults:
      run:
        working-directory: integrations/docker-agent
        shell: bash
    env:
      CT_EO_FREE_CONTEND: ${{ matrix.mode == 'contend' && '1' || '0' }}
    steps:
      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683 # v4.2.2 (pinned, same as ci.yml:130)
        with:
          persist-credentials: false
      - uses: actions/setup-python@0b93645e9fea7318ecaed2b359559ac225c90a2b # v5.3.0 (pinned, same as ci.yml:134)
        with:
          python-version: ${{ matrix.python }}
      - name: Validate and compute leg knobs
        id: knobs
        # m12: inputs NEVER interpolate into run: scripts (injection
        # surface); they pass through env: and get validated here. A
        # free_sessions below 80 would give contend legs N=0, which the
        # D2 parse rejects at class setup — so require >= 80 up front.
        # n-e: a value like "0400" is REJECTED (leading zero — bash $(( ))
        # would read it as octal); plain digits only.
        env:
          FREE_SESSIONS: ${{ inputs.free_sessions }}
          XPROC_ITERS: ${{ inputs.xproc_iters }}
        run: |
          case "$FREE_SESSIONS" in
            ''|*[!0-9]*|0*) echo "free_sessions must be digits, no leading zero" >&2; exit 1 ;;
          esac
          case "$XPROC_ITERS" in
            ''|*[!0-9]*|0*) echo "xproc_iters must be digits, no leading zero" >&2; exit 1 ;;
          esac
          if [ "$FREE_SESSIONS" -lt 80 ]; then
            echo "free_sessions must be >= 80 (contend legs need >= 40)" >&2
            exit 1
          fi
          if [ "${{ matrix.mode }}" = "contend" ]; then
            N=$(( ( (FREE_SESSIONS / 2) / 40 ) * 40 ))
          else
            N=$FREE_SESSIONS
          fi
          echo "CT_EO_FREE_SESSIONS=$N" >> "$GITHUB_ENV"
          echo "CT_EO_XPROC_ITERS=$XPROC_ITERS" >> "$GITHUB_ENV"
      - name: "Step 1: lock primitives (D3 Windows legs, D4 every leg)"
        if: inputs.session_seeds == '' || inputs.sched_seeds == ''
        run: |
          python -m unittest discover -s tests -p "test_hook_store.py" -v
      - name: "Step 2: free-running lane (grown; contended on contend legs)"
        # m-d: runs after a step-1 FAILURE (!cancelled) but never after the
        # knob-validation step failed — a red leg must not spend runner
        # time on default knobs.
        if: ${{ !cancelled() && steps.knobs.outcome == 'success' && (inputs.session_seeds == '' || inputs.sched_seeds == '') }}
        run: |
          python -m unittest discover -s tests -p "test_exactly_once_da.py" \
            -k test_free_running_batches_exactly_once -v
      - name: "Step 3: scheduled replay only (D5)"
        if: inputs.session_seeds != '' && inputs.sched_seeds != ''
        env:
          CT_EO_SESSION_SEEDS: ${{ inputs.session_seeds }}
          CT_EO_SCHED_SEEDS: ${{ inputs.sched_seeds }}
        run: |
          python -m unittest discover -s tests -p "test_exactly_once_da.py" \
            -k test_no_fact_twice_with_a_target_capable_share \
            -k test_randomized_sessions -v
```

(`<PIN-FROM-ci.yml>` was resolved: the pinned SHAs above are read from
`ci.yml:130`/`:134`. The dual `-k` form in step 3 depends on Task 0 Step 1's
recorded result; if it failed, step 3 becomes two `run:` blocks. Step 2
uses `!cancelled()` rather than the spec's literal `if: always()` (n20):
both run the lane after a step-1 failure — the spec's intent, "one failure
does not hide the other class" — but `!cancelled()` also skips it when the
RUN is cancelled (e.g. a superseding dispatch), which `always()` would
not. This is a recorded mechanical deviation, spec-letter vs intent.)

- [x] **Step 2: YAML sanity + schema lint + no ci.yml change (m-1)**

`yaml.safe_load` alone accepts structurally-invalid workflows (it passed
round 2's misplaced `concurrency:`), so ALSO run a schema-aware lint:

```bash
python3 -c "import yaml,sys; yaml.safe_load(open('.github/workflows/exactly-once-evidence.yml'))" && echo YAML-OK
# m-1b: choose the tool by whether it is INSTALLED, not by whether the
# first one passed — an `||` fallback would turn an actionlint FAILURE
# into a check-jsonschema pass.
if command -v actionlint >/dev/null; then
  actionlint .github/workflows/exactly-once-evidence.yml
elif command -v check-jsonschema >/dev/null; then
  check-jsonschema --builtin-schema vendor.github-workflows .github/workflows/exactly-once-evidence.yml
else
  echo "STOP: no workflow linter available" >&2
  exit 1
fi
git diff --stat origin/main -- .github/workflows/ci.yml
```

Expected: `YAML-OK`; the schema lint passes (record WHICH tool ran —
install `actionlint` if absent; the schema check is what rejects a
misplaced key like `concurrency` under `workflow_dispatch:`); empty diff
for ci.yml. (If neither lint tool is available and cannot be installed,
STOP and report — an unlinted workflow file must not ship; record the
blocker.)

- [x] **Step 3: Commit**

```bash
git add .github/workflows/exactly-once-evidence.yml
git commit -m "ci(#106): D1 dispatch-only evidence workflow — 6 legs, replay inputs, budget knobs"
```

### Task 6: Gates, parity, drift check, PR update

**Files:** none new; runs + PR body patch.

- [x] **Step 1: Full docker-agent suite (baseline parity)**

```bash
cd integrations/docker-agent && python3 -m unittest discover -s tests -v 2>&1 | tail -5
```

Expected: all green (main baseline green). Any failure: stop, root-cause against `0d5af00` before proceeding — no "known flake" hand-waving on this lane (the lane's subject IS flakes).

- [x] **Step 2: Claude-code copy suite**

```bash
cd integrations/claude-code && python3 -m unittest discover -s tests -p "test_hook_store.py" -v 2>&1 | tail -5
```

Expected: PASS, Windows class skipped ×3.

- [x] **Step 3: Policy gate**

```bash
python tools/ct_ci.py policy --base origin/main
```

Expected: ok — the changed paths are all exempt (`integrations/*/tests/**`) and the workflow file is not version-gated. This confirms D9's "no version bump, no CHANGELOG" claim on the actual tree.

- [x] **Step 4: Byte-identity final check + status hygiene**

```bash
diff -u integrations/docker-agent/tests/test_hook_store.py integrations/claude-code/tests/test_hook_store.py && echo IDENTICAL
git status --short
```

Expected: `IDENTICAL`; nothing uncommitted.

- [x] **Step 5: Drift check (spec §"Drift check: Testing against the decisions")** — walk the spec's Testing items 1-15; each must map to a task step or a CI-leg-only item (W-T1/W-T2/W-T3/evidence line run only on Windows legs). Record the mapping in the Execution log.

- [x] **Step 6: Push + update PR #127 body** (spec-reviewed note, plan pointer, Step 0 dual-`-k` result, AND the two standing errata from the Execution log — the `[progress]` count erratum and the `!cancelled()`/knobs-gate deviation, round-2 n-f):

```bash
git push
gh api repos/equationalapplications/curated-thoughts-integrations/issues/127 -X PATCH -f body=@/tmp/pr127-body.md
```

PR stays DRAFT. **Merge + post-merge D1 dispatch held for owner word.**

### Task 7: Step M — post-push CI measurements (M5)

**Files:** none new; reads the draft PR's `ci.yml` run + records results.
The spec's D9 step 3 makes this a REQUIRED lane step, not a nicety.

- [x] **Step 1: Wait for the draft PR's CI run to complete, then collect the D4 times on all 12 legs**

```bash
COMMIT=$(git rev-parse HEAD)
gh run list -R equationalapplications/curated-thoughts-integrations \
  --commit "$COMMIT" --workflow ci.yml --json databaseId --jq '.[0].databaseId'
gh run watch <RUN_ID> -R equationalapplications/curated-thoughts-integrations --exit-status
gh run view <RUN_ID> -R equationalapplications/curated-thoughts-integrations --log \
  | grep -E '\[evidence\] xproc'
```

Rules (m-b): select the run BY COMMIT, with NO status filter — the D5
gate needs to see the run even when it FAILED, and the branch carries
earlier green docs-only runs that a `--status success` filter would
wrongly return. Wait with `gh run watch`. A MISSING
`[evidence] xproc` line on any of the 12 legs counts as a FAILURE of this
step, not as silence.

Rule (D6 / Testing item 14): every leg's D4 time must be at most 15 s at
default K=50. If any leg exceeds it, K drops to 20 as a RECORDED change
(new commit, message states the leg and the measured time) — never silent.
If a leg is STILL over 15 s at K=20, Step M STOPS and reports the times
to the owner (spec `:526-527`).

- [x] **Step 2: Record the first Windows results**

From the same run's logs, grep and record in the Execution log:
`W-T1`/`W-T2`/`W-T3` outcomes on windows 3.9 and 3.13, and the
`[evidence] windows _same_file(fresh lock)=...` line from each. These are
the FIRST Windows data points; they are not yet the verdict (the verdict
comes from the post-merge D1 dispatch).

- [x] **Step 3: Apply the stop gate before merge (D5)**

If W-T1 or W-T2 failed on any leg (a false premise), or any exactly-once
lane reported a window, or D4 counted a violation / wrong final counter:
STOP — record the case per D5, open the linked issue, route the product
fix to the owner, and do NOT ask for merge. If clean: baseline parity
confirmed (Task 6 Step 1 vs this run), proceed to the merge ask (HELD FOR
OWNER WORD).

- [ ] **Step 4: Post-merge (on owner word only): dispatch the D1 evidence run**

```bash
gh workflow run exactly-once-evidence.yml \
  -R equationalapplications/curated-thoughts-integrations
```

One run (D6 "Expected number of evidence runs: One"). Then draft the D7
verdict from the run's `[coverage]`/`[progress]`/`[evidence]` lines and
post it to #106 for the owner. THE DISPATCH ITSELF IS HELD FOR OWNER WORD
(Kurt, msg 1578832875078418566).

## Execution log

(Filled tick-by-tick by the executor; Task 0 Step 1's dual-`-k` result is
recorded here.)

**Standing errata the controller must carry forward (round-2 n-f):**

- SPEC ERRATUM (unfixed in the spec by design): the spec's "two
  `[progress]` lines per shape" (:331, :516) overcounts at N=40 — the
  counter is per shape and 40 is the first multiple, so ONE line per
  shape prints. Mirrored here from Task 2 Step 4 per round-2 finding n-f;
  the PR #127 body must carry the same note.
- Spec deviation RECORD: step 2 of the evidence workflow uses
  `!cancelled() && steps.knobs.outcome == 'success'` where the spec's
  literal text says `if: always()` (round-2 n20 acceptance + m-d gate) —
  spec intent "one failure does not hide the other class" is preserved;
  a cancelled RUN and a failed knob-validation step no longer burn
  runner minutes. Carry into the PR #127 body at Task 6 Step 6.

**Execution log — Task 0 (Step 0 verifications), 2026-12-05, controller-run:**

- Step 1 (dual `-k`, owner check M4): PASS on BOTH interpreters via `uv` —
  Python 3.9.25: `Ran 2 tests in 0.126s` rc=0; Python 3.13.15: `Ran 2 tests
  in 0.150s` rc=0 (narrowed seeds `0-0`, sanitized env). No deviation:
  workflow step 3 keeps the SINGLE dual-`-k` invocation.
- Step 2 (D6 budget, M3): source run `47529324218` — the newest green
  `ci.yml` run on main whose docker-agent discover legs carry the line
  (merge commit of PR #125, 2026-12-05T14:13Z; runs `-L20` scan: only this
  run's windows legs print the `[coverage]` line). Windows values:
  3.9 `wall=16.45s`, 3.13 `wall=13.35s` → larger `X = 16.45`;
  `t_w = 16.45/80 = 0.205625 s/session`; `N_raw = floor(1800/(2·t_w)) =
  4376` → floored to 4360 → capped at 2000 → **`N = 2000`**. `N >= 400` →
  **Task 5 workflow default stays `"400"`** (no adjustment needed; no
  STOP — `t_w` is ~15x under the N<200 threshold). Measurement note:
  `gh run view --log` returns EMPTY (rc=0) for these runs; logs were read
  per-job via the jobs API (`gh api .../actions/jobs/<id>/logs`) — 3.9 job
  `145702799186`, 3.13 job `145702799249`.
- Step 3 (billing case, m14): repo visibility = **PUBLIC** — the D6
  worst-case (585 runner-minutes, ≤405 Windows) prices at public-repo
  Windows runner minutes (×2 multiplier vs Linux).
- Step 4 (duplicate-coverage grep, m13): grep returned ZERO matches (rc=1)
  across `integrations/docker-agent/tests` + `integrations/claude-code/tests`
  at branch head `3cf950e` — no existing test pins the Windows lock path,
  cross-process lock contestation, or the contend interval. Confirms the
  round-1 review finding at `0d5af00`.
- Step 5 (`[V]` cite re-verification, M3b): ALL spec `[V]` cites re-verified
  at head `3cf950e` — 73 unique cites (58 automated path:line-range
  resolution + 15 re-resolved manually after the checker's bare-`:N`
  inheritance mis-assigned sibling paths; every re-resolved cite confirmed
  OK against the real file, incl. the `hooks/ct_wisdom_da.py` and
  `hooks/ct_hook_store.py` homes and the 2026-12-01 spec doc). Plan's own
  anchors verified line-exact: `test_exactly_once_da.py` :169 (`SESSIONS =
  40`), :174-194 (setUpClass), :93-135 (batch/run), :329-377, :343, :350-354,
  :356-360, :368-369, :375-377; `test_hook_store.py` :26 (`HookStoreTests`
  class), :61-67 (POSIX held-lock test), :6-12 (import block), guard at
  :148-149. **Cites re-verified — zero drift.**
- Step 6: per the task text, NOTHING committed for Task 0; the ticks +
  this log fold into the branch at the Task 6 docs commit. Task 0 outcome:
  **all green — proceed to Task 1.**

**Execution log — Tasks 1-6, 2026-12-05, subagent-driven (superpowers:subagent-driven-development):**

- Commits: `db502e9` (T1, haiku, $0.019) → `0196c90` (T2, sonnet, $0.333) →
  `3504d87` (T3, haiku, $0.019) → `19ef493` (T4, sonnet, $0.284 + $0.347
  resume, cap overrun +$0.147 ledgered) → `63a40b2` (T5, haiku, $0.014 +
  $0.018 resume). Two mid-task permission blocks (cp grant gap; actionlint
  grant gap) finished by controller-run gates + same-session resumes;
  both children correctly refused to improvise. Reviewer finding on the
  Task-4 K=0 quote (missing `%r` quotes) corrected in the scratch report.
- Independent reviewer (sonnet, $0.431): **VERDICT: APPROVE** — full-diff
  conformance vs plan, all suites re-run green (`Ran 19 tests in 27.972s
  OK`; 13/13 both copies skipped=3; diff -u empty; YAML-OK; actionlint
  clean), all four controller adjudications ruled sound; findings 1-2
  MINOR non-blocking (quote verbatim fixed; 3504d87 lacks Co-Authored-By
  trailer — accepted, plan does not require it).
- **Task 6 gate receipts (controller-run):** Step 1 full docker-agent
  suite `Ran 251 tests in 49.998s / OK (skipped=3)` exit 0 — suite green,
  zero failures, parity holds by the D9 rule (same failure count as
  main's green runs). CORRECTION (T4c2 m4): the earlier shorthand
  "main baseline 230 + 21 new" does not decompose against `origin/main`
  (which has 249 `def test_` in `integrations/docker-agent/tests`, 243
  outside the non-discovered `tests/host`) — the parity claim rests on
  the RUN receipts (green, zero failures, same-discovery suite), not
  that arithmetic. Step 2
  claude-code copy `Ran 13 tests in 1.160s / OK (skipped=3)` exit 0.
  Step 3 policy `ok [architecture] / ok [compat] / ok [versions]` exit 0
  — confirms no version bump / no CHANGELOG needed. Step 4 `diff -u`
  IDENTICAL, tree clean.
- **Drift check (Step 5) — spec Testing items → implementation mapping:**
  1 knob-default → T2 GREEN default run (mode=plain N=40) + T0 Step 1;
  2 knob-growth → T2 `test_free_lane_range_follows_knob` (40→80);
  3 knob-parse → T1 KnobParseTests (39/abc/"" reject; 40/400 accept;
  contend 2/yes reject, 0/1 accept); 4 contend-mode → T2 barrier(n, 30s),
  switch-interval 1e-5 + restore, errors path + local contend smoke
  (mode=contend receipts); 5 scheduler-untouched → SeededSchedulerTests
  unchanged, in the 251-OK run; 6 log-lines → T2 [progress] per-40 +
  [coverage]/failure carry mode+N (with the spec erratum: one line per
  shape at N=40); 7-9 W-T1/W-T2/W-T3 → T3 WindowsLockPathTests, CI-leg
  only (POSIX-skipped locally); 10 POSIX-unchanged → T3 Steps 2/4 +
  T6 Steps 1-2 skipped=3 receipts; 11 D4 → T4 xproc test, every runner
  (local P=4 K=50 clean); 12 D4-parse → controller K=0 receipt (exit 1,
  `CT_EO_XPROC_ITERS='0' is below 1`) + read-verified un-wrapped guard;
  13 copies-identical → T6 Step 4 diff -u IDENTICAL (re-run per commit);
  14 budget-D6 → Step M (Task 7) item, CI-leg only — local default-K
  0.46-0.74s ≪ 15s; 15 baseline-parity → T6 Step 1 (`Ran 251 tests OK`,
  zero failures — arithmetic superseded by the corrected receipt above);
  16 no-duplicate → T0 Step 4 grep (zero matches).
  ALL items map to a landed task step or a CI-leg-only item — no drift.
- Task 6 Step 6: push + PR #127 body update (with the two standing
  errata) executed by the controller immediately after this commit.

**Execution log — Task 7 (Step M) + review ladder, 2026-12-05, controller:**

- Step M (PR CI run `47556396098` on `4ee51c1`): D4 xproc `[evidence]` line on
  ALL 12 docker-agent+claude-code legs — wall 0.28–2.39 s, violations=0
  timeouts=0 infra_errors=0 → **cap 15 s met, NO K-drop** (K stays 50).
  First Windows W-T1/W-T2 results: PASSED on both 3.9.13 and 3.13.17 legs
  (the failing job's 251-test run had exactly ONE failure — the free-running
  lane; the lock-path pins held). First W-T3 result:
  `[evidence] windows _same_file(fresh lock)=True` printed on all 4 Windows
  legs — the no-recheck behavior is confirmed live (test fails by design
  when O1 lands). CodeQL success; all 14 open code-scanning alerts
  pre-existing (2026-10-26, none on our files).
- Task 7 (Step M) measurements happened on PR CI runs, recorded BY COMMIT:
  the primary record is run `47556396098` on head `4ee51c1` (12/12 legs
  clean, first Windows W-T1/T2/T3 results, and the D5 window below);
  push-triggered runs on later ladder-fix heads re-sampled D4 — run
  `47560966961` on `67f74a1` FULLY GREEN (12/12 legs 0.30-2.61 s,
  violations=0, prune_calls 45-196 visible on CI; W-T3 evidence line on
  all 4 Windows legs; win-3.13 free-running lane PASSED — the window is
  intermittent). The authoritative D4 verdict remains the post-merge D1
  dispatch (Step 4, owner-gated).
- **D5 STOP (real window):** `docker-agent (windows-latest, 3.13)` failed
  `fact visible twice in s21: ['f09', 'f12']` — free-running lane, PLAIN
  mode (knobs unset = main's exact pre-lane behavior), seed 21. Per D5:
  recorded, NO re-run to green, product fix routes to the owner. This PR
  ships zero product code; the plain-mode path is behaviorally identical to
  main — the window is evidence FOR the lane design, and it is the first
  CI-caught plain-mode reproduction of #106. Baseline parity formally
  broken pending owner ruling → merge ask HELD FOR OWNER WORD.
  D5 ROUTING (T4c3/Coderabbit): the window is filed as issue **#128**
  (full record: lane, mode, seed, assertion, CI run), linked from #106
  (comment 7445449447). REPLAY OUTCOME: the scheduled replay of the seed-21
  case requires a post-merge D1 dispatch (workflow_dispatch needs the file
  on the default branch) — HOLD recorded; it runs on owner word only.
- Review ladder (owner-directed 3-3 cycle; plan-review convergence counted
  as the satisfied first Opus round): T1.5 rung 1 haiku/high — APPROVE WITH
  NITS ($0.023); both MINORs declined with receipts (infra-not-asserted =
  deliberate plan design, infra is a reported measurement not a gate;
  "stale tags" premise wrong — the plan doc carrying those keys is committed
  in this PR). T1.5 rung 2 sonnet/xhigh — REQUEST CHANGES ($0.345) with ONE
  REAL MAJOR: the D4 test never verified pruner participation (a pruner dead
  at bootstrap left violations=0 and an overstated evidence line). FIXED:
  pruner now reports participation (ctx.Event ready signal + ctx.Value pass
  count), the ready-wait pins a live pruner before workers start (inside the
  guarded region so cleanup always runs), the success path pins clean stop
  exit + exitcode==0 + ≥1 pass BEFORE the inner finally's
  `_stop_everything()` (placement matters — the first insert landed after
  the finally and the pruner was always reaped with SIGTERM/-15; caught by
  the controller gate re-run and repaired), and the evidence line carries
  `prunes=N` (local receipts: 69-75 passes). MINOR fixed: the evidence
  workflow's knob-validation step now rejects exactly-one-of-two replay
  seed inputs (fail-loud, matching the D2 knob philosophy).
- Execution-log CORRECTION (T3 m1): the evidence field is
  `prune_calls=N` (not `prunes=N` as written above), and the plan's
  Task 4 and Task 5 code blocks are superseded by the shipped code at
  `dc68526`-`4730d1f` — the shipped tests are the source of
  truth for the marker classifier and the pruner participation pins
  (ready signal, pass count, clean exit). T4 M1 REORDERED the protocol:
  the marker create runs BEFORE the worker self-writes the state file,
  so the spec :440-445 classifier re-read reflects what OTHER holders
  wrote (a self-write first made the violation branch unreachable —
  caught by the T4 review, pinned by the new reclassification unit
  test). SUPERSEDED (T4c2/c3): the shipped protocol is the spec's —
  self-write ON ENTRY, marker-error classifier on other-holder id,
  pre-clear overwrite guard (see the spec errata block and the T4c2/c3
  fix commits `91caea8`/`67f74a1`+). The plan text above is the converged review
  artifact and is kept as-written for the record. T3 also added a
  `tearDownClass` that resets the `_CONTEND` module global (m2) and a
  workflow comment noting the claude-code copy is covered by the
  byte-identity gate, not run directly (m3); m4 (explicit `if:` on
  steps 1/3) was DECLINED — behavior-identical today, the suggested form
  changes failure-interaction semantics, and the recorded erratum pins
  the explicit knob-outcome shape on step 2 only.
- Both byte-identical copies re-mirrored and re-verified (`diff -u` empty);
  actionlint + YAML OK after the workflow edit; docker-agent
  `test_hook_store.py` 13 OK both copies; full-suite run surfaced ONE
  failure in `test_hook_events.py` (untouched by this lane) — STASH-VERIFIED
  to fail identically on clean HEAD, survives a clean TMPDIR → environmental
  (HOME-level dogfood-brain state feeding the "without CT" hook),
  pre-existing, routes to the owner as an environment note, not a diff
  defect.
