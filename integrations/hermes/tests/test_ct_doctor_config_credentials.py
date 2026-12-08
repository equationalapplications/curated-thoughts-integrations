#!/usr/bin/env python3
"""Tests for the `config-credentials` doctor check (issue #132).

The check is WARN-only, never writes, and must never echo any part of a
suspected secret. All fixtures are fake values in a tempfile dir.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
INTEGRATION = HERE.parent
sys.path.insert(0, str(INTEGRATION / "scripts"))

import ct_doctor  # noqa: E402

CHECK = "config-credentials"

# Fake bodies: mixed case + digits, unlikely to collide with ordinary output.
BODY = "Qz7Wv3Xk9Jm2Rb8Nt4Yp6Hd1Lc5Gf0Zq" * 3
OPENROUTER_FAKE = "sk-or-v1-" + BODY[:70]
TOKEN_FAKE = BODY[:32]
PLANTED = "TESTFAKESECRET9f8e7d6c5b4a"

# Fake default for ${VAR:-default} fixtures (CodeRabbit review r3).
# Built from PLANTED so no single long literal lands in the file
# (keeps the gitleaks generic-api-key rule quiet on test fixtures).
FAKE_DEFAULT = "exa" + PLANTED

# Cross-entry fixtures: the second name embeds a window of the first value
# (CodeRabbit review r4 MAJOR). Built by concatenation: no long literal.
V1 = "TOKEN_A" + "XT9f8e7d6c5b4a12345678"
GH = "ghp_" + "ZYXWVUTSRQPONMLKJIHG"

PREFIXES = (
    "sk-or-",
    "sk-",
    "sk-ant-",
    "ghp_",
    "gho_",
    "github_pat_",
    "glpat-",
    "xoxb-",
    "xoxp-",
    "xoxa-",
    "AKIA",
    "AIza",
    "hf_",
)


def mcp_env_config(name, value):
    return (
        "mcp_servers:\n"
        "  curated-thoughts:\n"
        "    command: curated-thoughts-mcp\n"
        "    env:\n"
        f'      {name}: "{value}"\n'
    )


def provider_config(value):
    return f'providers:\n  openrouter:\n    api_key: "{value}"\n'


class ConfigCredentialsTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ct-cred-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.config = self.home / ".hermes" / "config.yaml"
        self.config.parent.mkdir()

        env = mock.patch.dict(
            os.environ,
            {
                "HOME": str(self.home),
                "HERMES_CONFIG": str(self.config),
                "CURATED_BRAIN_DIR": str(self.home / ".brain"),
            },
        )
        env.start()
        self.addCleanup(env.stop)
        # HERMES_CONFIG is read at import; re-point the module global.
        path = mock.patch.object(ct_doctor, "HERMES_CONFIG", self.config)
        path.start()
        self.addCleanup(path.stop)

    def write(self, text):
        self.config.write_text(text, encoding="utf-8")

    def check(self):
        return ct_doctor.check_config_credentials()

    def assert_redacted(self, secret, output):
        # Report the window offset only, so a failure does not echo more.
        leaked = [
            i for i in range(len(secret) - 3) if secret[i : i + 4] in output
        ]
        self.assertEqual(leaked, [], "4-char window(s) of the secret leaked")

    def test_benign_credential_word_names_stay_clean(self):
        # Whole-word token rule (Opus delta review r1 MAJOR 2): names that
        # merely CONTAIN a credential word must not fire. `hockey` guards
        # the KEY suffix against any future endswith-style shortcut.
        body = "".join(
            f'      {name}: "{TOKEN_FAKE}"\n'
            for name in (
                "DISPATCH_MODEL", "tokenizer", "author", "monkey",
                "hotkey", "compat", "spatial", "hockey",
            )
        )
        self.write("mcp_servers:\n  model-hub:\n    env:\n" + body)
        self.assertEqual(self.check().status, ct_doctor.PASS)

    def test_compound_credential_names_still_warn(self):
        # camelCase, separator boundaries and glued compounds still warn
        # (compounds: Opus delta review r2 MAJOR 1).
        body = "".join(
            f'      {name}: "{TOKEN_FAKE}"\n'
            for name in ("apiKey", "AUTH-TOKEN", "authtoken", "OPENAI_APIKEY")
        )
        self.write("mcp_servers:\n  hub:\n    env:\n" + body)
        self.assertEqual(self.check().status, ct_doctor.WARN)

    def test_name_substring_of_value_is_withheld(self):
        # CodeRabbit review r2: printing the name would leak a substring
        # of the value; the label withholds it on both output surfaces.
        value = "SERVICE_TOKENQz7Wv3Xk9Jm2Rb8Nt4Yp6Hd1Lc5"
        self.write(f'mcp_servers:\n  alpha:\n    env:\n      SERVICE_TOKEN: "{value}"\n')
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        leaked = [i for i in range(len(value) - 3) if value[i : i + 4] in surfaces]
        self.assertEqual(leaked, [], "window(s) of the value leaked via the name")

    def test_partial_name_value_overlap_is_withheld(self):
        # Opus delta review r3 MAJOR 1: a name that merely SHARES a
        # 4-character window with the value (API_TOKEN vs sk_TOKE...) is
        # withheld too — printing it would emit windows of the secret.
        value = "sk_TOKE9f8e7d6c5b4aOKENzz"
        self.write(f'mcp_servers:\n  alpha:\n    env:\n      API_TOKEN: "{value}"\n')
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        self.assertNotIn("API_TOKEN", surfaces)
        leaked = [i for i in range(len(value) - 3) if value[i : i + 4] in surfaces]
        self.assertEqual(leaked, [], "window(s) of the value leaked via the name")

    def test_config_read_in_full(self):
        # CodeRabbit review r2: a truncated read reported clean while the
        # unread tail held a real key.
        filler = "# " + ("x" * 300_000) + "\n"
        self.write(
            filler + f'mcp_servers:\n  alpha:\n    env:\n      api_key: "{TOKEN_FAKE}"\n'
        )
        self.assertEqual(self.check().status, ct_doctor.WARN)

    def assert_warns(self, text, key_name, secret):
        self.write(text)
        result = self.check()
        self.assertEqual(result.name, CHECK)
        self.assertEqual(result.status, ct_doctor.WARN)
        output = json.dumps(result.as_dict()) + ct_doctor.format_text([result])
        self.assertIn(str(self.config), f"{result.detail}\n{result.hint}")
        self.assertIn(key_name, f"{result.detail}\n{result.hint}")
        self.assert_redacted(secret, output)
        self.assertEqual(
            self.config.read_text(encoding="utf-8"), text, "check wrote config"
        )
        return result

    def assert_clean(self, text):
        self.write(text)
        result = self.check()
        self.assertEqual(result.name, CHECK)
        self.assertEqual(result.status, ct_doctor.PASS, result.detail)
        self.assertEqual(ct_doctor.exit_code_for([result]), 0)


class DetectionTests(ConfigCredentialsTestCase):
    def test_openrouter_key_in_mcp_server_env_warns(self):
        result = self.assert_warns(
            mcp_env_config("OPENROUTER_API_KEY", OPENROUTER_FAKE),
            "OPENROUTER_API_KEY",
            OPENROUTER_FAKE,
        )
        self.assertIn("curated-thoughts", result.detail)

    def test_openrouter_key_in_provider_api_key_warns(self):
        self.assert_warns(
            provider_config(OPENROUTER_FAKE), "api_key", OPENROUTER_FAKE
        )

    def test_token_rule_warns_on_credential_key_name(self):
        self.assert_warns(
            mcp_env_config("MY_AUTH_TOKEN", TOKEN_FAKE),
            "MY_AUTH_TOKEN",
            TOKEN_FAKE,
        )

    def test_each_known_prefix_warns_on_arbitrary_key_name(self):
        for prefix in PREFIXES:
            with self.subTest(prefix=prefix):
                secret = prefix + BODY[:30]
                self.assert_warns(
                    mcp_env_config("WEIRD_NAME", secret), "WEIRD_NAME", secret
                )


class CleanTests(ConfigCredentialsTestCase):
    def assert_clean_values(self, values, name="OPENROUTER_API_KEY"):
        for value in values:
            with self.subTest(name=name, value=value):
                self.assert_clean(mcp_env_config(name, value))

    def test_placeholder_forms_are_clean(self):
        values = (
            "${OPENROUTER_API_KEY}",
            "${OPENROUTER_API_KEY:-default}",
            "${env:OPENROUTER_API_KEY}",
        )
        self.assert_clean_values(values)
        for value in values:
            with self.subTest(surface="provider", value=value):
                self.assert_clean(provider_config(value))

    def test_empty_value_is_clean(self):
        self.assert_clean_values(("",))

    def test_benign_tokens_are_clean_case_insensitively(self):
        words = ("ollama", "none", "local", "true", "false", "unset")
        self.assert_clean_values(
            [form for w in words for form in (w, w.upper(), w.title())]
        )

    def test_url_and_path_values_are_clean(self):
        self.assert_clean_values(
            (
                "https://example.invalid/v1/abc123def456ghi789",
                "/opt/keys/openrouter-key-file-2026",
                "~/keys/openrouter-key-file-2026",
            )
        )

    def test_model_id_is_clean(self):
        self.assert_clean_values(("claude-3-5-sonnet-20241022",), name="MODEL")

    def test_uuid_is_clean(self):
        uuid = "3f2b8c1a-9d4e-4a7b-8c6f-1e5d2a9b7c40"
        # Under a credential key name, so the UUID exclusion is what passes it.
        self.assert_clean_values((uuid,))
        self.assert_clean_values((uuid,), name="CONFIG_ID")

    def test_token_charset_under_non_credential_name_is_clean(self):
        for name in ("MODEL", "DEFAULT_MODEL"):
            self.assert_clean_values((TOKEN_FAKE,), name=name)


def _stub(name):
    return ct_doctor.CheckResult(name, ct_doctor.PASS, "stub")


class CliTestCase(ConfigCredentialsTestCase):
    """Drive the real `check` CLI and check list with every other check stubbed.

    Stubbing keeps the run hermetic (no sidecar spawn, no host probing) and
    makes the exit code depend on config-credentials alone.
    """

    def setUp(self):
        super().setUp()
        stubs = {
            "check_sidecar_binary": "sidecar-binary",
            "check_sidecar_identity": "sidecar-identity",
            "check_brain_dir": "brain-dir",
            "check_vault": "vault",
            "check_embedding": "embedding-backend",
            "check_sidecar_env": "sidecar-env",
            "_check_registration": "hermes-registration",
            "check_import_preflight": "import-preflight",
            "check_version_compat": "version-compat",
            "check_registry_liveness": "registry-liveness",
            "check_install_drift": "install-drift",
        }
        for func, name in stubs.items():
            patcher = mock.patch.object(
                ct_doctor, func, return_value=_stub(name)
            )
            patcher.start()
            self.addCleanup(patcher.stop)
        probe = mock.patch.object(
            ct_doctor,
            "_probe_sidecar",
            return_value=(_stub("sidecar-mcp"), None),
        )
        probe.start()
        self.addCleanup(probe.stop)

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ct_doctor.main(["check", *args])
        return code, out.getvalue(), err.getvalue()

    def credential_status(self, json_stdout):
        checks = json.loads(json_stdout)["checks"]
        found = [c["status"] for c in checks if c["name"] == CHECK]
        self.assertEqual(len(found), 1, f"{CHECK} not registered exactly once")
        return found[0]


class RedactionTests(CliTestCase):
    def test_planted_secret_never_appears_in_human_or_json_output(self):
        shapes = {
            "OPENROUTER_API_KEY": mcp_env_config("OPENROUTER_API_KEY", PLANTED),
            "api_key": provider_config(PLANTED),
        }
        for key_name, text in shapes.items():
            for args in ((), ("--json",)):
                with self.subTest(key=key_name, args=args):
                    self.write(text)
                    _code, out, err = self.run_cli(*args)
                    self.assert_redacted(PLANTED, out + err)
                    self.assertIn(CHECK, out)
                    # The --json output escapes backslashes; the human text
                    # does not — expect the path in the form that surface uses.
                    if "--json" in args:
                        self.assertIn(json.dumps(str(self.config))[1:-1], out)
                    else:
                        self.assertIn(str(self.config), out)
                    self.assertIn(key_name, out)


    def test_name_overlapping_default_is_still_withheld(self):
        # T4 3-3 review cycle 2, MINOR 5: the narrowing must KEEP
        # withholding names that leak windows of the default text —
        # my_demo_key is lowercase so the 4-char window leak scan is
        # load-bearing: it shares the window "demo" with the default, so
        # the name stays withheld even though withholding now keys on the
        # default text rather than the whole reference.
        self.write(
            'mcp_servers:\n  hub:\n    env:\n'
            '      my_demo_key: ${X:-sk-demo...5b4a}\n'
        )
        result = self.check()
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
        self.write(
            'mcp_servers:\n  hub:\n    env:\n'
            '      OPENROUTER_API_KEY: ${OPENROUTER_API_KEY:-sk-env...4aQQ}\n'
        )
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        self.assertIn("OPENROUTER_API_KEY", surfaces)
        self.assertNotIn("name withheld", surfaces)
        self.assertNotIn("sk-env...4aQQ", surfaces)


class ExitCodeTests(CliTestCase):
    def test_warn_only_run_exits_2(self):
        self.write(mcp_env_config("OPENROUTER_API_KEY", OPENROUTER_FAKE))
        code, out, _err = self.run_cli("--json")
        self.assertEqual(self.credential_status(out), ct_doctor.WARN)
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)["exit_code"], 2)

    def test_clean_run_exits_0(self):
        self.write(
            mcp_env_config("OPENROUTER_API_KEY", "${OPENROUTER_API_KEY}")
        )
        code, out, _err = self.run_cli("--json")
        self.assertEqual(self.credential_status(out), ct_doctor.PASS)
        self.assertEqual(code, 0)

    def test_default_ref_with_secret_default_warns(self):
        # CodeRabbit review r3 MAJOR: ${VAR:-default} is only as clean as
        # its default text — the inner name and default go through the same
        # rules as a literal pair.
        value = "exa123456789012345678901234"
        self.write(
            f'mcp_servers:\n  alpha:\n    env:\n'
            f'      DISPATCH_MODEL: "${{API_KEY:-{value}}}"\n'
        )
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        leaked = [i for i in range(len(value) - 3) if value[i : i + 4] in surfaces]
        self.assertEqual(leaked, [], "window(s) of the default leaked")

    def test_default_ref_with_benign_default_stays_clean(self):
        value = "ollama"
        self.write(
            f'mcp_servers:\n  alpha:\n    env:\n'
            f'      DISPATCH_MODEL: "${{API_KEY:-{value}}}"\n'
        )
        result = self.check()
        self.assertEqual(result.status, ct_doctor.PASS)

    def test_block_scalar_value_is_scanned(self):
        # CodeRabbit review r3: `api_key: |-` keeps the literal on the
        # following lines; the single-line scan only sees the indicator.
        self.write(
            'providers:\n  openrouter:\n'
            '    api_key: |-\n'
            f'      {FAKE_DEFAULT}\n'
        )
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        leaked = [i for i in range(len(FAKE_DEFAULT) - 3) if FAKE_DEFAULT[i : i + 4] in surfaces]
        self.assertEqual(leaked, [], "window(s) of the block scalar leaked")

    def test_label_is_withheld_against_any_detected_value(self):
        # CodeRabbit review r4 MAJOR: one entry's name can embed a window
        # of another entry's secret; every output field is checked against
        # ALL detected values.
        self.write(
            'mcp_servers:\n  hub:\n    env:\n'
            f'      API_KEY: "{V1}"\n'
            f'      TOKEN_A: "{GH}"\n'
        )
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        for value in ("TOKEN_AXT9f8e7d6c5b4a12345678", "ghp_ZYXWVUTSRQPONMLKJIHG"):
            leaked = [i for i in range(len(value) - 3) if value[i : i + 4] in surfaces]
            self.assertEqual(leaked, [], f"window(s) of {value[:6]}... leaked")

    def test_unquoted_brace_reference_is_scanned_whole(self):
        # CodeRabbit review r4: the plain-value scan used to stop at the
        # closing brace, truncating ${VAR:-...} so the default escaped
        # the check.
        self.write(
            'mcp_servers:\n  hub:\n    env:\n'
            '      DISPATCH_MODEL: ${VAR:-sk-unquoted9f8e7d6c5b4aQQ}\n'
        )
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_block_scalar_prefix_under_any_name(self):
        # CodeRabbit review r4: a known-prefix value in a block scalar
        # fires whatever the key is called.
        self.write(
            'mcp_servers:\n  hub:\n    env:\n'
            '      CUSTOM: |-\n'
            '        sk-or-v1-blockprefix9f8e7d6c5b4a\n'
        )
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_block_scalar_reference_default_is_evaluated(self):
        # CodeRabbit review r4: a ${{VAR:-default}} inside a block scalar
        # goes through the same classifier as an inline value.
        self.write(
            'mcp_servers:\n  hub:\n    env:\n'
            '      API_KEY: |-\n'
            '        ${VAR:-sk-blockref9f8e7d6c5b4aQQ}\n'
        )
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_env_dot_reference_default_is_evaluated(self):
        # CodeRabbit review r4: the docker placeholder form ${{env.VAR}} —
        # with or without a default — is a reference like ${{{
        # env:VAR}}}, so a secret default fires and a bare ref stays clean.
        self.write(
            'mcp_servers:\n  hub:\n    env:\n'
            '      DISPATCH_MODEL: ${env.OPENROUTER_API_KEY:-sk-envdot9f8e7d6c5b4aQQ}\n'
        )
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_quoted_yaml_escapes_are_decoded(self):
        # CodeRabbit review r4: detection and redaction compare the value
        # YAML means, not the raw escaped text.
        self.write(
            'mcp_servers:\n  hub:\n    env:\n'
            '      API_KEY: "AAAA\\x54OKENBBBBCCDD11112222"\n'
            '      TOKEN_X: "ghp_ZYXWVUTSRQPONMLKJIHG"\n'
        )
        result = self.check()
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
        self.write("mcp_servers:\n  hub:\n    env:\n      API_KEY: " + escaped + "\n")
        result = self.check()
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_out_of_range_unicode_escape_does_not_abort(self):
        # CodeRabbit wave 2026-12-07: a complete \U12345678 form exceeds
        # the Unicode range; it stays raw instead of raising ValueError.
        self.write('mcp_servers:\n  hub:\n    env:\n      API_KEY: "C:\\U12345678\\reports"\n')
        result = self.check()
        self.assertIsNotNone(result)

    def test_escaped_quote_value_is_read_complete(self):
        # CodeRabbit wave 2026-12-07: an escaped quote must not terminate
        # the scan early; the entry's value is YAML's full decoded value.
        self.write('mcp_servers:\n  hub:\n    env:\n      CMD: "echo \\"hi\\" && wait"\n')
        entries = ct_doctor._config_credential_entries()
        values = [v for _, pairs in entries for _, _, v in pairs or []]
        self.assertIn('echo "hi" && wait', values)


if __name__ == "__main__":
    unittest.main()
