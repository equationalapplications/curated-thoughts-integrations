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
    // Spec redaction rule: no 4-character window of the secret anywhere.
    const leaked = Array.from({ length: SECRET.length - 3 }, (_, i) => i)
      .filter((i) => out.includes(SECRET.slice(i, i + 4)));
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
    });
    expect(r.status).toBe(PASS);
  });

  it('still warns on compound credential names', () => {
    const r = run('opencode.json', { apiKey: SECRET, 'AUTH-TOKEN': SECRET });
    expect(r.status).toBe(WARN);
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

  it('passes when there is no config', () => {
    expect(checkConfigCredentials(env()).status).toBe(PASS);
  });
});
