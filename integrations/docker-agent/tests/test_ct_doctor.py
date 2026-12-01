"""Doctor tests: check 7 (the drop-in, spec D12), the env route, and the
embedded self-test suite of the shared doctor."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from _support import INTEGRATION, SCRIPTS

import ct_doctor

INSTALL = INTEGRATION / "scripts" / "install.sh"
BASH = shutil.which("bash")


class RegistrationCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ct-da-doc-"))
        self.saved = ct_doctor.DROPIN_PATH
        ct_doctor.DROPIN_PATH = self.tmp / "hooks.d" / ct_doctor.DROPIN_NAME

    def tearDown(self):
        ct_doctor.DROPIN_PATH = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def install(self):
        env = {"HOME": str(self.tmp), "PATH": os.environ.get("PATH", ""), "CT_SKIP_DOCTOR": "1",
               "CT_PYTHON": sys.executable, "DOCKER_AGENT_CONFIG_DIR": str(self.tmp)}
        subprocess.run([BASH, str(INSTALL)], env=env, capture_output=True, check=True, timeout=120)

    def test_missing_drop_in_fails(self):
        r = ct_doctor.check_docker_agent_registration()
        self.assertEqual((r.name, r.status), ("docker-agent-registration", ct_doctor.FAIL))
        self.assertIn("install.sh", r.hint)

    @unittest.skipIf(BASH is None or sys.platform.startswith("win"), "bash installer")
    def test_installed_drop_in_passes(self):
        self.install()
        r = ct_doctor.check_docker_agent_registration()
        self.assertEqual(r.status, ct_doctor.PASS, r.detail)
        self.assertIn("4 hooks", r.detail)
        self.assertIn("per agent file", r.detail)

    @unittest.skipIf(BASH is None or sys.platform.startswith("win"), "bash installer")
    def test_damaged_drop_ins_warn(self):
        self.install()
        good = ct_doctor.DROPIN_PATH.read_text(encoding="utf-8")
        for bad, why in (
            (good.replace(" || exit 0", "", 1), "exit 0"),
            (good.replace("    on_error: ignore\n", "", 1), "on_error"),
            (good.replace(ct_doctor.DROPIN_MARKER, "# hand written"), "marker"),
            (good.replace("user_followup_submit:", "x_followup:"), "user_followup_submit"),
            (good.replace(str(INTEGRATION / "hooks" / "ct_wisdom_da.py"), "/gone/hook.py"),
             "/gone/hook.py"),
        ):
            with self.subTest(why=why):
                ct_doctor.DROPIN_PATH.write_text(bad, encoding="utf-8")
                r = ct_doctor.check_docker_agent_registration()
                self.assertEqual(r.status, ct_doctor.WARN)
                self.assertIn(why, r.detail)

    def test_adapter_and_env_route(self):
        self.assertEqual(ct_doctor._check_registration(cwd="/x").name, "docker-agent-registration")
        self.assertIsNone(ct_doctor._sidecar_env_route())
        self.assertEqual(ct_doctor.HARNESS_LABEL, "Docker Agent")

    def test_env_fix_quotes_paths_like_install_sh(self):
        need = ct_doctor.ct_env.EnvNeed("CURATED_BRAIN_DIR", ct_doctor.ct_env.NEED_PATH, "r",
                                        '/x/a: b #c/&anchor "q"\\z')
        ref = ct_doctor.ct_env.EnvNeed("OPENROUTER_API_KEY", ct_doctor.ct_env.NEED_REF, "r")
        text = ct_doctor._sidecar_env_fix([need, ref])
        self.assertIn('CURATED_BRAIN_DIR: "/x/a: b #c/&anchor \\"q\\"\\\\z"', text)
        self.assertIn("OPENROUTER_API_KEY: ${env.OPENROUTER_API_KEY}", text)
        self.assertEqual(ct_doctor._yaml_quote("&lead"), '"&lead"')
        if BASH and not sys.platform.startswith("win"):
            # Same bytes as install.sh's yaml_quote.
            script = 'source /dev/stdin <<<"$(sed -n "/^yaml_quote()/,/^}/p" "$1")"; yaml_quote "$2"'
            out = subprocess.run([BASH, "-c", script, "x", str(INSTALL), need.value],
                                 capture_output=True, text=True, timeout=30).stdout
            self.assertEqual(out, ct_doctor._yaml_quote(need.value))

    def test_embedding_check_accepts_the_embedder_contract_keys(self):
        # Check 6 and check 6b must agree on key names (CodeRabbit, PR #59).
        # CURATED_BRAIN_CONFIG points at a nonexistent file so the real
        # ~/.brain/config.json cannot preempt the env-key PASS here.
        for key in ("OPENROUTER_API_KEY", "EMBED_API_KEY"):
            env = {k: "" for k in ct_doctor.EMBED_ENV_KEYS}
            env.update({key: "set", "OLLAMA_HOST": "http://127.0.0.1:1",
                        "CURATED_BRAIN_CONFIG": str(self.tmp / "none.json")})
            r = ct_doctor.check_embedding(env=env)
            self.assertEqual(r.status, ct_doctor.PASS, (key, r.detail))
            self.assertIn(key, r.detail)

    def test_plugin_version_comes_from_plugin_json(self):
        # The manifest is the source of truth; a bump must never desync this.
        with open(INTEGRATION / "plugin.json", encoding="utf-8") as f:
            manifest_version = json.load(f)["version"]
        self.assertEqual(ct_doctor._plugin_version(), manifest_version)

    def test_config_dir_resolution(self):
        saved = {k: os.environ.get(k) for k in ("DOCKER_AGENT_CONFIG_DIR", "CAGENT_CONFIG_DIR")}
        try:
            os.environ["CAGENT_CONFIG_DIR"] = "/legacy"
            os.environ.pop("DOCKER_AGENT_CONFIG_DIR", None)
            self.assertEqual(ct_doctor._docker_agent_config_dir(), Path("/legacy"))
            os.environ["DOCKER_AGENT_CONFIG_DIR"] = "/new"
            self.assertEqual(ct_doctor._docker_agent_config_dir(), Path("/new"))
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


class EmbeddingTests(unittest.TestCase):
    SECRET = "test-only-not-a-secret"
    EXTERNAL_PROFILE = {
        "type": "external",
        "model": "z-ai/glm-4.5-air",
        "base_url": "https://api.example.com/v1",
        "api_key": SECRET,
    }

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ct-da-embed-"))
        # The reference fixture scrubs the embedding env and pins a dead
        # Ollama host so only the config branch decides the verdict.
        self._saved_env = {}
        for key in ct_doctor.EMBED_ENV_KEYS:
            self._saved_env[key] = os.environ.pop(key, None)
        self._saved_env["OLLAMA_HOST"] = os.environ.get("OLLAMA_HOST")
        os.environ["OLLAMA_HOST"] = "http://127.0.0.1:1"  # nothing listens

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        for key, value in self._saved_env.items():
            if value is not None:
                os.environ[key] = value
            else:
                os.environ.pop(key, None)

    def env(self):
        return {"CURATED_BRAIN_CONFIG": str(self.tmp / "config.json")}

    def brain(self, profile):
        """Write a brain config.json (with vault_path, like the real layout)
        carrying `profile` as embed_profile; return its path."""
        cfg = self.tmp / "config.json"
        data = {"vault_path": str(self.tmp / "documents")}
        (self.tmp / "documents").mkdir(exist_ok=True)
        data["embed_profile"] = profile
        cfg.write_text(json.dumps(data))
        return cfg

    def test_external_profile_passes_from_config(self):
        self.brain(self.EXTERNAL_PROFILE)
        r = ct_doctor.check_embedding(env={"CURATED_BRAIN_CONFIG": str(self.tmp / "config.json")})
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("z-ai/glm-4.5-air", r.detail)
        self.assertIn("api.example.com", r.detail)
        self.assertNotIn(self.SECRET, r.detail + (r.hint or ""))

    def test_credential_bearing_base_url_leaks_nothing(self):
        # review fix: credentials in userinfo must never reach the PASS
        # detail; a valid URL shows the bare host only.
        env = {"CURATED_BRAIN_CONFIG": str(self.tmp / "config.json")}
        self.brain(dict(self.EXTERNAL_PROFILE, base_url="https://user:host-cred@api.example.com/v1"))
        r = ct_doctor.check_embedding(env=env)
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
                r = ct_doctor.check_embedding(env=self.env())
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
                r = ct_doctor.check_embedding(env=self.env())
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
                r = ct_doctor.check_embedding(env=self.env())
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
                r = ct_doctor.check_embedding(env=self.env())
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
                r = ct_doctor.check_embedding(env=dict(self.env(), EMBED_API_KEY="env-key"))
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
        r = ct_doctor.check_embedding(env=self.env())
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
                self.assertEqual(ct_doctor.check_embedding(env=self.env()).status, ct_doctor.WARN)


    def test_whitespace_api_key_falls_through(self):
        self.brain(dict(self.EXTERNAL_PROFILE, api_key="   "))
        r = ct_doctor.check_embedding(env={"CURATED_BRAIN_CONFIG": str(self.tmp / "config.json")})
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("embed_profile", r.hint)
        self.assertIn("config.json", r.hint)

    def test_config_profile_beats_env_key(self):
        self.brain(self.EXTERNAL_PROFILE)
        r = ct_doctor.check_embedding(
            env={"CURATED_BRAIN_CONFIG": str(self.tmp / "config.json"), "EMBED_API_KEY": "env-key"}
        )
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("external embedder configured", r.detail)
        self.assertNotIn("present via", r.detail)

    def test_non_string_api_key_falls_through(self):
        self.brain(dict(self.EXTERNAL_PROFILE, api_key=12345))
        r = ct_doctor.check_embedding(env={"CURATED_BRAIN_CONFIG": str(self.tmp / "config.json")})
        self.assertEqual(r.status, ct_doctor.WARN)

    def test_curated_brain_config_override(self):
        cfg = self.brain(self.EXTERNAL_PROFILE)
        elsewhere = self.tmp / "elsewhere.json"
        elsewhere.write_text(cfg.read_text())
        r = ct_doctor.check_embedding(env={"CURATED_BRAIN_CONFIG": str(elsewhere)})
        self.assertEqual(r.status, ct_doctor.PASS)
        self.assertIn("api.example.com", r.detail)

    def test_local_profile_warns(self):
        self.brain({"type": "local"})
        r = ct_doctor.check_embedding(env={"CURATED_BRAIN_CONFIG": str(self.tmp / "config.json")})
        self.assertEqual(r.status, ct_doctor.WARN)
        self.assertIn("embed_profile", r.hint)

    def test_cloud_profile_warns(self):
        self.brain({"type": "cloud", "model": "m", "api_key": self.SECRET})
        r = ct_doctor.check_embedding(env={"CURATED_BRAIN_CONFIG": str(self.tmp / "config.json")})
        self.assertEqual(r.status, ct_doctor.WARN)

    def test_run_checks_threads_brain_paths(self):
        self.brain(self.EXTERNAL_PROFILE)
        # Every brain location points into the tmp dir: run_checks runs the
        # other checks too (brain-dir, import census, registration), which
        # must never resolve the developer's real ~/.brain.
        env = {
            "HOME": str(self.tmp),
            "USERPROFILE": str(self.tmp),
            "CURATED_BRAIN_DIR": str(self.tmp),
            "CURATED_BRAIN_CONFIG": str(self.tmp / "config.json"),
            "CURATED_BRAIN_DB": str(self.tmp / "brain.db"),
            "PATH": str(self.tmp / "bin"),
        }
        # The PASS alone cannot prove threading (check_embedding would
        # resolve the same paths from the same env), so pin the argument.
        from unittest import mock
        with mock.patch.object(ct_doctor, "check_embedding",
                               wraps=ct_doctor.check_embedding) as spy:
            by_name = {r.name: r for r in ct_doctor.run_checks(timeout=3.0, env=env)}
        self.assertEqual(by_name["embedding-backend"].status, ct_doctor.PASS)
        spy.assert_called_once()
        passed = spy.call_args.args[0] if spy.call_args.args else spy.call_args.kwargs.get("brain_paths")
        self.assertIsNotNone(passed, "run_checks must hand check_embedding its brain_paths")


class SelfTestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # --self-test runs THIS module; the guard stops the child recursing.
        if os.environ.get("CT_DOCTOR_IN_SELF_TEST") == "1":
            raise unittest.SkipTest("recursion guard: already inside --self-test child")

    def test_embedded_self_test_passes(self):
        proc = subprocess.run([sys.executable, str(SCRIPTS / "ct_doctor.py"), "--self-test"],
                              capture_output=True, text=True, timeout=300,
                              env={**os.environ, "CT_DOCTOR_IN_SELF_TEST": "1"})
        self.assertEqual(proc.returncode, 0, proc.stdout[-2000:] + proc.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
