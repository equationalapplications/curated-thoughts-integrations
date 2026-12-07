#!/usr/bin/env python3
"""Mirror tests for the `config-credentials` doctor check (issue #132).

All fixtures are fake values in a tempfile dir.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))

import ct_doctor  # noqa: E402

PLANTED = "TESTFAKESECRET9f8e7d6c5b4a"


def servers(value):
    return {"mcpServers": {"curated-thoughts": {"env": {"OPENAI_API_KEY": value}}}}


class ConfigCredentialsTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ct-cred-")
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name) / ".claude.json"
        patcher = mock.patch.object(ct_doctor, "CLAUDE_CONFIG", self.config)
        patcher.start()
        self.addCleanup(patcher.stop)

    def check(self, data):
        self.config.write_text(json.dumps(data), encoding="utf-8")
        return ct_doctor.check_config_credentials()

    def test_literal_key_in_user_scope_warns(self):
        result = self.check(servers(PLANTED))
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_literal_key_in_project_scope_warns(self):
        result = self.check({"projects": {str(Path.cwd()): servers(PLANTED)}})
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_placeholder_is_clean(self):
        result = self.check(servers("${OPENAI_API_KEY}"))
        self.assertEqual(result.status, ct_doctor.PASS)

    def test_value_is_redacted(self):
        result = self.check(servers(PLANTED))
        output = repr(result.as_dict())
        self.assertNotIn(PLANTED, output)
        # repr() of the dict escapes backslashes — compare the escaped form
        # so the assertion holds on Windows paths too.
        self.assertIn(repr(str(self.config))[1:-1], output)
        self.assertIn("OPENAI_API_KEY", output)


if __name__ == "__main__":
    unittest.main()
