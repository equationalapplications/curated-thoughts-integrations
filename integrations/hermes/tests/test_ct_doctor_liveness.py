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

    @unittest.skipUnless(LINUX, "needs /proc")
    def test_live(self):
        _write_gateway(self.home)
        rec = ct_doctor._gateway_record(self.home)
        self.assertEqual(rec["pid"], os.getpid())

    def test_unreadable_pid_file_returns_none(self):
        f = self.home / "gateway.pid"
        f.write_text("{}")
        if getattr(os, "geteuid", lambda: 1)() == 0:
            self.skipTest("root ignores chmod")
        os.chmod(f, 0o000)
        self.addCleanup(os.chmod, f, 0o600)
        self.assertIsNone(ct_doctor._gateway_record(self.home))

    def test_pid_file_is_directory_returns_none(self):
        (self.home / "gateway.pid").mkdir()
        self.assertIsNone(ct_doctor._gateway_record(self.home))

    def test_hermes_home_mismatch_rejected(self):
        _write_gateway(self.home, hermes_home=str(self.home / "elsewhere"))
        self.assertIsNone(ct_doctor._gateway_record(self.home))

    @unittest.skipIf(os.name == "nt",
                     "_gateway_record returns None on Windows by design")
    def test_hermes_home_missing_key_tolerated(self):
        rec = _write_gateway(self.home)
        del rec["hermes_home"]
        (self.home / "gateway.pid").write_text(json.dumps(rec))
        self.assertIsNotNone(ct_doctor._gateway_record(self.home))

    @unittest.skipIf(os.name == "nt",
                     "_gateway_record returns None on Windows by design")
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
        got = ct_doctor._epoch_from(1796483728, 2381)
        # 2381 ticks at CLK_TCK=100 -> 23.81s after boot
        self.assertAlmostEqual(got, 1796483751.81, delta=0.01)

    @unittest.skipUnless(os.path.exists("/proc/self/stat"), "needs /proc")
    def test_gateway_start_epoch_matches_ps(self):
        rec = _write_gateway(self.home)
        ps = ct_doctor._ps_start_epoch(rec["pid"])
        if ps is None:
            self.skipTest("ps unavailable")
        self.assertLessEqual(abs(ct_doctor._gateway_start_epoch(rec) - ps), 2.0)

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


@unittest.skipUnless(LINUX, "needs /proc start-time evidence")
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
    def _mk(self, rel, t=None):
        f = self.home / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x")
        if t is not None:
            os.utime(f, (t, t))
        return f

    def test_ignores_tests_and_pycache(self):
        far = time.time() + 100_000
        for rel in ("plugin.yaml", "__init__.py", "skills/a/SKILL.md",
                    "scripts/ct_status.py", "hooks/h.sh"):
            self._mk(rel)
        for rel in ("tests/test_x.py", "scripts/__pycache__/x.pyc",
                    "scripts/tests/t.py", "README.md"):
            self._mk(rel, far)
        got = ct_doctor._load_bearing_mtime(self.home)
        self.assertLess(got, far - 50_000)
        self.assertGreater(got, time.time() - 60)

    def test_future_mtime_counts(self):
        fut = time.time() + 3600
        self._mk("scripts/ct_status.py", fut)
        self.assertEqual(ct_doctor._load_bearing_mtime(self.home), fut)

    def test_ctime_defeats_preserved_old_mtime(self):
        # tar x / rsync -a / cp -p keep an old mtime; ctime is still now
        self._mk("plugin.yaml", 1_000_000_000)
        self.assertGreater(ct_doctor._load_bearing_mtime(self.home),
                           time.time() - 60)

    def test_hint_constant(self):
        self.assertEqual(
            ct_doctor.REGISTRY_HINT,
            "run: hermes plugins disable curated-thoughts && hermes plugins "
            "enable curated-thoughts (the enable step reloads the running "
            "gateway), or restart the gateway: hermes gateway restart")


@unittest.skipUnless(LINUX, "needs /proc start-time evidence")
class RegistryLivenessTests(_Base):
    def setUp(self):
        super().setUp()
        self.plugin = (self.home / "plugin").resolve()
        (self.plugin / "skills" / "alpha").mkdir(parents=True)
        (self.plugin / "skills" / "alpha" / "SKILL.md").write_text("x")
        (self.plugin / "plugin.yaml").write_text("name: demo\nversion: 2.0\n")
        (self.plugin / "__init__.py").write_text('SKILLS = (\n    "alpha",\n)\n')
        self.MT = ct_doctor._load_bearing_mtime(self.plugin)
        self.rec = _write_gateway(self.home)
        cfg = self.home / "config.yaml"
        cfg.write_text("plugins:\n  enabled:\n    - curated-thoughts\n")
        self._cfg = cfg
        old = ct_doctor.HERMES_CONFIG
        ct_doctor.HERMES_CONFIG = cfg
        self.addCleanup(setattr, ct_doctor, "HERMES_CONFIG", old)
        env_cfg = os.environ.pop("HERMES_CONFIG", None)
        if env_cfg is not None:
            self.addCleanup(os.environ.__setitem__, "HERMES_CONFIG", env_cfg)
        self.epoch = None
        old_e = ct_doctor._gateway_start_epoch
        ct_doctor._gateway_start_epoch = lambda rec, home=None: self.epoch
        self.addCleanup(setattr, ct_doctor, "_gateway_start_epoch", old_e)

    def _r(self, **over):
        r = {"ts": self.MT + 10, "pid": os.getpid(),
             "pid_start": self.rec["start_time"], "home": str(self.home),
             "plugin_path": str(self.plugin), "version": "2.0",
             "skills": ["demo:alpha"],
             "script_hashes": ct_doctor._disk_script_hashes(self.plugin)}
        r.update(over)
        return r

    def _run(self, linux=None):
        return ct_doctor.check_registry_liveness(
            env={"HERMES_HOME": str(self.home)}, plugin_dir=self.plugin,
            linux=linux)

    def test_rule1_no_gateway(self):
        (self.home / "gateway.pid").unlink()
        r = self._run()
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("rule 1", r.detail)

    def test_rule2_fresh_evidence(self):
        _write_evidence(self.home, [self._r()])
        r = self._run()
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("rule 2", r.detail)

    def test_script_change_after_registration_restart_only(self):
        (self.plugin / "scripts").mkdir()
        sc = self.plugin / "scripts" / "ct_status.py"
        sc.write_text("a=1\n")
        _write_evidence(self.home, [self._r(ts=time.time() + 100)])
        self.assertEqual(self._run().status, ct_doctor.PASS)
        sc.write_text("a=2\n")
        r = self._run()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("rule 3", r.detail)
        self.assertIn("script code changed", r.detail)
        self.assertEqual(r.hint, ct_doctor.RESTART_HINT)
        self.assertNotIn("plugins disable", r.hint)

    def test_pre_map_record_hashes_unknown_no_fail(self):
        (self.plugin / "scripts").mkdir()
        (self.plugin / "scripts" / "ct_status.py").write_text("a=1\n")
        rec = self._r(ts=time.time() + 100)
        del rec["script_hashes"]
        _write_evidence(self.home, [rec])
        r = self._run()
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("script hashes unknown", r.detail)

    def test_rule3_stale_ts_version_skills(self):
        for over, word in ((dict(ts=self.MT - 1), "ts"),
                           (dict(version="1.0"), "version"),
                           (dict(skills=[]), "skills")):
            _write_evidence(self.home, [self._r(**over)])
            r = self._run()
            self.assertEqual(r.status, ct_doctor.FAIL)
            self.assertIn("rule 3", r.detail)
            self.assertIn(word, r.detail)
            if word == "ts":
                self.assertIn("registration predates the current files", r.detail)
            else:
                self.assertIn("registration differs from the on-disk plugin", r.detail)
                self.assertNotIn("predates", r.detail)
            self.assertEqual(r.hint, ct_doctor.REGISTRY_HINT)

    def test_rule4_old_gateway_enabled(self):
        self.epoch = self.MT - 100
        r = self._run()
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("rule 4", r.detail)
        self.assertEqual(r.hint, ct_doctor.REGISTRY_HINT)

    def test_rule5_gateway_newer_than_files(self):
        self.epoch = self.MT + 100
        r = self._run()
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("rule 5", r.detail)

    def test_rule6_not_enabled(self):
        self.epoch = self.MT - 100
        self._cfg.write_text("plugins:\n  enabled:\n    - other\n")
        r = self._run()
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("rule 6", r.detail)

    def test_rule4_uses_config_of_resolved_home(self):
        prof = self.home / "profile"
        _write_gateway(prof)
        # ambient config (patched HERMES_CONFIG) does NOT enable the plugin
        self._cfg.write_text("plugins:\n  enabled:\n    - other\n")
        (prof / "config.yaml").write_text("plugins:\n  enabled:\n    - curated-thoughts\n")
        self.epoch = self.MT - 100
        r = ct_doctor.check_registry_liveness(
            env={"HERMES_HOME": str(prof)}, plugin_dir=self.plugin)
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("rule 4", r.detail)

    def test_explicit_hermes_config_override_kept(self):
        prof = self.home / "profile"
        _write_gateway(prof)
        (prof / "config.yaml").write_text("plugins:\n  enabled:\n    - curated-thoughts\n")
        other = self.home / "other.yaml"
        other.write_text("plugins:\n  enabled:\n    - nope\n")
        self.epoch = self.MT - 100
        r = ct_doctor.check_registry_liveness(
            env={"HERMES_HOME": str(prof), "HERMES_CONFIG": str(other)},
            plugin_dir=self.plugin)
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("rule 6", r.detail)

    def test_rule7_unreadable_epoch_enabled_warns(self):
        old = ct_doctor._ps_start_epoch
        ct_doctor._ps_start_epoch = lambda pid: None
        self.addCleanup(setattr, ct_doctor, "_ps_start_epoch", old)
        self.epoch = None
        r = self._run()
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertTrue(r.detail.startswith("rule 7:"), r.detail)
        self.assertEqual(r.hint, ct_doctor.REGISTRY_HINT)

    def test_rule7_unreadable_epoch_not_enabled_passes(self):
        old = ct_doctor._ps_start_epoch
        ct_doctor._ps_start_epoch = lambda pid: None
        self.addCleanup(setattr, ct_doctor, "_ps_start_epoch", old)
        self.epoch = None
        self._cfg.write_text("plugins:\n  enabled:\n    - other\n")
        r = self._run()
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("rule 6", r.detail)

    def test_expected_skills_from_tuple_not_folders(self):
        # stale folder left behind by a removed skill must be ignored
        (self.plugin / "skills" / "gone").mkdir()
        (self.plugin / "skills" / "gone" / "SKILL.md").write_text("x")
        _write_evidence(self.home, [self._r()])
        r = self._run()
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("rule 2", r.detail)

    def test_unparseable_init_falls_back_and_warns(self):
        (self.plugin / "__init__.py").write_text("SKILLS = (\n")
        _write_evidence(self.home, [self._r(skills=[])])
        r = self._run()
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("rule 3", r.detail)
        self.assertIn("folder-scan fallback", r.detail)

    def test_unparseable_init_matching_scan_still_passes(self):
        (self.plugin / "__init__.py").write_text("SKILLS = (\n")
        _write_evidence(self.home, [self._r()])
        self.assertEqual(self._run().status, ct_doctor.PASS)

    def test_none_record_version_is_mismatch(self):
        _write_evidence(self.home, [self._r(version=None)])
        r = self._run()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("rule 3", r.detail)

    def test_none_both_versions_is_mismatch(self):
        (self.plugin / "plugin.yaml").write_text("name: demo\n")
        _write_evidence(self.home, [self._r(version=None)])
        r = self._run()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("version", r.detail)

    def test_evidence_reuses_passed_record(self):
        _write_evidence(self.home, [self._r()])
        (self.home / "gateway.pid").unlink()
        got = ct_doctor._latest_evidence(self.home, self.plugin, record=self.rec)
        self.assertIsNotNone(got)

    def test_latest_record_decides(self):
        _write_evidence(self.home, [self._r(ts=self.MT - 5), self._r()])
        self.assertEqual(self._run().status, ct_doctor.PASS)

    def test_corrupt_line_midfile_not_fatal(self):
        d = self.home / "cache" / "ct-plugin-evidence"
        d.mkdir(parents=True)
        (d / "registrations.jsonl").write_text(
            json.dumps(self._r(ts=self.MT - 5)) + "\n{bad json\n"
            + json.dumps(self._r()) + "\n")
        self.assertEqual(self._run().status, ct_doctor.PASS)

    def test_non_linux_pid_only_capped_warn(self):
        _write_evidence(self.home, [self._r(pid_start=None, ts=self.MT - 1)])
        self.epoch = self.MT - 100
        self._ps(self.MT + 1000)  # started after the record: cap holds
        r = self._run(linux=False)
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("identity unverified on this platform", r.detail)

    def _ps(self, v):
        old = ct_doctor._ps_start_epoch
        ct_doctor._ps_start_epoch = lambda pid: v
        self.addCleanup(setattr, ct_doctor, "_ps_start_epoch", old)

    def test_pid_only_cap_lifted_pass(self):
        _write_evidence(self.home, [self._r(pid_start=None, ts=self.MT + 10)])
        self._ps(self.MT)
        r = self._run(linux=False)
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertNotIn("identity unverified", r.detail)

    def test_pid_only_cap_lifted_fail(self):
        _write_evidence(self.home, [self._r(pid_start=None, ts=self.MT - 10)])
        self._ps(self.MT - 100)
        r = self._run(linux=False)
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertNotIn("identity unverified", r.detail)

    def test_degraded_ts_stale_plus_skills_not_softened(self):
        (self.plugin / "__init__.py").write_text("x = 1\n")
        mt = ct_doctor._load_bearing_mtime(self.plugin)
        _write_evidence(self.home, [self._r(ts=mt - 10, skills=[])])
        r = self._run()
        self.assertEqual(r.status, ct_doctor.FAIL)

    def test_unreadable_stat_alive_pid_is_rule7(self):
        old = ct_doctor._proc_start_ticks
        ct_doctor._proc_start_ticks = lambda pid=None: None
        self.addCleanup(setattr, ct_doctor, "_proc_start_ticks", old)
        r = self._run()
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("rule 7", r.detail)
        self.assertNotIn("no live gateway", r.detail)

    def test_identity_unverifiable_not_enabled_is_rule6(self):
        rec = _write_gateway(self.home)
        del rec["start_time"]
        (self.home / "gateway.pid").write_text(json.dumps(rec))
        self._cfg.write_text("plugins:\n  enabled: []\n")
        r = self._run()
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("rule 6", r.detail)

    def test_windows_unverifiable_per_rule7(self):
        old = ct_doctor._is_windows
        ct_doctor._is_windows = lambda: True
        self.addCleanup(setattr, ct_doctor, "_is_windows", old)
        r = self._run()  # enabled in config
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("rule 7", r.detail)
        self.assertIn("registry observability is not supported on this platform", r.detail)
        self._cfg.write_text("plugins:\n  enabled: []\n")
        r = self._run()
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("rule 6", r.detail)

    def test_snapshot_vs_disk_divergence_restart_only(self):
        import importlib.util
        import shutil
        sd = self.plugin / "scripts"
        sd.mkdir()
        shutil.copy(Path(ct_doctor.__file__).with_name("ct_registry_evidence.py"), sd)
        (sd / "ct_status.py").write_text("a=1\n")
        spec = importlib.util.spec_from_file_location("ev_snap_under_test",
                                                      str(sd / "ct_registry_evidence.py"))
        mod = importlib.util.module_from_spec(spec)
        import ct_registry_evidence as _ev
        hidden = {n: sys.modules.pop(n) for n in _ev.GATEWAY_LOADED if n in sys.modules}
        try:
            spec.loader.exec_module(mod)  # snapshot taken here (no preloaded siblings)
        finally:
            sys.modules.update(hidden)
        (sd / "ct_status.py").write_text("a=2\n")  # disk moves on after the process loaded
        old_h = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = str(self.home)
        self.addCleanup(lambda: os.environ.pop("HERMES_HOME", None) if old_h is None
                        else os.environ.__setitem__("HERMES_HOME", old_h))
        mod.record(self.plugin, "demo", "2.0", ["demo:alpha"], home=self.home)
        ev = ct_doctor._latest_evidence(self.home, self.plugin)
        self.assertNotIn("__init__.py", ev["script_hashes"])
        self.assertEqual(ev["script_hashes"]["scripts/ct_status.py"],
                         __import__("hashlib").sha256(b"a=1\n").hexdigest())
        r = self._run()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("script code changed", r.detail)
        self.assertEqual(r.hint, ct_doctor.RESTART_HINT)

    def test_fresh_snapshot_rule2_pass(self):
        sd = self.plugin / "scripts"
        sd.mkdir()
        (sd / "ct_status.py").write_text("a=1\n")
        _write_evidence(self.home, [self._r()])
        self.assertNotIn("__init__.py", self._r()["script_hashes"])
        r = self._run()
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("rule 2", r.detail)

    def test_pdir_prefers_installed_dir_for_home(self):
        seen = []
        old = ct_doctor._load_bearing_mtime
        ct_doctor._load_bearing_mtime = lambda d: seen.append(Path(d)) or 0.0
        self.addCleanup(setattr, ct_doctor, "_load_bearing_mtime", old)
        env = {"HERMES_HOME": str(self.home)}
        ct_doctor.check_registry_liveness(env=env)
        self.assertEqual(seen[-1], Path(ct_doctor.__file__).resolve().parents[1])
        inst = self.home / "plugins" / ct_doctor.PLUGIN_NAME
        inst.mkdir(parents=True)
        ct_doctor.check_registry_liveness(env=env)
        self.assertEqual(seen[-1], inst)

    @unittest.skipUnless(LINUX, "needs /proc")
    def test_missing_start_time_alive_pid_warns_not_rule1(self):
        rec = _write_gateway(self.home)
        del rec["start_time"]
        (self.home / "gateway.pid").write_text(json.dumps(rec))
        r = self._run()
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("rule 7", r.detail)
        self.assertIn("identity unverifiable", r.detail)

    def test_sentinel_record_warns_with_hint(self):
        _write_evidence(self.home, [self._r(script_hashes="unknown-preloaded")])
        r = self._run()
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertEqual(r.hint, ct_doctor.REGISTRY_HINT)
        self.assertIn("script state unverifiable", r.detail)
        self.assertNotIn("rule 2: gateway registration record", r.detail)

    def test_hash_scope_is_gateway_loaded_only(self):
        import ct_registry_evidence as ev
        sd = self.plugin / "scripts"
        sd.mkdir()
        for n in (*ev.GATEWAY_LOADED, "ct_doctor", "ct_env"):
            (sd / f"{n}.py").write_text("a=1\n")
        want = {f"scripts/{n}.py" for n in ev.GATEWAY_LOADED}
        self.assertEqual(set(ct_doctor._disk_script_hashes(self.plugin)), want)
        self.assertEqual(set(ev.script_hashes(self.plugin)), want)
        self.assertNotIn("scripts/ct_doctor.py", ct_doctor._disk_script_hashes(self.plugin))
        self.assertEqual(ct_doctor._disk_script_hashes(self.plugin),
                         ev.script_hashes(self.plugin))

    def test_in_run_checks_last(self):
        import inspect
        src = inspect.getsource(ct_doctor.run_checks)
        self.assertLess(src.index("check_version_compat("),
                        src.index("check_registry_liveness("))


if __name__ == "__main__":
    unittest.main()
