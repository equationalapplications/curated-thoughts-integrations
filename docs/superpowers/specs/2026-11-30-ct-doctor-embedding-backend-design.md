# ct_doctor: the embedding-backend check must honor the brain's external embed profile — design

**Date:** 2026-11-30 · **Status:** Approved; implemented in PR #109 (code-review follow-ups folded in) · **Branch:**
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
  `ExternalEmbedProfile { base_url: String (serde-defaulted to OpenRouter
  only when absent), model: String (no default — required), api_key:
  Option<String> }`. A profile without `model`, or with a non-string
  `base_url`, fails to deserialize; `embed()` posts to
  `{base_url}/v1/embeddings` through reqwest, which needs an absolute URL.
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
     not the string `"external"`.
   - **External but unusable → WARN** (no fall-through), when CT could not
     load or call the profile as written:
     - `model` is not a non-empty string, or contains control characters
       (CT has no default for it);
     - `api_key` is present but not a string (CT's `Option<String>` fails
       to deserialize), or is a `${NAME}` / `$NAME` placeholder (CT sends it
       verbatim — the repo's host configs use that syntax, so the mix-up is
       plausible);
     - `base_url` is present but not a string, or is not an absolute
       `http`/`https` URL with a valid host and port, or has trailing
       whitespace (CT formats `{base_url}/v1/embeddings` before parsing, so
       it lands inside the URL), or contains `?` or `#` (the appended
       `/v1/embeddings` path would land inside the query or fragment, so
       CT would call the wrong endpoint). An absent `base_url` means the
       OpenRouter default.
     - `base_url` has an `@` outside the parsed authority
       (`https://user:12345/rest@host` parses as host `user`, port `12345`):
       the userinfo boundary is ambiguous and the prefix may be a
       credential.

     Detail: `the external embed_profile in {config_path} is not usable as
     written`; the hint lists the rules above in fixed text and suggests
     leaving `api_key` out in favour of `EMBED_API_KEY`. No profile value is
     echoed. Falling through instead would report on some other backend
     (an env key or Ollama) while the backend the user chose is broken.
   - A usable external profile whose `api_key` is absent or blank after
     `.strip()` falls through (CT then resolves the key from the env,
     `mod.rs:56-59`), so the env branch decides.
   - Otherwise **PASS** with:
     `external embedder configured: <model> @ <host>` where:
     - `<model>` is the profile's `model`, trimmed;
     - `<host>` is the host[:port] of the profile's `base_url`, or of the
       external default (`https://openrouter.ai/api/v1`) when it is absent
       — userinfo credentials, if any, are dropped. A schemeless value is as
       likely a key pasted into the wrong field as a host, which is why the
       rule requires an absolute http(s) URL instead of guessing a scheme;
     - **the key's value must never appear anywhere in the result** — the
       message names the model and host only.
   - **Parser parity.** The TS ports parse with WHATWG `URL`, the same
     standard as CT's `url` crate, so their host verdicts match CT's. The
     Python ports use `urllib.parse` plus explicit checks (WHATWG forbidden
     host code points, `ipaddress` for IPv6 literals) and are deliberately
     stricter where the two parsers differ: a backslash (WHATWG reads it as
     `/`) or `https:host` without `//` gets no PASS in Python although CT
     accepts it. That costs a false WARN on an odd but working value, never
     a false PASS. Host display is not normalised in Python (case, default
     port, IDN), so the two languages may render the same host differently.
   - `type == "cloud"` falls through: CT rejects it ("cloud embed not
     implemented"), so the config branch must not bless it. (The env branch
     below is unchanged and does not look at the profile type; see
     Follow-ups.)
3. **Env-keys branch, Ollama probe: unchanged in shape.** A profile without
   an inline key plus an env key stays covered by the existing branch — CT's
   `resolved_api_key` steps 2–3 (`EMBED_API_KEY`, then `OPENROUTER_API_KEY`
   / `OPENAI_API_KEY`) are env keys the branch scans. The Python list
   already held all three; the TypeScript `EMBED_ENV_KEYS` lacked
   `EMBED_API_KEY` and `OPENROUTER_API_KEY` and gain them here (the WARN
   hint names `EMBED_API_KEY`, so following it must clear the WARN). Config
   beats env: this branch runs first, so when both are present the PASS
   names the external embedder, not `key present via …`.
4. **WARN hint rewritten.** The old hint promised a fallback to the
   sidecar's local fastembed; CT has none — `embed_batch` sends a local
   profile to Ollama (`embedder/mod.rs:237-241`) and
   `semantic_search_chunks` returns the embed error. CT's own `doctor`
   also flags an inline `embed_profile.api_key` and says to migrate it to
   `EMBED_API_KEY`, so the hint leads with that:

   > Semantic search needs an embedding backend, and CT has no built-in
   > fallback: the default local embed_profile embeds through Ollama.
   > Configure an external embedder (embed_profile.type "external" with
   > model and base_url in {config_path}) with its key in EMBED_API_KEY, or
   > start Ollama (systemctl --user start ollama, or set OLLAMA_HOST).

   `{config_path}` is the resolved path (`paths.config_path`), printed
   because it already is in sibling checks (paths are not secrets). The
   detail line stays `no embedding API key in env and Ollama not reachable
   at {host}`. The check stays WARN-only and fail-open: a missing embedder
   degrades semantic search but breaks nothing in the install.
5. **Where the type check comes from:** Python uses
   `ct_env.embed_profile_kind(config) == "external"`; openclaw reuses its
   `embedProfileKind`; deepseek and opencode read `config["embed_profile"]`
   directly with the same guards. The model/base_url validity rules live in
   one small helper per port (`_external_target` / `externalTarget`) next
   to the host helper (`_host_of` / `hostOfBase`).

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
5. **No config / local / cloud profile → WARN** with the rewritten hint,
   which names `EMBED_API_KEY` and no longer mentions `fastembed`.
6. **`brain_paths` threading.** Python: `run_checks` on a fixture brain
   with an external profile PASSes check 6, and a spy on `check_embedding`
   asserts it received `run_checks`' resolved `brain_paths` (the PASS alone
   cannot prove it: re-resolving from the same env gives the same paths).
   TS: `runChecks` exports no seam for a spy, so the TS test only pins that
   `runChecks` reports the external embedder from the brain config.
7. **No credentials in the host display.** Profile with
   `base_url: "https://user:host-cred@api.example.com/v1"` → PASS shows
   `api.example.com` only (userinfo dropped; `host-cred` appears nowhere).
8. **Unusable `base_url` → WARN "not usable as written", unechoed.** A
   bare token (`sk-or-v1-…`), schemeless `host:secret`, a non-numeric
   port, scheme-relative `//…`, unclosed or malformed IPv6, `https://` with
   no host, a host with forbidden characters (space, `%`, `<`, `|`),
   trailing whitespace, blank, `null`, a number, or an `@` outside the
   parsed authority (`https://user:4242/rest@host`, `…?k=x@y`). The value
   appears nowhere in the result. Absent `base_url` → PASS naming
   `openrouter.ai`.
9. **Unusable `model` / `api_key` → WARN, even with an env key.** Missing,
   empty, whitespace-only, non-string or control-character `model`; a
   non-string `api_key`; a `${NAME}` / `$NAME` `api_key`. The WARN names
   the profile, not "key present via", and echoes no value.
10. **PASS display.** `localhost:8080`, `[::1]:8080`, leading whitespace,
    a password containing `@`, and a username-only credential: PASS shows
    host[:port] and no credential text.
11. **TS env keys.** `EMBED_API_KEY` or `OPENROUTER_API_KEY` alone in env →
    PASS `present via <name>` (TS suites; the Python list already had them).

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
  the embedder; steps 2–3 are env keys the env branch scans (once the TS
  list carries `EMBED_API_KEY` and `OPENROUTER_API_KEY`). Only the missing
  config-first step is added.
- **FAIL on unreadable/malformed config from this check.** `check_brain_dir`
  and `check_vault` already fail loudly on config problems; duplicating them
  here breaks the check's WARN-only contract for no new information.
- **Probe the external endpoint's reachability.** Network cost in a
  sync doctor, and the embedder itself surfaces failures at recall time; the
  doctor verifies configuration, not connectivity.

## Follow-ups (out of scope for #94)

- **The env branch ignores the profile type.** It PASSes on env names CT
  never reads for embedding (`CT_EMBED_API_KEY`, `ANTHROPIC_API_KEY`,
  `VOYAGE_API_KEY`, `GEMINI_API_KEY`), and on `OPENAI_API_KEY` with a local
  or cloud profile, where CT uses Ollama or errors. Pre-existing; gating
  that branch on `embed_profile_kind` and on the three names
  `resolved_api_key` reads is a separate change.

## Alignment with INTENT.md

INTENT.md's rules govern delivery — how wisdom and activity reach the
host's session — and do not mention the doctor, which is install
verification tooling. This change moves no delivery rule. Two rules apply
in spirit only:

- **Failing quietly beats failing the session (rule 4):** the check stays
  WARN-only and fail-open; unreadable config falls through because other
  checks own that report.
- **Keep it small (rule 6):** no new dependency (stdlib `urllib.parse` /
  `ipaddress`, WHATWG `URL`), no new check id; each doctor changes one
  check and its two helpers.

Secret hygiene is a doctor rule of its own here, not an INTENT rule: the
PASS and WARN messages name model, host and config path only — never the
key, a `base_url` credential, or any other profile value — and tests pin
that. **No departure from INTENT.md.**
