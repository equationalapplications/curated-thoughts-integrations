#!/usr/bin/env python3
"""Autonomous-work delivery for Claude Code (spec 2026-10-17-claude-code-
autonomous-work-wisdom-design.md): the executed record (D3), the rate rule
(D5), the block (D6), write-before-emit (D7), subagents and the shared
ledger (D8), the latch (D9), the ct cache and budget (D10), verbose mode
(D11), fail-closed classes and marker hygiene.

In-process; the ct layer is patched and every store lives in a temp
CLAUDE_PLUGIN_DATA. Run: python3 -m unittest tests.test_activity_delivery_cc -v
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
INTEGRATION = HERE.parent
sys.path.insert(0, str(INTEGRATION / "hooks"))

import ct_wisdom_cc as cc  # noqa: E402
import ct_env  # noqa: E402
import ct_hook_store  # noqa: E402
import ct_ledger  # noqa: E402
import ct_wisdom  # noqa: E402
import ct_wisdom_activity  # noqa: E402
import ct_wisdom_live  # noqa: E402

# The real has_target_flags, saved before Base patches it (seed() uses it).
_REAL_HAS_TARGET_FLAGS = ct_wisdom_live.has_target_flags
# The real check probe (absent before spec 2026-12-01 D1) and the mark's window.
_REAL_PROBE_MATCH_HELP = getattr(ct_wisdom_live, "probe_match_help", None)
TARGETS_FAIL_TTL = getattr(ct_wisdom_live, "TARGETS_FAIL_TTL", 3600)


def age_ct_marker(wdir):
    """Move the ct.json `targets_failed_at` marker (if any) past its TTL."""
    path = cc._ct_cache_path(wdir)
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if "targets_failed_at" in data:
        data["targets_failed_at"] -= TARGETS_FAIL_TTL + 1
        Path(path).write_text(json.dumps(data), encoding="utf-8")


def age_breaker(data_dir):
    """Rewrite the breaker file's `open_until` to a time already past."""
    path = cc.breaker_path(data_dir)
    state = json.loads(Path(path).read_text(encoding="utf-8"))
    state["open_until"] = time.time() - 1
    Path(path).write_text(json.dumps(state), encoding="utf-8")

SID = "7d1c2a00-0000-4000-8000-00000000a001"
RECALL = "mcp__curated-thoughts__curated_recall_context"
HEADING = "## Curated Thoughts — relevant to this step"

PROJECT = os.path.realpath(tempfile.mkdtemp(prefix="ct-cc-act-"))
os.makedirs(os.path.join(PROJECT, ".git"))
for _rel in ("src/a.py", "src/b.py", "README.md", "package.json"):
    os.makedirs(os.path.dirname(os.path.join(PROJECT, _rel)), exist_ok=True)
    open(os.path.join(PROJECT, _rel), "a").close()


def tearDownModule():
    shutil.rmtree(PROJECT, ignore_errors=True)


def fact(fid, title=None, text=None, supersedes=None):
    return {"id": fid, "title": title or ("Title " + fid), "text": text or ("Text of " + fid),
            "provenance": "user_stated", "supersedes": list(supersedes or []), "score": 0.8}


_N = [0]


def call(tool="Read", args=None, response="1\tx\n", use_id=None):
    if use_id is None:
        _N[0] += 1
        use_id = "toolu_%04d" % _N[0]
    return {"tool_name": tool, "tool_input": args if args is not None else {"file_path": "src/a.py"},
            "tool_use_id": use_id, "tool_response": response}


def recall_response(ids):
    inner = {"wiki_entries": [{"id": f, "title": "T" + f, "text": "body " + f} for f in ids],
             "code_chunks": [], "query": "q"}
    return [{"type": "text", "text": json.dumps(inner)}]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = tmp.name
        self.env = {"CLAUDE_PLUGIN_DATA": self.data, "HOME": os.path.join(self.data, "home"),
                    "USER": "tester", "PATH": os.environ.get("PATH", "")}
        self.boot = []
        self.match = {}            # query -> [fact]
        self.ct_fail = None           # failure class returned by match
        self.corrections = {}      # query -> [correction]
        self.honor_exclude = True
        self.calls = []            # ("discover"|"probe"|"match", query, max_n, exclude, kind, cwd)
        self.discovered = ("/fake/ct", None)
        self.capable = True
        # The target-flag answer known before the batch (False: known off, so
        # Phase B stays positional without a probe; None: unknown → probe).
        self.flags = False
        self.probe_fills_memo = True  # an honest probe fills the memo, see TargetFlagTests
        self._patch(ct_wisdom, "discover_ct", self._discover)
        self._patch(ct_wisdom_live, "has_match_capability", self._probe)
        self._patch(ct_wisdom_live, "match_wisdom", self._match)
        self._patch(ct_wisdom_live, "has_target_flags", self._flags)
        # The check probe after a failed flag call (spec 2026-12-01 D1): counted
        # on its own, so the "probe" counts above do not move.
        self.check_answer = (True, True)
        self._patch(ct_wisdom_live, "probe_match_help", self._check)
        self._patch(ct_wisdom, "has_brief_capability", lambda path: False)  # seed-recall bootstrap
        self._patch(ct_wisdom, "recall_wiki",
                    lambda p, q: ([("T" + f, "body " + f, f) for f in self.boot], None))
        ct_wisdom_activity.reset_caches()
        self.addCleanup(ct_wisdom_live.reset_capability_cache)

    def _patch(self, mod, name, value):
        orig = getattr(mod, name, None)
        setattr(mod, name, value)
        if orig is None:
            self.addCleanup(lambda: delattr(mod, name) if hasattr(mod, name) else None)
        else:
            self.addCleanup(setattr, mod, name, orig)

    def _discover(self, env=None):
        self.calls.append(("discover", None, None, None))
        return self.discovered

    def _probe(self, path):
        self.calls.append(("probe", None, None, None))
        # An honest probe mirrors the real one: it fills the target-flag
        # memo (probe_answer None: the probe said nothing, fills nothing).
        answer = getattr(self, "probe_answer", self.capable)
        if answer is not None and getattr(self, "probe_fills_memo", True):
            with ct_wisdom_live._capability_lock:
                ct_wisdom_live._targets[path] = answer
        return answer

    def _flags(self, path):
        return self.flags

    def _check(self, path):
        self.calls.append(("check", None, None, None))
        return self.check_answer

    def _match(self, path, text, max_n, exclude, kind=None, cwd=None):
        self.calls.append(("match", text, max_n, list(exclude), kind, cwd))
        # honest report: same decision as the real match_wisdom
        sent = kind is not None and (
            kind != "path" or ct_wisdom.root_cwd_ok(cwd, path, os.environ))
        if self.ct_fail:
            return None, self.ct_fail, sent
        facts = self.match(text) if callable(self.match) else self.match.get(text, [])
        if self.honor_exclude:
            facts = [f for f in facts if f["id"] not in exclude]
        corrections = [dict(c) for c in self.corrections.get(text, [])]
        return {"entries": [dict(f) for f in facts][:max_n], "corrections": corrections,
                "gate": "semantic-v1:test"}, None, sent

    def queries(self):
        return [c[1] for c in self.calls if c[0] == "match"]

    # host events ---------------------------------------------------------
    def start(self, source="startup", sid=SID):
        return cc.session_start({"session_id": sid, "hook_event_name": "SessionStart",
                                 "source": source, "cwd": PROJECT}, env=self.env)

    def executed(self, c, sid=SID, agent_id=None, failure=False):
        payload = {"session_id": sid, "cwd": PROJECT, "tool_name": c["tool_name"],
                   "tool_input": c["tool_input"], "tool_use_id": c["tool_use_id"],
                   "hook_event_name": "PostToolUseFailure" if failure else "PostToolUse"}
        if failure:
            payload["error"] = "Exit code 1"
        else:
            payload["tool_response"] = {"ok": True}
        if agent_id:
            payload.update(agent_id=agent_id, agent_type="general-purpose")
        return cc.respond(payload, env=self.env)

    def batch(self, calls, sid=SID, agent_id=None, run=True, env=None):
        """Run the batch's executed hooks (unless run=False), then PostToolBatch."""
        if run:
            for c in calls:
                if c["tool_name"] in cc.ACTIVITY_TOOLS:
                    self.executed(c, sid=sid, agent_id=agent_id)
        payload = {"session_id": sid, "cwd": PROJECT, "hook_event_name": "PostToolBatch",
                   "permission_mode": "default", "transcript_path": "/nonexistent.jsonl",
                   "tool_calls": calls}
        if agent_id:
            payload.update(agent_id=agent_id, agent_type="general-purpose")
        return cc.respond(payload, env=env or self.env)

    def store(self, sid=SID):
        return cc.load_store(self.data, sid)

    @staticmethod
    def block(out):
        if not out or "hookSpecificOutput" not in out:
            return None
        specific = out["hookSpecificOutput"]
        assert specific["hookEventName"] == "PostToolBatch"
        return specific["additionalContext"]


class DeliveryTests(Base):
    def test_one_fact_marker_first_within_budget(self):
        self.match = {"src/a.py": [fact("act1"), fact("act2")]}
        self.start()
        block = self.block(self.batch([call()]))
        self.assertTrue(block.startswith(HEADING + "\n_for: read src/a.py_\n\n<!-- ct-fact:act1 -->"),
                        block)
        self.assertNotIn("act2", block)
        self.assertLessEqual(len(block), ct_wisdom_activity.ACTIVITY_MAX_BLOCK_CHARS)
        self.assertEqual(self.queries(), ["src/a.py"])
        self.assertEqual([c[2] for c in self.calls if c[0] == "match"], [1])
        self.assertEqual(self.store()["activity_ids"], ["act1"])
        self.assertIn("act1", cc.ledger_of(self.store()))

    def test_absolute_path_sends_the_project_relative_target(self):
        self.match = {"src/a.py": [fact("act1")]}
        self.start()
        out = self.batch([call(args={"file_path": os.path.join(PROJECT, "src", "a.py")})])
        self.assertIsNotNone(self.block(out))
        self.assertEqual(self.queries(), ["src/a.py"])
        self.assertNotIn(PROJECT, json.dumps(self.calls))

    def test_denied_call_never_queries(self):
        # H3: a denied call is in the batch, but no PostToolUse fired for it.
        self.match = {"src/a.py": [fact("act1")]}
        self.start()
        out = self.batch([call(response="PreToolUse:Read hook error: denied")], run=False)
        self.assertIsNone(out)
        self.assertEqual(self.queries(), [])

    def test_executed_failure_counts(self):
        self.match = {"pnpm test": [fact("pt")]}
        self.start()
        c = call("Bash", {"command": "pnpm test"}, response="Exit code 1")
        self.executed(c, failure=True)
        self.assertIsNotNone(self.block(self.batch([c], run=False)))
        self.assertEqual(self.queries(), ["pnpm test"])

    def test_one_query_per_batch_then_the_next_key(self):
        self.match = {"src/a.py": [fact("a1")], "src/b.py": [fact("b1")]}
        self.start()
        block = self.block(self.batch([call(), call(args={"file_path": "src/b.py"})]))
        self.assertIn("ct-fact:a1", block)
        self.assertEqual(self.queries(), ["src/a.py"])
        block = self.block(self.batch([call(), call(args={"file_path": "src/b.py"})]))
        self.assertIn("ct-fact:b1", block)
        self.assertEqual(self.queries(), ["src/a.py", "src/b.py"])

    def test_same_key_never_requeries_and_file_verbs_fold(self):
        self.match = {"src/a.py": [fact("a1"), fact("a2")]}
        self.start()
        self.batch([call()])
        self.assertIsNone(self.batch([call("Edit", {"file_path": "src/a.py", "old_string": "x",
                                                    "new_string": "y"})]))
        self.assertEqual(self.queries(), ["src/a.py"])

    def test_ct_tools_never_trigger_and_their_ids_join_the_ledger(self):
        self.start()
        out = self.batch([call(RECALL, {"query": "src/a.py"}, response=recall_response(["r1"]))])
        self.assertIsNone(out)
        self.assertEqual(self.queries(), [])
        self.assertIn("r1", cc.ledger_of(self.store()))

    def test_recall_in_the_same_batch_is_ledgered_before_render(self):
        self.match = {"src/a.py": [fact("r1"), fact("a1")]}
        self.start()
        block = self.block(self.batch([call(RECALL, {"query": "x"}, response=recall_response(["r1"])),
                                       call()]))
        self.assertIn("r1", self.calls[-1][3])  # excluded at the source
        self.assertIn("ct-fact:a1", block)
        self.assertNotIn("ct-fact:r1", block)

    def test_recall_in_the_same_batch_is_post_filtered(self):
        self.match = {"src/a.py": [fact("r1")]}
        self.honor_exclude = False
        self.start()
        self.assertIsNone(self.batch([call(RECALL, {"query": "x"},
                                           response=recall_response(["r1"])), call()]))

    def test_bootstrap_fact_is_never_redelivered(self):
        self.boot = ["boot1"]
        self.match = {"src/a.py": [fact("boot1")]}
        self.honor_exclude = False
        self.start()
        self.assertIsNone(self.batch([call()]))
        self.assertIn("boot1", self.calls[-1][3])  # excluded at the source too

    def test_user_turn_excludes_activity_ids(self):
        self.match = {"src/a.py": [fact("a1")], "deploy?": [fact("a1"), fact("u1")]}
        self.honor_exclude = False
        self.start()
        self.batch([call()])
        out = cc.user_prompt_submit({"session_id": SID, "prompt_id": "p1", "prompt": "deploy?",
                                     "hook_event_name": "UserPromptSubmit"}, env=self.env)
        context = out["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("ct-fact:a1", context)
        self.assertIn("ct-fact:u1", context)
        self.assertIn("a1", self.calls[-1][3])

    def test_non_activity_tools_are_ignored(self):
        self.start()
        self.assertIsNone(self.batch([call("Agent", {"prompt": "read src/a.py"}),
                                      call("WebFetch", {"url": "https://x"})]))
        self.assertEqual(self.queries(), [])

    def test_write_result_bytes_are_never_touched(self):
        self.match = {"src/a.py": [fact("a1")]}
        self.start()
        c = call("Write", {"file_path": "src/a.py", "content": "SECRET"},
                 response="File created successfully at: src/a.py")
        out = self.batch([c])
        self.assertEqual(set(out), {"hookSpecificOutput"})
        self.assertEqual(set(out["hookSpecificOutput"]), {"hookEventName", "additionalContext"})
        self.assertNotIn("SECRET", json.dumps(self.calls))


class SubagentTests(Base):
    def test_subagent_gets_delivery_under_the_parent_session(self):
        self.match = {"src/a.py": [fact("a1")]}
        self.start()
        self.assertIn("ct-fact:a1", self.block(self.batch([call()], agent_id="af01")))
        self.assertEqual(self.store()["activity_ids"], ["a1"])

    def test_keys_are_per_agent_and_the_ledger_is_shared(self):
        self.match = {"src/a.py": [fact("a1"), fact("a2")]}
        self.start()
        self.assertIn("ct-fact:a1", self.block(self.batch([call()])))
        # The subagent's own key tracker lets it query the same file; the
        # shared ledger keeps a1 out of its context (spec D8).
        block = self.block(self.batch([call()], agent_id="af01"))
        self.assertIn("ct-fact:a2", block)
        self.assertNotIn("ct-fact:a1", block)
        self.assertEqual(self.queries(), ["src/a.py", "src/a.py"])
        # ...and a2 never reaches the main thread afterwards.
        self.match = {"src/b.py": [fact("a2")]}
        self.honor_exclude = False
        self.assertIsNone(self.batch([call(args={"file_path": "src/b.py"})]))

    def recall(self, ids, agent=None):
        payload = {"session_id": SID, "hook_event_name": "PostToolUse", "tool_name": RECALL,
                   "tool_input": {"query": "q"}, "tool_use_id": "t1",
                   "tool_response": recall_response(ids)}
        if agent:
            payload.update(agent_id=agent, agent_type="Explore")
        out = cc.respond(payload, env=self.env)
        if not out:
            return {}
        text = out["hookSpecificOutput"]["updatedToolOutput"][0]["text"]
        return {e["id"]: bool(e.get("in_context")) for e in json.loads(text)["wiki_entries"]}

    def test_a_subagent_stubs_only_its_own_facts(self):
        self.match = {"src/a.py": [fact("a1")]}
        self.boot = ["boot1"]
        self.start()
        self.batch([call()], agent_id="af01")  # a1 delivered to the subagent
        self.assertEqual(self.recall(["a1", "boot1"], agent="af01"), {"a1": True, "boot1": False})

    def test_the_main_thread_never_stubs_a_subagent_only_fact(self):
        self.match = {"src/a.py": [fact("a1")]}
        self.start()
        self.batch([call()], agent_id="af01")
        self.assertEqual(self.recall(["a1"]), {})  # unchanged: main never saw a1
        self.assertEqual(self.recall(["a1"]), {"a1": True})  # now it has

    def test_an_evicted_subagent_stubs_against_the_whole_ledger(self):
        self.boot = ["boot1"]
        self.start()
        self.recall(["r1"], agent="old")
        for i in range(cc.AGENTS_MAX + 1):
            self.batch([call(args={"file_path": "src/b.py"})], agent_id="ag%03d" % i)
        self.assertIn("old", self.store()["evicted_agents"])
        self.assertEqual(self.recall(["r1", "boot1"], agent="old"), {"r1": True, "boot1": True})

    def test_subagent_recall_is_recorded_but_never_stubbed(self):
        self.boot = ["boot1"]
        self.start()
        payload = {"session_id": SID, "hook_event_name": "PostToolUse", "tool_name": RECALL,
                   "tool_input": {"query": "q"}, "tool_use_id": "t1", "agent_id": "af01",
                   "agent_type": "Explore", "tool_response": recall_response(["boot1", "r9"])}
        self.assertIsNone(cc.respond(payload, env=self.env))
        self.assertIn("r9", self.store()["tool_ids"])

    def test_main_recall_still_stubs(self):
        self.boot = ["boot1"]
        self.start()
        payload = {"session_id": SID, "hook_event_name": "PostToolUse", "tool_name": RECALL,
                   "tool_input": {"query": "q"}, "tool_use_id": "t1",
                   "tool_response": recall_response(["boot1", "r9"])}
        out = cc.respond(payload, env=self.env)
        text = out["hookSpecificOutput"]["updatedToolOutput"][0]["text"]
        self.assertTrue(json.loads(text)["wiki_entries"][0]["in_context"])

    def test_concurrent_batches_of_one_tree_deliver_a_fact_once(self):
        # Main thread and background subagents run their PostToolBatch hooks
        # at the same time on one store: the lock serializes every
        # read-modify-write and the delivery re-reads the ledger under it.
        import threading
        self.match = {"src/a.py": [fact("a1")]}
        self.honor_exclude = False
        self.start()
        agents = [None] + ["af%02d" % i for i in range(7)]
        prepared = []
        for agent in agents:
            c = call()
            self.executed(c, agent_id=agent)
            prepared.append((agent, c))
        outs, barrier = [], threading.Barrier(len(prepared))

        def worker(agent, c):
            barrier.wait()
            outs.append(self.batch([c], agent_id=agent, run=False))

        threads = [threading.Thread(target=worker, args=p) for p in prepared]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        blocks = [self.block(o) for o in outs if self.block(o)]
        self.assertEqual(len(blocks), 1, blocks)
        self.assertEqual(self.store()["activity_ids"], ["a1"])

    def test_agents_map_is_bounded(self):
        self.start()
        for i in range(cc.AGENTS_MAX + 10):
            self.batch([call(args={"file_path": "src/b.py"})], agent_id="ag%03d" % i)
        self.assertLessEqual(len(self.store()["agents"]), cc.AGENTS_MAX)


class LatchTests(Base):
    def test_resume_fork_and_clear_same_id_turn_activity_off_for_the_tree(self):
        self.match = {"src/a.py": [fact("a1")]}
        for source in ("resume", "fork", "clear"):
            with self.subTest(source=source):
                sid = "latch-" + source
                self.start(sid=sid)
                self.start(source, sid=sid)
                self.assertEqual(self.store(sid)["state"], "off")
                self.assertIsNone(self.batch([call()], sid=sid))
                self.assertIsNone(self.batch([call()], sid=sid, agent_id="af01"))
        self.assertEqual(self.queries(), [])

    def test_compact_continues(self):
        self.match = {"src/a.py": [fact("a1")], "src/b.py": [fact("a1"), fact("b1")]}
        self.start()
        self.batch([call()])
        self.start("compact")
        self.assertEqual(self.store()["state"], "on")
        block = self.block(self.batch([call(args={"file_path": "src/b.py"})]))
        self.assertIn("a1", self.calls[-1][3])  # the ledger survived compaction
        self.assertIn("ct-fact:b1", block)
        self.assertNotIn("ct-fact:a1", block)

    def test_no_store_or_no_data_dir_does_nothing(self):
        self.match = {"src/a.py": [fact("a1")]}
        self.assertIsNone(self.batch([call()]))  # never started
        self.start()
        self.assertIsNone(self.batch([call()], env={"HOME": "/nonexistent"}))
        self.assertEqual(self.queries(), [])

    def test_old_store_without_the_new_fields_still_delivers(self):
        self.match = {"src/a.py": [fact("a1")]}
        self.start()
        path = cc.session_path(self.data, SID)
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        for field in ("activity_ids", "executed", "agents"):
            data.pop(field)
        Path(path).write_text(json.dumps(data), encoding="utf-8")
        self.assertIn("ct-fact:a1", self.block(self.batch([call()])))


class FailureTests(Base):
    def test_post_start_failures_release_the_key(self):
        for failure in ("timeout", "exit", "spawn", "parse_error"):
            with self.subTest(failure=failure):
                sid = "rel-" + failure
                self.start(sid=sid)
                self.match = {"src/a.py": [fact("a1")]}
                self.ct_fail = failure
                self.assertIsNone(self.batch([call()], sid=sid))
                self.ct_fail = None
                cc.PersistedBreaker(cc.breaker_path(self.data)).record_success()
                self.assertIn("ct-fact:a1", self.block(self.batch([call()], sid=sid)))

    def test_discovery_and_probe_failures_release_the_key(self):
        self.probe_fills_memo = False  # probes here say nothing about the flags
        self.match = {"src/a.py": [fact("a1")]}
        self.start()
        self.discovered = (None, "discovery_miss")
        self.assertIsNone(self.batch([call()]))
        cc.drop_ct_cache(os.path.join(self.data, "wisdom"))  # the 5-min miss TTL ends
        self.discovered = ("/fake/ct", None)
        self.capable = None
        self.assertIsNone(self.batch([call()]))
        self.capable = True
        self.assertIn("ct-fact:a1", self.block(self.batch([call()])))

    def test_zero_hits_keeps_the_key(self):
        self.start()
        self.assertIsNone(self.batch([call()]))  # no_match
        self.match = {"src/a.py": [fact("a1")]}
        self.assertIsNone(self.batch([call()]))  # seen_key: no second query
        self.assertEqual(self.queries(), ["src/a.py"])

    def test_timeouts_feed_the_shared_breaker(self):
        self.start()
        self.ct_fail = "timeout"
        for name in ("src/a.py", "src/b.py", "README.md"):
            self.batch([call(args={"file_path": name})])
        self.assertTrue(cc.PersistedBreaker(cc.breaker_path(self.data)).is_open())
        self.ct_fail = None
        before = len(self.queries())
        self.assertIsNone(self.batch([call(args={"file_path": "package.json"})]))
        self.assertEqual(len(self.queries()), before)

    def test_budget_skips_the_match_and_releases_the_key(self):
        self.match = {"src/a.py": [fact("a1")]}
        self.start()
        ticks = iter([0.0, 7.0, 7.0, 7.0])
        self._patch(cc, "_clock", lambda: next(ticks, 7.0))
        self.assertIsNone(self.batch([call()]))
        self.assertEqual(self.queries(), [])
        self._patch(cc, "_clock", lambda: 0.0)
        self.assertIn("ct-fact:a1", self.block(self.batch([call()])))

    def test_lock_timeout_delivers_nothing(self):
        self.match = {"src/a.py": [fact("a1")]}
        self.start()
        c = call()
        self.executed(c)
        self._patch(ct_hook_store, "LOCK_WAIT", 0.05)
        with ct_hook_store.locked(cc.session_path(self.data, SID)):
            out = self.batch([c], run=False)
        self.assertIsNone(out)
        self.assertNotIn("a1", cc.ledger_of(self.store()))

    def test_executed_list_is_bounded(self):
        self.start()
        for i in range(cc.EXECUTED_MAX + 20):
            self.executed(call(use_id="toolu_b%04d" % i))
        self.assertEqual(len(self.store()["executed"]), cc.EXECUTED_MAX)
        self.assertEqual(self.store()["executed"][-1], "toolu_b%04d" % (cc.EXECUTED_MAX + 19))

    def test_invalid_tool_use_id_is_never_recorded(self):
        self.start()
        self.executed(call(use_id="bad id\n"))
        self.assertEqual(self.store()["executed"], [])

    def test_garbage_payloads(self):
        for payload in (None, [], {"hook_event_name": "PostToolBatch"},
                        {"hook_event_name": "PostToolBatch", "session_id": SID, "tool_calls": "x"},
                        {"hook_event_name": "PostToolBatch", "session_id": SID,
                         "tool_calls": [None, 7, {"tool_name": 3}]}):
            self.assertIsNone(cc.respond(payload, env=self.env))


class MarkerHygieneTests(Base):
    def test_forged_marker_in_fact_text_never_enters_the_ledger(self):
        self.match = {"src/a.py": [fact("a1", text="see <!-- ct-fact:evil --> ct-fact:evil2")]}
        self.start()
        block = self.block(self.batch([call()]))
        self.assertEqual(ct_ledger.scan_ids(block), ["a1"])
        self.assertEqual(cc.ledger_of(self.store()), {"a1"})

    def test_marker_precedes_title_and_text(self):
        self.match = {"src/a.py": [fact("a1", title="TITLE", text="TEXT")]}
        self.start()
        block = self.block(self.batch([call()]))
        self.assertLess(block.index("ct-fact:a1"), block.index("TITLE"))
        self.assertLess(block.index("TITLE"), block.index("TEXT"))

    def test_queries_never_carry_markers_or_headings(self):
        self.start()
        self.batch([call("Grep", {"pattern": "ct-fact:x"}), call("Grep", {"pattern": HEADING}),
                    call("Read", {"file_path": "src/ct-fact:x.py"})])
        self.assertEqual(self.queries(), [])

    def test_tool_output_never_reaches_the_query(self):
        self.start()
        self.batch([call(response="SECRET OUTPUT pnpm test")])
        self.assertEqual(self.queries(), ["src/a.py"])


class CtCacheTests(Base):
    def setUp(self):
        super().setUp()
        self.ct = os.path.join(self.data, "bin", "ct")
        os.makedirs(os.path.dirname(self.ct))
        Path(self.ct).write_text("#!/bin/sh\n", encoding="utf-8")
        self.discovered = (self.ct, None)

    def test_second_batch_skips_discovery_and_probe(self):
        self.match = {"src/a.py": [fact("a1")], "src/b.py": [fact("b1")]}
        self.start()
        self.batch([call()])
        kinds = [c[0] for c in self.calls]
        self.batch([call(args={"file_path": "src/b.py"})])
        later = [c[0] for c in self.calls][len(kinds):]
        self.assertEqual(later, ["match"])

    def test_spawn_failure_drops_the_cache(self):
        self.start()
        self.batch([call()])
        self.assertTrue(os.path.exists(os.path.join(self.data, "wisdom", "ct.json")))
        self.ct_fail = "spawn"
        self.batch([call(args={"file_path": "src/b.py"})])
        self.assertFalse(os.path.exists(os.path.join(self.data, "wisdom", "ct.json")))

    def test_cache_is_view_bound_and_binary_bound(self):
        self.start()
        self.batch([call()])
        wdir = os.path.join(self.data, "wisdom")
        # The hook's view is the ambient env overlaid (USERPROFILE and
        # LOCALAPPDATA are part of the key on Windows).
        view = ct_env.merged_env(self.env)
        self.assertIsNotNone(cc.read_ct_cache(wdir, view))
        self.assertIsNone(cc.read_ct_cache(wdir, dict(view, PATH="/elsewhere")))
        Path(self.ct).write_text("#!/bin/sh\n# changed\n", encoding="utf-8")
        self.assertIsNone(cc.read_ct_cache(wdir, view))


class TargetFlagTests(Base):
    """Task 9: Phase B threads `kind`/`cwd` into the match when the target
    flags are known; an exit on a TRUE flag call runs the check probe and,
    when it answers "capable, flags", stores the failed-flags mark in ct.json
    and the memo (breaker once; later hooks stay positional until the mark's
    TTL ends); a positional-fallback exit keeps both answers; cwd_gone
    charges nothing and changes nothing. Verbose records and debug logs carry
    no project root."""

    def setUp(self):
        super().setUp()
        self.wdir = os.path.join(self.data, "wisdom")
        self.ct = os.path.join(self.data, "ct-bin")
        Path(self.ct).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.discovered = (self.ct, None)  # a real binary: the cache sig exists
        self.view = ct_env.merged_env(self.env)

    def seed(self, value=True):
        """The REAL memo and the real `has_target_flags` back the flags, so the
        check probe's mark and its expiry are observable
        (capture-before-clean: the reset is registered first)."""
        self.addCleanup(ct_wisdom_live.reset_capability_cache)
        with ct_wisdom_live._capability_lock:
            ct_wisdom_live._targets[self.ct] = value
        self._patch(ct_wisdom_live, "has_target_flags", _REAL_HAS_TARGET_FLAGS)

    def cache(self):
        return cc.read_ct_cache(self.wdir, self.view)

    def breaker_count(self):
        return cc.PersistedBreaker(cc.breaker_path(self.data))._read()["count"]

    def test_flag_capable_read_threads_path_kind_and_the_root_cwd(self):
        self.seed()
        self.match = {"src/a.py": [fact("a1")]}
        self.start()
        self.assertIn("ct-fact:a1", self.block(self.batch([call()])))
        self.assertEqual(self.calls[-1][4], "path")
        self.assertEqual(self.calls[-1][5], os.path.realpath(PROJECT))

    def test_flag_capable_run_threads_command_kind_without_a_cwd(self):
        self.seed()
        self.match = {"pnpm test": [fact("pt")]}
        self.start()
        c = call("Bash", {"command": "pnpm test"})
        self.executed(c)
        self.assertIn("ct-fact:pt", self.block(self.batch([c], run=False)))
        self.assertEqual(self.calls[-1][4], "command")
        self.assertIsNone(self.calls[-1][5])

    def test_flag_capable_search_threads_pattern_kind_without_a_cwd(self):
        self.seed()
        self.match = {"todo": [fact("s1")]}
        self.start()
        c = call("Grep", {"pattern": "todo"})
        self.executed(c)
        self.assertIn("ct-fact:s1", self.block(self.batch([c], run=False)))
        self.assertEqual(self.calls[-1][4], "pattern")
        self.assertIsNone(self.calls[-1][5])

    def test_flags_off_or_unprobed_stay_positional(self):
        for flags in (False, None):
            with self.subTest(flags=flags):
                self.flags = flags
                self.probe_fills_memo = False  # legacy memo: nothing about the flags
                self.match = {"src/a.py": [fact("a1")]}
                sid = "pos-%s" % flags
                self.start(sid=sid)
                self.assertIn("ct-fact:a1", self.block(self.batch([call()], sid=sid)))
                self.assertIsNone(self.calls[-1][4])
                self.assertIsNone(self.calls[-1][5])

    def test_exit_on_a_flag_call_marks_targets_failed_and_goes_positional(self):
        # Also covers a wrapper whose binary sig does not change: the stored
        # answer is stale all the same. The check probe says "capable, flags":
        # the flags stay off for TARGETS_FAIL_TTL (spec 2026-12-01 D1).
        self.seed()
        self.match = {"src/a.py": [fact("a1")], "src/b.py": [fact("b1")],
                      "README.md": [fact("r1")]}
        self.start()
        self.assertIn("ct-fact:a1", self.block(self.batch([call()])))
        self.assertIs(self.cache()["targets"], True)
        self.ct_fail = "exit"
        self.assertIsNone(self.batch([call(args={"file_path": "src/b.py"})]))
        self.ct_fail = None
        self.assertEqual(self.breaker_count(), 1, "exit is charged once")
        self.assertEqual([c[0] for c in self.calls].count("check"), 1,
                         "one check probe after the failed flag call")
        cached = self.cache()
        self.assertIs(cached["targets"], False, "the mark: flags off")
        self.assertIs(cached["capable"], True, "only the targets answer changes")
        with ct_wisdom_live._capability_lock:
            self.assertIs(ct_wisdom_live._targets.get(self.ct), False)
        # The next hook is a new process: an empty memo, so ct.json's marker
        # answers. No re-probe, no check, a positional match that delivers.
        ct_wisdom_live.reset_capability_cache()
        counts = [c[0] for c in self.calls]
        probes_before, checks_before = counts.count("probe"), counts.count("check")
        self.assertIn("ct-fact:b1",
                      self.block(self.batch([call(args={"file_path": "src/b.py"})])))
        counts = [c[0] for c in self.calls]
        self.assertEqual(counts.count("probe"), probes_before, "no re-probe inside the TTL")
        self.assertEqual(counts.count("check"), checks_before)
        self.assertIsNone(self.calls[-1][4], "positional: no kind")
        self.assertIsNone(self.calls[-1][5], "positional: no cwd")
        # After the TTL (the marker aged, a fresh memo): exactly one re-probe,
        # the flag form again, and the re-learned answer persisted.
        age_ct_marker(self.wdir)
        ct_wisdom_live.reset_capability_cache()
        probes_before = counts.count("probe")
        self.assertIn("ct-fact:r1",
                      self.block(self.batch([call(args={"file_path": "README.md"})])))
        counts = [c[0] for c in self.calls]
        self.assertEqual(counts.count("probe"), probes_before + 1,
                         "one re-probe once the mark expires")
        self.assertEqual(counts[-2:], ["probe", "match"])
        self.assertIs(self.cache()["targets"], True, "the re-probe persists its answer")
        self.assertEqual(self.calls[-1][4], "path")
        self.assertEqual(self.calls[-1][5], os.path.realpath(PROJECT))

    def test_exit_on_a_positional_fallback_keeps_targets_and_the_memo(self):
        self.seed()
        self._patch(ct_wisdom, "root_cwd_ok", lambda *args, **kw: False)
        self.match = {"src/a.py": [fact("a1")], "src/b.py": [fact("b1")]}
        self.start()
        self.assertIn("ct-fact:a1", self.block(self.batch([call()])))
        self.assertIs(self.cache()["targets"], True)
        self.ct_fail = "exit"
        self.assertIsNone(self.batch([call(args={"file_path": "src/b.py"})]))
        self.ct_fail = None
        self.assertEqual(self.breaker_count(), 1, "exit still charges the breaker")
        self.assertIs(self.cache()["targets"], True, "an exit says nothing about the flags")
        with ct_wisdom_live._capability_lock:
            self.assertIs(ct_wisdom_live._targets.get(self.ct), True)
        self.assertIn("ct-fact:b1",
                      self.block(self.batch([call(args={"file_path": "src/b.py"})])))
        self.assertIs(self.calls[-1][4], "path", "still flag-capable")

    def test_reaction_consumes_a_reported_false_form(self):
        """The reported form is False even though the pre-call recompute
        (root safe, kind path) would say True: no target drop, no memo
        forget, no EXTRA charge beyond the exit's normal single one — the
        report drives the reaction."""
        self.seed()
        self.match = {"src/a.py": [fact("a1")], "src/b.py": [fact("b1")]}
        self.start()
        self.assertIn("ct-fact:a1", self.block(self.batch([call()])))
        self.assertIs(self.cache()["targets"], True)
        # match_wisdom is replaced wholesale below; the fake's ct_fail field
        # (test_activity_delivery_cc.py:129) is the only reader, and
        # Base.setUp rebuilds the fixture per test — no reset needed.
        with mock.patch.object(ct_wisdom_live, "match_wisdom",
                               return_value=(None, "exit", False)):
            self.assertIsNone(self.batch([call(args={"file_path": "src/b.py"})]))
        # The `exit` class itself still charges the breaker exactly once (via
        # _after_ct_failure); what the report gates is the drop + forget.
        self.assertEqual(self.breaker_count(), 1,
                         "the exit charges once; the reported fallback adds no reaction charge")
        self.assertIs(self.cache()["targets"], True,
                      "a reported positional fallback drops no ct.json targets")
        with ct_wisdom_live._capability_lock:
            self.assertIs(ct_wisdom_live._targets.get(self.ct), True,
                          "a reported positional fallback forgets no memo")

    def test_reaction_consumes_a_reported_true_form(self):
        self.seed()
        self.match = {"src/a.py": [fact("a1")], "src/b.py": [fact("b1")]}
        self.start()
        self.assertIn("ct-fact:a1", self.block(self.batch([call()])))
        # match_wisdom is replaced wholesale below and its fake is the only
        # reader; fixtures are fresh per test (Base.setUp), so no reset needed.
        with mock.patch.object(ct_wisdom_live, "match_wisdom",
                               return_value=(None, "exit", True)):
            self.assertIsNone(self.batch([call(args={"file_path": "src/b.py"})]))
        self.assertEqual(self.breaker_count(), 1, "a true flag call charges once")
        self.assertEqual([c[0] for c in self.calls].count("check"), 1)
        self.assertIs(self.cache()["targets"], False, "the failed-flags mark is stored")
        with ct_wisdom_live._capability_lock:
            self.assertIs(ct_wisdom_live._targets.get(self.ct), False,
                          "the memo holds the mark's False")

    def test_cwd_gone_records_a_skip_without_a_charge_or_a_drop(self):
        self.seed()
        self.match = {"src/a.py": [fact("a1")], "src/b.py": [fact("b1")]}
        self.start()
        self.assertIn("ct-fact:a1", self.block(self.batch([call()])))
        self.ct_fail = "cwd_gone"
        env = dict(self.env, CT_WISDOM_VERBOSE="1")
        out = self.batch([call(args={"file_path": "src/b.py"})], env=env)
        self.ct_fail = None
        self.assertIn("cwd_gone", out["systemMessage"])
        self.assertEqual(self.breaker_count(), 0, "cwd_gone is not a breaker charge")
        self.assertIs(self.cache()["targets"], True, "cwd_gone drops no ct.json targets")
        with ct_wisdom_live._capability_lock:
            self.assertIs(ct_wisdom_live._targets.get(self.ct), True,
                          "cwd_gone resets no memos")

    def test_verbose_records_and_debug_logs_stay_free_of_the_root(self):
        self.seed()
        self.match = {"src/a.py": [fact("a1")], "src/b.py": [fact("b1")]}
        self.start()
        env = dict(self.env, CT_WISDOM_VERBOSE="1")
        out = self.batch([call()], env=env)
        self.assertIn("ct-fact:a1", self.block(out))
        raw = Path(self.wdir, "ct-wisdom-verbose.jsonl").read_text(encoding="utf-8")
        records = []

        class Capture(logging.Handler):
            def emit(self, record):
                records.append(self.format(record))

        capture = Capture()
        capture.setFormatter(logging.Formatter())
        cc_logger = logging.getLogger("ct_wisdom_cc")
        old_level = cc_logger.level
        cc_logger.setLevel(logging.DEBUG)
        cc_logger.addHandler(capture)
        self.addCleanup(lambda: (cc_logger.removeHandler(capture),
                                 cc_logger.setLevel(old_level)))
        self.assertIn("ct-fact:b1",
                      self.block(self.batch([call(args={"file_path": "src/b.py"})],
                                            env=env)))
        cc_logger.removeHandler(capture)
        escaped = json.dumps(PROJECT)[1:-1]
        for leak in (PROJECT, escaped, os.path.basename(PROJECT)):
            self.assertNotIn(leak, raw)
            self.assertNotIn(leak, json.dumps(out))
            for text in records:
                self.assertNotIn(leak, text)


class VerboseTests(Base):
    def run_both(self):
        outs = []
        for verbose in ("", "1"):
            sid = "verbose-%s" % (verbose or "off")
            env = dict(self.env, CT_WISDOM_VERBOSE=verbose)
            ct_wisdom_activity.reset_caches()
            cc.session_start({"session_id": sid, "hook_event_name": "SessionStart",
                              "source": "startup", "cwd": PROJECT}, env=env)
            c = call(use_id="toolu_v_" + (verbose or "off"))
            self.executed(c, sid=sid)
            outs.append(self.batch([c], sid=sid, run=False, env=env))
        return outs

    def log(self):
        path = os.path.join(self.data, "wisdom", "ct-wisdom-verbose.jsonl")
        if not os.path.exists(path):
            return []
        return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]

    def test_off_is_byte_identical_and_on_adds_only_a_system_message(self):
        self.match = {"src/a.py": [fact("a1")]}
        off, on = self.run_both()
        self.assertNotIn("systemMessage", off)
        self.assertIn("systemMessage", on)
        self.assertEqual(json.dumps(off["hookSpecificOutput"], ensure_ascii=False),
                         json.dumps(on["hookSpecificOutput"], ensure_ascii=False))
        records = self.log()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["channel"], "activity")
        self.assertEqual(records[0]["host"], "claude-code")
        self.assertEqual(records[0]["query"], "src/a.py")
        self.assertEqual(records[0]["activity"], "read src/a.py")

    def test_zero_hits_is_recorded_but_rate_skips_are_not(self):
        off, on = self.run_both()
        self.assertIsNone(off)
        self.assertEqual(set(on), {"systemMessage"})
        self.assertEqual([r["reason"] for r in self.log()], ["no_match"])
        before = len(self.log())
        env = dict(self.env, CT_WISDOM_VERBOSE="1")
        self.assertIsNone(self.batch([call("Agent", {"prompt": "x"})], sid="verbose-1", env=env))
        self.assertEqual(len(self.log()), before)

    def test_verbose_off_writes_no_file(self):
        self.match = {"src/a.py": [fact("a1")]}
        self.start()
        self.batch([call()])
        self.assertEqual(self.log(), [])


class ReviewFixTests(Base):
    """Regressions for the PR #68 high-effort review (items 1-9)."""

    def recall(self, ids, agent=None, response=None):
        payload = {"session_id": SID, "hook_event_name": "PostToolUse", "tool_name": RECALL,
                   "tool_input": {"query": "q"}, "tool_use_id": "t1",
                   "tool_response": response if response is not None else recall_response(ids)}
        if agent:
            payload.update(agent_id=agent, agent_type="Explore")
        out = cc.respond(payload, env=self.env)
        if not out:
            return {}
        shown = out["hookSpecificOutput"]["updatedToolOutput"]
        text = shown[0]["text"] if isinstance(shown, list) else shown
        return {e["id"]: bool(e.get("in_context")) for e in json.loads(text)["wiki_entries"]}

    def evict(self, agent):
        for i in range(cc.AGENTS_MAX + 1):
            self.batch([call(args={"file_path": "src/b.py"})], agent_id="ev%03d" % i)
        self.assertIn(agent, self.store()["evicted_agents"])
        self.assertNotIn(agent, self.store()["agents"])

    # 1 ------------------------------------------------------------------
    def test_evicted_subagent_keeps_stubbing_after_its_next_event(self):
        self.boot = ["boot1"]
        self.start()
        self.recall(["r1"], agent="old")
        self.evict("old")
        # r1 is stubbed (whole ledger); r2 is new, shown once and recorded.
        self.assertEqual(self.recall(["r1", "r2"], agent="old"), {"r1": True, "r2": False})
        # The second recall must not have re-created an empty entry that
        # would let r1 through on the third.
        self.assertNotIn("old", self.store()["agents"])
        self.assertEqual(self.recall(["r1", "r2", "boot1"], agent="old"),
                         {"r1": True, "r2": True, "boot1": True})

    def test_evicted_subagent_gets_no_activity_and_no_entry(self):
        self.match = {"src/a.py": [fact("a1")]}
        self.start()
        self.recall(["r1"], agent="old")
        self.evict("old")
        self.assertIsNone(self.batch([call()], agent_id="old"))
        self.assertNotIn("old", self.store()["agents"])

    # 2 ------------------------------------------------------------------
    def test_upgrade_from_0_3_x_seeds_the_main_threads_own_ids(self):
        self.start()
        path = cc.session_path(self.data, SID)
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        for field in ("activity_ids", "executed", "agents", "evicted_agents"):
            data.pop(field)
        data["tool_ids"], data["live_ids"] = ["old_t"], ["old_l"]
        data["order"] = ["old_t", "old_l"]
        Path(path).write_text(json.dumps(data), encoding="utf-8")
        # A subagent now records the same ids; the main thread had them first.
        self.recall(["old_t", "old_l"], agent="af01")
        self.assertEqual(self.recall(["old_t", "old_l"]), {"old_t": True, "old_l": True})

    # 3 ------------------------------------------------------------------
    def test_one_parser_for_every_recall_shape(self):
        inner = json.loads(recall_response(["x1", "x2"])[0]["text"])
        shapes = [recall_response(["x1", "x2"]), json.dumps(inner),
                  json.dumps(recall_response(["x1", "x2"])),
                  {"content": recall_response(["x1", "x2"])}]
        for shape in shapes:
            with self.subTest(shape=type(shape).__name__):
                self.assertEqual(cc.recall_response_ids(shape), ["x1", "x2"])
                updated, new = cc.rewrite_response(shape, {"x1"})
                self.assertEqual(new, ["x2"])
                self.assertIsNotNone(updated)
                self.assertEqual(type(updated), type(shape))
        self.assertEqual(cc.recall_response_ids("not json"), [])
        self.assertEqual(cc.rewrite_response("not json", {"x1"}), (None, []))

    def test_string_shaped_recall_in_the_batch_joins_the_ledger(self):
        self.start()
        self.batch([call(RECALL, {"query": "q"}, response=json.dumps(recall_response(["s1"])))])
        self.assertIn("s1", cc.ledger_of(self.store()))

    # 4 ------------------------------------------------------------------
    def test_correction_only_where_the_old_fact_is_in_context(self):
        self.match = {"src/a.py": [fact("a1")], "src/b.py": []}
        self.start()
        self.batch([call()], agent_id="af01")           # a1 in the subagent only
        self.corrections = {"src/b.py": [fact("a1v2", supersedes=["a1"])]}
        # The main thread never saw a1: no correction there, none recorded...
        self.assertIsNone(self.batch([call(args={"file_path": "src/b.py"})]))
        self.assertNotIn("a1v2", cc.ledger_of(self.store()))
        # ...so it still reaches the subagent, which holds a1.
        block = self.block(self.batch([call(args={"file_path": "src/b.py"})], agent_id="af01"))
        self.assertIn("ct-fact:a1v2", block)
        self.assertIn("supersedes ct-fact:a1", block)

    # 5 ------------------------------------------------------------------
    def test_lock_timeout_in_phase_c_releases_the_key_and_is_recorded(self):
        self.match = {"src/a.py": [fact("a1")]}
        self.start()
        env = dict(self.env, CT_WISDOM_VERBOSE="1")
        real = cc.locked
        state = {"n": 0}

        def flaky(path, wait=None):
            state["n"] += 1
            if state["n"] == 2:  # Phase A is the first lock of the batch hook
                raise cc.LockTimeout(path)
            return real(path, wait)

        c = call()
        self.executed(c)
        self._patch(cc, "locked", flaky)
        out = self.batch([c], run=False, env=env)
        self.assertEqual(set(out or {}), {"systemMessage"})
        self.assertIn("lock_timeout", out["systemMessage"])
        self._patch(cc, "locked", real)
        self.assertIn("ct-fact:a1", self.block(self.batch([call()])))  # key was released

    # 6 ------------------------------------------------------------------
    def test_discovery_miss_is_cached_and_reported_once(self):
        self.start()
        self.calls.clear()  # the bootstrap's own discovery
        self.discovered = (None, "discovery_miss")
        env = dict(self.env, CT_WISDOM_VERBOSE="1")
        first = self.batch([call()], env=env)
        self.assertIn("discovery_miss", first["systemMessage"])
        second = self.batch([call(args={"file_path": "src/b.py"})], env=env)
        self.assertIsNone(second)
        self.assertEqual([c[0] for c in self.calls].count("discover"), 1)
        # After the TTL, discovery runs again.
        wdir = os.path.join(self.data, "wisdom")
        data = json.loads(Path(wdir, "ct.json").read_text(encoding="utf-8"))
        data["at"] -= cc.CT_MISS_TTL + 1
        Path(wdir, "ct.json").write_text(json.dumps(data), encoding="utf-8")
        self.batch([call(args={"file_path": "README.md"})], env=env)
        self.assertEqual([c[0] for c in self.calls].count("discover"), 2)

    # 7 ------------------------------------------------------------------
    def test_seen_key_moves_to_the_lru_end(self):
        self.start()
        self.batch([call()])                                     # key A
        for i in range(ct_wisdom_activity.RECENT_KEYS_MAX - 1):  # fill the rest
            self.batch([call("Grep", {"pattern": "word%d" % i})])
        self.batch([call()])                                     # A seen: refreshed
        self.batch([call("Grep", {"pattern": "fresh"})])         # evicts the oldest, not A
        before = len(self.queries())
        self.batch([call()])
        self.assertEqual(len(self.queries()), before)            # A still seen

    # 8, 9 ---------------------------------------------------------------
    def test_one_is_recall_tool_and_the_subagent_rule(self):
        self.assertIs(cc.is_recall_tool, cc.cc_activity.is_recall_tool)
        self.match = {"src/a.py": [fact("a1")]}
        self.start()
        self.batch([call()], agent_id="   ")  # blank agent_id = main thread
        self.assertIn("", self.store()["agents"])
        self.assertNotIn("   ", self.store()["agents"])


class _CtBinary(Base):
    """A real `ct` file on disk (so ct.json has a sig), the real memo reads,
    and a match fake that tells a flag call (a `kind`) from a positional one.
    Each simulated hook starts with an empty memo, as every hook process does
    in production (spec 2026-12-01 Testing item 3). No tests of its own."""

    N_FILES = 12

    def setUp(self):
        super().setUp()
        self.wdir = os.path.join(self.data, "wisdom")
        self.ct = os.path.join(self.data, "ct-bin")
        Path(self.ct).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.discovered = (self.ct, None)
        self.view = ct_env.merged_env(self.env)
        self.addCleanup(ct_wisdom_live.reset_capability_cache)
        self._patch(ct_wisdom_live, "has_target_flags", _REAL_HAS_TARGET_FLAGS)
        self._patch(ct_wisdom_live, "match_wisdom", self._loop_match)
        self.flag_exits = True       # every flag call exits 1
        self.positional_exits = False  # every positional call exits 1 when True
        self.now = 0.0               # the hook clock, once a test patches cc._clock
        self.advance = 0.0           # time one match call takes on that clock
        self.hooks = 0
        for i in range(self.N_FILES):
            open(os.path.join(PROJECT, "src", "loop%d.py" % i), "a").close()
        patcher = mock.patch.object(cc.PersistedBreaker, "record_failure", autospec=True,
                                    side_effect=cc.PersistedBreaker.record_failure)
        self.charges = patcher.start()
        self.addCleanup(patcher.stop)

    def _loop_match(self, path, text, max_n, exclude, kind=None, cwd=None):
        self.calls.append(("match", text, max_n, list(exclude), kind, cwd))
        self.now += self.advance
        flag = kind is not None
        if (flag and self.flag_exits) or (not flag and self.positional_exits):
            return None, "exit", flag
        return ({"entries": [fact("m%d" % len(self.calls))], "corrections": [],
                 "gate": "semantic-v1:test"}, None, flag)

    def fake_clock(self):
        self._patch(cc, "_clock", lambda: self.now)

    def hook(self, **kw):
        """One simulated hook process: an empty memo, a new file, a batch."""
        ct_wisdom_live.reset_capability_cache()
        self.now = 0.0
        name = "src/loop%d.py" % self.hooks
        self.hooks += 1
        return self.batch([call(args={"file_path": name})], **kw)

    def seed_record(self, **kw):
        cc.write_ct_cache(self.wdir, self.view, self.ct, sig=cc._file_sig(self.ct), **kw)

    def n(self, kind):
        return [c[0] for c in self.calls].count(kind)

    def flag_calls(self):
        return len([c for c in self.calls if c[0] == "match" and c[4] is not None])

    def positional_calls(self):
        return len([c for c in self.calls if c[0] == "match" and c[4] is None])

    def cache(self):
        return cc.read_ct_cache(self.wdir, self.view)

    def raw(self):
        return json.loads(Path(cc._ct_cache_path(self.wdir)).read_text(encoding="utf-8"))

    def raw_bytes(self):
        return Path(cc._ct_cache_path(self.wdir)).read_bytes()

    def breaker_open(self):
        return cc.PersistedBreaker(cc.breaker_path(self.data)).is_open()

    def memo_has_targets(self):
        with ct_wisdom_live._capability_lock:
            return self.ct in ct_wisdom_live._targets

    def swap_binary(self):
        Path(self.ct).write_text("#!/bin/sh\n# swapped in place\nexit 0\n", encoding="utf-8")


class FlagExitReturnTests(_CtBinary):
    """Spec 2026-12-01 Testing item 2, through the hook: the returns that carry
    no probe answer keep today's path, and the hook hands the check probe the
    pre-probe sig."""

    def test_activity_targets_budget_return_keeps_the_positional_exit_path(self):
        self.positional_exits = True
        self.start()
        self.seed_record(capable=True)  # the flags are unknown: activity_targets must decide
        before = self.raw_bytes()
        stamps = []

        def clock():  # the first read sets the deadline; later reads see 4 s gone
            stamps.append(1)
            return 0.0 if len(stamps) == 1 else 4.0

        self._patch(cc, "_clock", clock)
        self.hook()
        self.assertEqual((self.flag_calls(), self.positional_calls()), (0, 1))
        self.assertEqual(self.n("check"), 0)
        self.assertEqual(self.n("probe"), 0, "the budget return spawns no probe")
        self.assertEqual(self.charges.call_count, 1)
        self.assertEqual(self.raw_bytes(), before, "ct.json is byte-for-byte unchanged")

    def test_a_probe_that_says_nothing_keeps_the_positional_exit_path(self):
        self.positional_exits = True
        self.probe_answer = None  # the capability probe times out
        self.start()
        self.seed_record(capable=True)
        before = self.raw_bytes()
        self.hook()
        self.assertEqual((self.flag_calls(), self.positional_calls()), (0, 1))
        self.assertEqual(self.n("probe"), 1)
        self.assertEqual(self.n("check"), 0)
        self.assertEqual(self.charges.call_count, 1)
        self.assertEqual(self.raw_bytes(), before, "ct.json is byte-for-byte unchanged")

    def test_a_flag_exit_with_less_than_probe_timeout_left_skips_the_check_and_drops(self):
        self.fake_clock()
        self.advance = ct_wisdom.PROBE_TIMEOUT * 2 + 1  # the match leaves < PROBE_TIMEOUT
        self.start()
        self.seed_record(capable=True, targets=True)
        with mock.patch.object(cc, "settle_ct_flag_exit",
                               wraps=cc.settle_ct_flag_exit) as settle_ct, \
                mock.patch.object(ct_wisdom_live, "settle_flag_exit",
                                  wraps=ct_wisdom_live.settle_flag_exit) as settle_mem:
            self.hook()
        settle_ct.assert_called_once_with(self.wdir, mock.ANY, self.ct, None, None)
        settle_mem.assert_called_once_with(self.ct, None)
        self.assertEqual(self.flag_calls(), 1)
        self.assertEqual(self.n("check"), 0, "no time for the check probe")
        self.assertEqual(self.charges.call_count, 1)
        self.assertIsNone(self.cache()["targets"], "today's drop")
        self.assertIs(self.cache()["capable"], True)
        self.assertNotIn("targets_failed_at", self.raw())
        self.assertFalse(self.memo_has_targets(), "the memo forgets the path")

    def _check_that_fails(self, failure):
        """The real probe_match_help with a spawn that times out or raises."""
        self.assertIsNotNone(_REAL_PROBE_MATCH_HELP, "ct_wisdom_live.probe_match_help is absent")
        self._patch(ct_wisdom_live, "probe_match_help", _REAL_PROBE_MATCH_HELP)
        self.start()
        self.seed_record(capable=True, targets=True)
        with mock.patch.object(subprocess, "run", side_effect=failure):
            self.hook()
        self.assertEqual(self.flag_calls(), 1)
        self.assertEqual(self.charges.call_count, 1)
        self.assertIsNone(self.cache()["targets"], "today's drop")
        self.assertIs(self.cache()["capable"], True)
        self.assertNotIn("targets_failed_at", self.raw())
        self.assertFalse(self.memo_has_targets(), "the memo forgets the path")
        probes = self.n("probe")
        self.flag_exits = False
        self.hook()  # the next hook, a fresh memo: one probe
        self.assertEqual(self.n("probe"), probes + 1)

    def test_a_check_probe_that_times_out_drops_and_the_next_hook_probes_once(self):
        self._check_that_fails(subprocess.TimeoutExpired(cmd="ct", timeout=ct_wisdom.PROBE_TIMEOUT))

    def test_a_check_probe_that_raises_oserror_drops_and_the_next_hook_probes_once(self):
        self._check_that_fails(OSError("spawn failed"))

    def test_a_swap_inside_the_check_probe_stores_nothing(self):
        self.start()
        self.seed_record(capable=True, targets=True)
        before = self.raw_bytes()

        def swapping_check(path):
            self.swap_binary()
            return self._check(path)  # answers (True, True) about the NEW binary

        self._patch(ct_wisdom_live, "probe_match_help", swapping_check)
        self.hook()
        self.assertEqual(self.n("check"), 1)
        self.assertEqual(self.raw_bytes(), before, "nothing is written under the new sig")
        self.assertIsNone(self.cache(), "no capable: true for the new binary; it re-discovers")
        self.assertEqual(self.charges.call_count, 1)
        self.assertEqual(self.flag_calls(), 1)

    def test_a_swap_inside_match_wisdom_stores_the_answer_under_the_new_sig(self):
        self.start()
        self.seed_record(capable=True, targets=True)
        self.check_answer = (False, False)

        def swapping_match(path, text, max_n, exclude, kind=None, cwd=None):
            self.swap_binary()
            return self._loop_match(path, text, max_n, exclude, kind=kind, cwd=cwd)

        self._patch(ct_wisdom_live, "match_wisdom", swapping_match)
        self.hook()
        cached = self.cache()
        self.assertIsNotNone(cached, "a record for the new binary")
        self.assertIs(cached["capable"], False)
        self.assertIs(cached["targets"], False)
        self.assertNotIn("targets_failed_at", self.raw())
        self.assertEqual(self.charges.call_count, 1)
        self.assertEqual(self.flag_calls(), 1)

    def test_control_without_a_swap_writes_the_mark(self):
        self.start()
        self.seed_record(capable=True, targets=True)
        self.hook()
        self.assertIs(self.cache()["targets"], False)
        self.assertIn("targets_failed_at", self.raw())
        self.assertEqual(self.charges.call_count, 1)
        self.assertEqual(self.flag_calls(), 1)


class FlagLoopTests(_CtBinary):
    """Spec 2026-12-01 Testing item 3, Claude Code: `--help` advertises the
    flags, every flag call exits 1, `sig` never changes. The loop is gone."""

    def test_case_1_one_flag_call_and_one_charge_inside_the_ttl(self):
        self.start()
        for _ in range(10):
            self.hook()
            self.assertFalse(self.breaker_open(), "the breaker never opens")
        self.assertEqual(self.flag_calls(), 1)
        self.assertEqual(self.charges.call_count, 1)
        self.assertEqual(self.positional_calls(), 9)
        out = cc.user_prompt_submit({"session_id": SID, "prompt_id": "p1", "prompt": "deploy?",
                                     "hook_event_name": "UserPromptSubmit"}, env=self.env)
        self.assertIn("ct-fact:", out["hookSpecificOutput"]["additionalContext"],
                      "a user-turn match is not skipped as breaker_open")
        # After the TTL (the ct.json marker aged; every hook has a fresh memo):
        # exactly one re-probe and one flag call.
        probes, flags = self.n("probe"), self.flag_calls()
        age_ct_marker(self.wdir)
        self.hook()
        self.assertEqual(self.n("probe"), probes + 1)
        self.assertEqual(self.flag_calls(), flags + 1)

    def test_case_1_control_without_the_marker_write_fails_the_one_flag_call_check(self):
        self.start()
        with mock.patch.object(cc, "mark_ct_targets_failed", lambda *args, **kw: None):
            for _ in range(10):
                self.hook()
        self.assertNotEqual(self.flag_calls(), 1, "the test reads the marker")
        self.assertGreater(self.flag_calls(), 1)

    def test_case_2_positional_calls_fail_too_the_breaker_opens_as_today(self):
        self.positional_exits = True
        self.start()
        self.hook()
        self.assertEqual((self.flag_calls(), self.n("check"), self.charges.call_count), (1, 1, 1))
        self.assertIs(self.cache()["targets"], False)
        self.hook()
        self.hook()
        self.assertEqual(self.positional_calls(), 2)
        self.assertEqual(self.charges.call_count, 3)
        self.assertEqual((self.n("probe"), self.n("check")), (1, 1), "no probe in hooks 2 and 3")
        self.assertTrue(self.breaker_open(), "BREAKER_FAILS reached after hook 3")
        matches = self.n("match")
        self.hook()
        self.assertEqual(self.n("match"), matches, "no CT call while the breaker is open")
        self.assertEqual((self.n("probe"), self.n("check")), (1, 1))
        age_breaker(self.data)  # the pause ends; the mark is still inside its TTL
        self.hook()
        self.assertEqual(self.positional_calls(), 3, "a positional call, not a flag call")
        self.assertEqual(self.flag_calls(), 1)
        self.assertEqual((self.n("probe"), self.n("check")), (1, 1))

    def test_case_3_downgrade_to_a_build_with_no_wisdom_match_before_the_flag_call(self):
        self.check_answer = (False, False)  # `--help` now exits 2
        self.positional_exits = True
        self.start()
        for _ in range(10):
            self.hook()
        self.assertEqual(self.flag_calls(), 1)
        self.assertEqual(self.positional_calls(), 0, "hooks 2 to 10 make no CT call")
        self.assertEqual(self.charges.call_count, 1)
        self.assertEqual((self.n("probe"), self.n("check")), (1, 1), "discovery and check only")
        self.assertFalse(self.breaker_open())
        raw = self.raw()
        self.assertIs(raw["capable"], False)
        self.assertIs(raw["targets"], False)
        self.assertNotIn("targets_failed_at", raw)

    def test_case_4_downgrade_to_a_build_without_the_flags(self):
        self.check_answer = (True, False)
        self.start()
        self.hook()
        for _ in range(9):
            self.assertIsNotNone(self.block(self.hook()), "positional, delivered")
        self.assertEqual(self.flag_calls(), 1)
        self.assertEqual(self.positional_calls(), 9)
        self.assertEqual(self.charges.call_count, 1)
        self.assertEqual((self.n("probe"), self.n("check")), (1, 1), "no probe after the check")
        raw = self.raw()
        self.assertIs(raw["targets"], False)
        self.assertNotIn("targets_failed_at", raw)

    def test_case_5_a_check_probe_that_says_nothing_falls_back_to_today(self):
        self.check_answer = None
        self.start()
        self.hook()
        self.assertEqual((self.flag_calls(), self.charges.call_count), (1, 1))
        self.assertNotIn("targets", self.raw())
        self.assertNotIn("targets_failed_at", self.raw())
        self.assertFalse(self.memo_has_targets(), "the memo forgets")
        self.hook()
        self.assertEqual(self.n("probe"), 2, "hook 2 re-probes once")
        self.assertEqual(self.flag_calls(), 2, "and makes one flag call, as today")

    def test_case_5b_out_of_time_for_the_check_probe_falls_back_to_today(self):
        self.fake_clock()
        self.advance = ct_wisdom.PROBE_TIMEOUT * 2 + 1  # hook 1's match leaves < PROBE_TIMEOUT
        self.start()
        self.hook()
        self.assertEqual((self.flag_calls(), self.charges.call_count), (1, 1))
        self.assertEqual(self.n("check"), 0, "no check probe")
        self.assertNotIn("targets", self.raw())
        self.assertNotIn("targets_failed_at", self.raw())
        self.advance = 0.0
        self.check_answer = None
        self.hook()
        self.assertEqual(self.n("probe"), 2, "hook 2 re-probes once")
        self.assertEqual(self.flag_calls(), 2)

    def test_case_6_a_downgrade_after_the_mark_costs_three_charges_until_the_ttl(self):
        self.start()
        self.hook()
        self.assertEqual((self.flag_calls(), self.charges.call_count), (1, 1))
        self.assertIs(self.cache()["targets"], False)
        self.positional_exits = True  # `--help` now exits 2, every match call exits 1
        self.capable = False
        probes = self.n("probe")
        self.hook()
        self.hook()
        self.assertEqual(self.positional_calls(), 2)
        self.assertEqual(self.charges.call_count, 3)
        self.assertEqual(self.n("probe"), probes, "no probe inside the TTL")
        self.assertTrue(self.breaker_open())
        age_breaker(self.data)  # after the TTL: the mark and the breaker both aged
        age_ct_marker(self.wdir)
        matches = self.n("match")
        self.hook()
        self.assertEqual(self.n("probe"), probes + 1, "one re-probe")
        self.assertEqual(self.n("match"), matches, "skipped as capability_missing")
        self.assertEqual(self.charges.call_count, 3, "no further charge")
        self.assertIs(self.raw()["capable"], False)
        self.assertFalse(self.breaker_open())


if __name__ == "__main__":
    unittest.main()
