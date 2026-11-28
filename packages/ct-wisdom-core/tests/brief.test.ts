import { describe, it, expect } from 'vitest';
import { mkdtempSync, mkdirSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  PROVENANCE_VOCAB,
  FACT_KINDS,
  BRIEF_ARGS,
  BRIEF_PROBE_ARGS,
  BRIEF_SCHEMA,
  BRIEF_TIMEOUT_MS,
  BRAIN_PATH_VARS,
  labelSuffix,
  parseBrief,
  briefCwd,
  classifyBriefSpawnError,
} from '../src/index.js';

const here = dirname(fileURLToPath(import.meta.url));

describe('constants', () => {
  it('match the contract', () => {
    expect([...PROVENANCE_VOCAB]).toEqual(['librarian_inferred', 'user_stated', 'user_confirmed', 'immutable_document']);
    expect([...FACT_KINDS]).toEqual(['rule', 'decision', 'lesson', 'trap']);
    expect([...BRIEF_ARGS]).toEqual(['wisdom', 'brief', '--json']);
    expect([...BRIEF_PROBE_ARGS]).toEqual(['wisdom', 'brief', '--help']);
    expect(BRIEF_SCHEMA).toBe(1);
    expect(BRIEF_TIMEOUT_MS).toBe(5000);
    expect([...BRAIN_PATH_VARS]).toEqual(['CURATED_BRAIN_DIR', 'CURATED_BRAIN_DB', 'CURATED_BRAIN_CONFIG']);
  });
});

describe('labelSuffix', () => {
  it('vocab and kind', () => {
    expect(labelSuffix('user_stated', 'rule')).toBe(' (provenance: user_stated) (kind: rule)');
    expect(labelSuffix('stated', null)).toBe(' (provenance: unlabeled)');
    expect(labelSuffix('', 'bogus')).toBe(' (provenance: unlabeled)');
    expect(labelSuffix(null, 'trap')).toBe(' (provenance: unlabeled) (kind: trap)');
    expect(labelSuffix(undefined, undefined)).toBe(' (provenance: unlabeled)');
    expect(labelSuffix(5, {})).toBe(' (provenance: unlabeled)');
  });
  it('collapses newlines and whitespace', () => {
    expect(labelSuffix('user_stated\n', 'rule\n')).toBe(' (provenance: user_stated) (kind: rule)');
    expect(labelSuffix('  user_stated ', ' rule')).toBe(' (provenance: user_stated) (kind: rule)');
  });
  it('strips forged markers', () => {
    expect(labelSuffix('ct-fact:x', null)).not.toContain('ct-fact:');
    // W3: the allowlist is checked on the trimmed RAW value, so a splice is never repaired into a valid label
    expect(labelSuffix('user_stated', 'ru' + 'ct-fact:' + 'le')).toBe(' (provenance: user_stated)');
    expect(labelSuffix('user_ct-fact:confirmed', null)).toBe(' (provenance: unlabeled)');
    expect(labelSuffix('user_stated', 'ru<!-- ct-fact:x -->le')).toBe(' (provenance: user_stated)');
  });
  it('every vocab x kind combination', () => {
    for (const p of PROVENANCE_VOCAB) for (const k of FACT_KINDS) {
      expect(labelSuffix(p, k)).toBe(` (provenance: ${p}) (kind: ${k})`);
    }
  });
});

describe('parseBrief', () => {
  it('parses a real ct sample', () => {
    const raw = readFileSync(join(here, 'fixtures', 'brief_sample.json'), 'utf8');
    const brief = parseBrief(raw);
    expect(brief).not.toBeNull();
    const data = JSON.parse(raw);
    expect(brief!.scope).toBe(data.scope);
    expect(brief!.entries.length).toBeGreaterThan(0);
    expect(brief!.entries.length).toBe(data.statements.length);
    expect(brief!.index).toBe(data.index.text);
    for (const e of brief!.entries) {
      expect(typeof e.id).toBe('string');
      expect(typeof e.title).toBe('string');
      expect(typeof e.text).toBe('string');
    }
    expect(brief!.entries.some((e) => e.kind !== undefined)).toBe(true);
    expect(brief!.entries.some((e) => e.source_type !== undefined)).toBe(true);
  });
  it('schema 2 -> null', () => {
    expect(parseBrief(JSON.stringify({ schema: 2, scope: 'repo', statements: [], index: { text: '' } }))).toBeNull();
  });
  it('malformed -> null', () => {
    expect(parseBrief('not json')).toBeNull();
    expect(parseBrief('[]')).toBeNull();
    expect(parseBrief(JSON.stringify({ schema: 1, statements: [] }))).toBeNull();
    expect(parseBrief(JSON.stringify({ schema: 1, scope: 'repo', statements: 'x' }))).toBeNull();
  });
  it('drops invalid id and empty statements, keeps others', () => {
    const b = parseBrief(JSON.stringify({
      schema: 1, scope: 'repo',
      statements: [
        { id: 'bad id!', title: 't', text: 'x' },
        { id: 'abc123', title: ' ', text: '' },
        { id: 'abc124', title: 'T', text: 'X', source_type: 'user_stated', kind: 'rule' },
        { id: 'abc125', title: 'T2', text: 'X2', source_type: 7, kind: null },
        'junk',
      ],
      index: { text: 'idx' },
    }));
    expect(b!.entries.map((e) => e.id)).toEqual(['abc124', 'abc125']);
    expect(b!.entries[0].kind).toBe('rule');
    expect(b!.entries[1].kind).toBeUndefined();
    expect(b!.entries[1].source_type).toBeUndefined();
    expect(b!.index).toBe('idx');
  });
  it('missing index -> empty string', () => {
    expect(parseBrief(JSON.stringify({ schema: 1, scope: 'none', statements: [] }))!.index).toBe('');
  });
});

describe('briefCwd', () => {
  const home = '/home/someone';
  const dir = mkdtempSync(join(tmpdir(), 'ctbrief-'));
  it('uses an absolute existing dir', () => {
    expect(briefCwd(dir, '/usr/bin/ct', {}, home)).toBe(dir);
  });
  it('relative brain env var -> home', () => {
    expect(briefCwd(dir, '/usr/bin/ct', { CURATED_BRAIN_DIR: 'rel/brain' }, home)).toBe(home);
    expect(briefCwd(dir, '/usr/bin/ct', { CURATED_BRAIN_DB: 'x.db' }, home)).toBe(home);
    expect(briefCwd(dir, '/usr/bin/ct', { CURATED_BRAIN_CONFIG: 'c.toml' }, home)).toBe(home);
  });
  it('a set but empty brain var -> home (CT resolves it against the working folder)', () => {
    for (const name of ['CURATED_BRAIN_DIR', 'CURATED_BRAIN_DB', 'CURATED_BRAIN_CONFIG']) {
      expect(briefCwd(dir, '/usr/bin/ct', { [name]: '' }, home)).toBe(home);
    }
  });
  it('an absolute or unset brain var is fine', () => {
    expect(briefCwd(dir, '/usr/bin/ct', { CURATED_BRAIN_DIR: '/abs' }, home)).toBe(dir);
    expect(briefCwd(dir, '/usr/bin/ct', { CURATED_BRAIN_DIR: undefined }, home)).toBe(dir);
  });
  it('relative ctPath -> home', () => {
    expect(briefCwd(dir, 'ct', {}, home)).toBe(home);
  });
  it('missing, relative, null or non-directory -> home', () => {
    expect(briefCwd(join(dir, 'nope'), '/usr/bin/ct', {}, home)).toBe(home);
    expect(briefCwd('rel', '/usr/bin/ct', {}, home)).toBe(home);
    expect(briefCwd(null, '/usr/bin/ct', {}, home)).toBe(home);
    expect(briefCwd('', '/usr/bin/ct', {}, home)).toBe(home);
  });
  it('dir with space and e-acute is unchanged', () => {
    const odd = join(dir, 'my proj é');
    mkdirSync(odd);
    expect(briefCwd(odd, '/usr/bin/ct', {}, home)).toBe(odd);
  });
});

describe('classifyBriefSpawnError', () => {
  const home = '/home/someone';
  const enoent = Object.assign(new Error('spawn ct ENOENT'), { code: 'ENOENT' });
  it('vanished cwd -> exit', () => {
    expect(classifyBriefSpawnError(enoent, join(tmpdir(), 'ctbrief-vanished-xyz'), home)).toBe('exit');
  });
  it('missing binary with existing cwd -> spawn', () => {
    expect(classifyBriefSpawnError(enoent, tmpdir(), home)).toBe('spawn');
  });
  it('cwd === home -> spawn', () => {
    expect(classifyBriefSpawnError(enoent, join(tmpdir(), 'gone-home'), join(tmpdir(), 'gone-home'))).toBe('spawn');
  });
  it('other errors -> spawn', () => {
    expect(classifyBriefSpawnError(new Error('x'), join(tmpdir(), 'gone'), home)).toBe('spawn');
    expect(classifyBriefSpawnError(null, join(tmpdir(), 'gone'), home)).toBe('spawn');
  });
});
