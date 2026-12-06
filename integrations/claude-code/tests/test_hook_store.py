"""ct_hook_store (shared with Claude Code): lock exclusivity survives prune,
safe lock / tmp housekeeping, bounded waits, the persisted breaker."""

from __future__ import annotations

import errno
import json
import multiprocessing
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HOOKS = Path(__file__).resolve().parent.parent / "hooks"
SCRIPTS = HOOKS.parent / "scripts"
for _p in (str(SCRIPTS), str(HOOKS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ct_hook_store as hs  # noqa: E402

POSIX = hs.fcntl is not None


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
                    # Spec :433-439 (restored by T4c2 M1): self-write ON
                    # ENTRY, so concurrent workers' entry checks and the
                    # marker classifier see the real holder for the whole
                    # critical section.
                    _xproc_write_state(state_path, str(wid))
                    fd = None
                    try:
                        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    except OSError as exc:
                        marker_err = getattr(exc, "winerror", None) == 5 or exc.errno in (
                            errno.EACCES, errno.EEXIST)
                        if not marker_err:
                            raise
                        # Spec :440-445: marker create errors are infra
                        # UNLESS the state shows an active OTHER holder at
                        # this moment — our own id is the expected value
                        # (we hold the lock and self-wrote on entry).
                        st2 = _xproc_read_state(state_path)
                        if st2 not in ("none", "unreadable", str(wid)):
                            violations += 1
                            notes.append("marker errno=%s wid=%d while "
                                         "holder=%r" % (exc.errno, wid, st2))
                        else:
                            infra += 1
                            notes.append("marker errno=%s wid=%d" % (exc.errno, wid))
                    if fd is not None:
                        os.close(fd)
                        try:
                            os.remove(marker)
                        except OSError as exc:
                            infra += 1
                            notes.append("remove errno=%s wid=%d" % (exc.errno, wid))
                    # T4 m3: the counter gets the same transient-error
                    # tolerance as the state file (m10) — a sharing error
                    # here would kill the worker with the state still
                    # naming it. T4c3 m1: the read happens ONCE and only
                    # the write retries — a retried read of a truncated
                    # file would silently reset the counter to 0 (a wrong
                    # final counter is a D5 stop condition).
                    with open(counter_path) as handle:
                        n = int(handle.read().strip() or "0")
                    last_err = None
                    for _ in range(3):
                        try:
                            with open(counter_path, "w") as handle:
                                handle.write(str(n + 1))
                            last_err = None
                            break
                        except OSError as exc:
                            last_err = exc
                            time.sleep(0.01)
                    if last_err is not None:
                        raise last_err
                    # T4c2 M1: our id must survive the whole section — any
                    # other value means a concurrent holder overwrote it
                    # mid-section (broken exclusion). T4c3 M2: an
                    # "unreadable" state is infra per _xproc_read_state's
                    # contract (:46-48), not a violation — a transient
                    # Windows sharing error there must not fire D5.
                    st3 = _xproc_read_state(state_path)
                    if st3 == "unreadable":
                        infra += 1
                        notes.append("exit state unreadable wid=%d" % wid)
                    elif st3 != str(wid):
                        violations += 1
                        notes.append("exit holder=%r wid=%d" % (st3, wid))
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


def _xproc_pruner(directory, stop_path, ready, passes, window_open,
                  passes_in_window):
    # Drives the same-file retry on POSIX (unlink free lock files); on
    # Windows the removes fail (W-T1) and the files stay. Ladder R2:
    # the pruner reports participation — ready fires after the first
    # pass, passes counts passes. T4c3/Coderabbit: passes that happen
    # while the parent holds the worker window open count separately
    # (passes_in_window), proving overlap. Clock stamps are NOT used:
    # time.monotonic() values are only comparable within one process
    # (Python docs), and macOS 3.9 spawn children skew against the
    # parent — a stamp-based overlap check failed there.
    while not os.path.exists(stop_path):
        hs.prune(directory, force=True)
        passes.value += 1
        if window_open.value:
            passes_in_window.value += 1
        if not ready.is_set():
            ready.set()
        time.sleep(0.005)


class HookStoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ct-hook-store-")
        self.store = os.path.join(self.dir, "s1.json")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def age(self, path, days):
        past = time.time() - days * 86400
        os.utime(path, (past, past))

    def make(self, path, days=0):
        with open(path, "w") as handle:
            handle.write("{}")
        if days:
            self.age(path, days)

    def test_prune_removes_old_stores_and_their_free_lock_files(self):
        hs.atomic_write(self.store, {"x": 1})
        with hs.locked(self.store):
            pass
        fresh = os.path.join(self.dir, "s2.json")
        hs.atomic_write(fresh, {"x": 2})
        with hs.locked(fresh):
            pass
        self.age(self.store, 40)
        hs.prune(self.dir)
        self.assertFalse(os.path.exists(self.store))
        if POSIX:  # Windows cannot unlink an open file: the lock file stays there
            self.assertFalse(os.path.exists(self.store + ".lock"))
        self.assertTrue(os.path.exists(fresh))
        self.assertTrue(os.path.exists(fresh + ".lock"))  # its store is still there

    @unittest.skipUnless(POSIX, "flock semantics")
    def test_a_held_lock_is_never_pruned_and_stays_exclusive(self):
        with hs.locked(self.store):
            hs.prune(self.dir, force=True)  # store absent, but the lock is held
            self.assertTrue(os.path.exists(self.store + ".lock"))
            with self.assertRaises(hs.LockTimeout):
                with hs.locked(self.store, wait=0.1):
                    pass

    @unittest.skipUnless(POSIX, "flock semantics")
    def test_lock_retries_when_its_file_was_unlinked_under_it(self):
        # A opens the lock file, the file is unlinked (old prune race), a
        # new file appears: the next locker must lock the file AT the path.
        lock_path = self.store + ".lock"
        with hs.locked(self.store):
            pass
        stale = os.open(lock_path, os.O_RDWR)
        os.remove(lock_path)
        try:
            hs.fcntl.flock(stale, hs.fcntl.LOCK_EX)  # holder of the orphan inode
            with hs.locked(self.store, wait=0.5):
                self.assertTrue(os.path.exists(lock_path))
                with self.assertRaises(hs.LockTimeout):
                    with hs.locked(self.store, wait=0.1):
                        pass
        finally:
            os.close(stale)

    def test_prune_removes_stale_tmp_files_only(self):
        old_tmp = os.path.join(self.dir, "s9.json.123.tmp")
        new_tmp = os.path.join(self.dir, "s8.json.124.tmp")
        self.make(old_tmp, days=2)
        self.make(new_tmp)
        hs.prune(self.dir)
        self.assertFalse(os.path.exists(old_tmp))
        self.assertTrue(os.path.exists(new_tmp))

    def test_prune_runs_at_most_once_a_day(self):
        hs.prune(self.dir)
        self.make(self.store, days=40)
        hs.prune(self.dir)
        self.assertTrue(os.path.exists(self.store))
        self.age(os.path.join(self.dir, hs.PRUNE_STAMP), 2)
        hs.prune(self.dir)
        self.assertFalse(os.path.exists(self.store))

    def test_lock_wait_is_bounded(self):
        with hs.locked(self.store):
            started = time.monotonic()
            with self.assertRaises(hs.LockTimeout):
                with hs.locked(self.store, wait=0.2):
                    pass
            self.assertLess(time.monotonic() - started, 2.0)

    def test_lock_serializes_threads(self):
        counter = {"n": 0, "max": 0, "inside": 0}

        def work():
            for _ in range(20):
                with hs.locked(self.store, wait=5):
                    counter["inside"] += 1
                    counter["max"] = max(counter["max"], counter["inside"])
                    counter["n"] += 1
                    counter["inside"] -= 1

        threads = [threading.Thread(target=work) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual((counter["n"], counter["max"]), (80, 1))

    def test_session_key(self):
        self.assertEqual(hs.session_key("abc-1_2"), "abc-1_2")
        self.assertEqual(len(hs.session_key("a/b")), 64)

    def test_breaker(self):
        now = [1000.0]
        b = hs.PersistedBreaker(os.path.join(self.dir, "b.json"), fails=2, pause=10,
                                clock=lambda: now[0])
        b.record_failure()
        self.assertFalse(b.is_open())
        b.record_failure()
        self.assertTrue(b.is_open())
        now[0] += 11
        self.assertFalse(b.is_open())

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
        ready = ctx.Event()
        passes = ctx.Value("i", 0)
        window_open = ctx.Value("i", 0)
        passes_in_window = ctx.Value("i", 0)
        pruner = ctx.Process(
            target=_xproc_pruner,
            args=(self.dir, stop_path, ready, passes, window_open,
                  passes_in_window))
        t0 = time.monotonic()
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
            # Ladder R2: start the pruner inside the guarded region — a
            # pruner that dies at spawn bootstrap fails here via
            # _stop_everything's cleanup instead of orphaning itself.
            pruner.start()
            self.assertTrue(ready.wait(timeout=60),
                            "pruner never completed a pass")
            for proc in workers:
                proc.start()
            # T4c3/Coderabbit M: open the overlap window AFTER the workers
            # exist; the pruner counts passes it completes while the
            # window is open. Clock stamps are not used — see the pruner
            # comment (cross-process monotonic comparison is invalid).
            passes_before_workers = passes.value
            window_open.value = 1
            try:
                # T3-tail fix: ONE shared deadline for all worker joins —
                # sequential per-worker budgets could cumulatively outlast
                # the workflow's 45-minute job cap and lose the D5
                # evidence output.
                join_budget = 60 + (k * p) // 10
                deadline = time.monotonic() + join_budget
                for wid, proc in enumerate(workers):
                    # m15: a hung worker must not hold a CI leg (ci.yml sets
                    # no timeout-minutes; GitHub's default is 360 min). T4c3
                    # m2: the cap scales with the cycle budget (measured
                    # ~2.4 s per 200 cycles on the slowest PR leg -> ~12 ms
                    # per cycle; 60 s base + 0.1 s per scheduled cycle gives
                    # ~3x headroom at K=2000/P=4 without letting a genuinely
                    # dead worker hold the job).
                    proc.join(timeout=max(0, deadline - time.monotonic()))
                    if proc.is_alive():
                        proc.terminate()
                        hung.append(wid)
                # Ladder R2: pin the pruner's participation BEFORE the inner
                # finally's _stop_everything() terminates any live child —
                # the pruner must exit cleanly on the stop file and have
                # completed at least one pass. _stop_everything below stays
                # as the exception-path safety net.
                window_open.value = 0
                passes_during_workers = passes.value
                with open(stop_path, "w") as handle:
                    handle.write("done")
                pruner.join(timeout=10)
                pruner_clean = not pruner.is_alive()
                if not pruner_clean:
                    pruner.terminate()
                    pruner.join(timeout=10)
                self.assertTrue(pruner_clean,
                                "pruner did not exit on the stop file")
                self.assertEqual(pruner.exitcode, 0,
                                 "pruner died (exitcode=%r)" % pruner.exitcode)
                self.assertGreater(passes_during_workers, passes_before_workers,
                                   "pruner made no passes while the workers ran")
                # T4c3/Coderabbit M: prove a pass COMPLETED while the
                # worker window was open (counted by the pruner itself —
                # no cross-process clock comparison).
                self.assertGreater(
                    passes_in_window.value, 0,
                    "no prune pass completed while the workers were running")
            finally:
                _stop_everything()
            if hung:
                self.fail("worker(s) %r hung past %d s (shared budget)"
                          % (hung, join_budget))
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
        if violations or infra:
            # T4 m2: notes are the only record of WHICH worker saw WHAT
            # (tearDown removes the directory) — surface them whenever
            # the run is not perfectly clean.
            for wid in range(p):
                for note in results[wid].get("notes") or []:
                    print("[xproc-note] wid=%d %s" % (wid, note))
        print("[evidence] xproc P=%d K=%d cycles=%d wall=%.2fs violations=%d "
              "timeouts=%d infra_errors=%d prune_calls=%d"
              % (p, k, done, wall, violations, timeouts, infra,
                 passes.value))
        self.assertEqual(
            (violations, timeouts, final, done), (0, 0, p * k, p * k),
            "platform=%s P=%d K=%d: violations=%d timeouts=%d final=%s "
            "done=%d infra=%d"
            % (sys.platform, p, k, violations, timeouts, final, done, infra))
        if hs.fcntl is not None:
            # T4 m1: on POSIX a marker error has no delete-pending
            # excuse — the stress path itself must be clean, not just
            # reported.
            self.assertEqual(infra, 0, "POSIX infra errors=%d" % infra)

    def _run_xproc_worker_once(self, wid, holder_state, pre_marker):
        # Ladder T3: deterministic in-process harness for the marker
        # classifier — no child processes, k=1, so the forced-EEXIST
        # branch runs on every platform (spec :440-445).
        state_path = os.path.join(self.dir, "unit-holder-state.json")
        counter_path = os.path.join(self.dir, "unit-counter")
        marker = os.path.join(self.dir, "unit-marker")
        _xproc_write_state(state_path, holder_state)
        with open(counter_path, "w") as handle:
            handle.write("0")
        if pre_marker:
            with open(marker, "w") as handle:
                handle.write("leftover")
        _xproc_worker(self.store, marker, state_path, counter_path,
                      self.dir, wid, 1)
        with open(_xproc_result_path(self.dir, wid)) as handle:
            return json.load(handle)

    def test_marker_create_error_with_no_other_holder_is_infra(self):
        # Pre-existing marker -> the worker's O_CREAT|O_EXCL fails with
        # EEXIST; the state names nobody but the worker itself, so the
        # spec classifies the error as infra, never a violation.
        res = self._run_xproc_worker_once(0, "none", pre_marker=True)
        self.assertEqual(res["violations"], 0)
        # T4c3/Coderabbit: the entry leftover-marker check adds infra 1
        # and the classifier MUST add its own — require >= 2 so the
        # classifier branch cannot silently stop counting.
        self.assertGreaterEqual(res["infra"], 2)
        self.assertEqual(res["done"], 1)

    def test_marker_create_error_while_other_holder_is_violation(self):
        # Forced EEXIST with the entry state naming ANOTHER holder: the
        # ENTRY check counts the violation (the classifier sees our own
        # id — we self-wrote on entry per spec :433-439 — which is the
        # expected holder).
        res = self._run_xproc_worker_once(0, "9", pre_marker=True)
        self.assertGreaterEqual(res["violations"], 1)
        self.assertGreaterEqual(res["infra"], 1)

    def test_marker_error_reclassifies_to_violation_when_other_holder_writes(self):
        # T4c2 M1: entry state "none", but ANOTHER holder's id appears at
        # the marker-error classifier re-read — simulated by a state
        # reader that answers "none" on entry, "7" at the classifier, and
        # our own id at the pre-clear guard. The CLASSIFIER (not the
        # entry check) must count the violation.
        real_read = globals()["_xproc_read_state"]
        calls = {"n": 0}

        def fake_read(path):
            calls["n"] += 1
            return {1: "none", 2: "7"}.get(calls["n"], "0")

        globals()["_xproc_read_state"] = fake_read
        try:
            res = self._run_xproc_worker_once(0, "none", pre_marker=True)
        finally:
            globals()["_xproc_read_state"] = real_read
        self.assertEqual(res["violations"], 1)
        self.assertGreaterEqual(res["infra"], 1)
        self.assertEqual(res["done"], 1)

    def test_exit_holder_overwrite_is_violation(self):
        # The pre-clear guard: our id was overwritten mid-section (the
        # third read returns "7") while the marker error itself stayed
        # infra (the second read returned our own id). The exit check
        # must count the violation.
        real_read = globals()["_xproc_read_state"]
        calls = {"n": 0}

        def fake_read(path):
            calls["n"] += 1
            return {1: "none", 2: "0"}.get(calls["n"], "7")

        globals()["_xproc_read_state"] = fake_read
        try:
            res = self._run_xproc_worker_once(0, "none", pre_marker=True)
        finally:
            globals()["_xproc_read_state"] = real_read
        self.assertEqual(res["violations"], 1)
        self.assertEqual(res["done"], 1)

    def test_exit_state_unreadable_is_infra(self):
        # T4c3 M2: a transient sharing error at the pre-clear read makes
        # _xproc_read_state return "unreadable" — infra per its contract,
        # never a violation (spec :426-445).
        real_read = globals()["_xproc_read_state"]
        calls = {"n": 0}

        def fake_read(path):
            calls["n"] += 1
            return {1: "none", 2: "0"}.get(calls["n"], "unreadable")

        globals()["_xproc_read_state"] = fake_read
        try:
            res = self._run_xproc_worker_once(0, "none", pre_marker=True)
        finally:
            globals()["_xproc_read_state"] = real_read
        self.assertEqual(res["violations"], 0)
        # T4c3/Coderabbit: entry(1) + classifier(1) infra are already in
        # the count; the exit guard MUST add its own — require >= 3 so
        # the exit branch cannot silently stop counting.
        self.assertGreaterEqual(res["infra"], 3)
        self.assertEqual(res["done"], 1)

    def test_atomic_write_unique_temp_under_contention(self):
        # D3 / Testing item 1: two threads writing one path must never
        # share a temp name, the final file must be valid JSON from one
        # writer, and no .tmp may survive.
        from unittest import mock
        target = os.path.join(self.dir, "contended.json")
        real_replace = os.replace
        seen_srcs = []
        lock = threading.Lock()

        def slow_replace(src, dst, *args, **kwargs):
            with lock:
                seen_srcs.append(src)
            time.sleep(0.002)
            return real_replace(src, dst, *args, **kwargs)

        errors = []

        def writer(wid):
            try:
                for i in range(200):
                    hs.atomic_write(target, {"writer": wid, "seq": i})
            except BaseException as exc:  # collected and asserted below
                errors.append(exc)

        with mock.patch.object(hs.os, "replace", slow_replace):
            threads = [threading.Thread(target=writer, args=(wid,))
                       for wid in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=120)
        self.assertEqual(errors, [])
        # >= 400, every name unique: a Windows runner may legitimately
        # retry a transient PermissionError (each retry gets a fresh
        # unique temp — that IS the D3 contract), so the call count can
        # exceed 400 but never repeat a name and never drop below 400.
        self.assertGreaterEqual(len(seen_srcs), 400)
        self.assertEqual(len(set(seen_srcs)), len(seen_srcs))
        with open(target, encoding="utf-8") as handle:
            final = json.load(handle)
        self.assertIn(final["writer"], (0, 1))
        self.assertEqual([n for n in os.listdir(self.dir)
                          if n.endswith(".tmp")], [])

    def test_atomic_write_retries_permission_error(self):
        # D3 / Testing item 2: PermissionError on os.replace is retried
        # up to 5 tries (20/40/80/160 ms backoff); any other OSError
        # raises after exactly one call. On final failure the temp is
        # removed and the target is byte-unchanged.
        from unittest import mock
        target = os.path.join(self.dir, "retry.json")
        with open(target, "w", encoding="utf-8") as handle:
            handle.write("original")
        real_replace = os.replace
        calls = {"n": 0}

        def flaky_replace(src, dst, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] <= 4:
                raise PermissionError(5, "Access is denied", src, dst)
            return real_replace(src, dst, *args, **kwargs)

        with mock.patch.object(hs.os, "replace", flaky_replace):
            hs.atomic_write(target, {"attempt": "k4"})
        self.assertEqual(calls["n"], 5)
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"attempt": "k4"})
        self.assertEqual([n for n in os.listdir(self.dir)
                          if n.endswith(".tmp")], [])

        calls["n"] = 0

        def always_denied(src, dst, *args, **kwargs):
            calls["n"] += 1
            raise PermissionError(5, "Access is denied", src, dst)

        with mock.patch.object(hs.os, "replace", always_denied):
            with self.assertRaises(PermissionError):
                hs.atomic_write(target, {"attempt": "k5"})
        self.assertEqual(calls["n"], 5)
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"attempt": "k4"})
        self.assertEqual([n for n in os.listdir(self.dir)
                          if n.endswith(".tmp")], [])

        calls["n"] = 0

        def not_a_permission(src, dst, *args, **kwargs):
            calls["n"] += 1
            raise IsADirectoryError(21, "Is a directory", src)

        with mock.patch.object(hs.os, "replace", not_a_permission):
            with self.assertRaises(OSError):
                hs.atomic_write(target, {"attempt": "other"})
        self.assertEqual(calls["n"], 1)
        # D3.3 / opus-review m3: the non-retry failure leaves no .tmp.
        self.assertEqual([n for n in os.listdir(self.dir)
                          if n.endswith(".tmp")], [])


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


if __name__ == "__main__":
    unittest.main()
