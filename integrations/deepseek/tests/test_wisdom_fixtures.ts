import { describe, it, expect, afterEach } from 'vitest';
import { mkdtempSync, writeFileSync, chmodSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { hasBriefCapability, probeIdentity, recallWiki, resetDiscoveryCachesForTests, runBrief } from '../src/wisdom.js';
import { realpathSync } from 'node:fs';

// POSIX-only REAL-executable fixtures — NO module mocks anywhere in this file
// (M2 cycle 3: vi.mock is file-wide-hoisted and would poison these real spawns).
const isWin = process.platform === 'win32';

function makeScript(dir: string, name: string, body: string): string {
  const p = join(dir, name);
  writeFileSync(p, `#!/bin/sh\n${body}\n`);
  chmodSync(p, 0o755);
  return p;
}

function makeNonExec(dir: string, name: string, body: string): string {
  const p = join(dir, name);
  writeFileSync(p, `#!/bin/sh\n${body}\n`);
  // deliberately NOT chmod +x
  return p;
}

describe.skipIf(isWin)('probeIdentity — real executable fixtures (POSIX)', () => {
  let dir: string;

  afterEach(() => {
    rmSync(dir, { recursive: true, force: true });
  });

  it("identifies the real ct via '#!/bin/sh' + printf identity line", () => {
    dir = mkdtempSync(join(tmpdir(), 'ct-wisdom-fixture-'));
    const ct = makeScript(dir, 'ct', "printf 'ct — headless CLI for Curated Thoughts brains\\n'");
    expect(probeIdentity(ct)).toBe('ok');
  });

  it("rejects a similarly-named imposter ('chart-testing')", () => {
    dir = mkdtempSync(join(tmpdir(), 'ct-wisdom-fixture-'));
    const ct = makeScript(dir, 'ct', "printf 'chart-testing'");
    expect(probeIdentity(ct)).toBe('reject');
  });

  it(
    'SIGKILLs a hung ct and still returns within the probe budget (wall time < 10 s)',
    { timeout: 15_000 },
    () => {
      dir = mkdtempSync(join(tmpdir(), 'ct-wisdom-fixture-'));
      // `exec` replaces the shell so the kill reaps everything — plain `sleep`
      // forks a child that inherits the pipes and keeps spawnSync blocked
      // ~30 s even after the shell is SIGKILLed (M1 cycle 3).
      const ct = makeScript(dir, 'ct', 'exec sleep 30');
      const start = Date.now();
      expect(probeIdentity(ct)).toBe('timeout');
      expect(Date.now() - start).toBeLessThan(10_000);
    },
  );

  it('a non-executable sleep fixture classifies as reject, not timeout (regression color)', () => {
    dir = mkdtempSync(join(tmpdir(), 'ct-wisdom-fixture-'));
    const p = makeNonExec(dir, 'ct', 'sleep 30');
    const start = Date.now();
    expect(probeIdentity(p)).toBe('reject');
    expect(Date.now() - start).toBeLessThan(10_000);
  });
});

describe.skipIf(isWin)('recallWiki — real executable fixtures (POSIX, no module mocks)', () => {
  let dir: string;

  afterEach(() => {
    rmSync(dir, { recursive: true, force: true });
  });

  it('a real ct printing wiki JSON yields real entries', () => {
    dir = mkdtempSync(join(tmpdir(), 'ct-wisdom-fixture-'));
    const ct = makeScript(dir, 'ct', `printf '{"wiki":[{"id":"f1","title":"T","text":"b"}]}'`);
    expect(recallWiki(ct, 'q')).toEqual({ entries: [{ title: 'T', text: 'b', id: 'f1' }], failure: null });
  });

  it('v1 amendment: an entry without a valid id is DROPPED (it cannot be deduped)', () => {
    dir = mkdtempSync(join(tmpdir(), 'ct-wisdom-fixture-'));
    const ct = makeScript(
      dir,
      'ct',
      `printf '{"wiki":[{"title":"NoId","text":"x"},{"id":"","title":"Empty","text":"y"}]}'`,
    );
    expect(recallWiki(ct, 'q')).toEqual({ entries: [], failure: null });
  });

  it('a real ct printing garbage yields the parse-error class', () => {
    dir = mkdtempSync(join(tmpdir(), 'ct-wisdom-fixture-'));
    const ct = makeScript(dir, 'ct', "printf 'garbage not json'");
    expect(recallWiki(ct, 'q')).toEqual({ entries: null, failure: null });
  });

  it(
    'a hung real ct (exec sleep 30) is SIGKILLed → timeout class in < 10 s wall',
    { timeout: 15_000 },
    () => {
      dir = mkdtempSync(join(tmpdir(), 'ct-wisdom-fixture-'));
      const ct = makeScript(dir, 'ct', 'exec sleep 30');
      const start = Date.now();
      expect(recallWiki(ct, 'q')).toEqual({ entries: null, failure: 'timeout' });
      expect(Date.now() - start).toBeLessThan(10_000);
    },
  );
});

describe.skipIf(isWin)('ct wisdom brief — real executable fixtures (POSIX, no module mocks)', () => {
  let dir: string;

  afterEach(() => {
    rmSync(dir, { recursive: true, force: true });
    resetDiscoveryCachesForTests();
  });

  const script = `
if [ "$3" = "--help" ]; then exit 0; fi
printf '{"schema":1,"scope":"repo","statements":[{"id":"b1","title":"T","text":"cwd=%s","kind":"rule"}],"index":{"text":"idx"}}' "$PWD"`;

  it('probe exit 0 -> capable; the brief runs in the session folder (a real child cwd)', () => {
    dir = realpathSync(mkdtempSync(join(tmpdir(), 'ct-wisdom-brief-')));
    const ct = makeScript(dir, 'ct', script);
    expect(hasBriefCapability(ct)).toBe(true);
    // A brain-path override in the caller's env (even "") sends ct home;
    // the dedicated fallback tests cover that, so drop them here.
    const env = { ...process.env };
    for (const k of Object.keys(env)) if (k.startsWith('CURATED_BRAIN_')) delete env[k];
    const r = runBrief(ct, { cwd: dir, env });
    expect(r.failure).toBeNull();
    expect(r.brief?.entries[0]?.text).toBe(`cwd=${dir}`);
    expect(r.brief?.index).toBe('idx');
  });

  it('a real ct that rejects `wisdom brief --help` (exit 2) is not capable', () => {
    dir = mkdtempSync(join(tmpdir(), 'ct-wisdom-brief-'));
    const ct = makeScript(dir, 'ct', 'exit 2');
    expect(hasBriefCapability(ct)).toBe(false);
  });
});
