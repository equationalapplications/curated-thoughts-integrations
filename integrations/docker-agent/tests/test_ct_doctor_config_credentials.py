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
# Fake body: mixed case + digits, 26 chars, letters + digits, not a UUID.
BENIGN_VALUE = "Qz7Wv3Xk9Jm2Rb8Nt4Yp6Hd1Lc5"

# Fake default for ${VAR:-default} fixtures (CodeRabbit review r3).
# Built from PLANTED so no single long literal lands in the file
# (keeps the gitleaks generic-api-key rule quiet on test fixtures).
FAKE_DEFAULT = "exa" + PLANTED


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
        result = self.check(env_block(PLANTED))
        output = repr(result.as_dict())
        self.assertNotIn(PLANTED, output)
        # repr() of the dict escapes backslashes — compare the escaped form
        # so the assertion holds on Windows paths too.
        self.assertIn(repr(str(self.dropin))[1:-1], output)
        self.assertIn("OPENAI_API_KEY", output)
        # Spec redaction rule: any 4-character window of the secret, in the
        # JSON surface (repr of the result dict) and the human surface.
        leaked = [
            i for i in range(len(PLANTED) - 3) if PLANTED[i : i + 4] in output
        ]
        self.assertEqual(leaked, [], "4-char window(s) of the secret leaked")
        human = f"{result.detail}\n{result.hint}"
        leaked = [
            i for i in range(len(PLANTED) - 3) if PLANTED[i : i + 4] in human
        ]
        self.assertEqual(leaked, [], "4-char window(s) of the secret leaked")

    def test_benign_credential_word_names_stay_clean(self):
        # Whole-word token rule (Opus delta review r1 MAJOR 2): names that
        # merely CONTAIN a credential word must not fire. `hockey` guards
        # the KEY suffix against any future endswith-style shortcut.
        body = "".join(
            f'  {name}: "{BENIGN_VALUE}"\n'
            for name in (
                "DISPATCH_MODEL", "tokenizer", "author", "monkey",
                "hotkey", "compat", "spatial", "hockey",
            )
        )
        self.assertEqual(
            self.check("env:\n" + body).status, ct_doctor.PASS
        )

    def test_compound_credential_names_still_warn(self):
        # camelCase, separator boundaries and glued compounds still warn
        # (compounds: Opus delta review r2 MAJOR 1).
        body = "".join(
            f'  {name}: "{PLANTED}"\n'
            for name in ("apiKey", "AUTH-TOKEN", "authtoken", "OPENAI_APIKEY")
        )
        self.assertEqual(self.check("env:\n" + body).status, ct_doctor.WARN)

    def test_name_substring_of_value_is_withheld(self):
        # CodeRabbit review r2: printing the name would leak a substring
        # of the value; the label withholds it on both output surfaces.
        value = "SERVICE_TOKENQz7Wv3Xk9Jm2Rb8Nt4Yp6Hd1Lc5"
        result = self.check(f'env:\n  SERVICE_TOKEN: "{value}"\n')
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        leaked = [i for i in range(len(value) - 3) if value[i : i + 4] in surfaces]
        self.assertEqual(leaked, [], "window(s) of the value leaked via the name")

    def test_partial_name_value_overlap_is_withheld(self):
        # Opus delta review r3 MAJOR 1: a name that merely SHARES a
        # 4-character window with the value (API_TOKEN vs sk_TOKE...) is
        # withheld too — printing it would emit windows of the secret.
        value = "sk_TOKE9f8e7d6c5b4aOKENzz"
        result = self.check(f'env:\n  API_TOKEN: "{value}"\n')
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        self.assertNotIn("API_TOKEN", surfaces)
        leaked = [i for i in range(len(value) - 3) if value[i : i + 4] in surfaces]
        self.assertEqual(leaked, [], "window(s) of the value leaked via the name")

    def test_dropin_read_in_full(self):
        # CodeRabbit review r2: a truncated read reported clean while the
        # unread tail held a real key.
        filler = "# " + ("x" * 300_000) + "\n"
        result = self.check(filler + f'env:\n  api_key: "{PLANTED}"\n')
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_default_ref_with_secret_default_warns(self):
        # CodeRabbit review r3 MAJOR: ${VAR:-default} is only as clean as
        # its default text — the inner name and default go through the same
        # rules as a literal pair.
        value = "exa123456789012345678901234"
        result = self.check(
            f'dispatch_model: "${{API_KEY:-{value}}}"\n'
        )
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        leaked = [i for i in range(len(value) - 3) if value[i : i + 4] in surfaces]
        self.assertEqual(leaked, [], "window(s) of the default leaked")

    def test_default_ref_with_benign_default_stays_clean(self):
        value = "ollama"
        result = self.check(
            f'dispatch_model: "${{API_KEY:-{value}}}"\n'
        )
        self.assertEqual(result.status, ct_doctor.PASS)

    def test_block_scalar_value_is_scanned(self):
        # CodeRabbit review r3: `api_key: |-` keeps the literal on the
        # following lines; the single-line scan only sees the indicator.
        result = self.check(
            'openrouter:\n'
            '  api_key: |-\n'
            f'    {FAKE_DEFAULT}\n'
        )
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        leaked = [i for i in range(len(FAKE_DEFAULT) - 3) if FAKE_DEFAULT[i : i + 4] in surfaces]
        self.assertEqual(leaked, [], "window(s) of the block scalar leaked")


if __name__ == "__main__":
    unittest.main()
