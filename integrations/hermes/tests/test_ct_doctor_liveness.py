"""Tests for the gateway-identity / evidence helpers in ct_doctor (Task 2)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))

import ct_doctor  # noqa: E402

LINUX = os.path.exists("/proc/self/stat")


def _write_gateway(home, **over):
    rec = {"pid": os.getpid(), "kind": "hermes-gateway",
           "start_time": ct_doctor._proc_start_ticks(os.getpid()),
           "hermes_home": str(home)}
    rec.update(over)
    Path(home).mkdir(parents=True, exist_ok=True)
    (Path(home) / "gateway.pid").write_text(json.dumps(rec))
    return rec


def _write_evidence(home, records):
    d = Path(home) / "cache" / "ct-plugin-evidence"
    d.mkdir(parents=True, exist_ok=True)
    (d / "registrations.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in records))


class _Base(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.home = Path(self._td.name).resolve()


class GatewayRecordTests(_Base):
    def test_absent(self):
        self.assertIsNone(ct_doctor._gateway_record(self.home))

    def test_corrupt_json(self):
        (self.home / "gateway.pid").write_text("{not json")
        self.assertIsNone(ct_doctor._gateway_record(self.home))

    def test_dead_pid(self):
        _write_gateway(self.home, pid=2**22 + 12345)
        self.assertIsNone(ct_doctor._gateway_record(self.home))

    @unittest.skipUnless(LINUX, "needs /proc")
    def test_mismatched_start_time(self):
        rec = _write_gateway(self.home)
        _write_gateway(self.home, start_time=rec["start_time"] + 1)
        self.assertIsNone(ct_doctor._gateway_record(self.home))

    def test_live(self):
        _write_gateway(self.home)
        rec = ct_doctor._gateway_record(self.home)
        self.assertEqual(rec["pid"], os.getpid())

    def test_hermes_home_mismatch_rejected(self):
        _write_gateway(self.home, hermes_home=str(self.home / "elsewhere"))
        self.assertIsNone(ct_doctor._gateway_record(self.home))

    def test_hermes_home_missing_key_tolerated(self):
        rec = _write_gateway(self.home)
        del rec["hermes_home"]
        (self.home / "gateway.pid").write_text(json.dumps(rec))
        self.assertIsNotNone(ct_doctor._gateway_record(self.home))

    def test_env_default_home(self):
        _write_gateway(self.home)
        old = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = str(self.home)
        try:
            self.assertIsNotNone(ct_doctor._gateway_record())
        finally:
            if old is None:
                del os.environ["HERMES_HOME"]
            else:
                os.environ["HERMES_HOME"] = old


class EpochTests(_Base):
    def test_epoch_from_fixture(self):
        got = ct_doctor._epoch_from(1796483728, 94251.79, 2381)
        # 2381 ticks at CLK_TCK=100 -> 23.81s
        # btime + (uptime - 2381/100) per the spec's pinned formula
        self.assertAlmostEqual(got, 1796577955.98, delta=0.01)

    @unittest.skipUnless(LINUX, "needs /proc")
    def test_gateway_start_epoch_recent(self):
        rec = _write_gateway(self.home)
        e = ct_doctor._gateway_start_epoch(rec, self.home)
        self.assertIsNotNone(e)
        self.assertLess(e, time.time() + 1)

    def test_ps_start_epoch_self(self):
        e = ct_doctor._ps_start_epoch(os.getpid())
        if e is not None:
            self.assertLess(abs(e - time.time()), 10 * 365 * 86400)
            self.assertLessEqual(e, time.time() + 1)

    def test_ps_start_epoch_bad(self):
        self.assertIsNone(ct_doctor._ps_start_epoch(2**22 + 12345))


class EvidenceTests(_Base):
    def setUp(self):
        super().setUp()
        self.plugin = (self.home / "plugin").resolve()
        self.plugin.mkdir()
        self.rec = _write_gateway(self.home)

    def _r(self, **over):
        r = {"ts": 1.0, "pid": os.getpid(), "pid_start": self.rec["start_time"],
             "home": str(self.home), "plugin_path": str(self.plugin),
             "version": "1", "skills": []}
        r.update(over)
        return r

    def test_last_match_wins_and_ignores_others(self):
        _write_evidence(self.home, [
            self._r(ts=1.0),
            self._r(ts=2.0),
            self._r(ts=9.0, pid_start=self.rec["start_time"] + 5),
            self._r(ts=9.1, pid=os.getpid() + 1),
            self._r(ts=9.2, plugin_path="/elsewhere"),
            self._r(ts=9.3, home="/other-home"),
            self._r(ts=9.4, pid_start=None),
        ])
        got = ct_doctor._latest_evidence(self.home, self.plugin)
        self.assertEqual(got["ts"], 2.0)

    def test_none_without_gateway(self):
        _write_evidence(self.home, [self._r()])
        (self.home / "gateway.pid").unlink()
        self.assertIsNone(ct_doctor._latest_evidence(self.home, self.plugin))

    def test_none_without_match_or_file(self):
        self.assertIsNone(ct_doctor._latest_evidence(self.home, self.plugin))
        _write_evidence(self.home, [self._r(pid=1)])
        self.assertIsNone(ct_doctor._latest_evidence(self.home, self.plugin))

    def test_corrupt_lines_skipped(self):
        d = self.home / "cache" / "ct-plugin-evidence"
        d.mkdir(parents=True)
        (d / "registrations.jsonl").write_text(
            "garbage\n" + json.dumps(self._r(ts=3.0)) + "\n{bad\n")
        self.assertEqual(
            ct_doctor._latest_evidence(self.home, self.plugin)["ts"], 3.0)


class LoadBearingMtimeTests(_Base):
    def test_ignores_tests_and_pycache(self):
        p = self.home
        old = 1_000_000_000
        new = 2_000_000_000

        def mk(rel, t):
            f = p / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("x")
            os.utime(f, (t, t))

        mk("plugin.yaml", old)
        mk("__init__.py", old + 5)
        mk("skills/a/SKILL.md", old + 10)
        mk("scripts/x.py", old + 20)
        mk("hooks/h.sh", old + 30)
        mk("tests/test_x.py", new)
        mk("scripts/__pycache__/x.pyc", new)
        mk("scripts/tests/t.py", new)
        mk("README.md", new)
        self.assertEqual(ct_doctor._load_bearing_mtime(p), old + 30)

    def test_hint_constant(self):
        self.assertEqual(
            ct_doctor.REGISTRY_HINT,
            "run: hermes plugins disable curated-thoughts && hermes plugins "
            "enable curated-thoughts (the enable step reloads the running "
            "gateway), or restart the gateway: hermes gateway restart")


if __name__ == "__main__":
    unittest.main()
