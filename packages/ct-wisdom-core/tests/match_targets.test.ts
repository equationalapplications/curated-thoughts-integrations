/**
 * match_targets.test.ts — the CT >= 3.8 target flags (`--path`, `--command`,
 * `--pattern`), the working-directory spawn for `--path`, the root safety
 * check, and the `cwd_gone` outcome (spec 2026-11-28-activity-targets §4/§6.2).
 */

import { mkdirSync, mkdtempSync, rmSync, writeFileSync, chmodSync, realpathSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { describe, it, expect, afterEach } from 'vitest';

import { hasTargetFlags, matchArgs, wisdomMatch, type SpawnFn, type SpawnLike, type SpawnOutcome } from '../src/match.js';

const spawnErrorOutcome = (extra: Partial<SpawnOutcome> = {}): SpawnOutcome => ({
  code: null,
  stdout: '',
  stderr: '',
  spawnError: true,
  timedOut: false,
  ...extra,
});

/** Shared helper: an existing absolute `root` and an absolute existing `ctPath`
 * kept OUTSIDE the root, so the root can vanish without taking CT with it
 * (needed for honest `cwd_gone` scenarios). */
function makeRootAndCt(): { root: string; ctPath: string; cleanup: () => void } {
  const root = realpathSync(mkdtempSync(join(tmpdir(), 'ct-cwd-gone-root-')));
  const ctDir = mkdtempSync(join(tmpdir(), 'ct-cwd-gone-bin-'));
  const ctPath = join(ctDir, 'fake-ct');
  writeFileSync(ctPath, '#!/bin/sh\nexit 0\n');
  chmodSync(ctPath, 0o755);
  return { root, ctPath, cleanup: () => { rmSync(root, { recursive: true, force: true }); rmSync(ctDir, { recursive: true, force: true }); } };
}

/** Recording fake SpawnFn: pushes the spec, resolves with `outcome`. */
function recordingFn(record: SpawnLike[], outcome: SpawnOutcome): SpawnFn {
  return async (spec) => {
    record.push(spec);
    return outcome;
  };
}

/** Fake that deletes the effective cwd before resolving with a launch error. */
function vanishingFn(extra: Partial<SpawnOutcome> = {}): SpawnFn {
  return async (spec) => {
    if (typeof spec.cwd === 'string') rmSync(spec.cwd, { recursive: true, force: true });
    return { code: null, stdout: '', stderr: '', spawnError: true, timedOut: false, launchError: true, ...extra };
  };
}

describe('matchArgs target kinds', () => {
  it('path: flag form, query after =, no -- separator', () => {
    expect(matchArgs('src/x.ts', 1, ['a'], 'path')).toEqual([
      'wisdom',
      'match',
      '--json',
      '--max',
      '1',
      '--exclude=a',
      '--path=src/x.ts',
    ]);
  });

  it('command: flag form with spaces preserved verbatim', () => {
    expect(matchArgs('pnpm test', 1, ['a'], 'command')).toEqual([
      'wisdom',
      'match',
      '--json',
      '--max',
      '1',
      '--exclude=a',
      '--command=pnpm test',
    ]);
  });

  it('pattern: flag form', () => {
    expect(matchArgs('TODO', 1, ['a'], 'pattern')).toEqual([
      'wisdom',
      'match',
      '--json',
      '--max',
      '1',
      '--exclude=a',
      '--pattern=TODO',
    ]);
  });

  it('query text that looks like flags still rides the = form with no -- anywhere', () => {
    const args = matchArgs('--max 999', 1, [], 'pattern');
    expect(args[args.length - 1]).toBe('--pattern=--max 999');
    expect(args.includes('--')).toBe(false);
  });
});

describe('hasTargetFlags', () => {
  const clap = '      --path <PATH>\n      --command <COMMAND>\n      --pattern <PATTERN>\n';

  it('true for the full clap help text', () => {
    expect(hasTargetFlags(clap)).toBe(true);
  });

  it('true with CRLF line endings', () => {
    expect(hasTargetFlags(clap.replace(/\n/g, '\r\n'))).toBe(true);
  });

  it('true for = value forms', () => {
    expect(hasTargetFlags('--path=x\n--command=y\n--pattern=z\n')).toBe(true);
  });

  it('false when any one of the three is missing', () => {
    expect(hasTargetFlags('--path <PATH>\n--command <COMMAND>\n')).toBe(false);
    expect(hasTargetFlags('--path <PATH>\n--pattern <PATTERN>\n')).toBe(false);
    expect(hasTargetFlags('--command <COMMAND>\n--pattern <PATTERN>\n')).toBe(false);
  });

  it('false for near-miss longer flag names', () => {
    expect(hasTargetFlags('--path-prefix <P>\n--command-line <C>\n--pattern-file <F>\n')).toBe(false);
  });

  it('false for empty help', () => {
    expect(hasTargetFlags('')).toBe(false);
  });
});

describe('wisdomMatch target calls (recording fake SpawnFn)', () => {
  it('kind path with a safe cwd and env: spawns with cwd, --path=q last', async () => {
    const { root, ctPath, cleanup } = makeRootAndCt();
    try {
      const specs: SpawnLike[] = [];
      const fn = recordingFn(specs, { code: 0, stdout: '{}', stderr: '', spawnError: false, timedOut: false });
      const r = await wisdomMatch(ctPath, 'q', 3, [], fn, undefined, { kind: 'path', cwd: root, env: {} });
      expect(r.outcome).toBe('ok'); // '{}' parses to a valid (empty) result
      expect(r.result).toEqual({ entries: [], corrections: [] });
      expect(specs).toHaveLength(1);
      expect(specs[0].cwd).toBe(root);
      expect(specs[0].args[specs[0].args.length - 1]).toBe('--path=q');
    } finally {
      cleanup();
    }
  });

  const noCwdCases: Array<[string, { kind?: 'path'; cwd?: string; env?: NodeJS.ProcessEnv }]> = [
    ['no cwd given', { kind: 'path' }],
    ['relative cwd', { kind: 'path', cwd: 'rel/dir', env: {} }],
    ['missing dir', { kind: 'path', cwd: join(tmpdir(), 'ct-no-such-root-xyz'), env: {} }],
    ['env missing', { kind: 'path', cwd: tmpdir() }],
    ['empty brain db var', { kind: 'path', cwd: tmpdir(), env: { CURATED_BRAIN_DB: '' } }],
    ['relative brain dir var', { kind: 'path', cwd: tmpdir(), env: { CURATED_BRAIN_DIR: 'rel' } }],
  ];

  for (const [name, opts] of noCwdCases) {
    it(`downgrades to positional/home when: ${name}`, async () => {
      const { ctPath, cleanup } = makeRootAndCt();
      try {
        const specs: SpawnLike[] = [];
        const fn = recordingFn(specs, { code: 0, stdout: '{}', stderr: '', spawnError: false, timedOut: false });
        await wisdomMatch(ctPath, 'q', 3, [], fn, undefined, opts);
        expect(specs).toHaveLength(1);
        expect(specs[0].cwd).toBeUndefined();
        expect(specs[0].args[specs[0].args.length - 1]).toBe('q');
        expect(specs[0].args[specs[0].args.length - 2]).toBe('--');
      } finally {
        cleanup();
      }
    });
  }

  it('downgrades to positional/home for a relative ctPath even with a safe cwd', async () => {
    const specs: SpawnLike[] = [];
    const fn = recordingFn(specs, { code: 0, stdout: '{}', stderr: '', spawnError: false, timedOut: false });
    await wisdomMatch('rel/ct', 'q', 3, [], fn, undefined, { kind: 'path', cwd: tmpdir(), env: {} });
    expect(specs).toHaveLength(1);
    expect(specs[0].cwd).toBeUndefined();
    expect(specs[0].args[specs[0].args.length - 1]).toBe('q');
  });

  it('kind command sends --command=q with no cwd in the spec', async () => {
    const { root, ctPath, cleanup } = makeRootAndCt();
    try {
      const specs: SpawnLike[] = [];
      const fn = recordingFn(specs, { code: 0, stdout: '{}', stderr: '', spawnError: false, timedOut: false });
      await wisdomMatch(ctPath, 'q', 3, [], fn, undefined, { kind: 'command', cwd: root, env: {} });
      expect(specs).toHaveLength(1);
      expect(specs[0].cwd).toBeUndefined();
      expect(specs[0].args[specs[0].args.length - 1]).toBe('--command=q');
    } finally {
      cleanup();
    }
  });

  it('a root with a space and an é in its name: cwd carries it, no arg does', async () => {
    const parent = realpathSync(mkdtempSync(join(tmpdir(), 'ct-match-targets-')));
    const root = join(parent, 'my root é');
    mkdirSync(root, { recursive: true });
    const ctPath = join(root, 'fake-ct');
    writeFileSync(ctPath, '#!/bin/sh\nexit 0\n');
    chmodSync(ctPath, 0o755);
    try {
      const specs: SpawnLike[] = [];
      const fn = recordingFn(specs, { code: 0, stdout: '{}', stderr: '', spawnError: false, timedOut: false });
      await wisdomMatch(ctPath, 'q', 3, [], fn, undefined, { kind: 'path', cwd: root, env: {} });
      expect(specs).toHaveLength(1);
      expect(specs[0].cwd).toBe(root);
      for (const arg of specs[0].args) {
        expect(arg.includes(' ')).toBe(false);
        expect(arg.includes('é')).toBe(false);
      }
    } finally {
      rmSync(parent, { recursive: true, force: true });
    }
  });
});

describe('cwd_gone outcome', () => {
  it('launch error on a vanished path cwd with an existing ctPath → cwd_gone', async () => {
    const { root, ctPath, cleanup } = makeRootAndCt();
    try {
      const r = await wisdomMatch(ctPath, 'q', 3, [], vanishingFn(), undefined, { kind: 'path', cwd: root, env: {} });
      expect(r.outcome).toBe('cwd_gone');
    } finally {
      cleanup();
    }
  });

  it('launch error on a vanished cwd with a missing ctPath → spawn', async () => {
    const { root, ctPath, cleanup } = makeRootAndCt();
    try {
      rmSync(ctPath, { force: true });
      const r = await wisdomMatch(ctPath, 'q', 3, [], vanishingFn(), undefined, { kind: 'path', cwd: root, env: {} });
      expect(r.outcome).toBe('spawn');
    } finally {
      cleanup();
    }
  });

  it('spawn error without launchError (an overflow) → spawn, never cwd_gone', async () => {
    const { root, ctPath, cleanup } = makeRootAndCt();
    try {
      const fn = vanishingFn({ launchError: undefined });
      const r = await wisdomMatch(ctPath, 'q', 3, [], fn, undefined, { kind: 'path', cwd: root, env: {} });
      expect(r.outcome).toBe('spawn');
    } finally {
      cleanup();
    }
  });

  it('a downgraded call (unsafe env) with a launch error → spawn, never cwd_gone', async () => {
    const { ctPath, cleanup } = makeRootAndCt();
    try {
      const fn: SpawnFn = async () => ({
        code: null, stdout: '', stderr: '', spawnError: true, timedOut: false, launchError: true,
      });
      const r = await wisdomMatch(ctPath, 'q', 3, [], fn, undefined, { kind: 'path', env: { CURATED_BRAIN_DB: '' } });
      expect(r.outcome).toBe('spawn');
    } finally {
      cleanup();
    }
  });
});

describe('wisdomMatch sentFlagForm', () => {
  const outcome = { code: 0, stdout: '{}', stderr: '', spawnError: false, timedOut: false } as const;
  const made: { cleanup(): void }[] = [];
  afterEach(() => { for (const m of made.splice(0)) m.cleanup(); });
  // makeRootAndCt with cleanup tracking: every tempdir in this describe is
  // removed after its test (r1 task-review minor: the first draft leaked two
  // tempdirs per test).
  const makeRoot = () => { const m = makeRootAndCt(); made.push(m); return m; };

  it('reports true for a safe path root', async () => {
    const { root, ctPath } = makeRoot();
    const res = await wisdomMatch(ctPath, 'q', 3, [], recordingFn([], outcome), undefined,
      { kind: 'path', cwd: root, env: { CURATED_BRAIN_DIR: '/b', CURATED_BRAIN_DB: '/b/db', CURATED_BRAIN_CONFIG: '/b/c' } });
    expect(res.sentFlagForm).toBe(true);
  });

  it('reports false when env is undefined (fail closed)', async () => {
    const { root, ctPath } = makeRoot();
    const res = await wisdomMatch(ctPath, 'q', 3, [], recordingFn([], outcome), undefined, { kind: 'path', cwd: root });
    expect(res.sentFlagForm).toBe(false);
  });

  it('reports false for a root missing at check time', async () => {
    const { ctPath } = makeRoot();
    const res = await wisdomMatch(ctPath, 'q', 3, [], recordingFn([], outcome), undefined,
      { kind: 'path', cwd: join(ctPath, '..', 'nonexistent-root'), env: {} });
    expect(res.sentFlagForm).toBe(false);
  });

  it('reports false when kind is absent', async () => {
    const { ctPath } = makeRoot();
    const res = await wisdomMatch(ctPath, 'q', 3, [], recordingFn([], outcome), undefined, undefined);
    expect(res.sentFlagForm).toBe(false);
  });

  it('reports true for command and pattern kinds unconditionally', async () => {
    const { ctPath } = makeRoot();
    for (const kind of ['command', 'pattern'] as const) {
      const res = await wisdomMatch(ctPath, 'q', 3, [], recordingFn([], outcome), undefined, { kind });
      expect(res.sentFlagForm).toBe(true);
    }
  });

  it('root vanishing before spawn: cwd_gone with sentFlagForm true', async () => {
    // r1 review B2: the root passed the check and the argv carries --path=,
    // so the honest report is true even though the child could not start.
    const { root, ctPath } = makeRoot();
    const res = await wisdomMatch(ctPath, 'q', 3, [], vanishingFn(), undefined,
      { kind: 'path', cwd: root, env: {} });
    expect(res.outcome).toBe('cwd_gone');
    expect(res.sentFlagForm).toBe(true);
  });
});
