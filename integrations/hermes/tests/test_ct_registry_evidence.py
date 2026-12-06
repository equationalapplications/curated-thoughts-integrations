#!/usr/bin/env python3
"""Tests for ct_registry_evidence (spec: upgrade-liveness Task 1)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
INTEGRATION = HERE.parent
sys.path.insert(0, str(INTEGRATION / "scripts"))

from ct_registry_evidence import evidence_path, record  # noqa: E402


def _alive_supported():
    # Mirror the writer's _pid_alive: os.kill probing works on posix (macOS
    # included), not on Windows.
    return os.name != "nt"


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
                                   "plugin_path", "version", "skills",
                                   "script_hashes"])
        self.assertEqual(e["skills"], ["curated-thoughts:a", "curated-thoughts:b"])
        self.assertEqual(e["version"], "0.14.0")
        self.assertEqual(e["home"], str(self.home.resolve()))
        self.assertEqual(e["pid"], os.getpid())

    def _hold_lock(self, secs):
        import subprocess
        lock = evidence_path(self.home).with_name("registrations.jsonl.lock")
        lock.parent.mkdir(parents=True, exist_ok=True)
        code = ("import fcntl,os,sys,time;fd=os.open(sys.argv[1],os.O_RDWR|os.O_CREAT);"
                "fcntl.flock(fd,fcntl.LOCK_EX);print('x',flush=True);time.sleep(float(sys.argv[2]))")
        p = subprocess.Popen([sys.executable, "-c", code, str(lock), str(secs)],
                             stdout=subprocess.PIPE)
        p.stdout.readline()
        self.addCleanup(p.wait)
        return p

    @unittest.skipUnless(_alive_supported(), "needs fcntl/posix")
    def test_lock_retry_succeeds_when_held_briefly(self):
        self._hold_lock(0.3)
        record(Path("/p"), "n", "1", ["x"], home=self.home)
        self.assertEqual(len(evidence_path(self.home).read_text().splitlines()), 1)

    @unittest.skipUnless(_alive_supported(), "needs fcntl/posix")
    def test_lock_held_long_skips_without_raising(self):
        self._hold_lock(2.5)
        record(Path("/p"), "n", "1", ["x"], home=self.home)
        self.assertFalse(evidence_path(self.home).exists())

    def test_preloaded_sibling_gives_sentinel(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "ev_sentinel_under_test", str(INTEGRATION / "scripts" / "ct_registry_evidence.py"))
        sys.modules.setdefault("ct_tool_dedup", __import__("types").ModuleType("ct_tool_dedup"))
        injected = sys.modules["ct_tool_dedup"]
        self.addCleanup(lambda: sys.modules.pop("ct_tool_dedup", None)
                        if sys.modules.get("ct_tool_dedup") is injected
                        and not hasattr(injected, "on_transform_tool_result") else None)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod._LOADED_SCRIPT_HASHES, "unknown-preloaded")
        mod.record(Path("/p"), "n", "1", ["x"], home=self.home)
        e = json.loads(evidence_path(self.home).read_text().splitlines()[-1])
        self.assertEqual(e["script_hashes"], "unknown-preloaded")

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

    def test_trim_alive_record_behind_150_newer_foreign(self):
        path = evidence_path(self.home)
        path.parent.mkdir(parents=True, exist_ok=True)
        mine = json.dumps({"ts": 1.0, "pid": os.getpid(), "pid_start": 7,
                           "home": "h", "plugin_path": "/p", "version": "1",
                           "skills": ["mine"]}) + "\n"
        foreign = "".join(
            json.dumps({"ts": 2.0, "pid": 2**22 + 99, "pid_start": 1,
                        "home": "h", "plugin_path": "/p", "version": "1",
                        "skills": [f"f{i}"]}) + "\n" for i in range(150))
        path.write_text(mine + foreign)
        from ct_registry_evidence import _maybe_trim
        _maybe_trim(path)
        lines = path.read_text().splitlines()
        self.assertEqual(len(lines), 101 if _alive_supported() else 100)
        if _alive_supported():
            self.assertEqual(json.loads(lines[0])["skills"], ["mine"])

    @unittest.skipIf(os.name == "nt",
                     "cross-process append atomicity is fcntl-gated per "
                     "spec; windows carries no such guarantee")
    def test_concurrent_process_appends_keep_all_lines(self):
        import subprocess
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]);"
            "from pathlib import Path;"
            "from ct_registry_evidence import record;"
            "[record(Path('/p'), 'curated-thoughts', '1', [sys.argv[3] + str(i)],"
            " home=sys.argv[2]) for i in range(60)]"
        )
        scripts = str(Path(__file__).resolve().parents[1] / "scripts")
        procs = [subprocess.Popen([sys.executable, "-c", code, scripts,
                                   str(self.home), tag]) for tag in ("a", "b")]
        for p in procs:
            self.assertEqual(p.wait(timeout=120), 0)
        lines = evidence_path(self.home).read_text().splitlines()
        for ln in lines:
            json.loads(ln)  # no torn lines
        # 2 x 60 = 120 writes: below the trim threshold, so exactly 120
        self.assertEqual(len(lines), 120)


if __name__ == "__main__":
    unittest.main()
