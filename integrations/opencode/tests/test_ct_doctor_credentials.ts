import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { checkConfigCredentials, PASS, WARN } from '../scripts/ct_doctor.js';

const SECRET = 'TESTFAKESECRET9f8e7d6c5b4a';
const SAMPLE_UUID = '123e4567-e89b-12d3-a456-426614174000';
let dir: string;

beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), 'ct-cred-'));
  mkdirSync(join(dir, 'opencode'));
});
afterEach(() => rmSync(dir, { recursive: true, force: true }));

const env = () => ({ HOME: dir, XDG_CONFIG_HOME: dir });

function run(file: string, environment: Record<string, string>) {
  writeFileSync(
    join(dir, 'opencode', file),
    '// jsonc\n'
      + JSON.stringify({
        mcp: {
          'curated-thoughts': { environment },
          // Third-party servers are outside this port's pinned surface:
          // a literal here must NOT warn.
          alpha: { environment: { OTHER_TOKEN: SECRET } },
        },
      }),
  );
  return checkConfigCredentials(env());
}


// Same surface the CLI renders for human output (ct_doctor.ts main()).
function human(r: { status: string; name: string; detail: string; hint?: string }) {
  return `[${r.status}] ${r.name}: ${r.detail}` + (r.hint ? `\n       fix: ${r.hint}` : '');
}

function leakedWindows(value: string, surfaces: string) {
  return Array.from({ length: value.length - 3 }, (_, i) => i)
    .filter((i) => surfaces.includes(value.slice(i, i + 4)));
}

describe('config-credentials', () => {
  it.each(['opencode.json', 'opencode.jsonc'])('warns on a literal in %s without leaking it', (file) => {
    const r = run(file, { SERVICE_TOKEN: SECRET });
    expect(r.status).toBe(WARN);
    const out = JSON.stringify(r);
    // JSON.stringify escapes backslashes — compare the escaped path form so
    // the assertion holds on Windows too.
    const jsonPath = JSON.stringify(join(dir, 'opencode', file)).slice(1, -1);
    expect(out).not.toContain(SECRET);
    expect(out).not.toContain('TESTFAKE');
    expect(out).toContain(jsonPath);
    expect(out).toContain('SERVICE_TOKEN (MCP server curated-thoughts)');
    // Spec redaction rule: no 4-character window of the secret anywhere,
    // on the JSON surface AND the rendered human surface.
    const surfaces = JSON.stringify(r) + human(r);
    const leaked = leakedWindows(SECRET, surfaces);
    expect(leaked).toEqual([]);
  });

  it('stays clean on names that merely contain a credential word', () => {
    // Whole-word token rule (Opus delta review r1 MAJOR 2).
    const benign = 'Qz7Wv3Xk9Jm2Rb8Nt4Yp6Hd1Lc5';
    const r = run('opencode.json', {
      DISPATCH_MODEL: benign,
      tokenizer: benign,
      author: benign,
      monkey: benign,
      hotkey: benign,
      compat: benign,
      spatial: benign,
      hockey: benign,
    });
    expect(r.status).toBe(PASS);
  });

  it('still warns on compound credential names', () => {
    // Glued compounds included per Opus delta review r2 MAJOR 1.
    const r = run('opencode.json', {
      apiKey: SECRET,
      'AUTH-TOKEN': SECRET,
      authtoken: SECRET,
      OPENAI_APIKEY: SECRET,
    });
    expect(r.status).toBe(WARN);
  });

  it('withholds the name when it is part of the value', () => {
    // CodeRabbit review r2: printing the name would leak a substring of
    // the value; the label withholds it.
    const value = 'SERVICE_TOKENQz7Wv3Xk9Jm2Rb8Nt4Yp6Hd1Lc5';
    const r = run('opencode.json', { SERVICE_TOKEN: value });
    expect(r.status).toBe(WARN);
    const out = JSON.stringify(r);
    expect(out).not.toContain('SERVICE_TOKEN');
    const leaked = Array.from({ length: value.length - 3 }, (_, i) => i)
      .filter((i) => out.includes(value.slice(i, i + 4)));
    expect(leaked).toEqual([]);
  });

  it('withholds the name on a partial window overlap', () => {
    // Opus delta review r3 MAJOR 1: a name that merely SHARES a
    // 4-character window with the value (API_TOKEN vs sk_TOKE...) is
    // withheld too — printing it would emit windows of the secret.
    const value = 'sk_TOKE9f8e7d6c5b4aOKENzz';
    const r = run('opencode.json', { API_TOKEN: value });
    expect(r.status).toBe(WARN);
    const out = JSON.stringify(r);
    expect(out).not.toContain('API_TOKEN');
    const leaked = Array.from({ length: value.length - 3 }, (_, i) => i)
      .filter((i) => out.includes(value.slice(i, i + 4)));
    expect(leaked).toEqual([]);
  });
  it('warns on a key that exists only in opencode.json when both globals exist', () => {
    // CodeRabbit review r2: OpenCode deep-merges both global files; a key
    // present only in opencode.json stays active and must be scanned.
    writeFileSync(
      join(dir, 'opencode', 'opencode.json'),
      JSON.stringify({ mcp: { 'curated-thoughts': { environment: { SERVICE_TOKEN: SECRET } } } }),
    );
    writeFileSync(
      join(dir, 'opencode', 'opencode.jsonc'),
      JSON.stringify({ mcp: { 'curated-thoughts': { environment: { OTHER_TOKEN: '{env:OTHER_TOKEN}' } } } }),
    );
    const r = checkConfigCredentials(env());
    expect(r.status).toBe(WARN);
    expect(JSON.stringify(r)).toContain('SERVICE_TOKEN (MCP server curated-thoughts)');
  });

  it('prefers the jsonc value when the same key exists in both globals', () => {
    writeFileSync(
      join(dir, 'opencode', 'opencode.json'),
      JSON.stringify({ mcp: { 'curated-thoughts': { environment: { SERVICE_TOKEN: SECRET } } } }),
    );
    writeFileSync(
      join(dir, 'opencode', 'opencode.jsonc'),
      JSON.stringify({ mcp: { 'curated-thoughts': { environment: { SERVICE_TOKEN: '{env:SERVICE_TOKEN}' } } } }),
    );
    const r = checkConfigCredentials(env());
    expect(r.status).toBe(PASS);
  });

  it('ignores literals under third-party servers', () => {
    writeFileSync(
      join(dir, 'opencode', 'opencode.json'),
      '// jsonc\n'
        + JSON.stringify({
          mcp: { alpha: { environment: { SERVICE_TOKEN: SECRET } } },
        }),
    );
    expect(checkConfigCredentials(env()).status).toBe(PASS);
  });

  it('passes on placeholders (incl. ${env:VAR}), benign values and UUIDs', () => {
    const r = run('opencode.json', {
      A_KEY: '${A_KEY}',
      B_KEY: '${env:B_KEY}',
      C_KEY: '{env:C_KEY}',
      D_KEY: 'ollama',
      E_KEY: SAMPLE_UUID,
    });
    expect(r.status).toBe(PASS);
  });

  it('warns when a ${VAR:-default} default is credential-shaped', () => {
    // CodeRabbit review r3 MAJOR: the default text goes through the same
    // rules as a literal pair.
    const value = '${API_KEY:-exa123456789012345678901234}';
    const r = run('opencode.json', { DISPATCH_MODEL: value });
    expect(r.status).toBe(WARN);
  });

  it('passes a ${VAR:-default} with a benign default', () => {
    const value = '${API_KEY:-ollama}';
    const r = run('opencode.json', { DISPATCH_MODEL: value });
    expect(r.status).toBe(PASS);
  });

  it('warns when a ${env.VAR:-default} dot-form default is credential-shaped', () => {
    // CodeRabbit wave 2026-12-07: the dot form is the same reference
    // spelling as ${env:VAR:-default}; its default is evaluated alike.
    const value = '${env.API_KEY:-exa123456789012345678901234}';
    const r = run('opencode.json', { DISPATCH_MODEL: value });
    expect(r.status).toBe(WARN);
  });

  it('passes a ${env.VAR:-default} dot-form with a benign default', () => {
    const value = '${env.API_KEY:-ollama}';
    const r = run('opencode.json', { DISPATCH_MODEL: value });
    expect(r.status).toBe(PASS);
  });

  it('shows the name for a same-name ${VAR:-default} form', () => {
    // T4 3-3 review cycle 1, MAJOR 1: withholding keys on the DETECTED
    // secret (the default text), not the whole reference.
    const r = run('opencode.json', { OPENROUTER_API_KEY: '${OPENROUTER_API_KEY:-sk-env...4aQQ}' });
    expect(r.status).toBe(WARN);
    const out = JSON.stringify(r) + (r.detail || '') + (r.hint || '');
    expect(out).toContain('OPENROUTER_API_KEY');
    expect(out).not.toContain('name withheld');
    expect(out).not.toContain('sk-env...4aQQ');
  });

  it('shows the name for a padded ${VAR:-default} value (trim parity)', () => {
    // T4 3-3 review cycle 3, MINOR 1: the withholding site trims before
    // CLEAN_ENV_REF matching, matching the classifier's raw.trim().
    const r = run('opencode.json', { OPENROUTER_API_KEY: ' ${OPENROUTER_API_KEY:-sk-env...4aQQ} ' });
    expect(r.status).toBe(WARN);
    const out = JSON.stringify(r) + (r.detail || '') + (r.hint || '');
    expect(out).toContain('OPENROUTER_API_KEY');
    expect(out).not.toContain('name withheld');
  });

  it('still withholds a name that overlaps the default text', () => {
    // T4 3-3 review cycle 2, MINOR 5 + cycle 3 MINOR 3: the narrowing must
    // KEEP withholding names that leak windows of the default text, and
    // the name is lowercase so the leak scan is load-bearing.
    const r = run('opencode.json', { my_demo_key: '${X:-sk-demo...5b4a}' });
    expect(r.status).toBe(WARN);
    const out = JSON.stringify(r) + (r.detail || '') + (r.hint || '');
    expect(out).toContain('name withheld');
    const secret = 'sk-demo...5b4a';
    const leaked = Array.from({ length: secret.length - 3 }, (_, i) => i)
      .filter((i) => out.includes(secret.slice(i, i + 4)));
    expect(leaked).toEqual([]);
  });


  it('withholds labels against any detected value', () => {
    // CodeRabbit review r4 MAJOR: one entry's name can embed a window of
    // another entry's secret.
    const vars = { API_KEY: 'TOKEN_AXT9f8e7d6c5b4a12345678', TOKEN_A: 'ghp_ZYXWVUTSRQPONMLKJIHG' };
    const r = run('opencode.json', { ...vars });
    expect(r.status).toBe(WARN);
    // No window of either detected value on JSON or rendered human output.
    const out = JSON.stringify(r) + human(r);
    for (const value of ['TOKEN_AXT9f8e7d6c5b4a12345678', 'ghp_ZYXWVUTSRQPONMLKJIHG']) {
      expect(leakedWindows(value, out)).toEqual([]);
    }
  });

  it('passes when there is no config', () => {
    expect(checkConfigCredentials(env()).status).toBe(PASS);
  });
});
