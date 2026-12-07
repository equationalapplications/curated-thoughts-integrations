import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { spawn, spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, writeFileSync, mkdirSync, chmodSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import Database from 'better-sqlite3';
import {
  mcpToolsList,
  runChecks,
  cmdCheck,
  checkOpenclawRegistration,
  openclawConfigPath,
  parseJson5Lenient,
  checkImportPreflight,
  checkSidecarEnv,
  checkEmbedding,
  PASS, WARN, FAIL,
  type CheckResult,
} from '../scripts/ct_doctor.js';
import { sidecarCandidates } from '../scripts/ct_env.js';

// lib/scripts/ct_doctor.js is emitted by `pnpm run build`; lib/ is
// gitignored, so a fresh clone running `pnpm test` before `pnpm run build`
// has nothing to spawn. Skip like test_build_output.ts does, rather than
// failing on an empty child stdout.
const COMPILED_DOCTOR = join(
  dirname(fileURLToPath(import.meta.url)), '..', 'lib', 'scripts', 'ct_doctor.js',
);
const built = existsSync(COMPILED_DOCTOR);

let tmpHome: string;
let originalEnv: NodeJS.ProcessEnv;

beforeEach(() => {
  tmpHome = mkdtempSync(join(tmpdir(), 'ct-doctor-'));
  originalEnv = process.env;
  process.env = { ...originalEnv };
  process.env.HOME = tmpHome;
  process.env.USERPROFILE = tmpHome;
  delete process.env.CURATED_BRAIN_DIR;
  // Inherited host settings must not leak into the checks under test.
  delete process.env.OPENCLAW_CONFIG_PATH;
  delete process.env.OPENCLAW_STATE_DIR;
  delete process.env.CT_ENGINE_PACKAGE_JSON;
  process.env.PATH = ''; // force a clean PATH so sidecar discovery is deterministic
});

afterEach(() => {
  process.env = originalEnv;
  rmSync(tmpHome, { recursive: true, force: true });
});

function names(rs: CheckResult[]) {
  return rs.map((r) => `${r.name}:${r.status}`);
}

describe('runChecks', () => {
  it('reports FAIL on a clean machine with no sidecar and no brain', () => {
    const rs = runChecks();
    // Absolute system install locations are outside PATH/HOME isolation; on a
    // machine with CT installed the sidecar is legitimately found.
    if (!sidecarCandidates().some((p) => existsSync(p))) {
      expect(names(rs)).toContain(`sidecar-binary:${FAIL}`);
    }
    expect(names(rs)).toContain(`brain-dir:${FAIL}`);
  });

  it('reports WARN when the brain directory exists but config.json is missing', () => {
    const brainDir = join(tmpHome, '.brain');
    mkdirSync(brainDir);
    process.env.CURATED_BRAIN_DIR = brainDir;
    const rs = runChecks();
    expect(names(rs).some((n) => n.startsWith('brain-dir:') && n.endsWith(':WARN'))).toBe(true);
  });
});

describe.skipIf(!built)('cmdCheck', () => {
  it('prints JSON when --json is passed', () => {
    // Capture stdout via a child process running the compiled doctor.
    // lib/scripts/ct_doctor.js is emitted by the root tsconfig.json
    // (rootDir "." compiles src/ → lib/src and scripts/ → lib/scripts).
    // Use process.execPath (absolute) instead of bare 'node' because the
    // test sets PATH='' to wipe the sidecar's PATH lookup — bare 'node'
    // would then ENOENT. Bare 'node' is what the plan's verbatim test had;
    // it failed with `spawnSync node ENOENT` so we resolve to the running
    // Node binary by absolute path. (Plan-bug pattern #5.)
    const out = spawnSync(process.execPath, [COMPILED_DOCTOR, 'check', '--json'], {
      env: { ...process.env, HOME: tmpHome, USERPROFILE: tmpHome, CURATED_BRAIN_DIR: join(tmpHome, 'brain'), PATH: '' },
      encoding: 'utf8',
    });
    const parsed = JSON.parse(out.stdout);
    expect(parsed.exit_code).toBeGreaterThanOrEqual(1);
    expect(Array.isArray(parsed.checks)).toBe(true);
  });
});

describe('checkOpenclawRegistration', () => {
  function writeConfig(text: string, dir = join(tmpHome, '.openclaw')): string {
    mkdirSync(dir, { recursive: true });
    const path = join(dir, 'openclaw.json');
    writeFileSync(path, text);
    return path;
  }

  it('fails when no config exists', () => {
    const r = checkOpenclawRegistration({ ...process.env, HOME: tmpHome });
    expect(r.status).toBe(FAIL);
    expect(r.detail).toContain('no OpenClaw config');
  });

  it('fails when the plugin entry is missing', () => {
    writeConfig('{"plugins": {"entries": {}}}');
    const r = checkOpenclawRegistration({ ...process.env, HOME: tmpHome });
    expect(r.status).toBe(FAIL);
    expect(r.detail).toContain('missing');
  });

  it('fails without the conversation-access grant (prompt hooks are refused)', () => {
    writeConfig('{"plugins": {"entries": {"curated-thoughts": {"enabled": true}}}}');
    const r = checkOpenclawRegistration({ ...process.env, HOME: tmpHome });
    expect(r.status).toBe(FAIL);
    expect(r.detail).toContain('allowConversationAccess');
  });

  it('fails when the plugin is disabled', () => {
    writeConfig('{"plugins": {"entries": {"curated-thoughts": {"enabled": false, "hooks": {"allowConversationAccess": true}}}}}');
    const r = checkOpenclawRegistration({ ...process.env, HOME: tmpHome });
    expect(r.status).toBe(FAIL);
    expect(r.detail).toContain('disabled');
  });

  it('fails when prompt injection is explicitly denied', () => {
    writeConfig('{"plugins": {"entries": {"curated-thoughts": {"hooks": {"allowConversationAccess": true, "allowPromptInjection": false}}}}}');
    const r = checkOpenclawRegistration({ ...process.env, HOME: tmpHome });
    expect(r.status).toBe(FAIL);
  });

  it('passes on a JSON5 config with comments and trailing commas', () => {
    const path = writeConfig([
      '{',
      '  // OpenClaw config is JSON5',
      '  "plugins": {',
      '    "entries": {',
      '      /* ours */ "curated-thoughts": { "enabled": true, "hooks": { "allowConversationAccess": true, }, },',
      '    },',
      '  },',
      '}',
    ].join('\n'));
    const r = checkOpenclawRegistration({ ...process.env, HOME: tmpHome });
    expect(r.status).toBe(PASS);
    expect(r.detail).toContain(path);
  });

  it('honors OPENCLAW_CONFIG_PATH and OPENCLAW_STATE_DIR', () => {
    const body = '{"plugins": {"entries": {"curated-thoughts": {"hooks": {"allowConversationAccess": true}}}}}';
    const explicit = writeConfig(body, join(tmpHome, 'elsewhere'));
    expect(openclawConfigPath({ OPENCLAW_CONFIG_PATH: explicit })).toBe(explicit);
    expect(checkOpenclawRegistration({ ...process.env, OPENCLAW_CONFIG_PATH: explicit }).status).toBe(PASS);
    writeConfig(body, join(tmpHome, 'state'));
    expect(checkOpenclawRegistration({ ...process.env, HOME: tmpHome, OPENCLAW_STATE_DIR: '~/state' }).status).toBe(PASS);
  });

  it('warns when the user disabled the plugin-mounted MCP server', () => {
    writeConfig('{"plugins": {"entries": {"curated-thoughts": {"hooks": {"allowConversationAccess": true}}}}, "mcp": {"servers": {"curated-thoughts": {"enabled": false}}}}');
    const r = checkOpenclawRegistration({ ...process.env, HOME: tmpHome });
    expect(r.status).toBe(WARN);
  });

  it('warns (never a false FAIL) on JSON it cannot parse', () => {
    // Genuinely broken syntax (unbalanced braces). Bare unquoted keys now
    // PARSE (CodeRabbit review r2 MAJOR) and no longer land here.
    writeConfig('{ plugins: { entries: {}');
    const r = checkOpenclawRegistration({ ...process.env, HOME: tmpHome });
    expect(r.status).toBe(WARN);
  });

  it('parseJson5Lenient quotes unquoted object keys (JSON5 subset)', () => {
    expect(parseJson5Lenient('{ a: 1, b: [true, 2], }')).toEqual({ a: 1, b: [true, 2] });
  });

  it('parseJson5Lenient keeps comment-like text inside strings', () => {
    expect(parseJson5Lenient('{"a": "x // y", /* c */ "b": [1,],}')).toEqual({ a: 'x // y', b: [1] });
    expect(parseJson5Lenient("{'k': 'v\"q'}")).toEqual({ k: 'v"q' });
  });
});

// A sidecar that answers tools/list with a non-array `tools`. mcpToolsList
// documents "Never throws; every failure mode becomes a result with an error
// field" — a malformed payload must become a graceful result, not a TypeError
// out of .map() that aborts the whole doctor run with a stack trace.
// POSIX-only: the stub relies on a shebang, as the exec-bit test does.
function writeStub(dir: string, toolsLiteral: string): string {
  const stub = join(dir, 'fake-sidecar');
  writeFileSync(
    stub,
    // Absolute interpreter: beforeEach blanks PATH, so `env node` would
    // not resolve and the stub would never run.
    `#!${process.execPath}\n`
      + 'let b = "";\n'
      + 'process.stdin.on("data", (d) => { b += d; });\n'
      + 'process.stdin.on("end", () => {\n'
      + '  process.stdout.write(JSON.stringify({jsonrpc:"2.0",id:1,result:{serverInfo:{version:"2.5.0"}}}) + "\\n");\n'
      + `  process.stdout.write(JSON.stringify({jsonrpc:"2.0",id:2,result:{tools:${toolsLiteral}}}) + "\\n");\n`
      + '});\n',
  );
  chmodSync(stub, 0o755);
  return stub;
}

describe.skipIf(process.platform === 'win32')('mcpToolsList with a malformed tools/list', () => {
  for (const [label, literal] of [
    ['a string', '"not-an-array"'],
    ['an object', '{"a":1}'],
    ['a number', '7'],
  ] as const) {
    it(`does not throw when tools is ${label}`, () => {
      const stub = writeStub(tmpHome, literal);
      let result!: ReturnType<typeof mcpToolsList>;
      expect(() => { result = mcpToolsList(stub, 10); }).not.toThrow();
      // Degrades to "no tools", which the tier check reports as a FAIL —
      // never a crash.
      expect(result.toolNames).toEqual([]);
    });
  }

  it('tolerates a malformed element inside a well-formed array', () => {
    const stub = writeStub(tmpHome, '[{"name":"wiki_context"},null,{}]');
    let result!: ReturnType<typeof mcpToolsList>;
    expect(() => { result = mcpToolsList(stub, 10); }).not.toThrow();
    expect(result.toolNames).toEqual(['wiki_context', '?', '?']);
  });

  it('still reads a well-formed tools array', () => {
    const stub = writeStub(tmpHome, '[{"name":"wiki_context"},{"name":"recall"}]');
    const result = mcpToolsList(stub, 10);
    expect(result.toolNames).toEqual(['wiki_context', 'recall']);
    expect(result.error).toBeNull();
  });
});

describe('checkImportPreflight', () => {
  const TOKEN = 'librarian-' + 'ab12'.repeat(8);
  // A token that lost its hex to the engine's setup() rewrite: 'mangled'.
  // A JSON ref would classify 'at_risk' and FAIL on the wrong branch.
  const MANGLED = 'librarian-ab12';

  let brainDir = '';

  afterEach(() => {
    if (brainDir) rmSync(brainDir, { recursive: true, force: true });
  });

  function seedBrain(
    rows: Array<{ id: number; ref: string; deletedAt: string | null }>,
  ) {
    brainDir = mkdtempSync(join(tmpdir(), 'ct-doctor-preflight-'));
    const dbPath = join(brainDir, 'brain.db');
    const db = new Database(dbPath);
    db.exec(
      `CREATE TABLE llm_wiki_entries (
         id INTEGER PRIMARY KEY, source_ref TEXT, source_type TEXT,
         deleted_at TEXT
       );
       CREATE TABLE librarian_evidence (
         entry_id TEXT PRIMARY KEY, proposal_id TEXT, evidence_json TEXT,
         unanchored INTEGER NOT NULL DEFAULT 0, created_at INTEGER
       );`,
    );
    const ins = db.prepare(
      `INSERT INTO llm_wiki_entries (id, source_ref, source_type, deleted_at)
       VALUES (?, ?, ?, ?)`,
    );
    const ev = db.prepare(
      `INSERT INTO librarian_evidence VALUES (?, ?, ?, ?, ?)`,
    );
    for (const r of rows) {
      ins.run(r.id, r.ref, 'librarian_inferred', r.deletedAt);
      // Evidence follows live token rows, so the missing-evidence WARN
      // stays out of the way unless a test asks for it.
      if (r.deletedAt === null && r.ref === TOKEN) {
        ev.run(String(r.id), 'prop_x', '{"evidence":[]}', 0, 0);
      }
    }
    db.close();
    return { brainDir, dbPath, configPath: join(brainDir, 'config.json') };
  }

  it('reports excluded soft-deleted rows in the PASS detail', () => {
    const paths = seedBrain([
      { id: 1, ref: TOKEN, deletedAt: null },
      { id: 2, ref: MANGLED, deletedAt: '2026-01-01' },
      { id: 3, ref: TOKEN, deletedAt: '2026-01-02' },
    ]);
    const r = checkImportPreflight({ brainPaths: paths });
    expect(r.status).toBe('PASS');
    expect(r.detail).toContain(
      '; 2 soft-deleted rows excluded from this census '
        + '(1 with mangled source_refs)',
    );
  });

  it('omits the suffix when there are no soft-deleted rows', () => {
    const paths = seedBrain([{ id: 1, ref: TOKEN, deletedAt: null }]);
    const r = checkImportPreflight({ brainPaths: paths });
    expect(r.status).toBe('PASS');
    expect(r.detail).not.toContain('soft-deleted');
  });
});

describe('checkSidecarEnv (OpenClaw gives a plugin stdio server only the MCP SDK default env)', () => {
  const SECRET = 'sk-or-v1-FAKE-DO-NOT-PRINT-0123456789';
  const FORWARDING_ROW = { mcp: { servers: { 'curated-thoughts': {
    command: 'curated-thoughts-mcp', args: ['--mcp'], env: { OPENROUTER_API_KEY: '${OPENROUTER_API_KEY}' },
  } } } };

  beforeEach(() => {
    for (const k of ['EMBED_API_KEY', 'OPENROUTER_API_KEY', 'OPENAI_API_KEY', 'OLLAMA_HOST']) {
      delete process.env[k];
    }
  });

  function brain(profile: Record<string, unknown> | null): void {
    const dir = join(tmpHome, '.brain');
    mkdirSync(dir, { recursive: true });
    const cfg: Record<string, unknown> = { vault_path: tmpHome };
    if (profile) cfg.embed_profile = profile;
    writeFileSync(join(dir, 'config.json'), JSON.stringify(cfg));
  }

  function openclawConfig(body: unknown): void {
    const dir = join(tmpHome, '.openclaw');
    mkdirSync(dir, { recursive: true });
    writeFileSync(join(dir, 'openclaw.json'), JSON.stringify(body));
  }

  function check(env: NodeJS.ProcessEnv = {}): CheckResult {
    const r = checkSidecarEnv(undefined, { ...process.env, ...env });
    expect(r.detail + (r.hint ?? '')).not.toContain(SECRET);
    return r;
  }

  it('passes when the brain embeds locally', () => {
    brain({ type: 'local', model: 'nomic-embed-code' });
    expect(check().status).toBe(PASS);
  });

  it('passes when the profile carries its own key', () => {
    brain({ type: 'external', model: 'm', api_key: SECRET });
    expect(check().status).toBe(PASS);
  });

  it('warns with a full mcp.servers row when only the manifest row exists', () => {
    brain({ type: 'external', model: 'qwen/qwen3-embedding-4b' });
    openclawConfig({ plugins: { entries: { 'curated-thoughts': {} } } });
    const r = check({ OPENROUTER_API_KEY: SECRET });
    expect(r.status).toBe(WARN);
    expect(r.detail).toContain("plugin's manifest row");
    expect(r.hint).toContain('"OPENROUTER_API_KEY": "${OPENROUTER_API_KEY}"');
    expect(r.hint).toContain('command: "curated-thoughts-mcp"');
  });

  it('names OPENAI_API_KEY for a non-openrouter base_url', () => {
    brain({ type: 'external', base_url: 'https://api.openai.com/v1', model: 'm' });
    expect(check().hint).toContain('"OPENAI_API_KEY": "${OPENAI_API_KEY}"');
  });

  it('passes when the user row forwards the key and it is set', () => {
    brain({ type: 'external', model: 'm' });
    openclawConfig(FORWARDING_ROW);
    expect(check({ OPENROUTER_API_KEY: SECRET }).status).toBe(PASS);
  });

  it('warns when the forwarded key is unset', () => {
    brain({ type: 'external', model: 'm' });
    openclawConfig(FORWARDING_ROW);
    const r = check();
    expect(r.status).toBe(WARN);
    expect(r.detail).toContain('not set in this environment');
  });

  it('asks for a custom brain dir as an absolute path', () => {
    brain({ type: 'local', model: 'm' });
    const custom = join(tmpHome, 'brains', 'work');
    mkdirSync(custom, { recursive: true });
    writeFileSync(join(custom, 'config.json'), '{}');
    const r = check({ CURATED_BRAIN_DIR: custom });
    expect(r.status).toBe(WARN);
    expect(r.hint).toContain(`"CURATED_BRAIN_DIR": ${JSON.stringify(custom)}`);
  });

  it('flags a forwarded brain dir that points elsewhere, accepts a match', () => {
    brain({ type: 'local', model: 'm' });
    const custom = join(tmpHome, 'brains', 'work');
    mkdirSync(custom, { recursive: true });
    writeFileSync(join(custom, 'config.json'), '{}');
    const row = (dir: string) => ({ mcp: { servers: { 'curated-thoughts': {
      command: 'curated-thoughts-mcp', args: ['--mcp'], env: { CURATED_BRAIN_DIR: dir },
    } } } });
    openclawConfig(row(join(tmpHome, 'brains', 'other')));
    const r = check({ CURATED_BRAIN_DIR: custom });
    expect(r.status).toBe(WARN);
    expect(r.detail).toContain('different brain location');
    openclawConfig(row(custom));
    expect(check({ CURATED_BRAIN_DIR: custom }).status).toBe(PASS);
    openclawConfig(row('${CURATED_BRAIN_DIR}'));
    expect(check({ CURATED_BRAIN_DIR: custom }).status).toBe(PASS);
  });

  it('is part of runChecks, right after embedding-backend', () => {
    const order = runChecks().map((r) => r.name);
    expect(order.indexOf('sidecar-env')).toBe(order.indexOf('embedding-backend') + 1);
  });
});

describe('checkEmbedding embed_profile', () => {
  const SECRET = 'test-only-not-a-secret';
  const EXTERNAL_PROFILE = {
    type: 'external', model: 'z-ai/glm-4.5-air',
    base_url: 'https://api.example.com/v1', api_key: SECRET,
  };
  // keep in sync with EMBED_ENV_KEYS, scripts/ct_doctor.ts:87 (OLLAMA_HOST
  // is not in that list but checkEmbedding reads it for the Ollama probe,
  // where it is pinned to a dead host so the WARN paths stay WARN even on
  // a machine running Ollama on the default port).
  const EMBED_KEYS = [
    'CT_EMBED_API_KEY', 'EMBED_API_KEY', 'OPENROUTER_API_KEY',
    'OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'VOYAGE_API_KEY',
    'GEMINI_API_KEY',
  ];

  beforeEach(() => {
    for (const k of EMBED_KEYS) delete process.env[k];
    // Dead host: connection refused immediately, so the WARN-path tests
    // never depend on whether Ollama runs locally (cf. d4f29f2).
    process.env.OLLAMA_HOST = 'http://127.0.0.1:9';
    delete process.env.CURATED_BRAIN_CONFIG;
  });

  /** Spawn-style env on top of the suite's tmp-home isolation: the check
   * must never resolve the real ~/.brain. */
  function env(extra: NodeJS.ProcessEnv = {}): NodeJS.ProcessEnv {
    return { ...process.env, ...extra };
  }

  /** Write a brain config.json with the given embed_profile, fresh full
   * content, so the file under test is always exactly what this test wrote. */
  function brain(profile: unknown, configPath = join(tmpHome, '.brain', 'config.json')): string {
    mkdirSync(dirname(configPath), { recursive: true });
    writeFileSync(configPath, JSON.stringify({ embed_profile: profile }));
    return configPath;
  }

  it('external profile passes from config', () => {
    brain(EXTERNAL_PROFILE);
    const r = checkEmbedding(undefined, env());
    expect(r.status).toBe(PASS);
    expect(r.detail).toContain('z-ai/glm-4.5-air');
    expect(r.detail).toContain('api.example.com');
    expect(r.detail + (r.hint ?? '')).not.toContain(SECRET);
  });

  it('credential-bearing base_url leaks no userinfo', () => {
    // review fix: credentials in userinfo must never reach the PASS
    // detail; a valid URL shows the bare host only.
    brain({ ...EXTERNAL_PROFILE, base_url: 'https://user:host-cred@api.example.com/v1' });
    const r = checkEmbedding(undefined, env());
    expect(r.status).toBe(PASS);
    expect(r.detail).toContain('api.example.com');
    expect(r.detail + (r.hint ?? '')).not.toContain('host-cred');
    expect(r.detail + (r.hint ?? '')).not.toContain('user:');
  });

  it.each([
    'sk-or-v1-host-cred', 'api.example.com:host-cred',
    'https://api.example.com:host-cred/v1', '//user:host-cred@api.example.com/v1',
    'http://[::1?key=host-cred', 'https://', '   ', null, 42,
  ])('unusable base_url %j warns without echoing it', (base) => {
    // CT's HTTP client needs an absolute http(s) URL; anything else (a
    // pasted key, a schemeless host:secret, a bad port, an unparseable or
    // blank value, a non-string) is a profile CT cannot use, so no PASS —
    // and the raw text never reaches the output.
    brain({ ...EXTERNAL_PROFILE, base_url: base });
    const r = checkEmbedding(undefined, env());
    expect(r.status).toBe(WARN);
    expect(r.detail + (r.hint ?? '')).not.toContain('host-cred');
  });

  it.each([
    'https://user:4242/rest@api.example.com/v1',
    'https://api.example.com:4242/v1?k=x@y',
    'https://user:4242\\rest@api.example.com/v1',
  ])('@ outside the authority (%j) does not pass or echo', (base) => {
    // PR #109 review: the authority ends at the first '/', so
    // "user:4242/rest@host" would print "user:4242" (part of a password).
    brain({ ...EXTERNAL_PROFILE, base_url: base });
    const r = checkEmbedding(undefined, env());
    expect(r.status).not.toBe(PASS);
    expect(r.detail + (r.hint ?? '')).not.toContain('4242');
  });

  it.each([
    'https://api .example.com/v1', 'https://exa%20mple.com/v1',
    'https://ex<ample.com/', 'https://exa|mple.com/', 'http://[zz]/v1',
    'https://api.example.com ', 'https://api.example.com/v1\n',
    'https://api.example.com?route=x', 'https://api.example.com/v1?k=v',
    'https://api.example.com#frag',
  ])('malformed host, trailing whitespace, or query/fragment %j is unusable', (base) => {
    // CT's URL parser rejects these hosts, and CT appends "/v1/embeddings"
    // to base_url verbatim, so trailing whitespace — or a query or fragment,
    // which would absorb the appended path — lands inside its URL.
    brain({ ...EXTERNAL_PROFILE, base_url: base });
    const r = checkEmbedding(undefined, env());
    expect(r.status).toBe(WARN);
    expect(r.detail).toContain('not usable as written');
  });

  it.each([
    ['http://localhost:8080/v1', 'localhost:8080', null],
    ['http://[::1]:8080/v1', '[::1]:8080', null],
    ['  https://api.example.com/v1', '@ api.example.com', null],
    ['https://u:p@ss-cred@api.example.com/v1', '@ api.example.com', 'ss-cred'],
    ['https://sk-or-cred@api.example.com/v1', '@ api.example.com', 'sk-or-cred'],
  ])('PASS for %j shows host[:port] without credentials', (base, shown, hidden) => {
    brain({ ...EXTERNAL_PROFILE, base_url: base });
    const r = checkEmbedding(undefined, env());
    expect(r.status).toBe(PASS);
    expect(r.detail.endsWith(shown as string)).toBe(true);
    if (hidden) expect(r.detail).not.toContain(hidden);
  });

  it.each([
    { model: 'm\nINJECTED' }, { api_key: '${OPENROUTER_API_KEY}' },
    { api_key: '$OPENROUTER_API_KEY' }, { api_key: 12345 },
  ])('unusable profile %j warns even with an env key, echoing nothing', (change) => {
    // The user chose an external embedder that CT cannot use: the verdict
    // is about that profile, not some other backend.
    brain({ ...EXTERNAL_PROFILE, ...change });
    const r = checkEmbedding(undefined, env({ EMBED_API_KEY: 'env-key' }));
    expect(r.status).toBe(WARN);
    expect(r.detail).toContain('not usable as written');
    expect(r.hint).toContain('EMBED_API_KEY');
    expect(r.detail + (r.hint ?? '')).not.toContain('INJECTED');
    expect(r.detail + (r.hint ?? '')).not.toContain('${OPENROUTER_API_KEY}');
  });

  it('no-backend hint leads with EMBED_API_KEY, not a fastembed fallback', () => {
    // CT has no fastembed fallback in the sidecar: local embeds via Ollama.
    const r = checkEmbedding(undefined, env());
    expect(r.status).toBe(WARN);
    expect(r.hint).toContain('EMBED_API_KEY');
    expect(r.hint).not.toContain('fastembed');
  });

  it('absent base_url defaults to OpenRouter', () => {
    const { base_url: _omit, ...profile } = EXTERNAL_PROFILE;
    brain(profile);
    const r = checkEmbedding(undefined, env());
    expect(r.status).toBe(PASS);
    expect(r.detail).toContain('openrouter.ai');
  });

  it.each([undefined, '', '   ', 7])('unusable model %j warns', (model) => {
    // CT's ExternalEmbedProfile.model has no serde default: a profile
    // without one fails to load, so the doctor must not PASS it.
    const profile: Record<string, unknown> = { ...EXTERNAL_PROFILE, model };
    if (model === undefined) delete profile.model;
    brain(profile);
    expect(checkEmbedding(undefined, env()).status).toBe(WARN);
  });

  it.each(['EMBED_API_KEY', 'OPENROUTER_API_KEY'])(
    '%s in env passes (the WARN hint names EMBED_API_KEY)', (name) => {
      const r = checkEmbedding(undefined, env({ [name]: 'env-key' }));
      expect(r.status).toBe(PASS);
      expect(r.detail).toContain(`present via ${name}`);
    },
  );

  it('whitespace api key warns with a hint naming embed_profile and config.json', () => {
    brain({ ...EXTERNAL_PROFILE, api_key: '   ' });
    const r = checkEmbedding(undefined, env());
    expect(r.status).toBe(WARN);
    const text = r.detail + (r.hint ?? '');
    expect(text).toContain('embed_profile');
    expect(text).toContain('config.json');
    expect(text).not.toContain(SECRET);
  });

  it('config beats env keys', () => {
    brain(EXTERNAL_PROFILE);
    const r = checkEmbedding(undefined, env({ CT_EMBED_API_KEY: 'env-key' }));
    expect(r.status).toBe(PASS);
    expect(r.detail).toContain('external embedder configured');
  });

  it('non-string api key warns', () => {
    brain({ ...EXTERNAL_PROFILE, api_key: 12345 as unknown as string });
    expect(checkEmbedding(undefined, env()).status).toBe(WARN);
  });

  it('CURATED_BRAIN_CONFIG override passes', () => {
    // Fresh full content at the override path: the override must be the
    // only route to PASS here.
    const cfg = brain(EXTERNAL_PROFILE, join(tmpHome, 'elsewhere', 'config.json'));
    const r = checkEmbedding(undefined, env({ CURATED_BRAIN_CONFIG: cfg }));
    expect(r.status).toBe(PASS);
    expect(r.detail).toContain('z-ai/glm-4.5-air');
  });

  it('local profile warns with a hint naming embed_profile', () => {
    brain({ ...EXTERNAL_PROFILE, type: 'local' });
    const r = checkEmbedding(undefined, env());
    expect(r.status).toBe(WARN);
    expect(r.detail + (r.hint ?? '')).toContain('embed_profile');
  });

  it('cloud profile warns', () => {
    brain({ ...EXTERNAL_PROFILE, type: 'cloud' });
    expect(checkEmbedding(undefined, env()).status).toBe(WARN);
  });

  it('runChecks reports the external embedder from the brain config', () => {
    brain(EXTERNAL_PROFILE);
    const rs = runChecks();
    const embedding = rs.find((r) => r.name === 'embedding-backend');
    expect(embedding?.status).toBe(PASS);
    expect(embedding?.detail).toContain('external embedder configured');
  });
});
