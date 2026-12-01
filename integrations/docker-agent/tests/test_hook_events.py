"""Per-event contract tests: before_llm_call (scan, bootstrap, insertion,
step), the process entry point, and the sandbox no-op (spec D2-D5)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import unittest

from _support import (FAKE_CT, BASE_MESSAGES, HOOKS, Env, FakeCT, fact, llm, patched, prime_brief,
                      prompt, tool, updated_messages)

import ct_wisdom
import ct_wisdom_da as da


class BootstrapInsertionTests(unittest.TestCase):
    def setUp(self):
        self.e = Env()
        self.fake = FakeCT(recall=[fact("boot1"), fact("boot2")])

    def tearDown(self):
        self.e.cleanup()

    def run_llm(self, payload):
        with patched(self.fake):
            return da.handle(payload, self.e.env)

    def test_first_call_scans_renders_and_inserts(self):
        out = self.run_llm(llm("s1"))
        msgs = updated_messages(out)
        self.assertEqual(len(msgs), len(BASE_MESSAGES) + 2)
        inserted = msgs[2]
        self.assertEqual(inserted["role"], "system")
        self.assertTrue(inserted["turn_scoped"])
        self.assertTrue(inserted["cache_control"])
        self.assertIn("<!-- ct-fact:boot1 -->", inserted["content"])
        store = self.e.store("s1")
        self.assertEqual(store["state"], "on")
        self.assertEqual(store["bootstrap_ids"], ["boot1", "boot2"])
        self.assertEqual(store["step"], 1)

    def test_block_bytes_identical_on_every_call_and_never_rerendered(self):
        first = updated_messages(self.run_llm(llm("s1")))
        self.fake.recall = [fact("other")]
        for i in range(2, 6):
            again = updated_messages(self.run_llm(llm("s1", iteration=i)))
            self.assertEqual(again[2], first[2])
        self.assertEqual(self.fake.queries("recall").__len__(), 1)
        self.assertEqual(self.e.store("s1")["step"], 5)

    def test_insertion_before_existing_extras(self):
        msgs = BASE_MESSAGES + [
            {"role": "system", "content": "env info", "turn_scoped": True, "cache_control": True},
            {"role": "user", "content": "q"},
        ]
        out = updated_messages(self.run_llm(llm("s1", messages=msgs)))
        self.assertEqual(out[2]["role"], "system")
        self.assertTrue(out[2]["turn_scoped"])
        self.assertNotIn("cache_control", out[2])
        self.assertEqual(out[3]["content"], "env info")

    def test_insertion_after_cache_mark_when_history_system_follows(self):
        # Helper-shaped list (experiment D): a history system message sits
        # after the cache-marked invariant prefix.
        msgs = [
            {"role": "system", "content": "You are a helper."},
            {"role": "system", "content": "## Filesystem Tools", "cache_control": True},
            {"role": "system", "content": "You are a member of a team..."},
            {"role": "user", "content": "Please proceed."},
        ]
        out = updated_messages(self.run_llm(llm("child", messages=msgs)))
        self.assertIn("ct-fact:boot1", out[2]["content"])
        self.assertEqual(out[3]["content"], "You are a member of a team...")

    def test_insertion_without_any_cache_mark_goes_after_leading_system(self):
        msgs = [{"role": "system", "content": "a"}, {"role": "user", "content": "q"}]
        out = updated_messages(self.run_llm(llm("s1", messages=msgs)))
        self.assertEqual(out[1]["turn_scoped"], True)
        self.assertEqual(out[2]["role"], "user")

    def test_already_present_block_is_not_inserted_twice(self):
        first = updated_messages(self.run_llm(llm("s1")))
        self.assertIsNone(self.run_llm(llm("s1", messages=first, iteration=2)))

    def test_message_fields_survive_round_trip(self):
        msgs = BASE_MESSAGES + [
            {"role": "user", "content": "q", "message_id": "m1", "created_at": "t"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function",
             "function": {"name": "read_file", "arguments": "{}"}}], "thinking_signature": "sig"},
            {"role": "tool", "content": "x", "tool_call_id": "c1", "is_error": True},
        ]
        out = updated_messages(self.run_llm(llm("s1", messages=msgs)))
        self.assertEqual([m for m in out if not m.get("turn_scoped")], msgs)

    def test_empty_recall_records_empty_block_and_never_renders_later(self):
        self.fake.recall = []
        self.assertIsNone(self.run_llm(llm("s1")))
        self.fake.recall = [fact("late")]
        self.assertIsNone(self.run_llm(llm("s1", iteration=2)))
        store = self.e.store("s1")
        self.assertEqual(store["bootstrap_block"], "")
        self.assertEqual(store["state"], "on")
        self.assertEqual(len(self.fake.queries("recall")), 1)

    def test_scan_seeds_ledger_and_filters_bootstrap(self):
        msgs = BASE_MESSAGES + [
            {"role": "user", "content": "q"},
            {"role": "tool", "content": "x\n\n<!-- ct-fact:boot1 --> **T** ..."},
        ]
        out = updated_messages(self.run_llm(llm("branch", messages=msgs)))
        store = self.e.store("branch")
        self.assertEqual(store["seen_ids"], ["boot1"])
        block = out[2]["content"]
        self.assertNotIn("ct-fact:boot1", block)
        self.assertIn("ct-fact:boot2", block)

    def test_scan_reads_multi_content_parts(self):
        msgs = BASE_MESSAGES + [{"role": "user", "content": "", "multi_content": [
            {"type": "text", "text": "see <!-- ct-fact:mc1 -->"}]}]
        self.run_llm(llm("s1", messages=msgs))
        self.assertIn("mc1", self.e.store("s1")["seen_ids"])

    def test_unreadable_messages_latch_off(self):
        payload = llm("s1")
        payload["messages"] = "not a list"
        self.assertIsNone(self.run_llm(payload))
        store = self.e.store("s1")
        self.assertEqual((store["state"], store["off_reason"]), ("off", "unreadable"))
        self.assertIsNone(self.run_llm(llm("s1", iteration=2)))
        self.assertEqual(self.e.store("s1")["state"], "off")

    def test_pending_store_from_prompt_is_confirmed_by_first_call(self):
        self.fake.match = {"hello there": [fact("live1")]}
        with patched(self.fake):
            da.handle(prompt("s1", "hello there"), self.e.env)
        self.assertEqual(self.e.store("s1")["state"], "pending")
        self.run_llm(llm("s1"))
        store = self.e.store("s1")
        self.assertEqual(store["state"], "on")
        self.assertEqual(store["pending_live"]["result"]["entries"][0]["id"], "live1")

    def test_helper_session_gets_its_own_block(self):
        self.run_llm(llm("parent"))
        out = updated_messages(self.run_llm(llm("child-uuid", agent="helper")))
        self.assertIn("ct-fact:boot1", out[2]["content"])
        self.assertEqual(len(self.fake.queries("recall")), 2)


class EntryPointTests(unittest.TestCase):
    """The real process: exit 0 always, JSON or nothing on stdout."""

    SCRIPT = str(HOOKS / "ct_wisdom_da.py")

    def run_proc(self, stdin, extra_env=None):
        e = Env()
        try:
            # Hermetic: the child must not inherit the caller's CT_WISDOM_*
            # knobs (CT_WISDOM_VERBOSE=1 in the shell adds a system_message).
            env = {k: v for k, v in os.environ.items() if not k.startswith("CT_WISDOM_")}
            env.update(DOCKER_AGENT_DATA_DIR=e.root, PATH="/nonexistent")
            env.update(extra_env or {})
            return subprocess.run([sys.executable, self.SCRIPT], input=stdin.encode(),
                                  capture_output=True, env=env, timeout=60)
        finally:
            e.cleanup()

    def test_garbage_stdin_exits_zero_silently(self):
        for stdin in ("", "not json", "[1,2]", '{"hook_event_name": "nope"}', "{"):
            proc = self.run_proc(stdin)
            self.assertEqual(proc.returncode, 0, stdin)
            self.assertEqual(proc.stdout, b"", stdin)

    def test_prompt_without_ct_exits_zero(self):
        proc = self.run_proc(json.dumps(prompt("s1", "hi")))
        self.assertEqual((proc.returncode, proc.stdout), (0, b""))

    def test_before_llm_call_without_ct_exits_zero_without_output(self):
        proc = self.run_proc(json.dumps(llm("s1")))
        self.assertEqual((proc.returncode, proc.stdout), (0, b""))


class SandboxNoOpTests(unittest.TestCase):
    def test_every_event_is_silent_inside_a_sandbox(self):
        e = Env(SANDBOX_VM_ID="vm-123")
        fake = FakeCT(recall=[fact("b")], match={"q": [fact("x")]})
        try:
            with patched(fake):
                for payload in (llm("s1"), prompt("s1", "q"), tool("s1")):
                    self.assertIsNone(da.respond(payload, dict(e.env, CT_WISDOM_VERBOSE="1")))
            self.assertEqual(fake.calls, [])
            self.assertFalse(os.path.exists(e.wdir))
        finally:
            e.cleanup()


if __name__ == "__main__":
    unittest.main()


class BriefBootstrapTests(unittest.TestCase):
    """Session start through `ct wisdom brief`: the labelled store, the
    budgets and the cache (CTI PR A, Task 4)."""

    def setUp(self):
        self.e = Env()
        self.entries = [("Run tests first", "Always run them.", "b1", "user_confirmed", "rule"),
                        ("Use the pool", "Do not open raw sockets.", "b2", None, None)]
        self.brief = ct_wisdom.Brief("repo", self.entries, "Covers: testing, networking")
        self.fake = FakeCT(recall=[fact("r1")], match={"q": [fact("live1")]}, brief=self.brief)

    def tearDown(self):
        self.e.cleanup()

    def h(self, payload):
        with patched(self.fake):
            return da.handle(payload, self.e.env)

    def test_old_three_item_store_loads_unlabeled(self):
        store = da.new_store("s1")
        for key in ("boot_source", "boot_index", "brief_scope_none"):
            del store[key]
        store["boot_entries"] = [["Old title", "Old text", "old1"]]
        da.save_store(self.e.wdir, "s1", store)
        out = self.h(llm("s1"))
        block = updated_messages(out)[2]["content"]
        self.assertIn("<!-- ct-fact:old1 --> (provenance: unlabeled)", block)
        self.assertEqual(self.e.store("s1")["state"], "on")
        self.assertEqual([c for c in self.fake.calls if c[0] in ("brief", "recall")], [])

    def test_ups_unknown_brief_skips_prefetch(self):
        self.h(prompt("s1", "q"))
        kinds = [c[0] for c in self.fake.calls]
        self.assertNotIn("brief_probe", kinds)
        self.assertNotIn("brief", kinds)
        self.assertNotIn("recall", kinds)
        self.assertEqual(self.e.store("s1")["boot_attempts"], 0)
        self.assertEqual(self.fake.queries("match"), ["q"])

    def test_ups_scope_none_sets_flag_no_recall(self):
        self.fake.brief = ct_wisdom.Brief("none", [], "")
        prime_brief(self.e, True)
        self.h(prompt("s1", "q"))
        store = self.e.store("s1")
        self.assertTrue(store["brief_scope_none"])
        self.assertIsNone(store["boot_entries"])
        self.assertEqual(store["boot_attempts"], 0)
        self.assertEqual(self.fake.queries("recall"), [])
        self.assertEqual(self.fake.queries("match"), ["q"])

    def test_before_llm_call_scope_none_goes_to_recall(self):
        self.fake.brief = ct_wisdom.Brief("none", [], "")
        prime_brief(self.e, True)
        self.h(prompt("s1", "q"))
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "brief"]), 1)
        out = self.h(llm("s1"))
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "brief"]), 1)  # not again
        self.assertEqual(len(self.fake.queries("recall")), 1)
        self.assertIn("<!-- ct-fact:r1 -->", updated_messages(out)[2]["content"])
        self.assertEqual(self.e.store("s1")["boot_source"], "recall")

    def test_before_llm_call_deadline_not_started(self):
        prime_brief(self.e, True)
        real = da._clock
        da._clock = lambda: real() - 100  # the 18 s budget is long spent
        try:
            out = self.h(llm("s1"))
        finally:
            da._clock = real
        self.assertIsNone(out)
        self.assertEqual([c for c in self.fake.calls if c[0] in ("brief", "recall")], [])
        store = self.e.store("s1")
        self.assertTrue(store is None or (store["boot_attempts"] == 0 and store["state"] == "pending"))

    def test_rerender_byte_identical_with_labels_and_index(self):
        prime_brief(self.e, True)
        first = updated_messages(self.h(llm("s1")))[2]["content"]
        self.assertIn("<!-- ct-fact:b1 --> (provenance: user_confirmed) (kind: rule)", first)
        self.assertIn("<!-- ct-fact:b2 --> (provenance: unlabeled)", first)
        self.assertTrue(first.endswith("Covers: testing, networking"))
        store = self.e.store("s1")
        self.assertEqual(store["bootstrap_block"], first)
        self.assertEqual(store["boot_source"], "brief")
        again = updated_messages(self.h(llm("s1", iteration=2)))[2]["content"]
        self.assertEqual(again, first)
        self.assertEqual(da.render_bootstrap([list(e[:3]) + [e[3] or "", e[4] or ""] for e in self.entries],
                                             set(), "Covers: testing, networking", "brief"), first)

    def test_all_excluded_renders_nothing_not_the_index(self):
        self.assertEqual(da.render_bootstrap([["T", "x", "b1", "", ""]], {"b1"}, "idx", "brief"), "")

    def test_brief_ids_excluded_from_first_match(self):
        prime_brief(self.e, True)
        self.h(prompt("s1", "q"))
        match = [c for c in self.fake.calls if c[0] == "match"][0]
        self.assertEqual(sorted(match[3]), ["b1", "b2"])
        store = self.e.store("s1")
        self.assertEqual(store["boot_source"], "brief")
        self.assertEqual(store["boot_entries"][0], ["Run tests first", "Always run them.", "b1",
                                                    "user_confirmed", "rule"])
        self.assertEqual(store["boot_entries"][1][3:], ["", ""])
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "brief"]), 1)
        self.h(llm("s1"))
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "brief"]), 1)  # cached, not refetched

    def test_learned_brief_capability_is_persisted_once(self):
        self.h(llm("s1"))
        self.assertTrue(da.read_ct_cache(self.e.wdir, self.e.env)["brief"])
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "brief_probe"]), 1)

    def test_spawn_failure_after_a_learned_probe_does_not_recreate_the_cache(self):
        # The probe answers, then `ct wisdom brief` fails to start: the spawn
        # handler drops ct.json, and nothing may write it back (the next
        # find_ct would return the binary that failed instead of rediscovering).
        self.fake = FakeCT(recall=[fact("r1")], brief=self.brief, brief_fail="spawn")
        self.h(llm("s1"))
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "brief_probe"]), 1)
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "brief"]), 1)
        self.assertFalse(os.path.exists(da._ct_cache_path(self.e.wdir)))

    def test_first_prompt_keeps_brief_entries_the_block_omits_eligible(self):
        # The brief block stops at the first statement that does not fit, so
        # b3 never reaches the model; the first prompt's live match must still
        # be able to deliver it.
        big = ("Big rule", "x" * 3000, "b3", "user_stated", "rule")
        self.fake.brief = ct_wisdom.Brief("repo", self.entries + [big], "Covers: x")
        self.fake.match = {"q": [fact("b3")]}
        prime_brief(self.e, True)
        self.h(prompt("s1", "q"))
        store = self.e.store("s1")
        self.assertEqual([e[2] for e in store["boot_entries"]], ["b1", "b2", "b3"])
        self.assertEqual(self.fake.calls[-1][3][:2], ["b1", "b2"])  # match excluded the carried ids
        self.assertNotIn("b3", self.fake.calls[-1][3])
        self.assertIsNotNone(store["pending_live"], "b3 was treated as delivered")
        self.assertEqual([e["id"] for e in store["pending_live"]["result"]["entries"]], ["b3"])

    def test_flag_learned_from_a_replaced_binary_is_not_stored(self):
        # ct is upgraded in place while the old binary answers the probe.
        self.addCleanup(lambda: open(FAKE_CT, "w").close())

        def probe(path):
            with open(FAKE_CT, "a", encoding="utf-8") as handle:
                handle.write("# upgraded in place\n")
            return False

        self.fake.has_brief_capability = probe
        self.h(llm("s1"))
        cached = da.read_ct_cache(self.e.wdir, self.e.env)
        self.assertTrue(cached is None or cached["brief"] is None, cached)

    def test_known_brief_capability_does_not_rewrite_cache(self):
        # A spawn failure removes ct.json; with the capability already known
        # nothing may write it back (an unconditional write would resurrect
        # {brief: True}).
        prime_brief(self.e, brief=True)
        path = da._ct_cache_path(self.e.wdir)
        self.assertTrue(os.path.exists(path))
        self.fake = FakeCT(recall=[fact("r1")], brief=self.brief, brief_fail="spawn")
        self.h(llm("s1"))
        self.assertFalse(os.path.exists(path))

    def test_cache_merge_keeps_the_old_timestamp(self):
        da.write_ct_cache(self.e.wdir, self.e.env, FAKE_CT, capable=True)
        path = da._ct_cache_path(self.e.wdir)
        with open(path, encoding="utf-8") as handle:
            record = json.load(handle)
        old_at = time.time() - 100
        record["at"] = old_at
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(record, handle)
        da.write_ct_cache(self.e.wdir, self.e.env, FAKE_CT, brief=True)
        with open(path, encoding="utf-8") as handle:
            merged = json.load(handle)
        self.assertEqual(merged["at"], old_at)
        self.assertIs(merged["capable"], True)
        self.assertIs(merged["brief"], True)
