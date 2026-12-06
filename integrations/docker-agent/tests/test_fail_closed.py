"""Fail-closed table (spec "Fail-closed table"): every unclear state costs
at most a missed delivery, never a repeat and never an error."""

from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from _support import (Env, FAKE_CT, FakeCT, PROJECT, fact, llm, patched, prompt,
                     tool, updated_response)

import ct_hook_store
import ct_wisdom
import ct_wisdom_da as da
import ct_wisdom_live

# The flag-failure window, read before any test patches the module (absent
# before D1: the same literal as the spec's constant).
TARGETS_FAIL_TTL = getattr(ct_wisdom_live, "TARGETS_FAIL_TTL", 3600)


def age_ct_json_mark(wdir):
    """Age the ct.json `targets_failed_at` past the TTL (items 3/4: the tests
    age the state; they never move a clock bound as a default argument)."""
    path = da._ct_cache_path(wdir)
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    data["targets_failed_at"] = time.time() - TARGETS_FAIL_TTL - 1
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle)


def age_breaker(wdir):
    """Rewrite the breaker file's `open_until` to a time already past."""
    with open(os.path.join(wdir, "breaker.json"), "w", encoding="utf-8") as handle:
        json.dump({"count": ct_wisdom_live.BREAKER_FAILS,
                   "open_until": time.time() - 5}, handle)


class FailClosedTests(unittest.TestCase):
    def setUp(self):
        self.e = Env()
        self.fake = FakeCT(recall=[fact("boot1")], match={"q": [fact("live1")],
                                                          "src/a.py": [fact("act1")]})

    def tearDown(self):
        self.e.cleanup()

    def h(self, payload, **env):
        with patched(self.fake):
            return da.handle(payload, dict(self.e.env, **env))

    def test_tool_events_for_an_unscanned_session_deliver_nothing(self):
        self.h(prompt("s1", "q"))  # pending store, never scanned
        self.assertIsNone(self.h(tool("s1", args={"path": "src/a.py"})))
        self.assertIsNone(self.h(tool("nostore", args={"path": "src/a.py"})))
        self.assertEqual(self.fake.queries(), ["q"])

    def test_corrupt_store_fails_closed_and_latches_off(self):
        self.h(llm("s1"))
        path = da.session_path(self.e.wdir, "s1")
        with open(path, "w") as handle:
            handle.write("{not json")
        self.assertIsNone(self.h(tool("s1", args={"path": "src/a.py"})))
        # Its delivered ids are unknowable, so the next model call latches the
        # session OFF instead of rendering again (#128 spec D2).
        self.assertIsNone(self.h(llm("s1", iteration=2)))
        self.assertEqual(self.e.store("s1")["off_reason"], "invalid_store")

    def test_mismatched_store_is_invalid(self):
        self.h(llm("s1"))
        path = da.session_path(self.e.wdir, "s1")
        with open(path) as handle:
            data = json.load(handle)
        data["session_id"] = "other"
        with open(path, "w") as handle:
            json.dump(data, handle)
        self.assertIs(da.load_store(self.e.wdir, "s1"), da.INVALID)

    def test_off_store_never_delivers(self):
        self.h(llm("s1"))
        store = self.e.store("s1")
        store["state"] = "off"
        da.save_store(self.e.wdir, "s1", store)
        for payload in (llm("s1"), prompt("s1", "q"), tool("s1", args={"path": "src/a.py"})):
            self.assertIsNone(self.h(payload))

    def test_breaker_opens_after_three_failures_and_pauses_every_path(self):
        self.h(llm("s1"))
        self.fake.fail = "timeout"
        for _ in range(3):
            self.h(prompt("s1", "q"))
        self.fake.fail = None
        before = len(self.fake.queries())
        self.h(prompt("s1", "q"))
        self.h(tool("s1", args={"path": "src/a.py"}))
        self.assertEqual(len(self.fake.queries()), before)

    def test_spawn_failure_drops_the_ct_cache(self):
        self.h(llm("s1"))
        self.assertTrue(os.path.exists(os.path.join(self.e.wdir, "ct.json")))
        self.fake.fail = "spawn"
        self.h(prompt("s1", "q"))
        self.assertFalse(os.path.exists(os.path.join(self.e.wdir, "ct.json")))

    def test_ct_missing_or_without_match(self):
        self.fake.discover = False
        self.assertIsNone(self.h(llm("s1")))
        self.assertEqual(self.e.store("s1")["bootstrap_block"], "")
        self.assertIsNone(self.h(prompt("s1", "q")))
        self.fake.discover, self.fake.capable = True, False
        e2 = Env()
        try:
            with patched(self.fake):
                da.handle(llm("s2"), e2.env)
                self.assertIsNone(da.handle(prompt("s2", "q"), e2.env))
        finally:
            e2.cleanup()
        self.assertEqual(self.fake.queries(), [])

    def test_lock_timeout_is_silent(self):
        self.h(llm("s1"))
        orig = ct_hook_store.LOCK_WAIT
        with da.locked(da.session_path(self.e.wdir, "s1")):
            ct_hook_store.LOCK_WAIT = 0.05
            try:
                started = time.monotonic()
                self.assertIsNone(self.h(tool("s1", args={"path": "src/a.py"})))
                self.assertIsNone(self.h(prompt("s1", "q")))
                self.assertLess(time.monotonic() - started, 1.5)
            finally:
                ct_hook_store.LOCK_WAIT = orig

    def test_store_write_failure_inserts_nothing(self):
        orig = da.save_store

        def broken(*_a, **_k):
            raise OSError("disk full")

        da.save_store = broken
        try:
            self.assertIsNone(self.h(llm("s1")))
        finally:
            da.save_store = orig
        self.assertIsNone(self.e.store("s1"))

    def test_recall_dedup_survives_a_transient_store_read_failure(self):
        # Windows CI (seed 30 of the exactly-once test): one open() of the
        # store failed with a sharing violation, load_store read it as "no
        # store", and the raw recall result put boot1 in front of the model
        # a second time.
        self.h(llm("s1"))
        path = da.session_path(self.e.wdir, "s1")
        failed = []

        def flaky_open(file, *a, **k):
            if file == path and not failed:
                failed.append(file)
                raise PermissionError(13, "The process cannot access the file")
            return open(file, *a, **k)

        recall = json.dumps({"wiki_entries": [{"id": "boot1", "title": "b", "text": "t"}]})
        da.open = flaky_open
        try:
            out = updated_response(self.h(tool("s1", name="curated_recall_context",
                                                category="mcp", response=recall)))
        finally:
            del da.open
        self.assertEqual(failed, [path])
        entry = json.loads(out)["wiki_entries"][0]
        self.assertTrue(entry.get("in_context"), out)

    def test_missing_store_is_not_retried(self):
        sleeps = []
        orig = da.time.sleep
        da.time.sleep = sleeps.append
        try:
            self.assertIsNone(da.load_store(self.e.wdir, "never"))
        finally:
            da.time.sleep = orig
        self.assertEqual(sleeps, [])

    def test_never_emits_an_empty_tool_response(self):
        self.h(llm("s1"))
        recall = json.dumps({"wiki_entries": []})
        out = self.h(tool("s1", name="curated_recall_context", category="mcp", response=recall))
        self.assertIsNone(out)
        out = updated_response(self.h(tool("s1", response="")))
        self.assertTrue(out)  # an empty result may carry a block, never becomes ""

    def test_internal_exception_returns_none(self):
        orig = da.tool_response_transform
        da._HANDLERS["tool_response_transform"] = lambda *_a: 1 / 0
        try:
            self.assertIsNone(self.h(tool("s1")))
        finally:
            da._HANDLERS["tool_response_transform"] = orig

    def test_lost_on_splice_overflow_never_repeated(self):
        self.fake.match = {"q": [fact("live1", text="\n" * 900)]}
        self.h(llm("s1"))
        self.h(prompt("s1", "q"))
        out = self.h(tool("s1", args={"path": "x"}, response="\n" * 1100))
        self.assertIsNone(out)
        self.assertIsNone(self.e.store("s1")["pending_live"])
        self.assertNotIn("live1", self.e.store("s1")["delivered_ids"])


class RecallDedupTests(unittest.TestCase):
    def setUp(self):
        self.e = Env()
        self.fake = FakeCT(recall=[fact("boot1")])

    def tearDown(self):
        self.e.cleanup()

    def test_ids_in_context_become_stubs_and_new_ids_join_the_ledger(self):
        with patched(self.fake):
            da.handle(llm("s1"), self.e.env)
            resp = json.dumps({"wiki_entries": [{"id": "boot1", "title": "t", "text": "x"},
                                                {"id": "new1", "title": "n", "text": "y"}],
                               "other": 1})
            out = updated_response(da.handle(tool("s1", name="ct_curated_recall_context",
                                                  category="mcp", response=resp), self.e.env))
        data = json.loads(out)
        self.assertEqual(data["wiki_entries"][0], {"id": "boot1", "in_context": True,
                                                   "note": "already in context: ct-fact:boot1"})
        self.assertEqual(data["wiki_entries"][1]["id"], "new1")
        self.assertEqual(data["other"], 1)
        self.assertIn("new1", self.e.store("s1")["tool_ids"])

    def test_nothing_stubbed_leaves_bytes_unchanged(self):
        with patched(self.fake):
            da.handle(llm("s1"), self.e.env)
            resp = json.dumps({"wiki_entries": [{"id": "new1"}]})
            self.assertIsNone(da.handle(tool("s1", name="curated_recall_context", category="mcp",
                                             response=resp), self.e.env))
            self.assertIsNone(da.handle(tool("s1", name="curated_recall_context", category="mcp",
                                             response="not json"), self.e.env))

    def test_scan_counts_recall_entries_in_cloned_history(self):
        msgs = [{"role": "system", "content": "s", "cache_control": True},
                {"role": "tool", "content": json.dumps({"wiki_entries": [{"id": "boot1"}]})}]
        with patched(self.fake):
            out = da.handle(llm("branch", messages=msgs), self.e.env)
        self.assertIsNone(out)  # boot1 already visible: the bootstrap has nothing new
        self.assertEqual(self.e.store("branch")["seen_ids"], ["boot1"])


class TargetFlagTests(unittest.TestCase):
    """Task 10: Phase B threads `kind`/`cwd` into the match when the target
    flags are known; an exit on a TRUE flag call runs the check probe and marks
    the flags failed in ct.json and the memo (breaker once; the next hooks go
    positional until the TTL); a positional-
    fallback exit keeps both; cwd_gone charges nothing and drops nothing.
    Verbose records and debug logs carry no project root."""

    def setUp(self):
        self.e = Env()
        self.fake = FakeCT(recall=[fact("boot1")],
                           match={"src/a.py": [fact("a1")], "src/b.py": [fact("b1")],
                                  "README.md": [fact("c1")], "f1": [fact("f1x")],
                                  "pnpm test": [fact("pt")], "todo": [fact("s1")]})

    def tearDown(self):
        self.e.cleanup()

    def h(self, payload, **env):
        with patched(self.fake):
            return da.handle(payload, dict(self.e.env, **env))

    def cache(self):
        return da.read_ct_cache(self.e.wdir, self.e.env)

    def breaker_count(self):
        return da.PersistedBreaker(
            os.path.join(self.e.wdir, "breaker.json"))._read()["count"]

    def test_flag_capable_read_threads_path_kind_and_the_root_cwd(self):
        self.fake.flags = True
        out = self.h(llm("s1"))
        self.assertIsNotNone(out)
        resp = self.h(tool("s1", args={"path": "src/a.py"}))
        self.assertIn("ct-fact:a1", updated_response(resp))
        self.assertEqual(self.fake.kinds[-1], ("path", PROJECT))

    def test_flag_capable_run_threads_command_kind_without_a_cwd(self):
        self.fake.flags = True
        self.h(llm("s1"))
        resp = self.h(tool("s1", name="shell", args={"cmd": "pnpm test"}, category="shell"))
        self.assertIn("ct-fact:pt", updated_response(resp))
        self.assertEqual(self.fake.kinds[-1], ("command", None))

    def test_flag_capable_search_threads_pattern_kind_without_a_cwd(self):
        self.fake.flags = True
        self.h(llm("s1"))
        resp = self.h(tool("s1", name="search_files_content", args={"query": "todo"},
                           category="filesystem"))
        self.assertIn("ct-fact:s1", updated_response(resp))
        self.assertEqual(self.fake.kinds[-1], ("pattern", None))

    def test_flags_off_or_unprobed_stay_positional(self):
        for flags in (False, None):
            with self.subTest(flags=flags):
                # A FRESH Env/wdir per subtest: a shared ct.json would let the
                # first subtest's cached `targets: False` answer the second
                # one, which must actually exercise unprobed → probe →
                # positional.
                e = Env()
                fake = FakeCT(recall=[fact("boot1")],
                              match={"src/a.py": [fact("a1")], "src/b.py": [fact("b1")],
                                     "README.md": [fact("c1")],
                                     "pnpm test": [fact("pt")], "todo": [fact("s1")]})
                try:
                    fake.flags = flags
                    sid = "pos-%s" % flags
                    with patched(fake):
                        da.handle(llm(sid), e.env)
                        out = da.handle(tool(sid, args={"path": "src/a.py"}), e.env)
                    self.assertIn("ct-fact:a1", updated_response(out))
                    self.assertEqual(fake.kinds[-1], (None, None))
                    probes = [c for c in fake.calls if c[0] == "probe"]
                    if flags is None:
                        self.assertEqual(len(probes), 2,
                                         "no memo, no usable ct.json answer: the activity probed")
                    else:
                        self.assertEqual(len(probes), 1,
                                         "the in-process memo answers the activity: no probe")
                finally:
                    e.cleanup()

    def _probe_wrapper(self, before_probe, after_probe):
        """Wrap the fake's probe so `before_probe()` runs right before and
        `after_probe()` right after each probe, around the hook's write
        (capture-before-patch discipline)."""
        orig = self.fake.has_match_capability

        def wrapped(path):
            before_probe()
            out = orig(path)
            after_probe()
            return out

        self.fake.has_match_capability = wrapped

    def test_a_probe_that_learns_the_flags_stores_under_the_pre_probe_sig(self):
        self.fake.flags = None
        # Only the ACTIVITY probe (the second one) learns the flags: find_ct's
        # probe in the llm call leaves the memo unknown, so the activity
        # reaches its own probe.
        seen = {"n": 0}

        def learn_from_second_probe():
            seen["n"] += 1
            if seen["n"] >= 2:
                self.fake.probe_sets_flags = True

        self._probe_wrapper(learn_from_second_probe, lambda: None)
        self.h(llm("learn1"))
        self.assertIsNone(self.cache().get("targets"), "no target answer learned yet")
        resp = self.h(tool("learn1", args={"path": "src/a.py"}))
        self.assertIn("ct-fact:a1", updated_response(resp))
        self.assertEqual(self.fake.kinds[-1], ("path", PROJECT),
                         "the learned flags threaded the kind and root")
        self.assertIs(self.cache()["targets"], True,
                      "the learning probe stored `targets` under the pre-probe signature")

    def test_a_binary_replaced_mid_probe_stores_nothing(self):
        # Defensive: the fake never touches the real memo.
        self.addCleanup(ct_wisdom_live.reset_capability_cache)
        self.fake.flags = None
        # m1: the swap must not leak into other tests — use a PRIVATE copy of
        # the fixture binary inside this test's Env dir and point discovery
        # at it before the first hook call, so the append below only ever
        # touches the copy (overlapping runs cannot corrupt the shared
        # fixture). The copy dies with the Env cleanup.
        private_ct = os.path.join(self.e.wdir, "fake-ct-swap")
        os.makedirs(self.e.wdir, exist_ok=True)
        shutil.copyfile(FAKE_CT, private_ct)
        os.chmod(private_ct, 0o755)
        self.fake.PATH = private_ct
        # Only the ACTIVITY probe (the second one) learns the flags and swaps
        # the binary: find_ct's probe in the llm call sees an intact binary,
        # so the tool event genuinely runs memo-miss -> ct.json-miss -> probe
        # -> pre-probe-sig check -> skip-the-write.
        seen = {"n": 0}

        def learn_and_swap_from_second_probe():
            seen["n"] += 1
            if seen["n"] >= 2:
                self.fake.probe_sets_flags = True
                with open(private_ct, "a", encoding="utf-8") as handle:
                    handle.write("+")  # the binary changes under the probe

        self._probe_wrapper(learn_and_swap_from_second_probe, lambda: None)
        self.h(llm("swap1"))
        self.assertIsNone(self.cache().get("targets"), "no target answer learned yet")
        probes_before = len([c for c in self.fake.calls if c[0] == "probe"])
        resp = self.h(tool("swap1", args={"path": "src/a.py"}))
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "probe"]),
                         probes_before + 1, "the activity probed during the tool event")
        # The flags were learned in-process, so the match still threads them.
        self.assertIn("ct-fact:a1", updated_response(resp))
        self.assertEqual(self.fake.kinds[-1], ("path", PROJECT))
        with open(da._ct_cache_path(self.e.wdir), encoding="utf-8") as handle:
            record = json.load(handle)
        # read_ct_cache is None now (the record's sig predates the swap), so
        # inspect the raw record: find_ct's earlier write, and nothing from
        # the activity probe.
        self.assertIs(record.get("capable"), True,
                      "only find_ct's earlier `capable: True` is still there")
        self.assertNotIn("targets", record,
                         "neither `capable` nor `targets` from the activity probe "
                         "reached ct.json: the answer belongs to a binary that is "
                         "already gone")

    def test_a_cached_targets_answer_answers_the_activity_without_a_probe(self):
        # The ct.json `targets` branch in isolation: memo unknown, record fresh.
        da.write_ct_cache(self.e.wdir, self.e.env, FAKE_CT, capable=True, targets=False)
        self.h(llm("cached1"))
        out = self.h(tool("cached1", args={"path": "src/a.py"}))
        self.assertIn("ct-fact:a1", updated_response(out))
        self.assertEqual(self.fake.kinds[-1], (None, None),
                         "the cached False answered the activity: positional")
        self.assertEqual([c for c in self.fake.calls if c[0] == "probe"], [],
                         "the ct.json record answered the activity with no probe")

    def test_a_probe_that_finds_no_match_capability_propagates_the_skip(self):
        self.fake.flags = None
        self.h(llm("miss1"))  # find_ct probes once: `capable: True`, targets unknown
        self.assertIsNone(self.cache().get("targets"))
        self.fake.capable = False  # the binary stopped advertising wisdom match
        self.fake.probe_sets_flags = False
        out = self.h(tool("miss1", args={"path": "src/a.py"}))
        self.assertIsNone(out, "capability_missing is a skip")
        self.assertEqual(self.breaker_count(), 0, "capability_missing charges nothing")
        self.assertIs(self.cache()["targets"], False)
        self.assertIs(self.cache()["capable"], False)
        store = self.e.store("miss1")
        # Fail-closed reality: the skip costs the step's activity slot (the
        # key was claimed in the locked phase before the probe), so it is
        # spent, not released — pinned as the actual behavior (the hash
        # covers the per-run project path).
        self.assertEqual(len(store["recent_keys"]), 1, "the key stays spent")
        self.assertTrue(store["recent_keys"][0].startswith('["file", '))
        # IMPLEMENTED SCOPE, OWNER-CONFIRMED 2026-12-01 (#111): the release
        # covers the find_ct failure path only. This pin (a capability_missing
        # from the activity_targets probe) documents the paths that still keep
        # the key spent; Claude Code releases there.

    def test_exit_on_a_flag_call_marks_targets_failed_and_goes_positional(self):
        # Also covers a wrapper whose binary sig does not change: the stored
        # answer is stale all the same. D1: the check probe settles the exit
        # as "capable, flags" and the ct.json mark keeps the next hooks
        # positional until the TTL.
        self.fake.flags = True
        self.h(llm("s1"))
        self.assertIn("ct-fact:a1", updated_response(self.h(tool("s1", args={"path": "src/a.py"}))))
        self.assertIs(self.cache()["targets"], True)
        self.h(llm("s1", iteration=2))  # a new step: the next activity may run
        self.fake.fail = "exit"
        self.assertIsNone(self.h(tool("s1", args={"path": "src/b.py"})))
        self.fake.fail = None
        self.assertEqual(self.breaker_count(), 1, "exit is charged once")
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "check"]), 1,
                         "one check probe after the flag-call exit")
        cached = self.cache()
        self.assertIs(cached["targets"], False, "the ct.json mark reads targets False")
        self.assertIs(cached["capable"], True, "only the targets answer is marked")
        self.assertEqual(self.fake.settled, [(FakeCT.PATH, (True, True))])
        self.assertIs(self.fake.flags, False)
        self.fake.new_hook()  # a new hook process: an empty memo
        probes = [c for c in self.fake.calls if c[0] == "probe"]
        self.h(llm("s1", iteration=3))  # a new step for the recovery call
        self.assertIn("ct-fact:c1",
                      updated_response(self.h(tool("s1", args={"path": "README.md"}))))
        self.assertEqual(self.fake.kinds[-1], (None, None),
                         "the ct.json mark keeps the next hook positional")
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "probe"]),
                         len(probes), "no new probe inside the TTL")
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "check"]), 1,
                         "no new check probe either")
        # After the TTL (fresh memo): exactly one probe, flag form again.
        age_ct_json_mark(self.e.wdir)
        self.fake.new_hook()
        self.fake.probe_sets_flags = True
        self.h(llm("s1", iteration=4))
        self.assertIn("ct-fact:f1x",
                      updated_response(self.h(tool("s1", args={"path": "f1"}))))
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "probe"]),
                         len(probes) + 1, "exactly one probe after the TTL")
        self.assertEqual(self.fake.kinds[-1][0], "path", "flag form again")

    def test_reaction_consumes_a_reported_false_form(self):
        """The reported form is False even though the pre-call recompute
        (root safe, kind path) would say True: no drop, no forget, no extra
        reaction — the report drives the reaction."""
        self.fake.flags = True
        self.h(llm("s1"))
        self.assertIn("ct-fact:a1", updated_response(self.h(tool("s1", args={"path": "src/a.py"}))))
        self.assertIs(self.cache()["targets"], True)
        self.h(llm("s1", iteration=2))  # a new step: the next activity may run
        # match_wisdom is replaced wholesale below; the fake's fail field
        # (_support.py fake_match) is the only reader, and the fixture is
        # rebuilt per test — no reset needed.
        orig_match = self.fake.match_wisdom
        self.fake.match_wisdom = lambda *a, **k: (None, "exit", False)
        try:
            self.assertIsNone(self.h(tool("s1", args={"path": "src/b.py"})))
        finally:
            self.fake.match_wisdom = orig_match
        # The `exit` class itself still charges the breaker exactly once (via
        # _after_ct_failure); what the report gates is the drop + forget.
        self.assertEqual(self.breaker_count(), 1,
                         "the exit charges once; the reported fallback adds no reaction charge")
        self.assertIs(self.cache()["targets"], True,
                      "a reported positional fallback drops no ct.json targets")
        self.assertEqual(self.fake.settled, [], "no memo settle")
        self.assertEqual([c for c in self.fake.calls if c[0] == "check"], [],
                         "a reported positional fallback spawns no check probe")
        self.assertIs(self.fake.flags, True, "the memo stays")

    def test_reaction_consumes_a_reported_true_form(self):
        self.fake.flags = True
        self.h(llm("s1"))
        self.assertIn("ct-fact:a1", updated_response(self.h(tool("s1", args={"path": "src/a.py"}))))
        self.h(llm("s1", iteration=2))  # a new step: the next activity may run
        # match_wisdom is replaced wholesale below and _support's fake is the
        # only reader; fixtures are fresh per test, so no reset needed.
        orig_match = self.fake.match_wisdom
        self.fake.match_wisdom = lambda *a, **k: (None, "exit", True)
        try:
            self.assertIsNone(self.h(tool("s1", args={"path": "src/b.py"})))
        finally:
            self.fake.match_wisdom = orig_match
        self.assertEqual(self.breaker_count(), 1, "a true flag call charges once")
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "check"]), 1,
                         "one check probe after the true flag call's exit")
        self.assertIs(self.cache()["targets"], False, "the targets answer is marked failed")
        self.assertEqual(self.fake.settled, [(FakeCT.PATH, (True, True))],
                         "the exit is settled as capable-with-flags")

    def test_exit_on_a_positional_fallback_keeps_targets_and_the_memo(self):
        self.fake.flags = True
        self.h(llm("s1"))
        self.assertIn("ct-fact:a1", updated_response(self.h(tool("s1", args={"path": "src/a.py"}))))
        self.assertIs(self.cache()["targets"], True)
        self.h(llm("s1", iteration=2))  # a new step: the next activity may run
        import ct_wisdom
        saved_ok = ct_wisdom.root_cwd_ok

        def no_root(*_a, **_k):
            return False

        with patched(self.fake):
            ct_wisdom.root_cwd_ok = no_root
            try:
                self.fake.fail = "exit"
                self.assertIsNone(self.h(tool("s1", args={"path": "src/b.py"})))
            finally:
                ct_wisdom.root_cwd_ok = saved_ok
        self.fake.fail = None
        self.assertEqual(self.breaker_count(), 1, "exit still charges the breaker")
        self.assertIs(self.cache()["targets"], True, "an exit says nothing about the flags")
        self.assertIs(self.fake.flags, True, "a positional-fallback exit keeps the memo")
        self.h(llm("s1", iteration=3))  # a new step for the recovery call
        self.assertIn("ct-fact:c1",
                      updated_response(self.h(tool("s1", args={"path": "README.md"}))))
        self.assertEqual(self.fake.kinds[-1][0], "path", "still flag-capable")

    def test_cwd_gone_records_a_skip_without_a_charge_or_a_drop(self):
        self.fake.flags = True
        self.h(llm("s1"))
        self.assertIn("ct-fact:a1", updated_response(self.h(tool("s1", args={"path": "src/a.py"}))))
        self.assertIs(self.cache()["targets"], True)
        self.h(llm("s1", iteration=2))  # a new step: the next activity may run
        self.fake.fail = "cwd_gone"
        out = self.h(tool("s1", args={"path": "src/b.py"}), CT_WISDOM_VERBOSE="1")
        self.fake.fail = None
        self.assertIsNone(out)
        self.assertEqual(self.breaker_count(), 0, "cwd_gone is not a breaker charge")
        self.assertIs(self.cache()["targets"], True, "cwd_gone drops no ct.json targets")
        self.assertIs(self.fake.flags, True, "cwd_gone resets no memos")

    def test_verbose_records_and_debug_logs_stay_free_of_the_root(self):
        self.fake.flags = True
        self.h(llm("s1"))
        env = {"CT_WISDOM_VERBOSE": "1"}
        self.assertIn("ct-fact:a1", updated_response(self.h(tool("s1", args={"path": "src/a.py"}),
                                                            **env)))
        raw = Path(self.e.wdir, "ct-wisdom-verbose.jsonl").read_text(encoding="utf-8")
        records = []

        class Capture(logging.Handler):
            def emit(self, record):
                records.append(self.format(record))

        capture = Capture()
        capture.setFormatter(logging.Formatter())
        da_logger = logging.getLogger("ct_wisdom_da")
        old_level = da_logger.level
        da_logger.setLevel(logging.DEBUG)
        da_logger.addHandler(capture)
        try:
            self.h(llm("s1", iteration=2))  # a new step: the next activity may run
            self.assertIn("ct-fact:b1",
                          updated_response(self.h(tool("s1", args={"path": "src/b.py"}), **env)))
        finally:
            da_logger.removeHandler(capture)
            da_logger.setLevel(old_level)
        escaped = json.dumps(PROJECT)[1:-1]
        for leak in (PROJECT, escaped, os.path.basename(PROJECT)):
            self.assertNotIn(leak, raw)
            for text in records:
                self.assertNotIn(leak, text)


class UserTurnNeverProbesTests(unittest.TestCase):
    """User turn and brief NEVER probe for targets: with ct.json
    `capable: True` and no `targets`, the bootstrap and a user-prompt event
    make zero `--help` spawns and spend nothing of PROMPT_BUDGET beyond
    today's positional match; only the activity call probes."""

    def setUp(self):
        self.e = Env()
        self.fake = FakeCT(recall=[fact("boot1")],
                           match={"q": [fact("live1")], "src/a.py": [fact("act1")]})

    def tearDown(self):
        self.e.cleanup()

    def h(self, payload, **env):
        with patched(self.fake):
            return da.handle(payload, dict(self.e.env, **env))

    def probes(self):
        return [c for c in self.fake.calls if c[0] == "probe"]

    def test_bootstrap_and_user_turn_spawn_nothing_only_activity_probes(self):
        da.write_ct_cache(self.e.wdir, self.e.env, FakeCT.PATH, capable=True)
        self.assertIsNotNone(self.h(llm("s1")), "the bootstrap ran")
        self.h(prompt("s1", "q"))
        self.assertEqual(self.probes(), [],
                         "no --help spawn before the first activity call")
        self.assertEqual(self.fake.kinds, [(None, None)],
                         "the user turn matched positionally, never with a kind")
        self.assertIsNotNone(self.e.store("s1")["pending_live"],
                             "the user turn spent its budget on the match, not a probe")
        self.assertIn("ct-fact:act1",
                      updated_response(self.h(tool("s1", args={"path": "src/a.py"}))))
        self.assertEqual(len(self.probes()), 1,
                         "exactly one probe: the activity call's targets probe")


class FakeCtTargetsKnobTests(unittest.TestCase):
    """The host-contract fake `ct` under FAKE_CT_TARGETS=1: the help lists
    the three target flags in clap form, a `--path=` target answers the
    facts under that query, and the log records {"argv", "cwd"}."""

    def run_fake(self, argv, facts, targets="1"):
        host = str(Path(__file__).resolve().parent / "host")
        if host not in sys.path:
            sys.path.insert(0, host)
        import fake_ct
        root = tempfile.mkdtemp(prefix="ct-da-fakect-")
        try:
            facts_path = os.path.join(root, "facts.json")
            log_path = os.path.join(root, "ct.log")
            Path(facts_path).write_text(json.dumps(facts), encoding="utf-8")
            env = {"FAKE_CT_FACTS": facts_path, "FAKE_CT_LOG": log_path,
                   "FAKE_CT_TARGETS": targets}
            saved = {k: os.environ.get(k) for k in env}
            os.environ.update(env)
            try:
                import io
                import contextlib
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = fake_ct.main(argv)
                return code, buf.getvalue(), Path(log_path).read_text(encoding="utf-8")
            finally:
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
        finally:
            import shutil
            shutil.rmtree(root, ignore_errors=True)

    FACTS = {"match": {"src/a.py": [{"id": "act1", "title": "A", "text": "a owns billing."}]}}

    def test_help_lists_the_flags_in_clap_form(self):
        code, out, _ = self.run_fake(["wisdom", "match", "--help"], self.FACTS)
        self.assertEqual(code, 0)
        for flag in ("--path", "--command", "--pattern"):
            self.assertIn(flag, out)
        self.assertIn("--path <PATH>", out)

    def test_the_query_parses_a_flag_target(self):
        code, out, _ = self.run_fake(
            ["wisdom", "match", "--json", "--max", "3", "--path=src/a.py"], self.FACTS)
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual([e["id"] for e in data["entries"]], ["act1"])

    def test_the_log_records_argv_and_cwd_only_under_the_knob(self):
        _, _, log_on = self.run_fake(["wisdom", "match", "--json", "--path=src/a.py"],
                                     self.FACTS, targets="1")
        self.assertEqual(json.loads(log_on.splitlines()[0]),
                         {"argv": ["wisdom", "match", "--json", "--path=src/a.py"],
                          "cwd": os.getcwd()})
        _, _, log_off = self.run_fake(["wisdom", "match", "--json", "--", "src/a.py"],
                                      self.FACTS, targets="")
        self.assertEqual(json.loads(log_off.splitlines()[0]),
                         ["wisdom", "match", "--json", "--", "src/a.py"])


# ---------------------------------------------------------------------------
# spec 2026-12-01 D1 (items 2 and 3): the flag-failure loop is gone
# ---------------------------------------------------------------------------

LOOP_SID = "loop1"
LOOP_PATHS = ["src/a.py", "src/b.py", "README.md", "docs/x.md", "Makefile", "a/b.py",
              "x.py", "f1", "f2", "f3", "f4", "f5"]


class LoopCT(FakeCT):
    """A scripted `ct` whose flag calls (and optionally its positional calls)
    exit 1 while `--help` advertises the flags; `sig` never changes."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.flag_fail = False
        self.pos_fail = False

    def match_wisdom(self, path, text, max_n, exclude, kind=None, cwd=None):
        sent = kind is not None and (
            kind != "path" or ct_wisdom.root_cwd_ok(cwd, path, os.environ))
        if (sent and self.flag_fail) or (not sent and self.pos_fail):
            self.calls.append(("match", text, max_n, list(exclude)))
            self.kinds.append((kind, cwd))
            return None, "exit", sent
        return super().match_wisdom(path, text, max_n, exclude, kind=kind, cwd=cwd)


class LoopBase(unittest.TestCase):
    """Each simulated hook starts with an empty fake memo (`new_hook`), as each
    hook process does in production: every hook after the first takes its
    answer from the ct.json marker."""

    def setUp(self):
        self.e = Env()
        self.addCleanup(self.e.cleanup)
        # Isolate the brain-path env: a relative value inherited from the
        # ambient environment would flip `root_cwd_ok` (and the flag form)
        # to positional. Pop every entry, restore in cleanup.
        saved_brain_env = {v: os.environ.pop(v)
                           for v in ct_wisdom.BRAIN_PATH_VARS if v in os.environ}
        self.addCleanup(lambda: [os.environ.setdefault(v, saved_brain_env[v])
                                 for v in saved_brain_env])
        match = {p: [fact("m%d" % i)] for i, p in enumerate(LOOP_PATHS)}
        match["q"] = [fact("liveq")]
        self.fake = LoopCT(recall=[fact("boot1")], match=match, probe_sets_flags=True)
        self.fake.flag_fail = True
        self.charges = 0
        orig = da.PersistedBreaker.record_failure

        def counting(inst):
            self.charges += 1
            return orig(inst)

        patcher = mock.patch.object(da.PersistedBreaker, "record_failure", counting)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.step = 1
        self.next_path = 0

    def h(self, payload, **env):
        with patched(self.fake):
            return da.handle(payload, dict(self.e.env, **env))

    def boot(self):
        self.fake.new_hook()
        self.assertIsNotNone(self.h(llm(LOOP_SID)), "the bootstrap ran")

    def hook(self, path=None):
        """One activity hook: a new step (its own process), then the tool event."""
        if path is None:
            path = LOOP_PATHS[self.next_path]
            self.next_path += 1
        self.step += 1
        self.fake.new_hook()
        self.h(llm(LOOP_SID, iteration=self.step))
        self.fake.new_hook()
        return self.h(tool(LOOP_SID, args={"path": path}))

    def count(self, kind):
        return len([c for c in self.fake.calls if c[0] == kind])

    def flag_calls(self):
        return len([k for k in self.fake.kinds if k[0] is not None])

    def cache(self):
        return da.read_ct_cache(self.e.wdir, self.e.env)

    def raw(self):
        with open(da._ct_cache_path(self.e.wdir), encoding="utf-8") as handle:
            return json.load(handle)

    def breaker(self):
        return da.PersistedBreaker(os.path.join(self.e.wdir, "breaker.json"))

    def delivered(self, out, index):
        self.assertIsNotNone(out, "hook %d delivered nothing" % (index + 1))
        self.assertIn("ct-fact:m%d" % index, updated_response(out))


class FlagFailureLoopTests(LoopBase):
    """Testing item 3, DA: `--help` advertises the flags, every flag call exits
    1, positional calls succeed, `sig` never changes."""

    def test_ten_hooks_make_one_flag_call_and_one_charge(self):
        self.boot()
        probes_after_boot = self.count("probe")
        first = self.hook()
        self.assertIsNone(first, "the flag call exits: nothing delivered")
        for index in range(1, 10):
            self.delivered(self.hook(), index)
        self.assertEqual(self.flag_calls(), 1, "exactly 1 flag call over 10 hooks")
        self.assertEqual(self.charges, 1, "exactly 1 breaker charge")
        self.assertFalse(self.breaker().is_open(), "the breaker never opens")
        self.assertEqual(self.count("check"), 1)
        self.assertEqual(self.fake.settled, [(FakeCT.PATH, (True, True))])
        self.assertEqual(self.count("probe"), probes_after_boot,
                         "no probe inside the TTL: the marker answers")
        self.assertIs(self.cache()["targets"], False)
        self.assertIn("targets_failed_at", self.raw())
        # A user-turn match after the 10 hooks is not skipped as breaker_open.
        self.fake.new_hook()
        self.h(prompt(LOOP_SID, "q"))
        self.assertEqual(self.fake.queries()[-1], "q")
        self.assertIsNotNone(self.e.store(LOOP_SID)["pending_live"])
        # After the TTL (the mark aged; every hook has a fresh memo): exactly
        # one re-probe and one flag call.
        age_ct_json_mark(self.e.wdir)
        probes, flags = self.count("probe"), self.flag_calls()
        self.hook()
        self.assertEqual(self.count("probe"), probes + 1, "exactly one re-probe")
        self.assertEqual(self.flag_calls(), flags + 1, "exactly one flag call")

    def test_control_without_the_ct_json_marker_the_loop_returns(self):
        # `mark_ct_targets_failed` patched to a no-op must fail the 1-flag-call
        # check: this shows the loop test reads the marker.
        self.boot()
        with mock.patch.object(da, "mark_ct_targets_failed", lambda *a, **k: None):
            for _ in range(3):
                self.hook()
        self.assertGreater(self.flag_calls(), 1, "no marker: every hook flag-calls again")

    def test_positional_calls_fail_too_opens_the_breaker_as_today(self):
        self.fake.pos_fail = True
        self.boot()
        probes_after_boot = self.count("probe")
        self.hook()
        self.assertEqual((self.flag_calls(), self.count("check"), self.charges), (1, 1, 1))
        self.assertIn("targets_failed_at", self.raw())
        for _ in range(2):
            self.hook()
            self.assertEqual(self.fake.kinds[-1], (None, None), "positional")
        self.assertEqual(self.charges, 3, "one charge per hook")
        self.assertTrue(self.breaker().is_open(), "open after hook 3 (BREAKER_FAILS = 3)")
        matches = self.count("match")
        for _ in range(2):
            self.hook()
        self.assertEqual(self.count("match"), matches, "an open breaker: no CT call")
        self.assertEqual(self.count("probe"), probes_after_boot, "and no probe")
        age_breaker(self.e.wdir)  # BREAKER_PAUSE passed; the mark is in its window
        self.hook()
        self.assertEqual(self.count("match"), matches + 1)
        self.assertEqual(self.fake.kinds[-1], (None, None),
                         "a positional call, not a flag call")
        self.assertEqual(self.count("probe"), probes_after_boot)
        self.assertEqual(self.flag_calls(), 1, "one flag call over the whole run")
        self.assertEqual(self.count("check"), 1, "one check probe over the whole run")

    def test_downgrade_before_the_flag_call_stores_not_capable_and_skips(self):
        self.fake.pos_fail = True
        self.fake.check_answer = (False, False)
        self.boot()
        probes_after_boot = self.count("probe")
        self.hook()
        self.assertEqual((self.flag_calls(), self.charges), (1, 1))
        self.assertEqual(self.fake.settled, [(FakeCT.PATH, (False, False))])
        cached = self.cache()
        self.assertIs(cached["capable"], False)
        self.assertIs(cached["targets"], False)
        self.assertNotIn("targets_failed_at", self.raw())
        matches = self.count("match")
        for _ in range(9):
            self.assertIsNone(self.hook())
        self.assertEqual(self.count("match"), matches,
                         "hooks 2 to 10 make no CT call: capability_missing")
        self.assertEqual(self.count("probe"), probes_after_boot, "and no spawn")
        self.assertEqual(self.count("check"), 1)
        self.assertEqual(self.charges, 1, "one charge in all")
        self.assertFalse(self.breaker().is_open())

    def test_downgrade_to_a_build_without_the_flags_goes_positional_without_a_mark(self):
        self.fake.check_answer = (True, False)
        self.boot()
        probes_after_boot = self.count("probe")
        self.hook()
        self.assertEqual((self.flag_calls(), self.charges), (1, 1))
        self.assertEqual(self.fake.settled, [(FakeCT.PATH, (True, False))])
        self.assertIs(self.cache()["targets"], False)
        self.assertNotIn("targets_failed_at", self.raw())
        for index in range(1, 10):
            self.delivered(self.hook(), index)
            self.assertEqual(self.fake.kinds[-1], (None, None))
        self.assertEqual(self.count("probe"), probes_after_boot, "no probe")
        self.assertEqual(self.count("check"), 1)
        self.assertEqual(self.flag_calls(), 1)
        self.assertEqual(self.charges, 1, "one charge in all; no TTL wait")

    def test_a_check_probe_that_says_nothing_falls_back_to_todays_drop(self):
        # Also the item-2 case "the check probe times out or raises OSError".
        self.fake.check_answer = None
        self.boot()
        self.hook()
        self.assertEqual((self.flag_calls(), self.charges, self.count("check")), (1, 1, 1))
        self.assertEqual(self.fake.settled, [(FakeCT.PATH, None)])
        self.assertIsNone(self.cache()["targets"], "today's drop")
        self.assertNotIn("targets_failed_at", self.raw())
        probes = self.count("probe")
        self.hook()
        self.assertEqual(self.count("probe"), probes + 1, "hook 2 re-probes once")
        self.assertEqual(self.flag_calls(), 2, "reads flags and makes one flag call")

    def test_out_of_time_takes_todays_drop_and_still_renders_the_claimed_result(self):
        self.boot()
        self.fake.new_hook()
        self.h(prompt(LOOP_SID, "q"))  # pending_live, claimed in Phase A below
        self.assertIsNotNone(self.e.store(LOOP_SID)["pending_live"])
        budget = getattr(da, "TRANSFORM_CT_BUDGET", 12.0)

        def clock():
            # less than PROBE_TIMEOUT left once the flag call has exited
            return 1000.0 + ((budget - 1.0) if self.flag_calls() else 0.0)

        self.step += 1
        self.fake.new_hook()
        self.h(llm(LOOP_SID, iteration=self.step))
        self.fake.new_hook()
        with mock.patch.object(da, "_clock", clock):
            out = self.h(tool(LOOP_SID, args={"path": LOOP_PATHS[0]}))
        self.assertEqual((self.flag_calls(), self.charges), (1, 1))
        self.assertEqual(self.count("check"), 0, "no check probe: out of time")
        self.assertEqual(self.fake.settled, [(FakeCT.PATH, None)], "today's drop and forget")
        self.assertIsNone(self.cache()["targets"])
        self.assertNotIn("targets_failed_at", self.raw())
        self.assertIsNotNone(out, "Phase C still returns its output")
        self.assertIn("ct-fact:liveq", updated_response(out),
                      "the pending_live result claimed in Phase A is rendered")
        self.assertIsNone(self.e.store(LOOP_SID)["pending_live"])
        probes = self.count("probe")
        self.next_path = 1
        self.hook()
        self.assertEqual(self.count("probe"), probes + 1, "hook 2 re-probes once")
        self.assertEqual(self.flag_calls(), 2, "reads flags and makes one flag call")

    def test_residual_a_downgrade_after_the_mark_costs_three_charges(self):
        self.boot()
        self.hook()
        self.assertEqual((self.flag_calls(), self.charges), (1, 1))
        self.assertIn("targets_failed_at", self.raw())
        self.fake.pos_fail = True  # --help now exits 2; every match call exits 1
        self.fake.capable = False
        probes = self.count("probe")
        for _ in range(2):
            self.hook()
            self.assertEqual(self.fake.kinds[-1], (None, None), "one positional call")
        self.assertEqual(self.charges, 3, "one charge each")
        self.assertEqual(self.count("probe"), probes, "no probe")
        self.assertTrue(self.breaker().is_open(), "the breaker opens after hook 3")
        age_ct_json_mark(self.e.wdir)
        age_breaker(self.e.wdir)
        matches = self.count("match")
        self.assertIsNone(self.hook())
        self.assertEqual(self.count("probe"), probes + 1, "one re-probe")
        self.assertIs(self.cache()["capable"], False, "the not-capable answer is stored")
        self.assertEqual(self.count("match"), matches, "capability_missing: no CT call")
        self.assertEqual(self.charges, 3, "no further charge")


class NoProbeAnswerTests(LoopBase):
    """Testing item 2, "the returns with no probe answer" (the DA hook cases
    not already covered above: the out-of-time and check-timeout returns are
    `test_out_of_time_...` and `test_a_check_probe_that_says_nothing_...`)."""

    def test_a_positional_exit_after_a_probe_that_said_nothing_keeps_todays_path(self):
        self.fake.probe_sets_flags = None
        self.fake.flag_fail = False
        self.fake.pos_fail = True
        self.boot()
        probes = self.count("probe")  # the activity's probe ran once
        self.fake.capable = None  # the activity's probe says nothing
        with open(da._ct_cache_path(self.e.wdir), "rb") as handle:
            before = handle.read()
        self.hook()
        self.assertEqual(self.count("probe"), probes + 1,
                         "the probe ran once (and said nothing)")
        self.assertEqual(self.fake.kinds[-1], (None, None), "(False, None): positional")
        self.assertEqual(self.charges, 1, "one charge")
        self.assertEqual(self.count("check"), 0, "no check call")
        self.assertEqual(self.fake.settled, [])
        with open(da._ct_cache_path(self.e.wdir), "rb") as handle:
            self.assertEqual(handle.read(), before, "ct.json byte-for-byte unchanged")


class PreProbeSigTests(LoopBase):
    """Testing item 2, "the hook passes the pre-probe `sig`" (Docker Agent)."""

    def private_ct(self):
        # A PRIVATE copy of the fixture binary: the swap never touches the
        # shared fixture. It dies with the Env cleanup.
        path = os.path.join(self.e.wdir, "fake-ct-swap")
        os.makedirs(self.e.wdir, exist_ok=True)
        shutil.copyfile(FAKE_CT, path)
        os.chmod(path, 0o755)
        self.fake.PATH = path
        return path

    @staticmethod
    def swap(path):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("+")  # a new size: a new `sig`

    def raw_bytes(self):
        with open(da._ct_cache_path(self.e.wdir), "rb") as handle:
            return handle.read()

    def test_a_binary_swapped_inside_the_check_probe_stores_nothing(self):
        path = self.private_ct()
        self.boot()
        before = self.raw_bytes()

        def swapping_check(_path):
            self.fake.calls.append(("check", None, None, None))
            self.swap(path)
            return (True, True)

        self.fake.probe_match_help = swapping_check
        self.hook()
        self.assertEqual(self.charges, 1, "one charge")
        self.assertEqual(self.raw_bytes(), before,
                         "nothing written: no `capable: true` for the new binary")
        self.assertIsNone(self.cache(), "the old record no longer matches the binary")
        discovers = self.count("discover")
        self.hook()
        self.assertGreater(self.count("discover"), discovers,
                           "the next hook re-discovers the binary")

    def test_a_binary_swapped_before_the_check_probe_stores_its_answer_under_the_new_sig(self):
        path = self.private_ct()
        self.fake.check_answer = (False, False)
        self.boot()
        orig = self.fake.match_wisdom

        def swap_then_match(*args, **kwargs):
            self.swap(path)
            return orig(*args, **kwargs)

        self.fake.match_wisdom = swap_then_match
        self.hook()
        self.assertEqual(self.charges, 1, "one charge")
        self.assertEqual(self.cache(), {"path": path, "capable": False,
                                        "brief": None, "targets": False})
        self.assertNotIn("targets_failed_at", self.raw())

    def test_control_with_no_swap_the_mark_is_written(self):
        self.private_ct()
        self.boot()
        self.hook()
        self.assertEqual(self.charges, 1, "one charge")
        self.assertIn("targets_failed_at", self.raw())
        self.assertIs(self.cache()["capable"], True)
        self.assertIs(self.cache()["targets"], False)


if __name__ == "__main__":
    unittest.main()
