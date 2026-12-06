#!/usr/bin/env python3
"""Registration tests for the hermes plugin entry point (__init__.py.register).

The shipped-skills install test proves the SKILL.md files LAND on disk; this
module proves register() actually hands all four to the host (the T1.5-r1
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
