"""The `ct.json` "flags failed" marker and the cache functions around it on
Docker Agent (spec 2026-12-01 D1/D2, Testing item 2).

Docker Agent had no unit tests for `drop_ct_targets` or the ct.json cache
(its reads and writes appear only inside hook tests). These mirror the Claude
Code cases in `integrations/claude-code/tests/test_wisdom_cc.py`
(`CtTargetsTests`, `ActivityTargetsTests`) against `ct_wisdom_da`.

Written red: `mark_ct_targets_failed`, `settle_ct_flag_exit`, `TARGETS_FAIL_TTL`
and the memo's `mark_targets_failed` arrive with D1.
"""

from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path
from unittest import mock

from _support import Env

import ct_wisdom_da as da
import ct_wisdom_live

# The real memo probe and the flag-failure window, read before any test
# patches them (the window is absent before D1).
_REAL_HAS_MATCH_CAPABILITY = ct_wisdom_live.has_match_capability
TARGETS_FAIL_TTL = getattr(ct_wisdom_live, "TARGETS_FAIL_TTL", 3600)


class CacheBase(unittest.TestCase):
    def setUp(self):
        self.e = Env()
        self.addCleanup(self.e.cleanup)
        self.wdir = self.e.wdir
        self.view = self.e.env
        self.ct = os.path.join(self.e.root, "ct-bin")
        Path(self.ct).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.addCleanup(ct_wisdom_live.reset_capability_cache)

    def _patch(self, mod, name, value):
        orig = getattr(mod, name)
        setattr(mod, name, value)
        self.addCleanup(setattr, mod, name, orig)

    def record(self):
        return da.read_ct_cache(self.wdir, self.view)

    def write(self, **kw):
        kw.setdefault("sig", da._file_sig(self.ct))
        da.write_ct_cache(self.wdir, self.view, self.ct, **kw)

    def raw(self):
        return json.loads(Path(da._ct_cache_path(self.wdir)).read_text(encoding="utf-8"))

    def raw_bytes(self):
        return Path(da._ct_cache_path(self.wdir)).read_bytes()

    def set_raw(self, **changes):
        """Rewrite fields of the raw record (a value of None removes the key)."""
        data = self.raw()
        for key, value in changes.items():
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value
        Path(da._ct_cache_path(self.wdir)).write_text(json.dumps(data), encoding="utf-8")

    def mark(self, sig="current"):
        sig = da._file_sig(self.ct) if sig == "current" else sig
        da.mark_ct_targets_failed(self.wdir, self.view, self.ct, sig)

    def settled(self, answer, sig="current"):
        sig = da._file_sig(self.ct) if sig == "current" else sig
        da.settle_ct_flag_exit(self.wdir, self.view, self.ct, answer, sig)

    def replace_binary(self):
        Path(self.ct).write_text("#!/bin/sh\n# replaced with a new size\nexit 0\n",
                                 encoding="utf-8")


class CtTargetsTests(CacheBase):
    """The existing `drop_ct_targets` contract (D2: unchanged) and the new
    marker record."""

    # --- the unchanged drop (no DA unit test existed) ------------------------

    def test_drop_removes_targets_and_keeps_at_capable_and_brief(self):
        self.write(capable=True, brief=True, targets=True)
        before = self.raw()
        da.drop_ct_targets(self.wdir, self.view, self.ct)
        self.assertEqual(self.record(), {"path": self.ct, "capable": True,
                                         "brief": True, "targets": None})
        self.assertEqual(self.raw()["at"], before["at"])
        self.assertNotIn("targets", self.raw())

    def test_drop_for_another_path_changes_nothing(self):
        self.write(capable=True, targets=True)
        da.drop_ct_targets(self.wdir, self.view, os.path.join(self.e.root, "other-ct"))
        self.assertIs(self.record()["targets"], True)

    # --- spec 2026-12-01 D1: the "flags failed" marker in ct.json ------------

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
        self.assertFalse(os.path.exists(da._ct_cache_path(self.wdir)))
        self.mark()
        self.assert_fresh_marked_record()

    def test_mark_with_a_record_for_another_path_writes_a_fresh_record(self):
        other = os.path.join(self.e.root, "other-ct")
        Path(other).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        da.write_ct_cache(self.wdir, self.view, other, capable=False, brief=True,
                          sig=da._file_sig(other))
        self.mark()
        self.assert_fresh_marked_record()

    def test_mark_with_a_record_past_the_max_age_writes_a_fresh_record(self):
        self.write(capable=False, brief=True, targets=False)
        self.set_raw(at=time.time() - da.CT_CACHE_MAX_AGE - 10)
        self.mark()
        self.assert_fresh_marked_record()
        self.assertLess(time.time() - self.raw()["at"], 60, "a fresh record: at = now")

    def test_mark_with_the_binary_removed_writes_nothing_and_does_not_raise(self):
        sig = da._file_sig(self.ct)
        os.remove(self.ct)
        da.mark_ct_targets_failed(self.wdir, self.view, self.ct, sig)
        da.mark_ct_targets_failed(self.wdir, self.view, self.ct, None)
        self.assertFalse(os.path.exists(da._ct_cache_path(self.wdir)))

    def test_mark_after_the_binary_changed_writes_nothing_without_a_record(self):
        sig = da._file_sig(self.ct)
        self.replace_binary()
        da.mark_ct_targets_failed(self.wdir, self.view, self.ct, sig)
        self.assertFalse(os.path.exists(da._ct_cache_path(self.wdir)))

    def test_mark_after_the_binary_changed_leaves_an_old_sig_record_byte_identical(self):
        self.write(capable=True, targets=True)
        sig = da._file_sig(self.ct)
        self.replace_binary()
        before = self.raw_bytes()
        da.mark_ct_targets_failed(self.wdir, self.view, self.ct, sig)
        self.assertEqual(self.raw_bytes(), before)
        self.assertIsNone(self.record(), "the old record no longer matches the binary")

    def test_mark_with_the_same_sig_writes(self):
        self.write(capable=True, targets=True)
        sig = da._file_sig(self.ct)
        da.mark_ct_targets_failed(self.wdir, self.view, self.ct, sig)
        self.assertIs(self.record()["targets"], False)
        self.assertIn("targets_failed_at", self.raw())

    def test_mark_with_sig_none_writes_nothing_even_with_a_binary_present(self):
        da.mark_ct_targets_failed(self.wdir, self.view, self.ct, None)
        self.assertFalse(os.path.exists(da._ct_cache_path(self.wdir)))
        self.write(capable=True, targets=True)
        before = self.raw_bytes()
        da.mark_ct_targets_failed(self.wdir, self.view, self.ct, None)
        self.assertEqual(self.raw_bytes(), before)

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
        self.assertEqual(da.find_ct(self.wdir, self.view, True),
                         (None, "capability_missing"))
        self.assertEqual(probes, [])

    def test_settle_with_no_answer_is_drop_ct_targets(self):
        self.write(capable=True, brief=True, targets=True)
        self.settled(None)
        self.assertEqual(self.record(), {"path": self.ct, "capable": True,
                                         "brief": True, "targets": None})
        self.assertNotIn("targets", self.raw())
        self.assertNotIn("targets_failed_at", self.raw())
        # the out-of-time call form: no answer and no sig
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
                with mock.patch.object(da, "_atomic_write", side_effect=OSError("disk")):
                    self.settled(answer)
        os.remove(da._ct_cache_path(self.wdir))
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
        with mock.patch.object(da, "_atomic_write", side_effect=OSError("disk")):
            self.mark()
        self.assertFalse(os.path.exists(da._ct_cache_path(self.wdir)))
        ct_wisdom_live.reset_capability_cache()  # a new hook process
        self.assertEqual(da.activity_targets(self.wdir, self.view, self.ct), (True, None))
        self.assertEqual(probes, [self.ct])

    def test_find_ct_with_a_live_memo_mark_stores_capable_and_no_targets_key(self):
        self._patch(ct_wisdom_live, "has_match_capability", _REAL_HAS_MATCH_CAPABILITY)
        self.write(brief=True)  # brief-only: find_ct reaches its write
        ct_wisdom_live.mark_targets_failed(self.ct)
        self.assertEqual(da.find_ct(self.wdir, self.view, True), (self.ct, None))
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
                Path(da._ct_cache_path(self.wdir)).write_text(json.dumps(data),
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
        Path(da._ct_cache_path(self.wdir)).write_text(json.dumps(merged), encoding="utf-8")
        self.assertNotIn("targets_failed_at", self.raw())
        self.assertNotIn("targets", self.raw())
        self.assertIsNone(self.record()["targets"])

    def test_a_sig_change_drops_the_marked_record(self):
        self.write(capable=True, targets=True)
        self.mark()
        self.replace_binary()
        self.assertIsNone(self.record())


class ActivityTargetsTests(CacheBase):
    """D1, "Which store answers": the in-process memo and the ct.json marker
    disagree."""

    def setUp(self):
        super().setUp()
        self.probes = []

        def probe(path):
            # Mirror the real probe: it fills the target-flag memo.
            self.probes.append(path)
            with ct_wisdom_live._capability_lock:
                ct_wisdom_live._targets[path] = True
            return True

        self._patch(ct_wisdom_live, "has_match_capability", probe)

    def test_memo_mark_expired_and_ct_json_mark_in_window_is_positional_without_a_probe(self):
        # a mark set at a fake clock far in the past: expired under the real one
        ct_wisdom_live.mark_targets_failed(self.ct, clock=lambda: -10 * TARGETS_FAIL_TTL)
        sig = da._file_sig(self.ct)
        da.write_ct_cache(self.wdir, self.view, self.ct, capable=True, sig=sig)
        da.mark_ct_targets_failed(self.wdir, self.view, self.ct, sig)
        self.assertEqual(da.activity_targets(self.wdir, self.view, self.ct), (False, None))
        self.assertEqual(self.probes, [])

    def test_memo_mark_in_window_and_ct_json_mark_expired_is_positional_then_one_probe(self):
        sig = da._file_sig(self.ct)
        da.write_ct_cache(self.wdir, self.view, self.ct, capable=True, sig=sig)
        da.mark_ct_targets_failed(self.wdir, self.view, self.ct, sig)
        self.set_raw(targets_failed_at=time.time() - TARGETS_FAIL_TTL - 1)
        ct_wisdom_live.mark_targets_failed(self.ct)
        self.assertEqual(da.activity_targets(self.wdir, self.view, self.ct), (False, None))
        self.assertEqual(self.probes, [])
        ct_wisdom_live.reset_capability_cache()  # a new hook process
        self.assertEqual(da.activity_targets(self.wdir, self.view, self.ct), (True, None))
        self.assertEqual(self.probes, [self.ct])


if __name__ == "__main__":
    unittest.main()
