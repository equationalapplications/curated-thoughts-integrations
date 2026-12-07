#!/usr/bin/env python3
"""Mirror tests for the `config-credentials` doctor check (issue #132).

All fixtures are fake values in a tempfile dir.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))

import ct_doctor  # noqa: E402

PLANTED = "TESTFAKESECRET9f8e7d6c5b4a"


def env_block(value):
    return f'env:\n  OPENAI_API_KEY: "{value}"\n'


class ConfigCredentialsTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ct-cred-")
        self.addCleanup(tmp.cleanup)
        self.dropin = Path(tmp.name) / "hooks.d" / ct_doctor.DROPIN_NAME
        self.dropin.parent.mkdir()
        patcher = mock.patch.object(ct_doctor, "DROPIN_PATH", self.dropin)
        patcher.start()
        self.addCleanup(patcher.stop)

    def check(self, text):
        self.dropin.write_text(text, encoding="utf-8")
        return ct_doctor.check_config_credentials()

    def test_literal_key_in_env_block_warns(self):
        self.assertEqual(self.check(env_block(PLANTED)).status, ct_doctor.WARN)

    def test_literal_key_in_flow_scalar_warns(self):
        result = self.check(f"hook: {{api_key: {PLANTED}}}\n")
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_placeholder_is_clean(self):
        result = self.check(env_block("${OPENAI_API_KEY}"))
        self.assertEqual(result.status, ct_doctor.PASS)

    def test_value_is_redacted(self):
        output = repr(self.check(env_block(PLANTED)).as_dict())
        self.assertNotIn(PLANTED, output)
        # repr() of the dict escapes backslashes — compare the escaped form
        # so the assertion holds on Windows paths too.
        self.assertIn(repr(str(self.dropin))[1:-1], output)
        self.assertIn("OPENAI_API_KEY", output)


if __name__ == "__main__":
    unittest.main()
