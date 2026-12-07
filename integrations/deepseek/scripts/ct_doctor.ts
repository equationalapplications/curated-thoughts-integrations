/**
 * ct_doctor.ts — install/health doctor for the Curated Thoughts DeepSeek
 * Harness plugin.
 *
 * 1:1 port of integrations/hermes/scripts/ct_doctor.py. The 9 checks run in
 * the same order and the exit codes (0/1/2) match. Differences from Hermes:
 *
 *   - Sidecar identity uses the shared ct_env.ts helpers (Task 2).
 *   - dsh-registration checks that the package is installed into at least
 *     one dsh profile under `$DSH_HOME/profiles/` (default ~/.dsh/) —
 *     installation is what activates the shipped bundle patch. Hermes
 *     checks ~/.hermes/config.yaml's `mcp_servers:` block + `plugins.enabled`
 *     list; DSH has no user-editable plugin list file to scan (DSH never
 *     reads a hand-edited cordis.yml), so the filesystem check replaces the
 *     string-scan.
 *
 *   - Engine version + source-ref census come from ct_preflight.ts (Task 5).
 *
 * Read-only diagnostic. NEVER writes to the vault, the brain, or any config
 * file. Every check resolves to PASS / WARN / FAIL with an actionable fix
 * hint.
 *
 * Exit codes: 0 = all PASS, 1 = any FAIL, 2 = no FAIL but at least one WARN.
 *
 * Spec: docs/superpowers/specs/2026-09-09-deepseek-harness-integration-design.md §6.
 * Tier matrix: shared/compat.yaml (consumed via _compat_generated.ts, which
 * `tools/ct_ci.py generate` emits and CI byte-compares).
 * Environment contract: scripts/ct_env.ts.
 * Import pre-flight: scripts/ct_preflight.ts.
 */

import {
  accessSync,
  constants as fsConstants,
  existsSync,
  readdirSync,
  readFileSync,
  statSync,
} from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { spawnSync } from 'node:child_process';

import {
  ENV_BRAIN_DIR,
  SIDECAR_NAME,
  expandHome,
  findSidecar as ctEnvFindSidecar,
  installKind as ctEnvInstallKind,
  looksLikeDevBuild as ctEnvLooksLikeDevBuild,
  readBrainConfig as ctEnvReadBrainConfig,
  resolveBrainPaths as ctEnvResolveBrainPaths,
  resolveVaultPath as ctEnvResolveVaultPath,
  sidecarCandidates as ctEnvSidecarCandidates,
  type BrainPaths,
} from './ct_env.js';
import * as ctPreflight from './ct_preflight.js';
import {
  TIERS,
  FULL_TIER_TOOLS,
  READ_TIER_TOOLS,
  EVIDENCE_TABLE,
  ENGINE_PINNED_VERSION,
} from './_compat_generated.js';

// --------------------------------------------------------------------------
// constants
// --------------------------------------------------------------------------

export const PASS = 'PASS';
export const WARN = 'WARN';
export const FAIL = 'FAIL';

export type Status = typeof PASS | typeof WARN | typeof FAIL;

export interface CheckResult {
  name: string;
  status: Status;
  detail: string;
  hint?: string;
}

// dsh's plugin-list path. Default mirrors dsh's `docs/subsystems/skills.md`
// "user-dsh" rank 400.
// Expanded by expandHome against the env's HOME, matching install.sh's
// ${HOME}/.dsh default.
const DEFAULT_DSH_HOME = '~/.dsh';
const DSH_PLUGIN_PACKAGE = '@equational-applications/dsh-curated-thoughts';

// Embedding backends: cloud keys OR a local Ollama. WARN-only check.
const EMBED_ENV_KEYS: readonly string[] = [
  'CT_EMBED_API_KEY',
  // CT's external-embedder key resolution: EMBED_API_KEY first,
  // then the provider default (embedder/mod.rs resolved_api_key).
  'EMBED_API_KEY',
  'OPENROUTER_API_KEY',
  'OPENAI_API_KEY',
  'ANTHROPIC_API_KEY',
  'VOYAGE_API_KEY',
  'GEMINI_API_KEY',
];
const DEFAULT_OLLAMA_HOST = 'http://127.0.0.1:11434';

// MCP handshake timeout (seconds) — the sidecar must never hang the doctor.
const MCP_TIMEOUT = 10.0;

// Tier matrix + counters. _compat_generated.ts is the binding source of truth:
// it is generated from shared/compat.yaml and verified in CI, so these values
// must never be restated as literals here or in ct_preflight.ts.
type CompatTier = readonly [string, readonly [number, number], readonly [number, number] | null, number, string];
// Defensive filter: tierFor compares against the lower bound unconditionally,
// so a future compat.yaml tier without one would crash it at runtime. Drop
// such tiers here instead (the generated TIERS type allows a null lower bound).
const COMPAT_TIERS: ReadonlyArray<CompatTier> =
  (TIERS as unknown as ReadonlyArray<CompatTier>).filter(
    (t): t is CompatTier => t[1] !== null,
  );

// --------------------------------------------------------------------------
// helpers
// --------------------------------------------------------------------------

const VERSION_RE = /\b(\d+)\.(\d+)(?:\.(\d+))?\b/;

export function parseVersion(text: string): [number, number, number] | null {
  /** Extract a leading dotted version like '2.4.3' from free text. */
  const m = text ? VERSION_RE.exec(text) : null;
  if (!m) return null;
  return [Number(m[1]!), Number(m[2]!), Number(m[3] ? Number(m[3]) : 0)];
}

export function tierFor(version: [number, number, number]): CompatTier | null {
  /** Return the compat tier tuple for a sidecar version triple, or null.
   *
   * Tuple comparison: `v >= lo` is `(v[0], v[1]) >= (lo[0], lo[1])`; `v < hi`
   * is the same lexicographic order.
   */
  const v: [number, number] = [version[0], version[1]];
  for (const tier of COMPAT_TIERS) {
    const [, lo, hi] = tier;
    if (compareVersionPair(v, lo) >= 0 &&
        (hi === null || compareVersionPair(v, hi) < 0)) {
      return tier;
    }
  }
  return null;
}

function compareVersionPair(a: readonly [number, number], b: readonly [number, number]): number {
  if (a[0] !== b[0]) return a[0] - b[0];
  return a[1] - b[1];
}

export function tierForToolCount(count: number): string | null {
  /** Tier implied by an observed tool count — the authoritative signal. */
  if (count >= FULL_TIER_TOOLS) return 'v2.5-full';
  if (count >= READ_TIER_TOOLS) return 'v2.4-read';
  return null;
}

function _pass(name: string, detail: string): CheckResult {
  return { name, status: PASS, detail };
}

function _warn(name: string, detail: string, hint?: string): CheckResult {
  return { name, status: WARN, detail, hint };
}

function _fail(name: string, detail: string, hint?: string): CheckResult {
  return { name, status: FAIL, detail, hint };
}

function _isReadableDir(path: string): 'ok' | 'missing' | 'not-dir' | 'unreadable' {
  if (!existsSync(path)) return 'missing';
  let s;
  try {
    s = statSync(path);
  } catch {
    return 'unreadable';
  }
  if (!s.isDirectory()) return 'not-dir';
  try {
    accessSync(path, fsConstants.R_OK | fsConstants.X_OK);
  } catch {
    return 'unreadable';
  }
  return 'ok';
}

// --------------------------------------------------------------------------
// checks
// --------------------------------------------------------------------------

export interface SidecarFound {
  path: string;
  resolved: string;
  source: string;
}

export function findSidecar(
  env: NodeJS.ProcessEnv = process.env,
): SidecarFound | null {
  /** Locate the sidecar. Mirrors `ct_env.findSidecar`'s return shape. */
  return ctEnvFindSidecar(env);
}

export function checkSidecarBinary(
  found?: SidecarFound | null,
  env: NodeJS.ProcessEnv = process.env,
): CheckResult {
  /** (1) sidecar binary present (PATH, then platform install locations). */
  const f = found ?? findSidecar(env);
  if (f) {
    return _pass(
      'sidecar-binary',
      `found ${SIDECAR_NAME} at ${f.path} (via ${f.source})`,
    );
  }
  const searched = ctEnvSidecarCandidates().join(', ');
  return _fail(
    'sidecar-binary',
    `${SIDECAR_NAME} not found on PATH or in any known install location`,
    `Install Curated Thoughts from the project's releases page for your `
      + `platform, or add the sidecar's directory to PATH. Searched: ${searched}`,
  );
}

export function checkSidecarIdentity(
  path: string | null,
  resolved: string | null,
): CheckResult {
  /** (2) sidecar identity — WARN if a source-checkout build shadows the
   * installed one. */
  if (!path) {
    return _warn(
      'sidecar-identity',
      'skipped: no sidecar binary found',
      'Resolve check 1 first; identity cannot be verified without a binary.',
    );
  }
  const r = resolved ?? path;
  if (ctEnvLooksLikeDevBuild(r)) {
    return _warn(
      'sidecar-identity',
      `${path} resolves to a development build (${r})`,
      `'${path}' looks like a build output from a source checkout `
        + `(a target/ or tools/ directory), not an installed Curated `
        + `Thoughts. A same-named dev build shadowing the installed sidecar `
        + `gives two servers on one brain. Remove the stray build, or `
        + `reorder PATH so the installed sidecar wins.`,
    );
  }
  const kind = ctEnvInstallKind(r);
  return _pass(
    'sidecar-identity',
    `${path} resolves to an installed sidecar (${r}, ${kind})`,
  );
}

// --------------------------------------------------------------------------
// JSON-RPC over stdio
// --------------------------------------------------------------------------

export interface McpProbeResult {
  /** Tool names from tools/list, or null when the handshake failed. */
  toolNames: string[] | null;
  /** Server version from initialize response, or null. */
  serverVersion: string | null;
  /** Error string if any, or null. */
  error: string | null;
}

export function mcpToolsList(
  path: string,
  timeout: number = MCP_TIMEOUT,
  env?: NodeJS.ProcessEnv,
): McpProbeResult {
  /** Speak minimal JSON-RPC over stdio: initialize → initialized → tools/list.
   *
   * Synchronous (matches the Python port which uses subprocess.run with
   * timeout). Returns `{ toolNames | null, serverVersion | null, error | null }`.
   * Never throws; every failure mode becomes a result with an error field.
   */
  const initMsg = JSON.stringify({
    jsonrpc: '2.0',
    id: 1,
    method: 'initialize',
    params: {
      protocolVersion: '2024-11-05',
      capabilities: {},
      clientInfo: { name: 'ct_doctor', version: '0.2.0' },
    },
  });
  const notifMsg = JSON.stringify({
    jsonrpc: '2.0',
    method: 'notifications/initialized',
  });
  const toolsMsg = JSON.stringify({
    jsonrpc: '2.0',
    id: 2,
    method: 'tools/list',
    params: {},
  });
  const request = `${initMsg}\n${notifMsg}\n${toolsMsg}\n`;

  const runEnv: NodeJS.ProcessEnv = { ...process.env, ...(env ?? {}) };

  let proc: ReturnType<typeof spawnSync>;
  try {
    proc = spawnSync(path, ['--mcp'], {
      input: request,
      stdio: ['pipe', 'pipe', 'pipe'],
      env: runEnv,
      encoding: 'utf8',
      timeout: timeout * 1000,
      killSignal: 'SIGKILL',
    });
  } catch (e) {
    const err = e as NodeJS.ErrnoException;
    const msg = err.code === 'ENOENT'
      ? 'binary disappeared'
      : err.code === 'EACCES'
      ? 'binary not executable'
      : `spawn failed: ${err.message}`;
    return { toolNames: null, serverVersion: null, error: msg };
  }

  // Translate spawnSync's failure modes into the (toolNames|null) shape.
  if (proc.error) {
    const err = proc.error as NodeJS.ErrnoException;
    // spawnSync reports a timeout via proc.error (code ETIMEDOUT), before the
    // killSignal fallback below can see SIGKILL — check it first.
    const msg = err.code === 'ETIMEDOUT'
      ? `timed out after ${timeout.toFixed(0)}s`
      : err.code === 'ENOENT'
      ? 'binary disappeared'
      : err.code === 'EACCES'
      ? 'binary not executable'
      : `spawn failed: ${err.message}`;
    return { toolNames: null, serverVersion: null, error: msg };
  }
  if (proc.signal === 'SIGKILL' && proc.status === null) {
    return {
      toolNames: null,
      serverVersion: null,
      error: `timed out after ${timeout.toFixed(0)}s`,
    };
  }

  let serverVersion: string | null = null;
  let toolNames: string[] | null = null;
  let error: string | null = null;
  const stdout = typeof proc.stdout === 'string' ? proc.stdout : (proc.stdout?.toString('utf8') ?? '');
  const stderr = typeof proc.stderr === 'string' ? proc.stderr : (proc.stderr?.toString('utf8') ?? '');
  for (const rawLine of stdout.split('\n')) {
    const line = rawLine.trim();
    if (!line.startsWith('{')) continue;
    let msg: {
      id?: number;
      result?: {
        serverInfo?: { version?: string };
        tools?: Array<{ name?: string }>;
      };
      error?: unknown;
    };
    try {
      msg = JSON.parse(line);
    } catch {
      continue;
    }
    if (msg.id === 1 && msg.result) {
      serverVersion = msg.result.serverInfo?.version ?? null;
    } else if (msg.id === 2) {
      if (msg.result) {
        // `??` only screens null/undefined: a server answering with a
        // non-array `tools` (object, string) would throw TypeError out of
        // .map(), past probeSidecar and runChecks, and break this function's
        // "Never throws" contract with a raw stack trace. Shape-check it, and
        // tolerate a malformed element while we're here.
        toolNames = (Array.isArray(msg.result.tools) ? msg.result.tools : []).map(
          (t) => t?.name ?? '?',
        );
      } else if (msg.error !== undefined) {
        error = `tools/list error: ${JSON.stringify(msg.error).slice(0, 120)}`;
      }
    }
  }
  if (toolNames === null && error === null) {
    const stderrTail = stderr.trim().split('\n').pop()?.slice(0, 120) ?? '';
    error = stderrTail
      ? `no tools/list response on stdout (stderr: ${stderrTail})`
      : 'no tools/list response on stdout';
  }
  return { toolNames, serverVersion, error };
}

export interface SidecarProbe {
  result: CheckResult;
  toolCount: number | null;
}

/** Probe the sidecar once; return (CheckResult, tool_count). */
export function probeSidecar(
  path: string | null,
  timeout: number = MCP_TIMEOUT,
  env?: NodeJS.ProcessEnv,
  brainPaths?: BrainPaths,
): SidecarProbe {
  if (!path) {
    return {
      result: _fail(
        'sidecar-mcp',
        'skipped: no sidecar binary found',
        'Install Curated Thoughts so the MCP surface exists; without it the '
          + 'agent has no CT tools at all.',
      ),
      toolCount: null,
    };
  }
  const probe = mcpToolsList(path, timeout, env);
  if (probe.toolNames === null) {
    const paths = brainPaths ?? ctEnvResolveBrainPaths(env);
    return {
      result: _fail(
        'sidecar-mcp',
        `${SIDECAR_NAME} --mcp did not answer tools/list: ${probe.error}`,
        'If it timed out, an old sidecar process may be wedged: kill '
          + `all ${SIDECAR_NAME} processes and retry; if spawn failed, `
          + `reinstall Curated Thoughts. Check ${paths.configPath} is valid JSON.`,
      ),
      toolCount: null,
    };
  }
  const count = probe.toolNames.length;
  if (count >= FULL_TIER_TOOLS) {
    return {
      result: _pass(
        'sidecar-mcp',
        `${count} tools listed (v2.5-full tier; write path active)`,
      ),
      toolCount: count,
    };
  }
  if (count >= READ_TIER_TOOLS) {
    const writeToolsPresent = probe.toolNames.includes('curated_add_wisdom');
    const extra = writeToolsPresent
      ? ' (write tools present — unexpected at this count)'
      : '';
    return {
      result: _warn(
        'sidecar-mcp',
        `${count} tools listed — v2.4-read tier; write path dormant${extra}`,
        `Only ${count} tools exposed, so curated_add_wisdom and friends are `
          + 'absent and the write path is dormant. This matches the v2.4-read '
          + `tier: upgrade Curated Thoughts to >=2.5 for the full `
          + `${FULL_TIER_TOOLS}-tool surface. Read-only routing still works.`,
      ),
      toolCount: count,
    };
  }
  if (count === 0) {
    return {
      result: _fail(
        'sidecar-mcp',
        'sidecar answered tools/list with 0 tools — broken install',
        'The MCP handshake succeeded but the sidecar exposed no tools at '
          + 'all. This is a broken install, not an older tier: reinstall '
          + 'Curated Thoughts and re-run ct_doctor.',
      ),
      toolCount: count,
    };
  }
  return {
    result: _warn(
      'sidecar-mcp',
      `${count} tools listed — below every known tier`,
      `Only ${count} tools, fewer than even the v2.4-read tier `
        + `(${READ_TIER_TOOLS}). The sidecar may be partially broken: `
        + 'reinstall Curated Thoughts and compare its version with '
        + 'shared/compat.yaml.',
    ),
    toolCount: count,
  };
}

export function checkSidecarReachable(
  path: string | null,
  timeout: number = MCP_TIMEOUT,
  env?: NodeJS.ProcessEnv,
  brainPaths?: BrainPaths,
): CheckResult {
  /** (3) MCP tools/list reachable + tool count → tier classification. */
  return probeSidecar(path, timeout, env, brainPaths).result;
}

// --------------------------------------------------------------------------
// brain / vault / embedding
// --------------------------------------------------------------------------

export function checkBrainDir(
  brainPaths?: BrainPaths,
  env: NodeJS.ProcessEnv = process.env,
): CheckResult {
  /** (4) brain directory exists and is readable. */
  const paths = brainPaths ?? ctEnvResolveBrainPaths(env);
  const brain = paths.brainDir;
  const envNote = env[ENV_BRAIN_DIR] || '<unset, default ~/.brain>';
  const r = _isReadableDir(brain);
  if (r === 'missing') {
    return _fail(
      'brain-dir',
      `brain directory ${brain} does not exist (${ENV_BRAIN_DIR}=${envNote})`,
      `Point ${ENV_BRAIN_DIR} at the real brain directory, or run the `
        + 'Curated Thoughts app once to initialize it. When importing a brain '
        + `from another machine, set ${ENV_BRAIN_DIR} to the imported directory.`,
    );
  }
  if (r === 'not-dir') {
    return _fail(
      'brain-dir',
      `brain path ${brain} exists but is not a directory`,
      `Move or remove the file at ${brain}; the sidecar expects a directory `
        + 'containing brain.db and config.json.',
    );
  }
  if (r === 'unreadable') {
    return _fail(
      'brain-dir',
      `brain directory ${brain} is not readable by this user`,
      `Fix permissions: chmod u+rx ${brain} (check ownership with ls -ld).`,
    );
  }
  const missing: string[] = [];
  if (!existsSync(paths.dbPath)) missing.push('brain.db');
  if (!existsSync(paths.configPath)) missing.push('config.json');
  if (missing.length > 0) {
    return _warn(
      'brain-dir',
      `brain directory ${brain} exists but is missing ${missing.join(', ')}`,
      'Run the Curated Thoughts app once to initialize the brain, or run '
        + '`curated-thoughts --onboard` to create config.json. An imported '
        + 'brain must carry brain.db and config.json together.',
    );
  }
  return _pass(
    'brain-dir',
    `brain at ${brain} (db + config present)`,
  );
}

export function checkVault(
  brainPaths?: BrainPaths,
  env: NodeJS.ProcessEnv = process.env,
): CheckResult {
  /** (5) the vault the brain actually points at. */
  const paths = brainPaths ?? ctEnvResolveBrainPaths(env);
  const { config, error: configErr } = ctEnvReadBrainConfig(paths.configPath);
  if (config === null) {
    return _fail(
      'vault',
      `cannot read vault_path: ${paths.configPath} ${configErr}`,
      'Run `curated-thoughts --onboard` to create a valid config.json, or '
        + 'repair it by hand. `curated-thoughts --doctor` reports the config '
        + 'problem in more detail.',
    );
  }
  const { vault, error: vaultErr } = ctEnvResolveVaultPath(config, env);
  if (vault === null) {
    return _fail(
      'vault',
      `${vaultErr} (${paths.configPath})`,
      'Set vault_path in config.json to the documents directory this brain '
        + 'indexes, or run `curated-thoughts --onboard --vault <dir>`.',
    );
  }
  const r = _isReadableDir(vault);
  if (r === 'missing') {
    return _fail(
      'vault',
      `vault ${vault} (from ${paths.configPath}) does not exist`,
      'This is the usual symptom of a brain imported from another machine: '
        + 'vault_path is an absolute path that only existed on the source '
        + "machine. Re-point it at this machine's documents directory "
        + '(`curated-thoughts --onboard --vault <dir>`).',
    );
  }
  if (r === 'not-dir') {
    return _fail(
      'vault',
      `vault path ${vault} exists but is not a directory`,
      `vault_path in ${paths.configPath} must name a directory.`,
    );
  }
  if (r === 'unreadable') {
    return _fail(
      'vault',
      `vault ${vault} is not readable by this user`,
      `Fix permissions: chmod u+rx ${vault}.`,
    );
  }
  return _pass('vault', `vault at ${vault} exists and is readable`);
}

const UNUSABLE_PROFILE_HINT =
  'CT needs `model` to be a non-empty name; `base_url`, when set, to be an '
  + 'absolute http(s) URL with no trailing whitespace; and `api_key`, when '
  + 'set, to be the key itself, not a ${VAR} reference (CT does not expand '
  + 'it). Prefer leaving `api_key` out and setting EMBED_API_KEY in the '
  + 'environment.';

export function checkEmbedding(
  brainPaths?: BrainPaths,
  env: NodeJS.ProcessEnv = process.env,
): CheckResult {
  /** (6) embedding backend hint — the brain's embed_profile config, env
   * keys present, or Ollama reachable. WARN-only: a missing embedder
   * degrades semantic search, but nothing in the install is broken.
   *
   * Synchronous: matches the Python port (which uses urlopen sync). The
   * Ollama probe is run as a `node -e` subprocess so the whole doctor
   * stays blocking. */
  const paths = brainPaths ?? ctEnvResolveBrainPaths(env);
  const { config } = ctEnvReadBrainConfig(paths.configPath);
  const p = config?.embed_profile;
  if (p !== null && typeof p === 'object' && !Array.isArray(p)) {
    const profile = p as Record<string, unknown>;
    if (profile.type === 'external') {
      const target = externalTarget(profile, 'https://openrouter.ai/api/v1');
      if (target === null) {
        // The user chose an external embedder and CT cannot use it as
        // written; say so instead of falling through to a verdict about
        // some other backend. Fixed text only: no profile value is echoed.
        return _warn(
          'embedding-backend',
          `the external embed_profile in ${paths.configPath} is not usable as written`,
          UNUSABLE_PROFILE_HINT,
        );
      }
      const key = profile.api_key;
      if (typeof key === 'string' && key.trim() !== '') {
        return _pass(
          'embedding-backend',
          `external embedder configured: ${target.model} @ ${target.host}`,
        );
      }
    }
  }
  const present = EMBED_ENV_KEYS.filter((k) => env[k]);
  if (present.length > 0) {
    return _pass(
      'embedding-backend',
      `embedding API key present via ${present[0]}`,
    );
  }
  const host = env.OLLAMA_HOST || DEFAULT_OLLAMA_HOST;
  // Minimal OLLAMA_HOST probe: GET /api/version. Run as a child node process
  // so the doctor stays synchronous.
  let parsed: URL | null = null;
  try {
    let h = host;
    if (!h.includes('//')) h = `http://${h}`;
    parsed = new URL(h);
  } catch {
    // fall through to WARN
  }
  if (parsed) {
    const probeScript =
      `const u=${JSON.stringify(`${parsed.protocol}//${parsed.host}/api/version`)};` +
      `const c=new AbortController();` +
      `const t=setTimeout(()=>c.abort(),1500);` +
      `fetch(u,{signal:c.signal}).then(r=>{clearTimeout(t);process.exit(r.ok?0:1)}).catch(()=>{clearTimeout(t);process.exit(2)});`;
    const res = spawnSync(
      process.execPath,
      ['-e', probeScript],
      { stdio: ['ignore', 'ignore', 'ignore'], timeout: 2000 },
    );
    if (res.status === 0) {
      return _pass('embedding-backend', `local Ollama reachable at ${parsed.host}`);
    }
  }
  return _warn(
    'embedding-backend',
    `no embedding API key in env and Ollama not reachable at ${host}`,
    'Semantic search needs an embedding backend, and CT has no built-in '
      + 'fallback: the default local embed_profile embeds through Ollama. '
      + 'Configure an external embedder (embed_profile.type "external" with '
      + `model and base_url in ${paths.configPath}) with its key in `
      + 'EMBED_API_KEY, or start Ollama (systemctl --user start ollama, or '
      + 'set OLLAMA_HOST).',
  );
}

// A ${NAME} / $NAME placeholder: CT sends api_key verbatim, never expanded.
const KEY_REF = /^\$(?:\{[^}]*\}|[A-Za-z_][A-Za-z0-9_]*)$/;
// eslint-disable-next-line no-control-regex
const CONTROL_CHARS = /[\u0000-\u001f\u007f]/;

function externalTarget(
  profile: Record<string, unknown>,
  defaultBase: string,
): { model: string; host: string } | null {
  /** Model and host of an external embed_profile CT can load and call, else
   * null. Mirrors CT's ExternalEmbedProfile: `model` has no serde default
   * (and an empty one, or one with control characters, names no model);
   * `api_key` is Option<String> and is sent verbatim; `base_url` defaults
   * to OpenRouter only when absent — present, it must be a string CT's
   * HTTP client accepts. */
  const model = profile.model;
  if (typeof model !== 'string' || model.trim() === '' || CONTROL_CHARS.test(model)) return null;
  const key = profile.api_key;
  if (key !== undefined && key !== null
    && (typeof key !== 'string' || KEY_REF.test(key.trim()))) return null;
  const base = 'base_url' in profile ? profile.base_url : defaultBase;
  const host = typeof base === 'string' ? hostOfBase(base) : null;
  return host ? { model: model.trim(), host } : null;
}

function hostOfBase(base: string): string | null {
  /** Credential-free host[:port] of an absolute http(s) base_url, or null
   * when CT could not call it or the boundary of a credential is unclear —
   * so the raw text never reaches doctor output. WHATWG URL is the parser
   * CT's HTTP client uses, so host validity matches CT's. */
  // CT formats "{base_url}/v1/embeddings" before parsing, so trailing
  // whitespace lands inside the URL (here, URL() would trim it away).
  if (base !== base.trimEnd()) return null;
  // CT appends "/v1/embeddings" to the raw base_url, so a query or fragment
  // would absorb that path and send CT to the wrong endpoint.
  if (base.includes('?') || base.includes('#')) return null;
  try {
    const u = new URL(base);
    // An '@' the parser left outside the authority means the userinfo
    // boundary is ambiguous ("https://user:12345/rest@host" parses as host
    // "user", port 12345): what precedes it may be a credential.
    if ((u.pathname + u.search + u.hash).includes('@')) return null;
    if ((u.protocol === 'http:' || u.protocol === 'https:') && u.hostname) return u.host;
  } catch { /* not an absolute URL */ }
  return null;
}

// --------------------------------------------------------------------------
// dsh registration
// --------------------------------------------------------------------------

const DSH_PROFILES_DIR = 'profiles';
// `dsh plugin add` is `pnpm add` in the profile dir, and pnpm always links a
// direct dependency at the top level of node_modules (whatever the hoisting
// mode — hoisting only affects transitive deps). dsh itself resolves bundle
// patches and bare plugin names through this same path, so a package absent
// here is not loadable by dsh either.
const DSH_PLUGIN_PROFILE_REL = join('node_modules', DSH_PLUGIN_PACKAGE);

/** Profiles under $DSH_HOME whose node_modules contain this package. */
function _installedProfiles(env: NodeJS.ProcessEnv): string[] {
  const raw = env.DSH_HOME ?? DEFAULT_DSH_HOME;
  // Only a bare `~` or `~/...` names the current user's home (HOME, then
  // USERPROFILE, then homedir()); `~otheruser/...` is left alone.
  const expanded = expandHome(raw, env);
  let entries: string[];
  try {
    entries = readdirSync(join(expanded, DSH_PROFILES_DIR));
  } catch {
    // No dsh home / no profiles dir yet: nothing is installed anywhere.
    return [];
  }
  const found: string[] = [];
  for (const name of entries) {
    if (existsSync(join(expanded, DSH_PROFILES_DIR, name, DSH_PLUGIN_PROFILE_REL))) {
      found.push(name);
    }
  }
  return found.sort();
}

export function checkDshRegistration(
  env: NodeJS.ProcessEnv = process.env,
): CheckResult {
  /** (7) dsh registration: the package is installed into at least one dsh
   * profile.
   *
   * Installation is what activates the shipped bundle patch (the
   * package.json `dsh.bundle.patch` declaration): `dsh plugin add` reconciles
   * the profile's bundle list from it. DSH never reads a hand-edited
   * cordis.yml and ignores bare `- name:` rows in patch files, so there is
   * no user-editable plugin list to scan — the filesystem is the registry.
   */
  const profiles = _installedProfiles(env);
  if (profiles.length === 0) {
    return _fail(
      'dsh-registration',
      `${DSH_PLUGIN_PACKAGE} is not installed in any dsh profile `
        + `($DSH_HOME=${env.DSH_HOME ?? '<unset, default ~/.dsh>'})`,
      'Install with: CT_INSTALL_EDIT=1 ./scripts/install.sh --profile <name> '
        + '(shipped profiles: web, headless, sdk, sdk-minimal, acp). '
        + '(Set DSH_HOME if dsh is installed elsewhere.)',
    );
  }
  return _pass(
    'dsh-registration',
    `${DSH_PLUGIN_PACKAGE} installed in dsh profile(s): ${profiles.join(', ')}`,
  );
}

// --------------------------------------------------------------------------
// import pre-flight
// --------------------------------------------------------------------------

// --------------------------------------------------------------------------
// config credentials (rule set mirrors the Python ports)
// --------------------------------------------------------------------------

const CREDENTIAL_SHAPES = [
  'sk-or-', 'sk-', 'sk-ant-', 'ghp_', 'gho_', 'github_pat_', 'glpat-',
  'xoxb-', 'xoxp-', 'xoxa-', 'AKIA', 'AIza', 'hf_',
];
const CREDENTIAL_WORDS = [
  'KEY', 'TOKEN', 'SECRET', 'PASSWORD', 'PASSWD', 'CREDENTIAL', 'AUTH',
  'BEARER', 'PAT',
  // Glued compounds the whole-word rule would otherwise miss (Opus delta
  // review r2 MAJOR 1); arbitrary glued names outside this list remain an
  // accepted gap, recorded in the spec.
  'APIKEY', 'AUTHTOKEN', 'ACCESSTOKEN', 'REFRESHTOKEN', 'APPSECRET',
  'CLIENTSECRET',
];
const BENIGN_VALUES = ['ollama', 'none', 'local', 'true', 'false', 'unset'];
const CLEAN_ENV_REF = /^\$\{(?:env[.:])?\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?::-([^}]*))?\}$/;
const TOKEN_VALUE = /^[A-Za-z0-9_.=-]{24,}$/;
const UUID_VALUE = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;

const CREDENTIAL_WORD_SET = new Set(CREDENTIAL_WORDS);

function _isCredentialName(name: string): boolean {
  // Whole-word match on the name's delimiter/camelCase words (spec
  // amendment, Opus delta review r1 MAJOR 2): substring matching
  // false-positives on DISPATCH (PAT), TOKENIZER, AUTHOR, MONKEY,
  // HOTKEY, COMPAT and SPATIAL; API_KEY, apiKey, AUTH_TOKEN still match.
  const spaced = name.replace(/([a-z0-9])([A-Z])/g, '$1 $2');
  const words = spaced
    .split(/[^A-Za-z0-9]+/)
    .filter(Boolean)
    .map((word) => word.toUpperCase());
  return words.some((word) => CREDENTIAL_WORD_SET.has(word));
}

/** True when `raw`, configured under `name`, looks like a literal key. */
function _isLiteralCredential(name: string, raw: string): boolean {
  const value = raw.trim();
  const ref = value.match(CLEAN_ENV_REF);
  if (ref) {
    // `${VAR}` / `{env:VAR}` are clean references. A `:-default` form is
    // only as clean as its default text (CodeRabbit review r3 MAJOR):
    // the inner name and the default go through the same rules as a
    // literal pair.
    if (!ref[2]) return false;
    return _isLiteralCredential(ref[1], ref[2]);
  }
  if (
    !value
    || BENIGN_VALUES.includes(value.toLowerCase())
    || value.includes('://')
    || value.startsWith('/')
    || value.startsWith('~')
  ) {
    return false;
  }
  return _credentialValueShape(name, value);
}

/** Token-prefix or token-shaped value; the prefix needs no name, so
 * block scalars can use this without a name filter (CodeRabbit review r4). */
function _credentialValueShape(name: string, value: string): boolean {
  if (CREDENTIAL_SHAPES.some((shape) => value.startsWith(shape))) return true;
  return _isCredentialName(name)
    && TOKEN_VALUE.test(value)
    && /[A-Za-z]/.test(value)
    && /[0-9]/.test(value)
    && !UUID_VALUE.test(value);
}

/** [server key | null, entry name, value] */
type CredentialEntry = [string | null, string, string];

const YAML_PAIR = `['"]?([A-Za-z_][A-Za-z0-9_]*)['"]?\\s*:\\s*("(?:[^"\\\\]|\\\\.)*"|'[^']*'|\\$\\{[^}]*\\}|[^,}#]*)`;


const YAML_ESCAPES = new Map<string, string>([
  ['0', String.fromCharCode(0)],
  ['a', String.fromCharCode(7)],
  ['b', String.fromCharCode(8)],
  ['t', '\t'],
  ['n', '\n'],
  ['v', String.fromCharCode(11)],
  ['f', String.fromCharCode(12)],
  ['r', '\r'],
  ['e', String.fromCharCode(27)],
  [' ', ' '],
  ['"', '"'],
  ['/', '/'],
  ['\\', String.fromCharCode(92)],
  ['N', String.fromCharCode(0x85)],
  ['_', String.fromCharCode(0xa0)],
  ['L', String.fromCharCode(0x2028)],
  ['P', String.fromCharCode(0x2029)],
]);

/** Decode YAML double-quoted escapes: the checked value (and the
 * redaction-overlap comparison) must be the value YAML actually means —
 * `\x54OKEN` evaded the token-shaped detector and poisoned the overlap
 * text (CodeRabbit review r4). Unknown escapes stay raw. */
function _decodeYamlDoubleQuoted(inner: string): string {
  return inner.replace(
    /\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|[\s\S])/g,
    (m: string, g1: string) => {
      const c = g1[0];
      // Only complete hex forms decode; a lone \x/\u/\U (Windows path
      // segments) stays raw instead of parseInt('') crashing.
      if (
        (c === 'x' && g1.length === 3)
        || (c === 'u' && g1.length === 5)
        || (c === 'U' && g1.length === 9)
      ) {
        // A complete but out-of-range form (\U12345678) stays raw:
        // fromCodePoint would throw RangeError and abort the whole run
        // (CodeRabbit review, 2026-12-07).
        const cp = parseInt(g1.slice(1), 16);
        return cp <= 0x10ffff ? String.fromCodePoint(cp) : m;
      }
      return YAML_ESCAPES.get(c) ?? m;
    },
  );
}

function _yamlScalar(raw: string): string {
  const text = raw.trim();
  const quoted = text.length >= 2 && (text[0] === '"' || text[0] === "'")
    && text[text.length - 1] === text[0];
  if (!quoted) return text;
  const inner = text.slice(1, -1);
  if (text[0] === "'") return inner.replace(/''/g, "'");
  return _decodeYamlDoubleQuoted(inner);
}

function _flowPairs(text: string): [string, string][] {
  return [...text.matchAll(new RegExp(`[{,]\\s*${YAML_PAIR}`, 'g'))]
    .map((m) => [m[1], m[2]]);
}

/** One server's `env:` mapping, block or flow style. */
function _yamlEnv(body: string[]): Map<string, string> {
  const found = new Map<string, string>();
  let envIndent: number | null = null;
  for (const line of body) {
    const stripped = line.trim();
    if (!stripped || stripped.startsWith('#')) continue;
    const indent = line.length - line.replace(/^ +/, '').length;
    if (envIndent === null) {
      const m = /^env:\s*(.*)$/.exec(stripped);
      if (m) {
        envIndent = indent;
        const flow = m[1].trim();
        if (flow.startsWith('{')) {
          for (const [n, v] of _flowPairs(flow)) found.set(n, _yamlScalar(v));
          return found;
        }
      }
      continue;
    }
    if (indent <= envIndent) break;
    const m = new RegExp(`^${YAML_PAIR}`).exec(stripped);
    if (m) found.set(m[1], _yamlScalar(m[2]));
  }
  return found;
}

/** Every mcp_servers.*.env entry, plus every other scalar whose key name
 * carries a credential word. String scan, same as the Hermes port. */
function _yamlCredentialEntries(text: string): CredentialEntry[] {
  const servers = new Map<string, string[]>();
  const others: CredentialEntry[] = [];
  let inSection = false;
  let serverIndent: number | null = null;
  let server: string | null = null;
  for (const line of text.split(/\r?\n/)) {
    const stripped = line.trim();
    if (!stripped || stripped.startsWith('#')) continue;
    const indent = line.length - line.replace(/^ +/, '').length;
    if (indent === 0) {
      inSection = /^mcp_servers:\s*(#.*)?$/.test(stripped);
      serverIndent = null;
      server = null;
    } else if (inSection) {
      serverIndent ??= indent;
      if (indent <= serverIndent) {
        const m = /^['"]?([A-Za-z0-9_.-]+)['"]?\s*:\s*(.*)$/.exec(stripped);
        server = m ? m[1] : null;
        if (m) {
          const flowEnv = /\benv:\s*\{.*/.exec(m[2]);
          servers.set(m[1], flowEnv ? [flowEnv[0]] : []);
        }
      } else if (server) {
        servers.get(server)?.push(line);
      }
    }
    const pairs = _flowPairs(stripped);
    const m = /^(?:-\s+)?['"]?([A-Za-z0-9_.-]+)['"]?\s*:\s+("(?:[^"\\]|\\.)*"|'[^']*'|.*?)(?:\s+#.*)?$/
      .exec(stripped);
    if (m) pairs.push([m[1], m[2]]);
    for (const [name, value] of pairs) {
      if (_isCredentialName(name)) others.push([server, name, _yamlScalar(value)]);
    }
  }
  const entries: CredentialEntry[] = [];
  for (const [key, body] of servers) {
    for (const [name, value] of _yamlEnv(body)) entries.push([key, name, value]);
  }
  return entries.concat(others, _blockScalarPairs(text));
}

/** [null, name, value] for credential-named YAML block scalars.
 * CodeRabbit review r3: `api_key: |-` keeps the literal on the following
 * more-indented lines; the single-line pair scan only sees the indicator
 * and reports the config clean. The block text is used only for the
 * credential-value shape test, never printed. */
function _blockScalarPairs(text: string): CredentialEntry[] {
  const lines = text.split(/\r?\n/);
  const pairs: CredentialEntry[] = [];
  let i = 0;
  while (i < lines.length) {
    const stripped = lines[i].trim();
    const m =
      stripped && !stripped.startsWith('#')
        ? /^(?:-\s+)?['"]?([A-Za-z0-9_.-]+)['"]?\s*:\s*([|>][0-9+\-]*)\s*(?:#.*)?$/.exec(
            stripped,
          )
        : null;
    if (m) {
      const keyIndent = lines[i].length - lines[i].replace(/^ +/, '').length;
      const parts: string[] = [];
      let j = i + 1;
      while (j < lines.length) {
        const nxt = lines[j];
        if (!nxt.trim()) {
          j++;
          continue;
        }
        if (nxt.length - nxt.replace(/^ +/, '').length <= keyIndent) break;
        parts.push(nxt.trim());
        j++;
      }
      const blockText = parts.join('\n');
      if (_isLiteralCredential(m[1], blockText)) {
        // Credential-like name, or a known-prefix value under any
        // name (CodeRabbit review r4).
        pairs.push([null, m[1], blockText]);
      }
      i = j;
      continue;
    }
    i++;
  }
  return pairs;
}

/** No literal credential sits in the Hermes config. WARN-only, read-only.
 * Output names only the config path, server key and entry name: never any
 * part of a value, nor its length. */
// True if any 4-character window of the value appears in text. Printing
// text next to a suspected secret would emit part of it (Opus delta
// review r3 MAJOR 1); values shorter than 4 characters fall back to
// substring matching.
function _textOverlapsValue(text: string, value: string): boolean {
  const low = value.toLowerCase();
  if (low.length < 4) return text.toLowerCase().includes(low);
  for (let i = 0; i <= low.length - 4; i++) {
    if (text.toLowerCase().includes(low.slice(i, i + 4))) return true;
  }
  return false;
}

// Output label for one found entry that leaks no part of the value: the
// env name and the server key are withheld when either overlaps a
// 4-character window of the value (Opus delta review r3 MAJOR 1;
// CodeRabbit review r2 covered the whole-name case).
/** True if text overlaps ANY detected value (CodeRabbit review r4 MAJOR 1:
 * one entry's name can embed a window of another entry's secret). */
function _overlapsAny(text: string, values: string[]): boolean {
  return values.some((v) => _textOverlapsValue(text, v));
}

function _credentialLabel(
  entry: string,
  value: string,
  server: string | null | undefined,
  allValues: string[],
): string {
  const base = _overlapsAny(entry, allValues)
    ? 'credential-like env var (name withheld)'
    : entry;
  return server && !_overlapsAny(server, allValues)
    ? `${base} (MCP server ${server})`
    : base;
}

export function checkConfigCredentials(
  env: NodeJS.ProcessEnv = process.env,
): CheckResult {
  const name = 'config-credentials';
  const where = env.HERMES_CONFIG || expandHome('~/.hermes/config.yaml', env);
  let text: string;
  try {
    // Read directly: a stat-then-read here is a TOCTOU race (CodeQL
    // js/file-system-race); a missing/unreadable path throws and is
    // handled identically by the catch below.
    text = readFileSync(where, 'utf8');
  } catch {
    return _pass(name, `skipped: no readable config at ${where}`);
  }
  const entries = _yamlCredentialEntries(text);
  // Two passes: collect every detected value first, then build labels —
  // labels are withheld on overlap with ANY detected value (CodeRabbit
  // review r4, MAJOR 1).
  const secretValues: string[] = [];
  for (const [, entry, value] of entries) {
    if (_isLiteralCredential(entry, value)) {
      // The detected secret in a `${VAR:-default}` form is the default
      // text; withholding on the whole reference would withhold names
      // on the variable name's windows (T4 3-3 review cycle 1, MAJOR 1).
      // trim() matches the classifier, which tests the trimmed value
      // (T4 3-3 review cycle 2, MINOR 1).
      const ref = value.trim().match(CLEAN_ENV_REF);
      secretValues.push(ref && ref[2] ? ref[2] : value);
    }
  }
  const found = new Set<string>();
  for (const [server, entry, value] of entries) {
    if (_isLiteralCredential(entry, value)) {
      found.add(_credentialLabel(entry, value, server, secretValues));
    }
  }
  if (found.size === 0) return _pass(name, `no literal credentials in ${where}`);
  // The path is output too; withhold it when it overlaps a window of the
  // value (Opus delta review r3, MAJOR 1).
  const shown = secretValues.some((v) => _textOverlapsValue(where, v))
    ? '<path withheld>'
    : where;
  return _warn(
    name,
    `literal credential in ${shown}: ${[...found].join(', ')}`,
    "Move each value to Hermes's env file, reference it in the config with the "
      + '"${VAR}" placeholder form, and rotate the key, because it sat in plaintext.',
  );
}

// --------------------------------------------------------------------------
// import pre-flight
// --------------------------------------------------------------------------

export interface ImportPreflightOpts {
  sidecarPath?: string | null;
  brainPaths?: BrainPaths;
  env?: NodeJS.ProcessEnv;
}

export function checkImportPreflight(opts: ImportPreflightOpts = {}): CheckResult {
  /** (8) import pre-flight: is this brain safe for an agent to trust?
   *
   * Read-only by construction: censusSourceRefs opens the DB through a
   * read-only connection and never writes.
   */
  const env = opts.env ?? process.env;
  const paths = opts.brainPaths ?? ctEnvResolveBrainPaths(env);
  const { version: engineVersion } =
    ctPreflight.detectEngineVersion(opts.sidecarPath ?? undefined, env);
  const engineNote = engineVersion
    ? `engine core-llm-wiki ${engineVersion}`
    : 'engine version unknown';

  const census = ctPreflight.censusSourceRefs(paths.dbPath);
  if (census.error) {
    return _warn(
      'import-preflight',
      `could not census source_ref rows: ${census.error} (${engineNote})`,
      'The brain database could not be read for the pre-flight census. If '
        + 'the brain is on another volume or still being imported, re-run '
        + `once ${paths.dbPath} is in place.`,
    );
  }
  if (!census.tablePresent) {
    return _pass(
      'import-preflight',
      `no llm_wiki_entries table yet — nothing to verify (${engineNote})`,
    );
  }

  const damaged = census.damaged;
  const atRisk = census.atRisk;
  const tokens = census.tokens;
  const hasEvidence = census.evidenceTablePresent;
  let shape = census.shape();
  if (!census.scoped) shape += '; UNSCOPED (no source_type column)';
  const hints = Object.entries(census.recoveryHints)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([k, v]) => `${k} ×${v}`)
    .join('; ');
  // Corpse accumulation is expected engine behavior (soft-delete with no
  // purge), so it is reported, never warned about — a permanent WARN would be
  // the same crying-wolf problem as the FAIL this change removes.
  const deadNote = census.deadRows > 0
    ? `; ${census.deadRows} soft-deleted rows excluded from this census `
      + `(${census.deadMangled} with mangled source_refs)`
    : '';

  if (damaged > 0) {
    return _fail(
      'import-preflight',
      `${damaged} of ${census.total} librarian_inferred entries have a `
        + `mangled source_ref (${shape}; ${engineNote})`
        + (hints ? ` [recovery: ${hints}]` : ''),
      "These rows lost their evidence JSON to the engine's setup() "
        + 'back-rewrite (curated-thoughts issue #186): provenance display is '
        + 'empty and proposal-based retraction cannot match them. Do not '
        + "treat this graph's provenance as trustworthy. The V18 repair "
        + 'migration in curated-thoughts PR #188 re-derives the evidence '
        + '(outbox-first, then proposal lookup) and exports before it '
        + 'mutates; run it before relying on this brain.',
    );
  }
  if (atRisk > 0) {
    return _fail(
      'import-preflight',
      `${atRisk} of ${census.total} librarian_inferred entries carry a `
        + `source_ref the engine will rewrite on next launch `
        + `(${shape}; ${engineNote})`,
      "These rows still hold structured (JSON) source_ref values, or a "
        + 'whitespace-padded ref. core-llm-wiki\'s setup() selects them via '
        + 'its five-predicate migration selector and strips them through '
        + 'normalizeSourceRef on every app launch, destroying the evidence. '
        + 'Do not open this brain with the desktop app until Curated '
        + 'Thoughts carries the PR #188 structural fix (source_ref becomes '
        + `an engine-proof token and evidence moves to ${EVIDENCE_TABLE}). `
        + `The current engine pin, ${ENGINE_PINNED_VERSION}, still mangles.`,
    );
  }
  if (tokens > 0 && hasEvidence === false) {
    return _fail(
      'import-preflight',
      `${tokens} engine-proof token refs but no ${EVIDENCE_TABLE} `
        + `table (${shape}; ${engineNote})`,
      'This brain was written by a post-fix Curated Thoughts, but the '
        + `CT-owned ${EVIDENCE_TABLE} table did not travel with it. The wiki `
        + 'entries survived; their provenance did not. PR #188 §2.5.5 '
        + 'defines a supported export as brain-complete — entries, '
        + `evidence, chunks and proposals together. Re-export including `
        + `${EVIDENCE_TABLE}; an export copying only llm_wiki_entries `
        + 'silently drops every evidence link.',
    );
  }
  if (census.missingEvidenceRows > 0) {
    return _warn(
      'import-preflight',
      `${census.missingEvidenceRows} of ${tokens} token entries have no `
        + `${EVIDENCE_TABLE} row (${shape}; ${engineNote})` + deadNote,
      'Per PR #188 §2.3 these entries are treated as still-grounded and '
        + 'are never auto-purged, so nothing is being deleted — but their '
        + 'provenance cannot be displayed and retraction cannot resolve '
        + 'them. Most often a partial export or an interrupted import. '
        + 'Re-export brain-complete (§2.5.5) to restore the links.',
    );
  }
  let detail = `${census.total} librarian_inferred entries, all source_refs `
    + `engine-proof (${shape}; ${engineNote})`;
  if (census.unanchoredRows > 0) {
    detail += `; ${census.unanchoredRows} unanchored evidence rows `
      + '(expected under PR #188 §2.4 Phase 1 write-with-flag)';
  }
  detail += deadNote;
  return _pass('import-preflight', detail);
}

// --------------------------------------------------------------------------
// version compat
// --------------------------------------------------------------------------

export interface VersionCompatOpts {
  toolCount?: number | null;
  env?: NodeJS.ProcessEnv;
}

/** Best-effort platform-specific sidecar version discovery. Synchronous. */
function _discoverSidecarVersion(
  path: string | null,
  env: NodeJS.ProcessEnv,
): { version: [number, number, number] | null; source: string | null } {
  // dpkg is a Linux-only convenience; its absence is not a problem.
  let dpkgRes: ReturnType<typeof spawnSync>;
  try {
    dpkgRes = spawnSync(
      'dpkg-query',
      ['-W', '-f=${Version}', 'curated-thoughts'],
      { env: { ...process.env, ...env }, stdio: ['ignore', 'pipe', 'ignore'], encoding: 'utf8', timeout: 5000 },
    );
  } catch {
    dpkgRes = undefined as unknown as ReturnType<typeof spawnSync>;
  }
  if (dpkgRes && dpkgRes.status === 0 && typeof dpkgRes.stdout === 'string' && dpkgRes.stdout.trim()) {
    const version = parseVersion(dpkgRes.stdout);
    if (version) {
      return {
        version,
        source: `dpkg curated-thoughts ${dpkgRes.stdout.trim()}`,
      };
    }
  }

  // Fallback: ask the binary itself, if it's executable. Some sidecar builds
  // expose a `--version` flag; others print nothing. Best-effort.
  if (path && existsSync(path)) {
    let res: ReturnType<typeof spawnSync>;
    try {
      res = spawnSync(path, ['--version'], {
        env: { ...process.env, ...env },
        stdio: ['ignore', 'pipe', 'pipe'],
        encoding: 'utf8',
        timeout: 5000,
      });
    } catch {
      res = undefined as unknown as ReturnType<typeof spawnSync>;
    }
    if (res && res.status === 0 && typeof res.stdout === 'string' && res.stdout.trim()) {
      const version = parseVersion(res.stdout);
      if (version) {
        return {
          version,
          source: `${path} --version: ${res.stdout.trim()}`,
        };
      }
    }
  }

  return { version: null, source: null };
}

export function checkVersionCompat(
  path: string | null,
  opts: VersionCompatOpts = {},
): CheckResult {
  /** (9) sidecar version — corroborating metadata, not the tier authority. */
  const observed = opts.toolCount !== undefined && opts.toolCount !== null;
  const observedTier = observed ? tierForToolCount(opts.toolCount!) : null;
  const observedDesc: string | undefined = observedTier
    ? observedTier
    : (observed
      ? `below-tier (${opts.toolCount} tools)`
      : undefined);

  const env = opts.env ?? process.env;
  const { version, source } = _discoverSidecarVersion(path, env);

  if (version === null && observedTier) {
    return _pass(
      'version-compat',
      `sidecar release version not discoverable on this platform; tier `
        + `${observedTier} determined from the live tool count`,
    );
  }
  if (version === null && observed) {
    return _pass(
      'version-compat',
      `sidecar release version not discoverable on this platform; the live `
        + `surface exposed ${opts.toolCount} tools — see the sidecar-mcp check `
        + 'for that verdict',
    );
  }
  if (version === null) {
    return _pass(
      'version-compat',
      'sidecar release version not discoverable and no tool count available; '
        + 'see the sidecar-mcp check for the capability tier',
    );
  }

  const tier = tierFor(version);
  const vtxt = `${version[0]}.${version[1]}.${version[2]}`;
  if (tier === null) {
    return _warn(
      'version-compat',
      `sidecar version ${vtxt} (${source}) is outside every tier in `
        + 'shared/compat.yaml',
      'The installed Curated Thoughts predates 2.4 (or is a pre-release). '
        + 'Upgrade to the latest release; tiers are v2.4-read (>=2.4,<2.5, '
        + `${READ_TIER_TOOLS} tools) and v2.5-full (>=2.5, `
        + `${FULL_TIER_TOOLS} tools).`,
    );
  }
  const [name, lo, hi, tools, wp] = tier;
  const rng = `>=${lo[0]}.${lo[1]}` + (hi ? `,<${hi[0]}.${hi[1]}` : '');
  if (observed && observedTier !== name) {
    return _warn(
      'version-compat',
      `version ${vtxt} (${source}) implies tier ${name}, but the live `
        + `sidecar exposed a ${observedDesc ?? 'unknown'} tool surface`,
      'The installed package and the running sidecar disagree. A stale '
        + 'sidecar process may still be serving an older binary: kill all '
        + `${SIDECAR_NAME} processes so the next MCP call respawns the `
        + 'upgraded one, then re-run this doctor.',
    );
  }
  return _pass(
    'version-compat',
    `sidecar ${vtxt} (${source}) → tier ${name} (${rng}, ${tools} tools, `
      + `write path ${wp})`,
  );
}

// --------------------------------------------------------------------------
// runner
// --------------------------------------------------------------------------

export interface RunChecksOpts {
  timeout?: number;
  env?: NodeJS.ProcessEnv;
}

/** Run all 9 checks in order. Returns a list of CheckResult. */
export function runChecks(
  opts: RunChecksOpts = {},
): CheckResult[] {
  const env = opts.env ?? process.env;
  const found = findSidecar(env);
  const sidecarPath = found?.path ?? null;
  const brainPaths = ctEnvResolveBrainPaths(env);

  const probe = probeSidecar(sidecarPath, opts.timeout, env, brainPaths);

  const results: CheckResult[] = [
    checkSidecarBinary(found, env),
    checkSidecarIdentity(sidecarPath, found?.resolved ?? null),
    probe.result,
    checkBrainDir(brainPaths, env),
    checkVault(brainPaths, env),
    checkEmbedding(brainPaths, env),
    checkDshRegistration(env),
    checkConfigCredentials(env),
    checkImportPreflight({ sidecarPath, brainPaths, env }),
    checkVersionCompat(sidecarPath, { toolCount: probe.toolCount, env }),
  ];
  return results;
}

export function exitCodeFor(results: CheckResult[]): number {
  /** 0 = all PASS, 1 = any FAIL, 2 = no FAIL but at least one WARN. */
  if (results.some((r) => r.status === FAIL)) return 1;
  if (results.some((r) => r.status === WARN)) return 2;
  return 0;
}

export function formatText(results: CheckResult[]): string {
  const lines: string[] = [];
  for (const r of results) {
    lines.push(`[${r.status}] ${r.name}: ${r.detail}`);
    if (r.hint) lines.push(`       fix: ${r.hint}`);
  }
  const nFail = results.filter((r) => r.status === FAIL).length;
  const nWarn = results.filter((r) => r.status === WARN).length;
  const nPass = results.length - nFail - nWarn;
  lines.push(
    `\n${nFail} FAIL, ${nWarn} WARN, ${nPass} PASS — exit ${exitCodeFor(results)}`,
  );
  return lines.join('\n');
}

export interface CmdCheckOpts {
  json?: boolean;
  timeout?: number;
  env?: NodeJS.ProcessEnv;
}

export function cmdCheck(opts: CmdCheckOpts = {}): number {
  /** CLI entry: `ct_doctor.js check [--json]`. Exit code 0/1/2. */
  const results = runChecks({ timeout: opts.timeout, env: opts.env });
  if (opts.json) {
    const summary = {
      exit_code: exitCodeFor(results),
      checks: results.map((r) => ({
        name: r.name,
        status: r.status,
        detail: r.detail,
        hint: r.hint ?? '',
      })),
    };
    process.stdout.write(JSON.stringify(summary, null, 2) + '\n');
  } else {
    process.stdout.write(formatText(results) + '\n');
  }
  return exitCodeFor(results);
}

// --------------------------------------------------------------------------
// CLI main
// --------------------------------------------------------------------------

function _printHelp(): void {
  process.stdout.write(
    `ct_doctor.ts — Curated Thoughts DeepSeek Harness plugin doctor (read-only).\n`
      + '\nUsage:\n'
      + '  ct_doctor.ts check [--json]   Run all checks; machine-readable with --json.\n',
  );
}

function main(argv: string[] = process.argv.slice(2)): number {
  const json = argv.includes('--json');
  const command = argv.find((a) => !a.startsWith('--')) ?? '';
  if (command === 'check') {
    return cmdCheck({ json });
  }
  if (command === '' || argv.includes('--help') || argv.includes('-h')) {
    _printHelp();
    return 0;
  }
  _printHelp();
  return 0;
}

// Detect direct execution. `pathToFileURL` is the canonical "is this me?"
// check under NodeNext ESM.
if (
  typeof process !== 'undefined' &&
  process.argv[1] &&
  import.meta.url === pathToFileURL(process.argv[1]).href
) {
  try {
    process.exit(main());
  } catch (e) {
    process.stderr.write(`ct_doctor: ${(e as Error).message}\n`);
    process.exit(1);
  }
}
