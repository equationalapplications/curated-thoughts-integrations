#!/usr/bin/env python3
"""Tests for ct_doctor.py using a mock sidecar fixture.

The mock is a tiny Python script that speaks canned JSON-RPC over stdio,
mimicking `curated-thoughts-mcp --mcp` (initialize + tools/list). Tests run
against tempfile dirs and env overrides — nothing on the host is touched.

Run directly:            python3 tests/test_ct_doctor.py
Or via the doctor:       ct_doctor.py --self-test

Copied from integrations/hermes; keep logically identical. The one
harness-specific class is RegistrationTests, which covers check 7 against
the JSON config Claude Code writes rather than Hermes's config.yaml.
"""

from __future__ import annotations

import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# Allow running from any cwd: resolve the integration relative to this file
# (tests live inside the integration: integrations/claude-code/tests/).
HERE = Path(__file__).resolve().parent
INTEGRATION = HERE.parent
sys.path.insert(0, str(INTEGRATION / "scripts"))

import ct_doctor  # noqa: E402
import ct_env  # noqa: E402
import ct_preflight  # noqa: E402
import ct_status  # noqa: E402

IS_WINDOWS = sys.platform == "win32"

POSIX_PATHS_SKIP = (
    "POSIX-only: asserts POSIX-absolute candidate paths (/usr/bin, .app "
    "bundles); pathlib renders those drive-relative on Windows"
)


MOCK_SPAWN_SKIP = (
    "POSIX-only: the stand-in sidecar is an extensionless shebang script, "
    "which Windows cannot exec (WinError 193)"
)


MOCK_SIDECAR = r'''#!/usr/bin/env python3
"""Mock curated-thoughts-mcp: canned JSON-RPC over stdio.

Env knobs:
  MOCK_TOOLS        comma-separated tool names to advertise (default: 14)
  MOCK_EXIT_START   if set, exit with this code before answering
  MOCK_HANG         if set, stop answering: close the stdio handles,
                    then idle well past any doctor timeout
"""
import json, os, sys, time

def main():
    tools = os.environ.get("MOCK_TOOLS", ",".join(
        ["wiki_context", "wiki_search", "wiki_traverse_graph", "wiki_get_ontology",
         "vault_semantic_search", "vault_related_chunks", "vault_write_note",
         "vault_upsert_index_entry", "curated_add_wisdom", "curated_update_wisdom",
         "curated_archive_wisdom", "curated_list_wisdom", "curated_get_wisdom",
         "curated_search_wisdom"])).split(",")
    if os.environ.get("MOCK_EXIT_START"):
        sys.exit(int(os.environ["MOCK_EXIT_START"]))
    hang = os.environ.get("MOCK_HANG")
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        msg = json.loads(raw)
        if msg.get("method") == "initialize":
            print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "rmcp-mock", "version": "2.5.0"}}}), flush=True)
        elif msg.get("method") == "tools/list":
            if hang:
                # Close the stdio handles before idling. On Windows the
                # PATH shim is a .bat, so cmd.exe is the doctor's direct
                # child and this process is a grandchild: killing the
                # child on timeout leaves this one holding the inherited
                # pipe, and subprocess.run would block reading it to EOF
                # forever. Closing here gives it that EOF. The bounded
                # idle keeps no orphan around after the suite.
                for fd in (1, 2):
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                # Step off the caller's cwd too: an idling grandchild
                # holds a handle on it, and the caller's
                # TemporaryDirectory cleanup would fail with WinError 32.
                try:
                    os.chdir(os.path.abspath(os.sep))
                except OSError:
                    pass
                time.sleep(30)
            print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {
                "tools": [{"name": t, "description": "mock", "inputSchema": {}} for t in tools]}}),
                flush=True)

main()
'''

# The check contract, in run order. Consumers of `check --json` rely on it.
EXPECTED_CHECKS = (
    "sidecar-binary",
    "sidecar-identity",
    "sidecar-mcp",
    "brain-dir",
    "vault",
    "embedding-backend",
    "sidecar-env",
    "claude-code-registration",
    "config-credentials",
    "import-preflight",
    "version-compat",
)

# 8-tool read-only tier names (shared/compat.yaml v2.4-read)
TIER8 = ",".join(
    [
        "wiki_context",
        "wiki_search",
        "wiki_traverse_graph",
        "wiki_get_ontology",
        "vault_semantic_search",
        "vault_related_chunks",
        "vault_write_note",
        "vault_upsert_index_entry",
    ]
)


class DoctorTestCase(unittest.TestCase):
    """Base: isolated fake home + mock sidecar in a tempfile dir."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ct-doctor-test-")
        self.fake_home = Path(self._tmp.name)
        self.bin_dir = self.fake_home / "bin"
        self.bin_dir.mkdir()
        self.mock_py = self.bin_dir / "mock_sidecar.py"
        self.mock_py.write_text(MOCK_SIDECAR)
        if IS_WINDOWS:
            # Windows CreateProcess cannot exec an extensionless `#!` script
            # (WinError 193, CI run 34066939677) and shutil.which will not
            # resolve one either — no PATHEXT association. A .bat shim is
            # both: PATHEXT-resolvable and directly executable.
            #
            # sys.executable is baked in absolute on purpose: the discovery
            # tests call find_sidecar with env={"PATH": bin_dir} and nothing
            # else, so a bare `python` inside the shim would not resolve.
            # `@echo off` matters just as much — without it cmd echoes the
            # command line onto stdout, into the JSON-RPC stream the
            # doctor's parser is reading.
            self.mock_path = self.bin_dir / "curated-thoughts-mcp.bat"
            self.mock_path.write_text(
                "@echo off\r\n"
                '"{}" "%~dp0mock_sidecar.py" %*\r\n'.format(sys.executable)
            )
        else:
            # The POSIX twin of the .bat shim: /bin/sh is absolute and
            # sys.executable is baked in, so the mock needs NOTHING on PATH
            # (a `#!/usr/bin/env python3` mock needed the ambient PATH, which
            # is why this suite once had to scrub real sidecars out of it).
            # Unlike a `#!<sys.executable>` shebang, quoting through sh also
            # survives an interpreter path containing a space.
            self.mock_path = self.bin_dir / "curated-thoughts-mcp"
            self.mock_path.write_text(
                "#!/bin/sh\n"
                f"exec {shlex.quote(sys.executable)} "
                f'{shlex.quote(str(self.mock_py))} "$@"\n'
            )
            self.mock_path.chmod(
                self.mock_path.stat().st_mode
                | stat.S_IXUSR
                | stat.S_IXGRP
                | stat.S_IXOTH
            )
        self._env_patches = {}
        # Bare bin_dir PATH (issue #28 / #33). The helpers pass it as the
        # caller env, which discovery honors (run_checks merges it). The
        # process PATH is patched too, for the CLI-subprocess tests, whose
        # child calls run_checks() with env=None. Since the mock needs
        # nothing on PATH, no ambient entry (and no real installed sidecar)
        # is ever reachable through it.
        self.patch_env("PATH", str(self.bin_dir))
        self.patch_env("HOME", str(self.fake_home))
        # Path.home() reads USERPROFILE on Windows and HOME elsewhere, so
        # both must point at the fake home or CLAUDE_SETTINGS would
        # resolve against the developer's real ~/.claude.
        self.patch_env("USERPROFILE", str(self.fake_home))
        # The environment contract is Curated Thoughts' own: CURATED_BRAIN_DIR.
        # There is no CT_VAULT_DIR — nothing in Curated Thoughts reads it.
        self.patch_env("CURATED_BRAIN_DIR", str(self.fake_home / ".brain"))
        self.patch_env("CURATED_BRAIN_DB", None)
        self.patch_env("CURATED_BRAIN_CONFIG", None)
        # Claude Code's own override for the config location; it is what
        # keeps the real ~/.claude.json out of every run.
        self.patch_env(
            "CLAUDE_CONFIG_PATH", str(self.fake_home / ".claude.json")
        )
        for key in ct_doctor.EMBED_ENV_KEYS:
            self.patch_env(key, None)
        self.patch_env("OLLAMA_HOST", "http://127.0.0.1:1")  # nothing listens
        # Re-resolve module-level paths against the fake home: both were
        # computed at import time, against the real one.
        ct_doctor.CLAUDE_CONFIG = ct_doctor._claude_config_path()
        ct_doctor.CLAUDE_SETTINGS = self.fake_home / ".claude" / "settings.json"
        self.addCleanup(self._cleanup)
        # Issue #28 precondition (ported from Hermes): the mock MUST be what
        # discovery resolves through the helpers' PATH, or a broken fixture
        # could fall through to an ambient install and spawn the real
        # sidecar against the fixture brain. Fail at setup, not later. Runs
        # on Windows too: the .bat shim is PATHEXT-resolvable.
        found, _real, source = ct_env.find_sidecar(env=self.with_path())
        self.assertTrue(
            found
            and source == ct_env.SOURCE_PATH
            and os.path.normcase(os.path.realpath(found))
            == os.path.normcase(os.path.realpath(self.mock_path)),
            f"mock sidecar fixture broken: discovery returned "
            f"({found!r}, {source!r}) instead of the mock — fix the fixture "
            f"before running the suite (issue #28)",
        )

    def _cleanup(self):
        for key, value in self._env_patches.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        ct_doctor.CLAUDE_CONFIG = ct_doctor._claude_config_path()
        ct_doctor.CLAUDE_SETTINGS = Path.home() / ".claude" / "settings.json"
        self._tmp.cleanup()

    def patch_env(self, key, value):
        # setdefault: a test re-patching a key setUp already patched (PATH)
        # must not record setUp's value as "the original", or cleanup would
        # leak the fixture PATH into every later test module.
        self._env_patches.setdefault(key, os.environ.get(key))
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value

    # helpers ------------------------------------------------------------

    def write_config(self, body=None):
        """Write the fake ~/.claude.json. `body` is a dict, or raw text.

        The default is what `claude mcp add --scope user` produces: the
        absolute sidecar path (never a bare name — check 2's rule is to
        disambiguate by path) and --mcp in args.
        """
        cfg = self.fake_home / ".claude.json"
        if body is None:
            body = {
                "mcpServers": {
                    "curated-thoughts": {
                        "command": str(self.mock_path),
                        "args": ["--mcp"],
                    }
                }
            }
        cfg.write_text(body if isinstance(body, str) else json.dumps(body, indent=2))
        return cfg

    def write_settings(self, body=None):
        """Write the fake ~/.claude/settings.json (plugin enablement).

        Separate from write_config because the two halves fail separately:
        registration decides PASS/FAIL, enablement only ever downgrades a PASS
        to WARN.
        """
        path = self.fake_home / ".claude" / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        if body is None:
            body = {"enabledPlugins": {"curated-thoughts@curated-thoughts": True}}
        path.write_text(body if isinstance(body, str) else json.dumps(body, indent=2))
        return path

    def write_project_config(self, body=None):
        """Write a project-scope .mcp.json inside the fake home."""
        path = self.fake_home / ".mcp.json"
        if body is None:
            body = {
                "mcpServers": {
                    "curated-thoughts": {
                        "command": str(self.mock_path),
                        "args": ["--mcp"],
                    }
                }
            }
        path.write_text(body if isinstance(body, str) else json.dumps(body, indent=2))
        return path

    def make_brain(self, vault=True, vault_exists=True):
        """Create a brain dir with brain.db + config.json, and its vault.

        Mirrors the real layout: the brain dir holds the database and the
        config, and the *vault* is a separate documents tree named by
        config.json's vault_path.
        """
        brain = self.fake_home / ".brain"
        brain.mkdir(parents=True, exist_ok=True)
        (brain / "brain.db").write_bytes(b"")
        config = {}
        if vault:
            vault_dir = self.fake_home / "documents"
            if vault_exists:
                vault_dir.mkdir(parents=True, exist_ok=True)
            config["vault_path"] = str(vault_dir)
        (brain / "config.json").write_text(json.dumps(config))
        return brain

    def brain_db(self):
        return self.fake_home / ".brain" / "brain.db"

    def results_by_name(self, env=None):
        results = ct_doctor.run_checks(
            timeout=3.0,
            env={**self.with_path(), **(env or {})},
        )
        return {r.name: r for r in results}

    def with_path(self):
        """Return env dict putting ONLY the mock dir on PATH."""
        return {"PATH": str(self.bin_dir)}


class MockSidecarRpcTests(DoctorTestCase):
    """The mock itself speaks protocol correctly (guards the fixture)."""

    def test_mock_answers_tools_list(self):
        tools, version, err = ct_doctor.mcp_tools_list(str(self.mock_path), timeout=5)
        self.assertIsNone(err)
        self.assertEqual(len(tools), 14)
        self.assertIn("curated_add_wisdom", tools)
        self.assertEqual(version, "2.5.0")

    def test_mock_read_only_tier(self):
        tools, _, err = ct_doctor.mcp_tools_list(
            str(self.mock_path), timeout=5, env={"MOCK_TOOLS": TIER8}
        )
        self.assertIsNone(err)
        self.assertEqual(len(tools), 8)


class ToolCountTieringTests(DoctorTestCase):
    def test_full_tier_14_tools_pass(self):
        r = ct_doctor.check_sidecar_reachable(
            str(self.mock_path), timeout=5, env=self.with_path()
        )
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("14", r.detail)

    def test_read_only_tier_8_tools_warns(self):
        r = ct_doctor.check_sidecar_reachable(
            str(self.mock_path), timeout=5, env={**self.with_path(), "MOCK_TOOLS": TIER8}
        )
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("dormant", r.detail)
        self.assertIn(">=2.5", r.hint)  # actionable: upgrade hint

    def test_below_tier_warns(self):
        r = ct_doctor.check_sidecar_reachable(
            str(self.mock_path),
            timeout=5,
            env={**self.with_path(), "MOCK_TOOLS": "wiki_search,wiki_context"},
        )
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("below every known tier", r.detail)

    def test_zero_tools_fails(self):
        """tools/list succeeding with 0 tools is a broken install, not a tier."""
        orig = ct_doctor.mcp_tools_list
        ct_doctor.mcp_tools_list = lambda *a, **k: ([], "2.5.0", None)
        try:
            r = ct_doctor.check_sidecar_reachable(str(self.mock_path), timeout=5)
        finally:
            ct_doctor.mcp_tools_list = orig
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("0 tools", r.detail)

    def test_unreachable_sidecar_fails(self):
        r = ct_doctor.check_sidecar_reachable(
            str(self.mock_path),
            timeout=3,
            env={**self.with_path(), "MOCK_HANG": "1"},
        )
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("timed out", r.detail)
        self.assertTrue(r.hint)  # actionable hint present

    def test_crashing_sidecar_fails(self):
        r = ct_doctor.check_sidecar_reachable(
            str(self.mock_path),
            timeout=3,
            env={**self.with_path(), "MOCK_EXIT_START": "7"},
        )
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertTrue(r.hint)

    def test_missing_binary_fails_with_hint(self):
        r = ct_doctor.check_sidecar_reachable(None, timeout=3)
        self.assertEqual(r.status, ct_doctor.FAIL)
        # The hint must be platform-neutral: no .deb, no dpkg, no apt.
        self.assertNotRegex(r.hint.lower(), r"\bdeb\b|dpkg|apt-get")
        self.assertIn("Curated Thoughts", r.hint)


class BrainDirTests(DoctorTestCase):
    """The brain dir holds brain.db + config.json. It is not the vault."""

    def test_missing_brain_dir_fails(self):
        r = ct_doctor.check_brain_dir()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("CURATED_BRAIN_DIR", r.detail)
        self.assertIn("CURATED_BRAIN_DIR", r.hint)

    def test_present_brain_dir_passes(self):
        self.make_brain()
        r = ct_doctor.check_brain_dir()
        self.assertEqual(r.status, ct_doctor.PASS)

    def test_brain_dir_not_a_directory_fails(self):
        (self.fake_home / ".brain").write_text("not a dir")
        r = ct_doctor.check_brain_dir()
        self.assertEqual(r.status, ct_doctor.FAIL)

    def test_brain_dir_without_db_or_config_warns(self):
        (self.fake_home / ".brain").mkdir()
        r = ct_doctor.check_brain_dir()
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("brain.db", r.detail)
        self.assertIn("config.json", r.detail)

    def test_env_override_respected(self):
        alt = self.fake_home / "elsewhere"
        alt.mkdir()
        (alt / "brain.db").write_bytes(b"")
        (alt / "config.json").write_text("{}")
        self.patch_env("CURATED_BRAIN_DIR", str(alt))
        r = ct_doctor.check_brain_dir()
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn(str(alt), r.detail)

    def test_explicit_db_path_moves_config_beside_it(self):
        # CURATED_BRAIN_DB without CURATED_BRAIN_CONFIG puts config.json next
        # to the database, matching curated-thoughts' resolve_brain_paths.
        alt = self.fake_home / "split"
        alt.mkdir()
        db = alt / "brain.db"
        db.write_bytes(b"")
        self.patch_env("CURATED_BRAIN_DB", str(db))
        paths = ct_env.resolve_brain_paths()
        self.assertEqual(paths.db_path, db)
        self.assertEqual(paths.config_path, alt / "config.json")


class VaultTests(DoctorTestCase):
    """The vault is config.json's vault_path — machine-specific, and the
    first thing that breaks when a brain is imported from another machine."""

    def test_missing_config_fails(self):
        (self.fake_home / ".brain").mkdir()
        r = ct_doctor.check_vault()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("not found", r.detail)

    def test_malformed_config_fails(self):
        brain = self.fake_home / ".brain"
        brain.mkdir()
        (brain / "config.json").write_text("{not json")
        r = ct_doctor.check_vault()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("malformed JSON", r.detail)

    def test_vault_path_absent_from_config_fails(self):
        brain = self.fake_home / ".brain"
        brain.mkdir()
        (brain / "config.json").write_text("{}")
        r = ct_doctor.check_vault()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("vault_path", r.detail)

    def test_vault_path_wrong_type_fails(self):
        brain = self.fake_home / ".brain"
        brain.mkdir()
        (brain / "config.json").write_text('{"vault_path": 42}')
        r = ct_doctor.check_vault()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("not a non-empty string", r.detail)

    def test_present_vault_passes(self):
        self.make_brain()
        r = ct_doctor.check_vault()
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("documents", r.detail)

    def test_imported_brain_with_foreign_vault_path_fails(self):
        # The signature import symptom: config.json names an absolute path
        # that only ever existed on the machine the brain came from.
        self.make_brain(vault_exists=False)
        r = ct_doctor.check_vault()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("imported from another", r.hint)

    def test_tilde_in_vault_path_is_expanded(self):
        brain = self.fake_home / ".brain"
        brain.mkdir()
        (brain / "config.json").write_text('{"vault_path": "~/docs-tilde"}')
        vault = self.fake_home / "docs-tilde"
        vault.mkdir()
        r = ct_doctor.check_vault()
        self.assertEqual(r.status, ct_doctor.PASS)
        # Assert the expansion by naming the resolved directory rather than by
        # forbidding "~" anywhere in the detail: see the next test for why a
        # fully expanded path can still contain one.
        self.assertIn(str(vault), r.detail)
        self.assertNotIn("~/docs-tilde", r.detail)
        self.assertNotIn("~" + os.sep + "docs-tilde", r.detail)

    def test_expansion_holds_when_the_expanded_path_contains_a_tilde(self):
        # GitHub's windows-latest runner reports its temp dir as an 8.3 short
        # name (C:\Users\RUNNER~1\...), so a tilde survives in a path that was
        # expanded perfectly well. An assertNotIn("~", detail) check fails
        # there and passes everywhere else, which is how it reached CI unseen.
        brain = self.fake_home / ".brain"
        brain.mkdir()
        (brain / "config.json").write_text('{"vault_path": "~/DOCS~1"}')
        vault = self.fake_home / "DOCS~1"
        vault.mkdir()
        r = ct_doctor.check_vault()
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)
        self.assertIn(str(vault), r.detail)
        self.assertNotIn("~/DOCS~1", r.detail)




class RegistrationTests(DoctorTestCase):
    """Check 7, Claude Code edition (design decision D4).

    Claude Code registers MCP servers as JSON, at two scopes: user scope in
    ~/.claude.json (what `claude mcp add --scope user` writes, and what
    install.sh prints) and project scope in a .mcp.json beside the code.
    Registration decides PASS/FAIL. Plugin enablement is deliberately weaker:
    a `--plugin-dir` session records nothing on disk, so an unconfirmed
    enablement may only downgrade a PASS to WARN.
    """

    def check(self):
        return ct_doctor.check_claude_code_registration(cwd=self.fake_home)

    def test_registered_passes(self):
        self.write_config()
        self.write_settings()
        r = self.check()
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)
        self.assertIn("curated-thoughts", r.detail)

    def test_missing_config_fails(self):
        # Nothing written at all: the harness was never configured.
        r = self.check()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("not found", r.detail)
        self.assertIn("claude mcp add --scope user", r.hint)

    def test_unregistered_config_fails(self):
        self.write_config({"mcpServers": {"other-server": {"command": "foo"}}})
        self.write_settings()
        r = self.check()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("curated-thoughts", r.hint)
        self.assertIn("mcpServers", r.hint)

    def test_config_without_mcp_servers_fails(self):
        # A real ~/.claude.json carries plenty of unrelated keys; the absence
        # of mcpServers entirely must read the same as an absent entry.
        self.write_config({"numStartups": 12})
        r = self.check()
        self.assertEqual(r.status, ct_doctor.FAIL)

    def test_malformed_config_warns_with_the_parse_error(self):
        # A config that exists but will not parse is not proof the sidecar is
        # unregistered, so it warns rather than failing.
        self.write_config("{not json")
        r = self.check()
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("not valid JSON", r.detail)
        self.assertIn("not proof", r.hint)

    def test_config_that_is_not_a_json_object_warns(self):
        # Same reasoning as a parse error: the question is unanswered, not
        # answered in the negative.
        self.write_config("[]")
        r = self.check()
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("does not hold a JSON object", r.detail)

    def test_registered_without_mcp_flag_warns(self):
        self.write_config(
            {
                "mcpServers": {
                    "curated-thoughts": {"command": "curated-thoughts-mcp", "args": []}
                }
            }
        )
        self.write_settings()
        r = self.check()
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("--mcp", r.detail)
        self.assertIn("claude mcp add", r.hint)

    def test_registration_pointing_at_a_dev_build_warns(self):
        # The same shadowing failure check 2 guards against, arriving through
        # the config instead of through PATH.
        dev = self.fake_home / "proj" / "target" / "debug" / "curated-thoughts-mcp"
        dev.parent.mkdir(parents=True)
        dev.write_text("#!/bin/sh\n")
        self.write_config(
            {
                "mcpServers": {
                    "curated-thoughts": {"command": str(dev), "args": ["--mcp"]}
                }
            }
        )
        self.write_settings()
        r = self.check()
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("development build", r.detail)
        self.assertIn("two servers on one brain", r.hint)

    def test_project_mcp_json_is_a_valid_registration(self):
        # Claude Code supports project scope, so a .mcp.json in cwd counts —
        # and the detail says which scope answered, because the fix differs.
        self.write_project_config()
        self.write_settings()
        r = self.check()
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)
        self.assertIn("project scope", r.detail)

    def test_user_scope_wins_over_project_scope(self):
        self.write_config()
        self.write_project_config(
            {"mcpServers": {"curated-thoughts": {"command": "x", "args": []}}}
        )
        self.write_settings()
        r = self.check()
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)
        self.assertNotIn("project scope", r.detail)

    def test_unconfirmed_enablement_warns_and_never_fails(self):
        # settings.json exists but has no enabledPlugins: a --plugin-dir
        # session looks exactly like this, so it cannot be a FAIL.
        self.write_config()
        self.write_settings({"theme": "dark"})
        r = self.check()
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("registered with --mcp", r.detail)
        self.assertIn("enablement unconfirmed", r.detail)
        self.assertIn("--plugin-dir", r.hint)

    def test_absent_settings_file_warns_and_never_fails(self):
        self.write_config()
        r = self.check()
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("enablement unconfirmed", r.detail)

    def test_local_scope_registration_under_projects_is_a_pass(self):
        # Plain `claude mcp add` (no --scope) writes into the user's
        # .claude.json under projects[<cwd>].mcpServers. That must count
        # as a registration, not a FAIL that pushes the user into a
        # second user-scope registration.
        body = {
            "projects": {
                str(self.fake_home): {
                    "mcpServers": {
                        "curated-thoughts": {
                            "command": str(self.mock_path),
                            "args": ["--mcp"],
                        }
                    }
                }
            }
        }
        self.write_config(body)
        self.write_settings()
        r = self.check()
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)
        self.assertIn("local scope", r.detail)

    def _use_default_config_resolution(self):
        """Drop the fixture's CLAUDE_CONFIG_PATH override; re-resolve."""
        self.patch_env("CLAUDE_CONFIG_PATH", None)
        self.patch_env("CLAUDE_CONFIG_DIR", None)
        ct_doctor.CLAUDE_CONFIG = ct_doctor._claude_config_path()

    def test_default_config_resolution_is_the_home_root_file(self):
        # Issue #93: with no CLAUDE_CONFIG_DIR, Claude Code writes
        # user-scope mcpServers into ~/.claude.json at the HOME root,
        # never ~/.claude/.claude.json. The doctor must look there.
        self._use_default_config_resolution()
        self.assertEqual(
            ct_doctor.CLAUDE_CONFIG, self.fake_home / ".claude.json"
        )
        self.write_config()
        self.write_settings()
        r = self.check()
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)
        self.assertIn(str(self.fake_home / ".claude.json"), r.detail)

    def test_default_fail_names_the_home_root_path(self):
        self._use_default_config_resolution()
        r = self.check()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn(str(self.fake_home / ".claude.json"), r.detail)
        self.assertNotIn(
            str(self.fake_home / ".claude" / ".claude.json"), r.detail
        )

    def test_empty_claude_config_dir_counts_as_unset(self):
        # An empty CLAUDE_CONFIG_DIR must resolve the same as an unset one
        # for BOTH config files. _claude_config_path() already treats it
        # as unset; _claude_config_dir() used to treat it as set, yielding
        # Path("") — a cwd-relative settings.json (follow-up to #93).
        self.patch_env("CLAUDE_CONFIG_PATH", None)
        self.patch_env("CLAUDE_SETTINGS_PATH", None)
        self.patch_env("CLAUDE_CONFIG_DIR", "")
        self.assertEqual(
            ct_doctor._claude_config_path(), self.fake_home / ".claude.json"
        )
        self.assertEqual(
            ct_doctor._claude_config_dir() / "settings.json",
            self.fake_home / ".claude" / "settings.json",
        )

    def test_claude_config_dir_relocates_the_config(self):
        # Pin the existing CLAUDE_CONFIG_DIR semantics for the user-scope
        # config: .claude.json follows into the custom directory. (The
        # settings.json relocation is unchanged existing behavior and is
        # not re-pinned here.)
        self.patch_env("CLAUDE_CONFIG_PATH", None)
        custom = self.fake_home / "custom"
        custom.mkdir()
        self.patch_env("CLAUDE_CONFIG_DIR", str(custom))
        ct_doctor.CLAUDE_CONFIG = ct_doctor._claude_config_path()
        self.assertEqual(ct_doctor.CLAUDE_CONFIG, custom / ".claude.json")
        (custom / ".claude.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "curated-thoughts": {
                            "command": str(self.mock_path),
                            "args": ["--mcp"],
                        }
                    }
                }
            )
        )
        self.write_settings()
        r = self.check()
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)
        self.assertIn(str(custom / ".claude.json"), r.detail)

    def test_local_scope_under_a_different_cwd_does_not_count(self):
        # The local-scope key is the cwd at registration time; a doctor
        # run from a different cwd must not pick up someone else's
        # registration.
        body = {
            "projects": {
                str(self.fake_home / "other"): {
                    "mcpServers": {
                        "curated-thoughts": {
                            "command": str(self.mock_path),
                            "args": ["--mcp"],
                        }
                    }
                }
            }
        }
        self.write_config(body)
        r = self.check()
        self.assertEqual(r.status, ct_doctor.FAIL, r.detail)

    def test_user_scope_wins_over_local_scope(self):
        body = {
            "mcpServers": {
                "curated-thoughts": {
                    "command": str(self.mock_path),
                    "args": ["--mcp"],
                }
            },
            "projects": {
                str(self.fake_home): {
                    "mcpServers": {
                        "curated-thoughts": {
                            "command": "/some/dev/build",
                            "args": ["--mcp"],
                        }
                    }
                }
            },
        }
        self.write_config(body)
        self.write_settings()
        r = self.check()
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)
        self.assertNotIn("local scope", r.detail)

    def test_claude_config_dir_relocates_both_config_files(self):
        # CLAUDE_CONFIG_DIR is Claude Code's own override and relocates
        # both ~/.claude.json AND ~/.claude/settings.json. A doctor run
        # under that override must read from the new directory, not the
        # developer's home.
        alt_dir = self.fake_home / "alt-config"
        alt_dir.mkdir()
        (alt_dir / ".claude.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "curated-thoughts": {
                            "command": str(self.mock_path),
                            "args": ["--mcp"],
                        }
                    }
                }
            )
        )
        (alt_dir / "settings.json").write_text(
            json.dumps({"enabledPlugins": {"curated-thoughts@curated-thoughts": True}})
        )
        # Drop the test-only CLAUDE_*_PATH overrides so the production
        # CLAUDE_CONFIG_DIR resolution path is what runs here.
        saved_config = ct_doctor.CLAUDE_CONFIG
        saved_settings = ct_doctor.CLAUDE_SETTINGS
        self.patch_env("CLAUDE_CONFIG_PATH", None)
        self.patch_env("CLAUDE_SETTINGS_PATH", None)
        self.patch_env("CLAUDE_CONFIG_DIR", str(alt_dir))
        ct_doctor.CLAUDE_CONFIG = ct_doctor._claude_config_path()
        ct_doctor.CLAUDE_SETTINGS = ct_doctor._claude_config_dir() / "settings.json"
        try:
            r = ct_doctor.check_claude_code_registration(cwd=self.fake_home)
        finally:
            ct_doctor.CLAUDE_CONFIG = saved_config
            ct_doctor.CLAUDE_SETTINGS = saved_settings
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)
        self.assertIn("plugin 'curated-thoughts' enabled", r.detail)


class IdentityTests(DoctorTestCase):
    """Identity is decided by 'is this a dev build', not by a Linux prefix."""

    def test_linux_system_path_passes(self):
        r = ct_doctor.check_sidecar_identity("/usr/bin/curated-thoughts-mcp", None)
        self.assertEqual(r.status, ct_doctor.PASS)

    def test_macos_app_bundle_passes(self):
        # Tauri stages the sidecar inside the .app bundle; that is a normal
        # install, not a shadowing dev build.
        p = "/Applications/Curated Thoughts.app/Contents/MacOS/curated-thoughts-mcp"
        r = ct_doctor.check_sidecar_identity(p, p)
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("macos-app-bundle", r.detail)

    def test_windows_install_path_passes(self):
        p = r"C:\Users\me\AppData\Local\Programs\Curated Thoughts\curated-thoughts-mcp.exe"
        r = ct_doctor.check_sidecar_identity(p, p)
        self.assertEqual(r.status, ct_doctor.PASS)

    def test_shadowing_build_warns(self):
        # A same-named binary from a cargo target dir must WARN, with an
        # un-shadow fix hint.
        target = self.fake_home / "proj" / "target" / "debug" / "curated-thoughts-mcp"
        target.parent.mkdir(parents=True)
        target.write_text("#!/bin/sh\n")
        target.chmod(0o755)
        r = ct_doctor.check_sidecar_identity(str(target), str(target))
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("PATH", r.hint)

    def test_tools_crate_build_warns(self):
        p = "/home/me/curated-thoughts/tools/curated-thoughts-mcp"
        r = ct_doctor.check_sidecar_identity(p, p)
        self.assertEqual(r.status, ct_doctor.WARN)

    def test_no_dpkg_dependency_anywhere_in_hints(self):
        # Guards the OS-agnostic requirement: no check may tell a macOS or
        # Windows user to reach for a Linux package manager.
        for r in (
            ct_doctor.check_sidecar_binary((None, None, "none")),
            ct_doctor.check_sidecar_identity(None, None),
            ct_doctor.check_sidecar_reachable(None),
            ct_doctor.check_brain_dir(),
        ):
            blob = (r.detail + " " + r.hint).lower()
            self.assertNotRegex(blob, r"\bdeb\b|dpkg|apt-get|yum |\.deb")


class PlatformDiscoveryTests(DoctorTestCase):
    @unittest.skipIf(IS_WINDOWS, POSIX_PATHS_SKIP)
    def test_macos_candidates_are_app_bundles(self):
        cands = [str(p) for p in ct_env.sidecar_candidates(platform="darwin")]
        self.assertTrue(any(".app/Contents/MacOS" in c for c in cands), cands)

    def test_windows_candidates_use_exe_and_env_roots(self):
        env = {"LOCALAPPDATA": r"C:\Users\me\AppData\Local"}
        cands = [str(p) for p in ct_env.sidecar_candidates(platform="win32", env=env)]
        self.assertTrue(cands)
        self.assertTrue(all(c.endswith(".exe") for c in cands), cands)

    @unittest.skipIf(IS_WINDOWS, POSIX_PATHS_SKIP)
    def test_linux_candidates_cover_usr_and_local(self):
        cands = [str(p) for p in ct_env.sidecar_candidates(platform="linux")]
        self.assertTrue(any(c.startswith("/usr/bin") for c in cands), cands)
        self.assertTrue(any(".local/bin" in c for c in cands), cands)

    def test_path_lookup_wins_over_bundled(self):
        path, _resolved, source = ct_env.find_sidecar(
            env={"PATH": str(self.bin_dir)}
        )
        # normcase, because on Windows shutil.which returns the name with
        # the PATHEXT entry's own casing (".BAT"), not the file's.
        self.assertEqual(os.path.normcase(path), os.path.normcase(str(self.mock_path)))
        self.assertEqual(source, "PATH")

    def test_no_binary_warns(self):
        r = ct_doctor.check_sidecar_identity(None, None)
        self.assertEqual(r.status, ct_doctor.WARN)


class EmbeddingTests(DoctorTestCase):
    SECRET = "test-only-not-a-secret"
    EXTERNAL_PROFILE = {
        "type": "external",
        "model": "z-ai/glm-4.5-air",
        "base_url": "https://api.example.com/v1",
        "api_key": SECRET,
    }

    def brain(self, profile):
        brain = self.make_brain()
        cfg = json.loads((brain / "config.json").read_text())
        cfg["embed_profile"] = profile
        (brain / "config.json").write_text(json.dumps(cfg))

    def test_no_backend_warns_never_fails(self):
        r = ct_doctor.check_embedding()
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("EMBED_API_KEY", r.hint)
        self.assertNotIn("fastembed", r.hint)

    def test_env_key_passes(self):
        os.environ["CT_EMBED_API_KEY"] = "test-only-not-a-secret"
        try:
            r = ct_doctor.check_embedding()
            self.assertEqual(r.status, ct_doctor.PASS)
        finally:
            del os.environ["CT_EMBED_API_KEY"]

    def test_external_profile_passes_from_config(self):
        self.brain(self.EXTERNAL_PROFILE)
        r = ct_doctor.check_embedding(env={})
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("z-ai/glm-4.5-air", r.detail)
        self.assertIn("api.example.com", r.detail)
        self.assertNotIn(self.SECRET, r.detail + (r.hint or ""))

    def test_credential_bearing_base_url_leaks_nothing(self):
        # review fix: credentials in userinfo must never reach the PASS
        # detail; a valid URL shows the bare host only.
        self.brain(dict(self.EXTERNAL_PROFILE, base_url="https://user:host-cred@api.example.com/v1"))
        r = ct_doctor.check_embedding(env={})
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("api.example.com", r.detail)
        self.assertNotIn("host-cred", r.detail + (r.hint or ""))
        self.assertNotIn("user:", r.detail + (r.hint or ""))

    def test_unusable_base_url_falls_through_without_echoing_it(self):
        # CT's HTTP client needs an absolute http(s) URL; anything else
        # (a pasted key, a schemeless host:secret, a bad port, an
        # unparseable or blank value, a non-string) is a profile CT cannot
        # use, so no PASS — and the raw text never reaches the output.
        for base in ("sk-or-v1-host-cred", "api.example.com:host-cred",
                     "https://api.example.com:host-cred/v1",
                     "//user:host-cred@api.example.com/v1",
                     "http://[::1?key=host-cred", "https://", "   ", None, 42):
            with self.subTest(base_url=base):
                self.brain(dict(self.EXTERNAL_PROFILE, base_url=base))
                r = ct_doctor.check_embedding(env={})
                self.assertEqual(r.status, ct_doctor.WARN)
                self.assertNotIn("host-cred", r.detail + (r.hint or ""))

    def test_at_sign_outside_authority_falls_through(self):
        # PR #109 review: urlparse ends the authority at the first '/', so
        # "user:4242/rest@host" would print "user:4242" (part of a password).
        for base in ("https://user:4242/rest@api.example.com/v1",
                     "https://api.example.com:4242/v1?k=x@y",
                     "https://user:4242\\rest@api.example.com/v1"):
            with self.subTest(base_url=base):
                self.brain(dict(self.EXTERNAL_PROFILE, base_url=base))
                r = ct_doctor.check_embedding(env={})
                self.assertNotEqual(r.status, ct_doctor.PASS)
                self.assertNotIn("4242", r.detail + (r.hint or ""))

    def test_malformed_host_or_trailing_space_is_unusable(self):
        # PR #109 review: urlparse validates no host characters, but CT's
        # URL parser rejects these; and CT appends "/v1/embeddings" to
        # base_url verbatim, so trailing whitespace — or a query or
        # fragment, which would absorb the appended path — lands inside
        # its URL.
        for base in ("https://api .example.com/v1", "https://exa%20mple.com/v1",
                     "https://ex<ample.com/", "https://exa|mple.com/",
                     "http://[zz]/v1", "https://api.example.com ",
                     "https://api.example.com/v1\n",
                     "https://api.example.com?route=x",
                     "https://api.example.com/v1?k=v",
                     "https://api.example.com#frag"):
            with self.subTest(base_url=base):
                self.brain(dict(self.EXTERNAL_PROFILE, base_url=base))
                r = ct_doctor.check_embedding(env={})
                self.assertEqual(r.status, ct_doctor.WARN)
                self.assertIn("not usable as written", r.detail)

    def test_pass_shows_host_and_port_without_credentials(self):
        for base, shown, hidden in (
            ("http://localhost:8080/v1", "localhost:8080", None),
            ("http://[::1]:8080/v1", "[::1]:8080", None),
            ("  https://api.example.com/v1", "@ api.example.com", None),
            ("https://u:p@ss-cred@api.example.com/v1", "@ api.example.com", "ss-cred"),
            ("https://sk-or-cred@api.example.com/v1", "@ api.example.com", "sk-or-cred"),
        ):
            with self.subTest(base_url=base):
                self.brain(dict(self.EXTERNAL_PROFILE, base_url=base))
                r = ct_doctor.check_embedding(env={})
                self.assertEqual(r.status, ct_doctor.PASS)
                self.assertTrue(r.detail.endswith(shown), r.detail)
                if hidden:
                    self.assertNotIn(hidden, r.detail)

    def test_unusable_profile_warns_even_with_env_key(self):
        # The user chose an external embedder that CT cannot use: the
        # verdict is about that profile, not some other backend, and the
        # WARN never echoes a profile value.
        for change in ({"model": "m\nINJECTED"}, {"api_key": "${OPENROUTER_API_KEY}"},
                       {"api_key": "$OPENROUTER_API_KEY"}, {"api_key": 12345}):
            with self.subTest(change=change):
                self.brain(dict(self.EXTERNAL_PROFILE, **change))
                r = ct_doctor.check_embedding(env=dict({}, EMBED_API_KEY="env-key"))
                self.assertEqual(r.status, ct_doctor.WARN)
                self.assertIn("not usable as written", r.detail)
                self.assertIn("EMBED_API_KEY", r.hint)
                text = r.detail + r.hint
                self.assertNotIn("INJECTED", text)
                self.assertNotIn("${OPENROUTER_API_KEY}", text)

    def test_absent_base_url_defaults_to_openrouter(self):
        profile = dict(self.EXTERNAL_PROFILE)
        del profile["base_url"]
        self.brain(profile)
        r = ct_doctor.check_embedding(env={})
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("openrouter.ai", r.detail)

    def test_unusable_model_falls_through(self):
        # CT's ExternalEmbedProfile.model has no serde default: a profile
        # without one fails to load, so the doctor must not PASS it.
        for model in (None, "", "   ", 7):
            with self.subTest(model=model):
                profile = dict(self.EXTERNAL_PROFILE, model=model)
                if model is None:
                    del profile["model"]
                self.brain(profile)
                self.assertEqual(ct_doctor.check_embedding(env={}).status, ct_doctor.WARN)

    def test_whitespace_api_key_falls_through(self):
        self.brain(dict(self.EXTERNAL_PROFILE, api_key="   "))
        r = ct_doctor.check_embedding(env={})
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("embed_profile", r.hint)
        self.assertIn("config.json", r.hint)

    def test_config_profile_beats_env_key(self):
        self.brain(self.EXTERNAL_PROFILE)
        r = ct_doctor.check_embedding(env={"EMBED_API_KEY": "env-key"})
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("external embedder configured", r.detail)
        self.assertNotIn("present via", r.detail)

    def test_non_string_api_key_falls_through(self):
        self.brain(dict(self.EXTERNAL_PROFILE, api_key=12345))
        self.assertEqual(ct_doctor.check_embedding(env={}).status, ct_doctor.WARN)

    def test_curated_brain_config_override(self):
        cfg = self.make_brain() / "config.json"
        data = json.loads(cfg.read_text())
        data["embed_profile"] = self.EXTERNAL_PROFILE
        elsewhere = self.fake_home / "elsewhere.json"
        elsewhere.write_text(json.dumps(data))
        r = ct_doctor.check_embedding(
            env={"CURATED_BRAIN_CONFIG": str(elsewhere)}
        )
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("api.example.com", r.detail)

    def test_local_profile_warns(self):
        self.brain({"type": "local"})
        r = ct_doctor.check_embedding(env={})
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("embed_profile", r.hint)

    def test_cloud_profile_warns(self):
        self.brain({"type": "cloud", "model": "m", "api_key": self.SECRET})
        self.assertEqual(ct_doctor.check_embedding(env={}).status, ct_doctor.WARN)

    def test_run_checks_threads_brain_paths(self):
        self.brain(self.EXTERNAL_PROFILE)
        # The PASS alone cannot prove threading (check_embedding would
        # resolve the same paths from the same env), so pin the argument.
        from unittest import mock
        with mock.patch.object(ct_doctor, "check_embedding",
                               wraps=ct_doctor.check_embedding) as spy:
            by_name = {r.name: r for r in ct_doctor.run_checks(timeout=3.0, env=self.with_path())}
        self.assertEqual(by_name["embedding-backend"].status, ct_doctor.PASS)
        spy.assert_called_once()
        passed = spy.call_args.args[0] if spy.call_args.args else spy.call_args.kwargs.get("brain_paths")
        self.assertIsNotNone(passed, "run_checks must hand check_embedding its brain_paths")


class NormalizerPortTests(unittest.TestCase):
    """The classifier reimplements core-llm-wiki's normalizeSourceRef:

        value.replace(/[^A-Za-z0-9._\\- ]/g, "").trim().slice(0, 255)

    If this port drifts, every pre-flight verdict is wrong, so it is pinned
    directly rather than only through the census.
    """

    def test_strips_disallowed_characters(self):
        self.assertEqual(
            ct_preflight.normalize_source_ref('{"a":1}'), "a1"
        )

    def test_keeps_allowed_charset(self):
        keep = "abcXYZ019._- "
        self.assertEqual(ct_preflight.normalize_source_ref(keep), keep.strip())

    def test_trims_then_caps_at_255(self):
        out = ct_preflight.normalize_source_ref("a" * 400)
        self.assertEqual(len(out), 255)

    def test_glob_selector_matches_exactly_the_rewritable(self):
        # engine_would_rewrite must agree with the GLOB '*[^-A-Za-z0-9._ ]*'
        self.assertTrue(ct_preflight.engine_would_rewrite('{"proposal_id":"p1"}'))
        self.assertTrue(ct_preflight.engine_would_rewrite("has/slash"))
        self.assertFalse(ct_preflight.engine_would_rewrite("librarian-deadbeef"))
        self.assertFalse(ct_preflight.engine_would_rewrite("docs_note-1.md"))

    def test_five_predicate_selector(self):
        """PR #188 §2.2: the selector ORs five predicates, not just the GLOB.

        Only TRIM adds coverage the GLOB lacks — space is inside the keep-set,
        so a whitespace-padded ref clears the GLOB and is still selected.
        """
        # TRIM(source_ref) != source_ref
        self.assertTrue(ct_preflight.engine_would_rewrite("  padded.md  "))
        self.assertTrue(ct_preflight.engine_would_rewrite("trailing "))
        self.assertTrue(ct_preflight.engine_would_rewrite(" leading"))
        # INSTR '/' and '\\'
        self.assertTrue(ct_preflight.engine_would_rewrite("docs/note.md"))
        self.assertTrue(ct_preflight.engine_would_rewrite("docs\\note.md"))
        # INSTR CHAR(0)
        self.assertTrue(ct_preflight.engine_would_rewrite("nul\x00byte"))
        # GLOB
        self.assertTrue(ct_preflight.engine_would_rewrite('{"proposal_id":"p"}'))
        # None of the five
        self.assertFalse(ct_preflight.engine_would_rewrite("docs_note-1.md"))
        self.assertFalse(ct_preflight.engine_would_rewrite("librarian-" + "a" * 32))

    def test_space_padded_ref_is_at_risk_not_stable(self):
        # The regression the GLOB-only port missed entirely.
        self.assertEqual(
            ct_preflight.classify_source_ref("  documents_note.md  "), "at_risk"
        )

    def test_token_shape_is_exactly_32_hex(self):
        """§2.2 is normative: 'librarian-' + exactly 32 lowercase hex."""
        good = "librarian-" + "0123456789abcdef" * 2  # 32 chars
        self.assertTrue(ct_preflight.is_token(good))
        self.assertEqual(ct_preflight.classify_source_ref(good), "token")
        for bad in (
            "librarian-abc",                  # too short
            "librarian-" + "a" * 31,          # off by one
            "librarian-" + "a" * 33,          # off by one
            "librarian-" + "A" * 32,          # uppercase
            "librarian-" + "g" * 32,          # non-hex
            "librarian-",                     # empty digest
        ):
            self.assertFalse(ct_preflight.is_token(bad), bad)
            # Detection is the positive token test: not-a-token is damaged.
            self.assertNotEqual(ct_preflight.classify_source_ref(bad), "token", bad)

    def test_token_is_a_fixed_point_of_all_predicates(self):
        token = "librarian-" + "ab12" * 8
        self.assertTrue(ct_preflight.is_normalizer_fixed_point(token))
        self.assertFalse(ct_preflight.engine_would_rewrite(token))
        self.assertEqual(ct_preflight.classify_source_ref(token), "token")

    def test_json_ref_is_at_risk_not_mangled(self):
        self.assertEqual(
            ct_preflight.classify_source_ref('{"evidence":[],"proposal_id":"p1"}'),
            "at_risk",
        )

    def test_already_normalized_non_token_is_mangled(self):
        # A normalizer fixed point that is not a token: the evidence is gone.
        self.assertEqual(
            ct_preflight.classify_source_ref("evidenceproposal_idprop_abc"),
            "mangled",
        )

    def test_recovery_shapes_are_advisory_only(self):
        """§2.5.4 shapes drive recovery, not detection."""
        a, b = "evidenceproposal_idprop_ab", "evidencechunk_idc1content_hashff"
        self.assertIn("2.5.4b", ct_preflight.recovery_shape(a)[0])
        self.assertIn("2.5.4c", ct_preflight.recovery_shape(b)[0])
        self.assertIsNone(ct_preflight.recovery_shape("librarian-" + "a" * 32))
        # Detection does not depend on them: an unrecognised mangled blob is
        # still classified damaged.
        self.assertEqual(ct_preflight.classify_source_ref("some.other.junk"), "mangled")

    def test_null_ref(self):
        self.assertEqual(ct_preflight.classify_source_ref(None), "null")


class ImportPreflightTests(DoctorTestCase):
    """The check that protects an imported graph before an agent trusts it."""

    TOKEN = "librarian-" + "ab12" * 8  # 32 hex, the normative §2.2 shape
    # A token that lost its hex to the engine's setup() rewrite: classifies
    # as "mangled". Verified — a JSON ref classifies as "at_risk" instead.
    MANGLED = "librarian-ab12"
    # Whitespace-padded: the engine would rewrite it, so "at_risk".
    AT_RISK = "  " + TOKEN

    def _seed(self, rows, evidence_table=True, evidence_ids=None, unanchored=0,
              with_source_type=True, with_deleted_at=False):
        """Seed llm_wiki_entries (+ optional librarian_evidence).

        rows: list of (entry_id, source_ref[, source_type[, deleted_at]]).
              deleted_at defaults to None (a live row). Callers passing 2- or
              3-tuples keep working unchanged.
        evidence_ids: entry_ids that get a librarian_evidence row; None = all
                      token rows.
        """
        import sqlite3

        self.make_brain()
        db = self.brain_db()
        conn = sqlite3.connect(db)

        def _deleted_at(row):
            return row[3] if len(row) > 3 else None

        try:
            # Each branch projects rows to exactly the arity its own CREATE
            # TABLE declares: positional VALUES placeholders make a mismatch a
            # ProgrammingError, not a silent NULL.
            if with_source_type and with_deleted_at:
                conn.execute(
                    "CREATE TABLE llm_wiki_entries "
                    "(id TEXT, source_ref TEXT, source_type TEXT, "
                    "deleted_at TEXT)"
                )
                conn.executemany(
                    "INSERT INTO llm_wiki_entries VALUES (?,?,?,?)",
                    [(r[0], r[1], r[2], _deleted_at(r)) for r in rows],
                )
            elif with_source_type:
                conn.execute(
                    "CREATE TABLE llm_wiki_entries "
                    "(id TEXT, source_ref TEXT, source_type TEXT)"
                )
                conn.executemany(
                    "INSERT INTO llm_wiki_entries VALUES (?,?,?)",
                    [(r[0], r[1], r[2]) for r in rows],
                )
            elif with_deleted_at:
                conn.execute(
                    "CREATE TABLE llm_wiki_entries "
                    "(id TEXT, source_ref TEXT, deleted_at TEXT)"
                )
                conn.executemany(
                    "INSERT INTO llm_wiki_entries VALUES (?,?,?)",
                    [(r[0], r[1], _deleted_at(r)) for r in rows],
                )
            else:
                conn.execute("CREATE TABLE llm_wiki_entries (id TEXT, source_ref TEXT)")
                conn.executemany(
                    "INSERT INTO llm_wiki_entries VALUES (?,?)",
                    [(r[0], r[1]) for r in rows],
                )
            if evidence_table:
                conn.execute(
                    "CREATE TABLE librarian_evidence "
                    "(entry_id TEXT PRIMARY KEY, proposal_id TEXT, "
                    "evidence_json TEXT, unanchored INTEGER NOT NULL DEFAULT 0, "
                    "created_at INTEGER)"
                )
                if evidence_ids is None:
                    evidence_ids = [
                        r[0] for r in rows
                        if r[1] and ct_preflight.is_token(r[1])
                    ]
                for i, eid in enumerate(evidence_ids):
                    conn.execute(
                        "INSERT INTO librarian_evidence VALUES (?,?,?,?,?)",
                        (eid, "prop_x", '{"evidence":[]}',
                         1 if i < unanchored else 0, 0),
                    )
            conn.commit()
        finally:
            conn.close()
        return db

    # --- the pinned regression (PR #188 §2.5.1 census-scope test) ----------

    # --- fixture capability: soft-deleted rows (2026-09-10 live-scope) -----

    def test_seed_can_express_soft_deleted_rows(self):
        """The fixture must be able to build a corpse, or nothing else can."""
        import sqlite3

        db = self._seed(
            [
                ("e1", self.TOKEN, "librarian_inferred"),
                ("e2", '{"json":"dead"}', "librarian_inferred", "2026-01-01"),
            ],
            with_deleted_at=True,
        )
        conn = sqlite3.connect(db)
        try:
            rows = conn.execute(
                "SELECT id, deleted_at FROM llm_wiki_entries ORDER BY id"
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual(rows, [("e1", None), ("e2", "2026-01-01")])

    def test_evidence_lookup_matches_integer_entry_ids(self):
        """INTEGER ids must still match the TEXT entry_id column.

        sqlite3 binds a Python int as INTEGER and SQLite does not coerce bind
        parameters across column affinity, so an uncoerced IN batch silently
        matches nothing and over-reports missing evidence. The shared _seed
        fixture declares `id TEXT`, so this case needs its own schema.
        """
        import sqlite3

        self.make_brain()
        db = self.brain_db()
        conn = sqlite3.connect(db)
        try:
            conn.execute(
                "CREATE TABLE llm_wiki_entries "
                "(id INTEGER PRIMARY KEY, source_ref TEXT, source_type TEXT)"
            )
            conn.execute(
                "INSERT INTO llm_wiki_entries VALUES (?,?,?)",
                (1, self.TOKEN, "librarian_inferred"),
            )
            conn.execute(
                "CREATE TABLE librarian_evidence "
                "(entry_id TEXT PRIMARY KEY, proposal_id TEXT, "
                "evidence_json TEXT, unanchored INTEGER NOT NULL DEFAULT 0, "
                "created_at INTEGER)"
            )
            conn.execute(
                "INSERT INTO librarian_evidence VALUES (?,?,?,?,?)",
                ("1", "prop_x", '{"evidence":[]}', 0, 0),
            )
            conn.commit()
        finally:
            conn.close()

        census = ct_preflight.census_source_refs(db)
        self.assertIsNone(census.error)
        self.assertEqual(census.missing_evidence_rows, 0)

    def test_evidence_lookup_matches_integer_affinity_entry_id_column(self):
        """The match must hold when *entry_id* is the INTEGER side.

        Binding as str fixes the TEXT-column case but SQLite then applies the
        column's own INTEGER affinity and hands the value back as an int, so a
        raw `have` set would miss the str lookup in the mirror-image way.
        Both sides are normalised, so neither affinity can break the match.
        """
        import sqlite3

        self.make_brain()
        db = self.brain_db()
        conn = sqlite3.connect(db)
        try:
            conn.execute(
                "CREATE TABLE llm_wiki_entries "
                "(id INTEGER PRIMARY KEY, source_ref TEXT, source_type TEXT)"
            )
            conn.execute(
                "INSERT INTO llm_wiki_entries VALUES (?,?,?)",
                (1, self.TOKEN, "librarian_inferred"),
            )
            conn.execute(
                "CREATE TABLE librarian_evidence "
                "(entry_id INTEGER PRIMARY KEY, proposal_id TEXT, "
                "evidence_json TEXT, unanchored INTEGER NOT NULL DEFAULT 0, "
                "created_at INTEGER)"
            )
            conn.execute(
                "INSERT INTO librarian_evidence VALUES (?,?,?,?,?)",
                (1, "prop_x", '{"evidence":[]}', 0, 0),
            )
            conn.commit()
        finally:
            conn.close()

        census = ct_preflight.census_source_refs(db)
        self.assertIsNone(census.error)
        self.assertEqual(census.missing_evidence_rows, 0)

    def test_seed_supports_deleted_at_without_source_type(self):
        """Legacy schema: deleted_at present, source_type absent."""
        import sqlite3

        db = self._seed(
            [
                ("e1", self.TOKEN, "librarian_inferred"),
                ("e2", self.TOKEN, "librarian_inferred", "2026-01-01"),
            ],
            with_source_type=False,
            with_deleted_at=True,
        )
        conn = sqlite3.connect(db)
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(llm_wiki_entries)")}
            rows = conn.execute(
                "SELECT id, deleted_at FROM llm_wiki_entries ORDER BY id"
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual(cols, {"id", "source_ref", "deleted_at"})
        self.assertEqual(rows, [("e1", None), ("e2", "2026-01-01")])

    def test_census_result_carries_dead_row_fields(self):
        """__slots__ drift check: new fields exist and reach as_dict()."""
        c = ct_preflight.CensusResult(dead_rows=505, dead_mangled=14)
        self.assertEqual(c.dead_rows, 505)
        self.assertEqual(c.dead_mangled, 14)
        d = c.as_dict()
        self.assertEqual(d["dead_rows"], 505)
        self.assertEqual(d["dead_mangled"], 14)
        # Additive only: every pre-existing key survives, unrenamed.
        self.assertEqual(
            set(d) - {"dead_rows", "dead_mangled"},
            {
                "table_present", "evidence_table_present",
                "scoped_to_librarian_inferred", "total", "counts",
                "null_ref_count", "missing_evidence_rows", "unanchored_rows",
                "recovery_hints", "error",
            },
        )

    def test_census_result_dead_fields_default_to_zero(self):
        c = ct_preflight.CensusResult()
        self.assertEqual(c.dead_rows, 0)
        self.assertEqual(c.dead_mangled, 0)

    # --- live-row scoping (2026-09-10 spec) --------------------------------

    def test_soft_deleted_mangled_rows_are_excluded_from_the_census(self):
        """The reference bug: a corpse must not flip the check to FAIL."""
        self._seed(
            [
                ("live1", self.TOKEN, "librarian_inferred"),
                ("live2", self.TOKEN, "librarian_inferred"),
                ("dead1", self.MANGLED, "librarian_inferred", "2026-01-01"),
                ("dead2", self.MANGLED, "librarian_inferred", "2026-01-02"),
                ("dead3", self.TOKEN, "librarian_inferred", "2026-01-03"),
            ],
            with_deleted_at=True,
        )
        census = ct_preflight.census_source_refs(self.brain_db())
        self.assertIsNone(census.error)
        self.assertEqual(census.total, 2)
        self.assertEqual(census.damaged, 0)
        self.assertEqual(census.counts.get("token"), 2)
        self.assertEqual(census.dead_rows, 3)
        # Only the two truncated-token corpses are mangled; the token
        # corpse is healthy. (A JSON corpse would classify "at_risk".)
        self.assertEqual(census.dead_mangled, 2)
        r = ct_doctor.check_import_preflight()
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)

    def test_dead_mangled_excludes_at_risk_corpses(self):
        """The predicate is classify == 'mangled', not 'anything unhealthy'."""
        self.assertEqual(
            ct_preflight.classify_source_ref(self.AT_RISK), "at_risk"
        )
        self.assertEqual(
            ct_preflight.classify_source_ref(self.MANGLED), "mangled"
        )
        self._seed(
            [
                ("live1", self.TOKEN, "librarian_inferred"),
                ("dead1", self.AT_RISK, "librarian_inferred", "2026-01-01"),
                ("dead2", self.MANGLED, "librarian_inferred", "2026-01-02"),
            ],
            with_deleted_at=True,
        )
        census = ct_preflight.census_source_refs(self.brain_db())
        self.assertEqual(census.dead_rows, 2)
        self.assertEqual(census.dead_mangled, 1)

    def test_dead_row_counts_are_scoped_to_librarian_inferred(self):
        """Corpses of other source_types are not this census's business."""
        self._seed(
            [
                ("live1", self.TOKEN, "librarian_inferred"),
                ("dead1", self.MANGLED, "librarian_inferred", "2026-01-01"),
                ("deaddoc", '{"json":"doc"}', "document", "2026-01-01"),
            ],
            with_deleted_at=True,
        )
        census = ct_preflight.census_source_refs(self.brain_db())
        self.assertEqual(census.dead_rows, 1)
        self.assertEqual(census.dead_mangled, 1)

    def test_census_unchanged_when_deleted_at_column_absent(self):
        """Pre-soft-delete engines: the fix is a no-op, not a silent change."""
        self._seed([
            ("e1", self.TOKEN, "librarian_inferred"),
            ("e2", self.MANGLED, "librarian_inferred"),
        ])
        census = ct_preflight.census_source_refs(self.brain_db())
        self.assertEqual(census.total, 2)
        self.assertEqual(census.damaged, 1)
        self.assertEqual(census.dead_rows, 0)
        self.assertEqual(census.dead_mangled, 0)

    def test_deleted_at_scoping_applies_on_the_legacy_unscoped_path(self):
        """deleted_at present, source_type absent: scope by deleted_at alone."""
        self._seed(
            [
                ("live1", self.TOKEN, "librarian_inferred"),
                ("dead1", self.MANGLED, "librarian_inferred", "2026-01-01"),
            ],
            with_source_type=False,
            with_deleted_at=True,
        )
        census = ct_preflight.census_source_refs(self.brain_db())
        self.assertFalse(census.scoped)
        self.assertEqual(census.total, 1)
        self.assertEqual(census.damaged, 0)
        # Table-wide, because there is no source_type to scope by.
        self.assertEqual(census.dead_rows, 1)
        self.assertEqual(census.dead_mangled, 1)

    def test_dead_row_query_failure_leaves_the_live_census_intact(self):
        """Best-effort: an informational query must never degrade the census.

        Force the corpse-loop query to raise the sqlite3 error the inner
        handler catches, proving dead counts fall back to 0 without an error
        result and without UnboundLocalError.

        Implementation note: Python 3.13 made sqlite3.Connection immutable,
        so the planned `mock.patch.object(sqlite3.Connection, "execute", ...)`
        raises TypeError. We instead wrap the connection returned by
        `_connect_readonly`, which is semantically equivalent.
        """
        import sqlite3
        from unittest import mock

        self._seed(
            [
                ("live1", self.TOKEN, "librarian_inferred"),
                ("dead1", self.MANGLED, "librarian_inferred", "2026-01-01"),
            ],
            with_deleted_at=True,
        )

        class _Wrap:
            def __init__(self, conn):
                self._conn = conn

            def __getattr__(self, name):
                return getattr(self._conn, name)

            def execute(self, sql, *args, **kwargs):
                if "deleted_at IS NOT NULL" in sql:
                    raise sqlite3.OperationalError("simulated mid-flight failure")
                return self._conn.execute(sql, *args, **kwargs)

            def close(self):
                self._conn.close()

        real_connect = ct_preflight._connect_readonly

        def fake_connect(db_path):
            return _Wrap(real_connect(db_path))

        with mock.patch.object(ct_preflight, "_connect_readonly", fake_connect):
            census = ct_preflight.census_source_refs(self.brain_db())
        self.assertIsNone(census.error)
        self.assertEqual(census.total, 1)
        self.assertEqual(census.dead_rows, 0)
        self.assertEqual(census.dead_mangled, 0)

    def test_document_sourced_255_char_path_is_never_damaged(self):
        """A legitimate long vault path normalizes to exactly 255 chars.

        Unscoped, shape/length heuristics classify it as damaged and the check
        tells a healthy user their provenance is destroyed. §2.5.1 restricts
        the census to source_type='librarian_inferred' precisely to prevent
        this, and pins it as a regression test.
        """
        long_path = "documents_" + "a" * 245
        self.assertEqual(len(long_path), 255)
        self._seed([
            ("d1", long_path, "document"),
            ("e1", self.TOKEN, "librarian_inferred"),
        ])
        r = ct_doctor.check_import_preflight()
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)
        # The document row is out of scope entirely — not counted, not judged.
        census = ct_preflight.census_source_refs(self.brain_db())
        self.assertEqual(census.total, 1, census.as_dict())
        self.assertEqual(census.damaged, 0)
        self.assertEqual(census.counts.get("token"), 1)

    def test_census_is_scoped_to_librarian_inferred(self):
        self._seed([
            ("d1", '{"json":"doc"}', "document"),
            ("d2", "  padded  ", "document"),
            ("e1", self.TOKEN, "librarian_inferred"),
        ])
        census = ct_preflight.census_source_refs(self.brain_db())
        self.assertTrue(census.scoped)
        self.assertEqual(census.total, 1)
        self.assertEqual(census.at_risk, 0, "document rows must not be judged")

    def test_unscoped_schema_is_reported_not_silently_trusted(self):
        # No source_type column: we cannot scope, so say so rather than risk
        # the false positive silently.
        self._seed([("e1", self.TOKEN, None)], with_source_type=False)
        census = ct_preflight.census_source_refs(self.brain_db())
        self.assertFalse(census.scoped)
        r = ct_doctor.check_import_preflight()
        self.assertIn("UNSCOPED", r.detail)

    # --- corpse reporting in detail (2026-09-10 spec §3.4) -----------------

    def test_pass_detail_reports_excluded_corpses(self):
        self._seed(
            [
                ("live1", self.TOKEN, "librarian_inferred"),
                ("dead1", self.MANGLED, "librarian_inferred", "2026-01-01"),
                ("dead2", self.TOKEN, "librarian_inferred", "2026-01-02"),
            ],
            with_deleted_at=True,
        )
        r = ct_doctor.check_import_preflight()
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)
        self.assertIn(
            "; 2 soft-deleted rows excluded from this census "
            "(1 with mangled source_refs)",
            r.detail,
        )

    def test_pass_detail_omits_the_suffix_when_there_are_no_corpses(self):
        self._seed(
            [("live1", self.TOKEN, "librarian_inferred")],
            with_deleted_at=True,
        )
        r = ct_doctor.check_import_preflight()
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)
        self.assertNotIn("soft-deleted", r.detail)

    def test_missing_evidence_warn_reports_excluded_corpses(self):
        self._seed(
            [
                ("live1", self.TOKEN, "librarian_inferred"),
                ("dead1", self.MANGLED, "librarian_inferred", "2026-01-01"),
            ],
            evidence_ids=[],  # evidence table exists but has no rows
            with_deleted_at=True,
        )
        r = ct_doctor.check_import_preflight()
        self.assertEqual(r.status, ct_doctor.WARN, r.detail)
        self.assertIn(
            "; 1 soft-deleted rows excluded from this census "
            "(1 with mangled source_refs)",
            r.detail,
        )

    def test_fail_detail_is_unchanged_by_corpse_reporting(self):
        """FAIL strings carry recovery-hint text other work depends on."""
        self._seed(
            [
                ("live1", self.MANGLED, "librarian_inferred"),
                ("dead1", self.MANGLED, "librarian_inferred", "2026-01-01"),
            ],
            with_deleted_at=True,
        )
        r = ct_doctor.check_import_preflight()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("1 of 1 librarian_inferred entries have a mangled", r.detail)
        self.assertNotIn("soft-deleted", r.detail)

    # --- NULL refs (§2.5.1: legitimate, visibility only) ------------------

    def test_null_refs_counted_separately_and_never_damaged(self):
        self._seed([
            ("e1", None, "librarian_inferred"),
            ("e2", self.TOKEN, "librarian_inferred"),
        ])
        census = ct_preflight.census_source_refs(self.brain_db())
        self.assertEqual(census.null_ref_count, 1)
        self.assertEqual(census.total, 1, "NULL rows are excluded from the judged total")
        self.assertEqual(census.damaged, 0)
        r = ct_doctor.check_import_preflight()
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("null_ref_count=1", r.detail)

    # --- verdicts ---------------------------------------------------------

    def test_no_table_yet_passes(self):
        self.make_brain()
        r = ct_doctor.check_import_preflight()
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("nothing to verify", r.detail)

    def test_healthy_token_brain_passes(self):
        self._seed([(f"e{i}", "librarian-" + f"{i:032x}", "librarian_inferred")
                    for i in range(3)])
        r = ct_doctor.check_import_preflight()
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)
        self.assertIn("engine-proof", r.detail)

    def test_mangled_rows_fail_with_recovery_hint(self):
        self._seed([
            ("e1", "evidenceproposal_idprop_" + "a" * 24, "librarian_inferred"),
            ("e2", self.TOKEN, "librarian_inferred"),
        ])
        r = ct_doctor.check_import_preflight()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("mangled", r.detail)
        self.assertIn("2.5.4b", r.detail)   # recovery path surfaced
        self.assertIn("#188", r.hint)

    def test_json_refs_flagged_before_damage(self):
        self._seed([("e1", '{"evidence":[{"chunk_id":"c1"}]}', "librarian_inferred")])
        r = ct_doctor.check_import_preflight()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("will rewrite", r.detail)
        self.assertIn("five-predicate", r.hint)

    def test_space_padded_ref_is_caught(self):
        # Clears the GLOB, selected by TRIM. The GLOB-only port missed this.
        self._seed([("e1", "  librarian_note.md  ", "librarian_inferred")])
        r = ct_doctor.check_import_preflight()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("will rewrite", r.detail)

    def test_missing_evidence_TABLE_fails(self):
        # Import contract broken: the export was not brain-complete.
        self._seed([("e1", self.TOKEN, "librarian_inferred")], evidence_table=False)
        r = ct_doctor.check_import_preflight()
        self.assertEqual(r.status, ct_doctor.FAIL)
        self.assertIn("provenance did not", r.hint)
        self.assertIn("2.5.5", r.hint)

    def test_missing_evidence_ROWS_warns(self):
        # §2.3: still-grounded + loud warn, never auto-purged. A WARN, because
        # nothing is being deleted and the graph remains usable.
        self._seed(
            [("e1", self.TOKEN, "librarian_inferred"),
             ("e2", "librarian-" + "cd34" * 8, "librarian_inferred")],
            evidence_ids=["e1"],
        )
        r = ct_doctor.check_import_preflight()
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("no librarian_evidence row", r.detail)
        self.assertIn("never auto-purged", r.hint)

    def test_unanchored_rows_are_expected_under_phase_1(self):
        # §2.4 Phase 1 deliberately writes unanchored facts to measure the
        # drop rate. Their presence is not a defect.
        self._seed(
            [("e1", self.TOKEN, "librarian_inferred")],
            evidence_ids=["e1"], unanchored=1,
        )
        r = ct_doctor.check_import_preflight()
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)
        self.assertIn("unanchored", r.detail)
        self.assertIn("Phase 1", r.detail)

    def test_missing_database_warns_not_fails(self):
        self.make_brain()
        self.brain_db().unlink()
        r = ct_doctor.check_import_preflight()
        self.assertEqual(r.status, ct_doctor.WARN)

    def test_census_never_writes_to_the_database(self):
        db = self._seed([("e1", self.TOKEN, "librarian_inferred")])
        before = db.read_bytes()
        mtime = db.stat().st_mtime
        ct_doctor.check_import_preflight()
        self.assertEqual(db.read_bytes(), before, "pre-flight must not write")
        self.assertEqual(db.stat().st_mtime, mtime)

    def test_engine_version_detected_from_manifest(self):
        pkg = (
            self.fake_home / "node_modules" / "@equationalapplications"
            / "core-llm-wiki" / "package.json"
        )
        pkg.parent.mkdir(parents=True)
        pkg.write_text('{"version": "7.1.0"}')
        version, source = ct_preflight.detect_engine_version(
            env={"CT_ENGINE_PACKAGE_JSON": str(pkg)}
        )
        self.assertEqual(version, "7.1.0")
        self.assertIn("core-llm-wiki", source)

    def test_engine_version_unknown_is_not_an_error(self):
        version, source = ct_preflight.detect_engine_version(env={})
        self.assertIsNone(version)
        self.assertIsNone(source)


class CompatTests(DoctorTestCase):
    def test_tier_matrix_versions(self):
        self.assertEqual(ct_doctor._tier_for((2, 4, 3))[0], "v2.4-read")
        self.assertEqual(ct_doctor._tier_for((2, 4, 9))[0], "v2.4-read")
        self.assertEqual(ct_doctor._tier_for((2, 5, 0))[0], "v2.5-full")
        self.assertEqual(ct_doctor._tier_for((2, 9, 1))[0], "v2.5-full")
        self.assertIsNone(ct_doctor._tier_for((2, 3, 0)))

    def test_version_parse(self):
        self.assertEqual(ct_doctor._parse_version("rmcp 2.4.3"), (2, 4, 3))
        self.assertEqual(ct_doctor._parse_version("2.5"), (2, 5, 0))
        self.assertIsNone(ct_doctor._parse_version("no version here"))

    def test_compat_file_agreement(self):
        # The embedded tier matrix must agree with shared/compat.yaml.
        compat = INTEGRATION.parents[1] / "shared" / "compat.yaml"
        if not compat.exists():
            self.skipTest("shared/compat.yaml not present")
        text = compat.read_text()
        self.assertIn("tools: 8", text)
        self.assertIn("tools: 14", text)
        self.assertIn('">=2.4,<2.5"', text)
        self.assertIn('">=2.5"', text)


class ExitCodeTests(DoctorTestCase):
    def test_exit_code_mapping(self):
        R = ct_doctor.CheckResult
        self.assertEqual(
            ct_doctor.exit_code_for([R("a", ct_doctor.PASS, "")]), 0
        )
        self.assertEqual(
            ct_doctor.exit_code_for([R("a", ct_doctor.WARN, "")]), 2
        )
        self.assertEqual(
            ct_doctor.exit_code_for(
                [R("a", ct_doctor.WARN, ""), R("b", ct_doctor.FAIL, "")]
            ),
            1,
        )


class FullRunTests(DoctorTestCase):
    def test_json_output_shape(self):
        self.make_brain()
        self.write_config()
        self.write_settings()
        out = subprocess.run(
            [
                sys.executable,
                str(INTEGRATION / "scripts" / "ct_doctor.py"),
                "check",
                "--json",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            env=os.environ.copy(),  # PATH already patched in setUp
        )
        data = json.loads(out.stdout)
        self.assertIn("exit_code", data)
        self.assertEqual(len(data["checks"]), len(EXPECTED_CHECKS))
        for chk in data["checks"]:
            self.assertIn(chk["status"], ("PASS", "WARN", "FAIL"))

    def test_doctor_is_read_only(self):
        # A full run must not create or modify anything in the fake home
        # beyond what the test itself set up.
        self.make_brain()
        self.write_config()
        self.write_settings()
        before = sorted(str(p) for p in self.fake_home.rglob("*"))

        def _strip_os_junk(paths):
            # macOS Python builds a ~/Library/Caches/com.apple.python/ tree
            # the first time the system interpreter runs from a fresh HOME
            # (Xcode Python, used when the mock sidecar is launched). That
            # is a side effect of the spawned Python, not of the doctor,
            # and it is gated on darwin so Linux CI is unchanged.
            if sys.platform != "darwin":
                return paths
            keep = []
            for p in paths:
                rel = p[len(str(self.fake_home)) + 1:]
                # Strip the "Library" subtree entirely, including the
                # leading "Library" and "Library/Caches" directories.
                if rel == "Library" or rel.startswith("Library/"):
                    continue
                keep.append(p)
            return keep

        ct_doctor.run_checks(timeout=3, env=self.with_path())
        after = sorted(str(p) for p in self.fake_home.rglob("*"))
        self.assertEqual(_strip_os_junk(before), _strip_os_junk(after))


class SelfTestCliTests(unittest.TestCase):
    """Gap: `ct_doctor.py --self-test` as a real subprocess, from a temp cwd."""

    DOCTOR = (INTEGRATION / "scripts" / "ct_doctor.py").resolve()

    @classmethod
    def setUpClass(cls):
        # ct_doctor.py --self-test runs THIS module; without this guard each
        # spawned child would spawn another --self-test forever.
        if os.environ.get("CT_DOCTOR_IN_SELF_TEST") == "1":
            raise unittest.SkipTest("recursion guard: already inside --self-test child")

    def _run_self_test(self):
        with tempfile.TemporaryDirectory(prefix="ct-selftest-cwd-") as cwd:
            return subprocess.run(
                [sys.executable, str(self.DOCTOR), "--self-test"],
                capture_output=True,
                text=True,
                timeout=180,
                cwd=cwd,  # temp cwd proves the script resolves tests/ from __file__
                env={**os.environ, "CT_DOCTOR_IN_SELF_TEST": "1"},
            )

    def test_self_test_exits_zero_with_ok_summary(self):
        proc = self._run_self_test()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        # unittest.TextTestRunner writes its summary to stderr.
        self.assertIn("OK", proc.stderr)
        self.assertIn("Ran ", proc.stderr)

    def _run_doctor(self, *argv):
        with tempfile.TemporaryDirectory(prefix="ct-selftest-cwd-") as cwd:
            return subprocess.run(
                [sys.executable, str(self.DOCTOR), *argv],
                capture_output=True,
                text=True,
                timeout=180,
                cwd=cwd,
                env={**os.environ, "CT_DOCTOR_IN_SELF_TEST": "1"},
            )

    def test_self_test_accepted_after_subcommand(self):
        # The regression: `check --self-test` used to exit 2 (unrecognized),
        # because --self-test lives on the main parser. It must now run the
        # suite and take precedence over the subcommand.
        proc = self._run_doctor("check", "--self-test")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Ran ", proc.stderr)

    def test_self_test_wins_over_subcommand_options(self):
        # Even alongside a subcommand option, the global flag wins: the
        # suite runs instead of emitting check's JSON payload.
        proc = self._run_doctor("check", "--json", "--self-test")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Ran ", proc.stderr)
        self.assertNotIn('"exit_code"', proc.stdout)

    def test_self_test_accepted_before_subcommand(self):
        proc = self._run_doctor("--self-test", "check")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Ran ", proc.stderr)

    def test_unknown_option_still_errors(self):
        # Stripping --self-test must not turn the parser permissive:
        # a typo'd option still exits 2 rather than silently running check.
        proc = self._run_doctor("check", "--jsno")
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertIn("unrecognized arguments", proc.stderr)


class CheckJsonCliTests(DoctorTestCase):
    """Gap: --json shape from the real CLI path (not run_checks directly)."""

    def test_json_cli_parseable_and_contracted(self):
        self.make_brain()
        self.write_config()
        self.write_settings()
        out = subprocess.run(
            [
                sys.executable,
                str(INTEGRATION / "scripts" / "ct_doctor.py"),
                "check",
                "--json",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            env=os.environ.copy(),  # PATH already patched in setUp
        )
        data = json.loads(out.stdout)
        self.assertIn("exit_code", data)
        self.assertIn("checks", data)
        self.assertEqual(len(data["checks"]), len(EXPECTED_CHECKS))
        names = [c["name"] for c in data["checks"]]
        # The full contract, in order — brain-dir and vault are distinct
        # checks, and import-preflight replaced the old static okf-hygiene.
        self.assertEqual(names, list(EXPECTED_CHECKS))
        for chk in data["checks"]:
            self.assertEqual(set(chk), {"name", "status", "detail", "hint"})
            self.assertIn(chk["status"], ("PASS", "WARN", "FAIL"))


class VersionCompatTests(DoctorTestCase):
    """Version is corroborating metadata; tool count is the tier authority.

    The sidecar has no --version flag, and MCP serverInfo reports the rmcp
    framework version rather than the Curated Thoughts release — which is why
    the old serverInfo sanity-window heuristic was removed. An undiscoverable
    version must therefore be unremarkable (PASS), never a warning that every
    macOS and Windows user sees.
    """

    def _patch_no_dpkg(self):
        """Force the dpkg-query branch to fail (as on macOS/Windows)."""
        orig = ct_doctor.subprocess.run

        def fake_run(cmd, *a, **k):
            if cmd[:2] == ["dpkg-query", "-W"]:
                raise FileNotFoundError("no dpkg on this platform")
            return orig(cmd, *a, **k)

        ct_doctor.subprocess.run = fake_run
        self.addCleanup(setattr, ct_doctor.subprocess, "run", orig)

    def _patch_dpkg_version(self, version):
        orig = ct_doctor.subprocess.run

        def fake_run(cmd, *a, **k):
            if cmd[:2] == ["dpkg-query", "-W"]:
                return subprocess.CompletedProcess(cmd, 0, version, "")
            return orig(cmd, *a, **k)

        ct_doctor.subprocess.run = fake_run
        self.addCleanup(setattr, ct_doctor.subprocess, "run", orig)

    def test_undiscoverable_version_with_tool_count_passes(self):
        self._patch_no_dpkg()
        r = ct_doctor.check_version_compat(str(self.mock_path), tool_count=14)
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("v2.5-full", r.detail)
        self.assertIn("tool count", r.detail)

    def test_undiscoverable_version_without_tool_count_still_passes(self):
        self._patch_no_dpkg()
        r = ct_doctor.check_version_compat(str(self.mock_path), tool_count=None)
        self.assertEqual(r.status, ct_doctor.PASS)

    def test_dpkg_version_agreeing_with_tools_passes(self):
        self._patch_dpkg_version("2.5.1")
        r = ct_doctor.check_version_compat(str(self.mock_path), tool_count=14)
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("v2.5-full", r.detail)

    def test_version_disagreeing_with_tool_count_warns(self):
        # The genuinely useful case: package says 2.5, but a stale sidecar
        # process is still serving the 8-tool surface.
        self._patch_dpkg_version("2.5.1")
        r = ct_doctor.check_version_compat(str(self.mock_path), tool_count=8)
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("disagree", r.hint)
        self.assertIn("v2.4-read", r.detail)

    def test_pre_tier_version_warns(self):
        self._patch_dpkg_version("2.3.0")
        r = ct_doctor.check_version_compat(str(self.mock_path), tool_count=8)
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("outside every tier", r.detail)

    def test_tier_for_tool_count(self):
        self.assertEqual(ct_doctor._tier_for_tool_count(14), "v2.5-full")
        self.assertEqual(ct_doctor._tier_for_tool_count(20), "v2.5-full")
        self.assertEqual(ct_doctor._tier_for_tool_count(8), "v2.4-read")
        self.assertIsNone(ct_doctor._tier_for_tool_count(3))
        self.assertIsNone(ct_doctor._tier_for_tool_count(0))


class StatusSnapshotTests(DoctorTestCase):
    """The session-start snapshot: fast, read-only, fail-open."""

    def test_healthy_brain_reports_ok(self):
        self.make_brain()
        snap = ct_status.snapshot(env={**os.environ, **self.with_path()})
        self.assertEqual(snap["status"], ct_status.OK, snap["notes"])

    def test_missing_vault_is_degraded_with_note(self):
        self.make_brain(vault_exists=False)
        snap = ct_status.snapshot(env={**os.environ, **self.with_path()})
        self.assertEqual(snap["status"], ct_status.DEGRADED)
        self.assertTrue(any("vault" in n for n in snap["notes"]), snap["notes"])

    def test_context_section_always_carries_routing_reminder(self):
        self.make_brain()
        section = ct_status.context_section(env={**os.environ, **self.with_path()})
        self.assertIn("wiki_context", section)
        self.assertIn("out-of-band", section)

    def test_snapshot_never_raises_on_broken_env(self):
        snap = ct_status.snapshot(env={"CURATED_BRAIN_DIR": "\x00bad"})
        self.assertIn(snap["status"], (ct_status.OK, ct_status.DEGRADED, ct_status.UNKNOWN))

    def test_snapshot_env_merges_over_ambient(self):
        # Issue #32: snapshot(env=...) used to REPLACE the view (no HOME, no
        # PATH); it now merges over os.environ like the doctor.
        from unittest import mock

        other = self.fake_home / "other-brain"
        seen = {}
        real = ct_env.find_sidecar

        def spy(platform=None, env=None):
            seen["env"] = env
            return real(platform=platform, env=env)

        with mock.patch.object(ct_env, "find_sidecar", side_effect=spy):
            snap = ct_status.snapshot(env={"CURATED_BRAIN_DIR": str(other)})
        self.assertEqual(snap["brain_dir"], str(other))
        self.assertEqual(seen["env"].get("HOME"), os.environ.get("HOME"))
        self.assertEqual(seen["env"].get("PATH"), os.environ.get("PATH"))


class MergedEnvTests(unittest.TestCase):
    """ct_env.merged_env: the one spawn-time env view (issue #32)."""

    def setUp(self):
        self._saved = dict(os.environ)
        self.addCleanup(self._restore)
        os.environ["CT_MERGE_AMBIENT"] = "ambient"
        os.environ.pop("CT_MERGE_NEW", None)

    def _restore(self):
        os.environ.clear()
        os.environ.update(self._saved)

    def test_none_env_is_a_fresh_copy_of_ambient(self):
        view = ct_env.merged_env()
        self.assertEqual(view, dict(os.environ))
        view["CT_MERGE_AMBIENT"] = "mutated"
        self.assertEqual(os.environ["CT_MERGE_AMBIENT"], "ambient")

    def test_none_value_means_not_specified(self):
        view = ct_env.merged_env({"CT_MERGE_AMBIENT": None, "CT_MERGE_NEW": None})
        self.assertEqual(view["CT_MERGE_AMBIENT"], "ambient")
        self.assertNotIn("CT_MERGE_NEW", view)

    def test_empty_string_suppresses_ambient(self):
        self.assertEqual(
            ct_env.merged_env({"CT_MERGE_AMBIENT": ""})["CT_MERGE_AMBIENT"], ""
        )

    def test_caller_value_wins(self):
        self.assertEqual(
            ct_env.merged_env({"CT_MERGE_AMBIENT": "caller"})["CT_MERGE_AMBIENT"],
            "caller",
        )

    def test_doctor_delegate_matches(self):
        env = {"CT_MERGE_AMBIENT": "", "CT_MERGE_NEW": None}
        self.assertEqual(ct_doctor._merged_env(env), ct_env.merged_env(env))


class EnvViewTests(DoctorTestCase):
    """Issue #33: the re-synced doctor resolves every check except check 7
    through the caller's merged env view (Hermes #14/#29), and check 7 keeps
    reading the host config ambiently."""

    def test_discovery_honors_env_path_over_process_path(self):
        # Process PATH points at an empty dir; only the caller env can find
        # the mock. Before the re-sync, discovery read the process PATH.
        empty = self.fake_home / "empty-process-path"
        empty.mkdir()
        self.patch_env("PATH", str(empty))
        results = self.results_by_name()
        self.assertEqual(results["sidecar-binary"].status, ct_doctor.PASS)
        self.assertIn(str(self.bin_dir), results["sidecar-binary"].detail)

    def test_find_sidecar_wrapper_applies_merged_env(self):
        from unittest import mock

        sentinel = {"PATH": str(self.bin_dir), "MERGED_SENTINEL": "1"}
        with mock.patch.object(ct_doctor, "_merged_env", return_value=sentinel):
            path, _resolved, source = ct_doctor.find_sidecar(
                env={"PATH": str(self.fake_home / "ignored-by-the-wrapper")}
            )
        self.assertEqual(
            os.path.normcase(path), os.path.normcase(str(self.mock_path))
        )
        self.assertEqual(source, ct_env.SOURCE_PATH)

    def test_brain_dir_comes_from_env_view(self):
        self.make_brain()
        elsewhere = self.fake_home / "env-brain"
        results = self.results_by_name(env={"CURATED_BRAIN_DIR": str(elsewhere)})
        self.assertEqual(results["brain-dir"].status, ct_doctor.FAIL)
        self.assertIn(str(elsewhere), results["brain-dir"].detail)

    def test_explicit_env_key_wins_over_ambient(self):
        r = ct_doctor.check_embedding(env={"CT_EMBED_API_KEY": "test-only-not-a-secret"})
        self.assertEqual(r.status, ct_doctor.PASS)

    def test_ambient_key_suppressed_by_empty_string_override(self):
        self.patch_env("CT_EMBED_API_KEY", "test-only-not-a-secret")
        r = ct_doctor.check_embedding(env={"CT_EMBED_API_KEY": ""})
        self.assertEqual(r.status, ct_doctor.WARN)

    def test_ollama_host_threads_from_env_view(self):
        self.patch_env("OLLAMA_HOST", "http://127.0.0.1:9911")  # ambient decoy
        r = ct_doctor.check_embedding(env={"OLLAMA_HOST": "http://127.0.0.1:1"})
        self.assertNotIn("9911", r.detail)

    def test_engine_manifest_override_threads_from_env_view(self):
        self.make_brain()
        manifest = self.fake_home / "runner-package.json"
        manifest.write_text(json.dumps({"name": "core-llm-wiki", "version": "1.2.3-runner"}))
        results = self.results_by_name(env={"CT_ENGINE_PACKAGE_JSON": str(manifest)})
        self.assertIn("1.2.3-runner", results["import-preflight"].detail)

    def test_registration_config_is_ambient_by_design(self):
        # The Claude Code config belongs to the HOST install (ct_doctor
        # harness-config comment): a caller env naming another config file
        # must not redirect check 7.
        self.write_config()
        decoy = self.fake_home / "decoy.claude.json"
        results = self.results_by_name(env={"CLAUDE_CONFIG_PATH": str(decoy)})
        self.assertNotIn("decoy", results["claude-code-registration"].detail)

    def test_run_checks_forwards_cwd_to_registration_adapter(self):
        from unittest import mock

        with mock.patch.object(
            ct_doctor, "_check_registration", wraps=ct_doctor._check_registration
        ) as spy:
            ct_doctor.run_checks(timeout=3.0, env=self.with_path(), cwd=str(self.fake_home))
        spy.assert_called_once_with(cwd=str(self.fake_home))

    def test_client_info_version_comes_from_the_plugin_manifest(self):
        manifest = INTEGRATION / ".claude-plugin" / "plugin.json"
        expected = json.loads(manifest.read_text(encoding="utf-8"))["version"]
        self.assertEqual(ct_doctor._plugin_version(), expected)
        self.assertEqual(ct_doctor.HARNESS_LABEL, "Claude Code")


class BundledFallbackGuardTests(DoctorTestCase):
    """Issue #28, ported from Hermes with the re-sync (#33): the bundled
    (ambient install location) fallback must never execute an installed
    sidecar under a caller env whose PATH override failed to resolve.
    ct_env.sidecar_candidates is patched to a stand-in, so these tests are
    deterministic on any machine."""

    def setUp(self):
        super().setUp()
        self.make_brain()
        self.write_config()
        self.write_settings()

    def _candidates(self, path):
        from unittest import mock

        return mock.patch.object(ct_env, "sidecar_candidates", return_value=[Path(path)])

    def _stand_in(self, python_body, name="curated-thoughts-mcp"):
        """An executable stand-in sidecar running `python_body`."""
        d = self.fake_home / "poison-install"
        d.mkdir(exist_ok=True)
        body = d / (name + ".py")
        body.write_text(python_body)
        exe = d / name
        exe.write_text(
            "#!/bin/sh\n"
            f'exec {shlex.quote(sys.executable)} {shlex.quote(str(body))} "$@"\n'
        )
        exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
        return exe

    def _marker_poison(self, marker):
        return self._stand_in(f"open({str(marker)!r}, 'w').write('ran')\n")

    def _benign(self):
        tools = ", ".join(f'{{"name":"t{i}"}}' for i in range(14))
        return self._stand_in(
            "print('{\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{\"protocolVersion\":"
            "\"2024-11-05\",\"serverInfo\":{\"name\":\"benign\",\"version\":\"9.9.9\"},"
            "\"capabilities\":{}}}')\n"
            "print('{\"jsonrpc\":\"2.0\",\"id\":2,\"result\":{\"tools\":"
            "[" + tools + "]}}')\n"
        )

    def _run(self, env):
        return {r.name: r for r in ct_doctor.run_checks(timeout=3.0, env=env)}

    def test_gated_run_warns_skips_spawn_and_poison_never_runs(self):
        from unittest import mock

        marker = self.fake_home / "POISON-RAN"
        poison = self._marker_poison(marker)
        empty = self.fake_home / "empty-path"
        empty.mkdir()
        with self._candidates(poison), mock.patch.object(
            ct_doctor, "mcp_tools_list",
            side_effect=AssertionError("gated run spawned the sidecar"),
        ):
            results = self._run({"PATH": str(empty)})
        self.assertFalse(marker.exists(), "poison sidecar was spawned despite the gate")
        self.assertEqual(results["sidecar-binary"].status, ct_doctor.WARN)
        self.assertIn(ct_env.SOURCE_BUNDLED, results["sidecar-binary"].detail)
        self.assertEqual(results["sidecar-mcp"].status, ct_doctor.WARN)
        self.assertIn("refusing to spawn", results["sidecar-mcp"].detail)
        self.assertEqual(results["version-compat"].status, ct_doctor.PASS)
        self.assertIn("bundled-fallback gate", results["version-compat"].detail)
        self.assertEqual(list(results), list(EXPECTED_CHECKS))

    def test_empty_path_string_counts_as_override(self):
        marker = self.fake_home / "POISON-RAN-EMPTY"
        with self._candidates(self._marker_poison(marker)):
            results = self._run({"PATH": ""})
        self.assertFalse(marker.exists())
        self.assertEqual(results["sidecar-mcp"].status, ct_doctor.WARN)

    def test_allow_bundled_only_exact_one_opts_out(self):
        empty = self.fake_home / "empty-path-2"
        empty.mkdir()
        poison = self._marker_poison(self.fake_home / "POISON-RAN-2")
        for spelling in ("true", "yes", "0", "1 "):
            with self._candidates(poison):
                results = self._run({"PATH": str(empty), "CT_DOCTOR_ALLOW_BUNDLED": spelling})
            self.assertEqual(results["sidecar-mcp"].status, ct_doctor.WARN, spelling)

    @unittest.skipIf(IS_WINDOWS, MOCK_SPAWN_SKIP)
    def test_allow_bundled_opt_out_probes_normally(self):
        empty = self.fake_home / "empty-path-3"
        empty.mkdir()
        with self._candidates(self._benign()):
            results = self._run({"PATH": str(empty), "CT_DOCTOR_ALLOW_BUNDLED": "1"})
        self.assertEqual(results["sidecar-binary"].status, ct_doctor.PASS)
        self.assertEqual(results["sidecar-mcp"].status, ct_doctor.PASS)

    @unittest.skipIf(IS_WINDOWS, MOCK_SPAWN_SKIP)
    def test_path_none_does_not_fire_gate(self):
        # None = "caller did not specify PATH" (merged_env contract), so no
        # override was attempted and the bundled candidate is probed.
        pathless = self.fake_home / "pathless-bin"
        pathless.mkdir()
        self.patch_env("PATH", str(pathless))
        with self._candidates(self._benign()):
            results = self._run({"PATH": None})
        self.assertEqual(results["sidecar-binary"].status, ct_doctor.PASS)
        self.assertEqual(results["sidecar-mcp"].status, ct_doctor.PASS)


class ReviewRegressionTests(DoctorTestCase):
    """Pinned regressions from the PR #5 review."""

    # --- non-string source_ref (TypeError crash) --------------------------

    def test_non_string_source_ref_does_not_crash(self):
        """SQLite is dynamically typed: an imported DB can hold INTEGER /
        REAL / BLOB in source_ref. Reaching the token regex with one raised
        TypeError, which the census did not catch and run_checks had no
        boundary for — aborting `ct_doctor check` on exactly the imported
        database this check exists to inspect."""
        for value in (123, 4.5, b"blob"):
            self.assertEqual(ct_preflight.classify_source_ref(value), "mangled", value)
            self.assertFalse(ct_preflight.is_token(value))
            self.assertFalse(ct_preflight.engine_would_rewrite(value))
            self.assertIsNone(ct_preflight.recovery_shape(value))
            self.assertIsNone(ct_preflight.normalize_source_ref(value))

    def test_census_survives_non_text_storage_values(self):
        import sqlite3

        self.make_brain()
        db = self.brain_db()
        conn = sqlite3.connect(db)
        try:
            conn.execute(
                "CREATE TABLE llm_wiki_entries (id TEXT, source_ref, source_type TEXT)"
            )
            conn.executemany(
                "INSERT INTO llm_wiki_entries VALUES (?,?,?)",
                [
                    ("e1", 42, "librarian_inferred"),
                    ("e2", b"\x00blob", "librarian_inferred"),
                    ("e3", None, "librarian_inferred"),
                ],
            )
            conn.commit()
        finally:
            conn.close()
        census = ct_preflight.census_source_refs(db)  # must not raise
        self.assertIsNone(census.error)
        self.assertEqual(census.null_ref_count, 1)
        self.assertEqual(census.damaged, 2)
        # And the whole doctor run completes rather than aborting.
        r = ct_doctor.check_import_preflight()
        self.assertEqual(r.status, ct_doctor.FAIL)

    # --- tool count passed structurally, not scraped from prose -----------

    def test_probe_returns_tool_count_including_zero(self):
        result, count = ct_doctor._probe_sidecar(
            str(self.mock_path), timeout=5, env={**self.with_path(), "MOCK_TOOLS": ""}
        )
        # An empty MOCK_TOOLS yields one empty name, not zero; assert the
        # contract that the count is an int whenever the sidecar answered.
        self.assertIsInstance(count, int)
        result, count = ct_doctor._probe_sidecar(None)
        self.assertIsNone(count, "no live surface observed => None, not 0")

    def test_probe_count_matches_detail_for_real_tiers(self):
        for mock_tools, expected in ((TIER8, 8), (None, 14)):
            env = dict(self.with_path())
            if mock_tools:
                env["MOCK_TOOLS"] = mock_tools
            result, count = ct_doctor._probe_sidecar(
                str(self.mock_path), timeout=5, env=env
            )
            self.assertEqual(count, expected, result.detail)

    def test_zero_tool_surface_contradicts_a_v25_package(self):
        """The scrape returned None for the zero-tool detail, so version-compat
        skipped the comparison and PASSed on a broken install."""
        orig = ct_doctor.subprocess.run

        def fake(cmd, *a, **k):
            if cmd[:2] == ["dpkg-query", "-W"]:
                return subprocess.CompletedProcess(cmd, 0, "2.5.1", "")
            return orig(cmd, *a, **k)

        ct_doctor.subprocess.run = fake
        self.addCleanup(setattr, ct_doctor.subprocess, "run", orig)

        r = ct_doctor.check_version_compat(str(self.mock_path), tool_count=0)
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("below-tier (0 tools)", r.detail)
        # None still means "nothing observed" and must not warn.
        r_none = ct_doctor.check_version_compat(str(self.mock_path), tool_count=None)
        self.assertEqual(r_none.status, ct_doctor.PASS)

    # --- plugin enablement, which may only ever warn -----------------------

    def test_enablement_key_is_matched_by_marketplace_prefix(self):
        """enabledPlugins is keyed `<plugin>@<marketplace>`.

        The marketplace half is not knowable from here, so the key is matched
        by prefix — but the '@' must be part of that prefix, or a differently
        named plugin sharing the stem would read as this one being enabled.
        """
        cases = {
            '{"enabledPlugins": {"curated-thoughts@ct-marketplace": true}}': True,
            '{"enabledPlugins": {"curated-thoughts@local": true}}': True,
            '{"enabledPlugins": {"curated-thoughts-extra@local": true}}': False,
            '{"enabledPlugins": {"curated-thoughts@local": false}}': False,
            '{"enabledPlugins": {"other@local": true}}': False,
            '{"enabledPlugins": []}': False,
            '{"theme": "dark"}': False,
        }
        for body, confirmed in cases.items():
            path = self.write_settings(body)
            note = ct_doctor._plugin_enablement_note(path)
            self.assertEqual(note is None, confirmed, body)

    def test_unconfirmed_enablement_cannot_turn_a_registration_into_a_fail(self):
        """A --plugin-dir install leaves no trace, so absence proves nothing.

        The Hermes check could afford to reason about plugins.enabled because
        Hermes writes it. Claude Code does not, so this direction is pinned:
        every settings.json shape must leave a good registration at WARN or
        better, never FAIL.
        """
        self.write_config()
        for body in ('{"theme": "dark"}', "{not json", '{"enabledPlugins": {}}'):
            self.write_settings(body)
            r = ct_doctor.check_claude_code_registration(cwd=self.fake_home)
            self.assertEqual(r.status, ct_doctor.WARN, body)


class TestCompatConstantsAreGenerated(unittest.TestCase):
    """The tier matrix must come from shared/compat.yaml, not from literals.

    shared/compat.yaml is the single source of truth (spec §5.3). If these
    values are ever retyped into the doctor, the compatibility matrix and the
    doctor can disagree, which is precisely the drift the generated module
    exists to prevent.
    """

    def test_doctor_tiers_come_from_the_generated_module(self):
        import _compat_generated

        self.assertIs(ct_doctor.COMPAT_TIERS, _compat_generated.TIERS)
        self.assertIs(ct_doctor.FULL_TIER_TOOLS, _compat_generated.FULL_TIER_TOOLS)
        self.assertIs(ct_doctor.READ_TIER_TOOLS, _compat_generated.READ_TIER_TOOLS)

    def test_generated_tiers_match_the_shipped_expectations(self):
        import _compat_generated

        by_name = {tier[0]: tier for tier in _compat_generated.TIERS}
        self.assertEqual(by_name["v2.4-read"][3], 8)
        self.assertEqual(by_name["v2.5-full"][3], 14)


class SidecarEnvTests(DoctorTestCase):
    """(6b) sidecar-env on Claude Code. By default Claude Code hands a stdio
    MCP server its whole process environment (verified in the 2.1.301
    build), so only a key missing from that environment warns. With
    CLAUDE_CODE_MCP_ALLOWLIST_ENV on it filters like Hermes and the entry's
    own `env` must forward the key. Never prints a value."""

    SECRET = "sk-or-v1-FAKE-DO-NOT-PRINT-0123456789"

    def setUp(self):
        super().setUp()
        for key in ("EMBED_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY",
                    "OLLAMA_HOST", "CLAUDE_CODE_MCP_ALLOWLIST_ENV"):
            self.patch_env(key, None)

    def brain(self, profile):
        brain = self.make_brain()
        cfg = json.loads((brain / "config.json").read_text())
        if profile is not None:
            cfg["embed_profile"] = profile
        (brain / "config.json").write_text(json.dumps(cfg))

    def check(self, env=None):
        r = ct_doctor.check_sidecar_env(env=env or {})
        self.assertNotIn(self.SECRET, r.detail + r.hint)
        return r

    def entry(self, env=None):
        server = {"command": str(self.mock_path), "args": ["--mcp"]}
        if env is not None:
            server["env"] = env
        self.write_config({"mcpServers": {"curated-thoughts": server}})

    def test_local_brain_passes(self):
        self.brain(None)
        self.entry()
        self.assertEqual(self.check().status, ct_doctor.PASS)

    def test_inherited_key_set_passes(self):
        self.brain({"type": "external", "model": "m"})
        self.entry()
        r = self.check({"OPENROUTER_API_KEY": self.SECRET})
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)
        self.assertIn("passes its environment", r.detail)

    def test_inherited_key_missing_warns(self):
        self.brain({"type": "external", "model": "m"})
        self.entry()
        r = self.check()
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("OPENROUTER_API_KEY not set", r.detail)

    def test_allowlist_mode_needs_the_entry_to_forward_the_key(self):
        self.patch_env("CLAUDE_CODE_MCP_ALLOWLIST_ENV", "1")
        self.brain({"type": "external", "model": "m"})
        self.entry()
        r = self.check({"OPENROUTER_API_KEY": self.SECRET})
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn('"OPENROUTER_API_KEY": "${OPENROUTER_API_KEY:-}"', r.hint)

    def test_allowlist_mode_finds_a_project_scope_entry(self):
        self.patch_env("CLAUDE_CODE_MCP_ALLOWLIST_ENV", "1")
        self.brain({"type": "external", "model": "m"})
        self.write_config({})
        project = self.fake_home / "proj"
        project.mkdir()
        (project / ".mcp.json").write_text(json.dumps({"mcpServers": {"curated-thoughts": {
            "command": "x", "args": ["--mcp"],
            "env": {"OPENROUTER_API_KEY": "${OPENROUTER_API_KEY:-}"}}}}))
        r = ct_doctor.check_sidecar_env(env={"OPENROUTER_API_KEY": self.SECRET}, cwd=str(project))
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)
        self.assertIn(".mcp.json", r.detail)

    def test_allowlist_mode_flags_a_different_brain_path(self):
        self.patch_env("CLAUDE_CODE_MCP_ALLOWLIST_ENV", "1")
        self.brain({"type": "local", "model": "m"})
        custom = self.fake_home / "brains" / "work"
        custom.mkdir(parents=True)
        self.entry({"CURATED_BRAIN_DIR": str(self.fake_home / "brains" / "other")})
        r = self.check({"CURATED_BRAIN_DIR": str(custom)})
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("different brain location", r.detail)
        self.entry({"CURATED_BRAIN_DIR": str(custom)})
        self.assertEqual(self.check({"CURATED_BRAIN_DIR": str(custom)}).status, ct_doctor.PASS)

    def test_allowlist_mode_with_forwarded_key_passes(self):
        self.patch_env("CLAUDE_CODE_MCP_ALLOWLIST_ENV", "true")
        self.brain({"type": "external", "model": "m"})
        self.entry({"OPENROUTER_API_KEY": "${OPENROUTER_API_KEY:-}"})
        r = self.check({"OPENROUTER_API_KEY": self.SECRET})
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)


def load_suite():
    return unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])


if __name__ == "__main__":
    unittest.main(verbosity=2)
