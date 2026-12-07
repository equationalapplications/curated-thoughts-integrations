/**
 * ct_doctor.ts — install/health doctor for the Curated Thoughts OpenCode
 * plugin.
 *
 * 1:1 port of integrations/hermes/scripts/ct_doctor.py. The 9 checks run in
 * the same order and the exit codes (0/1/2) match. Differences from Hermes:
 *
 *   - Sidecar identity uses the shared ct_env.ts helpers (Task 2).
 *   - opencode-registration reads the GLOBAL `opencode.json[c]` with a
 *     JSONC-tolerant parse for the `mcp["curated-thoughts"]`
 *     entry, plus two independent pieces of local evidence: the loader file
 *     `~/.config/opencode/plugins/curated-thoughts.js` AND the payload it
 *     names, and the five skill directories under
 *     `~/.config/opencode/skills/`. The doctor reads the global config ONLY:
 *     OpenCode merges remote, project, `.opencode/`, OPENCODE_CONFIG,
 *     OPENCODE_CONFIG_CONTENT and managed sources it cannot see, so a
 *     missing entry is UNKNOWN with the scope stated — never a confident
 *     FAIL — and the doctor never boots OpenCode to find out (spec §6,
 *     §11).
 *
 *   - Engine version + source-ref census come from ct_preflight.ts (Task 5).
 *
 * Read-only diagnostic. NEVER writes to the vault, the brain, or any config
 * file. Every check resolves to PASS / WARN / FAIL with an actionable fix
 * hint.
 *
 * Exit codes: 0 = all PASS, 1 = any FAIL, 2 = no FAIL but at least one WARN.
 *
 * Spec: docs/superpowers/specs/2026-09-17-opencode-integration-design.md §6.
 * Tier matrix: shared/compat.yaml (consumed via _compat_generated.ts, which
 * `tools/ct_ci.py generate` emits and CI byte-compares).
 * Environment contract: scripts/ct_env.ts.
 * Import pre-flight: scripts/ct_preflight.ts.
 */

import { accessSync, constants as fsConstants, existsSync, lstatSync, readFileSync, realpathSync, statSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { spawnSync } from 'node:child_process';

import {
  ENV_BRAIN_DIR,
  SIDECAR_NAME,
  findSidecar as ctEnvFindSidecar,
  installKind as ctEnvInstallKind,
  loaderTarget,
  looksLikeDevBuild as ctEnvLooksLikeDevBuild,
  readBrainConfig as ctEnvReadBrainConfig,
  resolveBrainPaths as ctEnvResolveBrainPaths,
  resolveVaultPath as ctEnvResolveVaultPath,
  sidecarCandidates as ctEnvSidecarCandidates,
  xdgDir,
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
export const UNKNOWN = 'UNKNOWN';

export type Status = typeof PASS | typeof WARN | typeof FAIL | typeof UNKNOWN;

export interface CheckResult {
  name: string;
  status: Status;
  detail: string;
  hint?: string;
}

// OpenCode registration paths (registration.ts is the binding source; the
// doctor re-derives them from the environment the same way so it can run
// standalone from lib/scripts without importing the installer).
const MCP_NAME = 'curated-thoughts';
const LOADER_FILENAME = 'curated-thoughts.js';
const SKILL_NAMES: readonly string[] = [
  'curated-thoughts-usage',
  'curated-thoughts-ops',
  'curated-thoughts-sidecar',
  'curated-thoughts-areas',
  'curated-thoughts-executive',
];
// The mcp entry shape the installer writes (registration.ts's McpEntry).
const EXPECTED_MCP_TYPE = 'local';
const EXPECTED_MCP_COMMAND: readonly string[] = ['curated-thoughts-mcp', '--mcp'];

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

function _readTextFile(path: string, limit = 256 * 1024): string | null {
  /** Read up to `limit` bytes of a text file; return null on OSError. */
  try {
    return readFileSync(path, { encoding: 'utf8' }).slice(0, limit);
  } catch {
    return null;
  }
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
  const searched = ctEnvSidecarCandidates(process.platform, env).join(', ');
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
// opencode registration
// --------------------------------------------------------------------------

/** The global config file the doctor reads: opencode.jsonc if present,
 * else opencode.json. Mirrors registration.ts's resolvePaths destination
 * rule (OpenCode merges opencode.jsonc last, so it wins), including its use
 * of lstat: a dangling opencode.jsonc symlink still selects .jsonc, so the
 * doctor reports on the same file the installer would refuse to edit. */
export function opencodeConfigPath(env: NodeJS.ProcessEnv = process.env): string {
  const home = env.HOME || env.USERPROFILE || homedir();
  const configDir = join(xdgDir(env.XDG_CONFIG_HOME, join(home, '.config')), 'opencode');
  const hasJsonc = (() => {
    try {
      lstatSync(join(configDir, 'opencode.jsonc'));
      return true;
    } catch {
      return false;
    }
  })();
  return join(configDir, hasJsonc ? 'opencode.jsonc' : 'opencode.json');
}

/** Parse the global config. Returns (root|null, error|null). JSONC-tolerant:
 * OpenCode's config is JSONC (comments and trailing commas are legal), and a
 * strict JSON.parse would false-FAIL a perfectly healthy config.
 *
 * The tolerance is a small state-machine sanitizer rather than the
 * jsonc-parser dependency: `lib/scripts/ct_doctor.js` must run from the
 * release tarball with no node_modules (spec §2 — the doctor's only
 * permitted third-party module is better-sqlite3, lazily required by the
 * pre-flight). Strings, escapes, line/block comments and trailing commas
 * are handled explicitly; anything else JSON.parse rejects for us.
 */
function _parseJsonc(text: string): unknown {
  // Pass 1: strip comments outside strings, compacting to nothing so
  // JSON.parse never sees them. Positions outside comments are preserved
  // byte-for-byte.
  let out = '';
  let i = 0;
  const n = text.length;
  while (i < n) {
    const c = text[i]!;
    if (c === '"') {
      // Copy the string verbatim, honouring escapes.
      out += c;
      i += 1;
      while (i < n) {
        const s = text[i]!;
        out += s;
        i += 1;
        if (s === '\\') {
          if (i < n) {
            out += text[i]!;
            i += 1;
          }
          continue;
        }
        if (s === '"') break;
      }
      continue;
    }
    if (c === '/' && text[i + 1] === '/') {
      while (i < n && text[i] !== '\n') i += 1;
      continue;
    }
    if (c === '/' && text[i + 1] === '*') {
      i += 2;
      while (i < n && !(text[i] === '*' && text[i + 1] === '/')) i += 1;
      i += 2;
      continue;
    }
    out += c;
    i += 1;
  }
  // Pass 2: drop trailing commas (a comma followed only by whitespace and
  // the matching closer). Nested shapes are handled in one pass because the
  // regex only fires when the very next token is a closer.
  out = out.replace(/,(\s*[}\]])/g, '$1');
  return JSON.parse(out);
}

/** Parse the global config from text. */
function _parseGlobalConfigText(
  text: string,
): { root: Record<string, unknown> | null; error: string | null } {
  let root: unknown;
  try {
    root = _parseJsonc(text);
  } catch (e) {
    return { root: null, error: `could not parse (${(e as Error).message.slice(0, 80)})` };
  }
  if (root === null || typeof root !== 'object' || Array.isArray(root)) {
    return { root: null, error: 'top level is not a JSON object' };
  }
  return { root: root as Record<string, unknown>, error: null };
}

function _isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v);
}

/** (7) OpenCode registration — three independent pieces of evidence, none
 * implying another (spec §6 check 7):
 *   a. `mcp["curated-thoughts"]` in the global opencode.json[c];
 *   b. the loader file present AND the payload it names readable — local,
 *      unambiguous evidence, so a loader pointing at a missing payload is
 *      FAIL with a reinstall hint, exempt from the scope caveat below;
 *   c. the five skill directories under the global skills path.
 *
 * Scope statement, printed with the result: the doctor reads the GLOBAL
 * config only. OpenCode also merges remote, project, `.opencode/`,
 * OPENCODE_CONFIG, OPENCODE_CONFIG_CONTENT and managed sources it cannot
 * see, so a missing mcp entry is UNKNOWN — never FAIL — and the doctor
 * never boots OpenCode to find out (spec §11).
 */
export function checkOpencodeRegistration(
  env: NodeJS.ProcessEnv = process.env,
): CheckResult {
  const home = env.HOME || env.USERPROFILE || homedir();
  const configDir = join(xdgDir(env.XDG_CONFIG_HOME, join(home, '.config')), 'opencode');
  const pluginsDir = join(configDir, 'plugins');
  const skillsDir = join(configDir, 'skills');
  const configPath = opencodeConfigPath(env);

  const hints: string[] = [];

  // --- (a) mcp entry in the global config (UNKNOWN-capable) ---------------
  let mcpVerdict = 'present';
  let mcpDetail: string | null = null;
  const st = (() => { try { return lstatSync(configPath); } catch { return null; } })();
  if (st === null) {
    mcpVerdict = 'not found';
  } else if (!st.isFile()) {
    mcpVerdict = 'unreadable';
    mcpDetail = `${configPath} exists but is not a regular file`;
  } else {
    let text: string | null = null;
    try {
      text = readFileSync(configPath, { encoding: 'utf8' });
    } catch {
      text = null;
    }
    if (text === null) {
      mcpVerdict = 'unreadable';
      mcpDetail = `${configPath} could not be read`;
    } else {
      const { root, error } = _parseGlobalConfigText(text);
      if (root === null) {
        mcpVerdict = 'unreadable';
        mcpDetail = `${configPath} could not be parsed: ${error}`;
      } else {
        const mcp = root['mcp'];
        if (mcp !== undefined && !_isPlainObject(mcp)) {
          mcpVerdict = 'wrong shape';
          mcpDetail = `"mcp" is not an object in ${configPath}`;
        } else {
          const entry = mcp?.[MCP_NAME];
          if (entry === undefined) {
            mcpVerdict = 'not found';
          } else if (!_isPlainObject(entry)) {
            mcpVerdict = 'unreadable: the mcp entry is not an object';
          } else {
          const type = entry['type'];
          const command = entry['command'];
          const shapeOk =
            (type === undefined || type === EXPECTED_MCP_TYPE) &&
            // The whole command, as the installer writes it: without `--mcp`
            // the sidecar binary starts the desktop app instead of the server.
            Array.isArray(command) &&
            command.length === EXPECTED_MCP_COMMAND.length &&
            command.every((v, i) => v === EXPECTED_MCP_COMMAND[i]);
          if (entry['enabled'] === false) {
            // Explicit disablement is preserved by the installer (§7); the
            // doctor reports the state rather than calling it broken.
            mcpVerdict = 'disabled';
          } else if (!shapeOk) {
            mcpVerdict = 'wrong shape';
          }
          }
        }
      }
    }
  }

  // --- (b) loader file + payload (local evidence, FAIL-capable) -----------
  const loaderPath = join(pluginsDir, LOADER_FILENAME);
  let loaderVerdict = 'missing';
  let loaderDetail = '';
  const lst = (() => { try { return lstatSync(loaderPath); } catch { return null; } })();
  if (lst !== null && !lst.isFile()) {
    loaderVerdict = 'unreadable';
    loaderDetail = `${loaderPath} exists but is not a regular file`;
  } else if (lst !== null) {
    let contents: string | null = null;
    try {
      contents = readFileSync(loaderPath, { encoding: 'utf8' });
    } catch {
      contents = null;
    }
    if (contents === null) {
      loaderVerdict = 'unreadable';
      loaderDetail = `${loaderPath} could not be read`;
    } else {
      const target = loaderTarget(contents);
      if (target === null) {
        loaderVerdict = 'unrecognized';
        loaderDetail = `${loaderPath} does not re-export CuratedThoughts from a file: URL — it may belong to another install`;
      } else {
        // The loader re-exports from the payload ENTRY file
        // (<payloadDir>/lib/src/index.js) directly — the file: URL names the
        // entry, so payload presence is the entry's presence.
        if (!existsSync(target)) {
          loaderVerdict = 'payload-missing';
          loaderDetail = `${loaderPath} points at ${target}, which is missing`;
          hints.push(
            `Re-install: run scripts/install.sh from the release tarball to restore the payload it belongs to, or remove ${loaderPath} if OpenCode is no longer used with Curated Thoughts.`,
          );
        } else {
          loaderVerdict = 'present';
        }
      }
    }
  }

  // --- (c) the five skill directories ------------------------------------
  const missingSkills = SKILL_NAMES.filter((n) => {
    try {
      // true = MISSING (kept by filter); a nonexistent file throws. OpenCode
      // loads a skill from its SKILL.md, so an empty directory is missing.
      return !statSync(join(skillsDir, n, 'SKILL.md')).isFile();
    } catch {
      return true;
    }
  });
  const skillsPresent = missingSkills.length === 0;

  // --- combine -------------------------------------------------------------
  const scope =
    'The doctor reads the global config only; OpenCode also merges project, '
    + '`.opencode/`, OPENCODE_CONFIG, OPENCODE_CONFIG_CONTENT, remote and '
    + 'managed config it cannot see.';

  // Loader problems are local, unambiguous evidence and FAIL regardless of
  // the mcp verdict — a loader pointing at a missing payload specifically
  // gets the reinstall hint (spec §6 check 7b). Missing skills stay below:
  // they never FAIL, they downgrade the verdict to WARN with the reinstall
  // hint (the spec reserves FAIL for the loader payload and unreadable
  // config cases).
  const localFails: string[] = [];
  if (loaderVerdict === 'payload-missing') {
    localFails.push(`loader file points at a missing payload: ${loaderDetail}`);
  } else if (loaderVerdict === 'unreadable') {
    localFails.push(`loader file unreadable: ${loaderDetail}`);
  }

  const reinstallHint =
    'Re-run the install to repair it: download the opencode-v<version> release '
    + 'tarball, unpack, run scripts/install.sh to preview, then '
    + 'CT_INSTALL_EDIT=1 scripts/install.sh to apply.';

  if (mcpVerdict === 'unreadable') {
    // Every 'unreadable' verdict is a whole-file problem (not a regular file,
    // unreadable, or not valid JSONC); a malformed entry is reported below.
    return _fail(
      'opencode-registration',
      mcpDetail! + (localFails.length > 0 ? `; ${localFails.join('; ')}` : ''),
      `Repair or remove ${configPath} (it must be a readable file of valid JSONC), then re-run this doctor. ${scope}`,
    );
  }
  if (mcpVerdict === 'wrong shape') {
    return _fail(
      'opencode-registration',
      `mcp["${MCP_NAME}"] in ${configPath} has an unexpected shape `
        + `(expected type "${EXPECTED_MCP_TYPE}", command ${JSON.stringify(EXPECTED_MCP_COMMAND)})`
        + (localFails.length > 0 ? `; ${localFails.join('; ')}` : ''),
      `Fix the entry to { "type": "${EXPECTED_MCP_TYPE}", "command": [${EXPECTED_MCP_COMMAND.map((c) => JSON.stringify(c)).join(', ')}], "enabled": true }, or re-run the installer. ${scope}`,
    );
  }

  // From here on the loader is present, unrecognized or absent — never a
  // local FAIL, which returns here whatever the mcp verdict.
  if (localFails.length > 0) {
    return _fail(
      'opencode-registration',
      localFails.join('; '),
      hints.length > 0 ? hints.join(' ') : reinstallHint,
    );
  }

  if (mcpVerdict === 'not found') {
    return {
      name: 'opencode-registration',
      status: UNKNOWN,
      detail: `mcp["${MCP_NAME}"] not found in ${configPath}; OpenCode also merges `
        + 'project and managed config the doctor cannot see'
        + (loaderVerdict === 'present' ? `; loader file present at ${loaderPath}` : '')
        + (skillsPresent
          ? `; all five skills present under ${skillsDir}`
          : `; skills missing under ${skillsDir}: ${missingSkills.join(', ')}`),
      hint: `Re-run install.sh (preview) and apply with CT_INSTALL_EDIT=1 to add the entry, or merge it manually. ${scope}`,
    };
  }
  if (mcpVerdict === 'disabled') {
    return _warn(
      'opencode-registration',
      `mcp["${MCP_NAME}"] in ${configPath} is explicitly disabled`
        + (loaderVerdict === 'present' ? '; loader file present' : '')
        + (skillsPresent
          ? '; all five skills present'
          : `; skills missing under ${skillsDir}: ${missingSkills.join(', ')}`),
      'Set "enabled": true on the entry if you want Curated Thoughts active in OpenCode.'
        + (skillsPresent ? '' : ` ${reinstallHint}`),
    );
  }
  if (mcpVerdict !== 'present') {
    // 'unreadable' entry-object variants reachable through odd shapes.
    return _fail(
      'opencode-registration',
      `mcp["${MCP_NAME}"] in ${configPath}: ${mcpVerdict}`,
      `Fix the entry, or re-run the installer. ${scope}`,
    );
  }

  // Everything green — say what was actually verified, piece by piece.
  const loaderNote =
    loaderVerdict === 'present'
      ? `loader file ${loaderPath} present and its payload readable`
      : loaderVerdict === 'unrecognized'
        ? `${loaderDetail} (the mcp entry is what mounts the server)`
        : `loader file absent from ${pluginsDir} (the mcp entry is what mounts the server)`;
  const skillsNote = skillsPresent
    ? `all five skills present under ${skillsDir}`
    : `skills missing under ${skillsDir}: ${missingSkills.join(', ')}`;
  if (!skillsPresent) {
    return _warn(
      'opencode-registration',
      `mcp["${MCP_NAME}"] present in ${configPath} with the expected shape; ${loaderNote}; ${skillsNote}`,
      reinstallHint,
    );
  }
  if (loaderVerdict !== 'present') {
    return _warn(
      'opencode-registration',
      `mcp["${MCP_NAME}"] present in ${configPath} with the expected shape; ${loaderNote}; ${skillsNote}`,
      loaderVerdict === 'unrecognized' ? `${loaderDetail}. ${reinstallHint}` : reinstallHint,
    );
  }
  return _pass(
    'opencode-registration',
    `mcp["${MCP_NAME}"] present in ${configPath} with the expected shape; ${loaderNote}; ${skillsNote}`,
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
// `{env:VAR}` (brace form, no `$`) is OpenCode's native env-reference
// form — accepted as clean, and the remediation hint names it (spec,
// "Implementation departures recorded").
const CLEAN_ENV_REF = /^(?:\$\{(?:env[.:])?|\{env:)\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?::-([^}]*))?\}$/;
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
  if (CREDENTIAL_SHAPES.some((shape) => value.startsWith(shape))) return true;
  return _isCredentialName(name)
    && TOKEN_VALUE.test(value)
    && /[A-Za-z]/.test(value)
    && /[0-9]/.test(value)
    && !UUID_VALUE.test(value);
}

/** No literal credential sits in the global opencode.json[c] MCP env blocks.
 * WARN-only, read-only. Output names only the config path, server key and
 * entry name: never any part of a value, nor its length. */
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
  const where = opencodeConfigPath(env);
  // OpenCode deep-merges the global opencode.json and opencode.jsonc, the
  // .jsonc taking precedence: a key present only in one file stays active.
  // Evaluate each env key by its effective merged value (CodeRabbit
  // review r2); the check reads both files, each optional.
  const configDir = dirname(where);
  const lowFirst = [
    join(configDir, 'opencode.json'),
    join(configDir, 'opencode.jsonc'),
  ];
  let effective: Record<string, unknown> = {};
  const readable: string[] = [];
  for (const f of lowFirst) {
    let root: Record<string, unknown> | null = null;
    try {
      // Read directly: a stat-then-read here is a TOCTOU race (CodeQL
      // js/file-system-race); a missing/unreadable path throws and leaves
      // root null, exactly like the not-a-file case did.
      root = _parseGlobalConfigText(readFileSync(f, 'utf8')).root;
    } catch {
      root = null;
    }
    if (root === null) continue;
    readable.push(f);
    const row = (_isPlainObject(root.mcp) ? root.mcp : {})[MCP_NAME];
    const vars = _isPlainObject(row) ? row.environment : undefined;
    if (_isPlainObject(vars)) effective = { ...effective, ...vars };
  }
  if (readable.length === 0) {
    return _pass(name, `skipped: no readable config at ${lowFirst.join(' or ')}`);
  }
  const found: string[] = [];
  // Two passes: collect every detected value first, then build labels —
  // labels are withheld on overlap with ANY detected value (CodeRabbit
  // review r4, MAJOR 1).
  const secretValues: string[] = [];
  const hits: string[] = [];
  for (const [entry, value] of Object.entries(effective)) {
    if (typeof value === 'string' && _isLiteralCredential(entry, value)) {
      // The detected secret in a `${VAR:-default}` form is the default
      // text; withholding on the whole reference would withhold names
      // on the variable name's windows (T4 3-3 review cycle 1, MAJOR 1).
      // trim() matches the classifier, which tests the trimmed value
      // (T4 3-3 review cycle 2, MINOR 1).
      const ref = value.trim().match(CLEAN_ENV_REF);
      secretValues.push(ref && ref[2] ? ref[2] : value);
      hits.push(entry);
    }
  }
  for (const entry of hits) {
    found.push(_credentialLabel(entry, effective[entry] as string, MCP_NAME, secretValues));
  }
  if (found.length === 0) {
    return _pass(name, `no literal credentials in ${readable.join('; ')}`);
  }
  // The path is output too; withhold it when it overlaps a window of a
  // found value (Opus delta review r3, MAJOR 1).
  const shownPaths = readable.map((f) =>
    secretValues.some((v) => _textOverlapsValue(f, v)) ? '<path withheld>' : f,
  );
  return _warn(
    name,
    `literal credential in ${shownPaths.join(' and ')}: ${found.join(', ')}`,
    'Move each value to the environment OpenCode starts from, reference it in the '
      + 'config with the "{env:VAR}" placeholder form, and rotate the key, because '
      + 'it sat in plaintext.',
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
  // dpkg is a Linux-only convenience; its absence is not a problem. Skip the
  // spawn entirely elsewhere.
  let dpkgRes: ReturnType<typeof spawnSync> | undefined;
  if (process.platform === 'linux') {
    try {
      dpkgRes = spawnSync(
        'dpkg-query',
        ['-W', '-f=${Version}', 'curated-thoughts'],
        { env: { ...process.env, ...env }, stdio: ['ignore', 'pipe', 'ignore'], encoding: 'utf8', timeout: 5000 },
      );
    } catch {
      dpkgRes = undefined;
    }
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
    checkOpencodeRegistration(env),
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
  const nUnknown = results.filter((r) => r.status === UNKNOWN).length;
  const nPass = results.length - nFail - nWarn - nUnknown;
  lines.push(
    `\n${nFail} FAIL, ${nWarn} WARN, ${nUnknown} UNKNOWN, ${nPass} PASS — exit ${exitCodeFor(results)}`,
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
    `ct_doctor.ts — Curated Thoughts OpenCode plugin doctor (read-only).\n`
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
// check under NodeNext ESM. The ESM loader realpaths the module, but argv[1]
// is the path as typed, so compare realpaths: run through a symlinked
// directory (macOS /var -> /private/var, a dotfiles-linked tree) the doctor
// would otherwise exit 0 having printed nothing.
function _isDirectRun(): boolean {
  const argv1 = typeof process !== 'undefined' ? process.argv[1] : undefined;
  if (!argv1) return false;
  let real = argv1;
  try {
    real = realpathSync(argv1);
  } catch {
    // Keep argv1 as typed.
  }
  return import.meta.url === pathToFileURL(real).href;
}

if (_isDirectRun()) {
  try {
    process.exit(main());
  } catch (e) {
    process.stderr.write(`ct_doctor: ${(e as Error).message}\n`);
    process.exit(1);
  }
}
