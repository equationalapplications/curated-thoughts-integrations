import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { checkConfigCredentials, PASS, WARN } from '../scripts/ct_doctor.js';

const SECRET = 'TESTFAKE9f8e7d6c5b4aZq7Wv';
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

// Same surface the CLI renders for human output (ct_doctor.ts main()).
function human(r: { status: string; name: string; detail: string; hint?: string }) {
  return `[${r.status}] ${r.name}: ${r.detail}` + (r.hint ? `\n       fix: ${r.hint}` : '');
}

function leakedWindows(value: string, surfaces: string) {
  return Array.from({ length: value.length - 3 }, (_, i) => i)
    .filter((i) => surfaces.includes(value.slice(i, i + 4)));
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
    // Spec redaction rule: no 4-character window of the secret anywhere,
    // on the JSON surface AND the rendered human surface.
    const surfaces = JSON.stringify(r) + human(r);
    const leaked = leakedWindows(SECRET, surfaces);
    expect(leaked).toEqual([]);
  });

  it('stays clean on names that merely contain a credential word', () => {
    // Whole-word token rule (Opus delta review r1 MAJOR 2).
    const benign = 'Qz7Wv3Xk9Jm2Rb8Nt4Yp6Hd1Lc5';
    const body = ['DISPATCH_MODEL', 'tokenizer', 'author', 'monkey', 'hotkey', 'compat', 'spatial', 'hockey']
      .map((n) => '      ' + n + ': "' + benign + '"')
      .join('\n');
    const r = run('mcp_servers:\n  model-hub:\n    env:\n' + body + '\n');
    expect(r.status).toBe(PASS);
  });

  it('still warns on compound credential names', () => {
    // Glued compounds included per Opus delta review r2 MAJOR 1.
    const names = ['apiKey', 'AUTH-TOKEN', 'authtoken', 'OPENAI_APIKEY'];
    const body = names.map((n) => '      ' + n + ': "' + SECRET + '"').join('\n');
    const r = run('mcp_servers:\n  hub:\n    env:\n' + body + '\n');
    expect(r.status).toBe(WARN);
  });

  it('withholds the name when it is part of the value', () => {
    // CodeRabbit review r2: printing the name would leak a substring of
    // the value; the label withholds it.
    const value = 'SERVICE_TOKENQz7Wv3Xk9Jm2Rb8Nt4Yp6Hd1Lc5';
    const r = run(
      'mcp_servers:\n  hub:\n    env:\n      SERVICE_TOKEN: "' + value + '"\n',
    );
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
    const r = run(
      'mcp_servers:\n  hub:\n    env:\n      API_TOKEN: "' + value + '"\n',
    );
    expect(r.status).toBe(WARN);
    const out = JSON.stringify(r);
    expect(out).not.toContain('API_TOKEN');
    const leaked = Array.from({ length: value.length - 3 }, (_, i) => i)
      .filter((i) => out.includes(value.slice(i, i + 4)));
    expect(leaked).toEqual([]);
  });
  it('passes on placeholders (incl. ${env:VAR}), benign values and UUIDs', () => {
    const r = run(
      'mcp_servers:\n  alpha:\n    env:\n'
      + '      A_KEY: "${A_KEY}"\n      B_KEY: "${env:B_KEY}"\n'
      + '      C_KEY: ollama\n      D_KEY: ' + SAMPLE_UUID + '\n',
    );
    expect(r.status).toBe(PASS);
  });

  it('warns when a ${VAR:-default} default is credential-shaped', () => {
    // CodeRabbit review r3 MAJOR: the default text goes through the same
    // rules as a literal pair.
    const r = run('mcp_servers:\n  hub:\n    env:\n      DISPATCH_MODEL: "${API_KEY:-exa123456789012345678901234}"\n');
    expect(r.status).toBe(WARN);
  });

  it('passes a ${VAR:-default} with a benign default', () => {
    const r = run('mcp_servers:\n  hub:\n    env:\n      DISPATCH_MODEL: "${API_KEY:-ollama}"\n');
    expect(r.status).toBe(PASS);
  });

  it('scans a YAML block scalar value', () => {
    // CodeRabbit review r3: `api_key: |-` keeps the literal on the
    // following lines; the single-line scan only sees the indicator.
    const r = run('providers:\n  openrouter:\n    api_key: |-\n      exa123456789012345678901234\n');
    expect(r.status).toBe(WARN);
  });


  it('withholds labels against any detected value', () => {
    // CodeRabbit review r4 MAJOR: one entry's name can embed a window of
    // another entry's secret.
    const r = run('mcp_servers:\n  hub:\n    env:\n      API_KEY: \"TOKEN_AXT9f8e7d6c5b4a12345678\"\n      TOKEN_A: \"ghp_ZYXWVUTSRQPONMLKJIHG\"\n');
    expect(r.status).toBe(WARN);
    // No window of either detected value on JSON or rendered human output.
    const surfaces = JSON.stringify(r) + human(r);
    for (const value of ['TOKEN_AXT9f8e7d6c5b4a12345678', 'ghp_ZYXWVUTSRQPONMLKJIHG']) {
      expect(leakedWindows(value, surfaces)).toEqual([]);
    }
  });

  it('scans an unquoted ${{VAR:-default}} reference whole', () => {
    // CodeRabbit review r4: the plain-value scan stopped at the closing
    // brace and truncated ${{VAR:-...}}.
    const r = run('mcp_servers:\n  hub:\n    env:\n      DISPATCH_MODEL: ${VAR:-sk-unquoted9f8e7d6c5b4aQQ}\n');
    expect(r.status).toBe(WARN);
  });

  it('scans a block scalar with a known prefix under any name', () => {
    const r = run('mcp_servers:\n  hub:\n    env:\n      CUSTOM: |-\n        sk-or-v1-blockprefix9f8e7d6c5b4a\n');
    expect(r.status).toBe(WARN);
  });


  it('evaluates a reference default inside a block scalar', () => {
    // CodeRabbit review r4: block text goes through the full classifier.
    const r = run('mcp_servers:\n  hub:\n    env:\n      API_KEY: |-\n        ${VAR:-sk-blockref9f8e7d6c5b4aQQ}\n');
    expect(r.status).toBe(WARN);
  });

  it('decodes YAML escapes before detection and redaction', () => {
    // CodeRabbit review r4: \x54OKEN is TOKEN once decoded.
    const r = run(
      'mcp_servers:\n  hub:\n    env:\n'
      + '      API_KEY: "AAAA\\x54OKENBBBBCCDD11112222"\n'
      + '      TOKEN_X: "ghp_ZYXWVUTSRQPONMLKJIHG"\n',
    );
    expect(r.status).toBe(WARN);
    const out = JSON.stringify(r) + (r.detail || '');
    const decoded = 'AAAATOKENBBBBCCDD11112222';
    const leaked = Array.from({ length: decoded.length - 3 }, (_, i) => i)
      .filter((i) => out.includes(decoded.slice(i, i + 4)));
    expect(leaked).toEqual([]);
  });

  it('keeps the escape test load-bearing on decoding', () => {
    // CodeRabbit wave 2026-12-07: a fixture that only takes the
    // token-shaped branch AFTER \\x54 decodes (the raw text carries a
    // backslash, so it is not token-shaped without decoding).
    const escaped = '"\\x54' + SECRET.slice(1) + '"';
    const r = run('mcp_servers:\n  hub:\n    env:\n      API_KEY: ' + escaped + '\n');
    expect(r.status).toBe(WARN);
  });

  it('keeps an out-of-range \\U escape from aborting the run', () => {
    // CodeRabbit wave 2026-12-07: a complete \\U12345678 form exceeds the
    // Unicode range; it stays raw instead of throwing RangeError.
    const r = run('mcp_servers:\n  hub:\n    env:\n      API_KEY: "C:\\U12345678\\reports"\n');
    expect(r).toBeTruthy();
  });

  it('evaluates ${env.VAR:-default} dot-form defaults', () => {
    // CodeRabbit wave 2026-12-07: the dot form matches the py ports.
    const r = run(
      'mcp_servers:\n  hub:\n    env:\n      DISPATCH_MODEL: ${env.OPENROUTER_API_KEY:-sk-env...4aQQ}\n',
    );
    expect(r.status).toBe(WARN);
  });

  it('shows the name for a same-name ${VAR:-default} form', () => {
    // T4 3-3 review cycle 1, MAJOR 1: withholding keys on the DETECTED
    // secret (the default text), not the whole reference.
    const r = run(
      'mcp_servers:\n  hub:\n    env:\n      OPENROUTER_API_KEY: ${OPENROUTER_API_KEY:-sk-env...4aQQ}\n',
    );
    expect(r.status).toBe(WARN);
    const out = JSON.stringify(r) + (r.detail || '') + (r.hint || '');
    expect(out).toContain('OPENROUTER_API_KEY');
    expect(out).not.toContain('name withheld');
    expect(out).not.toContain('sk-env...4aQQ');
  });

  it('still withholds a name that overlaps the default text', () => {
    // T4 3-3 review cycle 2, MINOR 5: the narrowing must KEEP withholding
    // names that leak windows of the default text ("demo" window).
    const r = run(
      'mcp_servers:\n  hub:\n    env:\n      my_demo_key: ${X:-sk-demo...5b4a}\n',
    );
    expect(r.status).toBe(WARN);
    const out = JSON.stringify(r) + (r.detail || '') + (r.hint || '');
    expect(out).toContain('name withheld');
    const secret = 'sk-demo...5b4a';
    const leaked = Array.from({ length: secret.length - 3 }, (_, i) => i)
      .filter((i) => out.includes(secret.slice(i, i + 4)));
    expect(leaked).toEqual([]);
  });

  it('passes when there is no config', () => {
    expect(checkConfigCredentials({ HERMES_CONFIG: config }).status).toBe(PASS);
  });
});
