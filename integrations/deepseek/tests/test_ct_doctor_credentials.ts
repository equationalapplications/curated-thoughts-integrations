import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { checkConfigCredentials, PASS, WARN } from '../scripts/ct_doctor.js';

const SECRET = 'TESTFAKESECRET9f8e7d6c5b4a';
const SAMPLE_UUID = '123e4567-e89b-12d3-a456-426614174000';
let dir: string;
let config: string;

beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), 'ct-cred-'));
  config = join(dir, 'config.yaml');
});
afterEach(() => rmSync(dir, { recursive: true, force: true }));

function run(text: string) {
  writeFileSync(config, text);
  return checkConfigCredentials({ HERMES_CONFIG: config });
}

describe('config-credentials', () => {
  it('warns on block, flow and scalar literals without leaking values', () => {
    const r = run(
      'model:\n  api_key: sk-' + SECRET + '\n'
      + 'mcp_servers:\n  alpha:\n    env:\n      SERVICE_TOKEN: "' + SECRET + '"\n'
      + '  beta:\n    env: {OTHER_SECRET: ' + SECRET + '}\n',
    );
    expect(r.status).toBe(WARN);
    const out = JSON.stringify(r);
    // JSON.stringify escapes backslashes — compare the escaped path form so
    // the assertion holds on Windows too.
    const jsonPath = JSON.stringify(config).slice(1, -1);
    expect(out).not.toContain(SECRET);
    expect(out).not.toContain('TESTFAKE');
    for (const s of [jsonPath, 'api_key', 'SERVICE_TOKEN (MCP server alpha)', 'OTHER_SECRET (MCP server beta)']) {
      expect(out).toContain(s);
    }
  });

  it('passes on placeholders (incl. ${env:VAR}), benign values and UUIDs', () => {
    const r = run(
      'mcp_servers:\n  alpha:\n    env:\n'
      + '      A_KEY: "${A_KEY}"\n      B_KEY: "${env:B_KEY}"\n'
      + '      C_KEY: ollama\n      D_KEY: ' + SAMPLE_UUID + '\n',
    );
    expect(r.status).toBe(PASS);
  });

  it('passes when there is no config', () => {
    expect(checkConfigCredentials({ HERMES_CONFIG: config }).status).toBe(PASS);
  });
});
