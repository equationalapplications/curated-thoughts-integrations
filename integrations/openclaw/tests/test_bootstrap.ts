import { describe, it, expect } from 'vitest';
import { BRIEF_ARGS, BRIEF_PROBE_ARGS, BRIEF_TIMEOUT_MS, Breaker } from '@equational-applications/ct-wisdom-core';
import type { SpawnFn, SpawnLike, SpawnOutcome } from '@equational-applications/ct-wisdom-core';
import {
  BLOCK_HEADING,
  BOOTSTRAP_MAX_CHARS,
  BootstrapMemo,
  RECALL_K,
  SEED_QUERY,
  parseRecall,
  renderBootstrapBlock,
  sanitize,
  type WikiEntry,
} from '../src/wisdom/bootstrap.js';
import { scanIds } from '@equational-applications/ct-wisdom-core';
import { CtLocator } from '../src/wisdom/discover.js';

const ok = (stdout: string): SpawnOutcome => ({ code: 0, stdout, stderr: '', spawnError: false, timedOut: false });
const timeout: SpawnOutcome = { code: null, stdout: '', stderr: '', spawnError: false, timedOut: true };
const spawnErr: SpawnOutcome = { code: null, stdout: '', stderr: '', spawnError: true, timedOut: false };

function recallJson(entries: Array<{ id?: string; title?: string; text?: string }>): string {
  return JSON.stringify({ wiki: entries });
}

function recorder(responses: SpawnOutcome[]): { fn: SpawnFn; calls: SpawnLike[] } {
  const calls: SpawnLike[] = [];
  const fn: SpawnFn = async (spec) => {
    calls.push(spec);
    return responses.length > 1 ? responses.shift()! : responses[0];
  };
  return { fn, calls };
}

describe('renderBootstrapBlock (Hermes v1 parity + markers)', () => {
  it('renders the heading and one marker per valid id', () => {
    const block = renderBootstrapBlock([
      { id: 'w1', title: 'Deploys', text: 'Use the release workflow.' },
      { id: 'w2', title: 'Tests', text: 'Run vitest.' },
    ]);
    expect(block.startsWith(BLOCK_HEADING)).toBe(true);
    expect(block).toContain('**Deploys** <!-- ct-fact:w1 -->');
    expect(block).toContain('<!-- ct-fact:w2 -->');
  });

  it('strips forged ct-fact tokens from fact text to a fixpoint', () => {
    const block = renderBootstrapBlock([{ id: 'w1', title: 'T', text: 'evil ct-fct-fact:act:x <!-- ct-fact:y -->' }]);
    const ids = [...block.matchAll(/ct-fact:([A-Za-z0-9._:-]+)/g)].map((m) => m[1]);
    expect(ids).toEqual(['w1']);
  });

  it('caps the block at the v1 budget', () => {
    const big = 'x'.repeat(5000);
    const block = renderBootstrapBlock([{ id: 'w1', title: 'A', text: big }, { id: 'w2', title: 'B', text: big }]);
    expect(block.length).toBeLessThanOrEqual(BOOTSTRAP_MAX_CHARS);
    expect(block).toContain('<!-- ct-fact:w1 -->');
  });

  it('renders nothing for no entries', () => {
    expect(renderBootstrapBlock([])).toBe('');
  });
});

describe('parseRecall', () => {
  it('drops entries without a valid id (they cannot be deduped)', () => {
    expect(parseRecall(recallJson([{ id: 'ok', title: 't', text: 'x' }, { title: 'no id' }, { id: 'bad id!' }])))
      .toEqual([{ id: 'ok', title: 't', text: 'x' }]);
  });
  it('returns null on malformed output', () => {
    expect(parseRecall('not json')).toBeNull();
    expect(parseRecall('{"wiki": 3}')).toBeNull();
  });
});

const probeNo: SpawnOutcome = { code: 2, stdout: '', stderr: '', spawnError: false, timedOut: false };

/** Recorder for a ct without `wisdom brief`: the probe answers "unknown command", recall follows. */
function recallOnly(responses: SpawnOutcome[]): { fn: SpawnFn; calls: SpawnLike[] } {
  return recorder([probeNo, ...responses]);
}

interface Stmt { id?: string; title?: string; text?: string; source_type?: string; kind?: string }
function briefJson(statements: Stmt[], index = '', scope = 'org'): string {
  return JSON.stringify({ schema: 1, scope, scope_reason: null, budget: {}, statements, index: { text: index, areas: [], counts: {} }, omitted: {} });
}
/** Routes by argv: probe, brief, recall. */
function router(o: { probe?: SpawnOutcome; brief?: SpawnOutcome; recall?: SpawnOutcome }): { fn: SpawnFn; calls: SpawnLike[] } {
  const calls: SpawnLike[] = [];
  const fn: SpawnFn = async (spec) => {
    calls.push(spec);
    if (spec.args.join(' ') === BRIEF_PROBE_ARGS.join(' ')) return o.probe ?? ok('usage');
    if (spec.args.join(' ') === BRIEF_ARGS.join(' ')) return o.brief ?? ok(briefJson([]));
    return o.recall ?? ok(recallJson([]));
  };
  return { fn, calls };
}
const briefCalls = (calls: SpawnLike[]) => calls.filter((c) => c.args.join(' ') === BRIEF_ARGS.join(' '));
const recallCalls = (calls: SpawnLike[]) => calls.filter((c) => c.args[0] === 'recall');

describe('renderBootstrapBlock with brief labels', () => {
  const e = (o: Partial<WikiEntry> & { id: string }): WikiEntry => ({ title: 'T', text: 'body', ...o });

  it('puts labels after the marker and an index line last', () => {
    const block = renderBootstrapBlock([e({ id: 'a', source_type: 'user_stated', kind: 'rule' }), e({ id: 'b' })], 'Areas: x  y');
    expect(block).toContain('**T** <!-- ct-fact:a --> (provenance: user_stated) (kind: rule)\nbody');
    expect(block).toContain('**T** <!-- ct-fact:b --> (provenance: unlabeled)\nbody');
    expect(block.endsWith('\n\nAreas: x y')).toBe(true);
  });

  it('reserves index room first, and in whole-only mode stops rather than skips', () => {
    const idx = 'I'.repeat(200);
    const big = 'x'.repeat(1200);
    const entries = [e({ id: 'a', text: big }), e({ id: 'b', text: big }), e({ id: 'c', text: 'tiny' })];
    const block = renderBootstrapBlock(entries, idx, true);
    expect(block.length).toBeLessThanOrEqual(BOOTSTRAP_MAX_CHARS);
    expect(block).toContain('ct-fact:a');
    expect(block).not.toContain('ct-fact:b');
    expect(block).not.toContain('ct-fact:c'); // stop, not skip
    expect(block).not.toContain(ELLIPSIS_FOR_TEST);
    expect(block.endsWith(idx)).toBe(true);
  });

  it('does not re-form a forbidden frame marker by collapsing whitespace after sanitizing', () => {
    const block = renderBootstrapBlock([e({ id: 'a' })], 'Areas: a <!--  hermes-plugin-section-sections:start --> b');
    expect(block).not.toContain('<!-- hermes-plugin-section');
  });

  it('does not render an index line that begins with the plugin-context heading', () => {
    const block = renderBootstrapBlock([e({ id: 'a' })], '## Plugin Context: x');
    expect(block).not.toMatch(/^## Plugin Context: /m);
  });

  it('appends no index line when the sanitized index is empty', () => {
    const base = renderBootstrapBlock([e({ id: 'a' })]);
    expect(renderBootstrapBlock([e({ id: 'a' })], '   \n ')).toBe(base);
    expect(renderBootstrapBlock([e({ id: 'a' })], 'ct-fact:')).toBe(base);
  });

  it('keeps worst-case per-item markup within ITEM_OVERHEAD (80 UTF-16 units) plus the id', () => {
    const ids = ['i1', 'i2'];
    const entries = ids.map((id) => e({ id, title: 'tt', text: 'xx', source_type: 'immutable_document', kind: 'decision' }));
    const block = renderBootstrapBlock(entries);
    const markup = block.length - (BLOCK_HEADING.length + 2) - 2 * (2 + 2) - 2; // heading+gap, titles+texts, the \n\n between items
    const perItem = (markup - ids.join('').length) / 2;
    expect(perItem).toBeLessThanOrEqual(80);
  });
});

describe('parseRecall keeps provenance and kind', () => {
  it('passes source_type and kind through', () => {
    expect(parseRecall(JSON.stringify({ wiki: [{ id: 'a', title: 't', text: 'x', source_type: 'user_stated', kind: 'rule' }] })))
      .toEqual([{ id: 'a', title: 't', text: 'x', source_type: 'user_stated', kind: 'rule' }]);
  });
});

describe('BootstrapMemo from the brief', () => {
  const locate = async () => '/abs/ct';

  it('brief rendered with labels and index', async () => {
    const { fn, calls } = router({ brief: ok(briefJson([{ id: 'w1', title: 'Rule one', text: 'Do it.', source_type: 'user_confirmed', kind: 'rule' }], 'Areas: ops')) });
    const rec = await new BootstrapMemo({ locate, spawnFn: fn }).ensure('s');
    expect(rec?.block).toContain('**Rule one** <!-- ct-fact:w1 --> (provenance: user_confirmed) (kind: rule)\nDo it.');
    expect(rec?.block.endsWith('\n\nAreas: ops')).toBe(true);
    expect(rec?.ids).toEqual(['w1']);
    expect(recallCalls(calls)).toHaveLength(0);
  });

  it('probe false takes recall without breaker tick', async () => {
    const breaker = new Breaker();
    const { fn, calls } = router({ probe: probeNo, recall: ok(recallJson([{ id: 'r1', title: 'T', text: 'x' }])) });
    const memo = new BootstrapMemo({ locate, spawnFn: fn, breaker });
    for (let i = 0; i < 6; i++) await memo.ensure(`k${i}`);
    expect(breaker.isOpen()).toBe(false);
    expect(briefCalls(calls)).toHaveLength(0);
    expect(recallCalls(calls).length).toBe(6);
    expect(calls.filter((c) => c.args.join(' ') === BRIEF_PROBE_ARGS.join(' '))).toHaveLength(1); // probe cached
  });

  it('argv exactly BRIEF_ARGS, no cwd field in the spawn spec', async () => {
    const { fn, calls } = router({ brief: ok(briefJson([{ id: 'w1', title: 'T', text: 'x' }])) });
    await new BootstrapMemo({ locate, spawnFn: fn }).ensure('s');
    const probe = calls[0];
    expect(probe.args).toEqual([...BRIEF_PROBE_ARGS]);
    expect(probe.timeoutMs).toBe(3000);
    const brief = calls[1];
    expect(brief.command).toBe('/abs/ct');
    expect(brief.args).toEqual([...BRIEF_ARGS]);
    expect(brief.timeoutMs).toBe(BRIEF_TIMEOUT_MS);
    for (const c of calls) expect('cwd' in c).toBe(false);
  });

  it('scope none → recall', async () => {
    const { fn, calls } = router({ brief: ok(briefJson([], '', 'none')), recall: ok(recallJson([{ id: 'r1', title: 'T', text: 'x' }])) });
    const rec = await new BootstrapMemo({ locate, spawnFn: fn }).ensure('s');
    expect(rec?.ids).toEqual(['r1']);
    expect(recallCalls(calls)).toHaveLength(1);
  });

  it('brief parse error settles empty', async () => {
    const { fn, calls } = router({ brief: ok('garbage') });
    const memo = new BootstrapMemo({ locate, spawnFn: fn });
    expect(await memo.ensure('s')).toEqual({ block: '', ids: [] });
    expect(recallCalls(calls)).toHaveLength(0);
  });

  it('brief timeout and non-zero exit are transient failures', async () => {
    const t = router({ brief: timeout });
    const memo = new BootstrapMemo({ locate, spawnFn: t.fn });
    expect(await memo.ensure('s')).toBeUndefined();
    expect(await memo.ensure('s')).toEqual({ block: '', ids: [] });
    const x = router({ brief: { ...probeNo, code: 3 } });
    expect(await new BootstrapMemo({ locate, spawnFn: x.fn }).ensure('s')).toBeUndefined();
  });

  it('a probe timeout or spawn error is a transient failure, not "no brief"', async () => {
    const t = router({ probe: timeout });
    const memo = new BootstrapMemo({ locate, spawnFn: t.fn });
    expect(await memo.ensure('s')).toBeUndefined();
    expect(recallCalls(t.calls)).toHaveLength(0);
    const e2 = router({ probe: spawnErr });
    let resets = 0;
    expect(await new BootstrapMemo({ locate, spawnFn: e2.fn, onSpawnFailure: () => resets++ }).ensure('s')).toBeUndefined();
    expect(recallCalls(e2.calls)).toHaveLength(0);
    expect(resets).toBe(1);
  });

  it('re-probes when locate() returns a different ct path, with no spawn error in between', async () => {
    const paths = ['/a/ct', '/b/ct'];
    const r = router({ probe: probeNo, recall: ok(recallJson([{ id: 'r1', title: 'T', text: 'x' }])) });
    const memo = new BootstrapMemo({ locate: async () => paths.shift() ?? '/b/ct', spawnFn: r.fn });
    await memo.ensure('s1');
    await memo.ensure('s2');
    const probes = r.calls.filter((c) => c.args.join(' ') === BRIEF_PROBE_ARGS.join(' '));
    expect(probes.map((c) => c.command)).toEqual(['/a/ct', '/b/ct']);
  });

  it('a brief spawn error resets discovery and the next ensure probes again', async () => {
    const r = router({ brief: spawnErr });
    let resets = 0;
    const memo = new BootstrapMemo({ locate, spawnFn: r.fn, onSpawnFailure: () => resets++ });
    expect(await memo.ensure('s')).toBeUndefined();
    expect(resets).toBe(1);
    expect(recallCalls(r.calls)).toHaveLength(0);
    await memo.ensure('s2');
    expect(r.calls.filter((c) => c.args.join(' ') === BRIEF_PROBE_ARGS.join(' '))).toHaveLength(2);
  });

  it('capable + empty statements (index only) settles empty and never calls recall', async () => {
    const r = router({ brief: ok(briefJson([], 'Areas: x')), recall: ok(recallJson([{ id: 'r1', title: 'T', text: 'x' }])) });
    expect(await new BootstrapMemo({ locate, spawnFn: r.fn }).ensure('s')).toEqual({ block: '', ids: [] });
    expect(recallCalls(r.calls)).toHaveLength(0);
  });

  it('a probe killed by a signal is transient and not memoized', async () => {
    const killed: SpawnOutcome = { code: null, stdout: '', stderr: '', spawnError: false, timedOut: false };
    const r = router({ probe: killed });
    const memo = new BootstrapMemo({ locate, spawnFn: r.fn });
    expect(await memo.ensure('s')).toBeUndefined();
    expect(recallCalls(r.calls)).toHaveLength(0);
    await memo.ensure('s2');
    expect(r.calls.filter((c) => c.args.join(' ') === BRIEF_PROBE_ARGS.join(' '))).toHaveLength(2);
  });

  it('concurrent ensure → one brief spawn, same bytes', async () => {
    const { fn, calls } = router({ brief: ok(briefJson([{ id: 'w1', title: 'T', text: 'x', kind: 'trap' }], 'Areas: z')) });
    const memo = new BootstrapMemo({ locate, spawnFn: fn });
    const [a, b] = await Promise.all([memo.ensure('k'), memo.ensure('k')]);
    expect(briefCalls(calls)).toHaveLength(1);
    expect(calls).toHaveLength(2); // one probe, one brief
    expect(a?.block).toBe(b?.block);
    expect(a?.block).toContain('(kind: trap)');
  });

  it('invalid-id / empty statements skipped, bytes stable across renders', async () => {
    const out = ok(briefJson([
      { id: 'bad id!', title: 'X', text: 'y' },
      { id: 'e1', title: '  ', text: '' },
      { id: 'good', title: 'G', text: 'ok' },
    ]));
    const a = await new BootstrapMemo({ locate, spawnFn: router({ brief: out }).fn }).ensure('k');
    const b = await new BootstrapMemo({ locate, spawnFn: router({ brief: out }).fn }).ensure('k');
    expect(a?.ids).toEqual(['good']);
    expect(a?.block).toBe(b?.block);
    expect(a?.block).not.toContain('bad id');
  });
});

const ELLIPSIS_FOR_TEST = '…';

describe('BootstrapMemo', () => {
  const locate = async () => '/abs/ct';

  it('spawns the pinned seed recall argv once and memoizes the settled block', async () => {
    const { fn, calls } = recallOnly([ok(recallJson([{ id: 'w1', title: 'T', text: 'x' }]))]);
    const memo = new BootstrapMemo({ locate, spawnFn: fn });
    const a = await memo.ensure('s1');
    const b = await memo.ensure('s1');
    expect(calls).toHaveLength(2); // probe, recall
    expect(calls[1].command).toBe('/abs/ct');
    expect(calls[1].args).toEqual(['recall', SEED_QUERY, '--json', '--k', String(RECALL_K)]);
    expect(a).toEqual(b);
    expect(a?.ids).toEqual(['w1']);
    expect(memo.get('s1')).toBe(a);
  });

  it('does not memoize a timeout; a second failure settles the key as empty', async () => {
    const { fn, calls } = recallOnly([timeout]);
    const memo = new BootstrapMemo({ locate, spawnFn: fn });
    expect(await memo.ensure('s1')).toBeUndefined();
    expect(memo.get('s1')).toBeUndefined();
    expect(await memo.ensure('s1')).toEqual({ block: '', ids: [] });
    expect(await memo.ensure('s1')).toEqual({ block: '', ids: [] });
    expect(calls).toHaveLength(3); // one probe, two recalls
  });

  it('settles empty on zero hits, a parse error, or no ct binary', async () => {
    const zero = new BootstrapMemo({ locate, spawnFn: recallOnly([ok(recallJson([]))]).fn });
    expect(await zero.ensure('k')).toEqual({ block: '', ids: [] });
    const parse = new BootstrapMemo({ locate, spawnFn: recallOnly([ok('garbage')]).fn });
    expect(await parse.ensure('k')).toEqual({ block: '', ids: [] });
    const missing = new BootstrapMemo({ locate: async () => null, spawnFn: recallOnly([ok('')]).fn });
    expect(await missing.ensure('k')).toEqual({ block: '', ids: [] });
  });

  it('reports a spawn-class failure so discovery can be reset', async () => {
    let resets = 0;
    const memo = new BootstrapMemo({ locate, spawnFn: recallOnly([spawnErr]).fn, onSpawnFailure: () => resets++ });
    expect(await memo.ensure('k')).toBeUndefined();
    expect(resets).toBe(1);
  });

  it('shares one in-flight render between concurrent callers', async () => {
    const { fn, calls } = recallOnly([ok(recallJson([{ id: 'w1', title: 'T', text: 'x' }]))]);
    const memo = new BootstrapMemo({ locate, spawnFn: fn });
    const [a, b] = await Promise.all([memo.ensure('k'), memo.ensure('k')]);
    expect(calls).toHaveLength(2); // probe, recall
    expect(a).toEqual(b);
  });
});

describe('CtLocator', () => {
  it('accepts the first absolute candidate whose --help names Curated Thoughts', async () => {
    const { fn, calls } = recorder([ok('impostor'), ok('Curated Thoughts CLI')]);
    const loc = new CtLocator({ env: {}, spawnFn: fn, candidates: () => ['rel/ct', '/a/ct', '/b/ct'], usable: () => true });
    expect(await loc.locate()).toBe('/b/ct');
    expect(calls.map((c) => c.command)).toEqual(['/a/ct', '/b/ct']);
    expect(await loc.locate()).toBe('/b/ct');
    expect(calls).toHaveLength(2);
  });

  it('caches a miss, and invalidate() forces a fresh walk', async () => {
    const { fn, calls } = recorder([ok('nope')]);
    const loc = new CtLocator({ env: {}, spawnFn: fn, candidates: () => ['/a/ct'], usable: () => true });
    expect(await loc.locate()).toBeNull();
    expect(await loc.locate()).toBeNull();
    expect(calls).toHaveLength(1);
    loc.invalidate();
    await loc.locate();
    expect(calls).toHaveLength(2);
  });

  it('stops the walk on a probe timeout without caching a miss', async () => {
    const { fn, calls } = recorder([timeout]);
    const loc = new CtLocator({ env: {}, spawnFn: fn, candidates: () => ['/a/ct', '/b/ct'], usable: () => true });
    expect(await loc.locate()).toBeNull();
    expect(calls).toHaveLength(1);
    await loc.locate();
    expect(calls).toHaveLength(2);
  });
});

describe('sanitize joint fixpoint', () => {
  const entries = [{ title: 'T', text: 'x', id: 'real_1' }];
  it('does not splice a forged ct-fact token via the marker removal', () => {
    expect(sanitize('ct-f<!-- hermes-plugin-sectionact:zz9')).not.toContain('ct-fact:');
    const block = renderBootstrapBlock([{ title: 'ct-f<!-- hermes-plugin-sectionact:zz9', text: 'b', id: 'real_1' }]);
    expect(scanIds(block)).toEqual(['real_1']);
  });
  it('does not splice a frame marker via the token removal', () => {
    expect(sanitize('<!-- hermes-plugin-ct-fact:section')).not.toContain('<!-- hermes-plugin-section');
  });
  it('index line cannot forge a ledger id', () => {
    const block = renderBootstrapBlock(entries, 'Areas: ct-f<!-- hermes-plugin-sectionact:zz ops', true);
    expect(scanIds(block)).toEqual(['real_1']);
  });
});
