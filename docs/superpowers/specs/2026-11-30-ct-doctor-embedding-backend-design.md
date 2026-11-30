# ct_doctor: the embedding-backend check must honor the brain's external embed profile — design

**Date:** 2026-11-30 · **Status:** Draft (review gate pending) · **Branch:**
`fix/ct-doctor-embedding-backend` · **Issue:** #94

## Problem

Every integration's `ct_doctor check` reports a false `[WARN]
embedding-backend` on a healthy install whose brain config carries a working
external embedder. The doctor looks only at process env keys and then probes
Ollama; if neither is present it warns with remediation that points backwards
— "set an embedding API key in the environment or start Ollama" — to a user
who has already configured `embed_profile` in the brain's `config.json`.
CT itself reads that profile first and works; only the doctor disagrees with
the brain it is verifying.

## Root cause

`check_embedding` / `checkEmbedding` inspects only `EMBED_ENV_KEYS` in the
process env, then probes `OLLAMA_HOST`, then warns. It never reads the brain
config. CT's embedder reads the brain config first:

- **[V]** `curated-thoughts/src-tauri/src/embedder/mod.rs:44-49` —
  `ExternalEmbedProfile { base_url (serde-defaulted to OpenRouter), model,
  api_key: Option<String> }`.
- **[V]** `mod.rs:53-72` — `resolved_api_key()`: the profile's own `api_key`
  (trimmed, must be non-empty) → `EMBED_API_KEY` → `OPENROUTER_API_KEY` when
  `base_url` contains "openrouter", else `OPENAI_API_KEY`; blank is unset at
  every step.
- **[V]** `mod.rs:242` — `EmbedProfile::Cloud { .. } => Err("cloud embed not
  implemented")`: only `type == "external"` can actually serve embeddings
  today.

Check sites (all six identical in shape, verified 2026-11-30 at main
`1021e33`):

- Python — `integrations/claude-code/scripts/ct_doctor.py:625`,
  `integrations/hermes/scripts/ct_doctor.py:570`,
  `integrations/docker-agent/scripts/ct_doctor.py:600` (byte-identical
  bodies; `env` merged over `os.environ` per issue #29).
- TypeScript — `integrations/deepseek/scripts/ct_doctor.ts:600`,
  `integrations/opencode/scripts/ct_doctor.ts:616`,
  `integrations/openclaw/scripts/ct_doctor.ts:596`.

Everything needed to fix it already exists:

- **[V]** `ct_env.read_brain_config` / `ctEnvReadBrainConfig` (never raises;
  returns `(config, error)` / `{ config, error }`) and
  `resolve_brain_paths` / `ctEnvResolveBrainPaths` live in every
  integration's `ct_env` module (e.g. `docker-agent/scripts/ct_env.py:111`,
  `138`; `deepseek/scripts/ct_env.ts:70`, `106`).
- **[V]** `ct_env.embed_profile_kind` exists in all three Python `ct_env`
  modules (`ct_env.py:225`); `embedProfileKind` and `externalEmbedKeyVar`
  exist only in openclaw (`openclaw/scripts/ct_doctor.ts:836`, `:847`).
  deepseek and opencode have **no** embed-profile helper — their check reads
  the profile fields directly.
- **[V]** `run_checks` / `runChecks` already resolve the brain paths and
  thread them into the sibling checks: `docker-agent/ct_doctor.py:1182`
  (`brain_paths = ct_env.resolve_brain_paths(env=merged)`) passes them to
  `check_brain_dir` / `check_vault` / `check_sidecar_env` (`:1231-1234`) but
  calls `check_embedding(env=merged)` bare (`:1233`); deepseek
  `ct_doctor.ts:990-1002` does the same for the TS side. `check_embedding`
  is the one config-blind check.
- **[V]** `ct_env.py:252` / `openclaw ct_doctor.ts:855` already implement the
  base-URL defaulting this spec needs (`base or DEFAULT_EXTERNAL_BASE_URL`);
  the constant is `https://openrouter.ai/api/v1` in every `ct_env.py:185`
  and `openclaw/ct_doctor.ts:828`. deepseek/opencode have no such constant —
  they inline the literal.

## Rule (proposed change)

Prepend one **brain-config branch** to the check in all six doctors;
everything after it stays exactly as it is.

1. **Signatures gain the brain paths**, matching the sibling checks'
   existing style:
   - Python: `check_embedding(brain_paths=None, env=None)` (the
     `check_brain_dir(brain_paths=None, env=None)` /
     `check_vault(brain_paths=None, env=None)` order).
     `run_checks` passes the shared `brain_paths` it already resolved.
   - TypeScript: `checkEmbedding(brainPaths?: BrainPaths, env:
     NodeJS.ProcessEnv = process.env)` (the `checkBrainDir` / `checkVault`
     shape). `runChecks` passes its shared `brainPaths`.
2. **Config branch** (before the env-keys branch):
   - Resolve `paths = brain_paths or ct_env.resolve_brain_paths(env=merged)`
     / `const paths = brainPaths ?? ctEnvResolveBrainPaths(env)`, then
     `config, _err = ct_env.read_brain_config(paths.config_path)`.
   - Fall through silently (fail-open) when: config unreadable or malformed
     (`_err` set) — `check_brain_dir` / `check_vault` already report config
     errors loudly; `embed_profile` missing or not a JSON object; `type` is
     not the string `"external"`; `api_key` is not a non-empty string after
     `.strip()` (whitespace-only counts as unset, matching `resolved_api_key`'s
     trim at `mod.rs:56-59`).
   - Otherwise **PASS** with:
     `external embedder configured: <model> @ <host>` where:
     - `<model>` is the profile's `model` when it is a non-empty string, else
       the literal `(model unset)`;
     - `<host>` is the host of the profile's `base_url` when it is a
       non-empty string, else the integration's external default
       (`https://openrouter.ai/api/v1`), parsed the way the Ollama host is
       parsed (prepend `http://` when `//` is absent, take the host:port
       part of the authority — userinfo credentials, if any, are dropped);
       a value that fails to parse prints the fixed label `(invalid host)`.
       The raw URL never reaches the output: the profile gate does not
       validate `base_url`, so it can carry credentials as userinfo
       (`https://user:secret@host/v1`) and this PASS line is doctor output
       the same rule protects as the key value itself;
     - **the key's value must never appear anywhere in the result** — the
       message names the model and host only.
   - `type == "cloud"` falls through: CT rejects it ("cloud embed not
     implemented"), so the doctor must not bless it.
3. **Env-keys branch, Ollama probe: unchanged.** A profile without an inline
   key plus an env key stays covered by the existing branch — CT's
   `resolved_api_key` steps 2–3 are the same env keys the branch already
   scans. Config beats env: this branch runs first, so when both are present
   the PASS names the external embedder, not `key present via …`.
4. **WARN hint rewritten** to offer the config option first and name the
   resolved config path; the `fastembed` wording is kept so the existing
   `test_no_backend_warns_never_fails` assertion survives untouched:

   > Semantic search will fall back to the sidecar's local fastembed
   > (slower, first-run model download). For better retrieval configure an
   > external embedder in the brain config (`embed_profile.type` "external"
   > with `model`, `base_url`, `api_key` in {config_path}), set an embedding
   > API key in the environment (EMBED_API_KEY), or start Ollama
   > (systemctl --user start ollama, or set OLLAMA_HOST).

   `{config_path}` is the resolved path (`paths.config_path`), printed
   because it already is in sibling checks (paths are not secrets). The
   detail line stays `no embedding API key in env and Ollama not reachable
   at {host}`. The check stays WARN-only and fail-open.
5. **Where the type check comes from:** Python uses
   `ct_env.embed_profile_kind(config) == "external"`; openclaw reuses its
   `embedProfileKind`; deepseek and opencode read `config["embed_profile"]`
   directly with the same guards (no new helper — the branch needs exactly
   four fields).

## Scope — files touched

Per integration `I` in {claude-code, hermes, docker-agent, deepseek,
opencode, openclaw}:

- `integrations/I/scripts/ct_doctor.{py,ts}` — the branch, signature, and
  WARN hint.
- `integrations/I/tests/test_ct_doctor.{py,ts}` — the matrix below.
- `integrations/I/integration.yaml` — PATCH bump at merge time, plus the
  `version_mirror` target:
  claude-code 0.5.0→0.5.1 (`.claude-plugin/plugin.json#version`), hermes
  0.8.0→0.8.1 (`plugin.yaml#version`), docker-agent 0.2.0→0.2.1
  (`plugin.json#version`), deepseek 0.7.0→0.7.1 (`package.json#version`),
  opencode 0.5.0→0.5.1 (`package.json#version`), openclaw 0.4.0→0.4.1
  (`package.json#version`) — all six verified against the working tree at
  `1021e33`.
- `integrations/I/CHANGELOG.md` — `## 0.x.1 — 2026-11-30` section.

## Test plan

Same matrix in all six suites, following each suite's existing fixtures
(config-writing helpers already exist at
`claude-code/tests/test_ct_doctor.py:2380`, `hermes:2547`,
`openclaw/tests/test_ct_doctor.ts:320`):

1. **Config PASS.** Brain config with `embed_profile: {type: "external",
   model: "z-ai/glm-4.5-air", base_url: "https://api.example.com/v1",
   api_key: "test-only-not-a-secret"}` → PASS; detail contains the model and
   the host; **the key substring appears nowhere** in detail or hint.
2. **Whitespace-only `api_key` falls through.** Same profile with
   `api_key: "   "` and no env key → WARN; hint names `embed_profile` and
   prints the config path.
3. **Config beats env.** Profile with inline key *and* `EMBED_API_KEY` in
   env → PASS names the external embedder (not "key present via").
4. **`CURATED_BRAIN_CONFIG` override respected.** Config written outside the
   default brain dir, path passed via `CURATED_BRAIN_CONFIG` → PASS.
5. **No config / local / cloud profile → WARN** with the rewritten hint
   (case 5 pins the hint; `fastembed` still present).
6. **`brain_paths` threading.** `run_checks` on a fixture brain with an
   external profile PASSes check 6 through the caller-supplied paths (the
   #29 property: the verdict is for the env view the caller passed).
7. **No credentials in the host display.** Profile with
   `base_url: "https://user:host-cred@api.example.com/v1"` → PASS shows
   `api.example.com` only (userinfo dropped; `host-cred` appears nowhere).
   A second profile whose `base_url` cannot parse (`http://[::1?key=…`)
   → PASS shows `(invalid host)`, and the credential appears nowhere. The
   key/secret never reaches detail or hint in either case.

Run: `python3 -m unittest discover -s tests` per Python integration (hermes
is slow — >2 min, real-time probes; run it in the background), `pnpm install
&& pnpm test` per TS integration (the 4 pre-existing host-env isolation
failures in the deepseek/opencode *wisdom* suites are out of scope — this
issue touches `test_ct_doctor` only; CI is the arbiter), then
`python tools/ct_ci.py validate`, `python tools/ct_ci.py generate --check`,
`python tools/ct_ci.py policy --base origin/main`, then CI green on the PR.

## Release hygiene

Six PATCH bumps + CHANGELOG sections land in the PR (before merge); after
merge, tag `<id>-v<version>` for each: `claude-code-v0.5.1`,
`hermes-v0.8.1`, `docker-agent-v0.2.1`, `deepseek-v0.7.1`,
`opencode-v0.5.1`, `openclaw-v0.4.1`; `python tools/ct_ci.py readme` run
before the bumps commit.

## Rejected alternatives

- **Bless any `external` profile without an inline key.** That profile is
  only as working as its env key, which the existing env branch already
  PASSes on with CT's same key order. A config branch without the key would
  double-report the same backend under two messages.
- **Reimplement CT's full `resolved_api_key` order in the doctor** (config
  key → env, with the openrouter/openai switch). The doctor is a hint, not
  the embedder; steps 2–3 are already the env branch. Only the missing
  config-first step is added.
- **FAIL on unreadable/malformed config from this check.** `check_brain_dir`
  and `check_vault` already fail loudly on config problems; duplicating them
  here breaks the check's WARN-only contract for no new information.
- **Probe the external endpoint's reachability.** Network cost in a
  sync doctor, and the embedder itself surfaces failures at recall time; the
  doctor verifies configuration, not connectivity.

## Alignment with INTENT.md

- **Rule 4 (failing quietly beats failing the session):** the check stays
  WARN-only and fail-open; unreadable config falls through silently because
  other checks own that report.
- **Rule 6 (keep it small) in spirit:** one branch, no new dependency
  (stdlib `urlparse` / `URL` only), no new check id — six doctors change one
  function each.
- Secret hygiene (rule 9's spirit — the key never leaves the machine it
  lives on through this repo's output): the PASS message names model and
  host, never the key; a test pins that.
- The doctor is install-verification tooling, not delivery behavior; no
  delivery rule changes. **No departure from INTENT.md.**
