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
# Fake body: mixed case + digits, 26 chars, letters + digits, not a UUID.
BENIGN_VALUE = "Qz7Wv3Xk9Jm2Rb8Nt4Yp6Hd1Lc5"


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

    def test_name_overlapping_default_is_still_withheld(self):
        # T4 3-3 review cycle 2, MINOR 5: the narrowing must KEEP
        # withholding names that leak windows of the default text —
        # my_demo_key is lowercase so the 4-char window leak scan is
        # load-bearing: it shares the window "demo" with the default, so
        # the name stays withheld even though withholding now keys on the
        # default text rather than the whole reference.
        result = self.check(
            {"mcpServers": {"curated-thoughts": {"env": {
                "my_demo_key": "${X:-sk-demo...5b4a}",
            }}}}
        )
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        secret = "sk-demo...5b4a"
        leaked = [i for i in range(len(secret) - 3) if secret[i : i + 4] in surfaces]
        self.assertEqual(leaked, [], "window(s) of the default leaked")
        self.assertIn("name withheld", surfaces)

    def test_projects_key_with_nul_does_not_traceback(self):
        # T4 3-3 review cycle 2 MINOR 2 + cycle 3 MINOR 2: a projects key
        # with an embedded NUL raises ValueError inside Path.resolve(); the
        # guarded fallbacks keep the doctor running instead of aborting.
        result = self.check({
            "mcpServers": {"curated-thoughts": {"env": {
                "my_demo_key": "${X:-sk-demo...5b4a}",
            }}},
            "projects": {"a\u0000b": {"mcpServers": {}}},
        })
        # No traceback, the check completes, and the detected default still
        # warns (its name is withheld per the overlap rule).
        self.assertIsNotNone(result)
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_same_name_default_form_shows_the_name(self):
        # T4 3-3 review cycle 1, MAJOR 1: withholding keys on the DETECTED
        # secret (the default text), not the whole reference — the variable
        # name is not secret and must stay actionable.
        result = self.check(
            {"mcpServers": {"curated-thoughts": {"env": {
                "OPENROUTER_API_KEY": "${OPENROUTER_API_KEY:-sk-env...4aQQ}",
            }}}}
        )
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        self.assertIn("OPENROUTER_API_KEY", surfaces)
        self.assertNotIn("name withheld", surfaces)
        self.assertNotIn("sk-env...4aQQ", surfaces)

    def test_placeholder_is_clean(self):
        result = self.check(servers("${OPENAI_API_KEY}"))
        self.assertEqual(result.status, ct_doctor.PASS)

    def test_benign_credential_word_names_stay_clean(self):
        # Whole-word token rule (Opus delta review r1 MAJOR 2): names that
        # merely CONTAIN a credential word must not fire.
        env = {
            "DISPATCH_MODEL": BENIGN_VALUE,
            "tokenizer": BENIGN_VALUE,
            "author": BENIGN_VALUE,
            "monkey": BENIGN_VALUE,
            "hotkey": BENIGN_VALUE,
            "compat": BENIGN_VALUE,
            "spatial": BENIGN_VALUE,
        }
        result = self.check({"mcpServers": {"model-hub": {"env": env}}})
        self.assertEqual(result.status, ct_doctor.PASS)

    def test_project_mcp_json_is_scanned(self):
        # Opus delta review r1 MINOR 3: <cwd>/.mcp.json project scope.
        with tempfile.TemporaryDirectory(prefix="ct-cc-proj-") as proj:
            mcp_json = Path(proj) / ".mcp.json"
            mcp_json.write_text(json.dumps(servers(PLANTED)), encoding="utf-8")
            self.config.write_text("{}", encoding="utf-8")
            result = ct_doctor.check_config_credentials(cwd=proj)
        self.assertEqual(result.status, ct_doctor.WARN)
        self.assertIn(".mcp.json", result.detail)
        output = repr(result.as_dict())
        leaked = [
            i for i in range(len(PLANTED) - 3) if PLANTED[i : i + 4] in output
        ]
        self.assertEqual(leaked, [], "4-char window(s) of the secret leaked")
        human = f"{result.detail}\n{result.hint}"
        leaked = [
            i for i in range(len(PLANTED) - 3) if PLANTED[i : i + 4] in human
        ]
        self.assertEqual(leaked, [], "4-char window(s) of the secret leaked")

    def test_cwd_narrows_project_scope(self):
        # projects[<cwd>] must honour the cwd argument, not os.getcwd()
        # (Opus delta review r1 MINOR 3).
        with tempfile.TemporaryDirectory(prefix="ct-cc-cwd-") as proj:
            self.config.write_text(
                json.dumps({"projects": {proj: servers(PLANTED)}}),
                encoding="utf-8",
            )
            self.assertEqual(
                ct_doctor.check_config_credentials(cwd=proj).status,
                ct_doctor.WARN,
            )
            with tempfile.TemporaryDirectory(prefix="ct-cc-other-") as other:
                self.assertEqual(
                    ct_doctor.check_config_credentials(cwd=other).status,
                    ct_doctor.PASS,
                )

    def test_compound_credential_names_still_warn(self):
        # camelCase, separator boundaries and glued compounds still warn
        # (compounds: Opus delta review r2 MAJOR 1).
        env = {
            "apiKey": PLANTED,
            "AUTH-TOKEN": PLANTED,
            "authtoken": PLANTED,
            "OPENAI_APIKEY": PLANTED,
        }
        result = self.check({"mcpServers": {"hub": {"env": env}}})
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_value_is_redacted(self):
        result = self.check(servers(PLANTED))
        output = repr(result.as_dict())
        self.assertNotIn(PLANTED, output)
        # repr() of the dict escapes backslashes — compare the escaped form
        # so the assertion holds on Windows paths too.
        self.assertIn(repr(str(self.config))[1:-1], output)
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

    def test_name_substring_of_value_is_withheld(self):
        # CodeRabbit review r2: printing the name would leak a substring
        # of the value; the label withholds it on both output surfaces.
        value = "SERVICE_TOKENQz7Wv3Xk9Jm2Rb8Nt4Yp6Hd1Lc5"
        result = self.check({"mcpServers": {"hub": {"env": {"SERVICE_TOKEN": value}}}})
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        leaked = [i for i in range(len(value) - 3) if value[i : i + 4] in surfaces]
        self.assertEqual(leaked, [], "window(s) of the value leaked via the name")

    def test_partial_name_value_overlap_is_withheld(self):
        # Opus delta review r3 MAJOR 1: a name that merely SHARES a
        # 4-character window with the value (API_TOKEN vs sk_TOKE...) is
        # withheld too — printing it would emit windows of the secret.
        value = "sk_TOKE9f8e7d6c5b4aOKENzz"
        result = self.check({"mcpServers": {"hub": {"env": {"API_TOKEN": value}}}})
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        self.assertNotIn("API_TOKEN", surfaces)
        leaked = [i for i in range(len(value) - 3) if value[i : i + 4] in surfaces]
        self.assertEqual(leaked, [], "window(s) of the value leaked via the name")


    def test_config_read_in_full_beyond_256k(self):
        # Opus r4 MAJOR 1: the 256 KiB full-read fix targets the project
        # .mcp.json, not the user config (b5535f1 caps that read at 64 MiB,
        # so an oversized user config correctly surfaces as unread). Plant
        # the key past the default limit in <cwd>/.mcp.json.
        env = {"OPENAI_API_KEY": PLANTED}
        body = {"pad": "x" * (300 * 1024), "mcpServers": {"hub": {"env": env}}}
        with tempfile.TemporaryDirectory(prefix="ct-cc-256k-") as proj:
            (Path(proj) / ".mcp.json").write_text(
                json.dumps(body), encoding="utf-8"
            )
            result = ct_doctor.check_config_credentials(cwd=proj)
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_unparsed_project_file_shown_on_warn(self):
        # Opus delta review r3 MINOR 2: the unread note must appear on WARN
        # too, not only on PASS — a broken sibling file is never silent.
        self.config.write_text(json.dumps(servers(PLANTED)), encoding="utf-8")
        with tempfile.TemporaryDirectory(prefix="ct-mcp-broken-") as proj:
            (Path(proj) / ".mcp.json").write_text("{ broken", encoding="utf-8")
            result = ct_doctor.check_config_credentials(cwd=proj)
        self.assertEqual(result.status, ct_doctor.WARN)
        self.assertIn("could not read", result.detail)

    def test_default_ref_with_secret_default_warns(self):
        # CodeRabbit review r3 MAJOR: ${VAR:-default} is only as clean as
        # its default text — the inner name and default go through the same
        # rules as a literal pair.
        value = "exa123456789012345678901234"
        result = self.check(
            {"mcpServers": {"hub": {"env": {"DISPATCH_MODEL": f"${{API_KEY:-{value}}}"}}}}
        )
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        leaked = [i for i in range(len(value) - 3) if value[i : i + 4] in surfaces]
        self.assertEqual(leaked, [], "window(s) of the default leaked")

    def test_default_ref_with_benign_default_stays_clean(self):
        value = "ollama"
        result = self.check(
            {"mcpServers": {"hub": {"env": {"DISPATCH_MODEL": f"${{API_KEY:-{value}}}"}}}}
        )
        self.assertEqual(result.status, ct_doctor.PASS)

    def test_missing_user_config_still_scans_project_file(self):
        # CodeRabbit review r3: an unavailable user config must not swallow
        # the project scan — the skipped-PASS may not hide a project key.
        with tempfile.TemporaryDirectory(prefix="ct-mcp-only-") as proj:
            (Path(proj) / ".mcp.json").write_text(
                json.dumps(servers(PLANTED)), encoding="utf-8"
            )
            result = ct_doctor.check_config_credentials(cwd=proj)
        self.assertEqual(result.status, ct_doctor.WARN)

    def test_label_is_withheld_against_any_detected_value(self):
        # CodeRabbit review r4 MAJOR: one entry's name can embed a window
        # of another entry's secret; every output field is checked against
        # ALL detected values.
        result = self.check(
            {"mcpServers": {"hub": {"env": {"API_KEY": "TOKEN_AXT9f8e7d6c5b4a12345678", "TOKEN_A": "ghp_ZYXWVUTSRQPONMLKJIHG"}}}}
        )
        self.assertEqual(result.status, ct_doctor.WARN)
        surfaces = repr(result.as_dict()) + f"\n{result.detail}\n{result.hint}"
        for value in ("TOKEN_AXT9f8e7d6c5b4a12345678", "ghp_ZYXWVUTSRQPONMLKJIHG"):
            leaked = [i for i in range(len(value) - 3) if value[i : i + 4] in surfaces]
            self.assertEqual(leaked, [], f"window(s) of {value[:6]}... leaked")

    def test_oversized_user_config_is_not_read_wholesale(self):
        # CodeRabbit review r4 follow-up: the read limit must bound the
        # read itself, not just slice after a full load. T4 3-3 review
        # cycle 2, MAJOR 2: the result cannot distinguish bounded read
        # from slice-after-load, so the limit transfer is pinned by
        # asserting `fh.read(limit)` is called with the patched constant,
        # and the oversized file surfaces as unread while the project
        # segment stays readable.
        proj = Path(self.config.parent) / "proj"
        proj.mkdir()
        (proj / ".mcp.json").write_text(
            json.dumps({"mcpServers": {"hub": {"env": {
                "OPENAI_API_KEY": "${OPENAI_API_KEY}",
            }}}}),
            encoding="utf-8",
        )
        # setUp patches CLAUDE_CONFIG but does not create the file; write
        # a real one larger than the patched limit (cycle 1's version
        # never wrote it, so the missing-file path passed vacuously).
        self.config.write_text(
            json.dumps({"mcpServers": {"hub": {"env": {"K": "v"}}},
                        "pad": "x" * 4096}),
            encoding="utf-8",
        )
        # Path-aware open spy: the user config returns oversized JSON (so
        # the truncated read is invalid), the project file returns valid
        # JSON, and every read records the limit it was called with.
        reads = []
        user_json = self.config.read_text(encoding="utf-8")
        proj_json = (proj / ".mcp.json").read_text(encoding="utf-8")

        def open_for(path, *args, **kwargs):
            data = user_json if str(path).endswith(".claude.json") else proj_json
            handle = mock.mock_open(read_data=data).return_value
            handle.read.side_effect = lambda limit=None: (
                reads.append((str(path), limit)),
                data[:limit] if limit is not None else data,
            )[1]
            return handle

        with mock.patch.object(ct_doctor, "_USER_CONFIG_READ_LIMIT", 1024), \
                mock.patch("builtins.open", side_effect=open_for):
            result = ct_doctor.check_config_credentials(cwd=str(proj))
        # The user config is read with exactly the (patched) limit: the
        # limit transfers into fh.read, pinning the bounded-read contract.
        self.assertIn((str(self.config), 1024), reads)
        self.assertIn("(could not read:", result.detail)


if __name__ == "__main__":
    unittest.main()
