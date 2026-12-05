# #106 Windows-class evidence — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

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

- [ ] **Step 1: Verify dual `-k` runs both tests on the local interpreter**

```bash
cd integrations/docker-agent && python3 - <<'EOF'
import subprocess, sys
cmd = [sys.executable, "-m", "unittest", "discover", "-s", "tests",
       "-p", "test_exactly_once_da.py",
       "-k", "test_no_fact_twice_with_a_target_capable_share",
       "-k", "test_randomized_sessions", "-v"]
out = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
ran = [l for l in (out.stdout + out.stderr).splitlines() if "Ran " in l]
print(ran)
EOF
```

Expected: `Ran 2 tests`. Record the result in this file (tick + the printed count + the interpreter version). If the local interpreter is not 3.9, note that CI legs 3-4 (windows 3.9) give the authoritative answer at PR CI; until then step 3 of the workflow keeps the two-`-k` form only if THIS check passed on the closest available interpreter, else pre-emptively use two separate invocations and record the deviation. (unittest has accumulated `-k` flags since 3.7 — the check confirms, it does not assume.)

- [ ] **Step 2: Duplicate-coverage grep (spec self-check 1)**

```bash
grep -rn "msvcrt\|_same_file\|cross.process\|DELETE_PENDING" \
  integrations/docker-agent/tests integrations/claude-code/tests
```

Expected: no existing test pins the Windows lock path or a cross-process lock contest (spec says the `0d5af00` grep finds none; re-confirm on the branch head).

- [ ] **Step 3: Commit nothing.** Tick the boxes, note the outcomes in the Execution log at the bottom of this file.

### Task 1: D2 parse helpers + class-knob reads (TDD)

**Files:**
- Modify: `integrations/docker-agent/tests/test_exactly_once_da.py` (module head + `setUpClass`, `:165-194`)
- Test: same file (new `KnobParseTests` class)

**Interfaces:**
- Produces: module globals `_CONTEND: bool`; class attrs `ExactlyOnceTests.free_sessions: int`, `ExactlyOnceTests.contend: bool`; helpers `_parse_free_sessions(raw: str) -> int`, `_parse_free_contend(raw: str) -> bool`. Task 2 consumes `_CONTEND`, `free_sessions`, `contend`.

- [ ] **Step 1: Write the failing parse tests** (new class after `ExactlyOnceTests`' knob code lands; place the class at file end)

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

- [ ] **Step 2: Run to verify failure**

Run: `cd integrations/docker-agent && python3 -m unittest discover -s tests -p test_exactly_once_da.py -k KnobParseTests -v`
Expected: FAIL/ERROR (`_parse_free_sessions` not defined).

- [ ] **Step 3: Implement helpers + reads.** Add `import sys` to the module imports (`:16-24` list lacks it). Next to `_parse_seed_range`, add:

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

In `setUpClass` after `cls.env_narrowed = ...` (`:194`), add:

```python
        # D2: evidence-run knobs. Unset -> today's lane. A bad value fails
        # here, at class setup, before any session runs.
        cls.free_sessions = cls.SESSIONS
        env_val = os.environ.get("CT_EO_FREE_SESSIONS")
        if env_val is not None:
            cls.free_sessions = _parse_free_sessions(env_val)
        cls.contend = False
        global _CONTEND
        env_val = os.environ.get("CT_EO_FREE_CONTEND")
        if env_val is not None:
            cls.contend = _parse_free_contend(env_val)
        _CONTEND = cls.contend
```

Set `contend` BEFORE the `global _CONTEND` assignment line so a bad value fails before the module global flips (order: parse both knobs first, then assign `_CONTEND`). Final order inside the added block: read+parse `CT_EO_FREE_SESSIONS`; read+parse `CT_EO_FREE_CONTEND` into `cls.contend`; then `_CONTEND = cls.contend`.

- [ ] **Step 4: Run to verify pass**

Run: `cd integrations/docker-agent && python3 -m unittest discover -s tests -p test_exactly_once_da.py -k KnobParseTests -v`
Expected: PASS (3 tests).

- [ ] **Step 5: Unset-env equivalence spot-check** — run the free-running lane with no knobs for one quick sanity (it is the 80-session lane, ~30 s):

Run: `cd integrations/docker-agent && python3 -m unittest discover -s tests -p test_exactly_once_da.py -k test_free_running_batches_exactly_once -v`
Expected: PASS, output ends `Ran 1 test ... OK` (this also re-pins the lane before Task 2 edits it).

- [ ] **Step 6: Commit**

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

- [ ] **Step 1: Write the failing growth/contend test** (add to `KnobParseTests`)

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

- [ ] **Step 2: Run to verify failure**

Run: `cd integrations/docker-agent && python3 -m unittest discover -s tests -p test_exactly_once_da.py -k test_free_lane_range_follows_knob -v`
Expected: FAIL (`_free_range` not defined).

- [ ] **Step 3: Implement** — in `test_free_running_batches_exactly_once`:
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

  - barrier in `batch()` (`:93-118`): before the thread block, and only on the free-running path —

```python
        barrier = None
        if _CONTEND and _SCHEDULER is None and n > 1:
            # D2 contend: align the batch's threads at one start line. The
            # wait sits inside run()'s try, so a broken barrier fails the
            # batch loudly through the existing errors path.
            barrier = threading.Barrier(n)
```

and inside `run(i)`, first line of its `try`:

```python
            try:
                if barrier is not None:
                    barrier.wait(timeout=30)
                results[i] = da.handle(payloads[i], self.env)
```

  The `_SCHEDULER is None` guard is load-bearing: a barrier under the scheduler would wait for threads the scheduler never runs (spec `:321-324`).

- [ ] **Step 4: Run to verify pass**

Run: `cd integrations/docker-agent && python3 -m unittest discover -s tests -p test_exactly_once_da.py -k test_free_running_batches_exactly_once -k KnobParseTests -k test_free_lane_range_follows_knob -v`
Expected: PASS. The free lane prints two `[progress]` lines per shape mode=plain N=40 and both `[coverage]` lines show mode=plain N=40.

- [ ] **Step 5: Contend smoke locally** (POSIX exercises the barrier too — the barrier is not Windows-specific):

Run: `cd integrations/docker-agent && CT_EO_FREE_CONTEND=1 python3 -m unittest discover -s tests -p test_exactly_once_da.py -k test_free_running_batches_exactly_once -v`
Expected: PASS; `[coverage]` lines show `mode=contend`.

- [ ] **Step 6: Commit**

```bash
git add integrations/docker-agent/tests/test_exactly_once_da.py
git commit -m "test(#106): D2 free-running lane — N growth knob, contend barrier + switch interval, progress lines"
```

### Task 3: D3 Windows lock-path tests (both copies, byte-identical)

**Files:**
- Modify: `integrations/docker-agent/tests/test_hook_store.py` (new class at file end)
- Modify: `integrations/claude-code/tests/test_hook_store.py` (SAME edit, byte-identical)

**Interfaces:**
- Consumes: `hs.fcntl`, `hs.msvcrt`, `hs.locked`, `hs.prune`, `hs._remove_free_lock`, `hs._same_file`, `hs.LockTimeout` (all module-level in `ct_hook_store.py`).
- Produces: `WINDOWS_LOCK` gate + `WindowsLockPathTests` (3 tests) in both copies. Task 4 appends to the same file and must keep byte-identity.

- [ ] **Step 1: Write the class** at the end of `integrations/docker-agent/tests/test_hook_store.py`:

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

- [ ] **Step 2: Run to verify pass (as POSIX skips)**

Run: `cd integrations/docker-agent && python3 -m unittest discover -s tests -p "test_hook_store.py" -v`
Expected: existing tests PASS unchanged; `WindowsLockPathTests` shows `skipped` ×3 (the skip is the PASS condition on POSIX — the real runs happen on the Windows CI legs).

- [ ] **Step 3: Mirror byte-identically** — copy the file over the claude-code copy:

```bash
cp integrations/docker-agent/tests/test_hook_store.py integrations/claude-code/tests/test_hook_store.py
diff -u integrations/docker-agent/tests/test_hook_store.py integrations/claude-code/tests/test_hook_store.py && echo IDENTICAL
```

Expected: `IDENTICAL`.

- [ ] **Step 4: Run claude-code copy**

Run: `cd integrations/claude-code && python3 -m unittest discover -s tests -p "test_hook_store.py" -v`
Expected: same as Step 2 (skips ×3, rest PASS).

- [ ] **Step 5: Commit**

```bash
git add integrations/docker-agent/tests/test_hook_store.py integrations/claude-code/tests/test_hook_store.py
git commit -m "test(#106): D3 Windows lock-path pins W-T1/W-T2/W-T3 + _same_file evidence line (both copies)"
```

### Task 4: D4 cross-process lock test (both copies, byte-identical)

**Files:**
- Modify: both `tests/test_hook_store.py` copies (module-level worker/pruner functions + one test in `HookStoreTests`)

**Interfaces:**
- Consumes: `hs.locked`, `hs.prune`, `hs.LockTimeout`, `hs.atomic_write` (unused here — writes are plain, all under the lock).
- Produces: `test_lock_excludes_across_processes_under_prune` in `HookStoreTests`; module-level `_xproc_worker`, `_xproc_pruner`, `_xproc_read_state`, `_xproc_write_state`, `_xproc_result_path`; env knob `CT_EO_XPROC_ITERS`.

- [ ] **Step 1: Module-level functions** (before `HookStoreTests`; spawn pickles by module reference, so they MUST be module-level):

```python
import errno
import json as _json
import multiprocessing


def _xproc_write_state(path, holder):
    # All reads/writes happen while the caller holds the lock, so plain
    # writes cannot interleave.
    with open(path, "w") as handle:
        _json.dump({"holder": holder}, handle)


def _xproc_read_state(path):
    try:
        with open(path) as handle:
            return _json.load(handle).get("holder", "none")
    except (OSError, ValueError):
        return "unreadable"


def _xproc_result_path(directory, wid):
    return os.path.join(directory, "worker-result-%d.json" % wid)


def _xproc_worker(store, marker, state_path, counter_path, directory, wid, k):
    # D4 worker: contend for the lock K times; classify errors per the
    # folded owner check (DELETE_PENDING infra vs real violation).
    violations = timeouts = infra = 0
    infra_notes = []
    done = 0
    for _ in range(k):
        try:
            lock = hs.locked(store, wait=10)
        except hs.LockTimeout:
            timeouts += 1
            continue
        with lock:
            st = _xproc_read_state(state_path)
            marker_exists = os.path.exists(marker)
            if st != "none":
                violations += 1
                infra_notes.append("entry holder=%r wid=%d" % (st, wid))
            elif marker_exists:
                # leftover marker with no recorded holder: infra, never a
                # violation
                infra += 1
                infra_notes.append("leftover marker wid=%d" % wid)
            _xproc_write_state(state_path, str(wid))
            fd = None
            try:
                fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                infra += 1
                infra_notes.append("marker EEXIST wid=%d" % wid)
            except OSError as exc:
                if getattr(exc, "winerror", None) == 5 or exc.errno in (
                        errno.EACCES, errno.EEXIST):
                    infra += 1
                    infra_notes.append("marker errno=%s wid=%d" % (exc.errno, wid))
                else:
                    raise
            if fd is not None:
                os.close(fd)
                try:
                    os.remove(marker)
                except OSError as exc:
                    infra += 1
                    infra_notes.append("remove errno=%s wid=%d" % (exc.errno, wid))
            with open(counter_path) as handle:
                n = int(handle.read().strip() or "0")
            with open(counter_path, "w") as handle:
                handle.write(str(n + 1))
            _xproc_write_state(state_path, "none")
        done += 1
    with open(_xproc_result_path(directory, wid), "w") as handle:
        _json.dump({"violations": violations, "timeouts": timeouts,
                    "infra": infra, "done": done,
                    "notes": infra_notes[:20]}, handle)


def _xproc_pruner(directory, stop_path):
    # Drives the same-file retry on POSIX (unlink free lock files); on
    # Windows the removes fail (W-T1) and the files stay.
    while not os.path.exists(stop_path):
        hs.prune(directory, force=True)
        time.sleep(0.005)
```

- [ ] **Step 2: The failing test** — add `K` parsing and the test to `HookStoreTests` (write the test first, watch it fail on `NameError: _xproc_worker` if functions were accidentally nested — then confirm the functions are module-level and re-run):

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
        for proc in workers:
            proc.start()
        for proc in workers:
            proc.join()
        with open(stop_path, "w") as handle:
            handle.write("done")
        pruner.join()
        violations = timeouts = infra = done = 0
        for wid, proc in enumerate(workers):
            self.assertEqual(proc.exitcode, 0,
                             "worker %d died (exitcode=%r)" % (wid, proc.exitcode))
            with open(_xproc_result_path(self.dir, wid)) as handle:
                res = _json.load(handle)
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

- [ ] **Step 3: Run to verify pass locally**

Run: `cd integrations/docker-agent && python3 -m unittest discover -s tests -p "test_hook_store.py" -k test_lock_excludes_across_processes_under_prune -v`
Expected: PASS; one `[evidence] xproc P=4 K=50 cycles=200 wall=...` line.

- [ ] **Step 4: Budget smoke at the evidence value**

Run: `cd integrations/docker-agent && CT_EO_XPROC_ITERS=2000 python3 -m unittest discover -s tests -p "test_hook_store.py" -k test_lock_excludes_across_processes_under_prune -v`
Expected: PASS; wall well under the 15 s budget statement (D6 Testing item 14; if over, the spec's K-drop-to-20 rule is a Step M decision, not a silent change).
Also verify the parse failure:

Run: `cd integrations/docker-agent && CT_EO_XPROC_ITERS=0 python3 -m unittest discover -s tests -p "test_hook_store.py" -k test_lock_excludes -v 2>&1 | tail -3`
Expected: FAIL with the "below 1" message.

- [ ] **Step 5: Mirror byte-identically + verify**

```bash
cp integrations/docker-agent/tests/test_hook_store.py integrations/claude-code/tests/test_hook_store.py
diff -u integrations/docker-agent/tests/test_hook_store.py integrations/claude-code/tests/test_hook_store.py && echo IDENTICAL
cd integrations/claude-code && python3 -m unittest discover -s tests -p "test_hook_store.py" -v
```

Expected: `IDENTICAL`; claude-code copy PASSes the same way.

- [ ] **Step 6: Commit**

```bash
git add integrations/docker-agent/tests/test_hook_store.py integrations/claude-code/tests/test_hook_store.py
git commit -m "test(#106): D4 cross-process lock test — holder-state protocol, infra classification, XPROC knob (both copies)"
```

### Task 5: D1 evidence workflow

**Files:**
- Create: `.github/workflows/exactly-once-evidence.yml`

**Interfaces:**
- Consumes: Task 1/2 knobs (`CT_EO_FREE_SESSIONS`, `CT_EO_FREE_CONTEND`), Task 4 knob (`CT_EO_XPROC_ITERS`), D6.4 knobs (`CT_EO_SESSION_SEEDS`, `CT_EO_SCHED_SEEDS`).
- Produces: dispatch-only workflow; replay mode via `session_seeds` + `sched_seeds` inputs.

- [ ] **Step 1: The workflow** — copy the pinned action SHAs for actions/checkout and actions/setup-python from `.github/workflows/ci.yml` (`:130-137` region) verbatim; set `persist-credentials: false`.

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

jobs:
  evidence:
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
      - name: Compute leg knobs
        run: |
          if [ "${{ matrix.mode }}" = "contend" ]; then
            N=$(( ( $((${{ inputs.free_sessions }} / 2)) / 40 ) * 40 ))
          else
            N=${{ inputs.free_sessions }}
          fi
          echo "CT_EO_FREE_SESSIONS=$N" >> "$GITHUB_ENV"
          echo "CT_EO_XPROC_ITERS=${{ inputs.xproc_iters }}" >> "$GITHUB_ENV"
      - name: "Step 1: lock primitives (D3 Windows legs, D4 every leg)"
        if: inputs.session_seeds == '' || inputs.sched_seeds == ''
        run: |
          python -m unittest discover -s tests -p "test_hook_store.py" -v
      - name: "Step 2: free-running lane (grown; contended on contend legs)"
        if: always() && (inputs.session_seeds == '' || inputs.sched_seeds == '')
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
recorded result; if it failed, step 3 becomes two `run:` blocks.)

- [ ] **Step 2: YAML sanity + no ci.yml change**

```bash
python3 -c "import yaml,sys; yaml.safe_load(open('.github/workflows/exactly-once-evidence.yml'))" && echo YAML-OK
git diff --stat origin/main -- .github/workflows/ci.yml
```

Expected: `YAML-OK`; empty diff for ci.yml. (If `yaml` is missing: `python3 -c "import ruamel.yaml"` fallback or `ruby -ryaml -e 'YAML.load_file(...)'` — record which was used.)

- [ ] **Step 3: Commit**

```bash
git add .github/workflows/exactly-once-evidence.yml
git commit -m "ci(#106): D1 dispatch-only evidence workflow — 6 legs, replay inputs, budget knobs"
```

### Task 6: Gates, parity, drift check, PR update

**Files:** none new; runs + PR body patch.

- [ ] **Step 1: Full docker-agent suite (baseline parity)**

```bash
cd integrations/docker-agent && python3 -m unittest discover -s tests -v 2>&1 | tail -5
```

Expected: all green (main baseline green). Any failure: stop, root-cause against `0d5af00` before proceeding — no "known flake" hand-waving on this lane (the lane's subject IS flakes).

- [ ] **Step 2: Claude-code copy suite**

```bash
cd integrations/claude-code && python3 -m unittest discover -s tests -p "test_hook_store.py" -v 2>&1 | tail -5
```

Expected: PASS, Windows class skipped ×3.

- [ ] **Step 3: Policy gate**

```bash
python tools/ct_ci.py policy --base origin/main
```

Expected: ok — the changed paths are all exempt (`integrations/*/tests/**`) and the workflow file is not version-gated. This confirms D9's "no version bump, no CHANGELOG" claim on the actual tree.

- [ ] **Step 4: Byte-identity final check + status hygiene**

```bash
diff -u integrations/docker-agent/tests/test_hook_store.py integrations/claude-code/tests/test_hook_store.py && echo IDENTICAL
git status --short
```

Expected: `IDENTICAL`; nothing uncommitted.

- [ ] **Step 5: Drift check (spec §"Drift check: Testing against the decisions")** — walk the spec's Testing items 1-15; each must map to a task step or a CI-leg-only item (W-T1/W-T2/W-T3/evidence line run only on Windows legs). Record the mapping in the Execution log.

- [ ] **Step 6: Push + update PR #127 body** (spec-reviewed note, plan pointer, Step 0 dual-`-k` result):

```bash
git push
gh api repos/equationalapplications/curated-thoughts-integrations/issues/127 -X PATCH -f body=@/tmp/pr127-body.md
```

PR stays DRAFT. **Merge + post-merge D1 dispatch held for owner word.**

## Execution log

(Filled tick-by-tick by the executor; Task 0 Step 1's dual-`-k` result is recorded here.)
