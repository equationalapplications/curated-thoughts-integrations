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

# Cross-entry fixtures: the second name embeds a window of the first value
# (CodeRabbit review r4 MAJOR). Built by concatenation: no long literal.
V1 = "TOKEN_A" + "XT9f8e7d6c5b4a12345678"
GH = "ghp_" + "ZYXWVUTSRQPONMLKJIHG"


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

    def test_literal_key_in_compact_quoted_flow_mapping_warns(self):
        # CodeRabbit review: JSON-style flow mappings need no space after
        # the colon; the drop-in must still warn on `env: {"KEY":"..."}`.
        result = self.check(f'env: {{"OPENAI_API_KEY":"{PLANTED}"}}\n')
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

    def test_label_is_withheld_against_any_detected_value(self):
        # CodeRabbit review r4 MAJOR: one entry's name can embed a window
        # of another entry's secret; every output field is checked against
        # ALL detected values.
        result = self.check(
            f'hub:\n'
            f'  api_key: "{V1}"\n'
            f'  token_a: "ghp_ZYXWVUTSRQPONMLKJIHG"\n'
        )
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        for value in ("TOKEN_AXT9f8e7d6c5b4a12345678", "ghp_ZYXWVUTSRQPONMLKJIHG"):
            leaked = [i for i in range(len(value) - 3) if value[i : i + 4] in surfaces]
            self.assertEqual(leaked, [], f"window(s) of {value[:6]}... leaked")

    def test_unquoted_brace_reference_is_scanned_whole(self):
        # CodeRabbit review r4: the plain-value scan used to stop at the
        # closing brace, truncating ${VAR:-...} so the default escaped
        # the check.
        result = self.check(
            'dispatch_model: ${VAR:-sk-unquoted9f8e7d6c5b4aQQ}\n'
        )
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_block_scalar_prefix_under_any_name(self):
        # CodeRabbit review r4: a known-prefix value in a block scalar
        # fires whatever the key is called.
        result = self.check(
            'hub:\n'
            '  CUSTOM: |-\n'
            '    sk-or-v1-blockprefix9f8e7d6c5b4a\n'
        )
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_block_scalar_reference_default_is_evaluated(self):
        # CodeRabbit review r4: a ${{VAR:-default}} inside a block scalar
        # goes through the same classifier as an inline value.
        result = self.check(
            'env:\n'
            '  API_KEY: |-\n'
            '    ${VAR:-sk-blockref9f8e7d6c5b4aQQ}\n'
        )
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_env_dot_reference_default_is_evaluated(self):
        # CodeRabbit review r4: the docker placeholder form ${{env.VAR}} —
        # with or without a default — is a reference like ${{{
        # env:VAR}}}, so a secret default fires and a bare ref stays clean.
        result = self.check(
            'dispatch_model: ${env.OPENROUTER_API_KEY:-sk-envdot9f8e7d6c5b4aQQ}\n'
        )
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_name_overlapping_default_is_still_withheld(self):
        # T4 3-3 review cycle 2, MINOR 5: the narrowing must KEEP
        # withholding names that leak windows of the default text —
        # my_demo_key is lowercase so the 4-char window leak scan is
        # load-bearing: it shares the window "demo" with the default, so
        # the name stays withheld even though withholding now keys on the
        # default text rather than the whole reference.
        result = self.check(
            'env:\n  my_demo_key: ${X:-sk-demo...5b4a}\n'
        )
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        secret = "sk-demo...5b4a"
        leaked = [i for i in range(len(secret) - 3) if secret[i : i + 4] in surfaces]
        self.assertEqual(leaked, [], "window(s) of the default leaked")
        self.assertIn("name withheld", surfaces)

    def test_same_name_default_form_shows_the_name(self):
        # T4 3-3 review cycle 1, MAJOR 1: withholding keys on the DETECTED
        # secret (the default text), not the whole reference — the variable
        # name is not secret and must stay actionable.
        result = self.check(
            'env:\n  OPENROUTER_API_KEY: ${OPENROUTER_API_KEY:-sk-env...4aQQ}\n'
        )
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        self.assertIn("OPENROUTER_API_KEY", surfaces)
        self.assertNotIn("name withheld", surfaces)
        self.assertNotIn("sk-env...4aQQ", surfaces)

    def test_quoted_yaml_escapes_are_decoded(self):
        # CodeRabbit review r4: detection and redaction compare the value
        # YAML means, not the raw escaped text.
        result = self.check(
            'env:\n'
            '  API_KEY: "AAAA\\x54OKENBBBBCCDD11112222"\n'
            '  token_x: "ghp_ZYXWVUTSRQPONMLKJIHG"\n'
        )
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        decoded = "AAAATOKENBBBBCCDD11112222"
        leaked = [i for i in range(len(decoded) - 3) if decoded[i : i + 4] in surfaces]
        self.assertEqual(leaked, [], "window(s) of the decoded value leaked")

    def test_escape_decode_is_load_bearing(self):
        # CodeRabbit wave 2026-12-07: a fixture that only takes the
        # token-shaped branch AFTER \x54 decodes — the raw text carries a
        # backslash, so it is not token-shaped if decoding is removed.
        escaped = '"\\x54' + PLANTED[1:] + '"'
        result = self.check("env:\n  API_KEY: " + escaped + "\n")
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_out_of_range_unicode_escape_does_not_abort(self):
        # CodeRabbit wave 2026-12-07: a complete \U12345678 form exceeds
        # the Unicode range; it stays raw instead of raising ValueError.
        result = self.check('env:\n  API_KEY: "C:\\U12345678\\reports"\n')
        self.assertIsNotNone(result)

    def test_escaped_quote_value_is_read_complete(self):
        # CodeRabbit wave 2026-12-07: an escaped quote must not terminate
        # the scan early; the entry's value is YAML's full decoded value.
        self.dropin.write_text('env:\n  CMD: "echo \\"hi\\" && wait"\n', encoding="utf-8")
        entries = ct_doctor._config_credential_entries()
        values = [v for _, pairs in entries for _, _, v in pairs or []]
        self.assertEqual(values, ['echo "hi" && wait'])


if __name__ == "__main__":
    unittest.main()
