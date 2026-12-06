#!/usr/bin/env python3
"""Exactly-once property test for the Claude Code adapter (AC 2).

Port of integrations/hermes/tests/test_exactly_once.py to Claude Code's
channels and lifecycle (spec 2026-10-16-claude-code-wisdom-parity-leg-design.md,
D7–D9). A model of "what the model can see" is driven through the real adapter
entry points over randomized sessions:

  * SessionStart(startup)  bootstrap block appended
  * UserPromptSubmit       live block appended (additionalContext)
  * PostToolUse            recall result appended, stubbed when rewritten
  * /compact               live context dropped (the summary carries no
                           markers), SessionStart(compact) output appended
  * /clear                 context wiped; new session id (observed host
                           behavior, F12) OR a retained id (forced — the
                           fail-closed branch) ⇒ OFF
  * --resume               context replayed as is, SessionStart(resume)
                           output appended ⇒ OFF for life

Property: while a session is ON no fact id is visible twice. Once a session is
OFF, live delivery never runs again and our own emissions (bootstrap + live)
never repeat a fact. Unstubbed agent-initiated tool results in an OFF session
are out of scope by design (D9, Hermes parity: restored sessions never stub).

Run: python3 -m unittest tests.test_exactly_once_cc -v
"""

from __future__ import annotations

import builtins
import contextlib
import json
import logging
import os
import random
import re
import sys
import tempfile
import threading
import time
import traceback
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "hooks"))

import ct_wisdom_cc as cc  # noqa: E402
import ct_ledger  # noqa: E402
import ct_wisdom  # noqa: E402
import ct_wisdom_activity  # noqa: E402
import ct_wisdom_live  # noqa: E402

UNIVERSE = ["fact_%02d" % i for i in range(16)]
TOOL = "mcp__curated-thoughts__curated_recall_context"
SESSIONS = 200


def item(fid, supersedes=None):
    return {"id": fid, "title": "T" + fid, "text": "body " + fid,
            "supersedes": supersedes or [], "provenance": None}


def visible_counts(context, ours_only=False):
    counts = Counter()
    for kind, payload in context:
        if kind in ("boot", "live", "act"):
            for fid in UNIVERSE:
                counts[fid] += payload.count(ct_ledger.marker(fid))
        elif kind == "tool" and not ours_only:
            for block in payload:
                inner = json.loads(block["text"])
                for entry in inner["wiki_entries"]:
                    if not entry.get("in_context"):
                        counts[entry["id"]] += 1
    return counts


class TestExactlyOnceClaudeCode(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = {"CLAUDE_PLUGIN_DATA": tmp.name}
        self.rng = random.Random(20261016)
        self.boot = []
        self.match_calls_while_off = 0
        self.kinds = Counter()     # kind -> matches (Task 9: flag threading)
        self.off = False
        for mod, name, value in [
            (ct_wisdom, "discover_ct", lambda env=None: ("/fake/ct", None)),
            (ct_wisdom_live, "has_match_capability", lambda p: True),
            (ct_wisdom_live, "match_wisdom", self.fake_match),
            (ct_wisdom, "has_brief_capability", lambda p: True),
            (ct_wisdom, "run_brief", lambda p, cwd: (ct_wisdom.Brief(
                "repo", [("T" + f, "body " + f, f, None, None) for f in self.boot], "Covered: x"), None)),
            (ct_wisdom, "recall_wiki", lambda p, q: ([], None)),
        ]:
            orig = getattr(mod, name)
            setattr(mod, name, value)
            self.addCleanup(setattr, mod, name, orig)

    def fake_match(self, path, text, max_n, exclude, kind=None, cwd=None):
        self.kinds[kind] += 1
        if self.off:
            self.match_calls_while_off += 1
        rng = self.rng
        pool = UNIVERSE if rng.random() < 0.5 else [f for f in UNIVERSE if f not in exclude]
        entries = [item(f) for f in rng.sample(pool, min(len(pool), max_n))]
        corrections = []
        if exclude and rng.random() < 0.3:
            corrections.append(item(rng.choice(UNIVERSE), supersedes=[rng.choice(exclude)]))
        sent = kind is not None and (
            kind != "path" or ct_wisdom.root_cwd_ok(cwd, path, os.environ))
        return {"entries": entries, "corrections": corrections}, None, sent

    def session_start(self, sid, source):
        return cc.session_start({"session_id": sid, "hook_event_name": "SessionStart",
                                 "source": source, "cwd": "/tmp/p"}, env=self.env)

    def check(self, context, where):
        counts = visible_counts(context, ours_only=self.off)
        dupes = {f: n for f, n in counts.items() if n > 1}
        self.assertEqual(dupes, {}, where)

    def test_no_fact_twice_in_the_live_context(self):
        rng = self.rng
        seen_events = Counter()
        for s in range(SESSIONS):
            sid = "prop-%d" % s
            self.off = False
            self.boot = rng.sample(UNIVERSE, rng.randint(0, 3))
            context = []
            block = self.session_start(sid, "startup")
            if block:
                context.append(("boot", block))
            for step in range(rng.randint(1, 14)):
                where = "session %s step %d" % (sid, step)
                roll = rng.random()
                if roll < 0.08:  # /compact
                    seen_events["compact"] += 1
                    context = []
                    replay = self.session_start(sid, "compact")
                    if replay:
                        context.append(("boot", replay))
                    self.check(context, where + " after compact")
                    continue
                if roll < 0.14:  # /clear
                    context = []
                    self.boot = rng.sample(UNIVERSE, rng.randint(0, 3))
                    if rng.random() < 0.5:  # observed host: new id => fresh session
                        seen_events["clear_new_id"] += 1
                        sid = sid + "-c%d" % step
                        self.off = False
                    else:  # retained id => OFF for life
                        seen_events["clear_same_id"] += 1
                        self.off = True
                    block = self.session_start(sid, "clear")
                    if block:
                        context.append(("boot", block))
                    self.check(context, where + " after clear")
                    continue
                if roll < 0.20:  # --resume: the transcript replays as is
                    seen_events["resume"] += 1
                    self.off = True
                    extra = self.session_start(sid, "resume")
                    if extra:
                        context.append(("boot", extra))
                    self.check(context, where + " after resume")
                    continue

                seen_events["turn"] += 1
                out = cc.user_prompt_submit(
                    {"session_id": sid, "prompt_id": "%s-%d" % (sid, step),
                     "hook_event_name": "UserPromptSubmit", "prompt": "question %d" % step},
                    env=self.env)
                if self.off:
                    self.assertIsNone(out, where + ": delivery after OFF")
                elif out:
                    context.append(("live", out["hookSpecificOutput"]["additionalContext"]))
                self.check(context, where + " after turn")
                for _ in range(rng.randint(0, 2)):
                    ids = rng.sample(UNIVERSE, rng.randint(0, 4))
                    blocks = [{"type": "text", "text": json.dumps({
                        "wiki_entries": [{"id": f, "title": "T" + f, "text": "body " + f} for f in ids],
                        "code_chunks": [], "query": "q"})}]
                    res = cc.post_tool_use({"session_id": sid, "hook_event_name": "PostToolUse",
                                            "tool_name": TOOL, "tool_response": blocks}, env=self.env)
                    shown = res["hookSpecificOutput"]["updatedToolOutput"] if res else blocks
                    if res:
                        seen_events["stub"] += 1
                    context.append(("tool", shown))
                    self.check(context, where + " after tool")
        self.assertEqual(self.match_calls_while_off, 0, "ct was consulted for an OFF session")
        # The randomization must actually exercise every lifecycle path.
        for event in ("compact", "clear_new_id", "clear_same_id", "resume", "turn", "stub"):
            self.assertGreater(seen_events[event], 10, event)


class TestExactlyOnceWithActivity(TestExactlyOnceClaudeCode):
    """Spec 2026-10-17 (autonomous work): activity batches on the main thread
    and in subagents (executed and denied calls) interleaved with user turns,
    recalls (main: stubbed; subagent: recorded, never stubbed), /compact,
    --resume and both /clear branches. Each subagent has its own context; the
    session tree shares one ledger, so no fact is visible twice in any one
    context and no fact WE emit appears in two contexts of a tree."""

    FILES = ["src/m%d.py" % i for i in range(6)]
    COMMANDS = ["pnpm test", "git status", "npm run build", "make lint"]

    def setUp(self):
        super().setUp()
        project = tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.project = project.name
        os.makedirs(os.path.join(self.project, ".git"))
        for rel in self.FILES:
            os.makedirs(os.path.dirname(os.path.join(self.project, rel)), exist_ok=True)
            open(os.path.join(self.project, rel), "a").close()
        self.env = dict(self.env, HOME=os.path.join(self.project, ".nohome"), USER="tester")
        self.uid = 0

    def call(self, rng):
        self.uid += 1
        use_id = "toolu_%06d" % self.uid
        if rng.random() < 0.6:
            tool = rng.choice(["Read", "Edit", "Write"])
            return {"tool_name": tool, "tool_input": {"file_path": rng.choice(self.FILES)},
                    "tool_use_id": use_id, "tool_response": "ok"}
        return {"tool_name": "Bash", "tool_input": {"command": rng.choice(self.COMMANDS)},
                "tool_use_id": use_id, "tool_response": "ok"}

    def recall(self, rng, sid, agent):
        ids = rng.sample(UNIVERSE, rng.randint(0, 4))
        blocks = [{"type": "text", "text": json.dumps({
            "wiki_entries": [{"id": f, "title": "T" + f, "text": "body " + f} for f in ids],
            "code_chunks": [], "query": "q"})}]
        payload = {"session_id": sid, "hook_event_name": "PostToolUse", "tool_name": TOOL,
                   "tool_response": blocks, "tool_use_id": "toolu_r%06d" % self.uid}
        if agent:
            payload.update(agent_id=agent, agent_type="general-purpose")
        res = cc.handle(payload, env=self.env)
        return res["hookSpecificOutput"]["updatedToolOutput"] if res else blocks

    def batch(self, rng, sid, agent):
        calls = [self.call(rng) for _ in range(rng.randint(1, 3))]
        for c in calls:
            if rng.random() < 0.8:  # executed; the rest were denied (spec D3)
                payload = {"session_id": sid, "hook_event_name": "PostToolUse", "cwd": self.project,
                           "tool_name": c["tool_name"], "tool_input": c["tool_input"],
                           "tool_use_id": c["tool_use_id"], "tool_response": {}}
                if agent:
                    payload["agent_id"] = agent
                cc.handle(payload, env=self.env)
        payload = {"session_id": sid, "hook_event_name": "PostToolBatch", "cwd": self.project,
                   "tool_calls": calls}
        if agent:
            payload.update(agent_id=agent, agent_type="general-purpose")
        out = cc.handle(payload, env=self.env)
        return out["hookSpecificOutput"]["additionalContext"] if out else None

    def check_tree(self, main, subs, where):
        for name, context in [("main", main)] + sorted(subs.items()):
            self.check(context, "%s [%s]" % (where, name))
        if self.off:
            return
        owner = {}
        for name, context in [("main", main)] + sorted(subs.items()):
            for kind, payload in context:
                if kind not in ("live", "act"):
                    continue
                # Delivered facts carry the full marker; a correction's
                # "supersedes ct-fact:<old>" reference is not a delivery.
                for fid in [f for f in UNIVERSE if ct_ledger.marker(f) in payload]:
                    self.assertNotIn(fid, owner, "%s: %s in %s and %s" % (
                        where, fid, owner.get(fid), name))
                    owner[fid] = name

    def test_no_fact_twice_with_activity(self):
        self.run_sessions(self.rng, seed_targets=False)
        self.assertGreater(self.kinds[None], 0, "the positional form was exercised")
        self.assertEqual(sum(n for k, n in self.kinds.items() if k is not None), 0,
                         "no session ran flag-capable here")

    def test_no_fact_twice_with_a_target_capable_share(self):
        """A randomized share of sessions run target-capable (`_targets`
        seeded per session): flag calls thread `kind`/`cwd`, and exactly-once
        still holds across every delivery channel."""
        self.run_sessions(random.Random(20261128), seed_targets=True)
        self.assertGreater(sum(n for k, n in self.kinds.items() if k is not None), 0,
                           "the target-capable share actually exercised the flags")
        self.assertGreater(self.kinds[None], 0, "the positional share was exercised too")

    def run_sessions(self, rng, seed_targets=False):
        """The randomized multi-session property body: sessions, subagents,
        compaction, /clear branches, --resume; exactly-once asserted after
        every step. With `seed_targets`, a coin flips the target-flag memo
        per session."""
        ct_wisdom_activity.reset_caches()
        self.addCleanup(ct_wisdom_live.reset_capability_cache)
        seen = Counter()
        for s in range(SESSIONS):
            sid = "act-%d" % s
            with ct_wisdom_live._capability_lock:
                if seed_targets and rng.random() < 0.5:
                    ct_wisdom_live._targets["/fake/ct"] = True
                else:
                    ct_wisdom_live._targets.pop("/fake/ct", None)
            self.off = False
            self.boot = rng.sample(UNIVERSE, rng.randint(0, 3))
            main, subs = [], {}
            block = self.session_start(sid, "startup")
            if block:
                main.append(("boot", block))
            for step in range(rng.randint(2, 18)):
                where = "session %s step %d" % (sid, step)
                roll = rng.random()
                if roll < 0.06:
                    seen["compact"] += 1
                    main = []
                    replay = self.session_start(sid, "compact")
                    if replay:
                        main.append(("boot", replay))
                elif roll < 0.10:
                    main, subs = [], {}
                    self.boot = rng.sample(UNIVERSE, rng.randint(0, 3))
                    if rng.random() < 0.5:
                        seen["clear_new_id"] += 1
                        sid = sid + "-c%d" % step
                        self.off = False
                    else:
                        seen["clear_same_id"] += 1
                        self.off = True
                    block = self.session_start(sid, "clear")
                    if block:
                        main.append(("boot", block))
                elif roll < 0.14:
                    seen["resume"] += 1
                    self.off = True
                    subs = {}
                    extra = self.session_start(sid, "resume")
                    if extra:
                        main.append(("boot", extra))
                elif roll < 0.30:
                    seen["turn"] += 1
                    out = cc.user_prompt_submit(
                        {"session_id": sid, "prompt_id": "%s-%d" % (sid, step),
                         "hook_event_name": "UserPromptSubmit", "prompt": "q %d" % step},
                        env=self.env)
                    if self.off:
                        self.assertIsNone(out, where)
                    elif out:
                        main.append(("live", out["hookSpecificOutput"]["additionalContext"]))
                elif roll < 0.42:
                    agent = None
                    if subs and rng.random() < 0.5:
                        agent = rng.choice(sorted(subs))
                    seen["recall_sub" if agent else "recall_main"] += 1
                    shown = self.recall(rng, sid, agent)
                    (subs[agent] if agent else main).append(("tool", shown))
                else:
                    agent = None
                    if rng.random() < 0.4:
                        agent = rng.choice(sorted(subs)) if subs and rng.random() < 0.6 \
                            else "ag%04d" % len(subs)
                        subs.setdefault(agent, [])
                    block = self.batch(rng, sid, agent)
                    if block:
                        self.assertFalse(self.off, where + ": activity after OFF")
                        seen["act_sub" if agent else "act_main"] += 1
                        (subs[agent] if agent else main).append(("act", block))
                self.check_tree(main, subs, where)
        self.assertEqual(self.match_calls_while_off, 0, "ct was consulted for an OFF session")
        for event in ("compact", "clear_new_id", "clear_same_id", "resume", "turn",
                      "recall_main", "recall_sub", "act_main", "act_sub"):
            self.assertGreater(seen[event], 10, event)


_FAILURE_RE = re.compile(
    r"^wisdom-cc: (store io|live hook|activity hook|activity ct call|executed record"
    r"|key release|store update) failed")


@contextlib.contextmanager
def captured_hook_failures():
    """Claude Code copy of the widened detector (spec D4.4)."""
    records = []

    class _Capture(logging.Handler):
        def emit(self, record):
            if _FAILURE_RE.match(record.getMessage()):
                records.append(record)

    handler = _Capture(level=logging.DEBUG)
    old_level = cc.logger.level
    cc.logger.addHandler(handler)
    cc.logger.setLevel(logging.DEBUG)
    try:
        yield records
    finally:
        cc.logger.removeHandler(handler)
        cc.logger.setLevel(old_level)


def assert_no_failures(records):
    if records:
        raise AssertionError("lane failed: %d swallowed hook failure(s):\n%s" % (
            len(records), "\n---\n".join(
                r.getMessage() + "\n" + ("".join(traceback.format_exception(*r.exc_info))
                                         if r.exc_info else "")
                for r in records)))


def _parse_free_sessions(raw):
    n = int(raw)
    if n < FreeRunningCC.SESSIONS:
        raise ValueError("CT_EO_FREE_SESSIONS=%r is below the floor SESSIONS=%d"
                         % (raw, FreeRunningCC.SESSIONS))
    return n


def _parse_free_contend(raw):
    if raw not in ("0", "1"):
        raise ValueError("CT_EO_FREE_CONTEND=%r is not '0' or '1'" % (raw,))
    return raw == "1"


def recall_blocks(ids):
    return [{"type": "text", "text": json.dumps({
        "wiki_entries": [{"id": f, "title": "T" + f, "text": "body " + f} for f in ids],
        "code_chunks": [], "query": "q"})}]


class CCEnv(unittest.TestCase):
    """A temp data dir with CT faked by thread-safe, query-keyed answers."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.env = {"CLAUDE_PLUGIN_DATA": tmp.name, "HOME": tmp.name, "USER": "tester"}
        os.makedirs(os.path.join(tmp.name, ".git"))
        self.seed = 0
        for mod, name, value in [
            (ct_wisdom, "discover_ct", lambda env=None: ("/fake/ct", None)),
            (ct_wisdom_live, "has_match_capability", lambda p: True),
            (ct_wisdom_live, "match_wisdom", self.fake_match),
            (ct_wisdom, "has_brief_capability", lambda p: True),
            (ct_wisdom, "run_brief", lambda p, cwd: (ct_wisdom.Brief(
                "repo", [("Tfact_00", "body", "fact_00", None, None)], "Covered: x"), None)),
            (ct_wisdom, "recall_wiki", lambda p, q: ([], None)),
        ]:
            orig = getattr(mod, name)
            setattr(mod, name, value)
            self.addCleanup(setattr, mod, name, orig)
        ct_wisdom_activity.reset_caches()
        self.ddir = cc.data_dir(self.env)

    def fake_match(self, path, text, max_n, exclude, kind=None, cwd=None):
        rng = random.Random("%d:%s" % (self.seed, text))
        entries = [item(f) for f in rng.sample(UNIVERSE, max_n)]
        return {"entries": entries, "corrections": []}, None, kind is not None

    def start(self, sid, source="startup"):
        return cc.session_start({"session_id": sid, "hook_event_name": "SessionStart",
                                 "source": source, "cwd": self.tmp}, env=self.env)

    def prompt(self, sid):
        return cc.handle({"session_id": sid, "prompt_id": sid + "-p",
                          "hook_event_name": "UserPromptSubmit",
                          "prompt": "question"}, env=self.env)

    def recall(self, sid, ids):
        return cc.handle({"session_id": sid, "hook_event_name": "PostToolUse",
                          "tool_name": TOOL, "tool_response": recall_blocks(ids)}, env=self.env)

    def read_call(self, sid, use_id="toolu_1"):
        return {"session_id": sid, "hook_event_name": "PostToolUse", "cwd": self.tmp,
                "tool_name": "Bash", "tool_input": {"command": "git status"},
                "tool_use_id": use_id, "tool_response": {}}

    def batch(self, sid, calls):
        return cc.handle({"session_id": sid, "hook_event_name": "PostToolBatch",
                          "cwd": self.tmp, "tool_calls": calls}, env=self.env)

    def path(self, sid):
        return cc.session_path(self.ddir, sid)

    def disk(self, sid):
        with open(self.path(sid), "rb") as handle:
            return handle.read()

    def store(self, sid):
        return cc.load_store(self.ddir, sid)


class FreeRunningCC(CCEnv):
    """Spec D5: each batch's PostToolUse calls (and a concurrent
    UserPromptSubmit) run on threads, then PostToolBatch."""

    SESSIONS = 40
    free_sessions = SESSIONS
    contend = False

    @classmethod
    def setUpClass(cls):
        raw = os.environ.get("CT_EO_FREE_SESSIONS")
        cls.free_sessions = cls.SESSIONS if raw is None else _parse_free_sessions(raw)
        raw = os.environ.get("CT_EO_FREE_CONTEND")
        cls.contend = False if raw is None else _parse_free_contend(raw)

    def run_threads(self, payloads, where):
        results, errors, order = [None] * len(payloads), [], []

        def run(i):
            try:
                results[i] = cc.handle(payloads[i], env=self.env)
            except BaseException as exc:
                errors.append((i, exc))
            finally:
                order.append(i)

        threads = [threading.Thread(target=run, args=(i,)) for i in range(len(payloads))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if errors:
            raise AssertionError("%s: index %d raised %r; completion order %r"
                                 % (where, errors[0][0], errors[0][1], order))
        return results, order

    def run_session(self, seed, seen):
        self.seed = seed
        rng = random.Random(seed)
        sid, context, orders, uid = "free-%d" % seed, [], [], 0
        block = self.start(sid)
        if block:
            context.append(("boot", block))
        for step in range(rng.randint(2, 6)):
            where = "seed %d step %d" % (seed, step)
            calls = []
            for _ in range(rng.randint(1, 4)):
                uid += 1
                call = self.read_call(sid, "toolu_%d" % uid)
                if rng.random() < 0.5:
                    call.update(tool_name=TOOL, tool_input={}, tool_response=recall_blocks(
                        rng.sample(UNIVERSE, rng.randint(1, 4))))
                else:
                    call["tool_input"] = {"command": "make t%d" % uid}
                calls.append(call)
            payloads = list(calls)
            if rng.random() < 0.6:
                payloads.append({"session_id": sid, "prompt_id": "%s-%d" % (sid, step),
                                 "hook_event_name": "UserPromptSubmit",
                                 "prompt": "question %d" % step})
            results, order = self.run_threads(payloads, where)
            orders.append(order)
            shown_calls = []
            for payload, out in zip(payloads, results):
                if payload["hook_event_name"] == "UserPromptSubmit":
                    if out:
                        seen["live"] += 1
                        context.append(("live", out["hookSpecificOutput"]["additionalContext"]))
                    continue
                if payload["tool_name"] == TOOL:
                    if out:
                        seen["stub"] += 1
                        payload = dict(payload, tool_response=out["hookSpecificOutput"]
                                       ["updatedToolOutput"])
                    context.append(("tool", payload["tool_response"]))
                shown_calls.append(payload)
            out = self.batch(sid, shown_calls)
            if out:
                seen["act"] += 1
                context.append(("act", out["hookSpecificOutput"]["additionalContext"]))
            dupes = {f: n for f, n in visible_counts(context).items() if n > 1}
            self.assertEqual(dupes, {}, "%s completion orders %r" % (where, orders))

    def test_free_running_batches_exactly_once(self):
        t0 = time.monotonic()
        old = sys.getswitchinterval()
        mode = "contend" if self.contend else "plain"
        seen = Counter()
        try:
            if self.contend:
                sys.setswitchinterval(1e-5)
            with captured_hook_failures() as failures:
                for seed in range(self.free_sessions):
                    try:
                        self.run_session(seed, seen)
                        assert_no_failures(failures)
                    except Exception as exc:
                        raise AssertionError("free-running lane failed: mode=%s seed=%d N=%d"
                                             % (mode, seed, self.free_sessions)) from exc
                    if (seed + 1) % 40 == 0:
                        print("[progress] cc free-running mode=%s N=%d done=%d"
                              % (mode, self.free_sessions, seed + 1))
        finally:
            sys.setswitchinterval(old)
        for event in ("live", "stub", "act"):
            self.assertGreater(seen[event], 0, event)
        print("[coverage] cc test_free_running_batches_exactly_once: mode=%s sessions=%d "
              "wall=%.2fs %s" % (mode, self.free_sessions, time.monotonic() - t0, dict(seen)))


class KnobParseTestsCC(unittest.TestCase):
    def test_free_sessions(self):
        self.assertEqual(_parse_free_sessions("40"), 40)
        self.assertEqual(_parse_free_sessions("400"), 400)
        for bad in ("39", "x", ""):
            with self.assertRaises(ValueError):
                _parse_free_sessions(bad)

    def test_free_contend(self):
        self.assertFalse(_parse_free_contend("0"))
        self.assertTrue(_parse_free_contend("1"))
        for bad in ("", "yes", "2"):
            with self.assertRaises(ValueError):
                _parse_free_contend(bad)


class StoreLifecycleTestsCC(CCEnv):
    def put(self, sid, text):
        with open(self.path(sid), "w", encoding="utf-8") as handle:
            handle.write(text)

    def test_every_read_is_locked_and_fallback_replays_block(self):
        depth = threading.local()
        real_locked, real_load, unlocked = cc.locked, cc.load_store, []

        @contextlib.contextmanager
        def counting(*a, **k):
            with real_locked(*a, **k):
                depth.n = getattr(depth, "n", 0) + 1
                try:
                    yield
                finally:
                    depth.n -= 1

        def load(*a):
            if not getattr(depth, "n", 0):
                unlocked.append(traceback.extract_stack()[-2].lineno)
            return real_load(*a)

        with mock.patch.object(cc, "locked", counting), mock.patch.object(cc, "load_store", load):
            block = self.start("s")
            for source in ("compact", "clear", "resume", "fork"):
                self.start("s2")
                self.start("s2", source)
            self.prompt("s")
            self.recall("s", ["fact_01"])
            cc.handle(self.read_call("s"), env=self.env)
            self.batch("s", [self.read_call("s")])
        self.assertEqual(unlocked, [])
        self.assertTrue(block)
        before = self.disk("s")
        with mock.patch.object(cc, "locked", side_effect=cc.LockTimeout("busy")):
            self.assertEqual(self.start("s", "compact"), block)
        self.assertEqual(self.disk("s"), before)

    def test_invalid_resume_latches_off(self):
        self.start("s")
        data = json.loads(self.disk("s"))
        data["v"] = cc.STORE_VERSION + 1
        for bad in ("{not json", json.dumps(data), "[]"):
            self.put("s", bad)
            self.assertIs(self.store("s"), cc.INVALID)
            # F7/rule 1: on resume the original block is already in the
            # replayed transcript — the hook must latch OFF *and* emit
            # nothing, not the fresh re-render of the same facts.
            self.assertEqual(self.start("s", "resume"), "")
            self.assertEqual((self.store("s")["state"], self.store("s")["off_reason"]),
                             ("off", "invalid_store"))
            self.assertIsNone(self.prompt("s"))

    def test_invalid_resume_reread_emits_nothing(self):
        # Opus-review M1, second path: valid at the pre-read, INVALID at
        # the locked re-read — the fresh render must not reach the
        # transcript on resume either.
        self.start("s")
        self.put("s", "{not json")
        with mock.patch.object(cc, "_read_store", return_value=None):
            self.assertEqual(self.start("s", "resume"), "")
        self.assertEqual(self.store("s")["off_reason"], "invalid_store")

    def test_invalid_at_resume_reread_latches_off(self):
        self.start("s")
        valid = self.store("s")
        self.put("s", "{not json")
        with mock.patch.object(cc, "_read_store", return_value=valid):
            self.start("s", "resume")
        self.assertEqual(self.store("s")["off_reason"], "invalid_store")
        # opus-review m1: the OFF latch preserves the first delivery's
        # block and ids for a later compact replay (rule 2).
        self.assertEqual(self.store("s")["bootstrap_block"],
                         valid["bootstrap_block"])
        self.assertEqual(self.store("s")["bootstrap_ids"],
                         valid["bootstrap_ids"])

    def test_invalid_startup_and_clear_new_initialize_on(self):
        for source in ("startup", "clear"):
            os.makedirs(os.path.dirname(str(self.path(source))), exist_ok=True)
            self.put(source, "{not json")
            self.start(source, source)
            self.assertEqual(self.store(source)["state"], "on")

    def test_invalid_other_sites_skip_without_write(self):
        self.start("s")
        self.put("s", "{not json")
        with captured_hook_failures() as failures:
            self.start("s", "compact")
            self.assertIsNone(self.prompt("s"))
            self.assertIsNone(self.recall("s", ["fact_01"]))
            self.assertIsNone(cc.handle(self.read_call("s"), env=self.env))
            self.assertIsNone(self.batch("s", [self.read_call("s")]))
            cc._release_key(self.ddir, "s", "", "k")
        self.assertEqual(failures, [])
        self.assertEqual(self.disk("s"), b"{not json")

    @contextlib.contextmanager
    def unreadable(self, sid, times):
        real, left, target = builtins.open, [times], str(self.path(sid))

        def fake(file, mode="r", *a, **k):
            if str(file) == target and mode == "r" and left[0]:
                left[0] -= 1
                raise PermissionError(13, "denied", target)
            return real(file, mode, *a, **k)

        with mock.patch.object(builtins, "open", fake):
            yield

    def test_read_retry(self):
        self.start("s")
        with self.unreadable("s", 4):
            self.assertEqual(self.store("s")["state"], "on")
        with self.unreadable("s", 5), self.assertRaises(cc.StoreUnreadable):
            self.store("s")
        self.assertFalse(issubclass(cc.StoreUnreadable, OSError))

    def test_unreadable_never_overwrites(self):
        self.start("s")
        before = self.disk("s")
        for call in (lambda: self.prompt("s"), lambda: self.recall("s", ["fact_01"]),
                     lambda: cc.handle(self.read_call("s"), env=self.env),
                     lambda: self.batch("s", [self.read_call("s")])):
            with captured_hook_failures() as failures, self.unreadable("s", -1):
                self.assertIsNone(call())
            self.assertEqual([r.getMessage() for r in failures],
                             ["wisdom-cc: store io failed (store_busy)"])
        self.assertEqual(self.disk("s"), before)

    def test_unreadable_at_resume_reread_keeps_store_off(self):
        self.start("s")
        valid = self.store("s")
        with mock.patch.object(cc, "_read_store", return_value=valid), self.unreadable("s", 5):
            self.start("s", "resume")
        self.assertEqual(self.store("s")["off_reason"], "resume")

    def test_unreadable_clear_never_rearms(self):
        self.start("s")
        with self.unreadable("s", -1):
            self.start("s", "clear")
        self.assertIsNone(self.store("s"))

    def assert_write_failed(self, call):
        with captured_hook_failures() as failures, \
                mock.patch.object(os, "replace", side_effect=PermissionError(13, "denied")):
            out = call()
        self.assertEqual([r.getMessage() for r in failures],
                         ["wisdom-cc: store io failed (store_failed)"])
        with self.assertRaisesRegex(AssertionError, "PermissionError"):
            assert_no_failures(failures)
        return out

    def test_write_failures_are_classified(self):
        self.start("s")
        call = self.read_call("s")
        self.assertIsNone(self.assert_write_failed(lambda: self.prompt("s")))       # C6
        out = self.assert_write_failed(lambda: self.recall("s", ["fact_00", "fact_15"]))  # C7
        self.assertIn("updatedToolOutput", out["hookSpecificOutput"])
        self.assertIsNone(self.assert_write_failed(                                 # C8
            lambda: cc.handle(call, env=self.env)))
        cc.handle(call, env=self.env)
        self.assertIsNone(self.assert_write_failed(lambda: self.batch("s", [call])))  # C11
        store = self.store("s")
        cc.agent_entry(store, "")["keys"].append("k")
        cc.save_store(self.ddir, "s", store)
        self.assert_write_failed(lambda: cc._release_key(self.ddir, "s", "", "k"))  # C9

    def test_phase_c_write_failure_emits_nothing(self):                             # C12
        self.start("s")
        call = self.read_call("s")
        cc.handle(call, env=self.env)
        real, count = cc.save_store, [0]

        def second_fails(*a):
            count[0] += 1
            if count[0] == 2:
                raise PermissionError(13, "denied")
            return real(*a)

        with captured_hook_failures() as failures, \
                mock.patch.object(cc, "save_store", second_fails):
            self.assertIsNone(self.batch("s", [call]))
        self.assertEqual(count[0], 2)
        self.assertEqual([r.getMessage() for r in failures],
                         ["wisdom-cc: store io failed (store_failed)"])


if __name__ == "__main__":
    unittest.main()
