#!/usr/bin/env python3
"""Tests for ct_registry_evidence (spec: upgrade-liveness Task 1)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
INTEGRATION = HERE.parent
sys.path.insert(0, str(INTEGRATION / "scripts"))

from ct_registry_evidence import evidence_path, record  # noqa: E402


class TestEvidence(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self._old = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = str(self.home)

    def tearDown(self):
        if self._old is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self._old
        self._tmp.cleanup()

    def test_record_writes_one_json_line(self):
        record(Path("/p"), "curated-thoughts", "0.14.0",
               ["curated-thoughts:b", "curated-thoughts:a"], home=self.home)
        lines = evidence_path(self.home).read_text().splitlines()
        self.assertEqual(len(lines), 1)
        e = json.loads(lines[0])
        self.assertEqual(list(e), ["ts", "pid", "pid_start", "home",
                                   "plugin_path", "version", "skills"])
        self.assertEqual(e["skills"], ["curated-thoughts:a", "curated-thoughts:b"])
        self.assertEqual(e["version"], "0.14.0")
        self.assertEqual(e["home"], str(self.home.resolve()))
        self.assertEqual(e["pid"], os.getpid())

    def test_record_never_raises(self):
        locked = self.home / "ro"
        locked.mkdir()
        os.chmod(locked, 0o500)
        try:
            record(Path("/p"), "curated-thoughts", "0.14.0", ["x"], home=locked)
        finally:
            os.chmod(locked, 0o700)

    def test_trim_keeps_bounded_tail(self):
        for i in range(155):
            record(Path("/p"), "curated-thoughts", "1", [f"s{i}"], home=self.home)
        lines = evidence_path(self.home).read_text().splitlines()
        self.assertLessEqual(len(lines), 150)
        self.assertGreaterEqual(len(lines), 100)
        self.assertEqual(json.loads(lines[-1])["skills"], ["s154"])
        self.assertEqual(json.loads(lines[0])["skills"], ["s51"])  # 151st write trimmed to last 100

    def test_concurrent_appends_keep_all_lines(self):
        def writer(i):
            record(Path("/p"), "curated-thoughts", "1", [f"s{i}"], home=self.home)
        threads = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(evidence_path(self.home).read_text().splitlines()), 8)


if __name__ == "__main__":
    unittest.main()
