#!/usr/bin/env python3
"""Unit tests for hooks/ct_wisdom_cc.py, the Claude Code wisdom adapter.

Spec: docs/superpowers/specs/2026-10-16-claude-code-wisdom-parity-leg-design.md.
In-process. The `ct` subprocess layer of the vendored core (discovery,
capability probe, `ct wisdom match`, `ct recall`) is patched, and every store
lives in a temp CLAUDE_PLUGIN_DATA. Nothing on the host is read or written.

Run: python3 -m unittest tests.test_wisdom_cc -v
"""

from __future__ import annotations

import ast
import inspect
import json
import os
import shutil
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
import ct_ledger  # noqa: E402  (importable because the adapter put scripts/ on sys.path)
import ct_wisdom  # noqa: E402
import ct_wisdom_live  # noqa: E402

REAL_PROBE = ct_wisdom.has_brief_capability
# The real memo probe and the flag-failure window, read before any test patches
# them (spec 2026-12-01 D1: the window is TARGETS_FAIL_TTL, absent before D1).
_REAL_HAS_MATCH_CAPABILITY = ct_wisdom_live.has_match_capability
TARGETS_FAIL_TTL = getattr(ct_wisdom_live, "TARGETS_FAIL_TTL", 3600)
REAL_RUN_BRIEF = ct_wisdom.run_brief

SID = "0b34da00-163b-41f8-bb00-04f831b7d8ff"
TOOL = "mcp__curated-thoughts__curated_recall_context"


def item(fid, supersedes=None, text=None, title=None):
    return {"id": fid, "title": title if title is not None else "T" + fid,
            "text": text if text is not None else "body " + fid,
            "supersedes": supersedes or [], "provenance": None}


def prompt_payload(prompt="what about deploys?", **extra):
    payload = {"session_id": SID, "prompt_id": "p-1", "hook_event_name": "UserPromptSubmit",
               "prompt": prompt, "cwd": "/tmp/project",
               "transcript_path": "/nonexistent/should-never-be-read.jsonl",
               "permission_mode": "default"}
    payload.update(extra)
    return payload


def tool_payload(entries, tool_name=TOOL, **extra):
    inner = {"wiki_entries": entries, "code_chunks": [], "query": "q"}
    payload = {"session_id": SID, "hook_event_name": "PostToolUse", "tool_name": tool_name,
               "tool_input": {"query": "q"},
               "tool_response": [{"type": "text", "text": json.dumps(inner)}],
               "tool_use_id": "call_1", "mcp_server": {"name": "curated-thoughts", "source": "user"}}
    payload.update(extra)
    return payload


def entry(fid):
    return {"id": fid, "title": "T" + fid, "text": "body " + fid}


class AdapterTestCase(unittest.TestCase):
    """Temp plugin-data dir + patched ct layer; restores everything after."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = tmp.name
        self.env = {"CLAUDE_PLUGIN_DATA": self.data}
        self.match_calls = []
        self.match_result = ({"entries": [], "corrections": []}, None)
        self.recall_entries = []
        self.capable = True
        self.discovered = ("/fake/ct", None)
        self.brief_capable = False  # recall path by default; tests opt in to the brief
        self.brief_result = (None, None)
        self.brief_calls = []
        self.probe_calls = []
        self._patch(ct_wisdom, "discover_ct", lambda env=None: self.discovered)
        self._patch(ct_wisdom, "has_brief_capability", self._fake_probe)
        self._patch(ct_wisdom, "run_brief", self._fake_brief)
        self._patch(ct_wisdom_live, "has_match_capability", lambda path: self.capable)
        self._patch(ct_wisdom_live, "match_wisdom", self._fake_match)
        self._patch(ct_wisdom, "recall_wiki", lambda path, query: (list(self.recall_entries), None))

    def _patch(self, mod, name, value):
        orig = getattr(mod, name)
        setattr(mod, name, value)
        self.addCleanup(setattr, mod, name, orig)

    def _fake_probe(self, path):
        self.probe_calls.append(path)
        return self.brief_capable

    def _fake_brief(self, path, cwd):
        self.brief_calls.append((path, cwd))
        result = self.brief_result
        return result(path, cwd) if callable(result) else result

    def set_brief(self, ids, scope="repo", index="Covered: x", **kw):
        self.brief_capable = True
        self.brief_result = (ct_wisdom.Brief(
            scope, [("T" + f, "body " + f, f, "user_confirmed", "rule") for f in ids], index), None)

    def _fake_match(self, path, text, max_n, exclude, kind=None, cwd=None):
        self.match_calls.append({"text": text, "max_n": max_n, "exclude": list(exclude)})
        # honest report: same decision as the real match_wisdom
        sent = kind is not None and (
            kind != "path" or ct_wisdom.root_cwd_ok(cwd, path, os.environ))
        result, failure = self.match_result
        if callable(result):
            inner = result(path, text, max_n, exclude)
            return inner[0], inner[1], sent
        return result, failure, sent

    # helpers -------------------------------------------------------------
    def start(self, source="startup", sid=SID, boot=None):
        if boot is not None:
            self.recall_entries = [("T" + f, "body " + f, f) for f in boot]
        return cc.session_start({"session_id": sid, "hook_event_name": "SessionStart",
                                 "source": source, "cwd": "/tmp/project"}, env=self.env)

    def store(self, sid=SID):
        return cc.load_store(self.data, sid)

    def deliver(self, **extra):
        return cc.user_prompt_submit(prompt_payload(**extra), env=self.env)

    def context_of(self, directive):
        self.assertIsNotNone(directive)
        specific = directive["hookSpecificOutput"]
        self.assertEqual(specific["hookEventName"], "UserPromptSubmit")
        return specific["additionalContext"]


# ---------------------------------------------------------------------------
# AC 1 — import path
# ---------------------------------------------------------------------------


class ImportPathTests(unittest.TestCase):
    def test_core_modules_come_from_this_plugin_not_hermes(self):
        scripts = (INTEGRATION / "scripts").resolve()
        for mod in (ct_ledger, ct_wisdom, ct_wisdom_live):
            self.assertEqual(Path(mod.__file__).resolve().parent, scripts, mod.__name__)

    def test_adapter_uses_the_core_constants(self):
        self.assertEqual(cc.ct_wisdom_live.LIVE_MAX_PER_TURN, 2)
        # No per-session cap (removed 2026-10-16).
        self.assertFalse(hasattr(cc.ct_wisdom_live, "LIVE_MAX_PER_SESSION"))
        self.assertEqual(cc.ct_wisdom_live.EXCLUDE_MAX, 256)
        self.assertEqual(cc.ct_wisdom_live.BREAKER_FAILS, 3)
        self.assertEqual(cc.ct_wisdom_live.BREAKER_PAUSE, 300)


# ---------------------------------------------------------------------------
# store (D3)
# ---------------------------------------------------------------------------


class StoreTests(AdapterTestCase):
    def test_uuid_is_its_own_key_and_odd_ids_are_hashed(self):
        self.assertEqual(cc.session_key(SID), SID)
        odd = cc.session_key("../../etc/passwd")
        self.assertRegex(odd, r"^[0-9a-f]{64}$")

    def test_round_trip(self):
        st = cc.new_store(SID, "on", "block", ["a", "b"])
        cc.save_store(self.data, SID, st)
        back = self.store()
        self.assertEqual(back["bootstrap_ids"], ["a", "b"])
        self.assertEqual(back["state"], "on")
        self.assertEqual(cc.ledger_of(back), {"a", "b"})

    def test_missing_corrupt_or_mismatched_store_is_not_a_store(self):
        self.assertIsNone(self.store())
        path = cc.session_path(self.data, SID)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        Path(path).write_text("{not json", encoding="utf-8")
        self.assertIs(self.store(), cc.INVALID)
        Path(path).write_text(json.dumps(dict(cc.new_store("other", "on", "", []))),
                              encoding="utf-8")
        self.assertIs(self.store(), cc.INVALID)
        st = cc.new_store(SID, "on", "", [])
        st["v"] = 99
        Path(path).write_text(json.dumps(st), encoding="utf-8")
        self.assertIs(self.store(), cc.INVALID)

    def test_exclude_is_newest_first_unique_and_capped(self):
        st = cc.new_store(SID, "on", "", ["boot"])
        cc.note_ids(st, "live_ids", ["x", "y"])
        cc.note_ids(st, "tool_ids", ["boot", "z"])
        self.assertEqual(cc.exclude_of(st), ["z", "boot", "y", "x"])
        big = cc.new_store(SID, "on", "", [])
        cc.note_ids(big, "tool_ids", ["f%04d" % i for i in range(400)])
        excl = cc.exclude_of(big)
        self.assertEqual(len(excl), 256)
        self.assertEqual(excl[0], "f0399")

    def test_no_data_dir_means_no_store(self):
        self.assertIsNone(cc.data_dir({}))
        self.assertIsNone(cc.data_dir({"CLAUDE_PLUGIN_DATA": ""}))
        self.assertEqual(cc.data_dir({"CLAUDE_PLUGIN_DATA": self.data}), self.data)

    def test_prune_drops_only_old_session_files(self):
        cc.save_store(self.data, "old", cc.new_store("old", "on", "", []))
        cc.save_store(self.data, "new", cc.new_store("new", "on", "", []))
        old_path = cc.session_path(self.data, "old")
        past = time.time() - 31 * 86400
        os.utime(old_path, (past, past))
        cc.prune(self.data)
        self.assertFalse(os.path.exists(old_path))
        self.assertTrue(os.path.exists(cc.session_path(self.data, "new")))

    def test_lock_wait_is_bounded(self):
        path = cc.session_path(self.data, SID)
        with cc.locked(path):
            started = time.monotonic()
            with self.assertRaises(cc.LockTimeout):
                with cc.locked(path, wait=0.2):
                    pass
            self.assertLess(time.monotonic() - started, 2.0)


# ---------------------------------------------------------------------------
# provenance (D5) + main thread (D6)
# ---------------------------------------------------------------------------


class ProvenanceTests(unittest.TestCase):
    def test_a_typed_prompt_is_a_user_turn(self):
        self.assertTrue(cc.is_genuine_user_turn(prompt_payload()))

    def test_main_thread_of_an_agent_session_is_a_user_turn(self):
        self.assertTrue(cc.is_genuine_user_turn(prompt_payload(agent_type="reviewer")))

    def test_inline_markup_mid_prompt_is_fine(self):
        self.assertTrue(cc.is_genuine_user_turn(prompt_payload(prompt="why is <b> bold?")))

    def test_unclear_provenance_is_rejected(self):
        bad = [
            prompt_payload(agent_id="afa1d7c4a183dfbd9"),
            prompt_payload(prompt_id=""),
            {k: v for k, v in prompt_payload().items() if k != "prompt_id"},
            prompt_payload(session_id=""),
            prompt_payload(prompt=""),
            prompt_payload(prompt="   \n"),
            prompt_payload(prompt=None),
            prompt_payload(hook_event_name="UserPromptExpansion"),
            prompt_payload(prompt='<agent-message from="afa1">\n[Subagent hand-back] ...'),
            prompt_payload(prompt="<task-notification>\n<task-id>x</task-id>"),
            prompt_payload(prompt="  \n<teammate-message teammate_id=\"t\">hi"),
            prompt_payload(prompt="<system-reminder/>"),
            "not a dict",
        ]
        for payload in bad:
            with self.subTest(payload=payload):
                self.assertFalse(cc.is_genuine_user_turn(payload))


class MainThreadTests(AdapterTestCase):
    def test_subagent_prompt_never_delivers_or_writes(self):
        self.start()
        self.match_result = ({"entries": [item("a")], "corrections": []}, None)
        before = self.store()
        self.assertIsNone(self.deliver(agent_id="sub1"))
        self.assertEqual(self.match_calls, [])
        self.assertEqual(self.store(), before)

    def test_subagent_tool_result_passes_through_but_is_recorded(self):
        # 0.4.0 (spec 2026-10-17 D8): subagents share the session ledger, so
        # their recall ids are recorded; the result is never stubbed, since
        # the subagent cannot see the main thread's facts.
        self.start(boot=["a"])
        out = cc.post_tool_use(tool_payload([entry("a"), entry("b")], agent_id="sub1",
                                            agent_type="general-purpose"), env=self.env)
        self.assertIsNone(out)  # "a" is the main thread's, not in the subagent's view
        self.assertIn("b", cc.ledger_of(self.store()))
        self.assertEqual(self.store()["agents"]["sub1"]["ids"], ["a", "b"])


# ---------------------------------------------------------------------------
# breaker (persisted, D8)
# ---------------------------------------------------------------------------


class BreakerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "breaker.json")
        self.now = [1000.0]
        self.clock = lambda: self.now[0]

    def breaker(self):
        return cc.PersistedBreaker(self.path, clock=self.clock)

    def test_opens_after_three_failures_across_processes(self):
        for _ in range(2):
            self.breaker().record_failure()
        self.assertFalse(self.breaker().is_open())
        self.breaker().record_failure()
        self.assertTrue(self.breaker().is_open())

    def test_closes_after_the_pause(self):
        for _ in range(3):
            self.breaker().record_failure()
        self.now[0] += 299
        self.assertTrue(self.breaker().is_open())
        self.now[0] += 2
        self.assertFalse(self.breaker().is_open())
        self.breaker().record_failure()
        self.assertFalse(self.breaker().is_open(), "count restarted after the pause")

    def test_success_resets_the_count(self):
        self.breaker().record_failure()
        self.breaker().record_failure()
        self.breaker().record_success()
        self.breaker().record_failure()
        self.assertFalse(self.breaker().is_open())

    def test_corrupt_file_reads_as_closed(self):
        Path(self.path).write_text("garbage", encoding="utf-8")
        self.assertFalse(self.breaker().is_open())


# ---------------------------------------------------------------------------
# SessionStart rules (D7)
# ---------------------------------------------------------------------------


class SessionStartRuleTests(AdapterTestCase):
    def test_startup_renders_bootstrap_and_seeds_the_store(self):
        block = self.start(boot=["a", "b"])
        self.assertIn(ct_ledger.marker("a"), block)
        st = self.store()
        self.assertEqual(st["state"], "on")
        self.assertEqual(st["bootstrap_ids"], ["a", "b"])
        self.assertEqual(st["bootstrap_block"], block)

    def test_startup_with_no_hits_still_seeds_an_empty_ledger(self):
        self.assertEqual(self.start(boot=[]), "")
        st = self.store()
        self.assertEqual(st["state"], "on")
        self.assertEqual(cc.ledger_of(st), set())

    def test_startup_reseeds_an_existing_store(self):
        self.start(boot=["a"])
        cc.save_store(self.data, SID, dict(self.store(), state="off", off_reason="resume"))
        self.start(boot=["c"])
        st = self.store()
        self.assertEqual((st["state"], st["bootstrap_ids"], st["live_ids"]), ("on", ["c"], []))

    def test_clear_with_a_new_id_is_a_fresh_session(self):
        # Observed on Claude Code 2.1.301: /clear mints a new session_id (F12).
        self.start(boot=["a"])
        block = self.start("clear", sid="new-session-id", boot=["b"])
        self.assertIn(ct_ledger.marker("b"), block)
        self.assertEqual(self.store("new-session-id")["state"], "on")

    def test_clear_with_a_retained_id_latches_off(self):
        self.start(boot=["a"])
        block = self.start("clear", boot=["b"])
        self.assertIn(ct_ledger.marker("b"), block, "bootstrap still renders")
        st = self.store()
        self.assertEqual((st["state"], st["off_reason"]), ("off", "clear_same_id"))

    def test_resume_latches_off_and_does_not_re_emit_the_replayed_block(self):
        self.start(boot=["a"])
        self.assertEqual(self.start("resume", boot=["zzz"]), "")
        st = self.store()
        self.assertEqual((st["state"], st["off_reason"]), ("off", "resume"))
        self.assertEqual(st["bootstrap_ids"], ["a"])

    def test_resume_of_an_unknown_session_renders_and_records_off(self):
        block = self.start("resume", boot=["a"])
        self.assertIn(ct_ledger.marker("a"), block)
        st = self.store()
        self.assertEqual((st["state"], st["bootstrap_ids"]), ("off", ["a"]))

    def test_compact_continues_and_replays_the_stored_block(self):
        first = self.start(boot=["a"])
        cc.save_store(self.data, SID, cc.note_ids(self.store(), "live_ids", ["x"]))
        before = self.store()
        self.recall_entries = [("Tq", "other", "q")]
        replay = self.start("compact")
        self.assertEqual(replay, first, "byte-identical replay, no new recall")
        after = self.store()
        self.assertEqual(after["state"], "on")
        self.assertEqual(cc.ledger_of(after), cc.ledger_of(before))

    def test_compact_of_an_off_session_stays_off(self):
        self.start(boot=["a"])
        self.start("resume")
        self.assertIn(ct_ledger.marker("a"), self.start("compact"))
        self.assertEqual(self.store()["state"], "off")

    def test_compact_without_a_store_writes_nothing(self):
        self.start("compact", boot=["a"])
        self.assertIsNone(self.store())

    def test_fork_and_unknown_sources_latch_off(self):
        for source, reason in (("fork", "fork"), ("weird", "unknown_source"), (None, "unknown_source")):
            with self.subTest(source=source):
                sid = "s-%s" % source
                self.start(source, sid=sid, boot=["a"])
                st = self.store(sid)
                self.assertEqual((st["state"], st["off_reason"]), ("off", reason))

    def test_off_has_no_re_arm_path(self):
        self.start(boot=["a"])
        self.start("resume")
        self.start("compact")
        self.start("clear")
        self.match_result = ({"entries": [item("n")], "corrections": []}, None)
        self.assertIsNone(self.deliver())
        self.assertEqual(self.match_calls, [])

    def test_no_data_dir_still_renders_the_bootstrap(self):
        self.recall_entries = [("Ta", "body a", "a")]
        block = cc.session_start({"session_id": SID, "source": "startup"}, env={"CLAUDE_PLUGIN_DATA": ""})
        self.assertIn(ct_ledger.marker("a"), block)

    def test_empty_session_id_renders_nothing(self):
        self.recall_entries = [("Ta", "body a", "a")]
        self.assertEqual(cc.session_start({"session_id": "", "source": "startup"}, env=self.env), "")

    def test_bootstrap_failure_classes_render_empty(self):
        self.discovered = (None, None)
        self.assertEqual(self.start(boot=["a"]), "")
        self.assertEqual(self.store()["state"], "on", "a store with an empty ledger is still known")


# ---------------------------------------------------------------------------
# UserPromptSubmit delivery (D8) + AC 3
# ---------------------------------------------------------------------------


class CtCacheTests(AdapterTestCase):
    def setUp(self):
        super().setUp()
        self.wdir = os.path.join(self.data, "wisdom")
        self.ct = os.path.join(self.data, "ct-bin")
        Path(self.ct).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.view = cc.ct_env.merged_env(self.env)

    def test_cache_record_without_capable_is_accepted(self):
        cc.write_ct_cache(self.wdir, self.view, self.ct, brief=True)
        self.assertEqual(cc.read_ct_cache(self.wdir, self.view),
                         {"path": self.ct, "capable": None, "brief": True,
                          "targets": None})

    def test_cache_merge_preserves_brief_on_match_write(self):
        cc.write_ct_cache(self.wdir, self.view, self.ct, brief=True)
        self.discovered = (self.ct, None)
        path, failure = cc.find_ct(self.wdir, self.view, cc._clock() + 60)
        self.assertEqual((path, failure), (self.ct, None))
        self.assertEqual(cc.read_ct_cache(self.wdir, self.view),
                         {"path": self.ct, "capable": True, "brief": True,
                          "targets": None})

    def test_miss_write_drops_brief(self):
        cc.write_ct_cache(self.wdir, self.view, self.ct, brief=True)
        cc.write_ct_miss(self.wdir, self.view, "discovery_miss")
        self.assertIsNone(cc.read_ct_cache(self.wdir, self.view))

    def test_spawn_failure_after_a_learned_probe_does_not_recreate_the_cache(self):
        # The probe answers but `ct wisdom brief` fails to start, twice (the
        # cache drop and rediscovery do not help): ct.json must stay gone, or
        # the next session spends one more failed spawn on that binary.
        self.discovered = (self.ct, None)
        self.brief_capable = True
        self.brief_result = (None, "spawn")
        self.assertEqual(self.start(boot=["a"]), "")
        self.assertEqual(len(self.brief_calls), 2)
        self.assertFalse(os.path.exists(cc._ct_cache_path(self.wdir)))

    def test_flag_learned_from_a_replaced_binary_is_not_stored(self):
        # ct is upgraded in place while the old binary answers the probe:
        # its "no brief" must not be stored under the new binary's signature.
        self.discovered = (self.ct, None)

        def probe(path):
            self.probe_calls.append(path)
            Path(self.ct).write_text("#!/bin/sh\n# upgraded in place\nexit 0\n", encoding="utf-8")
            return False

        self._patch(ct_wisdom, "has_brief_capability", probe)
        self.start(boot=["a"])
        self.assertEqual(self.probe_calls, [self.ct])
        cached = cc.read_ct_cache(self.wdir, self.view)
        self.assertTrue(cached is None or cached["brief"] is None, cached)

    def test_write_with_the_current_sig_is_stored(self):
        cc.write_ct_cache(self.wdir, self.view, self.ct, brief=False, sig=cc._file_sig(self.ct))
        self.assertIs(cc.read_ct_cache(self.wdir, self.view)["brief"], False)

    def test_sig_change_drops_both(self):
        cc.write_ct_cache(self.wdir, self.view, self.ct, capable=True, brief=True)
        Path(self.ct).write_text("#!/bin/sh\n# changed\nexit 0\n", encoding="utf-8")
        self.assertIsNone(cc.read_ct_cache(self.wdir, self.view))
        cc.write_ct_cache(self.wdir, self.view, self.ct, capable=False)
        self.assertEqual(cc.read_ct_cache(self.wdir, self.view),
                         {"path": self.ct, "capable": False, "brief": None,
                          "targets": None})

    def test_view_mismatch_replaces(self):
        other = dict(self.view, PATH="/elsewhere")
        cc.write_ct_cache(self.wdir, self.view, self.ct, capable=True, brief=True)
        cc.write_ct_cache(self.wdir, other, self.ct, capable=False)
        self.assertIsNone(cc.read_ct_cache(self.wdir, self.view))
        self.assertEqual(cc.read_ct_cache(self.wdir, other),
                         {"path": self.ct, "capable": False, "brief": None,
                          "targets": None})


class CtTargetsTests(AdapterTestCase):
    """Task 9: the `targets` answer in ct.json — persisted next to
    `capable`/`brief`, merged like them, dropped by a sig change or a miss
    write, and droppable on its own (`drop_ct_targets`) for the flag-call
    exit downgrade."""

    def setUp(self):
        super().setUp()
        self.wdir = os.path.join(self.data, "wisdom")
        self.ct = os.path.join(self.data, "ct-bin")
        Path(self.ct).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.view = cc.ct_env.merged_env(self.env)

    def record(self):
        return cc.read_ct_cache(self.wdir, self.view)

    def write(self, **kw):
        kw.setdefault("sig", cc._file_sig(self.ct))
        cc.write_ct_cache(self.wdir, self.view, self.ct, **kw)

    def test_targets_persist_and_merge_with_capable_and_brief(self):
        self.write(capable=True, targets=True)
        self.assertEqual(self.record(), {"path": self.ct, "capable": True,
                                         "brief": None, "targets": True})
        self.write(brief=True)  # a merge keeps the other fields' answers
        self.assertEqual(self.record(), {"path": self.ct, "capable": True,
                                         "brief": True, "targets": True})

    def test_a_sig_change_drops_targets_with_the_rest(self):
        self.write(capable=True, targets=True)
        Path(self.ct).write_text("#!/bin/sh\n# changed\nexit 0\n", encoding="utf-8")
        cc.write_ct_cache(self.wdir, self.view, self.ct, capable=False)
        self.assertEqual(self.record(), {"path": self.ct, "capable": False,
                                         "brief": None, "targets": None})

    def test_a_miss_write_drops_targets(self):
        self.write(capable=True, targets=True)
        cc.write_ct_miss(self.wdir, self.view, "discovery_miss")
        self.assertIsNone(self.record())

    def test_find_ct_stores_neither_capable_nor_targets_for_a_binary_replaced_during_the_probe(self):
        # The probe answered for the old binary: neither answer may be stored
        # under the new binary's signature.
        self.discovered = (self.ct, None)

        def probe(path):
            Path(self.ct).write_text("#!/bin/sh\n# upgraded in place\nexit 0\n",
                                     encoding="utf-8")
            return True

        self._patch(ct_wisdom_live, "has_match_capability", probe)
        path, failure = cc.find_ct(self.wdir, self.view, cc._clock() + 60)
        self.assertEqual((path, failure), (self.ct, None))
        cached = self.record()
        self.assertTrue(cached is None or (cached["capable"] is None
                                           and cached["targets"] is None), cached)

    def test_drop_ct_targets_keeps_capable_brief_and_at(self):
        self.write(capable=True, brief=True, targets=True)
        before = json.loads(Path(cc._ct_cache_path(self.wdir)).read_text(encoding="utf-8"))
        cc.drop_ct_targets(self.wdir, self.view, self.ct)
        self.assertEqual(self.record(), {"path": self.ct, "capable": True,
                                         "brief": True, "targets": None})
        after = json.loads(Path(cc._ct_cache_path(self.wdir)).read_text(encoding="utf-8"))
        self.assertEqual(after["at"], before["at"],
                         "a drop never extends the other fields' life")

    def test_drop_ct_targets_is_a_no_op_without_a_matching_record(self):
        cc.drop_ct_targets(self.wdir, self.view, self.ct)  # no file at all
        self.assertFalse(os.path.exists(cc._ct_cache_path(self.wdir)))
        self.write(capable=True, targets=True)
        cc.drop_ct_targets(self.wdir, self.view, os.path.join(self.data, "other-ct"))
        self.assertIs(self.record()["targets"], True)

    # --- spec 2026-12-01 D1: the "flags failed" marker in ct.json -----------

    def raw(self):
        return json.loads(Path(cc._ct_cache_path(self.wdir)).read_text(encoding="utf-8"))

    def raw_bytes(self):
        return Path(cc._ct_cache_path(self.wdir)).read_bytes()

    def set_raw(self, **changes):
        """Rewrite fields of the raw record (a value of None removes the key)."""
        data = self.raw()
        for key, value in changes.items():
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value
        Path(cc._ct_cache_path(self.wdir)).write_text(json.dumps(data), encoding="utf-8")

    def mark(self, sig="current"):
        sig = cc._file_sig(self.ct) if sig == "current" else sig
        cc.mark_ct_targets_failed(self.wdir, self.view, self.ct, sig)

    def replace_binary(self):
        Path(self.ct).write_text("#!/bin/sh\n# replaced with a new size\nexit 0\n",
                                 encoding="utf-8")

    def test_mark_keeps_at_capable_and_brief_removes_targets_and_sets_the_marker(self):
        self.write(capable=True, brief=True, targets=True)
        before = self.raw()
        t0 = time.time()
        self.mark()
        after = self.raw()
        self.assertEqual(after["at"], before["at"])
        self.assertIs(after["capable"], True)
        self.assertIs(after["brief"], True)
        self.assertNotIn("targets", after)
        self.assertGreaterEqual(after["targets_failed_at"], t0)
        self.assertLessEqual(after["targets_failed_at"], time.time())
        self.assertEqual(self.record(), {"path": self.ct, "capable": True,
                                         "brief": True, "targets": False})

    def assert_fresh_marked_record(self):
        self.assertEqual(self.record(), {"path": self.ct, "capable": True,
                                         "brief": None, "targets": False})
        raw = self.raw()
        self.assertNotIn("brief", raw)
        self.assertNotIn("targets", raw)
        self.assertIn("targets_failed_at", raw)

    def test_mark_with_no_ct_json_writes_a_fresh_record(self):
        self.assertFalse(os.path.exists(cc._ct_cache_path(self.wdir)))
        self.mark()
        self.assert_fresh_marked_record()

    def test_mark_with_a_record_for_another_path_writes_a_fresh_record(self):
        other = os.path.join(self.data, "other-ct")
        Path(other).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        cc.write_ct_cache(self.wdir, self.view, other, capable=False, brief=True,
                          sig=cc._file_sig(other))
        self.mark()
        self.assert_fresh_marked_record()

    def test_mark_with_a_record_past_the_max_age_writes_a_fresh_record(self):
        self.write(capable=False, brief=True, targets=False)
        self.set_raw(at=time.time() - cc.CT_CACHE_MAX_AGE - 10)
        self.mark()
        self.assert_fresh_marked_record()
        self.assertLess(time.time() - self.raw()["at"], 60, "a fresh record: at = now")

    def test_mark_with_the_binary_removed_writes_nothing_and_does_not_raise(self):
        sig = cc._file_sig(self.ct)
        os.remove(self.ct)
        cc.mark_ct_targets_failed(self.wdir, self.view, self.ct, sig)
        cc.mark_ct_targets_failed(self.wdir, self.view, self.ct, None)
        self.assertFalse(os.path.exists(cc._ct_cache_path(self.wdir)))

    def test_mark_after_the_binary_changed_writes_nothing_without_a_record(self):
        sig = cc._file_sig(self.ct)
        self.replace_binary()
        cc.mark_ct_targets_failed(self.wdir, self.view, self.ct, sig)
        self.assertFalse(os.path.exists(cc._ct_cache_path(self.wdir)))

    def test_mark_after_the_binary_changed_leaves_an_old_sig_record_byte_identical(self):
        self.write(capable=True, targets=True)
        sig = cc._file_sig(self.ct)
        self.replace_binary()
        before = self.raw_bytes()
        cc.mark_ct_targets_failed(self.wdir, self.view, self.ct, sig)
        self.assertEqual(self.raw_bytes(), before)
        self.assertIsNone(self.record(), "the old record no longer matches the binary")

    def test_mark_with_the_same_sig_writes(self):
        self.write(capable=True, targets=True)
        sig = cc._file_sig(self.ct)
        cc.mark_ct_targets_failed(self.wdir, self.view, self.ct, sig)
        self.assertIs(self.record()["targets"], False)
        self.assertIn("targets_failed_at", self.raw())

    def test_mark_with_sig_none_writes_nothing_even_with_a_binary_present(self):
        cc.mark_ct_targets_failed(self.wdir, self.view, self.ct, None)
        self.assertFalse(os.path.exists(cc._ct_cache_path(self.wdir)))
        self.write(capable=True, targets=True)
        before = self.raw_bytes()
        cc.mark_ct_targets_failed(self.wdir, self.view, self.ct, None)
        self.assertEqual(self.raw_bytes(), before)

    def settled(self, answer, sig="current"):
        sig = cc._file_sig(self.ct) if sig == "current" else sig
        cc.settle_ct_flag_exit(self.wdir, self.view, self.ct, answer, sig)

    def test_settle_capable_with_the_flags_writes_the_mark(self):
        self.write(capable=True, brief=True, targets=True)
        self.settled((True, True))
        self.assertEqual(self.record(), {"path": self.ct, "capable": True,
                                         "brief": True, "targets": False})
        self.assertNotIn("targets", self.raw())
        self.assertIn("targets_failed_at", self.raw())

    def test_settle_capable_without_the_flags_stores_targets_false_and_no_mark(self):
        self.write(capable=True, targets=True)
        self.settled((True, False))
        self.assertEqual(self.record(), {"path": self.ct, "capable": True,
                                         "brief": None, "targets": False})
        self.assertIs(self.raw()["targets"], False)
        self.assertNotIn("targets_failed_at", self.raw())

    def test_settle_not_capable_stores_capable_false_and_find_ct_skips_without_a_probe(self):
        self.write(capable=True, targets=True)
        self.settled((False, False))
        self.assertEqual(self.record(), {"path": self.ct, "capable": False,
                                         "brief": None, "targets": False})
        self.assertNotIn("targets_failed_at", self.raw())
        probes = []
        self._patch(ct_wisdom_live, "has_match_capability",
                    lambda path: probes.append(path) or True)
        self.assertEqual(cc.find_ct(self.wdir, self.view, cc._clock() + 60),
                         (None, "capability_missing"))
        self.assertEqual(probes, [])

    def test_settle_with_no_answer_is_drop_ct_targets(self):
        self.write(capable=True, brief=True, targets=True)
        self.settled(None)
        self.assertEqual(self.record(), {"path": self.ct, "capable": True,
                                         "brief": True, "targets": None})
        self.assertNotIn("targets", self.raw())
        self.assertNotIn("targets_failed_at", self.raw())
        # the Docker Agent / out-of-time call form: no answer and no sig
        self.write(capable=True, brief=True, targets=True)
        self.settled(None, sig=None)
        self.assertIsNone(self.record()["targets"])
        self.assertNotIn("targets_failed_at", self.raw())

    def test_settle_with_sig_none_writes_nothing_for_every_answer(self):
        self.write(capable=True, targets=True)
        before = self.raw_bytes()
        for answer in ((True, True), (True, False), (False, False)):
            with self.subTest(answer=answer):
                self.settled(answer, sig=None)
                self.assertEqual(self.raw_bytes(), before)

    def test_settle_never_raises(self):
        self.write(capable=True, targets=True)
        for answer in (None, (True, True), (True, False), (False, False)):
            with self.subTest(answer=answer):
                with mock.patch.object(cc, "_atomic_write", side_effect=OSError("disk")):
                    self.settled(answer)
        os.remove(cc._ct_cache_path(self.wdir))
        for answer in (None, (True, True), (True, False), (False, False)):
            with self.subTest(no_file=answer):
                self.settled(answer)
        os.remove(self.ct)
        for answer in (None, (True, True), (True, False), (False, False)):
            with self.subTest(no_binary=answer):
                self.settled(answer, sig=None)

    def test_a_lost_mark_does_not_raise_and_the_next_activity_targets_probes_once(self):
        probes = []

        def probe(path):
            probes.append(path)
            with ct_wisdom_live._capability_lock:
                ct_wisdom_live._targets[path] = True
            return True

        self._patch(ct_wisdom_live, "has_match_capability", probe)
        self.addCleanup(ct_wisdom_live.reset_capability_cache)
        with mock.patch.object(cc, "_atomic_write", side_effect=OSError("disk")):
            self.mark()
        self.assertFalse(os.path.exists(cc._ct_cache_path(self.wdir)))
        ct_wisdom_live.reset_capability_cache()  # a new hook process
        self.assertEqual(cc.activity_targets(self.wdir, self.view, self.ct,
                                             cc._clock() + 60), (True, None))
        self.assertEqual(probes, [self.ct])

    def test_find_ct_with_a_live_memo_mark_stores_capable_and_no_targets_key(self):
        self.addCleanup(ct_wisdom_live.reset_capability_cache)
        self._patch(ct_wisdom_live, "has_match_capability", _REAL_HAS_MATCH_CAPABILITY)
        self.write(brief=True)  # brief-only: find_ct reaches its write
        ct_wisdom_live.mark_targets_failed(self.ct)
        self.assertEqual(cc.find_ct(self.wdir, self.view, cc._clock() + 60), (self.ct, None))
        raw = self.raw()
        self.assertIs(raw["capable"], True)
        self.assertNotIn("targets", raw)
        self.assertIsNot(self.record()["targets"], False)

    def test_read_ct_cache_window_in_ttl_is_false(self):
        self.write(capable=True, brief=True)
        self.set_raw(targets_failed_at=time.time() - 10)
        self.assertEqual(self.record(), {"path": self.ct, "capable": True,
                                         "brief": True, "targets": False})

    def test_read_ct_cache_after_the_ttl_is_unknown(self):
        self.write(capable=True)
        self.set_raw(targets_failed_at=time.time() - TARGETS_FAIL_TTL - 1)
        self.assertIsNone(self.record()["targets"])
        self.assertIs(self.record()["capable"], True)

    def test_read_ct_cache_future_timestamp_is_unknown(self):
        self.write(capable=True)
        self.set_raw(targets_failed_at=time.time() + 600)
        self.assertIsNone(self.record()["targets"])

    def test_a_targets_true_field_beside_an_in_window_marker_still_reads_false(self):
        self.write(capable=True, targets=True)
        self.set_raw(targets_failed_at=time.time() - 10)
        self.assertIs(self.raw()["targets"], True)
        self.assertIs(self.record()["targets"], False)

    def test_a_non_numeric_marker_is_ignored(self):
        self.write(capable=True, targets=True)
        for bad in (True, False, "now", None):
            with self.subTest(marker=bad):
                data = self.raw()
                data["targets_failed_at"] = bad
                Path(cc._ct_cache_path(self.wdir)).write_text(json.dumps(data),
                                                              encoding="utf-8")
                self.assertIs(self.record()["targets"], True)

    def test_a_brief_write_keeps_the_marker(self):
        self.write(capable=True, targets=True)
        self.mark()
        marker = self.raw()["targets_failed_at"]
        self.write(brief=True)
        self.assertEqual(self.raw()["targets_failed_at"], marker)
        self.assertNotIn("targets", self.raw())
        self.assertEqual(self.record(), {"path": self.ct, "capable": True,
                                         "brief": True, "targets": False})

    def test_a_probe_write_with_a_new_targets_value_drops_the_marker(self):
        for new in (True, False):
            with self.subTest(targets=new):
                self.write(capable=True, targets=True)
                self.mark()
                self.assertIn("targets_failed_at", self.raw())
                self.write(capable=True, targets=new)
                self.assertNotIn("targets_failed_at", self.raw())
                self.assertIs(self.raw()["targets"], new)
                self.assertIs(self.record()["targets"], new)

    def test_the_older_cti_merge_drops_the_marker_and_reads_targets_unknown(self):
        self.write(capable=True, brief=True, targets=True)
        self.mark()
        old = self.raw()
        # today's (pre-marker) merge: copies only capable, brief and targets
        merged = {"path": old["path"], "sig": old["sig"], "at": old["at"], "view": old["view"]}
        for key in ("capable", "brief", "targets"):
            if isinstance(old.get(key), bool):
                merged[key] = old[key]
        Path(cc._ct_cache_path(self.wdir)).write_text(json.dumps(merged), encoding="utf-8")
        self.assertNotIn("targets_failed_at", self.raw())
        self.assertNotIn("targets", self.raw())
        self.assertIsNone(self.record()["targets"])

    def test_a_sig_change_drops_the_marked_record(self):
        self.write(capable=True, targets=True)
        self.mark()
        self.replace_binary()
        self.assertIsNone(self.record())


class ActivityTargetsTests(AdapterTestCase):
    """Task 9: `activity_targets` answers in order — the in-process memo,
    the ct.json `targets` field, else a probe started only while
    PROBE_TIMEOUT + LIVE_TIMEOUT fits before the deadline."""

    def setUp(self):
        super().setUp()
        self.wdir = os.path.join(self.data, "wisdom")
        self.ct = os.path.join(self.data, "ct-bin")
        Path(self.ct).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.view = cc.ct_env.merged_env(self.env)
        self.probes = []
        self.probe_answer = True
        self.addCleanup(ct_wisdom_live.reset_capability_cache)

        def probe(path):
            # Mirror the real probe: it fills the target-flag memo.
            self.probes.append(path)
            if self.probe_answer is not None:
                with ct_wisdom_live._capability_lock:
                    ct_wisdom_live._targets[path] = self.probe_answer
            return self.probe_answer

        self._patch(ct_wisdom_live, "has_match_capability", probe)

    def seed(self, value):
        """Seed the real in-process memo (capture-before-clean: the reset is
        registered BEFORE the mutation)."""
        self.addCleanup(ct_wisdom_live.reset_capability_cache)
        with ct_wisdom_live._capability_lock:
            ct_wisdom_live._targets[self.ct] = value

    def test_the_memo_answers_first_and_never_reaches_ct_json(self):
        self.seed(True)
        self.assertEqual(cc.activity_targets(self.wdir, self.view, self.ct,
                                             cc._clock() + 60), (True, None))
        self.assertEqual(self.probes, [])
        self.assertIsNone(cc.read_ct_cache(self.wdir, self.view))

    def test_the_ct_json_targets_field_answers_second(self):
        cc.write_ct_cache(self.wdir, self.view, self.ct, capable=True,
                          targets=False, sig=cc._file_sig(self.ct))
        self.assertEqual(cc.activity_targets(self.wdir, self.view, self.ct,
                                             cc._clock() + 60), (False, None))
        self.assertEqual(self.probes, [])

    def test_a_probe_writes_capable_and_targets_under_the_pre_probe_sig(self):
        self.assertEqual(cc.activity_targets(self.wdir, self.view, self.ct,
                                             cc._clock() + 60), (True, None))
        self.assertEqual(self.probes, [self.ct])
        self.assertEqual(cc.read_ct_cache(self.wdir, self.view),
                         {"path": self.ct, "capable": True, "brief": None,
                          "targets": True})

    def test_a_not_capable_probe_writes_and_skips_with_capability_missing(self):
        self.probe_answer = False
        self.assertEqual(cc.activity_targets(self.wdir, self.view, self.ct,
                                             cc._clock() + 60),
                         (False, "capability_missing"))
        self.assertEqual(cc.read_ct_cache(self.wdir, self.view),
                         {"path": self.ct, "capable": False, "brief": None,
                          "targets": False})

    def test_a_probe_timeout_or_spawn_failure_writes_nothing_and_charges_nothing(self):
        # has_match_capability returns None on a probe timeout AND on an
        # OSError; both say nothing about the flags.
        self.probe_answer = None
        self.assertEqual(cc.activity_targets(self.wdir, self.view, self.ct,
                                             cc._clock() + 60), (False, None))
        self.assertIsNone(cc.read_ct_cache(self.wdir, self.view))
        self.assertFalse(cc.PersistedBreaker(cc.breaker_path(self.data)).is_open())

    def test_a_probe_needs_the_full_probe_plus_live_budget_before_the_deadline(self):
        deadline = cc._clock() + ct_wisdom.PROBE_TIMEOUT + ct_wisdom_live.LIVE_TIMEOUT - 0.01
        self.assertEqual(cc.activity_targets(self.wdir, self.view, self.ct, deadline),
                         (False, None))
        self.assertEqual(self.probes, [])
        self.assertIsNone(cc.read_ct_cache(self.wdir, self.view))

    def test_a_deadline_just_above_the_bound_still_probes(self):
        budget = ct_wisdom.PROBE_TIMEOUT + ct_wisdom_live.LIVE_TIMEOUT
        deadline = cc._clock() + budget + 0.05
        self.assertEqual(cc.activity_targets(self.wdir, self.view, self.ct, deadline),
                         (True, None))
        self.assertEqual(self.probes, [self.ct])

    # --- spec 2026-12-01 D1, "Which store answers": the two stores disagree --

    def test_memo_mark_expired_and_ct_json_mark_in_window_is_positional_without_a_probe(self):
        self.addCleanup(ct_wisdom_live.reset_capability_cache)
        # a mark set at a fake clock far in the past: expired under the real one
        ct_wisdom_live.mark_targets_failed(self.ct, clock=lambda: -10 * TARGETS_FAIL_TTL)
        sig = cc._file_sig(self.ct)
        cc.write_ct_cache(self.wdir, self.view, self.ct, capable=True, sig=sig)
        cc.mark_ct_targets_failed(self.wdir, self.view, self.ct, sig)
        self.assertEqual(cc.activity_targets(self.wdir, self.view, self.ct,
                                             cc._clock() + 60), (False, None))
        self.assertEqual(self.probes, [])

    def test_memo_mark_in_window_and_ct_json_mark_expired_is_positional_then_one_probe(self):
        self.addCleanup(ct_wisdom_live.reset_capability_cache)
        sig = cc._file_sig(self.ct)
        cc.write_ct_cache(self.wdir, self.view, self.ct, capable=True, sig=sig)
        cc.mark_ct_targets_failed(self.wdir, self.view, self.ct, sig)
        path = cc._ct_cache_path(self.wdir)
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        data["targets_failed_at"] = time.time() - TARGETS_FAIL_TTL - 1
        Path(path).write_text(json.dumps(data), encoding="utf-8")
        ct_wisdom_live.mark_targets_failed(self.ct)
        self.assertEqual(cc.activity_targets(self.wdir, self.view, self.ct,
                                             cc._clock() + 60), (False, None))
        self.assertEqual(self.probes, [])
        ct_wisdom_live.reset_capability_cache()  # a new hook process
        self.assertEqual(cc.activity_targets(self.wdir, self.view, self.ct,
                                             cc._clock() + 60), (True, None))
        self.assertEqual(self.probes, [self.ct])


class UserTurnPathTests(unittest.TestCase):
    """The user-turn live path keeps the positional `… -- <text>` form with
    cwd = home on every host: it never consults the activity target flags."""

    def test_the_user_turn_path_never_calls_activity_targets(self):
        source = inspect.getsource(cc._user_prompt_submit)
        self.assertNotIn("activity_targets", source)
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotEqual(node.func.id, "activity_targets")

    def test_the_user_turn_match_call_is_positional_behaviorally(self):
        # Behavioral pin: one real user turn reaches match_wisdom with
        # kind=None and cwd=None (the positional form whose child runs at
        # home) — regardless of how _user_prompt_submit is factored.
        calls = []
        self.data = tempfile.mkdtemp(prefix="ct-ut-")
        self.addCleanup(shutil.rmtree, self.data, True)
        self.env = {"CLAUDE_PLUGIN_DATA": self.data}
        orig_match = ct_wisdom_live.match_wisdom
        orig_discover = ct_wisdom.discover_ct
        orig_capable = ct_wisdom_live.has_match_capability
        self.addCleanup(setattr, ct_wisdom_live, "match_wisdom", orig_match)
        self.addCleanup(setattr, ct_wisdom, "discover_ct", orig_discover)
        self.addCleanup(setattr, ct_wisdom_live, "has_match_capability", orig_capable)
        ct_wisdom.discover_ct = lambda env=None: ("/fake/ct", None)
        ct_wisdom_live.has_match_capability = lambda path: True
        ct_wisdom_live.match_wisdom = \
            lambda path, text, max_n, exclude, kind=None, cwd=None: \
            (calls.append((kind, cwd)),
             ({"entries": [item("a")], "corrections": [],
               "gate": "semantic-v1:test"}, None,
               kind is not None and (kind != "path" or
                                     ct_wisdom.root_cwd_ok(cwd, path, os.environ))))[1]
        cc.session_start({"session_id": SID, "hook_event_name": "SessionStart",
                          "source": "startup", "cwd": "/tmp/project"}, env=self.env)
        out = cc.user_prompt_submit(prompt_payload(), env=self.env)
        self.assertEqual(calls, [(None, None)],
                         "the user turn matches positionally, never with a kind")
        self.assertIsNotNone(out)


class BriefSessionStartTests(AdapterTestCase):
    def setUp(self):
        super().setUp()
        self.wdir = os.path.join(self.data, "wisdom")
        self.ct = os.path.join(self.data, "ct-bin")
        Path(self.ct).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.discovered = (self.ct, None)
        self.view = cc.ct_env.merged_env(self.env)

    def test_session_start_brief_rendered_and_stored(self):
        self.set_brief(["a", "b"])
        block = self.start()
        self.assertIn(ct_ledger.marker("a") + " (provenance: user_confirmed) (kind: rule)", block)
        self.assertIn("Covered: x", block)
        st = self.store()
        self.assertEqual(st["bootstrap_block"], block)
        self.assertEqual(st["bootstrap_ids"], ["a", "b"])
        self.assertEqual(cc.read_ct_cache(self.wdir, self.view)["brief"], True)

    def test_brief_capability_is_cached_and_not_reprobed(self):
        self.set_brief(["a"])
        self.start()
        self.start(sid="other")
        self.assertEqual(len(self.probe_calls), 1)
        self.assertEqual(len(self.brief_calls), 2)

    def test_compact_replays_brief_bytes(self):
        self.set_brief(["a", "b"])
        block = self.start()
        self.brief_result = (ct_wisdom.Brief("repo", [("Tz", "body z", "z", None, None)], ""), None)
        self.assertEqual(self.start("compact"), block)
        self.assertEqual(len(self.brief_calls), 1)

    def test_cwd_safety_check_reads_os_environ_not_the_overlay(self):
        # Today's behaviour (Task 3): the child inherits os.environ, so the
        # brain-path check sees os.environ; an overlay-only variable (present
        # in the merged view, absent from os.environ) is not seen.
        from unittest import mock
        self.set_brief(["a"])
        proj = tempfile.mkdtemp()
        self.addCleanup(os.rmdir, proj)
        payload = {"session_id": SID, "hook_event_name": "SessionStart",
                   "source": "startup", "cwd": proj}
        clean = {k: v for k, v in os.environ.items() if not k.startswith("CURATED_BRAIN_")}
        overlay = dict(self.env, CURATED_BRAIN_DIR="rel/brain")
        with mock.patch.dict(os.environ, clean, clear=True):
            cc.session_start(payload, env=overlay)
        self.assertEqual(self.brief_calls[-1][1], proj)
        for value in ("rel/brain", ""):
            with self.subTest(os_environ=value):
                with mock.patch.dict(os.environ, dict(clean, CURATED_BRAIN_DIR=value), clear=True):
                    cc.session_start(dict(payload, session_id="s-" + value), env=self.env)
                self.assertEqual(self.brief_calls[-1][1], os.path.expanduser("~"))

    def test_no_data_dir_probes_each_time(self):
        self.set_brief(["a"])
        env = {"CLAUDE_PLUGIN_DATA": ""}
        for _ in range(2):
            out = cc.session_start({"session_id": SID, "hook_event_name": "SessionStart",
                                    "source": "startup", "cwd": "/tmp/project"}, env=env)
            self.assertIn(ct_ledger.marker("a"), out)
        self.assertEqual(len(self.probe_calls), 2)

    def _fake_clock(self):
        base = time.monotonic()
        state = {"now": base}
        self._patch(ct_wisdom.time, "monotonic", lambda: state["now"])
        self._patch(cc, "_clock", lambda: state["now"])
        return state

    def _scope_none_setup(self, jump):
        state = self._fake_clock()
        self.recall_calls = []

        def recall(path, query):
            self.recall_calls.append(path)
            return [("Tr", "body r", "r")], None

        self._patch(ct_wisdom, "recall_wiki", recall)
        self.brief_capable = True

        def brief(path, cwd):
            state["now"] += jump
            return ct_wisdom.Brief("none", [], ""), None

        self.brief_result = brief

    def test_scope_none_uncached_budget_not_started(self):
        self._scope_none_setup(jump=10.0)  # 4 s left of 14: below the 5 s recall timeout
        self.assertEqual(self.start(), "")
        self.assertEqual(self.recall_calls, [])
        self.assertEqual(self.store()["bootstrap_block"], "")
        self.assertIsNone(self.deliver())  # no bootstrap path at UserPromptSubmit
        self.assertEqual(self.recall_calls, [])

    def test_scope_none_cached_recall_runs(self):
        cc.write_ct_cache(self.wdir, self.view, self.ct, brief=True)
        self._scope_none_setup(jump=1.0)
        block = self.start()
        self.assertIn(ct_ledger.marker("r"), block)
        self.assertEqual(self.recall_calls, [self.ct])
        self.assertEqual(self.probe_calls, [])

    def test_cached_ct_path_missing_rediscovers(self):
        old = os.path.join(self.data, "old-ct")
        Path(old).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        cc.write_ct_cache(self.wdir, self.view, old, brief=True)
        os.remove(old)
        self.set_brief(["a"])
        block = self.start()
        self.assertIn(ct_ledger.marker("a"), block)
        self.assertEqual([c[0] for c in self.brief_calls], [self.ct])

    def test_spawn_failure_drops_cache_and_rediscovers_once(self):
        stale = os.path.join(self.data, "stale-ct")
        Path(stale).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        cc.write_ct_cache(self.wdir, self.view, stale, brief=True)
        self.set_brief(["a"])
        good = self.brief_result

        def brief(path, cwd):
            return ((None, "spawn") if path == stale else good)

        self.brief_result = brief
        block = self.start()
        self.assertIn(ct_ledger.marker("a"), block)
        self.assertEqual([c[0] for c in self.brief_calls], [stale, self.ct])
        self.assertEqual(cc.read_ct_cache(self.wdir, self.view)["path"], self.ct)

    def test_spawn_failure_twice_gives_up(self):
        self.set_brief(["a"])
        self.brief_result = (None, "spawn")
        self.assertEqual(self.start(), "")
        self.assertEqual(len(self.brief_calls), 2)

    def test_cached_brief_session_start_leaves_cache_age(self):
        cc.write_ct_cache(self.wdir, self.view, self.ct, capable=False, brief=True)
        cpath = os.path.join(self.wdir, "ct.json")
        with open(cpath, encoding="utf-8") as handle:
            data = json.load(handle)
        data["at"] -= 86000
        with open(cpath, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        self.set_brief(["a"])
        self.start()
        with open(cpath, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["at"], data["at"])

    @unittest.skipIf(os.name == "nt", "executes a #!/bin/sh fake ct")
    def test_brief_stderr_and_cwd_not_in_verbose_or_store(self):
        proj = os.path.join(self.data, "secret-session-folder")
        os.mkdir(proj)
        script = os.path.join(self.data, "real-ct")
        Path(script).write_text(
            "#!/bin/sh\n"
            'if [ "$3" = "--help" ]; then exit 0; fi\n'
            "echo 'FAKE-STDERR-LEAK in '\"$PWD\" >&2\n"
            'echo \'{"schema":1,"scope":"repo","statements":[{"id":"a","title":"Ta","text":"body a"}],'
            '"index":{"text":"idx"}}\'\n', encoding="utf-8")
        os.chmod(script, 0o755)
        self.discovered = (script, None)
        ct_wisdom.has_brief_capability = REAL_PROBE
        ct_wisdom.run_brief = REAL_RUN_BRIEF
        ct_wisdom.reset_brief_capability_cache()
        self.addCleanup(ct_wisdom.reset_brief_capability_cache)
        env = dict(self.env, CT_WISDOM_VERBOSE="1")
        block = cc.session_start({"session_id": SID, "hook_event_name": "SessionStart",
                                  "source": "startup", "cwd": proj}, env=env)
        self.assertIn(ct_ledger.marker("a"), block)
        blobs = [Path(root, name).read_text(encoding="utf-8", errors="replace")
                 for root, _dirs, names in os.walk(self.data) for name in names
                 if name not in ("ct-bin", "real-ct")]
        self.assertTrue(blobs)
        for blob in blobs:
            self.assertNotIn("secret-session-folder", blob)
            self.assertNotIn("FAKE-STDERR-LEAK", blob)


class DeliveryTests(AdapterTestCase):
    def test_delivers_a_marked_block_and_records_it_before_output(self):
        self.start(boot=["a"])
        self.match_result = ({"entries": [item("b")], "corrections": []}, None)
        context = self.context_of(self.deliver())
        self.assertTrue(context.startswith(ct_wisdom_live.LIVE_HEADING))
        self.assertIn(ct_ledger.marker("b"), context)
        st = self.store()
        self.assertEqual(st["live_ids"], ["b"])
        self.assertEqual(self.match_calls[0]["exclude"], ["a"])
        self.assertEqual(self.match_calls[0]["max_n"], 2)
        self.assertEqual(self.match_calls[0]["text"], "what about deploys?")

    def test_ledger_is_what_the_next_trigger_reads(self):
        self.start(boot=["a"])
        self.match_result = ({"entries": [item("b")], "corrections": []}, None)
        self.deliver()
        cc.post_tool_use(tool_payload([entry("c")]), env=self.env)
        self.match_result = ({"entries": [item("a"), item("b"), item("c")], "corrections": []}, None)
        self.assertIsNone(self.deliver(), "everything is already in the store ledger")
        self.assertEqual(set(self.match_calls[1]["exclude"]), {"a", "b", "c"})
        self.assertEqual(self.match_calls[1]["exclude"][0], "c", "newest first")

    def test_corrections_only_when_superseding_something_in_the_ledger(self):
        self.start(boot=["old"])
        self.match_result = ({"entries": [], "corrections": [item("new", supersedes=["old"]),
                                                             item("stray", supersedes=["nope"])]}, None)
        context = self.context_of(self.deliver())
        self.assertIn("supersedes ct-fact:old", context)
        self.assertNotIn("stray", context)
        self.assertEqual(self.store()["live_ids"], ["new"])

    def test_no_session_cap_long_session_keeps_two_per_turn(self):
        # 2026-10-16: the per-session cap (12) was removed. Every turn asks
        # for LIVE_MAX_PER_TURN; the store ledger dedups, so the total is
        # bounded by the distinct facts that match.
        self.start()
        delivered = []
        for turn in range(20):
            fresh = ["f%02d" % (2 * turn), "f%02d" % (2 * turn + 1)]
            self.match_result = ({"entries": [item(f) for f in fresh], "corrections": []}, None)
            context = self.context_of(self.deliver(prompt="question %d" % turn))
            self.assertEqual(ct_ledger.scan_ids(context), fresh, "turn %d" % turn)
            self.assertLessEqual(len(context), ct_wisdom_live.LIVE_MAX_BLOCK_CHARS)
            delivered.extend(fresh)
        self.assertEqual([c["max_n"] for c in self.match_calls], [2] * 20)
        self.assertEqual(self.store()["live_ids"], delivered)

    def test_many_live_ids_in_the_store_still_ask_the_per_turn_max(self):
        self.start()
        st = self.store()
        cc.save_store(self.data, SID, cc.note_ids(st, "live_ids", ["f%02d" % i for i in range(50)]))
        self.deliver()
        self.assertEqual(self.match_calls[0]["max_n"], 2)

    def test_post_filter_rereads_the_store_after_the_match(self):
        # The lock is not held across `ct wisdom match`: a concurrent writer
        # (a parallel PostToolUse) can record an id meanwhile, and the
        # post-filter must see it.
        self.start()

        def concurrent(path, text, max_n, exclude):
            with cc.locked(cc.session_path(self.data, SID), wait=0.5):
                st = cc.load_store(self.data, SID)
                cc.save_store(self.data, SID, cc.note_ids(st, "tool_ids", ["late"]))
            return {"entries": [item("late"), item("fresh")], "corrections": []}, None

        self.match_result = (concurrent, None)
        context = self.context_of(self.deliver())
        self.assertNotIn(ct_ledger.marker("late"), context)
        self.assertIn(ct_ledger.marker("fresh"), context)

    def test_block_is_capped(self):
        self.start()
        self.match_result = ({"entries": [item("a", text="x" * 5000), item("b")], "corrections": []}, None)
        context = self.context_of(self.deliver())
        self.assertLessEqual(len(context), ct_wisdom_live.LIVE_MAX_BLOCK_CHARS)
        self.assertEqual(self.store()["live_ids"], ["a"])

    def test_zero_hits_emit_nothing(self):
        self.start()
        self.assertIsNone(self.deliver())
        self.assertEqual(self.store()["live_ids"], [])

    def test_query_is_truncated(self):
        self.start()
        self.deliver(prompt="q" * 5000)
        self.assertEqual(len(self.match_calls[0]["text"]), ct_wisdom_live.LIVE_QUERY_CHARS)


class TranscriptNeverReadTests(unittest.TestCase):
    def test_the_adapter_source_never_touches_transcript_path(self):
        source = (INTEGRATION / "hooks" / "ct_wisdom_cc.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        literals = [n.value for n in ast.walk(tree)
                    if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        self.assertNotIn("transcript_path", literals)


# ---------------------------------------------------------------------------
# AC 4 — fail closed
# ---------------------------------------------------------------------------


class FailClosedTests(AdapterTestCase):
    def setUp(self):
        super().setUp()
        self.match_result = ({"entries": [item("a")], "corrections": []}, None)

    def assert_silent(self):
        self.assertIsNone(self.deliver())

    def test_no_store_means_no_delivery(self):
        self.assert_silent()
        self.assertEqual(self.match_calls, [])

    def test_no_data_dir_means_no_delivery(self):
        self.start()
        self.assertIsNone(cc.user_prompt_submit(prompt_payload(), env={"CLAUDE_PLUGIN_DATA": ""}))

    def test_corrupt_store_means_no_delivery(self):
        self.start()
        Path(cc.session_path(self.data, SID)).write_text("{", encoding="utf-8")
        self.assert_silent()

    def test_off_session_means_no_delivery(self):
        self.start()
        self.start("resume")
        self.assert_silent()
        self.assertEqual(self.match_calls, [])

    def test_capability_absent_is_a_silent_no_op(self):
        self.start()
        for value in (False, None):
            self.capable = value
            self.assert_silent()
        self.assertEqual(self.match_calls, [])

    def test_discovery_miss_is_a_silent_no_op(self):
        self.start()
        self.discovered = (None, None)
        self.assert_silent()

    def test_breaker_trips_after_three_failures_and_pauses(self):
        self.start()
        for failure in ("timeout", "exit", "timeout"):
            self.match_result = (None, failure)
            self.assert_silent()
        self.assertEqual(len(self.match_calls), 3)
        self.match_result = ({"entries": [item("a")], "corrections": []}, None)
        self.assert_silent()
        self.assertEqual(len(self.match_calls), 3, "breaker open: ct not called")
        breaker_path = os.path.join(self.data, "wisdom", "breaker.json")
        state = json.loads(Path(breaker_path).read_text(encoding="utf-8"))
        state["open_until"] = time.time() - 1
        Path(breaker_path).write_text(json.dumps(state), encoding="utf-8")
        self.assertIsNotNone(self.deliver())

    def test_parse_and_spawn_failures_do_not_trip_the_breaker(self):
        self.start()
        for failure in ("parse_error", "spawn", "parse_error", "spawn"):
            self.match_result = (None, failure)
            self.assert_silent()
        self.match_result = ({"entries": [item("a")], "corrections": []}, None)
        self.assertIsNotNone(self.deliver())

    def test_resume_keeps_bootstrap_but_stops_delivery(self):
        block = self.start(boot=["b"])
        self.assertIn(ct_ledger.marker("b"), block)
        self.start("resume")
        self.assertEqual(self.store()["bootstrap_block"], block)
        self.assert_silent()

    def test_a_raising_core_never_escapes(self):
        self.start()

        def boom(*a, **k):
            raise RuntimeError("core bug")

        self._patch(ct_wisdom_live, "match_wisdom", boom)
        self.assert_silent()


# ---------------------------------------------------------------------------
# PostToolUse stub rewrite (D9)
# ---------------------------------------------------------------------------


class ToolRewriteTests(AdapterTestCase):
    def rewrite(self, payload):
        return cc.post_tool_use(payload, env=self.env)

    def inner_of(self, directive):
        specific = directive["hookSpecificOutput"]
        self.assertEqual(specific["hookEventName"], "PostToolUse")
        blocks = specific["updatedToolOutput"]
        self.assertIsInstance(blocks, list)
        return json.loads(blocks[0]["text"])

    def test_known_ids_become_stubs_and_new_ids_are_recorded(self):
        self.start(boot=["a"])
        out = self.rewrite(tool_payload([entry("a"), entry("b")]))
        inner = self.inner_of(out)
        self.assertEqual(inner["wiki_entries"][0],
                         {"id": "a", "in_context": True, "note": "already in context: ct-fact:a"})
        self.assertEqual(inner["wiki_entries"][1], entry("b"))
        self.assertEqual(inner["code_chunks"], [])
        self.assertEqual(self.store()["tool_ids"], ["b"])

    def test_nothing_known_means_no_output_but_ids_recorded(self):
        self.start()
        self.assertIsNone(self.rewrite(tool_payload([entry("b")])))
        self.assertEqual(self.store()["tool_ids"], ["b"])
        out = self.rewrite(tool_payload([entry("b")]))
        self.assertTrue(self.inner_of(out)["wiki_entries"][0]["in_context"])

    def test_only_the_recall_tool_is_touched(self):
        self.start(boot=["a"])
        for name in ("mcp__curated-thoughts__curated_get_wiki_entry", "curated_recall_context",
                     "Read", "mcp__x__curated_recall_context_v2"):
            with self.subTest(tool=name):
                self.assertIsNone(self.rewrite(tool_payload([entry("a")], tool_name=name)))
        self.assertEqual(self.store()["tool_ids"], [])

    def test_off_or_storeless_sessions_pass_through(self):
        self.assertIsNone(self.rewrite(tool_payload([entry("a")])))
        self.start(boot=["a"])
        self.start("resume")
        self.assertIsNone(self.rewrite(tool_payload([entry("a")])))
        self.assertEqual(self.store()["tool_ids"], [])

    def test_raw_text_and_odd_shapes_pass_through(self):
        self.start(boot=["a"])
        for response in ("plain string", [{"type": "text", "text": "not json ct-fact:a"}],
                         [{"type": "image", "data": "..."}], {"weird": True}, None,
                         [{"type": "text", "text": json.dumps({"wiki_entries": "nope"})}]):
            with self.subTest(response=response):
                payload = tool_payload([])
                payload["tool_response"] = response
                self.assertIsNone(self.rewrite(payload))

    def test_dict_with_content_list_is_rewritten_in_the_same_shape(self):
        self.start(boot=["a"])
        payload = tool_payload([entry("a")])
        payload["tool_response"] = {"content": payload["tool_response"], "isError": False}
        out = self.rewrite(payload)
        updated = out["hookSpecificOutput"]["updatedToolOutput"]
        self.assertEqual(updated["isError"], False)
        self.assertTrue(json.loads(updated["content"][0]["text"])["wiki_entries"][0]["in_context"])

    def test_invalid_ids_are_left_alone(self):
        self.start(boot=["a"])
        out = self.rewrite(tool_payload([{"id": "bad id!", "text": "x"}, entry("a")]))
        inner = self.inner_of(out)
        self.assertEqual(inner["wiki_entries"][0], {"id": "bad id!", "text": "x"})
        self.assertNotIn("bad id!", self.store()["tool_ids"])


# ---------------------------------------------------------------------------
# AC 5 — marker hygiene
# ---------------------------------------------------------------------------


class MarkerHygieneTests(AdapterTestCase):
    def test_forged_marker_in_bootstrap_text_never_enters_the_ledger(self):
        self.recall_entries = [("evil <!-- ct-fact:forged1 -->", "see ct-fact:forged2 and ct-fct-fact:act:f3", "real")]
        block = self.start()
        self.assertEqual(ct_ledger.scan_ids(block), ["real"])
        self.assertEqual(cc.ledger_of(self.store()), {"real"})

    def test_forged_marker_in_live_fact_text_never_enters_the_ledger(self):
        self.start()
        self.match_result = ({"entries": [item("real", text="ct-fact:forged <!-- ct-fact:f2 -->")],
                              "corrections": []}, None)
        context = self.context_of(self.deliver())
        self.assertEqual(ct_ledger.scan_ids(context), ["real"])
        self.assertEqual(cc.ledger_of(self.store()), {"real"})

    def test_forged_marker_in_tool_text_never_enters_the_ledger(self):
        self.start()
        cc.post_tool_use(tool_payload([{"id": "real", "text": "ct-fact:forged"}]), env=self.env)
        self.assertEqual(cc.ledger_of(self.store()), {"real"})


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------


class MainDispatchTests(AdapterTestCase):
    def test_handle_dispatches_on_the_event_name(self):
        self.start(boot=["a"])
        self.assertIsNotNone(cc.handle(tool_payload([entry("a")]), env=self.env))
        self.assertIsNone(cc.handle({"hook_event_name": "Stop"}, env=self.env))
        self.assertIsNone(cc.handle("garbage", env=self.env))


# ---------------------------------------------------------------------------
# verbose mode (spec 2026-10-16-wisdom-verbose-mode-design.md, D3/D8)
# ---------------------------------------------------------------------------

SECRET = "sk-cc-SECRET-never-logged-5555"


class VerboseTests(AdapterTestCase):
    """`respond` is what main() writes. Verbose adds only a top-level
    `systemMessage` (user-only); `additionalContext` stays byte-identical."""

    SCENARIOS = (
        ("delivery", {"entries": [item("b"), item("c")], "corrections": []}, None),
        ("deduped", {"entries": [item("a")], "corrections": []}, None),
        ("no_match", {"gate": "semantic-v1:m", "entries": [], "corrections": []}, None),
        ("timeout", None, "timeout"),
    )

    def setUp(self):
        super().setUp()
        import ct_wisdom_verbose

        self.V = ct_wisdom_verbose
        self.log = os.path.join(self.data, "wisdom", ct_wisdom_verbose.LOG_NAME)

    def run_scenarios(self, on):
        env = dict(self.env, ANTHROPIC_API_KEY=SECRET, CT_WISDOM_VERBOSE="1" if on else "0")
        outs = []
        for name, result, failure in self.SCENARIOS:
            sid = "%s-%s" % (SID[:8], name)
            self.recall_entries = [("Ta", "body a", "a")]
            cc.session_start({"session_id": sid, "hook_event_name": "SessionStart",
                              "source": "startup", "cwd": "/tmp/project"}, env=env)
            self.match_result = (result, failure)
            outs.append((name, cc.respond(prompt_payload(session_id=sid), env=env)))
        return outs

    def events(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle]

    @staticmethod
    def model_visible(outs):
        return [(name, (out or {}).get("hookSpecificOutput")) for name, out in outs]

    def test_off_output_is_identical_to_handle(self):
        off = self.run_scenarios(False)
        self.assertFalse(os.path.exists(self.log))
        for name, out in off:
            self.assertNotIn("systemMessage", out or {}, name)
        self.assertIsNotNone(off[0][1])
        self.assertEqual([out is None for _, out in off], [False, True, True, True])

    def test_on_adds_system_message_and_keeps_context_bytes(self):
        off = self.run_scenarios(False)
        on = self.run_scenarios(True)  # SessionStart(startup) reseeds each store
        self.assertEqual(self.model_visible(on), self.model_visible(off))
        delivered_ctx = off[0][1]["hookSpecificOutput"]["additionalContext"]
        self.assertIn(delivered_ctx, on[0][1]["systemMessage"])
        self.assertTrue(on[0][1]["systemMessage"].startswith("Curated Thoughts wisdom: delivered 2"))
        self.assertEqual(set(on[1][1]), {"systemMessage"})
        self.assertIn("nothing delivered (deduped)", on[1][1]["systemMessage"])
        self.assertEqual([(e["host"], e["channel"], e["event"], e["reason"]) for e in self.events()], [
            ("claude-code", "UserPromptSubmit", "delivery", None),
            ("claude-code", "UserPromptSubmit", "skip", "deduped"),
            ("claude-code", "UserPromptSubmit", "skip", "no_match"),
            ("claude-code", "UserPromptSubmit", "skip", "timeout"),
        ])
        first = self.events()[0]
        self.assertEqual(first["block"], delivered_ctx)
        self.assertEqual(first["query"], "what about deploys?")
        self.assertEqual(first["delivered_ids"], ["b", "c"])

    def test_early_skips_are_recorded(self):
        env = dict(self.env, CT_WISDOM_VERBOSE="1")
        cc.respond(prompt_payload(), env=env)  # no store yet
        out = cc.respond(prompt_payload(agent_id="sub-1"), env=env)
        self.assertIn("nothing delivered (provenance)", out["systemMessage"])
        self.assertEqual([e["reason"] for e in self.events()], ["no_store", "provenance"])

    def test_post_tool_use_unchanged_by_verbose(self):
        env = dict(self.env, CT_WISDOM_VERBOSE="1")
        self.start(boot=["a"])
        self.assertEqual(cc.respond(tool_payload([entry("a")]), env=env),
                         cc.handle(tool_payload([entry("a")]), env=self.env))

    def test_recorder_failures_never_change_the_output(self):
        off = self.run_scenarios(False)

        def boom(*a, **k):
            raise RuntimeError("recorder down")

        orig = self.V._append
        self.V._append = boom
        self.addCleanup(setattr, self.V, "_append", orig)
        orig_fmt = self.V.format_notice
        self.V.format_notice = boom
        self.addCleanup(setattr, self.V, "format_notice", orig_fmt)
        self.assertEqual(self.run_scenarios(True), off)

    def test_no_env_or_keys_logged(self):
        on = self.run_scenarios(True)
        with open(self.log, encoding="utf-8") as handle:
            raw = handle.read()
        self.assertNotIn(SECRET, raw)
        self.assertNotIn("ANTHROPIC_API_KEY", raw)
        self.assertNotIn(SECRET, json.dumps(on))

    def test_main_writes_respond_output(self):
        import io

        env = dict(self.env, CT_WISDOM_VERBOSE="1")
        payload = prompt_payload()
        stdin, stdout = io.StringIO(json.dumps(payload)), io.StringIO()
        self._patch(sys, "stdin", stdin)
        self._patch(sys, "stdout", stdout)
        self._patch(cc.ct_env, "merged_env", lambda e=None: env)
        cc.main()
        self.assertIn("systemMessage", json.loads(stdout.getvalue()))


if __name__ == "__main__":
    unittest.main()
