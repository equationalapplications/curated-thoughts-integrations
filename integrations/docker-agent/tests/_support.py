"""Shared test support: import paths, a fake `ct`, payload builders.

The fake replaces the four CT entry points the adapter reaches through the
vendored modules (discovery, capability probe, recall, match), so no `ct`
binary, brain or network is touched. Stdlib only.
"""

from __future__ import annotations

import atexit
import contextlib
import inspect
import json
import logging
import os
import random
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

TESTS = Path(__file__).resolve().parent
INTEGRATION = TESTS.parent

HOOKS = INTEGRATION / "hooks"
SCRIPTS = INTEGRATION / "scripts"
for _p in (str(SCRIPTS), str(HOOKS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ct_wisdom  # noqa: E402
import ct_wisdom_da  # noqa: E402
import ct_wisdom_live  # noqa: E402

# A real project directory (hermes 0.6.5: activity targets need a project
# root marker on disk). Every payload's cwd defaults to it.
PROJECT = os.path.realpath(tempfile.mkdtemp(prefix="ct-da-project-"))
atexit.register(shutil.rmtree, PROJECT, True)
os.makedirs(os.path.join(PROJECT, ".git"))
for _rel in ("src/a.py", "src/b.py", "src/billing/invoice.py", "README.md", "README",
             "docs/x.md", "Makefile", "a/b.py", "x.py", "f1", "f2", "f3", "f4", "f5",
             "f6", "f7", "x", "fleet.md"):
    os.makedirs(os.path.dirname(os.path.join(PROJECT, _rel)), exist_ok=True)
    open(os.path.join(PROJECT, _rel), "a").close()


# The scripted `ct` needs a real file: the ct.json cache records its size and
# mtime, and records nothing for a missing file.
FAKE_CT = os.path.join(PROJECT, "fake-ct")
open(FAKE_CT, "w").close()


def fact(fid, title=None, text=None, provenance="user_stated", supersedes=None, score=0.8):
    return {"id": fid, "title": title or ("Title " + fid), "text": text or ("Text of " + fid),
            "provenance": provenance, "supersedes": list(supersedes or []), "score": score}


class FakeCT:
    """Scripted CT. `match` maps a query to a list of facts (or a callable
    query -> facts); `recall` is the bootstrap's wiki entries."""

    PATH = FAKE_CT

    def __init__(self, recall=(), match=None, corrections=None, fail=None,
                 discover=True, capable=True, honor_exclude=True, brief=None,
                 brief_capable=None, brief_fail=None, flags=None,
                 probe_sets_flags=None):
        self.recall = list(recall)
        self.match = match if match is not None else {}
        self.corrections = corrections or {}
        self.fail = fail          # failure class returned by match, or None
        self.discover = discover
        self.capable = capable
        self.honor_exclude = honor_exclude
        self.calls = []           # (kind, query, max_n, exclude)
        self.kinds = []           # (kind, cwd) of each match (Task 10)
        # (path, answer) passed to settle_flag_exit (spec 2026-12-01 D1/D2).
        self.settled = []
        # Paths holding the "flags failed" mark: set only by a (True, True)
        # settle, like the real memo's `_targets_failed`.
        self.marked = set()
        # What the check probe (`probe_match_help`) answers: (capable, flags),
        # or None for "said nothing" (timeout / OSError).
        self.check_answer = (True, True)
        # The in-process target-flag memo answer (None: unknown → probe).
        self.flags = flags
        # Honest-probe pattern (Tasks 8/9): when not None, the capability
        # probe LEARNS this answer into the target-flag memo, like the real
        # `has_match_capability` fills `_targets`.
        self.probe_sets_flags = probe_sets_flags
        # `brief` is a ct_wisdom.Brief (or None); the brief is capable when
        # one is scripted unless brief_capable says otherwise.
        self.brief = brief
        self.brief_capable = (brief is not None) if brief_capable is None else brief_capable
        self.brief_fail = brief_fail   # failure class returned by run_brief
        # `_call_match` caches the signature answer per callable, keyed on
        # the callable currently installed (minor 8: a test reassigning
        # `fake.match` after the first call must not get a stale answer).
        self._match_sig_cache = (None, None)

    def has_brief_capability(self, path):
        self.calls.append(("brief_probe", None, None, None))
        return self.brief_capable

    def run_brief(self, path, cwd):
        self.calls.append(("brief", None, None, None))
        if self.brief_fail:
            return None, self.brief_fail
        return self.brief, None

    def discover_ct(self, env=None):
        self.calls.append(("discover", None, None, None))
        return (self.PATH, None) if self.discover else (None, None)

    def has_target_flags(self, path):
        self.calls.append(("target_flags", None, None, None))
        return self.flags

    def settle_flag_exit(self, path, answer):
        self.settled.append((path, answer))
        if path == self.PATH:
            self.flags = None if answer is None else False
        if answer == (True, True):
            self.marked.add(path)

    def targets_failed(self, path):
        return path in self.marked and self.flags is False

    def probe_match_help(self, path):
        self.calls.append(("check", None, None, None))
        return self.check_answer

    def new_hook(self):
        """A new hook process: an empty in-process memo (spec item 3)."""
        self.flags = None
        self.marked.clear()

    def has_match_capability(self, path):
        self.calls.append(("probe", None, None, None))
        if self.probe_sets_flags is not None:
            self.flags = self.probe_sets_flags  # the honest probe learns the flags
        return self.capable

    def recall_wiki(self, path, query):
        self.calls.append(("recall", query, None, None))
        return [(f["title"], f["text"], f["id"]) for f in self.recall], None

    def match_wisdom(self, path, text, max_n, exclude, kind=None, cwd=None):
        self.calls.append(("match", text, max_n, list(exclude)))
        self.kinds.append((kind, cwd))
        # honest report: same decision as the real match_wisdom
        sent = kind is not None and (
            kind != "path" or ct_wisdom.root_cwd_ok(cwd, path, os.environ))
        if self.fail:
            return None, self.fail, sent
        facts = self._call_match(text, kind) if callable(self.match) else self.match.get(text, [])
        if self.honor_exclude:
            facts = [f for f in facts if f["id"] not in exclude]
        corr = self.corrections.get(text, []) if isinstance(self.corrections, dict) else []
        return {"entries": [dict(f) for f in facts][:max_n],
                "corrections": [dict(c) for c in corr], "gate": "semantic-v1:test"}, None, sent

    def _call_match(self, text, kind):
        # D6.1: pass kind= only when the callable can actually BIND
        # (text, kind=kind) — a bindable `kind` parameter (positional-or-keyword
        # or keyword-only) or a **kwargs catch-all. A positional-only `kind`
        # slot and a one-parameter callable that already receives the query in
        # that slot (the pre-D6.1 contract) fall back to the query-only call;
        # exceptions raised while RUNNING the script are the test's business
        # and are never caught here. The binding trial is inspected once per
        # callable, keyed on the callable currently installed: a test
        # reassigning `fake.match` after the first call gets a fresh
        # trial, never a stale answer. The cache stores the CALLABLE ITSELF,
        # not its id(): a stored id() could be recycled after the old
        # callable is freed (CR 4770559947), while the stored strong
        # reference pins the object and makes an identity collision
        # impossible for the cache's lifetime.
        cached_fn, accepts = self._match_sig_cache
        if cached_fn is not self.match:
            try:
                inspect.signature(self.match).bind(text, kind=kind)
                accepts = True
            except (TypeError, ValueError):
                accepts = False
            self._match_sig_cache = (self.match, accepts)
        return (self.match(text, kind=kind) if accepts
                else self.match(text))

    def queries(self, kind="match"):
        return [c[1] for c in self.calls if c[0] == kind]


@contextlib.contextmanager
def captured_hook_failures():
    """T4-fold MAJOR: capture the adapter's swallowed hook failures.

    Production `da.handle` NEVER raises: its `except Exception` logs
    `"wisdom-da: hook failed"` and returns None (ct_wisdom_da.py). A caller
    that only reads the return value therefore sees a crashed hook call as a
    clean None (which falls back to the raw tool_response). This attaches a
    temporary DEBUG-level handler to `da.logger` for the session under test
    and yields the list of captured "hook failed" records; the lane asserts
    it stays empty. A hook call that logs `hook failed` fails the lane; a
    None return without a logged failure still falls back to the raw tool
    response.
    """
    records = []

    class _Capture(logging.Handler):
        def emit(self, record):
            message = record.getMessage()
            # Classified store I/O failures are still failures (spec D4.4).
            if ("wisdom-da: hook failed" in message
                    or "wisdom-da: store io failed" in message):
                records.append(record)

    logger = ct_wisdom_da.logger
    handler = _Capture(level=logging.DEBUG)
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)


@contextlib.contextmanager
def patched(fake):
    saved = (ct_wisdom.discover_ct, ct_wisdom_live.has_match_capability,
             ct_wisdom.recall_wiki, ct_wisdom_live.match_wisdom,
             ct_wisdom.has_brief_capability, ct_wisdom.run_brief,
             ct_wisdom_live.has_target_flags, ct_wisdom_live.settle_flag_exit,
             ct_wisdom_live.probe_match_help, ct_wisdom_live.targets_failed)
    ct_wisdom.has_brief_capability = fake.has_brief_capability
    ct_wisdom.run_brief = fake.run_brief
    ct_wisdom.discover_ct = fake.discover_ct
    ct_wisdom_live.has_match_capability = fake.has_match_capability
    ct_wisdom.recall_wiki = fake.recall_wiki
    ct_wisdom_live.match_wisdom = fake.match_wisdom
    ct_wisdom_live.has_target_flags = fake.has_target_flags
    ct_wisdom_live.settle_flag_exit = fake.settle_flag_exit
    ct_wisdom_live.probe_match_help = fake.probe_match_help
    ct_wisdom_live.targets_failed = fake.targets_failed
    try:
        yield fake
    finally:
        (ct_wisdom.discover_ct, ct_wisdom_live.has_match_capability,
         ct_wisdom.recall_wiki, ct_wisdom_live.match_wisdom,
         ct_wisdom.has_brief_capability, ct_wisdom.run_brief,
         ct_wisdom_live.has_target_flags, ct_wisdom_live.settle_flag_exit,
         ct_wisdom_live.probe_match_help, ct_wisdom_live.targets_failed) = saved


class Env:
    """A temp data dir and the env view a hook would see."""

    def __init__(self, **extra):
        self.root = tempfile.mkdtemp(prefix="ct-da-test-")
        self.env = {"DOCKER_AGENT_DATA_DIR": self.root, "PATH": os.environ.get("PATH", ""),
                    "HOME": os.environ.get("HOME", self.root)}
        self.env.update(extra)

    @property
    def wdir(self):
        return ct_wisdom_da.wisdom_dir(self.env)

    def store(self, sid):
        return ct_wisdom_da.load_store(self.wdir, sid)

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


def prime_brief(env, brief=False):
    """Record the brief capability in ct.json, as an earlier session would
    have (user_prompt_submit never probes for it)."""
    ct_wisdom_da.write_ct_cache(env.wdir, env.env, FAKE_CT, brief=brief)


# ---------------------------------------------------------------------------
# payload builders (shapes recorded from the pinned binary, spec P5-P7, P15)
# ---------------------------------------------------------------------------

BASE_MESSAGES = [
    {"role": "system", "content": "You are a test agent."},
    {"role": "system", "content": "## Filesystem Tools\n...", "cache_control": True},
]


def llm(sid, messages=None, iteration=1, cwd=PROJECT, agent="root"):
    msgs = [dict(m) for m in (messages if messages is not None else BASE_MESSAGES)]
    if messages is None:
        msgs.append({"role": "user", "content": "hello"})
    return {"hook_event_name": "before_llm_call", "session_id": sid, "cwd": cwd,
            "agent_name": agent, "iteration": iteration, "model_id": "mock/m",
            "messages": msgs}


def prompt(sid, text, event="user_prompt_submit"):
    return {"hook_event_name": event, "session_id": sid, "cwd": PROJECT,
            "agent_name": "root", "prompt": text}


_IDS = [0]


def tool(sid, name="read_file", args=None, response="file text\n", category="filesystem",
         error=False, cwd=PROJECT, use_id=None):
    if use_id is None:  # the host gives every tool call its own id
        _IDS[0] += 1
        use_id = "call_auto_%d" % _IDS[0]
    payload = {"hook_event_name": "tool_response_transform", "session_id": sid, "cwd": cwd,
               "agent_name": "root", "tool_name": name, "tool_use_id": use_id,
               "tool_input": args if args is not None else {"path": "src/a.py"},
               "tool_category": category, "tool_response": response}
    if error:
        payload["tool_error"] = True
    return payload


def updated_messages(out):
    return out["hook_specific_output"]["updated_messages"] if out else None


def updated_response(out):
    return out["hook_specific_output"]["updated_tool_response"] if out else None


def manifest_version():
    """The plugin manifest's version — the single source both installer and
    doctor tests assert against (T3 c2 m3: keep them in step)."""
    with open(INTEGRATION / "plugin.json", encoding="utf-8") as f:
        return json.load(f)["version"]


# ---------------------------------------------------------------------------
# D6.2: the seeded cooperative scheduler (spec 2026-12-01, "A seeded
# cooperative scheduler"). Test-only; `ct_wisdom_da.py` is never edited — the
# wrapper replaces `da.locked` at runtime, exactly like the fakes above.
# ---------------------------------------------------------------------------

SCHED_STALL = 120


class _Stalled(Exception):
    """Raised in a parked batch thread when the watchdog aborts the batch."""


class SeededScheduler:
    """Runs a batch's threads one at a time, the interleaving a function of
    `(seed, sched_seed)`. Threads yield a run token at thread start, at each
    outermost lock entry, after each outermost lock exit, and at thread end;
    a nested `locked` never yields, so a thread never waits for the token
    while it holds the real lock. Callers without a batch index pass straight
    through to the real lock."""

    def __init__(self, seed, sched_seed):
        self.seed = seed
        self.sched_seed = sched_seed
        self.sched_stall = SCHED_STALL
        # Test hook: called in each thread before its start yield (the
        # injected-delay determinism self-test).
        self.pre_start = None
        self.local = threading.local()
        self.trace = []   # (thread_index, event, lock_base_name)
        self.stamps = []  # time.monotonic() beside each event, watchdog only
        self.errors = {}  # batch index -> exception raised in the body
        self.batch_no = 0
        self.stalled = threading.Event()
        self._real_locked = ct_wisdom_da.locked
        self._cond = threading.Condition()
        self._t0 = 0.0
        # Per-batch state, initialized so dump() is safe before the first
        # run_batch — a pre-batch failure dump must not AttributeError over
        # the original error (CR 4764431392). run_batch re-sets all of these
        # per batch.
        self._n = 0
        self._parked = set()
        self._ended = set()
        self._neither = set()
        self._turn = None
        self._holder = None
        self._abort = False
        self._rng = None
        self._pending = {}
        self._store_state = None

    # -- install / uninstall -------------------------------------------

    def install(self):
        ct_wisdom_da.locked = self.locked

    def uninstall(self):
        ct_wisdom_da.locked = self._real_locked

    def trace_tuples(self):
        with self._cond:
            return list(self.trace)

    def stamps_snapshot(self):
        # Pairs with the trace/stamps appends in _record, all under self._cond.
        with self._cond:
            return list(self.stamps)

    def trace_snapshot(self):
        # Trace and stamps under ONE hold of self._cond: two separate
        # acquisitions can straddle a `_record` append (a `_record` landing
        # between them makes the counts disagree spuriously).
        with self._cond:
            return list(self.trace), list(self.stamps)

    # -- the da.locked wrapper ------------------------------------------

    def locked(self, path, *a, **kw):
        idx = getattr(self.local, "batch_index", None)
        if idx is None:
            # Pass-through: main thread (or any non-batch caller) — real
            # lock, no token, no yield, no trace event, no stamp.
            return self._real_locked(path, *a, **kw)
        base = os.path.basename(path) if path else None
        real = self._real_locked(path, *a, **kw)
        sched = self

        @contextlib.contextmanager
        def wrap():
            # The depth increment lives INSIDE the CM: a `locked(p)` call
            # whose context manager is never entered must leave depth
            # unchanged (increment and finally-decrement are paired within
            # the CM lifecycle, not at call time).
            entered = False
            depth = 0
            try:
                depth = getattr(sched.local, "depth", 0)
                sched.local.depth = depth + 1
                entered = True
                if depth == 0:
                    sched._yield_token(idx, "enter", base)  # before outermost entry
                with real:
                    yield
            finally:
                if entered:
                    sched.local.depth -= 1
                    if depth == 0:
                        sched._yield_token(idx, "exit", base)   # after outermost exit
        return wrap()

    # -- batch driving ---------------------------------------------------

    def run_batch(self, body, n, store_state=None):
        """Run `body(i)` for i in 0..n-1 on real daemon threads, one at a
        time, under the seeded pick rule. Fails the test on a stall or on a
        body exception, with `seed`, `sched_seed`, `batch_no` and the trace."""
        self.batch_no += 1
        rng = random.Random("%d:%d:sched:%d" % (self.seed, self.sched_seed,
                                                self.batch_no))
        with self._cond:
            self._n = n
            self._parked = set()
            self._ended = set()
            self._neither = set()
            self._turn = None
            self._holder = None
            self._abort = False
            self._rng = rng
            self._pending = {}
            self._store_state = store_state
        self.stalled.clear()
        done = threading.Event()
        self._t0 = time.monotonic()

        def run(i):
            self.local.batch_index = i   # first statement, before the start yield
            self.local.depth = 0
            with self._cond:
                self._neither.add(i)
            try:
                if self.pre_start is not None:
                    self.pre_start()
                self._yield_token(i, "start", None)
                body(i)
            except BaseException as exc:
                with self._cond:
                    self.errors[i] = exc
            finally:
                # A thread that ends, normally or by exception, yields at
                # thread end from a finally: a crash passes the token on and
                # never looks like a stall.
                self._end(i)
                self.local.batch_index = None

        def watch():
            # Progress = trace events, not waits: a holder runs until its
            # next boundary, so only the time since the last event says
            # anything. While the batch is live, check every second.
            while not done.wait(1.0):
                with self._cond:
                    # Baseline per batch: never let a PREVIOUS batch's final
                    # stamp count toward THIS batch's stall clock (and keep
                    # dump() offsets non-negative for earlier batches).
                    last = max(self.stamps[-1], self._t0) if self.stamps else self._t0
                    if time.monotonic() - last >= self.sched_stall and not self._abort:
                        self._stall_locked()

        wd = threading.Thread(target=watch, daemon=True)
        threads = [threading.Thread(target=run, args=(i,), daemon=True)
                   for i in range(n)]
        try:
            # Start inside the try: a failed start must not leave the
            # watchdog polling past the `finally` that sets `done`
            # (rung-3 minor 5).
            wd.start()
            for t in threads:
                try:
                    t.start()
                except BaseException:
                    # Startup failure (e.g. can't start a new thread): a
                    # worker already parked waits for a pick that can never
                    # come (parked + ended never reaches n) until the
                    # watchdog fires at sched_stall. Abort immediately so
                    # parked workers exit with _Stalled, and surface the
                    # ORIGINAL startup exception (CR 4764431383).
                    with self._cond:
                        self._abort = True
                        self._cond.notify_all()
                    raise
            # Bounded joins: never a bare join() — loop with a timeout,
            # checking `stalled` and watchdog liveness each round.
            for t in threads:
                while t.is_alive():
                    t.join(timeout=1.0)
                    if self.stalled.is_set():
                        raise AssertionError("scheduler stalled: " + self.dump())
                    if not wd.is_alive():
                        raise AssertionError("scheduler watchdog died: " + self.dump())
        finally:
            done.set()
            wd.join(timeout=5.0)
        # By construction: a `_Stalled` swallowed by production `handle`'s
        # `except Exception` can never silently pass the batch.
        if self.stalled.is_set():
            raise AssertionError("scheduler stalled: " + self.dump())
        if self.errors:
            detail = "; ".join("thread %d: %r" % (i, exc)
                               for i, exc in sorted(self.errors.items()))
            raise AssertionError("batch thread(s) raised (%s): %s"
                                 % (detail, self.dump()))

    # -- internals (all state guarded by self._cond) ----------------------

    def _record(self, idx, event, base):
        self.trace.append((idx, event, base))
        self.stamps.append(time.monotonic())

    def _maybe_pick(self):
        # Pick only when every batch thread is parked or ended; candidates
        # sorted by batch index; one draw per pick from the batch's rng.
        if self._abort or not self._parked:
            return
        if len(self._parked) + len(self._ended) < self._n:
            return
        pick = self._rng.choice(sorted(self._parked))
        # The yield event is recorded at grant time, not at arrival: the
        # start yields race (every thread parks at start on OS timing), and
        # recording on arrival would order them by the clock, not the seed.
        # Enter/exit/end can only come from the one running thread, so this
        # changes nothing for them.
        event, base = self._pending[pick]
        self._record(pick, event, base)
        self._record(pick, "pick", None)
        self._turn = pick
        self._cond.notify_all()

    def _yield_token(self, idx, event, base):
        with self._cond:
            self._neither.discard(idx)
            if self._abort:
                raise _Stalled(self.dump())
            self._pending[idx] = (event, base)
            self._parked.add(idx)
            self._maybe_pick()
            while self._turn != idx and not self._abort:
                self._cond.wait(timeout=0.5)
            self._parked.discard(idx)
            self._pending.pop(idx, None)
            if self._abort:
                raise _Stalled(self.dump())
            self._holder = idx
            self._turn = None  # the token is consumed

    def _end(self, idx):
        with self._cond:
            self._neither.discard(idx)
            self._record(idx, "end", None)
            if self._holder == idx:
                self._holder = None
            self._parked.discard(idx)
            self._ended.add(idx)
            self._maybe_pick()

    def _stall_locked(self):
        # Abort mode: every parked thread is released with an exception and
        # no further pick is made.
        self._abort = True
        self.stalled.set()
        self._cond.notify_all()

    def dump(self):
        """Failure dump: seed, sched_seed, batch_no, trace tuples (+ stamps),
        store state, token holder, parked/ended/neither."""
        with self._cond:
            lines = ["seed=%d sched_seed=%d batch_no=%d stalled=%s"
                     % (self.seed, self.sched_seed, self.batch_no,
                        self.stalled.is_set()),
                     "holder=%s parked=%s ended=%s neither=%s"
                     % (sorted(x for x in [self._holder] if x is not None),
                        sorted(self._parked), sorted(self._ended),
                        sorted(self._neither)),
                     "trace=%s" % (self.trace,)]
            if self.stamps:
                t0 = self._t0
                lines.append("stamps=%s"
                             % [round(t - t0, 3) for t in self.stamps])
            if self._store_state is not None:
                try:
                    lines.append("store=%s" % (self._store_state(),))
                except Exception as exc:
                    lines.append("store=<dump failed: %r>" % (exc,))
            return "\n".join(lines)
