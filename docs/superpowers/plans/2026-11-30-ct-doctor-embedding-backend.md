# ct_doctor embedding-backend honors the brain config — implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use
> superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps use
> checkbox (`- [ ]`) syntax for tracking.

> **Superseded detail (PR #109 code review):** the code snippets below show
> the as-planned branch and are kept as history, not as the contract.
> Review follow-ups changed it: the helpers no longer print `(model unset)`
> or `(invalid host)`; an external profile CT cannot use as written (bad
> `model`, non-string or `${VAR}` `api_key`, a `base_url` that is not an
> absolute http(s) URL with a valid host, has trailing whitespace, or has
> an `@` outside its authority) now WARNs "not usable as written" instead
> of passing or falling through; the no-backend hint drops the fastembed
> claim and leads with `EMBED_API_KEY`; and the TS `EMBED_ENV_KEYS` gained
> `EMBED_API_KEY` and `OPENROUTER_API_KEY`. The spec's design §2–4 and test
> cases 5–11 hold the current contract.

**Goal:** the `embedding-backend` doctor check PASSes on a brain config with
a working external embedder (`embed_profile.type == "external"` with a
non-blank inline `api_key`) in all six integrations, and the WARN hint offers
the config option first.

**Architecture:** one new branch prepended to `check_embedding` /
`checkEmbedding` in all six doctors; the check gains the caller's brain
paths (its siblings already receive them) and reads `config.json` through
the existing `ct_env` helpers. Env-keys branch, Ollama probe, and WARN-only
fail-open behavior unchanged.

**Tech Stack:** Python stdlib (three integrations), TypeScript/node
(deepseek, opencode, openclaw; vitest suites via pnpm).

**Spec:** `docs/superpowers/specs/2026-11-30-ct-doctor-embedding-backend-design.md`

## Global Constraints

- Stdlib-only shipped scripts; fail open; the check stays **WARN-only**.
- The API key's value must never appear in any result message or test
  output; tests assert its absence.
- Merge commits only on the PR (no squash). One issue = one branch =
  one PR (`fix/ct-doctor-embedding-backend`), spec + plan + implementation
  together (PR #103 shape).
- Versions bumped in Task 7, exactly: claude-code 0.5.0→0.5.1, hermes
  0.8.0→0.8.1, docker-agent 0.2.0→0.2.1, deepseek 0.7.0→0.7.1, opencode
  0.5.0→0.5.1, openclaw 0.4.0→0.4.1 (+ `version_mirror` targets,
  CHANGELOG `## <version> — 2026-11-30`).
- hermes suite is slow (>2 min, real-time probes): during Task 2 run only
  the doctor test module; the full `discover` runs once, in the background.
- TS integrations: `pnpm install` before tests (each depends on
  `file:../../packages/ct-wisdom-core`). 4 pre-existing host-env isolation
  failures in deepseek/opencode *wisdom* suites are known and out of scope;
  `test_ct_doctor.ts` must be clean.
- Test secret literal everywhere: `test-only-not-a-secret`.
- The PASS message format is pinned verbatim:
  `external embedder configured: <model> @ <host>`; model fallback literal
  `(model unset)`; external base_url default literal
  `https://openrouter.ai/api/v1`.

## Review Focus

1. **Key leakage** — a person pastes doctor output into a public issue;
   expect no key substring anywhere. Pinned by the assertNotIn in every
   config-PASS test (Task 1 step 1, mirrored in every task).
2. **Hostile config values** — `api_key` a number, `embed_profile` an
   array, `config.json` malformed: expect silent fall-through to env keys /
   Ollama / WARN, never an exception. Pinned by
   `test_non_string_api_key_falls_through` (Task 1) and the TS equivalent
   (Task 4); `read_brain_config` never raising covers the rest.
3. **Whitespace-only key** — `api_key: "   "` must count as unset (CT trims
   before use). Pinned by `test_whitespace_api_key_falls_through` (Task 1)
   and TS equivalent (Task 4).
4. **Custom brain location** — `CURATED_BRAIN_CONFIG` override must change
   the verdict (the #29 property: verdict for the caller's env view).
   Pinned by `test_curated_brain_config_override` (Task 1) and
   `test_run_checks_threads_brain_paths`; TS equivalent in Task 4.
5. **Cloud profile blessed by mistake** — CT rejects
   `EmbedProfile::Cloud`; the doctor must WARN, not PASS. Pinned by
   `test_cloud_profile_warns` (Task 1) and TS equivalent (Task 4).

---

### Task 1: claude-code — reference implementation (Python)

**Files:**
- Modify: `integrations/claude-code/scripts/ct_doctor.py:625` (`check_embedding`) and `:1483` (run_checks call)
- Test: `integrations/claude-code/tests/test_ct_doctor.py` (`EmbeddingTests`, `:941`)

**Interfaces:**
- Consumes: `ct_env.resolve_brain_paths(env=...)`, `ct_env.read_brain_config(path)`
  → `(config|None, error|None)`, `ct_env.embed_profile_kind(config)`,
  `ct_env.DEFAULT_EXTERNAL_BASE_URL` — all already in
  `scripts/ct_env.py`; `CheckResult(name, status, detail, hint=None)`.
- Produces: `check_embedding(brain_paths=None, env=None)` — the canonical
  Python shape Tasks 2 and 3 port verbatim.

- [ ] **Step 1: Write the failing tests** — add to `EmbeddingTests` (fixture
  style: `self.make_brain()` from `DoctorTestCase:306`, `self.patch_env` from
  `:245`; the `brain(profile)` helper at `:2374` in this file is the
  config-editing model):

```python
SECRET = "test-only-not-a-secret"
EXTERNAL_PROFILE = {
    "type": "external",
    "model": "z-ai/glm-4.5-air",
    "base_url": "https://api.example.com/v1",
    "api_key": SECRET,
}

def test_external_profile_passes_from_config(self):
    self.brain(self.EXTERNAL_PROFILE)
    r = ct_doctor.check_embedding(env={})
    self.assertEqual(r.status, ct_doctor.PASS)
    self.assertIn("z-ai/glm-4.5-air", r.detail)
    self.assertIn("api.example.com", r.detail)
    self.assertNotIn(self.SECRET, r.detail + (r.hint or ""))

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
    data = json.loads(cfg.read_text()); data["embed_profile"] = self.EXTERNAL_PROFILE
    elsewhere = self.fake_home / "elsewhere.json"
    elsewhere.write_text(json.dumps(data))
    r = ct_doctor.check_embedding(env={"CURATED_BRAIN_CONFIG": str(elsewhere)})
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
    by_name = {r.name: r for r in ct_doctor.run_checks(timeout=3.0, env=self.with_path())}
    self.assertEqual(by_name["embedding-backend"].status, ct_doctor.PASS)
```

  Adapt names to what this file actually provides (`with_path`,
  `fake_home` — mirror the existing run_checks tests at `:2093`/`:2149`);
  the assertions are the contract. `self.brain(profile)` may need hoisting
  from the sidecar-env test class into `EmbeddingTests` (or a shared mixin).

- [ ] **Step 2: Run to verify they fail**

Run: `python3 -m unittest integrations/claude-code/tests/test_ct_doctor.py -k Embedding -v 2>/dev/null || (cd integrations/claude-code && python3 -m unittest tests.test_ct_doctor.EmbeddingTests -v)`
Expected: the new tests FAIL (no config branch; `check_embedding() takes no brain_paths`).

- [ ] **Step 3: Implement** in `scripts/ct_doctor.py` — signature
  `def check_embedding(brain_paths=None, env=None):`, this branch inserted
  after `merged = _merged_env(env)` and before the env-keys branch (the
  algorithm the tests don't determine; everything below `present = ...`
  unchanged):

```python
    paths = brain_paths or ct_env.resolve_brain_paths(env=merged)
    config, _cfg_err = ct_env.read_brain_config(paths.config_path)
    profile = (config or {}).get("embed_profile")
    if isinstance(profile, dict) and ct_env.embed_profile_kind(config) == "external":
        key = profile.get("api_key")
        if isinstance(key, str) and key.strip():
            model = profile.get("model")
            if not (isinstance(model, str) and model.strip()):
                model = "(model unset)"
            base = profile.get("base_url")
            if not (isinstance(base, str) and base.strip()):
                base = ct_env.DEFAULT_EXTERNAL_BASE_URL
            return CheckResult(
                "embedding-backend",
                PASS,
                f"external embedder configured: {model.strip() if isinstance(model, str) else model} "
                f"@ {_host_of(base)}",
            )
```

  plus the module-level helper (styled after the check's own lazy imports):

```python
def _host_of(base_url):
    """Credential-free host:port of an embedder base_url, parsed like the
    Ollama host; a value that fails to parse prints as "(invalid host)" so
    a raw base_url carrying credentials never reaches doctor output."""
    from urllib.parse import urlparse
    candidate = base_url if "//" in base_url else "http://" + base_url
    try:
        parsed = urlparse(candidate)
        # authority = [userinfo@]host[:port]; drop userinfo (even when the
        # credential itself contains '@') and keep host[:port].
        host = parsed.netloc.rpartition("@")[2]
        if host:
            return host
    except ValueError:
        pass
    return "(invalid host)"
```

  Then the WARN hint becomes (detail line unchanged; `{config_path}` is
  `paths.config_path` — move the `paths` resolution above the env branch as
  shown so both branches can use it):

```python
            "Semantic search will fall back to the sidecar's local fastembed "
            "(slower, first-run model download). For better retrieval "
            "configure an external embedder in the brain config "
            f'(embed_profile.type "external" with model, base_url, api_key '
            f"in {paths.config_path}), set an embedding API key in the "
            "environment (EMBED_API_KEY), or start Ollama (systemctl --user "
            "start ollama, or set OLLAMA_HOST).",
```

  And `run_checks` `:1483`: `results.append(check_embedding(brain_paths, env=merged))`.
  Update the docstring's first line to mention the brain config. The model
  strip in the f-string: compute `model = model.strip()` inside the guard
  instead of re-stripping inline — keep the message format identical.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd integrations/claude-code && python3 -m unittest tests.test_ct_doctor -v`
Expected: PASS, including the untouched `test_no_backend_warns_never_fails`
(`fastembed` still in the hint) and `test_ollama_host_threads_from_env_view`.

- [ ] **Step 5: Commit**

```bash
git add integrations/claude-code/scripts/ct_doctor.py integrations/claude-code/tests/test_ct_doctor.py
git commit -m "fix(claude-code): embedding-backend check honors the brain's external embed profile (#94)"
```

### Task 2: hermes — port Task 1 (Python)

**Files:**
- Modify: `integrations/hermes/scripts/ct_doctor.py:570` (`check_embedding`), `:1329` (run_checks call)
- Test: `integrations/hermes/tests/test_ct_doctor.py` (embedding tests class; `make_brain` at `:229`, `patch_env` at `:200`, config-editing fixture at `:2547`)

**Interfaces:**
- Consumes: Task 1's committed implementation —
  `git show main..HEAD -- integrations/claude-code/scripts/ct_doctor.py` or
  read the sibling file.
- Produces: same `check_embedding(brain_paths=None, env=None)` shape.

- [ ] **Step 1: Port Task 1's eight tests** into this suite's embedding test
  class, adapted to its fixture/helper names (same assertions verbatim).
- [ ] **Step 2: Run them, expect FAIL** (same command shape, `tests.test_ct_doctor`).
- [ ] **Step 3: Port Task 1's implementation byte-for-byte** (docstring line,
  config branch, `_host_of`, WARN hint, `run_checks:1329` threading).
- [ ] **Step 4: Run `cd integrations/hermes && python3 -m unittest tests.test_ct_doctor -v`** — PASS.
  (Full suite later, in background — Global Constraints.)
- [ ] **Step 5: Commit** — `fix(hermes): embedding-backend check honors the brain's external embed profile (#94)`

### Task 3: docker-agent — port Task 1 (Python)

**Files:**
- Modify: `integrations/docker-agent/scripts/ct_doctor.py:600` (`check_embedding`), `:1233` (run_checks call)
- Test: `integrations/docker-agent/tests/test_ct_doctor.py`

**Interfaces:** identical to Task 2 (Task 1 is the reference).

- [ ] **Step 1–5: same as Task 2**, with this file's fixture names, commit
  `fix(docker-agent): embedding-backend check honors the brain's external embed profile (#94)`,
  and run the full docker-agent suite (`python3 -m unittest discover -s tests`).

### Task 4: deepseek — reference implementation (TypeScript)

**Files:**
- Modify: `integrations/deepseek/scripts/ct_doctor.ts:600` (`checkEmbedding`), and the `runChecks` call site in the same file (`checkEmbedding(env)` entry in the checks array near `:998-1002`)
- Test: `integrations/deepseek/tests/test_ct_doctor.ts`

**Interfaces:**
- Consumes: `ctEnvResolveBrainPaths(env)`, `ctEnvReadBrainConfig(configPath)`
  → `{ config: Record<string, unknown> | null; error: string | null }` (both
  already imported at `:51-52`); `BrainPaths`; `_pass`/`_warn`.
- Produces: `checkEmbedding(brainPaths?: BrainPaths, env: NodeJS.ProcessEnv = process.env)`
  — the canonical TS shape Tasks 5 and 6 port.

- [ ] **Step 1: Write the failing tests** (names mirror Task 1's eight; fixture:
  mirror this suite's brain-config writing, or port openclaw's
  `brain(profile)` helper from `openclaw/tests/test_ct_doctor.ts:316`
  adapted to this suite's tmp-home; clear `EMBED_API_KEY` etc. from
  `process.env` in `beforeEach` like openclaw `:311-313`):

```typescript
const SECRET = 'test-only-not-a-secret';
const EXTERNAL_PROFILE = {
  type: 'external', model: 'z-ai/glm-4.5-air',
  base_url: 'https://api.example.com/v1', api_key: SECRET,
};

it('external profile passes from config', () => {
  brain(EXTERNAL_PROFILE);
  const r = checkEmbedding(undefined, {});
  expect(r.status).toBe('pass');
  expect(r.detail).toContain('z-ai/glm-4.5-air');
  expect(r.detail).toContain('api.example.com');
  expect(r.detail + (r.hint ?? '')).not.toContain(SECRET);
});
// whitespace apiKey → warn, hint contains 'embed_profile' and 'config.json'
// config beats env: checkEmbedding(undefined, { EMBED_API_KEY: 'env-key' }) → pass naming 'external embedder configured'
// non-string apiKey (12345 as unknown) → warn
// CURATED_BRAIN_CONFIG override → pass
// local profile → warn with hint containing 'embed_profile'
// cloud profile → warn
// runChecks threads brainPaths: with the fixture brain, runChecks's
//   embedding-backend result is pass (mirror the suite's existing runChecks test invocation)
```

- [ ] **Step 2: Run, expect FAIL**: `cd integrations/deepseek && pnpm vitest run tests/test_ct_doctor.ts`
- [ ] **Step 3: Implement** — signature
  `checkEmbedding(brainPaths?: BrainPaths, env: NodeJS.ProcessEnv = process.env)`,
  prepend after resolving `const paths = brainPaths ?? ctEnvResolveBrainPaths(env);`
  (the `hostOfBase` helper is file-local, below the check):

```typescript
  const { config } = ctEnvReadBrainConfig(paths.configPath);
  const p = config?.embed_profile;
  if (p !== null && typeof p === 'object' && !Array.isArray(p)) {
    const profile = p as Record<string, unknown>;
    const key = profile.api_key;
    if (profile.type === 'external' && typeof key === 'string' && key.trim() !== '') {
      const rawModel = profile.model;
      const model = typeof rawModel === 'string' && rawModel.trim() !== ''
        ? rawModel.trim() : '(model unset)';
      const rawBase = profile.base_url;
      const base = typeof rawBase === 'string' && rawBase.trim() !== ''
        ? rawBase : 'https://openrouter.ai/api/v1';
      return _pass(
        'embedding-backend',
        `external embedder configured: ${model} @ ${hostOfBase(base)}`,
      );
    }
  }
```

```typescript
function hostOfBase(base: string): string {
  let h = base;
  if (!h.includes('//')) h = `http://${h}`;
  try {
    const host = new URL(h).host;
    if (host) return host;
  } catch { /* fall through */ }
  return '(invalid host)';
}
```

  WARN hint: the same rewritten text as Task 1 step 3 (with the resolved
  `paths.configPath` interpolated). `runChecks` passes `brainPaths`.
- [ ] **Step 4: Run**: `cd integrations/deepseek && pnpm vitest run tests/test_ct_doctor.ts && pnpm build` — PASS, tsc clean.
- [ ] **Step 5: Commit** — `fix(deepseek): embedding-backend check honors the brain's external embed profile (#94)`

### Task 5: opencode — port Task 4 (TypeScript)

**Files:**
- Modify: `integrations/opencode/scripts/ct_doctor.ts:616` (`checkEmbedding`) + its `runChecks` entry
- Test: `integrations/opencode/tests/test_ct_doctor.ts`

**Interfaces:** Task 4's committed implementation is the reference
(`ctEnvReadBrainConfig` already imported at `:49`).

- [ ] **Step 1–5: same as Task 4**, with this suite's fixtures, commit
  `fix(opencode): embedding-backend check honors the brain's external embed profile (#94)`,
  run `pnpm vitest run tests/test_ct_doctor.ts && pnpm build`.

### Task 6: openclaw — port Task 4, reusing its helpers (TypeScript)

**Files:**
- Modify: `integrations/openclaw/scripts/ct_doctor.ts:596` (`checkEmbedding`) + its `runChecks` entry
- Test: `integrations/openclaw/tests/test_ct_doctor.ts`

**Interfaces:** Task 4's implementation, with two openclaw-local swaps:
`embedProfileKind(config) === 'external'` (`:836`) instead of the inline
type test, and the existing `DEFAULT_EXTERNAL_BASE_URL` constant (`:828`)
instead of the inline literal. `ctEnvReadBrainConfig` already imported.

- [ ] **Step 1–5: same as Task 4**, commit
  `fix(openclaw): embedding-backend check honors the brain's external embed profile (#94)`,
  run `pnpm vitest run tests/test_ct_doctor.ts && pnpm build`.

### Task 7: release hygiene + full gates

**Files:**
- Modify: all six `integrations/I/integration.yaml` (+ `version_mirror`
  targets: claude-code `.claude-plugin/plugin.json`, hermes `plugin.yaml`,
  docker-agent `plugin.json`, deepseek/opencode/openclaw `package.json`),
  all six `integrations/I/CHANGELOG.md`.

**Interfaces:** consumes Tasks 1–6 committed and green.

- [ ] **Step 1: Bump versions** per Global Constraints (yaml + mirror target
  in the same commit series).
- [ ] **Step 2: CHANGELOG sections** `## <new-version> — 2026-11-30` per
  integration, one line: embedding-backend check now honors the brain's
  external embed profile before env keys / Ollama (#94).
- [ ] **Step 3: Regenerate readmes**: `python tools/ct_ci.py readme`.
- [ ] **Step 4: Full local gates**: all three Python suites
  (`python3 -m unittest discover -s tests`; hermes in the background), all
  three TS suites (`pnpm test`), then
  `python tools/ct_ci.py validate && python tools/ct_ci.py generate --check && python tools/ct_ci.py policy --base origin/main`.
- [ ] **Step 5: Commit** — `chore(release): patch bumps for the embedding-backend doctor fix (#94)`

Post-merge (controller, after the two-review gate and merge): tag
`claude-code-v0.5.1`, `hermes-v0.8.1`, `docker-agent-v0.2.1`,
`deepseek-v0.7.1`, `opencode-v0.5.1`, `openclaw-v0.4.1`.
