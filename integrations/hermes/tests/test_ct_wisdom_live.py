#!/usr/bin/env python3
"""Tests for ct_wisdom_live.py — relevance-timed mid-session delivery.

Behavior tests patch `ct_wisdom_live.subprocess.run` (same pattern as
test_ct_wisdom.SubprocessPatchMixin) so they run on every OS.

Run: python3 -m unittest tests.test_ct_wisdom_live -v
"""

from __future__ import annotations

import io
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))

import ct_ledger  # noqa: E402
import ct_wisdom  # noqa: E402
import ct_wisdom_live  # noqa: E402

# A path that is absolute on the RUNNING platform: on Windows, Python 3.13's
# ntpath.isabs rejects drive-less rooted paths like "/fake/ct" (no drive), so
# root_cwd_ok would correctly refuse it and every flag-form test would
# downgrade to the positional fallback. "C:\\fake\\ct" is Windows-valid and
# POSIX tests never see it.
CT = "C:\\fake\\ct" if os.name == "nt" else "/fake/ct"


def _item(fid, title="T", text="x", supersedes=None, provenance="user_stated"):
    return {"id": fid, "title": title, "text": text, "score": 0.9,
            "supersedes": supersedes or [], "provenance": provenance}


class RunPatch:
    def _patch_run(self, handler):
        orig = ct_wisdom_live.subprocess.run
        ct_wisdom_live.subprocess.run = handler
        self.addCleanup(setattr, ct_wisdom_live.subprocess, "run", orig)

    def _ok(self, payload, seen=None):
        def handler(cmd, *a, **k):
            if seen is not None:
                seen.append((cmd, k))
            return subprocess.CompletedProcess(cmd, 0, json.dumps(payload).encode(), b"")
        return handler


class TestCapability(unittest.TestCase, RunPatch):
    def setUp(self):
        ct_wisdom_live.reset_capability_cache()
        self.addCleanup(ct_wisdom_live.reset_capability_cache)

    def test_exit_zero_is_capable_and_memoized(self):
        calls = []

        def handler(cmd, *a, **k):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, b"usage", b"")

        self._patch_run(handler)
        self.assertTrue(ct_wisdom_live.has_match_capability(CT))
        self.assertTrue(ct_wisdom_live.has_match_capability(CT))
        self.assertEqual(calls, [[CT, "wisdom", "match", "--help"]])

    def test_nonzero_is_incapable_and_memoized(self):
        self._patch_run(lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 2, b"", b"no"))
        self.assertFalse(ct_wisdom_live.has_match_capability(CT))
        self._patch_run(lambda cmd, *a, **k: self.fail("must be memoized"))
        self.assertFalse(ct_wisdom_live.has_match_capability(CT))

    def test_timeout_is_none_not_memoized(self):
        def boom(cmd, *a, **k):
            raise subprocess.TimeoutExpired(cmd, 3)

        self._patch_run(boom)
        self.assertIsNone(ct_wisdom_live.has_match_capability(CT))
        self._patch_run(lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 0, b"", b""))
        self.assertTrue(ct_wisdom_live.has_match_capability(CT))


class TestMatchWisdom(unittest.TestCase, RunPatch):
    def test_argv_and_subprocess_contract(self):
        seen = []
        self._patch_run(self._ok({"entries": [], "corrections": []}, seen))
        ct_wisdom_live.match_wisdom(CT, "-weird query", 2, ["-a1", "b2"])
        cmd, kwargs = seen[0]
        self.assertEqual(
            cmd,
            [CT, "wisdom", "match", "--json", "--max", "2",
             "--exclude=-a1", "--exclude=b2", "--", "-weird query"],
        )
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertTrue(kwargs["capture_output"])
        self.assertEqual(kwargs["timeout"], ct_wisdom_live.LIVE_TIMEOUT)
        self.assertEqual(kwargs["cwd"], os.path.expanduser("~"))
        self.assertNotIn("shell", kwargs)

    def test_success_normalizes_items(self):
        self._patch_run(self._ok({
            "entries": [_item("e1"), {"id": "bad id"}, "junk",
                        {"id": "e2", "title": 5, "supersedes": ["ok", "bad id"],
                         "provenance": " "}],
            "corrections": [_item("c1", supersedes=["e0"])],
        }))
        result, cls, _sent = ct_wisdom_live.match_wisdom(CT, "q", 2, [])
        self.assertIsNone(cls)
        self.assertEqual([i["id"] for i in result["entries"]], ["e1", "e2"])
        self.assertEqual(result["entries"][1],
                         {"id": "e2", "title": "", "text": "", "supersedes": ["ok"],
                          "provenance": None, "kind": None})
        self.assertEqual(result["corrections"][0]["supersedes"], ["e0"])

    def test_missing_lists_default_empty(self):
        self._patch_run(self._ok({"schema": 1}))
        result, cls, _sent = ct_wisdom_live.match_wisdom(CT, "q", 2, [])
        self.assertEqual(result, {"entries": [], "corrections": []})
        self.assertIsNone(cls)

    def test_failure_classes(self):
        def timeout(cmd, *a, **k):
            raise subprocess.TimeoutExpired(cmd, 3)

        def spawn(cmd, *a, **k):
            raise OSError("gone")

        cases = [
            (timeout, "timeout"),
            (spawn, "spawn"),
            (lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 1, b"", b""), "exit"),
            (lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 0, b"not json", b""), "parse_error"),
            (lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 0, b"[]", b""), "parse_error"),
            (lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 0, b'{"entries": {}}', b""), "parse_error"),
        ]
        for handler, expected in cases:
            self._patch_run(handler)
            result, cls, _sent = ct_wisdom_live.match_wisdom(CT, "q", 2, [])
            self.assertIsNone(result)
            self.assertEqual(cls, expected)


# ---------------------------------------------------------------------------
# Task 7: target-flag probe memo, match_wisdom kind/cwd
# ---------------------------------------------------------------------------

CLAP_FLAGS = "      --path <PATH>\n      --command <COMMAND>\n      --pattern <PATTERN>\n"


class TestTargetFlags(unittest.TestCase, RunPatch):
    def setUp(self):
        ct_wisdom_live.reset_capability_cache()
        self.addCleanup(ct_wisdom_live.reset_capability_cache)

    def test_probe_with_flags_memoizes_capability_and_targets(self):
        calls = []

        def handler(cmd, *a, **k):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, CLAP_FLAGS.encode(), b"")

        self._patch_run(handler)
        self.assertTrue(ct_wisdom_live.has_match_capability(CT))
        self.assertEqual(calls, [[CT, "wisdom", "match", "--help"]])
        # One probe run fills both memos.
        self.assertIs(ct_wisdom_live._targets.get(CT), True)
        self.assertIs(ct_wisdom_live._capability.get(CT), True)
        # has_target_flags reads memo only: no extra probe, returns True.
        self.assertTrue(ct_wisdom_live.has_target_flags(CT))
        self.assertEqual(calls, [[CT, "wisdom", "match", "--help"]])

    def test_nonzero_help_with_flags_gates_targets_false(self):
        # A non-zero --help that still prints the flags must not memoize
        # targets True; the returncode gate at the memo line pins it False.
        # Falsifiable: reverting to `_targets = flags` fails the last assert.
        self._patch_run(lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 2, CLAP_FLAGS.encode(), b""))
        self.assertFalse(ct_wisdom_live.has_match_capability(CT))
        self.assertIs(ct_wisdom_live._targets.get(CT), False)
        # Public surface: distinguish a probed False from the not-probed None.
        self.assertIs(ct_wisdom_live.has_target_flags(CT), False)

    def test_help_without_flags_memoizes_false(self):
        self._patch_run(lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 0, b"usage", b""))
        self.assertTrue(ct_wisdom_live.has_match_capability(CT))
        self.assertIs(ct_wisdom_live._targets.get(CT), False)

    def test_prefix_only_flags_are_not_targets(self):
        text = "--path-prefix <P>\n--command-line <C>\n--pattern-file <F>\n"
        self._patch_run(lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 0, text.encode(), b""))
        self.assertTrue(ct_wisdom_live.has_match_capability(CT))
        self.assertIs(ct_wisdom_live._targets.get(CT), False)

    def test_crlf_clap_text_still_has_flags(self):
        self._patch_run(lambda cmd, *a, **k: subprocess.CompletedProcess(
            cmd, 0, CLAP_FLAGS.replace("\n", "\r\n").encode(), b""))
        self.assertTrue(ct_wisdom_live.has_match_capability(CT))
        self.assertIs(ct_wisdom_live._targets.get(CT), True)

    def test_timeout_and_oserror_memoize_neither_dict(self):
        def timeout(cmd, *a, **k):
            raise subprocess.TimeoutExpired(cmd, 3)

        def spawn(cmd, *a, **k):
            raise OSError("gone")

        for handler in (timeout, spawn):
            self._patch_run(handler)
            self.assertIsNone(ct_wisdom_live.has_match_capability(CT))
            self.assertNotIn(CT, ct_wisdom_live._capability)
            self.assertNotIn(CT, ct_wisdom_live._targets)

    def test_ct_warm_style_bool_read_still_works(self):
        self._patch_run(lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 0, CLAP_FLAGS.encode(), b""))
        ct_wisdom_live.has_match_capability(CT)
        self.assertTrue(ct_wisdom_live._capability.get(CT) is True)

    def test_has_target_flags_is_memo_read_only(self):
        self.assertIsNone(ct_wisdom_live.has_target_flags(CT))
        ct_wisdom_live._capability[CT] = True
        self.assertIsNone(ct_wisdom_live.has_target_flags(CT))

        def no_spawn(cmd, *a, **k):
            self.fail("has_target_flags must never spawn")

        self._patch_run(no_spawn)
        ct_wisdom_live._targets[CT] = True
        self.assertTrue(ct_wisdom_live.has_target_flags(CT))
        ct_wisdom_live._targets[CT] = False
        self.assertFalse(ct_wisdom_live.has_target_flags(CT))

    def test_reset_capability_cache_clears_targets(self):
        ct_wisdom_live._capability[CT] = True
        ct_wisdom_live._targets[CT] = True
        ct_wisdom_live.reset_capability_cache()
        self.assertEqual(ct_wisdom_live._capability, {})
        self.assertEqual(ct_wisdom_live._targets, {})

    def test_settle_flag_exit_none_pops_all_three_memos(self):
        # Was test_forget_targets_pops_both: the `None` answer does what
        # forget_targets did, and drops the mark too (spec 2026-12-01 D1/D2).
        ct_wisdom_live._capability[CT] = True
        ct_wisdom_live._targets[CT] = True
        ct_wisdom_live._targets_failed[CT] = 1.0
        ct_wisdom_live.settle_flag_exit(CT, None)
        self.assertNotIn(CT, ct_wisdom_live._capability)
        self.assertNotIn(CT, ct_wisdom_live._targets)
        self.assertNotIn(CT, ct_wisdom_live._targets_failed)
        ct_wisdom_live.settle_flag_exit(CT, None)  # idempotent

    def test_help_has_target_flags_regex(self):
        f = ct_wisdom_live._help_has_target_flags
        self.assertTrue(f(CLAP_FLAGS))
        self.assertTrue(f(CLAP_FLAGS.replace("\n", "\r\n")))
        self.assertTrue(f("--path=X\n--command=Y\n--pattern=Z\n"))
        self.assertFalse(f("      --path <PATH>\n      --command <COMMAND>\n"))
        self.assertFalse(f("--path-prefix <P>\n--command-line <C>\n--pattern-file <F>\n"))
        self.assertFalse(f(""))


class TestFlagFailureMark(unittest.TestCase, RunPatch):
    """Spec 2026-12-01 D1/D2, Testing item 1: the flag-failure mark, its TTL
    expiry, `probe_match_help` and `settle_flag_exit`, with an injected
    `clock`."""

    T0 = 1000.0

    def setUp(self):
        ct_wisdom_live.reset_capability_cache()
        self.addCleanup(ct_wisdom_live.reset_capability_cache)
        self.spawns = []

    def _fail_on_spawn(self):
        def no_spawn(cmd, *a, **k):
            self.fail("must not spawn: %r" % (cmd,))
        self._patch_run(no_spawn)

    def _count_spawns(self, stdout=CLAP_FLAGS, returncode=0):
        def handler(cmd, *a, **k):
            self.spawns.append(cmd)
            return subprocess.CompletedProcess(cmd, returncode, stdout.encode(), b"")
        self._patch_run(handler)

    def _marked(self, t0=None):
        t0 = self.T0 if t0 is None else t0
        ct_wisdom_live._capability[CT] = True
        ct_wisdom_live._targets[CT] = True
        ct_wisdom_live.mark_targets_failed(CT, clock=lambda: t0)

    def test_mark_turns_flags_off_and_keeps_capability_true(self):
        self._marked()
        self.assertIs(ct_wisdom_live.has_target_flags(CT, clock=lambda: self.T0), False)
        self.assertIs(ct_wisdom_live._capability[CT], True)

    def test_before_ttl_stays_off_and_does_not_reprobe(self):
        self._marked()
        self._fail_on_spawn()
        before = lambda: self.T0 + ct_wisdom_live.TARGETS_FAIL_TTL - 1
        self.assertIs(ct_wisdom_live.has_target_flags(CT, clock=before), False)
        self.assertIs(ct_wisdom_live.has_match_capability(CT, clock=before), True)

    def test_at_ttl_reader_says_none_and_writes_nothing(self):
        self._marked()
        self._fail_on_spawn()
        at = lambda: self.T0 + ct_wisdom_live.TARGETS_FAIL_TTL
        self.assertIsNone(ct_wisdom_live.has_target_flags(CT, clock=at))
        self.assertIn(CT, ct_wisdom_live._capability)
        self.assertIn(CT, ct_wisdom_live._targets)
        self.assertIn(CT, ct_wisdom_live._targets_failed)

    def test_at_ttl_has_match_capability_drops_and_spawns_once_in_the_same_call(self):
        self._marked()
        at = lambda: self.T0 + ct_wisdom_live.TARGETS_FAIL_TTL
        self._count_spawns()
        self.assertIs(ct_wisdom_live.has_match_capability(CT, clock=at), True)
        self.assertEqual(self.spawns, [[CT, "wisdom", "match", "--help"]])
        self.assertNotIn(CT, ct_wisdom_live._targets_failed, "fresh answer, no mark")
        self.assertIs(ct_wisdom_live._targets[CT], True, "the probe's own answer")
        self.assertIs(ct_wisdom_live.has_match_capability(CT, clock=at), True)
        self.assertEqual(len(self.spawns), 1, "the fresh answer is memoized")

    def test_query_after_the_ttl_is_cold_and_takes_the_probe_slot(self):
        """PR #118 T3 M1: once the mark has expired the next query re-probes,
        so it is COLD: it takes the one cold-probe slot and, being cold,
        records no budget failure when its wait runs out."""
        import ct_wisdom_activity_delivery as dlv

        orig_path = ct_wisdom._accepted_ct_path
        self.addCleanup(setattr, ct_wisdom, "_accepted_ct_path", orig_path)
        self.addCleanup(dlv._release_probe)
        dlv._release_probe()
        ct_wisdom._accepted_ct_path = CT
        self._marked()
        before = lambda: self.T0 + ct_wisdom_live.TARGETS_FAIL_TTL - 1
        after = lambda: self.T0 + ct_wisdom_live.TARGETS_FAIL_TTL
        self.assertTrue(dlv._ct_warm(clock=before), "a live mark keeps the query warm")
        self.assertFalse(dlv._ct_warm(clock=after), "an expired mark makes it cold")
        self.assertIs(ct_wisdom_live._capability[CT], True, "the check reads only")
        self.assertTrue(dlv._take_probe(), "the cold query takes the slot")
        self.assertFalse(dlv._take_probe(), "a second cold query is refused")
        p = dlv._Prefetch("s", "r", "read_file", mock.Mock(key="k", query="q"), [], False)
        with mock.patch.object(dlv, "_record_breaker") as record:
            self.assertTrue(dlv._budget_ran_out(p))
        record.assert_called_once_with(None)

    def test_mark_holds_capability_when_empty(self):
        ct_wisdom_live.mark_targets_failed(CT, clock=lambda: self.T0)
        self.assertIs(ct_wisdom_live._capability[CT], True)
        self._fail_on_spawn()
        self.assertIs(ct_wisdom_live.has_match_capability(CT, clock=lambda: self.T0), True)
        self.assertIs(ct_wisdom_live.has_target_flags(CT, clock=lambda: self.T0), False)

    def test_mark_leaves_a_preset_capability_alone(self):
        ct_wisdom_live._capability[CT] = False
        ct_wisdom_live.mark_targets_failed(CT, clock=lambda: self.T0)
        self.assertIs(ct_wisdom_live._capability[CT], False)
        self._fail_on_spawn()
        self.assertIs(ct_wisdom_live.has_match_capability(CT, clock=lambda: self.T0), False)
        self.assertIs(ct_wisdom_live.has_target_flags(CT, clock=lambda: self.T0), False)

    def test_a_probe_already_running_cannot_erase_a_newer_mark(self):
        started, release = threading.Event(), threading.Event()

        def blocked(cmd, *a, **k):
            started.set()
            if not release.wait(10):
                raise AssertionError("the release wait timed out")
            return subprocess.CompletedProcess(cmd, 0, CLAP_FLAGS.encode(), b"")

        self._patch_run(blocked)
        self.addCleanup(release.set)
        out = []
        b = threading.Thread(target=lambda: out.append(ct_wisdom_live.has_match_capability(CT)))
        b.start()
        # Join the worker before the subprocess patch restores (cleanups run
        # LIFO: `release.set` first, then this join, then the patch stop).
        self.addCleanup(b.join, 5)
        self.assertTrue(started.wait(5), "thread B never reached the spawn")
        ct_wisdom_live.mark_targets_failed(CT)
        release.set()
        b.join(5)
        self.assertFalse(b.is_alive())
        self.assertIs(ct_wisdom_live._targets[CT], False)
        self.assertTrue(ct_wisdom_live.targets_failed(CT))
        self.assertIs(ct_wisdom_live.has_target_flags(CT), False)
        self.assertEqual(out, [True])

    def test_targets_failed_window_and_read_only(self):
        self._marked()
        ttl = ct_wisdom_live.TARGETS_FAIL_TTL
        self.assertTrue(ct_wisdom_live.targets_failed(CT, clock=lambda: self.T0 + ttl - 1))
        self.assertFalse(ct_wisdom_live.targets_failed(CT, clock=lambda: self.T0 + ttl))
        self.assertIn(CT, ct_wisdom_live._targets_failed, "a read never forgets")
        self.assertIs(ct_wisdom_live._targets[CT], False)
        self.assertFalse(ct_wisdom_live.targets_failed("/other/ct"))

    def test_settle_true_true_marks(self):
        ct_wisdom_live.settle_flag_exit(CT, (True, True), clock=lambda: self.T0)
        self.assertIs(ct_wisdom_live._capability[CT], True)
        self.assertIs(ct_wisdom_live.has_target_flags(CT, clock=lambda: self.T0), False)
        self.assertTrue(ct_wisdom_live.targets_failed(CT, clock=lambda: self.T0))

    def test_settle_true_false_is_no_flags_and_no_mark(self):
        ct_wisdom_live.settle_flag_exit(CT, (True, False), clock=lambda: self.T0)
        self.assertIs(ct_wisdom_live._capability[CT], True)
        self.assertIs(ct_wisdom_live._targets[CT], False)
        self.assertNotIn(CT, ct_wisdom_live._targets_failed)

    def test_settle_false_false_is_not_capable_without_a_spawn(self):
        ct_wisdom_live.settle_flag_exit(CT, (False, False), clock=lambda: self.T0)
        self.assertIs(ct_wisdom_live._capability[CT], False)
        self.assertNotIn(CT, ct_wisdom_live._targets_failed)
        self._fail_on_spawn()
        self.assertIs(ct_wisdom_live.has_match_capability(CT), False)

    def test_settle_none_forgets_and_the_next_call_spawns_once(self):
        self._marked()
        ct_wisdom_live.settle_flag_exit(CT, None)
        for memo in (ct_wisdom_live._capability, ct_wisdom_live._targets,
                     ct_wisdom_live._targets_failed):
            self.assertNotIn(CT, memo)
        self._count_spawns()
        self.assertIs(ct_wisdom_live.has_match_capability(CT), True)
        self.assertIs(ct_wisdom_live.has_match_capability(CT), True)
        self.assertEqual(len(self.spawns), 1)

    def test_settle_replaces_the_provisional_mark(self):
        t1 = self.T0 + 50
        self._marked()
        ct_wisdom_live.settle_flag_exit(CT, (True, True), clock=lambda: t1)
        self.assertEqual(ct_wisdom_live._targets_failed[CT], t1, "settle stamps its own mark")
        ct_wisdom_live.settle_flag_exit(CT, (True, False), clock=lambda: t1)
        self.assertNotIn(CT, ct_wisdom_live._targets_failed, "a no-flags answer drops the mark")
        self.assertIs(ct_wisdom_live._targets[CT], False)

    def test_probe_match_help_answers_and_writes_no_memo(self):
        self._count_spawns()
        self.assertEqual(ct_wisdom_live.probe_match_help(CT), (True, True))
        self._count_spawns(stdout="usage")
        self.assertEqual(ct_wisdom_live.probe_match_help(CT), (True, False))
        self._count_spawns(returncode=2)
        self.assertEqual(ct_wisdom_live.probe_match_help(CT), (False, False),
                         "a non-zero --help never reports flags")

        def timeout(cmd, *a, **k):
            raise subprocess.TimeoutExpired(cmd, 3)

        self._patch_run(timeout)
        self.assertIsNone(ct_wisdom_live.probe_match_help(CT))
        for memo in (ct_wisdom_live._capability, ct_wisdom_live._targets,
                     ct_wisdom_live._targets_failed):
            self.assertEqual(memo, {})

    def test_reset_capability_cache_clears_the_mark(self):
        self._marked()
        ct_wisdom_live.reset_capability_cache()
        self.assertEqual(ct_wisdom_live._targets_failed, {})
        self.assertEqual(ct_wisdom_live._capability, {})

    def test_forget_targets_no_longer_exists(self):
        self.assertFalse(hasattr(ct_wisdom_live, "forget_targets"))


class TestMatchKindCwd(unittest.TestCase, RunPatch):
    def setUp(self):
        # F7: a developer shell with a relative/empty CURATED_BRAIN_DB (or
        # the other brain path vars) would downgrade kind="path" to the
        # positional form for an unrelated reason — unset the three
        # BRAIN_PATH_VARS for every test in the class, restoring prior
        # presence/value afterwards.
        saved_brain_vars = {name: os.environ.get(name)
                            for name in ct_wisdom.BRAIN_PATH_VARS}
        for name in ct_wisdom.BRAIN_PATH_VARS:
            os.environ.pop(name, None)

        def restore_brain_vars():
            for name, value in saved_brain_vars.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
        self.addCleanup(restore_brain_vars)

        self.home = os.path.expanduser("~")
        self.root = os.path.realpath(self._mkdtemp("ct-live-kind-"))
        self.fancy = os.path.realpath(os.path.join(self._mkdtemp("ct-live kind-"), "répertoire"))
        os.makedirs(self.fancy)

    def _mkdtemp(self, prefix, **kwargs):
        # F6: every temp dir registers its cleanup immediately.
        d = tempfile.mkdtemp(prefix=prefix, **kwargs)
        self.addCleanup(shutil.rmtree, d, True)
        return d

    def _vanishing_root(self, tag, with_ct=False):
        """(root, fake_ct | None) inside a managed parent: cleanup removes
        them even when the test removes `root` itself or fails first."""
        parent = self._mkdtemp("ct-live-%s-parent-" % tag)
        root = os.path.realpath(tempfile.mkdtemp(prefix="ct-live-%s-" % tag, dir=parent))
        fake_ct = None
        if with_ct:
            ct_dir = os.path.realpath(tempfile.mkdtemp(prefix="ct-live-%s-ct-" % tag, dir=parent))
            fake_ct = os.path.join(ct_dir, "ctbin")
            with open(fake_ct, "w") as handle:
                handle.write("#!/bin/sh\n")
        return root, fake_ct

    def _seen(self):
        seen = []
        self._patch_run(self._ok({"entries": [], "corrections": []}, seen))
        return seen

    def test_kind_path_runs_in_safe_root(self):
        seen = self._seen()
        result, cls, _sent = ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="path", cwd=self.root)
        self.assertIsNone(cls)
        self.assertEqual(result, {"entries": [], "corrections": []})
        cmd, kwargs = seen[0]
        self.assertTrue(cmd[-1] == "--path=q" and "--" not in cmd)
        self.assertEqual(kwargs["cwd"], self.root)

    def test_kind_command_runs_at_home(self):
        seen = self._seen()
        ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="command", cwd=self.root)
        cmd, kwargs = seen[0]
        self.assertTrue(cmd[-1] == "--command=q" and "--" not in cmd)
        self.assertEqual(kwargs["cwd"], self.home)

    def test_kind_pattern_runs_at_home(self):
        seen = self._seen()
        ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="pattern")
        cmd, kwargs = seen[0]
        self.assertTrue(cmd[-1] == "--pattern=q" and "--" not in cmd)
        self.assertEqual(kwargs["cwd"], self.home)

    def test_unsafe_path_kind_downgrades_to_positional_home(self):
        unsafe = [None, "relative/dir", os.path.join(self.root, "gone")]
        envs = [{}, {"CURATED_BRAIN_DB": ""}]
        for cwd in unsafe:
            for env in envs:
                seen = self._seen()
                with mock.patch.dict(os.environ, env):
                    ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="path", cwd=cwd)
                cmd, kwargs = seen[0]
                self.assertEqual(cmd[-2:], ["--", "q"], cwd)
                self.assertEqual(kwargs["cwd"], self.home)

    def test_safe_root_empty_brain_db_downgrades_but_clean_env_keeps_flags(self):
        # F8: force the brain check to matter — a SAFE root with an EMPTY
        # CURATED_BRAIN_DB must downgrade to the home `-- q` positional
        # form, and the SAME root with no brain override must keep the
        # flag form (so the assertions fail if the matcher ignored
        # CURATED_BRAIN_DB).
        seen = self._seen()
        with mock.patch.dict(os.environ, {"CURATED_BRAIN_DB": ""}):
            ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="path", cwd=self.root)
        cmd, kwargs = seen[0]
        self.assertEqual(cmd[-2:], ["--", "q"])
        self.assertEqual(kwargs["cwd"], self.home)
        seen = self._seen()
        ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="path", cwd=self.root)
        cmd, kwargs = seen[0]
        self.assertEqual(cmd[-1], "--path=q")
        self.assertNotIn("--", cmd)
        self.assertEqual(kwargs["cwd"], self.root)

    def test_relative_ct_downgrades(self):
        seen = self._seen()
        ct_wisdom_live.match_wisdom("ct", "q", 2, [], kind="path", cwd=self.root)
        cmd, kwargs = seen[0]
        self.assertEqual(cmd[-2:], ["--", "q"])
        self.assertEqual(kwargs["cwd"], self.home)

    def test_flag_value_keeps_dash_text(self):
        seen = self._seen()
        ct_wisdom_live.match_wisdom(CT, "-weird", 2, [], kind="path", cwd=self.root)
        self.assertEqual(seen[0][0][-1], "--path=-weird")

    def test_root_with_space_and_accent(self):
        seen = self._seen()
        ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="path", cwd=self.fancy)
        cmd, kwargs = seen[0]
        self.assertEqual(cmd[-1], "--path=q")
        self.assertNotIn("--", cmd)
        self.assertNotIn(self.fancy, cmd)
        self.assertNotIn("répertoire", cmd)
        self.assertEqual(kwargs["cwd"], self.fancy)

    def test_removed_root_is_cwd_gone_when_ct_is_a_file(self):
        # F6: the removed root and the ctbin dir live inside a MANAGED
        # parent, so cleanup still removes them even if the mock never
        # fires.
        root, fake_ct = self._vanishing_root("gone", with_ct=True)
        seen = []

        def handler(cmd, *a, **k):
            seen.append((cmd, k))
            shutil.rmtree(root)
            raise OSError("cwd vanished")

        self._patch_run(handler)
        result, cls, _sent = ct_wisdom_live.match_wisdom(fake_ct, "q", 2, [], kind="path", cwd=root)
        self.assertIsNone(result)
        self.assertEqual(cls, "cwd_gone")

    def test_removed_root_with_missing_ct_is_spawn(self):
        root, _ = self._vanishing_root("gone2")

        def handler(cmd, *a, **k):
            shutil.rmtree(root)
            raise OSError("gone")

        self._patch_run(handler)
        result, cls, _sent = ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="path", cwd=root)
        self.assertIsNone(result)
        self.assertEqual(cls, "spawn")

    def test_downgraded_oserror_is_spawn(self):
        self._patch_run(lambda cmd, *a, **k: (_ for _ in ()).throw(OSError("gone")))
        result, cls, _sent = ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="command", cwd=self.root)
        self.assertIsNone(result)
        self.assertEqual(cls, "spawn")

    def test_match_wisdom_reports_sent_flag_form(self):
        # Truth table for the third tuple element: which argv form the
        # child was actually sent (spec 104 Task 3).
        self._patch_run(self._ok({"entries": [], "corrections": []}))
        # safe root: --path= sent
        _, _, sent = ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="path", cwd=self.root)
        self.assertTrue(sent)
        # unsafe root: positional fallback sent
        _, _, sent = ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="path", cwd="relative/nope")
        self.assertFalse(sent)
        # no kind: positional form
        _, _, sent = ct_wisdom_live.match_wisdom(CT, "q", 2, [])
        self.assertFalse(sent)
        # non-path kinds: flag form unconditionally
        self.assertTrue(ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="command", cwd=self.root)[2])
        self.assertTrue(ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="pattern")[2])
        # failure paths carry the report too (r2 review 1+2): an exit of a
        # flag call still reports the form it sent.
        self._patch_run(lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 2, b"", b""))
        _, cls, sent = ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="path", cwd=self.root)
        self.assertEqual(cls, "exit")
        self.assertTrue(sent)
        # vanishing root: honest report is True (the argv carried --path=).
        # The root must exist when argv is built, so it is removed inside
        # the run handler (the cwd_gone pattern of the test above), not
        # before the call: a root already gone at argv time downgrades to
        # the positional form (root_cwd_ok requires an existing dir) and
        # honestly reports False.
        root, fake_ct = self._vanishing_root("sent", with_ct=True)

        def vanish(cmd, *a, **k):
            shutil.rmtree(root)
            raise OSError("cwd vanished")

        self._patch_run(vanish)
        _, cls, sent = ct_wisdom_live.match_wisdom(fake_ct, "q", 2, [], kind="path", cwd=root)
        self.assertEqual(cls, "cwd_gone")
        self.assertTrue(sent)

    def test_no_log_record_contains_the_root(self):
        seen = self._seen()
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        logger = logging.getLogger("ct_wisdom_live")
        old_level = logger.level
        logger.setLevel(logging.DEBUG)
        logger.addHandler(handler)
        try:
            ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="path", cwd=self.fancy)
            self._patch_run(lambda cmd, *a, **k: (_ for _ in ()).throw(OSError("gone")))
            ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="path", cwd=self.fancy)
        finally:
            logger.removeHandler(handler)
            logger.setLevel(old_level)
        self.assertNotIn(self.fancy, stream.getvalue())
        self.assertNotIn("répertoire", stream.getvalue())


class TestLabels(unittest.TestCase):
    def test_title_line_kind_before_supersedes(self):
        item = {"id": "c1", "title": "T", "provenance": "librarian_inferred", "kind": "lesson"}
        self.assertEqual(ct_wisdom_live._title_line(item, ["o1"]),
            "**T** <!-- ct-fact:c1 --> (provenance: librarian_inferred) (kind: lesson) \u2014 supersedes ct-fact:o1")

    def test_title_line_marker_first_has_kind_label(self):
        item = {"id": "c1", "title": "T", "provenance": "user_stated", "kind": "trap"}
        self.assertEqual(ct_wisdom_live._title_line(item, [], marker_first=True),
            "<!-- ct-fact:c1 --> **T** (provenance: user_stated) (kind: trap)")

    def test_normalize_item_kind_allowlist(self):
        self.assertEqual(ct_wisdom_live._normalize_item({"id": "a", "kind": "rule"})["kind"], "rule")
        self.assertIsNone(ct_wisdom_live._normalize_item({"id": "a", "kind": "fact"})["kind"])

    def test_out_of_vocab_provenance_renders_unlabeled(self):
        self.assertIn("(provenance: unlabeled)",
                      ct_wisdom_live._title_line({"id": "a", "title": "T", "provenance": "stated"}, []))


class TestBreaker(unittest.TestCase):
    def test_opens_after_n_failures_and_closes_after_pause(self):
        now = [100.0]
        b = ct_wisdom_live.Breaker(fails=3, pause=300, clock=lambda: now[0])
        b.record_failure()
        b.record_failure()
        self.assertFalse(b.is_open())
        b.record_failure()
        self.assertTrue(b.is_open())
        now[0] += 299
        self.assertTrue(b.is_open())
        now[0] += 1
        self.assertFalse(b.is_open())
        b.record_failure()
        self.assertFalse(b.is_open())  # count reset on close

    def test_success_resets_count(self):
        b = ct_wisdom_live.Breaker(fails=2, pause=10, clock=lambda: 0.0)
        b.record_failure()
        b.record_success()
        b.record_failure()
        self.assertFalse(b.is_open())


# ---------------------------------------------------------------------------
# Task 4: ledger inputs, render, pre_llm_call hook
# ---------------------------------------------------------------------------


class LiveHarness(RunPatch):
    """Patches discovery + capability + match; resets all process state."""

    def setUp(self):
        ct_wisdom_live.reset_capability_cache()
        ct_wisdom_live.reset_session_state()
        ct_ledger.LEDGER_CACHE.clear()
        orig_breaker = ct_wisdom_live._BREAKER
        ct_wisdom_live._BREAKER = ct_wisdom_live.Breaker()
        self.addCleanup(setattr, ct_wisdom_live, "_BREAKER", orig_breaker)
        self.addCleanup(ct_wisdom_live.reset_capability_cache)
        self.addCleanup(ct_wisdom_live.reset_session_state)
        self.addCleanup(ct_ledger.LEDGER_CACHE.clear)
        orig_d = ct_wisdom.discover_ct
        ct_wisdom.discover_ct = lambda env=None: (CT, None)
        self.addCleanup(setattr, ct_wisdom, "discover_ct", orig_d)
        orig_c = ct_wisdom_live.has_match_capability
        ct_wisdom_live.has_match_capability = lambda p: True
        self.addCleanup(setattr, ct_wisdom_live, "has_match_capability", orig_c)
        self.calls = []
        self.reply = ({"entries": [], "corrections": []}, None)
        orig_m = ct_wisdom_live.match_wisdom

        def fake_match(path, text, max_n, exclude, kind=None, cwd=None):
            self.calls.append({"text": text, "max_n": max_n, "exclude": list(exclude)})
            # honest report: same decision as the real match_wisdom
            sent = kind is not None and (
                kind != "path" or ct_wisdom.root_cwd_ok(cwd, path, os.environ))
            result, failure = self.reply
            return result, failure, sent

        ct_wisdom_live.match_wisdom = fake_match
        self.addCleanup(setattr, ct_wisdom_live, "match_wisdom", orig_m)
        orig_b = ct_wisdom.bootstrap_block
        self.boot = {}
        ct_wisdom.bootstrap_block = lambda sid: self.boot.get(sid)
        self.addCleanup(setattr, ct_wisdom, "bootstrap_block", orig_b)

    def hook(self, sid="s1", msg="how do I deploy?", history=None, first=False):
        return ct_wisdom_live.on_pre_llm_call(
            session_id=sid, user_message=msg,
            conversation_history=history or [], is_first_turn=first,
            task_id="t", turn_id="u", model="m", platform="cli",
        )


class TestBootstrapIds(LiveHarness, unittest.TestCase):
    def test_known_block_ids(self):
        self.boot["s1"] = "## h\n\n**A** <!-- ct-fact:b1 -->\nx"
        self.assertEqual(ct_wisdom_live.bootstrap_ids("s1", False), ["b1"])

    def test_first_turn_without_block_is_empty_and_remembered(self):
        self.assertEqual(ct_wisdom_live.bootstrap_ids("s2", True), [])
        self.assertEqual(ct_wisdom_live.bootstrap_ids("s2", False), [])

    def test_restored_session_unknown(self):
        self.assertIsNone(ct_wisdom_live.bootstrap_ids("s3", False))


class TestUserText(unittest.TestCase):
    def test_str_list_and_other(self):
        self.assertEqual(ct_wisdom_live.user_text("  hi  "), "hi")
        self.assertEqual(
            ct_wisdom_live.user_text([{"type": "text", "text": "a"}, {"type": "image"}, "b"]),
            "a\nb",
        )
        self.assertEqual(ct_wisdom_live.user_text(None), "")
        self.assertEqual(len(ct_wisdom_live.user_text("x" * 5000)), ct_wisdom_live.LIVE_QUERY_CHARS)


class TestRenderLiveBlock(unittest.TestCase):
    def test_entries_render_with_marker_and_provenance(self):
        block, ids = ct_wisdom_live.render_live_block(
            [_item("e1", "Deploy", "use make deploy")], [], set()
        )
        self.assertTrue(block.startswith(ct_wisdom_live.LIVE_HEADING + "\n\n"))
        self.assertIn("**Deploy** <!-- ct-fact:e1 --> (provenance: user_stated)\nuse make deploy", block)
        self.assertEqual(ids, ["e1"])

    def test_marker_first_layout_keeps_the_budget_and_ids(self):
        entries = [_item("e1", "Deploy", "use make deploy"), _item("e2", "Big", "z" * 3000)]
        default, ids = ct_wisdom_live.render_live_block(entries, [], set())
        first, ids_first = ct_wisdom_live.render_live_block(entries, [], set(), marker_first=True)
        self.assertEqual(ids, ids_first)
        self.assertIn("<!-- ct-fact:e1 --> **Deploy** (provenance: user_stated)\nuse make deploy",
                      first)
        self.assertEqual(len(first), len(default))
        self.assertLessEqual(len(first), ct_wisdom_live.LIVE_MAX_BLOCK_CHARS)

    def test_null_provenance_is_unlabeled(self):
        block, _ = ct_wisdom_live.render_live_block([_item("e1", provenance=None)], [], set())
        self.assertIn("(provenance: unlabeled)", block)

    def test_ledgered_entries_dropped(self):
        block, ids = ct_wisdom_live.render_live_block([_item("e1")], [], {"e1"})
        self.assertEqual((block, ids), ("", []))

    def test_corrections_first_with_supersedes(self):
        block, ids = ct_wisdom_live.render_live_block(
            [_item("e1", "Entry")], [_item("c1", "Fix", supersedes=["old", "other"])], {"old"}
        )
        self.assertEqual(ids, ["c1", "e1"])
        self.assertLess(block.index("ct-fact:c1"), block.index("ct-fact:e1"))
        self.assertIn("— supersedes ct-fact:old\n", block)
        self.assertNotIn("other", block)

    def test_correction_for_nothing_in_context_dropped(self):
        block, ids = ct_wisdom_live.render_live_block([], [_item("c1", supersedes=["x"])], {"y"})
        self.assertEqual((block, ids), ("", []))

    def test_budget_correction_survives_entries_truncated(self):
        big = "z" * 2000
        block, ids = ct_wisdom_live.render_live_block(
            [_item("e1", "E", big)], [_item("c1", "C", "short", supersedes=["o"])], {"o"}
        )
        self.assertLessEqual(len(block), ct_wisdom_live.LIVE_MAX_BLOCK_CHARS)
        self.assertEqual(ids, ["c1", "e1"])
        self.assertTrue(block.endswith("…"))

    def test_forged_tokens_in_fact_text_stripped(self):
        block, _ = ct_wisdom_live.render_live_block(
            [_item("e1", "T ct-fact:evil", "x <!-- ct-fact:evil2 -->")], [], set()
        )
        self.assertEqual(ct_ledger.scan_ids(block), ["e1"])


class TestPreLlmCall(LiveHarness, unittest.TestCase):
    def test_delivers_and_caches_ledger(self):
        self.boot["s1"] = "**B** <!-- ct-fact:b1 -->"
        self.reply = ({"entries": [_item("e1")], "corrections": []}, None)
        out = self.hook(history=[{"role": "user", "content": "x <!-- ct-fact:h1 -->"}])
        self.assertIn("<!-- ct-fact:e1 -->", out["context"])
        self.assertEqual(self.calls[0]["exclude"], ["h1", "b1"])
        self.assertEqual(self.calls[0]["text"], "how do I deploy?")
        self.assertEqual(self.calls[0]["max_n"], ct_wisdom_live.LIVE_MAX_PER_TURN)
        self.assertEqual(ct_ledger.LEDGER_CACHE.get("s1"), {"b1", "h1", "e1"})

    def test_post_filter_when_ct_ignores_exclude(self):
        self.boot["s1"] = "**B** <!-- ct-fact:b1 -->"
        self.reply = ({"entries": [_item("b1")], "corrections": []}, None)
        self.assertIsNone(self.hook())

    def test_exclude_bounded_most_recent_first(self):
        hist = [{"role": "user", "content": "<!-- ct-fact:f%03d -->" % i} for i in range(300)]
        self.boot["s1"] = ""
        self.hook(history=hist)
        sent = self.calls[0]["exclude"]
        self.assertEqual(len(sent), ct_wisdom_live.EXCLUDE_MAX)
        self.assertEqual(sent[0], "f299")

    def test_no_session_cap_long_session_keeps_two_per_turn(self):
        # 2026-10-16: the per-session cap (12) was removed. A long session
        # keeps asking for LIVE_MAX_PER_TURN and receiving fresh facts; dedup
        # (the ledger) bounds the total, the per-turn limits bound each block.
        self.boot["s1"] = ""
        history, delivered = [], []
        for turn in range(20):
            fresh = ["f%02d" % (2 * turn), "f%02d" % (2 * turn + 1)]
            self.reply = ({"entries": [_item(f) for f in fresh], "corrections": []}, None)
            out = self.hook(msg="question %d" % turn, history=list(history))
            self.assertIsNotNone(out, "turn %d" % turn)
            ids = ct_ledger.scan_ids(out["context"])
            self.assertEqual(ids, fresh, "turn %d" % turn)
            self.assertLessEqual(len(out["context"]), ct_wisdom_live.LIVE_MAX_BLOCK_CHARS)
            delivered.extend(ids)
            history.append({"role": "user", "content": "question %d\n\n%s" % (turn, out["context"])})
        self.assertEqual([c["max_n"] for c in self.calls], [ct_wisdom_live.LIVE_MAX_PER_TURN] * 20)
        self.assertEqual(len(set(delivered)), 40)

    def test_many_live_ids_in_history_still_ask_the_per_turn_max(self):
        hist = [{"role": "user", "content": "<!-- ct-fact:u%02d -->" % i} for i in range(50)]
        self.boot["s1"] = ""
        self.hook(history=hist)
        self.assertEqual(self.calls[0]["max_n"], ct_wisdom_live.LIVE_MAX_PER_TURN)

    def test_session_cap_constant_is_gone(self):
        self.assertFalse(hasattr(ct_wisdom_live, "LIVE_MAX_PER_SESSION"))

    def test_restored_session_fails_closed(self):
        out = self.hook(sid="restored", history=[{"role": "user", "content": "hi"}])
        self.assertIsNone(out)
        self.assertEqual(self.calls, [])
        self.assertIsNone(ct_ledger.LEDGER_CACHE.get("restored"))

    def test_first_turn_without_bootstrap_proceeds(self):
        self.reply = ({"entries": [_item("e1")], "corrections": []}, None)
        self.assertIsNotNone(self.hook(sid="fresh", first=True))

    def test_empty_session_id_noop(self):
        self.assertIsNone(self.hook(sid=""))
        self.assertEqual(self.calls, [])

    def test_empty_query_noop_but_ledger_cached(self):
        self.boot["s1"] = "<!-- ct-fact:b1 -->"
        self.assertIsNone(self.hook(msg="   "))
        self.assertEqual(self.calls, [])
        self.assertEqual(ct_ledger.LEDGER_CACHE.get("s1"), {"b1"})

    def test_capability_missing_noop(self):
        ct_wisdom_live.has_match_capability = lambda p: False
        self.boot["s1"] = ""
        self.assertIsNone(self.hook())
        self.assertEqual(self.calls, [])

    def test_breaker_opens_after_timeouts(self):
        self.boot["s1"] = ""
        self.reply = (None, "timeout")
        for _ in range(ct_wisdom_live.BREAKER_FAILS):
            self.assertIsNone(self.hook())
        self.assertIsNone(self.hook())
        self.assertEqual(len(self.calls), ct_wisdom_live.BREAKER_FAILS)

    def test_spawn_failure_resets_discovery_and_capability(self):
        self.boot["s1"] = ""
        self.reply = (None, "spawn")
        resets = []
        orig = ct_wisdom.reset_discovery_cache
        ct_wisdom.reset_discovery_cache = lambda: resets.append(1)
        self.addCleanup(setattr, ct_wisdom, "reset_discovery_cache", orig)
        self.assertIsNone(self.hook())
        self.assertEqual(resets, [1])

    def test_never_raises(self):
        def boom(*a, **k):
            raise RuntimeError("boom")

        ct_wisdom_live.match_wisdom = boom
        self.boot["s1"] = ""
        self.assertIsNone(self.hook())


# ---------------------------------------------------------------------------
# verbose mode (spec 2026-10-16-wisdom-verbose-mode-design.md, D8)
# ---------------------------------------------------------------------------

SECRET = "sk-live-SECRET-never-logged-9876"


class TestMatchKeepsGateAndScore(unittest.TestCase, RunPatch):
    def test_gate_and_score_kept_when_present(self):
        self._patch_run(self._ok({"schema": 1, "gate": "semantic-v1:m",
                                  "entries": [_item("e1")], "corrections": []}))
        result, _, _sent = ct_wisdom_live.match_wisdom(CT, "q", 2, [])
        self.assertEqual(result["gate"], "semantic-v1:m")
        self.assertEqual(result["entries"][0]["score"], 0.9)

    def test_render_ignores_them(self):
        plain = {"id": "e1", "title": "T", "text": "x", "supersedes": [], "provenance": "p"}
        scored = dict(plain, score=0.42)
        self.assertEqual(ct_wisdom_live.render_live_block([plain], [], set()),
                         ct_wisdom_live.render_live_block([scored], [], set()))


class TestVerbose(LiveHarness, unittest.TestCase):
    """Verbose on or off, the hook returns the same bytes; on, it records."""

    SCENARIOS = (
        ("delivery", {"entries": [_item("e1", "Deploy"), _item("e2")], "corrections": []}, None),
        ("deduped", {"entries": [_item("b1")], "corrections": []}, None),
        ("no_match", {"gate": "semantic-v1:m", "entries": [], "corrections": []}, None),
        ("uncalibrated", {"gate": "uncalibrated", "entries": [], "corrections": []}, None),
        ("timeout", None, "timeout"),
    )

    def setUp(self):
        super().setUp()
        import ct_wisdom_verbose

        self.V = ct_wisdom_verbose
        self.tmp = tempfile.mkdtemp()
        self.log = os.path.join(self.tmp, "v.jsonl")
        self.notices = []
        prev = ct_wisdom_verbose.set_sink(self.notices.append)
        self.addCleanup(ct_wisdom_verbose.set_sink, prev)

    def env(self, on):
        values = {"CT_WISDOM_VERBOSE_LOG": self.log, "ZAI_API_KEY": SECRET}
        values["CT_WISDOM_VERBOSE"] = "1" if on else "0"
        return mock.patch.dict(os.environ, values)

    def run_scenarios(self, on):
        outs = []
        for name, reply, cls in self.SCENARIOS:
            ct_ledger.LEDGER_CACHE.clear()
            self.boot["s1"] = "**B** <!-- ct-fact:b1 -->"
            self.reply = (reply, cls)
            with self.env(on):
                outs.append((name, self.hook()))
        return outs

    def events(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle]

    def test_off_is_identical_and_silent(self):
        off = self.run_scenarios(False)
        self.assertFalse(os.path.exists(self.log))
        self.assertEqual(self.notices, [])
        # Same as a run with the recorder removed entirely.
        noop = mock.patch.multiple(self.V, record_delivery=lambda *a, **k: None,
                                   record_non_delivery=lambda *a, **k: None)
        with noop:
            bare = self.run_scenarios(False)
        self.assertEqual(off, bare)
        self.assertIn("ct-fact:e1", off[0][1]["context"])

    def test_on_records_and_bytes_unchanged(self):
        off = self.run_scenarios(False)
        on = self.run_scenarios(True)
        self.assertEqual(on, off)
        events = self.events()
        self.assertEqual([(e["event"], e["reason"]) for e in events], [
            ("delivery", None), ("skip", "deduped"), ("skip", "no_match"),
            ("skip", "gate_uncalibrated"), ("skip", "timeout"),
        ])
        first = events[0]
        self.assertEqual((first["host"], first["channel"], first["session_id"]),
                         ("hermes", "pre_llm_call", "s1"))
        self.assertEqual(first["query"], "how do I deploy?")
        self.assertEqual(first["block"], off[0][1]["context"])
        self.assertEqual(first["delivered_ids"], ["e1", "e2"])
        self.assertEqual(first["matched"][0]["score"], 0.9)
        self.assertEqual(first["ledger_size"], 1)
        self.assertEqual(len(self.notices), 5)
        self.assertIn(off[0][1]["context"], self.notices[0])

    def test_early_skips_are_recorded(self):
        with self.env(True):
            self.hook(sid="restored", history=[{"role": "user", "content": "hi"}])
            self.boot["s1"] = ""
            self.hook(msg="   ")
        self.assertEqual([e["reason"] for e in self.events()],
                         ["restored_unknown_bootstrap", "empty_query"])

    def test_recorder_failures_never_change_the_return(self):
        off = self.run_scenarios(False)

        def boom(*a, **k):
            raise RuntimeError("recorder down")

        self.V.set_sink(boom)
        with mock.patch.object(self.V, "_append", boom):
            failing = self.run_scenarios(True)
        with mock.patch.object(self.V, "build_event", boom):
            failing_build = self.run_scenarios(True)
        self.assertEqual(failing, off)
        self.assertEqual(failing_build, off)

    def test_no_env_or_keys_logged(self):
        self.run_scenarios(True)
        with open(self.log, encoding="utf-8") as handle:
            raw = handle.read()
        self.assertNotIn(SECRET, raw)
        self.assertNotIn("ZAI_API_KEY", raw)
        self.assertNotIn(SECRET, "\n".join(self.notices))


if __name__ == "__main__":
    unittest.main()
