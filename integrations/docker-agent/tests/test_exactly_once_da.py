"""Exactly-once, randomized (CONTRIBUTING "Test the rules"; spec
"Exactly-once argument").

A simulated Docker Agent host drives the real adapter: user turns
(user_prompt_submit), model steps (before_llm_call, whose output is the
request the model sees), parallel tool batches on real threads
(tool_response_transform: file reads, shell, agent CT recalls), resumes (a
fresh process: module caches reset, the store kept) and branches (a new
session id with cloned history). CT is scripted and often ignores
--exclude, so the adapter's own post-filter is exercised.

Property: in every request, no fact id is visible twice (a `ct-fact` marker,
or a non-stub entry of a recall result).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import random
import re
import sys
import threading
import time
import traceback
import unittest
from collections import Counter

from _support import (BASE_MESSAGES, PROJECT, Env, FakeCT, fact, patched,
                      captured_hook_failures, llm, prompt, tool)

import ct_wisdom
import ct_wisdom_da as da
import ct_wisdom_live

MARKER_RE = re.compile(r"<!-- ct-fact:([A-Za-z0-9._:-]{1,128}) -->")
# A bootstrap title line's labels, by source: the brief carries CT's
# provenance and kind; the seed recall carries neither (FakeCT recall rows are
# title/text/id only), so it renders "unlabeled" and no kind.
BRIEF_LINE = "<!-- ct-fact:%s --> (provenance: user_stated) (kind: rule)"
RECALL_LINE = "<!-- ct-fact:%s --> (provenance: unlabeled)\n"
UNIVERSE = ["f%02d" % i for i in range(14)]
PATHS = ["src/a.py", "src/b.py", "README.md", "docs/x.md", "Makefile"]
COMMANDS = ["pnpm test", "make build", "git status", "pytest tests"]


def visible_ids(messages):
    out = []
    for msg in messages:
        content = msg.get("content") or ""
        out += MARKER_RE.findall(content)
        if msg.get("role") == "tool" and msg.get("_recall"):
            try:
                data = json.loads(content)
            except ValueError:
                continue
            for entry in data.get("wiki_entries", []):
                if isinstance(entry, dict) and not entry.get("in_context"):
                    out.append(entry.get("id"))
    return out


class Host:
    def __init__(self, test, env, rng):
        self.t, self.env, self.rng = test, env, rng
        self.order_sink = None

    def request(self, sid, history, iteration):
        out = da.handle({"hook_event_name": "before_llm_call", "session_id": sid,
                         "cwd": PROJECT, "iteration": iteration,
                         "messages": history}, self.env)
        msgs = out["hook_specific_output"]["updated_messages"] if out else history
        ids = visible_ids(msgs)
        dupes = {i for i in ids if ids.count(i) > 1}
        self.t.assertFalse(dupes, "fact visible twice in %s: %s" % (sid, sorted(dupes)))
        return msgs

    def tool_call(self, sid, i):
        kind = self.rng.random()
        if kind < 0.45:
            name, args, cat, resp = "read_file", {"path": self.rng.choice(PATHS)}, "filesystem", "text\n"
        elif kind < 0.7:
            name, args, cat, resp = "shell", {"cmd": self.rng.choice(COMMANDS)}, "shell", "ok"
        elif kind < 0.85:
            ids = self.rng.sample(UNIVERSE, 3)
            resp = json.dumps({"wiki_entries": [{"id": x, "title": x, "text": "t"} for x in ids]})
            name, args, cat = "curated_recall_context", {"query": "q"}, "mcp"
        else:
            name, args, cat, resp = "write_file", {"path": self.rng.choice(PATHS), "content": "c"}, \
                "filesystem", '{"bytes_written": 1}'
        return {"hook_event_name": "tool_response_transform", "session_id": sid,
                "cwd": PROJECT, "tool_name": name, "tool_use_id": "c%d-%d" % (i, self.rng.getrandbits(48)),
                "tool_input": args, "tool_category": cat, "tool_response": resp}

    def batch(self, sid, n):
        payloads = [self.tool_call(sid, i) for i in range(n)]
        results = [None] * n
        order = []
        order_lock = threading.Lock()

        def run(i):
            try:
                if barrier is not None:
                    barrier.wait(timeout=30)
                results[i] = da.handle(payloads[i], self.env)
            except BaseException as exc:
                errors[i] = exc
            with order_lock:
                order.append(i)

        errors = {}
        sched = _SCHEDULER
        barrier = None
        if _CONTEND and sched is None and n > 1:
            # D2 contend: align the batch's threads at one start line. The
            # wait sits inside run()'s try, so a broken barrier fails the
            # batch loudly through the existing errors path. The sched
            # guard keeps scheduled lanes barrier-free: a barrier under the
            # scheduler would wait for threads the scheduler never runs.
            barrier = threading.Barrier(n)
        if sched is not None:
            # D6.2: one thread at a time, picked by the seeded scheduler.
            sched.run_batch(run, n, store_state=lambda: json.dumps(
                da.load_store(da.wisdom_dir(self.env), sid) or {}))
        else:
            threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        if errors:
            # A dead batch thread must fail the batch loudly, never fall
            # back to the raw tool_response. Scope note: production
            # `da.handle` never raises (it swallows into a logged `hook
            # failed`), so escapes only come from a replacement stub in a
            # test; the swallowed case is caught by the lane-level logger
            # guard (`captured_hook_failures`, checked in `run_session`).
            detail = "; ".join("thread (index %d): %r" % (i, exc)
                               for i, exc in sorted(errors.items()))
            raise AssertionError(
                "batch thread(s) raised (completion order=%r): %s"
                % (order, detail))
        if self.order_sink is not None:
            self.order_sink(list(order))
        msgs = [{"role": "assistant", "content": "", "tool_calls": [{"id": p["tool_use_id"]} for p in payloads]}]
        for p, out in zip(payloads, results):
            content = out["hook_specific_output"]["updated_tool_response"] if out else p["tool_response"]
            msg = {"role": "tool", "tool_call_id": p["tool_use_id"], "content": content}
            if p["tool_name"] == "curated_recall_context":
                msg["_recall"] = True
            msgs.append(msg)
        return msgs


def fresh_process():
    ct_wisdom.reset_discovery_cache()
    ct_wisdom_live.reset_capability_cache()


def _parse_seed_range(value, name):
    """D6.4: strict `a-b` inclusive seed range. Any other shape is an
    error at class setup (never silently narrowed)."""
    m = re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*", value)
    if not m:
        raise ValueError(
            "%s=%r: expected an inclusive `a-b` seed range" % (name, value))
    lo, hi = int(m.group(1)), int(m.group(2))
    if lo > hi:
        raise ValueError(
            "%s=%r: range start %d is greater than end %d" % (name, value, lo, hi))
    return range(lo, hi + 1)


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


# The live SeededScheduler for the session under test, or None for the
# free-running lanes (default). Host.batch hands its batch to the scheduler
# when one is installed; see SeededSchedulerTests below.
_SCHEDULER = None
# D2: the contend knob's module-level default, so `batch()` can read it
# before any setUpClass has run (m7: `-k SeededSchedulerTests` alone).
_CONTEND = False


class ExactlyOnceTests(unittest.TestCase):
    SESSIONS = 40
    # D2 class-level defaults (m8): knob-reading tests do not depend on
    # setUpClass having run.
    free_sessions = SESSIONS
    contend = False
    # D6.3: the CI schedule-seed set. Under budget pressure (Step M) only
    # this may shrink to `(0,)` — never the free-running stress count.
    CI_SCHED_SEEDS = (0, 1)

    @classmethod
    def setUpClass(cls):
        # D6.4: the env ranges are read ONCE, here. Unset → the CI defaults
        # (`CI_SCHED_SEEDS` / `range(SESSIONS)`); an unparsable value fails
        # right here, at class setup, before any session runs.
        cls.sched_seeds = cls.CI_SCHED_SEEDS
        cls.session_seeds = range(cls.SESSIONS)
        env_val = os.environ.get("CT_EO_SCHED_SEEDS")
        if env_val is not None:
            cls.sched_seeds = _parse_seed_range(env_val, "CT_EO_SCHED_SEEDS")
        env_val = os.environ.get("CT_EO_SESSION_SEEDS")
        if env_val is not None:
            cls.session_seeds = _parse_seed_range(env_val, "CT_EO_SESSION_SEEDS")
        # Minor 2 (T4 N1): the vacuity guards in the callers are skipped
        # ONLY when the session-seed set is narrowed to a strict subset of
        # `range(SESSIONS)` — a single-seed replay (`CT_EO_SESSION_SEEDS=3-3`)
        # runs only one boot source, so a "both sources rendered" guard could
        # never go green. A full session-seed set keeps its guards regardless
        # of `CT_EO_SCHED_SEEDS` (a sched-seed-only shard still renders both
        # sources across sessions).
        cls.env_narrowed = list(cls.session_seeds) != list(range(cls.SESSIONS))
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

    @classmethod
    def tearDownClass(cls):
        # T3 m2: a class that read the contend knobs must not leave the
        # module global set for later free-running callers in the same
        # process.
        global _CONTEND
        _CONTEND = False

    def count_boot_source(self, messages, boot, from_brief):
        system = "\n".join(m.get("content") or "" for m in messages
                           if m.get("role") == "system" and m.get("turn_scoped"))
        if from_brief:
            if any(BRIEF_LINE % x in system for x in boot):
                self.from_brief += 1
        elif any(RECALL_LINE % x in system for x in boot) and "(kind: " not in system:
            self.from_recall += 1

    def test_randomized_sessions(self):
        # Requests whose bootstrap system block carried a boot fact, by source.
        self.from_brief = self.from_recall = 0
        total_kinds = self._run_scheduled_lanes(
            share=0.0,
            lane="test_randomized_sessions")
        # Guard: the property is vacuous unless both sources actually
        # rendered — only on the default/unset set; an env-narrowed range
        # (minor 2) skips the vacuity guards so a single-seed replay works.
        if not self.env_narrowed:
            self.assertGreater(self.from_brief, 0)
            self.assertGreater(self.from_recall, 0)
            self.assertEqual(sum(count for k, count in total_kinds.items() if k[0] is not None), 0,
                             "this lane never seeds the flags: all matches positional")
            self.assertGreater(total_kinds[(None, None)], 0)
        print("[coverage] test_randomized_sessions: sessions=%d sched_seeds=%s "
              "from_brief=%d from_recall=%d flag_share=0 positional=%d "
              "kinds=%s"
              % (len(list(self.session_seeds)) * len(self.sched_seeds),
                 list(self.sched_seeds), self.from_brief, self.from_recall,
                 total_kinds[(None, None)], sorted(total_kinds.items(), key=str)))

    def test_no_fact_twice_with_a_target_capable_share(self):
        """Task 10: a randomized share of sessions run flag-capable (the
        fake's target-flag memo is flipped per session): flag calls thread
        `kind`/`cwd`, and exactly-once still holds across every channel.
        The vacuity guards apply only on the default session-seed set: when
        the session seeds are a strict subset (minor 2, T4 N1) a single-seed
        replay can run only one boot source, so the guards are skipped."""
        total_kinds = self._run_scheduled_lanes(
            share=0.5,
            lane="test_no_fact_twice_with_a_target_capable_share",
            track=True)
        if not self.env_narrowed:
            self.assertGreater(sum(count for k, count in total_kinds.items() if k[0] is not None),
                               0, "the flag-capable share actually exercised the flags")
            self.assertGreater(total_kinds[(None, None)], 0, "the positional share was exercised too")
            self.assertGreater(len(self.flag_facts & self.delivered), 0,
                               "at least one fact from a flag-form match reached the "
                               "model in a tool response")
        print("[coverage] test_no_fact_twice_with_a_target_capable_share: "
              "sessions=%d sched_seeds=%s flag_share=%d positional=%d "
              "from_brief=%d from_recall=%d flag_facts&delivered=%d kinds=%s"
              % (len(list(self.session_seeds)) * len(self.sched_seeds),
                 list(self.sched_seeds), self.flag_share,
                 total_kinds[(None, None)], self.from_brief, self.from_recall,
                 len(self.flag_facts & self.delivered),
                 sorted(total_kinds.items(), key=str)))

    def _run_scheduled_lanes(self, share, lane, track=False):
        """D6.3: run the randomized lane under the seeded scheduler, once per
        schedule seed: session seeds `self.session_seeds` x `self.sched_seeds`.
        Returns the aggregated `kinds` Counter; per-(sched_seed) wall time is
        printed so Step M can compute the CI budget. Scope of the replay
        claim: (seed, sched_seed) replays exactly within the same sweep
        order; module caches carry across sessions by design (resetting
        per session would change baseline counts). When the session seeds
        are a strict subset (minor 2, T4 N1) the sweep replays a shard of
        the CI set and the callers skip their vacuity guards; CI runs the
        full defaults.
        Per-failure messages carry `sched.dump()` and the active ranges
        (minor 3). A stall re-raises after its subTest (minor 5): batch
        threads survive a stall into later sessions (production `handle`
        swallows `_Stalled`), so continuing would pollute them."""
        from _support import SeededScheduler
        global _SCHEDULER
        self.flag_facts, self.delivered = set(), set()
        self.flag_share = 0
        self.from_brief = self.from_recall = 0
        total_kinds = Counter()
        for sched_seed in self.sched_seeds:
            kinds = Counter()
            lane_maxgap = 0.0
            _t0 = time.monotonic()
            for seed in self.session_seeds:
                sched = SeededScheduler(seed, sched_seed)
                old = _SCHEDULER
                _SCHEDULER = sched
                sched.install()
                try:
                    with self.subTest(sched_seed=sched_seed, seed=seed):
                        try:
                            self.run_session(seed, kinds, share=share,
                                             flag_facts=self.flag_facts if track else None,
                                             delivered=self.delivered if track else None)
                        except AssertionError as exc:
                            # Minor 3: property failures carry the dump and
                            # the active ranges. The shard note (N2) is
                            # conditional: only an env-narrowed (strict
                            # subset) session-seed set is a shard of CI.
                            note = (" (env-narrowed shard; CI runs the "
                                    "full defaults)" if self.env_narrowed
                                    else "")
                            raise AssertionError(
                                "%s\nsched.dump():\n%s\n[ranges] "
                                "session_seeds=%s sched_seeds=%s%s"
                                % (exc, sched.dump(),
                                   list(self.session_seeds),
                                   list(self.sched_seeds), note)) from exc
                finally:
                    sched.uninstall()
                    _SCHEDULER = old
                # Minor 5: a stall-triggered subTest failure stops the sweep
                # here (re-raise) instead of continuing into polluted later
                # sessions.
                if sched.stalled.is_set():
                    raise AssertionError(
                        "scheduler stalled — stopping the sweep (batch "
                        "threads survive a stall into later sessions, "
                        "polluting them):\n%s" % sched.dump())
                stamps = sorted(sched.stamps_snapshot())
                if len(stamps) >= 2:
                    gap = max(b - a for a, b in zip(stamps, stamps[1:]))
                    if gap > lane_maxgap:
                        lane_maxgap = gap
            print("[coverage] %s sched_seed=%d: sessions=%d positional=%d "
                  "wall=%.2fs maxgap=%.3fs kinds=%s"
                  % (lane, sched_seed, len(list(self.session_seeds)),
                     kinds[(None, None)], time.monotonic() - _t0,
                     lane_maxgap,
                     sorted(kinds.items(), key=str)))
            total_kinds.update(kinds)
        return total_kinds

    def test_free_running_batches_exactly_once(self):
        """D6.4 stress lane: today's free-running threads (no scheduler),
        session seeds 0-39 in EACH of the two session shapes = 80 sessions,
        every runner. On failure the message prints the seed and each batch's
        completion order. This lane's count is never cut (the CI budget may
        only trim SCHEDULED seeds)."""
        t0 = time.monotonic()
        self.assertIsNone(_SCHEDULER, "the free-running lane must not be scheduled")
        old_interval = sys.getswitchinterval()
        try:
            if self.contend:
                # D2 contend: more frequent thread switches interleave more
                # Python steps (platform behavior).
                sys.setswitchinterval(1e-5)
            mode = "contend" if self.contend else "plain"
            ran = 0
            for shape, share in (("positional", 0.0), ("flag_capable", 0.5)):
                kinds = Counter()
                done = 0
                self.from_brief = self.from_recall = 0
                self.flag_share = 0
                flag_facts, delivered = set(), set()
                for seed in self._free_range():
                    host_orders = []
                    try:
                        self.run_session(seed, kinds, share=share,
                                         flag_facts=flag_facts, delivered=delivered,
                                         order_sink=host_orders.append)
                    except Exception as exc:
                        raise AssertionError(
                            "free-running lane failed: shape=%s mode=%s "
                            "seed=%d N=%d batch completion orders (thread "
                            "index per batch, in completion order)=%r"
                            % (shape, mode, seed, self.free_sessions,
                               host_orders)
                        ) from exc
                    ran += 1
                    done += 1
                    if done % 40 == 0:
                        print("[progress] test_free_running_batches_exactly_once "
                              "shape=%s mode=%s N=%d done=%d"
                              % (shape, mode, self.free_sessions, done))
                print("[coverage] test_free_running_batches_exactly_once shape=%s: "
                      "mode=%s sessions=%d positional=%d from_brief=%d "
                      "from_recall=%d flag_facts&delivered=%d kinds=%s"
                      % (shape, mode, self.free_sessions, kinds[(None, None)],
                         self.from_brief, self.from_recall,
                         len(flag_facts & delivered),
                         sorted(kinds.items(), key=str)))
                # Vacuity guards, PER SHAPE (inside the loop): `from_brief` /
                # `from_recall` reset each iteration, so an after-the-loop check
                # would only see the second shape. BOTH shapes must exercise
                # both boot sources.
                self.assertGreater(self.from_brief, 0, "no brief-booted sessions ran (%s)" % shape)
                self.assertGreater(self.from_recall, 0, "no recall-booted sessions ran (%s)" % shape)
            self.assertEqual(ran, 2 * self.free_sessions,
                             "the free-running stress count is never cut")
            # The flag-fact delivery guard is scoped to `flag_capable` only
            # (the values still in scope are the last shape's): the positional
            # shape legitimately delivers 0 flag-matched facts.
            self.assertGreater(len(flag_facts & delivered), 0,
                               "no flag-matched fact was delivered (flag_capable)")
            print("[coverage] test_free_running_batches_exactly_once: "
                  "mode=%s sessions=%d wall=%.2fs"
                  % (mode, 2 * self.free_sessions, time.monotonic() - t0))
        finally:
            sys.setswitchinterval(old_interval)

    def _free_range(self):
        # D2: seeds 0..N-1 per shape. Vacuity guards keep seeds 0-39 fixed.
        return range(self.free_sessions)

    def run_session(self, seed, kinds=None, share=0.0, flag_facts=None,
                    delivered=None, order_sink=None):
        kinds = kinds if kinds is not None else Counter()
        rng = random.Random(seed)
        # A separate generator for the share draw: `share_rng` keeps its own
        # generator so the share draw doesn't consume the main `rng`
        # sequence; fact answers are keyed by `(seed, epoch, query)` per
        # D6.1, not by the rng stream.
        share_rng = random.Random(seed ^ 0xA11CE)
        epoch = [0]
        e = Env()
        try:
            def match(query, kind=None):
                r = random.Random("%d:%d:%s" % (seed, epoch[0], query))
                facts = [fact(x) for x in r.sample(UNIVERSE, r.randint(0, 3))]
                if flag_facts is not None and kind is not None:
                    # D6.1: match_wisdom passes the real call's `kind` through;
                    # a non-None kind means the match was flag-form.
                    flag_facts.update(f["id"] for f in facts)
                return facts

            boot = rng.sample(UNIVERSE, 3)
            brief = None
            if seed % 2:  # odd seeds start from a labelled brief, even ones from the recall
                brief = ct_wisdom.Brief(
                    "repo", [("T " + x, "text " + x, x, "user_stated", "rule") for x in boot],
                    "Covers: things")
            fake = FakeCT(recall=[fact(x) for x in boot], match=match, brief=brief,
                          honor_exclude=rng.random() < 0.5,
                          # The per-session target-flag memo answer: flag-capable
                          # with probability `share`, else unknown → the hook
                          # probes and falls back to the positional form.
                          flags=True if share_rng.random() < share else None)
            host = Host(self, e.env, rng)
            host.order_sink = order_sink
            sessions = {"s%d" % seed: [dict(m) for m in BASE_MESSAGES]}
            # MAJOR (T4 fold): a hook call that logs `wisdom-da: hook
            # failed` fails the lane (production `da.handle` swallows every
            # Exception into that log line and returns None); a None return
            # without a logged failure still falls back to the raw tool
            # response. Both lane types run through here.
            with patched(fake), captured_hook_failures() as hook_failures:
                for turn in range(rng.randint(2, 6)):
                    sid = rng.choice(sorted(sessions))
                    history = sessions[sid]
                    event = rng.random()
                    if event < 0.15:
                        fresh_process()  # resume: same id, same history, new process
                    elif event < 0.3 and len(history) > 2:
                        cut = rng.randint(2, len(history))
                        new = "b%d-%d" % (seed, turn)
                        sessions[new] = [dict(m) for m in history[:cut]]
                        sid, history = new, sessions[new]
                    epoch[0] += 1  # main-thread: bump per user turn (D6.1 key)
                    da.handle({"hook_event_name": "user_prompt_submit", "session_id": sid,
                               "prompt": "question %d" % turn}, e.env)
                    history.append({"role": "user", "content": "question %d" % turn})
                    for step in range(1, rng.randint(1, 5) + 1):
                        host.request(sid, history, step)
                        if rng.random() < 0.8:
                            epoch[0] += 1  # main-thread: bump per batch (D6.1 key)
                            batch_msgs = host.batch(sid, rng.randint(1, 4))
                            if delivered is not None:
                                for m in batch_msgs:
                                    if m.get("role") == "tool":
                                        delivered.update(
                                            MARKER_RE.findall(m.get("content") or ""))
                            history.extend(batch_msgs)
                    final = host.request(sid, history, 99)
                    self.count_boot_source(final, boot, brief is not None)
                    history.append({"role": "assistant", "content": "answer"})
                    self.assertTrue(final)
            if hook_failures:
                # D4.4 message half (Step 0): the failure message carries
                # each record's formatted exc_info, so a Step-M/Step-0
                # capture shows the real exception class and site — the
                # F1-F4 comparison needs the traceback, not just the
                # log line.
                details = []
                for r in hook_failures:
                    if r.exc_info:
                        details.append(
                            "".join(traceback.format_exception(*r.exc_info)))
                    else:
                        details.append(r.getMessage())
                raise AssertionError(
                    "lane failed: %d hook call(s) logged 'wisdom-da: hook "
                    "failed' (a swallowed hook failure is a failure, never "
                    "a clean session):\n%s"
                    % (len(hook_failures), "\n---\n".join(details)))
            kinds.update(fake.kinds)  # inside `try`: runs on the success path, cannot throw after cleanup
            if flag_facts is not None and any(k[0] is not None for k in fake.kinds):
                self.flag_share += 1
        finally:
            e.cleanup()


    def test_free_running_batch_thread_exception_surfaces(self):
        """Rung-3 MAJOR: a `da.handle` raise inside a free-running batch
        thread must fail the batch loudly — an AssertionError naming the
        failing index and the batch's completion order — instead of the
        thread dying silently and the message falling back to the raw
        `tool_response` (a dead hook call passing the stress lane)."""
        fresh_process()
        e = Env()
        try:
            fake = FakeCT(recall=[fact("f00")],
                          match=lambda query, kind=None: [fact("f01")])
            host = Host(self, e.env, random.Random(0))
            with patched(fake):
                da.handle({"hook_event_name": "user_prompt_submit",
                           "session_id": "s-r3", "prompt": "q0"}, e.env)
                host.request("s-r3", [dict(m) for m in BASE_MESSAGES], 1)
                real_handle = da.handle

                def boom(payload, env):
                    if payload["tool_use_id"].startswith("c0-"):
                        raise RuntimeError("hook exploded")
                    return real_handle(payload, env)

                da.handle = boom
                try:
                    with self.assertRaises(AssertionError) as cm:
                        host.batch("s-r3", 2)
                finally:
                    da.handle = real_handle
            msg = str(cm.exception)
            self.assertIn("hook exploded", msg, "the thread's exception text")
            self.assertIn("index 0", msg, "the failing batch index")
            self.assertIn("completion order", msg, "the batch completion order")
        finally:
            e.cleanup()

    def test_swallowed_hook_failure_fails_the_lane(self):
        """T4-fold MAJOR, red-first: a production-style swallowed hook
        failure must fail the lane. Production `da.handle` never raises —
        its `except Exception` logs `"wisdom-da: hook failed"` and returns
        None (ct_wisdom_da.py), so a crashing hook call used to pass the
        lanes silently via the raw `tool_response` fallback. The lane guard
        (`captured_hook_failures`, checked in `run_session`) turns any
        logged `hook failed` into a lane failure with the failure count;
        a None return without a logged failure still falls back to the raw
        tool response."""
        fresh_process()
        e = Env()
        try:
            fake = FakeCT(recall=[fact("f00")],
                          match=lambda query, kind=None: [fact("f01")])
            with patched(fake):
                # Force a hook failure the way production produces it: the
                # handler raises INSIDE `da.handle`, whose internal
                # `except Exception` swallows it, logs `wisdom-da: hook
                # failed`, and returns None.
                real_handler = da._HANDLERS["before_llm_call"]
                crashed = []

                def crashing(payload, view):
                    if not crashed:
                        crashed.append(payload["hook_event_name"])
                        raise RuntimeError("hook crashed inside handle")
                    return real_handler(payload, view)

                da._HANDLERS["before_llm_call"] = crashing
                try:
                    self.from_brief = self.from_recall = 0
                    with self.assertRaises(AssertionError) as cm:
                        self.run_session(1, share=0.0)
                finally:
                    da._HANDLERS["before_llm_call"] = real_handler
            msg = str(cm.exception)
            self.assertIn("hook failed", msg, "the swallowed failure")
            self.assertIn("hook call(s)", msg, "the failure count")
            self.assertTrue(crashed, "the handler actually raised")
        finally:
            e.cleanup()

    def test_match_callable_binding_trial_gates_kind(self):
        """CR 4764431372 (CodeRabbit CHILL minor): `_call_match` gates the
        `kind=` argument on a signature BIND of `(text, kind=kind)`, not on
        parameter-name inspection. A one-parameter callable that already
        receives the query in that slot (the pre-D6.1 contract) and a
        positional-only `kind` slot both keep the query-only call; a
        bindable callable still receives `kind=` (D6.1 passthrough); and an
        exception raised while RUNNING the script propagates — only bind
        failures are swallowed."""
        fake = FakeCT()
        seen = []

        # The finding's exact example: a valid query-only script whose only
        # parameter is named `kind`. The old name-based check read it as
        # kind-accepting and crashed the two-argument call with TypeError.
        def query_only(kind):
            seen.append(("query-only", kind))
            return [fact("f01")]

        fake.match = query_only
        self.assertEqual(fake._call_match("query text", "path"),
                         [fact("f01")])
        self.assertEqual(seen, [("query-only", "query text")])

        # Positional-only `kind` slot: `kind` cannot bind by keyword, so the
        # call stays query-only (the script's default kind marker survives).
        def positional_kind(query, kind="none", /):
            seen.append(("positional", query, kind))
            return []

        fake.match = positional_kind  # cache is keyed per installed callable
        self.assertEqual(fake._call_match("q2", "path"), [])
        self.assertEqual(seen[-1], ("positional", "q2", "none"))

        # A bindable callable still receives kind=.
        def with_kind(query, kind=None):
            seen.append(("with-kind", kind))
            return [fact("f02")]

        fake.match = with_kind
        self.assertEqual(fake._call_match("q3", "user_stated"),
                         [fact("f02")])
        self.assertEqual(seen[-1], ("with-kind", "user_stated"))

        # Bind failure only — script exceptions are the test's business.
        def raising(query, kind=None):
            raise ValueError("script boom")

        fake.match = raising
        with self.assertRaises(ValueError):
            fake._call_match("q4", "path")


class SeededSchedulerTests(unittest.TestCase):
    """D6.2 self-tests: the seeded cooperative scheduler (Testing item 8).

    `SeededScheduler` lives in `_support.py` and patches `da.locked` at
    runtime; the production adapter is never edited. The import is inside
    the helpers so a missing scheduler fails these tests only.
    """

    maxDiff = None

    def _sched(self, seed, sched_seed, stall=None, pre_start=None):
        from _support import SeededScheduler
        sched = SeededScheduler(seed, sched_seed)
        if stall is not None:
            sched.sched_stall = stall
        if pre_start is not None:
            sched.pre_start = pre_start
        return sched

    def _install(self, sched):
        global _SCHEDULER
        old = _SCHEDULER
        _SCHEDULER = sched
        sched.install()
        return old

    def _uninstall(self, sched, old):
        global _SCHEDULER
        sched.uninstall()
        _SCHEDULER = old

    def _mini_session(self, e, host, fake, sid, n_batches=3):
        """A deterministic small session: user turn, then `n_batches`
        request+batch cycles, one final request. Returns nothing; the
        scheduler's trace and the fake's `kinds` are read by the caller."""
        history = [dict(m) for m in BASE_MESSAGES]
        da.handle({"hook_event_name": "user_prompt_submit", "session_id": sid,
                   "prompt": "q0"}, e.env)
        for step in range(1, n_batches + 1):
            host.request(sid, history, step)
            history.extend(host.batch(sid, 1 + step % 3))
        host.request(sid, history, 99)

    def test_main_thread_passes_through(self):
        """D6.2: with a scheduler installed but no live batch, main-thread
        `da.locked` calls use the real lock with no token, no trace event,
        no stamp — a full session's user-turn requests run with no stall."""
        def body(test, e, sched, host, fake):
            old = test._install(sched)
            try:
                t0 = time.monotonic()
                # The FULL user-turn flow (plan Task 19 Step 1): several
                # user_prompt_submit + request cycles plus a final request.
                # `_mini_session`'s batch cycles cannot run here: without a
                # live scheduled batch they are not a pass-through scenario
                # (their exactly-once keys assume the scheduled lane), so the
                # pass-through surface exercised is every main-thread
                # `da.locked` call across repeated user turns.
                history = [dict(m) for m in BASE_MESSAGES]
                for step in range(3):
                    da.handle({"hook_event_name": "user_prompt_submit",
                               "session_id": "s0", "prompt": "q%d" % step},
                              e.env)
                    host.request("s0", history, step)
                    history.append({"role": "user", "content": "q%d" % step})
                host.request("s0", history, 99)
                test.assertLess(time.monotonic() - t0, 10.0,
                                "main-thread locked calls stalled")
                test.assertEqual(sched.trace_tuples(), [])
                test.assertEqual(sched.stamps, [])
            finally:
                test._uninstall(sched, old)
        self._run_scoped(0, 0, body)

    def test_determinism_same_seed_same_trace(self):
        """Same (seed, sched_seed) twice: (thread, event, lock) traces and
        `kinds` are exactly equal."""
        runs = [self._run_scoped(7, 3, self._capture) for _ in range(2)]
        self.assertEqual(runs[0]["trace"], runs[1]["trace"])
        self.assertEqual(runs[0]["kinds"], runs[1]["kinds"])
        self.assertGreater(len(runs[0]["trace"]), 0, "the session actually scheduled")

    def test_determinism_under_injected_delay(self):
        """Unseeded 0-50 ms sleeps before the start yield change nothing:
        3 runs, equal traces."""
        traces = []
        for _ in range(3):
            delay = lambda: time.sleep(random.random() * 0.05)
            traces.append(self._run_scoped(11, 5, self._capture,
                                           pre_start=delay)["trace"])
        self.assertEqual(traces[0], traces[1])
        self.assertEqual(traces[1], traces[2])

    def test_watchdog(self):
        """Progress watchdog: a holder sleeping past a stubbed SCHED_STALL
        between yields fails with the dump; a slow-but-yielding holder over
        SCHED_STALL in total does not; a raising thread passes the token on."""
        e = Env()
        try:
            path = os.path.join(e.wdir, "s0")
            # (a) stall between yields
            sched = self._sched(0, 0, stall=2)
            sched.install()
            try:
                def holder(i):
                    with da.locked(path):
                        # ~6 s: comfortably past the 2 s stubbed stall even
                        # with 1 s watchdog ticks (detection time does not
                        # depend on the sleep length).
                        time.sleep(6.0)
                t0 = time.monotonic()
                with self.assertRaises(AssertionError) as cm:
                    sched.run_batch(holder, 1,
                                    store_state=lambda: json.dumps(e.store("s0") or {}))
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 10.0, "stall detected promptly")
                msg = str(cm.exception)
                self.assertIn("stalled", msg)
                self.assertIn("seed=0", msg)
                self.assertIn("sched_seed=0", msg)
                self.assertIn("batch_no=1", msg)
                self.assertIn("'enter'", msg)  # trace tuples in the dump
                trace_copy, stamps_copy = sched.trace_snapshot()
                self.assertEqual(len(stamps_copy), len(trace_copy))
            finally:
                sched.uninstall()
            # (b) slow but yielding: gaps < stall, total > stall → no stall.
            # stall=5 with 1.0 s sections: each ~1 s gap sits well under the
            # 5 s detection bound (the 2 s margin flaked twice), while the
            # ~6 s total EXCEEDS sched_stall — a watchdog keyed on total
            # batch age instead of the last progress event would falsely
            # fail here, which is exactly what this part exists to rule out
            # (CR 4764431393; the old 3-section case stayed under the
            # threshold and passed for the wrong reason). Own lock file:
            # part (a)'s holder can still hold `s0.lock` (its 6 s sleep
            # outlives the 2 s stall detection), and the real flock wait
            # sits after the enter yield, so a contended file would read as
            # a stall here.
            path_b = os.path.join(e.wdir, "s1")
            sched2 = self._sched(1, 0, stall=5)
            sched2.install()
            try:
                def slow(i):
                    for _ in range(6):
                        with da.locked(path_b):
                            time.sleep(1.0)
                t0 = time.monotonic()
                sched2.run_batch(slow, 1)
                elapsed = time.monotonic() - t0
                # 6 sections x ~1 s ≈ 6 s > stall=5: over the threshold in
                # total while every gap stays ~1 s. The sleeps lower-bound
                # the total, so the strict > is safe on Windows' coarse
                # timers.
                self.assertGreater(elapsed, sched2.sched_stall)
                events = [ev for (_t, ev, _l) in sched2.trace_tuples() if ev == "enter"]
                self.assertEqual(len(events), 6)
                self.assertFalse(sched2.stalled.is_set())
            finally:
                sched2.uninstall()
            # (c) raising thread passes the token on
            path_c = os.path.join(e.wdir, "s2")
            sched3 = self._sched(2, 0, stall=30)
            sched3.install()
            try:
                def boomer(i):
                    with da.locked(path_c):
                        if i == 0:
                            raise RuntimeError("boom")
                with self.assertRaises(AssertionError) as cm2:
                    sched3.run_batch(boomer, 2)
                msg2 = str(cm2.exception)
                self.assertIn("boom", msg2)
                self.assertIn("seed=2", msg2)
                # Thread 0 died inside the lock; its end-yield (finally)
                # released the token and both threads completed — the pick
                # rng may run either thread first.
                trace = sched3.trace_tuples()
                base = os.path.basename(path_c)
                self.assertEqual(sum(1 for ev in trace if ev[:3] == (1, "enter", base)), 1)
                self.assertEqual(sum(1 for ev in trace if ev[:3] == (0, "end", None)), 1)
                # Either end order is fine (the pick rng decides): assert
                # thread 1 actually ran and ended, not its position relative
                # to thread 0 (rung-3 minor 4).
                self.assertTrue(any(ev[:3] == (1, "end", None) for ev in trace),
                                "thread 1 did not run and end: %r" % (trace,))
            finally:
                sched3.uninstall()
        finally:
            e.cleanup()

    def test_dump_safe_before_first_batch(self):
        """CR 4764431392 (CodeRabbit CHILL minor): `dump()` must not
        AttributeError before the first `run_batch` — a failure surfacing
        before any batch (e.g. the first `Host.request` finding duplicate
        facts) dumps scheduler diagnostics instead of masking the original
        error. `run_batch` still re-sets every per-batch field itself."""
        sched = self._sched(3, 1)
        out = sched.dump()
        self.assertIn("seed=3 sched_seed=1 batch_no=0", out)
        self.assertIn("holder=", out)
        self.assertIn("parked=[]", out)
        self.assertIn("trace=[]", out)

    def test_worker_startup_failure_aborts_parked_workers(self):
        """CR 4764431383 (CodeRabbit CHILL minor): when worker 1's
        `t.start()` fails after worker 0 already parked at its start yield,
        the scheduler aborts immediately (worker 0 can never be picked:
        `parked + ended` never reaches n) and surfaces the ORIGINAL startup
        exception — instead of hanging until the watchdog converts the hang
        into a misleading stall report."""
        sched = self._sched(0, 0, stall=3)
        real_start = threading.Thread.start
        starts = []

        def counting_start(self):
            starts.append(self)
            if len(starts) == 3:  # watchdog, worker 0, worker 1
                # The finding's exact scenario: worker 0 parks FIRST, then
                # the later start fails.
                deadline = time.monotonic() + 5.0
                with sched._cond:
                    while not sched._parked and time.monotonic() < deadline:
                        sched._cond.wait(0.05)
                raise RuntimeError("start failed")
            return real_start(self)

        threading.Thread.start = counting_start
        try:
            with self.assertRaises(RuntimeError) as cm:
                sched.run_batch(lambda i: time.sleep(60), 2)
        finally:
            threading.Thread.start = real_start
        self.assertEqual(str(cm.exception), "start failed",
                         "the original startup exception, not a stall")
        self.assertTrue(sched._abort, "abort mode armed for parked workers")
        self.assertFalse(sched.stalled.is_set(), "a stall was NOT the failure")

    def test_lock_body_exception_keeps_yields(self):
        """A body exception raised INSIDE `da.locked` and caught by the hook's
        own code must not deschedule the thread: the outermost enter/exit
        yields still pair and depth returns to 0, so two later outermost
        locks in the same thread still yield their events (3 enter + 3 exit).
        """
        e = Env()
        try:
            path = os.path.join(e.wdir, "s3")
            base = os.path.basename(path)
            sched = self._sched(3, 0, stall=10)
            sched.install()
            try:
                depths = []

                def body(i):
                    for k in range(3):
                        try:
                            with da.locked(path):
                                if k == 0:
                                    raise RuntimeError("caught in-lock boom")
                        except RuntimeError:
                            pass
                        depths.append(getattr(sched.local, "depth", 0))

                sched.run_batch(body, 1)
                evs = [ev for (t, ev, l) in sched.trace_tuples()
                       if t == 0 and l == base and ev in ("enter", "exit")]
                self.assertEqual(evs, ["enter", "exit"] * 3,
                                 "caught in-lock exception broke the yield pairs: %r"
                                 % (sched.trace_tuples(),))
                self.assertEqual(depths, [0, 0, 0],
                                 "depth must return to 0 after each lock")
            finally:
                sched.uninstall()
        finally:
            e.cleanup()

    def test_never_entered_locked_leaves_depth(self):
        """A `da.locked(...)` CM that is created but never entered must not
        raise the scheduler depth: the increment lives inside the CM body,
        paired with the finally decrement. Afterward a real enter/exit still
        yields exactly one pair and depth returns to 0."""
        e = Env()
        try:
            path = os.path.join(e.wdir, "s0")
            base = os.path.basename(path)
            sched = self._sched(3, 0, stall=10)
            sched.install()
            try:
                def body(i):
                    orphan = da.locked(path)      # created, never entered
                    self.assertEqual(getattr(sched.local, "depth", 0), 0,
                                     "never-entered locked raised depth")
                    with da.locked(path):
                        pass
                    self.assertEqual(getattr(sched.local, "depth", 0), 0)
                    del orphan

                sched.run_batch(body, 1)
                evs = [ev for (t, ev, l) in sched.trace_tuples()
                       if t == 0 and l == base and ev in ("enter", "exit")]
                self.assertEqual(evs, ["enter", "exit"],
                                 "exactly one enter/exit pair: %r"
                                 % (sched.trace_tuples(),))
            finally:
                sched.uninstall()
        finally:
            e.cleanup()

    def test_holder_that_never_returns(self):
        """A holder blocked forever inside the real lock fails with the dump
        within a stubbed SCHED_STALL plus seconds — no hang."""
        e = Env()
        try:
            path = os.path.join(e.wdir, "s0")
            gate = threading.Event()  # never set
            sched = self._sched(4, 1, stall=2)
            sched.install()
            try:
                def never(i):
                    with da.locked(path):
                        gate.wait()
                t0 = time.monotonic()
                with self.assertRaises(AssertionError) as cm:
                    sched.run_batch(never, 1)
                self.assertLess(time.monotonic() - t0, 10.0, "bounded failure, no hang")
                msg = str(cm.exception)
                self.assertIn("stalled", msg)
                self.assertIn("holder=[0]", msg)  # the actual holder value
                self.assertIn("parked=[", msg)
            finally:
                gate.set()  # release the holder thread (rung-3 minor 1)
                sched.uninstall()
        finally:
            e.cleanup()

    # -- helpers ------------------------------------------------------------

    def _capture(self, test, e, sched, host, fake):
        """Session body for the determinism tests: run the mini session and
        capture trace + kinds."""
        old = test._install(sched)
        try:
            test._mini_session(e, host, fake, "s7")
        finally:
            test._uninstall(sched, old)
        return {"trace": sched.trace_tuples(), "kinds": list(fake.kinds)}

    def _run_scoped(self, seed, sched_seed, body, pre_start=None):
        """Build Env + FakeCT + Host, install the scheduler, run `body`,
        tear down. Returns `body`'s result (or None)."""
        # A new process's worth of module caches: memo state left by an
        # earlier run must not change which lock entries a batch thread makes.
        fresh_process()
        e = Env()
        rng = random.Random(seed)
        match = lambda query, kind=None: [fact("f%02d" % i)
                                          for i in rng.sample(range(14), 2)]
        fake = FakeCT(recall=[fact(x) for x in ("f00", "f01", "f02")], match=match)
        host = Host(self, e.env, random.Random(seed))
        sched = self._sched(seed, sched_seed, pre_start=pre_start)
        # Determinism guard (self-tests only): da._clock becomes a per-call
        # counter here so a wall-time budget branch can never fire mid-replay
        # in THESE tests (every budget compares a counter-valued deadline
        # against later counter reads). The real scheduled lanes (CI + the
        # D6.4 search) run the real wall clock BY DESIGN — a counter _clock
        # makes every remaining-budget check trivially pass (tried in
        # rung-1/rung-2 and reverted after 30 duplicate-fact violations) — so
        # (seed, sched_seed) replay-exactness there is CONDITIONAL on no
        # wall-clock budget branch firing (worst observed trace gap 0.172 s
        # vs SCHED_STALL 120 s; carrier: PR body residual + target-contract
        # follow-up).
        clock_reads = []
        real_clock = da._clock

        def _counter_clock():
            clock_reads.append(len(clock_reads) + 1)
            return len(clock_reads)

        da._clock = _counter_clock
        try:
            # The fake is installed like run_session's: every CT entry point
            # scripted, so no real `ct` spawn or wall-time budget branch can
            # make a batch thread's lock behavior timing-dependent.
            with patched(fake):
                result = body(self, e, sched, host, fake)
            self.assertTrue(clock_reads,
                            "the deterministic clock was never read: %r"
                            % (clock_reads,))
            self.assertTrue(
                all(isinstance(v, int) and v >= 1 for v in clock_reads),
                "the counter clock form was not installed: %r" % (clock_reads,))
            return result
        finally:
            da._clock = real_clock
            e.cleanup()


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


class StoreLifecycleTests(unittest.TestCase):
    """#128+#129 spec Testing items 4-8, Docker Agent side (D1, D2, D4)."""

    SID = "s-life"

    def setUp(self):
        fresh_process()
        self.e = Env()
        self.addCleanup(self.e.cleanup)
        ctx = patched(FakeCT(recall=[fact("fact_a")], match=lambda q: [fact("fact_b")]))
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        records = self.records = []

        class _Records(logging.Handler):
            def emit(self, record):
                records.append(record)

        handler, level = _Records(level=logging.DEBUG), da.logger.level
        da.logger.addHandler(handler)
        da.logger.setLevel(logging.DEBUG)
        self.addCleanup(da.logger.setLevel, level)
        self.addCleanup(da.logger.removeHandler, handler)
        self.path = da.session_path(self.e.wdir, self.SID)

    def hook(self, payload):
        return da.handle(payload, self.e.env)

    def count(self, text):
        return sum(text in r.getMessage() for r in self.records)

    def swap(self, obj, name, value):
        had, old = name in vars(obj), vars(obj).get(name)

        def restore():
            if had:
                setattr(obj, name, old)
            elif name in vars(obj):
                delattr(obj, name)
        setattr(obj, name, value)
        self.addCleanup(restore)
        return restore

    def on_store(self, **changes):
        self.hook(llm(self.SID))
        store = self.e.store(self.SID)
        self.assertEqual(store["state"], "on")
        store.update(changes)
        store["delivered_ids"] = ["fact_c"]
        da.save_store(self.e.wdir, self.SID, store)

    def pending_store(self):
        store = da.new_store(self.SID)
        store["boot_entries"] = []
        store["delivered_ids"] = ["fact_c"]
        da.save_store(self.e.wdir, self.SID, store)

    def raw(self):
        with open(self.path, "rb") as handle:
            return handle.read()

    def unreadable(self, allow=0):
        """open() on the store path raises PermissionError after `allow` reads."""
        real, path, seen = open, self.path, [0]

        def fake(file, mode="r", *a, **kw):
            if file == path and "r" in mode:
                seen[0] += 1
                if seen[0] > allow:
                    raise PermissionError("sharing violation")
            return real(file, mode, *a, **kw)
        return self.swap(da, "open", fake)

    def replace_fails(self, allow=0):
        """os.replace raises PermissionError after `allow` session writes."""
        real, seen = os.replace, [0]

        def fake(src, dst):
            if dst == self.path:
                seen[0] += 1
                if seen[0] <= allow:
                    return real(src, dst)
            raise PermissionError("replace denied")
        return self.swap(os, "replace", fake)

    def lock_times_out(self):
        def fake(*a, **kw):
            raise da.LockTimeout("busy")
        return self.swap(da, "locked", fake)

    def assert_one_io_line(self, failure_class):
        self.assertEqual(self.count("wisdom-da: hook failed"), 0)
        lines = [r for r in self.records if "store io failed" in r.getMessage()]
        self.assertEqual([r.getMessage() for r in lines],
                         ["wisdom-da: store io failed (%s)" % failure_class])
        self.assertTrue(lines[0].exc_info)

    # -- item 4 -----------------------------------------------------------

    def test_every_load_store_is_locked(self):
        depth, unlocked, reads = threading.local(), [], [0]
        real_locked, real_load = da.locked, da.load_store

        @contextlib.contextmanager
        def counting(*a, **kw):
            with real_locked(*a, **kw):
                depth.n = getattr(depth, "n", 0) + 1
                try:
                    yield
                finally:
                    depth.n -= 1

        def load(wdir, sid):
            # The harness's own inspection reads are not hook reads.
            caller = sys._getframe(1)
            if caller.f_code.co_filename == da.__file__:
                reads[0] += 1
                if not getattr(depth, "n", 0):
                    unlocked.append(caller.f_lineno)
            return real_load(wdir, sid)

        self.swap(da, "locked", counting)
        self.swap(da, "load_store", load)
        # The nested run must not depend on ExactlyOnceTests.setUpClass
        # having run in this process (selective -k / class-scoped runs
        # skip it): seed the knobs explicitly, then restore whatever the
        # class had (GLM review minor 1).
        saved = (ExactlyOnceTests.__dict__.get("session_seeds"),
                 ExactlyOnceTests.__dict__.get("sched_seeds"),
                 ExactlyOnceTests.__dict__.get("env_narrowed"))
        ExactlyOnceTests.session_seeds = range(7, 14)
        ExactlyOnceTests.sched_seeds = range(5, 10)
        ExactlyOnceTests.env_narrowed = True
        try:
            result = unittest.TestResult()
            ExactlyOnceTests("test_randomized_sessions").run(result)
            self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
        finally:
            for name, saved_value in (("session_seeds", saved[0]),
                                      ("sched_seeds", saved[1]),
                                      ("env_narrowed", saved[2])):
                if saved_value is None:
                    delattr(ExactlyOnceTests, name)
                else:
                    setattr(ExactlyOnceTests, name, saved_value)
        self.assertTrue(reads[0])
        self.assertEqual(sorted(set(unlocked)), [])

    def test_lock_timeout_fallback_still_inserts_the_block(self):
        self.on_store()
        before = self.raw()
        self.lock_times_out()
        self.assertIn("fact_a", json.dumps(self.hook(llm(self.SID))))
        self.assertEqual(self.raw(), before)
        self.assertEqual(self.count("hook failed"), 0)

    # -- item 5 -----------------------------------------------------------

    def _busy(self, payload, allow=0):
        before = self.raw()
        restore = self.unreadable(allow)
        self.assertIsNone(self.hook(payload))
        restore()
        self.assertEqual(self.raw(), before)
        self.assert_one_io_line("store_busy")
        self.assertEqual(self.count("class=store_busy"), 1)

    def test_unreadable_a3(self):
        self.on_store()
        before = self.raw()
        self.unreadable(allow=1)
        with self.assertRaises(da.StoreUnreadable):
            da.ensure_boot_entries(self.e.env, self.e.wdir, self.SID, PROJECT)
        self.assertEqual(self.raw(), before)
        self.assertFalse(issubclass(da.StoreUnreadable, OSError))

    def test_unreadable_a6(self):
        self.pending_store()
        self._busy(llm(self.SID), allow=2)

    def test_unreadable_a8(self):
        self.on_store()
        self._busy(prompt(self.SID, "question"))

    def test_unreadable_before_llm_call_pre_read(self):
        self.on_store()
        self._busy(llm(self.SID))

    # -- item 6 -----------------------------------------------------------

    def corrupt(self, kind):
        if kind == "json":
            data = b"{not json"
        else:
            store = da.new_store(self.SID, state="on")
            store["v"] = da.STORE_VERSION + 1
            data = json.dumps(store).encode()
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "wb") as handle:
            handle.write(data)

    def assert_latched(self):
        store = self.e.store(self.SID)
        self.assertEqual((store["state"], store["off_reason"]), ("off", "invalid_store"))
        for payload in (llm(self.SID), prompt(self.SID, "q"), tool(self.SID)):
            self.assertIsNone(self.hook(payload))
        self.assertEqual(self.e.store(self.SID)["delivered_ids"], [])

    def test_invalid_classified(self):
        for kind in ("json", "version"):
            self.corrupt(kind)
            self.assertIs(self.e.store(self.SID), da.INVALID)

    def test_invalid_latches_a3_a6_a8(self):
        def a3():
            self.corrupt(kind)
            self.assertIsNone(self.hook(llm(self.SID)))

        def a6():
            self.pending_store()
            real = da.render_bootstrap

            def render(*a, **kw):
                self.corrupt(kind)
                return real(*a, **kw)
            restore = self.swap(da, "render_bootstrap", render)
            self.assertIsNone(self.hook(llm(self.SID)))
            restore()

        def a8():
            self.corrupt(kind)
            self.assertIsNone(self.hook(prompt(self.SID, "question")))

        for kind in ("json", "version"):
            for site in (a3, a6, a8):
                with self.subTest(site=site.__name__, kind=kind):
                    site()
                    self.assert_latched()

    def test_invalid_at_reconfirm_latches_off(self):
        # Fold 3 hole (controller probe): the store turns INVALID BETWEEN
        # the unlocked pre-read (which converts INVALID to None) and the
        # locked re-confirm of a pending session. The re-confirm must
        # latch OFF with off_reason="invalid_store" (O-A) — not the
        # generic "unreadable", and never a sentinel mutation.
        self.pending_store()
        self.corrupt("json")
        self.assertIsNone(self.hook(llm(self.SID)))
        self.assert_latched()
        with open(self.path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle).get("off_reason"),
                             "invalid_store")
        self.assertEqual(self.count("hook failed"), 0)

    def test_invalid_under_fallback_never_writes(self):
        self.lock_times_out()
        for kind in ("json", "version"):
            self.corrupt(kind)
            before = self.raw()
            for messages in (None, "garbage"):
                payload = llm(self.SID)
                if messages:
                    payload["messages"] = messages
                self.assertIsNone(self.hook(payload))
            self.assertEqual(self.raw(), before)
        self.assertEqual(self.count("hook failed"), 0)

    # -- item 7 -----------------------------------------------------------

    def _write_fails(self, payload, allow=0):
        restore = self.replace_fails(allow)
        out = self.hook(payload)
        restore()
        self.assert_one_io_line("store_failed")
        return out

    def _pending_live(self):
        self.on_store(pending_live={"query": "q", "result": {
            "entries": [fact("fact_b")], "corrections": []}})

    def test_write_fails_a1(self):
        self.on_store(recent_keys=["k"])
        self.replace_fails()
        da._release_recent_key(self.e.wdir, self.SID, "k")
        self.assert_one_io_line("store_failed")

    def test_write_fails_a5(self):
        payload = llm(self.SID)
        payload["messages"] = "garbage"
        self.assertIsNone(self._write_fails(payload))

    def test_write_fails_a6(self):
        self.pending_store()
        self.assertIsNone(self._write_fails(llm(self.SID)))

    def test_write_fails_a7_still_inserts(self):
        self.on_store()
        self.assertIn("fact_a", json.dumps(self._write_fails(llm(self.SID))))

    def test_write_fails_a8(self):
        self.on_store()
        self.assertIsNone(self._write_fails(prompt(self.SID, "question")))

    def test_write_fails_a9(self):
        self.on_store()
        self.assertIsNone(self._write_fails(prompt(self.SID, "question"), allow=1))

    def test_write_fails_a10_returns_stub(self):
        self.on_store()
        resp = json.dumps({"wiki_entries": [{"id": "fact_a"}, {"id": "fact_d"}]})
        out = self._write_fails(tool(self.SID, name="curated_recall_context", category="mcp",
                                     args={"query": "q"}, response=resp))
        self.assertIn("in_context", json.dumps(out))

    def test_write_fails_a11(self):
        self._pending_live()
        self.assertIsNotNone(self.hook(tool(self.SID, use_id="u1")))
        self.assertIsNone(self._write_fails(tool(self.SID, use_id="u1", error=True)))

    def test_unreadable_a11(self):
        self.on_store()
        before = self.raw()
        restore = self.unreadable()
        self.assertIsNone(da.release_claim(self.e.env, self.e.wdir, self.SID, "u1"))
        restore()
        self.assertEqual(self.raw(), before)
        self.assert_one_io_line("store_busy")

    def test_lock_timeout_a12(self):
        self.on_store()
        self.lock_times_out()
        self.assertIsNone(self.hook(tool(self.SID)))
        self.assertEqual(self.count("class=lock_timeout"), 1)
        self.assertEqual(self.count("hook failed"), 0)

    def test_write_fails_a13(self):
        self._pending_live()
        self.assertIsNone(self._write_fails(tool(self.SID)))

    def test_write_fails_a14(self):
        self._pending_live()
        self.assertIsNone(self._write_fails(tool(self.SID), allow=1))

    # -- item 8 -----------------------------------------------------------

    def test_detector_counts_store_io_failures(self):
        with captured_hook_failures() as failures:
            da.logger.debug("wisdom-da: store io failed (store_failed)")
        self.assertEqual(len(failures), 1)


if __name__ == "__main__":
    unittest.main()
