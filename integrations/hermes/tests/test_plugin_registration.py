#!/usr/bin/env python3
"""Registration tests for the hermes plugin entry point (__init__.py.register).

The shipped-skills install test proves the SKILL.md files LAND on disk; this
module proves register() actually hands all five to the host (the T1.5-r1
review BLOCKER: a SKILLS-tuple omission would silently ship a skill no
session can invoke).

Run directly:  python3 tests/test_plugin_registration.py
Or:            python3 -m unittest discover -s tests
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
INTEGRATION = HERE.parent
sys.path.insert(0, str(INTEGRATION / "scripts"))

import ct_registry_evidence  # noqa: E402

_SPEC = importlib.util.spec_from_file_location(
    "ct_hermes_plugin_under_test", str(INTEGRATION / "__init__.py")
)
assert _SPEC is not None and _SPEC.loader is not None
plugin = importlib.util.module_from_spec(_SPEC)
sys.modules.setdefault(_SPEC.name, plugin)
_SPEC.loader.exec_module(plugin)


class _FakeCtx:
    """Records register_skill calls; tolerates every register_hook shape."""

    def __init__(self):
        self.skills: list[str] = []
        self.hooks: list[str] = []

    def register_skill(self, name, _path):
        self.skills.append(name)

    def register_hook(self, name, _callback):
        self.hooks.append(name)


class _ManifestCtx(_FakeCtx):
    def __init__(self):
        super().__init__()
        self.manifest = type("M", (), {"name": "ct-test", "version": "9.9"})()


class _NoManifestCtx(_FakeCtx):
    pass


class EvidenceRecordingTests(unittest.TestCase):
    def test_manifest_ctx_records_version_and_skills(self):
        import json, os, tempfile
        sys.path.insert(0, str(INTEGRATION / "scripts"))
        with tempfile.TemporaryDirectory() as td:
            old = os.environ.get("HERMES_HOME")
            os.environ["HERMES_HOME"] = td
            try:
                plugin.register(_ManifestCtx())
            finally:
                if old is None:
                    os.environ.pop("HERMES_HOME", None)
                else:
                    os.environ["HERMES_HOME"] = old
            files = list(Path(td).rglob("registrations.jsonl"))
            self.assertEqual(len(files), 1)
            rec = json.loads(files[0].read_text().splitlines()[-1])
            self.assertEqual(rec["version"], "9.9")
            self.assertEqual(rec["skills"],
                             sorted(f"ct-test:{s}" for s in plugin.SKILLS))
            # siblings are preloaded under the test runner -> sentinel is legal
            self.assertEqual(rec["script_hashes"],
                             ct_registry_evidence._LOADED_SCRIPT_HASHES)
            if isinstance(rec["script_hashes"], dict):
                self.assertNotIn("__init__.py", rec["script_hashes"])

    def test_no_manifest_records_plugin_yaml_version(self):
        import json, os, tempfile
        with tempfile.TemporaryDirectory() as td:
            old = os.environ.get("HERMES_HOME")
            os.environ["HERMES_HOME"] = td
            try:
                plugin.register(_NoManifestCtx())
            finally:
                if old is None:
                    os.environ.pop("HERMES_HOME", None)
                else:
                    os.environ["HERMES_HOME"] = old
            rec = json.loads(next(Path(td).rglob("registrations.jsonl")).read_text().splitlines()[-1])
        want = next(l.split(":", 1)[1].strip() for l in
                    (INTEGRATION / "plugin.yaml").read_text().splitlines()
                    if l.startswith("version:"))
        self.assertEqual(rec["version"], want)

    def test_no_manifest_does_not_skip_skills(self):
        ctx = _NoManifestCtx()
        plugin.register(ctx)
        self.assertEqual(sorted(ctx.skills), sorted(plugin.SKILLS))


class RegisterSkillTests(unittest.TestCase):
    def test_registers_exactly_the_five_shipped_skills(self):
        ctx = _FakeCtx()
        plugin.register(ctx)
        self.assertEqual(
            sorted(ctx.skills),
            [
                "curated-thoughts-areas",
                "curated-thoughts-executive",
                "curated-thoughts-ops",
                "curated-thoughts-sidecar",
                "curated-thoughts-usage",
            ],
        )
        self.assertEqual(sorted(ctx.skills), sorted(plugin.SKILLS))

    def test_skills_tuple_matches_the_shipped_tree(self):
        shipped = sorted(
            p.name
            for p in (INTEGRATION / "skills").iterdir()
            if p.is_dir() and (p / "SKILL.md").is_file()
        )
        self.assertEqual(sorted(plugin.SKILLS), shipped)


if __name__ == "__main__":
    unittest.main()
