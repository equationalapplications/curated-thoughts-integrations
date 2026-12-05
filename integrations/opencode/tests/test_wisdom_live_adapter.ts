/**
 * test_wisdom_live_adapter.ts — unit suite for the OpenCode HostAdapter binding
 * (leg spec 2026-10-16, LD2/LD5/LD6/LD7/LD9). Spawns, history and session
 * lookups are injected; no real `ct` or host runs here.
 */

import { mkdirSync, mkdtempSync, realpathSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { describe, it, expect, vi, afterEach } from 'vitest';

import {
  BOOT_MARKER,
  LIVE_MARKER,
  OpenCodeWisdomAdapter,
  isOurPart,
  isRecallToolName,
  partId,
  runToolResult,
  runUserTurn,
  userQueryText,
  type AdapterDeps,
  type HistoryRow,
} from '../src/wisdom-live/adapter.js';
import { Breaker, type SpawnFn, type SpawnOutcome } from '@equational-applications/ct-wisdom-core';

function out(o: Partial<SpawnOutcome>): SpawnOutcome {
  return {
    code: o.code ?? 0,
    stdout: o.stdout ?? '',
    stderr: o.stderr ?? '',
    spawnError: o.spawnError ?? false,
    timedOut: o.timedOut ?? false,
    ...(o.aborted !== undefined ? { aborted: o.aborted } : {}),
    ...(o.launchError !== undefined ? { launchError: o.launchError } : {}),
  };
}

const matchStdout = (ids: string[]) =>
  JSON.stringify({ entries: ids.map((id) => ({ id, title: `T ${id}`, text: `fact ${id}` })), corrections: [] });

function make(over: Partial<AdapterDeps> & { rows?: Record<string, HistoryRow[]>; parents?: Record<string, string | undefined>; match?: string[] } = {}) {
  const spawns: Array<{ args: string[] }> = [];
  const rows = over.rows ?? {};
  const spawnFn: SpawnFn =
    over.spawnFn ??
    ((spec) => {
      spawns.push({ args: spec.args });
      if (spec.args.includes('--help')) return Promise.resolve(out({}));
      return Promise.resolve(out({ stdout: matchStdout(over.match ?? []) }));
    });
  const a = new OpenCodeWisdomAdapter({
    env: {},
    discover: over.discover ?? (() => ({ path: '/bin/ct', failure: null })),
    fetchHistory: over.fetchHistory ?? (async (id) => rows[id] ?? []),
    fetchSession:
      over.fetchSession ??
      (async (id) => (over.parents && id in over.parents ? { parentID: over.parents[id] } : { })),
    spawnFn,
    ...(over.now ? { now: over.now } : {}),
  });
  return { a, spawns, rows };
}

const userRow = (...parts: unknown[]): HistoryRow => ({ info: { role: 'user' }, parts });
const asstRow = (...parts: unknown[]): HistoryRow => ({ info: { role: 'assistant' }, parts });
const text = (t: string, extra: Record<string, unknown> = {}) => ({ type: 'text', text: t, ...extra });
const livePart = (ids: string[]) =>
  text(`block ${ids.map((i) => `<!-- ct-fact:${i} -->`).join(' ')}\n\n${LIVE_MARKER}`, { synthetic: true });
const bootPart = (ids: string[]) =>
  text(`boot ${ids.map((i) => `<!-- ct-fact:${i} -->`).join(' ')}\n\n${BOOT_MARKER}`, { synthetic: true });
const toolPart = (output: string) => ({ type: 'tool', tool: 'x', state: { status: 'completed', output } });

const recallText = (ids: string[], extra: Record<string, unknown> = {}) =>
  JSON.stringify({ ...extra, wiki_entries: ids.map((id) => ({ id, title: `T ${id}`, text: `body ${id}` })) });
const mcpResult = (t: string) => ({ content: [{ type: 'text', text: t }], structuredContent: { keep: true } });

describe('isRecallToolName (H6)', () => {
  it('matches the OpenCode MCP name and the Hermes form, never get_wiki_entry', () => {
    expect(isRecallToolName('curated-thoughts_curated_recall_context')).toBe(true);
    expect(isRecallToolName('mcp__curated-thoughts__curated_recall_context')).toBe(true);
    expect(isRecallToolName('curated_recall_context')).toBe(true);
    expect(isRecallToolName('curated-thoughts_curated_get_wiki_entry')).toBe(false);
    expect(isRecallToolName('curated-thoughts_curated_recall_contextual')).toBe(false);
    expect(isRecallToolName('xcurated_recall_context')).toBe(false);
    expect(isRecallToolName(undefined)).toBe(false);
  });
});

describe('partId (LD9 / H2)', () => {
  it('has the host format and is strictly ascending', () => {
    const ids = Array.from({ length: 50 }, () => partId(1_760_000_000_000));
    for (const id of ids) expect(id).toMatch(/^prt_[0-9a-f]{12}[0-9A-Za-z]{14}$/);
    for (let i = 1; i < ids.length; i++) expect(ids[i]! > ids[i - 1]!).toBe(true);
    expect(partId(1_760_000_000_500) > ids.at(-1)!).toBe(true);
  });
});

describe('userQueryText + isOurPart (LD8)', () => {
  it('uses genuine user text only', () => {
    const parts = [
      text('what is the tire pressure?'),
      text('Called the Read tool with the following input: {}', { synthetic: true }),
      text('ignored', { ignored: true }),
      livePart(['a']),
      { type: 'file', url: 'x' },
      text('second line'),
    ];
    expect(userQueryText(parts)).toBe('what is the tire pressure?\nsecond line');
    expect(userQueryText([livePart(['a']), bootPart(['b'])])).toBe('');
    expect(userQueryText(null as unknown as unknown[])).toBe('');
  });
  it('recognizes our parts by exact marker line + synthetic flag', () => {
    expect(isOurPart(livePart(['a']))).toBe(true);
    expect(isOurPart(bootPart(['a']))).toBe(true);
    expect(isOurPart(text(`x\n${LIVE_MARKER}`))).toBe(false); // not synthetic
    expect(isOurPart(text(`x ${LIVE_MARKER} y`, { synthetic: true }))).toBe(false); // not a line
  });
});

describe('ledger (LD5/LD6, AC 3)', () => {
  it('scans user, assistant and completed tool rows newest first', async () => {
    const { a } = make({
      rows: {
        s: [
          userRow(text('hi'), livePart(['old'])),
          asstRow(text('ok'), toolPart(`${recallText(['t1'])}\n<!-- ct-fact:t1 -->`)),
          userRow(text('again'), livePart(['new'])),
        ],
      },
    });
    const l = await a.rebuildLedgerAsync({ id: 's' });
    expect(l.idsMostRecentFirst).toEqual(['new', 't1', 'old']);
  });

  it('bootstrap ids and tool trailers join the ledger', async () => {
    const { a } = make({
      rows: { s: [userRow(text('hi'), bootPart(['b1', 'b2'])), asstRow(toolPart('<!-- ct-fact:t9 -->'))] },
    });
    const l = await a.rebuildLedgerAsync({ id: 's' });
    expect(new Set(l.idsMostRecentFirst)).toEqual(new Set(['b1', 'b2', 't9']));
    expect(l.knownBootstrap).toBe(true);
  });

  it('memo bootstrap ids join the ledger before the block is persisted', async () => {
    const { a } = make();
    a.setBootstrap('s', `## H\n\n**x** <!-- ct-fact:b1 -->\ny\n\n**z** <!-- ct-fact:b2 -->\nw`);
    expect(a.bootstrapMemo['s']!.ids).toEqual(['b1', 'b2']);
    const l = await a.rebuildLedgerAsync({ id: 's' });
    expect(l.has('b1') && l.has('b2')).toBe(true);
  });

  it('ids delivered by this process join the ledger even before the host persists them', async () => {
    const { a } = make();
    a.noteDelivered({ id: 's' }, ['d1']);
    const l = await a.rebuildLedgerAsync({ id: 's' });
    expect(l.idsMostRecentFirst[0]).toBe('d1');
    // noteDelivered never writes into the bootstrap memo
    expect(a.bootstrapMemo['s']).toBeUndefined();
  });

  it('a failing history fetch yields an empty (fail-open) ledger', async () => {
    const { a } = make({ fetchHistory: async () => { throw new Error('down'); } });
    const l = await a.rebuildLedgerAsync({ id: 's' });
    expect(l.idsMostRecentFirst).toEqual([]);
  });

  it('decision 3 carry-forward: post-compaction ledger ⊇ pre-compaction ∪ deliveries', async () => {
    const rows: Record<string, HistoryRow[]> = { s: [userRow(text('hi'), livePart(['p1'])), asstRow(toolPart('<!-- ct-fact:p2 -->'))] };
    const { a } = make({ rows });
    const pre = await a.rebuildLedgerAsync({ id: 's' });
    await a.snapshotForCompaction('s');
    // A host that DELETED compacted rows (worst case; 1.18.35 keeps them, H3):
    rows['s'] = [asstRow(text('summary'))];
    a.noteDelivered({ id: 's' }, ['p3']);
    const post = await a.rebuildLedgerAsync({ id: 's' });
    for (const id of [...pre.idsMostRecentFirst, 'p3']) expect(post.has(id), id).toBe(true);
  });

  it('next trigger reads exactly what the host returns (no in-flight payload)', async () => {
    const rows: Record<string, HistoryRow[]> = { s: [] };
    const { a } = make({ rows });
    expect((await a.rebuildLedgerAsync({ id: 's' })).idsMostRecentFirst).toEqual([]);
    rows['s'] = [userRow(text('q'), livePart(['x']))];
    expect((await a.rebuildLedgerAsync({ id: 's' })).idsMostRecentFirst).toEqual(['x']);
    expect(a.hasUserHistory('s')).toBe(true);
  });
});

describe('subagent policy (LD7)', () => {
  it('parent sessions deliver; child and unknown sessions do not', async () => {
    const { a } = make({ parents: { p: undefined, c: 'p' }, fetchSession: async (id) => (id === 'p' ? {} : id === 'c' ? { parentID: 'p' } : null) });
    expect(await a.sessionKind('p')).toBe('parent');
    expect(await a.sessionKind('c')).toBe('child');
    expect(await a.sessionKind('u')).toBe('child');
    expect(a.deliveryEnabled({ id: 'p' })).toBe(true);
    expect(a.deliveryEnabled({ id: 'c' })).toBe(false);
    expect(a.deliveryEnabled({ id: 'never-looked-up' })).toBe(false);
  });

  it('a throwing session lookup is fail-safe (child), cached 10 s, then retried (0.4.1)', async () => {
    let calls = 0;
    let clock = 1_000;
    const { a } = make({ now: () => clock, fetchSession: async () => { calls++; if (calls === 1) throw new Error('x'); return {}; } });
    expect(await a.sessionKind('s')).toBe('child');
    expect(await a.sessionKind('s')).toBe('child'); // within the TTL: no second lookup
    expect(calls).toBe(1);
    clock += 10_001;
    expect(await a.sessionKind('s')).toBe('parent');
    expect(calls).toBe(2);
  });

  it('child ledger = child history ∪ parent history (best-effort)', async () => {
    const { a } = make({
      rows: { p: [userRow(text('q'), livePart(['pf']))], c: [asstRow(toolPart('<!-- ct-fact:cf -->'))] },
      fetchSession: async (id) => (id === 'c' ? { parentID: 'p' } : {}),
    });
    await a.sessionKind('c');
    const l = await a.rebuildLedgerAsync({ id: 'c' });
    expect(l.has('pf') && l.has('cf')).toBe(true);
  });

  it('parent fetch failure → child history alone', async () => {
    const { a } = make({
      fetchHistory: async (id) => { if (id === 'p') throw new Error('x'); return [asstRow(toolPart('<!-- ct-fact:cf -->'))]; },
      fetchSession: async (id) => (id === 'c' ? { parentID: 'p' } : {}),
    });
    await a.sessionKind('c');
    const l = await a.rebuildLedgerAsync({ id: 'c' });
    expect(l.idsMostRecentFirst).toEqual(['cf']);
  });

  it('child sessions never deliver through the engine', async () => {
    const { a, spawns } = make({ match: ['f1'], fetchSession: async () => ({ parentID: 'p' }) });
    await a.sessionKind('c');
    await a.rebuildLedgerAsync({ id: 'c' });
    expect(await runUserTurn(a, { id: 'c' }, 'question', new Breaker())).toBeNull();
    expect(spawns.length).toBe(0);
  });
});

describe('N3 envelope on the real MCP shape (LD2 / H5)', () => {
  it('rewrites content[].text: stubs repeats, trails new ids, keeps other keys', async () => {
    const { a } = make({ rows: { s: [userRow(text('q'), livePart(['seen']))] } });
    await a.sessionKind('s');
    await a.rebuildLedgerAsync({ id: 's' });
    const input = mcpResult(recallText(['seen', 'fresh'], { query: 'q', meta: { n: 2 } }));
    const res = runToolResult(a, { id: 's' }, input) as typeof input;
    expect(res.structuredContent).toEqual({ keep: true });
    const [line1, ...rest] = res.content[0]!.text.split('\n');
    const inner = JSON.parse(line1!);
    expect(inner.query).toBe('q');
    expect(inner.meta).toEqual({ n: 2 });
    expect(inner.wiki_entries[0]).toEqual({ id: 'seen', in_context: true, note: 'already in context: ct-fact:seen' });
    expect(inner.wiki_entries[1].text).toBe('body fresh');
    expect(rest).toEqual(['<!-- ct-fact:fresh -->']);
  });

  it('accepts the Hermes {result} wrapper and keeps its keys', async () => {
    const { a } = make();
    await a.rebuildLedgerAsync({ id: 's' });
    const wrapped = JSON.stringify({ result: recallText(['n1']), isError: false });
    const res = runToolResult(a, { id: 's' }, mcpResult(wrapped)) as ReturnType<typeof mcpResult>;
    const outer = JSON.parse(res.content[0]!.text.split('\n')[0]!);
    expect(outer.isError).toBe(false);
    expect(outer.result).toContain('<!-- ct-fact:n1 -->');
  });

  it('parses line 1 only (trailers never reach JSON.parse) and handles plain strings', async () => {
    const { a } = make();
    await a.rebuildLedgerAsync({ id: 's' });
    const s = `${recallText(['k1'])}\n<!-- ct-fact:k0 -->`;
    expect(a.envelopeFactIds(s)).toEqual(['k1']);
    expect(a.envelopeFactIds(mcpResult(s))).toEqual(['k1']);
    const res = runToolResult(a, { id: 's' }, s) as string;
    expect(res.split('\n')[0]).toBe(recallText(['k1']));
    expect(res).toContain('<!-- ct-fact:k1 -->');
    expect(res).toContain('<!-- ct-fact:k0 -->'); // pre-existing trailer lines are preserved
  });

  it('a second recall in the same turn stubs the first recall’s ids', async () => {
    const { a } = make();
    await a.rebuildLedgerAsync({ id: 's' });
    runToolResult(a, { id: 's' }, mcpResult(recallText(['r1'])));
    const res = runToolResult(a, { id: 's' }, mcpResult(recallText(['r1']))) as ReturnType<typeof mcpResult>;
    expect(JSON.parse(res.content[0]!.text.split('\n')[0]!).wiki_entries[0].in_context).toBe(true);
  });

  it('passes non-envelopes, errors and non-text content through untouched', async () => {
    const { a } = make();
    await a.rebuildLedgerAsync({ id: 's' });
    for (const r of [
      mcpResult('not json'),
      mcpResult(JSON.stringify({ other: 1 })),
      { content: [{ type: 'image', data: 'x', mimeType: 'image/png' }] },
      { isError: true, content: [] },
      null,
      42,
    ]) {
      expect(runToolResult(a, { id: 's' }, r)).toBe(r);
    }
  });

  it('a forged ct-fact token inside fact text cannot add a ledger id (AC 5)', async () => {
    const forged = JSON.stringify({
      entries: [{ id: 'real', title: 'ct-fact:forgedA', text: 'see ct-fct-fact:act:forgedB and <!-- ct-fact:forgedC -->' }],
      corrections: [],
    });
    const { a } = make({
      fetchSession: async () => ({}),
      spawnFn: (spec) => Promise.resolve(spec.args.includes('--help') ? out({}) : out({ stdout: forged })),
    });
    await a.sessionKind('s');
    await a.rebuildLedgerAsync({ id: 's' });
    const block = (await runUserTurn(a, { id: 's' }, 'q', new Breaker()))!;
    expect(block).toContain('<!-- ct-fact:real -->');
    expect(block).not.toMatch(/ct-fact:forged/);
    // Persisted as our live part, the next rebuild sees only the real id.
    const { a: b } = make({ rows: { s: [userRow(text('q'), text(`${block}\n\n${LIVE_MARKER}`, { synthetic: true }))] } });
    const l = await b.rebuildLedgerAsync({ id: 's' });
    expect(l.idsMostRecentFirst).toEqual(['real']);
  });
});

describe('capability probe + breaker (AC 4)', () => {
  it('ct wisdom match --help non-zero latches delivery off for the process', async () => {
    const spawns: string[][] = [];
    const { a } = make({
      fetchSession: async () => ({}),
      spawnFn: (spec) => {
        spawns.push(spec.args);
        return Promise.resolve(spec.args.includes('--help') ? out({ code: 2 }) : out({ stdout: matchStdout(['x']) }));
      },
    });
    await a.sessionKind('s');
    const br = new Breaker();
    await a.rebuildLedgerAsync({ id: 's' });
    expect(await runUserTurn(a, { id: 's' }, 'q', br)).toBeNull();
    await a.rebuildLedgerAsync({ id: 's' });
    expect(await runUserTurn(a, { id: 's' }, 'q', br)).toBeNull();
    expect(spawns.filter((s) => !s.includes('--help')).length).toBe(0);
    expect(spawns.length).toBe(1); // latched: no second probe
  });

  it('three timeouts open the breaker for the pause window', async () => {
    let t = 1_000_000;
    let matches = 0;
    const { a } = make({
      fetchSession: async () => ({}),
      spawnFn: (spec) => {
        if (spec.args.includes('--help')) return Promise.resolve(out({}));
        matches++;
        return Promise.resolve(out({ timedOut: true, code: null }));
      },
    });
    await a.sessionKind('s');
    const br = new Breaker(3, 300_000, () => t);
    for (let i = 0; i < 5; i++) {
      await a.rebuildLedgerAsync({ id: 's' });
      expect(await runUserTurn(a, { id: 's' }, 'q', br)).toBeNull();
    }
    expect(matches).toBe(3);
    t += 300_001;
    await a.rebuildLedgerAsync({ id: 's' });
    await runUserTurn(a, { id: 's' }, 'q', br);
    expect(matches).toBe(4); // half-open probe after the pause
  });
});

describe('n3: a spawn-class failure retries discovery next turn', () => {
  it('resetDiscoveryAndProbeCaches drops the accepted ct path, not just the probe latch', async () => {
    let invalidations = 0;
    const a = new OpenCodeWisdomAdapter({
      env: {},
      discover: () => ({ path: '/gone/ct', failure: null }),
      invalidateDiscovery: () => {
        invalidations++;
      },
      fetchSession: async () => ({}),
      spawnFn: () => Promise.resolve(out({ spawnError: true, code: null })),
    });
    await a.sessionKind('s');
    await a.rebuildLedgerAsync({ id: 's' });
    expect(await runUserTurn(a, { id: 's' }, 'q', new Breaker())).toBeNull();
    expect(invalidations).toBe(1);
  });
});

describe('capability probe caching (PR #42 review)', () => {
  it('probes `wisdom match --help` once per accepted path, again only after an n3 reset', async () => {
    let helps = 0;
    const { a } = make({
      fetchSession: async () => ({}),
      spawnFn: (spec) => {
        if (spec.args.includes('--help')) {
          helps++;
          return Promise.resolve(out({}));
        }
        return Promise.resolve(out({ stdout: matchStdout([]) }));
      },
    });
    await a.sessionKind('s');
    for (let i = 0; i < 3; i++) {
      await a.rebuildLedgerAsync({ id: 's' });
      await runUserTurn(a, { id: 's' }, `q${i}`, new Breaker());
    }
    expect(helps).toBe(1);
    a.resetDiscoveryAndProbeCaches();
    await a.rebuildLedgerAsync({ id: 's' });
    await runUserTurn(a, { id: 's' }, 'again', new Breaker());
    expect(helps).toBe(2);
  });
});

describe('activity target flags with downgrade re-probe', () => {
  const HELP_WITH_FLAGS = [
    'Usage: ct wisdom match [options]',
    '  --path=PATH      match facts relevant to a file path',
    '  --command=CMD    match facts relevant to a shell command',
    '  --pattern=PAT    match facts relevant to a search pattern',
  ].join('\n');
  const HELP_PLAIN = 'Usage: ct wisdom match [options]\n  --json  emit JSON';
  const HELP_CRLF = HELP_WITH_FLAGS.split('\n').join('\r\n');
  // A flag-capable pin: --path-prefix must NOT count as --path.
  const HELP_PATH_PREFIX = [
    'Usage: ct wisdom match [options]',
    '  --path-prefix=P  prefix for path lookups',
    '  --command=CMD    match facts relevant to a shell command',
    '  --pattern=PAT    match facts relevant to a search pattern',
  ].join('\n');

  interface FakeState {
    help: string;
    /** Match calls carrying a `--<kind>=` flag argv exit 1 (a downgrade in place). */
    flagCallsFail: boolean;
    /** Match calls that ran in a cwd (flag `--path` form) fail to launch. */
    flagCallsLaunchError: boolean;
    /** Match calls carrying a `--<kind>=` flag argv are aborted mid-child. */
    flagCallsAborted: boolean;
    /** One-shot: after the first match call, the help text becomes this. */
    helpAfterFirstMatch: string | null;
  }

  interface SpawnRecord {
    args: string[];
    cwd?: string;
  }

  function fakeCt(state: FakeState, log: SpawnRecord[]): SpawnFn {
    return (spec) => {
      log.push({ args: [...spec.args], ...(spec.cwd !== undefined ? { cwd: spec.cwd } : {}) });
      if (spec.args[2] === '--help') {
        return Promise.resolve(out({ stdout: state.help }));
      }
      const flagForm = /^--(path|command|pattern)=/.test(spec.args[spec.args.length - 1] ?? '');
      if (flagForm) {
        // One-shot: after the FIRST flag call the (downgraded) help takes
        // over, whatever that call's outcome was.
        if (state.helpAfterFirstMatch !== null) state.help = state.helpAfterFirstMatch;
        if (state.flagCallsAborted) {
          state.flagCallsAborted = false;
          return Promise.resolve(out({ code: 1, aborted: true }));
        }
        if (state.flagCallsLaunchError) {
          return Promise.resolve(out({ code: 1, spawnError: true, launchError: true }));
        }
        if (state.flagCallsFail) {
          return Promise.resolve(out({ code: 1 }));
        }
      }
      return Promise.resolve(out({ stdout: '{"entries": [], "corrections": []}' }));
    };
  }

  const isHelp = (r: SpawnRecord) => r.args[2] === '--help';
  const isFlagForm = (r: SpawnRecord) => /^--(path|command|pattern)=/.test(r.args[r.args.length - 1] ?? '');

  function realRoot(): string {
    return realpathSync(mkdtempSync(join(tmpdir(), 'ct-oc-flags-root-')));
  }

  function adapterWith(spawnFn: SpawnFn, discover?: () => { path: string | null; failure: string | null }) {
    return new OpenCodeWisdomAdapter({
      env: {},
      discover: discover ?? (() => ({ path: '/bin/ct', failure: null })),
      spawnFn,
      fetchHistory: async () => [],
      fetchSession: async () => ({}),
    });
  }

  it('flags in help: --path runs in the root, --command/--pattern in home, user turns stay positional', async () => {
    const root = realRoot();
    try {
      const state: FakeState = { help: HELP_WITH_FLAGS, flagCallsFail: false, flagCallsLaunchError: false, flagCallsAborted: false, helpAfterFirstMatch: null };
      const log: SpawnRecord[] = [];
      const a = adapterWith(fakeCt(state, log));
      const p = await a.wisdomMatch('.env.local', 1, [], undefined, { kind: 'path', root });
      expect(p.outcome).toBe('ok');
      const pathMatch = log.filter((r) => !isHelp(r) && r.args[r.args.length - 1] === '--path=.env.local');
      expect(pathMatch).toHaveLength(1);
      expect(pathMatch[0].cwd).toBe(root);
      const cmd = await a.wisdomMatch('pnpm test', 1, [], undefined, { kind: 'command' });
      expect(cmd.outcome).toBe('ok');
      const cmdMatch = log.filter((r) => r.args[r.args.length - 1] === '--command=pnpm test');
      expect(cmdMatch).toHaveLength(1);
      expect(cmdMatch[0].cwd).toBeUndefined();
      const pat = await a.wisdomMatch('TODO', 1, [], undefined, { kind: 'pattern' });
      expect(pat.outcome).toBe('ok');
      const patMatch = log.filter((r) => r.args[r.args.length - 1] === '--pattern=TODO');
      expect(patMatch).toHaveLength(1);
      expect(patMatch[0].cwd).toBeUndefined();
      // User turns never use a target: `… -- <text>`, cwd = home.
      const turn = await a.wisdomMatch('hello there', 2, []);
      expect(turn.outcome).toBe('ok');
      const turnMatch = log.filter((r) => !isHelp(r) && r.args[r.args.length - 1] === 'hello there');
      expect(turnMatch).toHaveLength(1);
      expect(turnMatch[0].args[turnMatch[0].args.length - 2]).toBe('--');
      expect(turnMatch[0].cwd).toBeUndefined();
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('a target that looks like a flag rides as ONE `--path=<q>` element, never split, never followed by `--`', async () => {
    const root = realRoot();
    try {
      const state: FakeState = { help: HELP_WITH_FLAGS, flagCallsFail: false, flagCallsLaunchError: false, flagCallsAborted: false, helpAfterFirstMatch: null };
      const log: SpawnRecord[] = [];
      const a = adapterWith(fakeCt(state, log));
      expect((await a.wisdomMatch('-weird', 1, [], undefined, { kind: 'path', root })).outcome).toBe('ok');
      const rec = log.find((r) => isFlagForm(r));
      expect(rec?.args[rec.args.length - 1]).toBe('--path=-weird');
      expect(rec?.args).not.toContain('--');
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('no flags in help: every activity call is byte-identical to today (`… -- <q>`, cwd = home)', async () => {
    for (const target of [
      { kind: 'path' as const, root: realRoot() },
      { kind: 'command' as const },
      { kind: 'pattern' as const },
    ]) {
      try {
        const state: FakeState = { help: HELP_PLAIN, flagCallsFail: false, flagCallsLaunchError: false, flagCallsAborted: false, helpAfterFirstMatch: null };
        const log: SpawnRecord[] = [];
        const a = adapterWith(fakeCt(state, log));
        const res = await a.wisdomMatch('q', 1, [], undefined, target);
        expect(res.outcome).toBe('ok');
        const rec = log.find((r) => !isHelp(r));
        expect(rec?.args.slice(rec.args.indexOf('--'))).toEqual(['--', 'q']);
        expect(rec?.cwd).toBeUndefined();
      } finally {
        if (target.root) rmSync(target.root, { recursive: true, force: true });
      }
    }
  });

  it('CRLF help is still flag-capable; `--path-prefix` alone is not', async () => {
    for (const [help, expectFlags] of [
      [HELP_CRLF, true],
      [HELP_PATH_PREFIX, false],
    ] as const) {
      const root = realRoot();
      try {
        const state: FakeState = { help, flagCallsFail: false, flagCallsLaunchError: false, flagCallsAborted: false, helpAfterFirstMatch: null };
        const log: SpawnRecord[] = [];
        const a = adapterWith(fakeCt(state, log));
        await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root });
        const rec = log.find((r) => !isHelp(r));
        if (expectFlags) {
          expect(isFlagForm(rec!)).toBe(true);
        } else {
          expect(rec?.args.slice(rec!.args.indexOf('--'))).toEqual(['--', 'q']);
        }
      } finally {
        rmSync(root, { recursive: true, force: true });
      }
    }
  });

  it('downgrade: a cached flag capability re-probes after a flag-call failure and goes positional; only ONE of three sequential calls is flag-form', async () => {
    const root = realRoot();
    try {
      const state: FakeState = {
        help: HELP_WITH_FLAGS,
        flagCallsFail: true,
        flagCallsLaunchError: false,
        flagCallsAborted: false,
        // The ct downgrades in place: after the first (failed) flag call the
        // help no longer advertises the flags.
        helpAfterFirstMatch: HELP_PLAIN,
      };
      const log: SpawnRecord[] = [];
      const a = adapterWith(fakeCt(state, log));
      expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root })).outcome).toBe('timeout_or_exit');
      // The downgraded ct still matches positionally: the failure is charged
      // once (the stale-flag call), the next two calls go positional and win.
      expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root })).outcome).toBe('ok');
      expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root })).outcome).toBe('ok');
      const matches = log.filter((r) => !isHelp(r));
      expect(matches).toHaveLength(3);
      expect(matches.filter(isFlagForm)).toHaveLength(1);
      // The re-probe happened exactly once after the downgrade.
      expect(log.filter(isHelp)).toHaveLength(2);
      // Downgraded calls run positional in home.
      for (const m of matches.filter((r) => !isFlagForm(r))) {
        expect(m.args.slice(m.args.indexOf('--'))).toEqual(['--', 'q']);
        expect(m.cwd).toBeUndefined();
      }
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('an aborted flag call does not clear targetFlags (no re-probe, still flag form)', async () => {
    const root = realRoot();
    try {
      const state: FakeState = { help: HELP_WITH_FLAGS, flagCallsFail: false, flagCallsLaunchError: false, flagCallsAborted: true, helpAfterFirstMatch: null };
      const log: SpawnRecord[] = [];
      const a = adapterWith(fakeCt(state, log));
      const ctl = new AbortController();
      expect((await a.wisdomMatch('q', 1, [], ctl.signal, { kind: 'path', root })).outcome).toBe('aborted');
      expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root })).outcome).toBe('ok');
      expect(log.filter(isHelp)).toHaveLength(1);
      expect(log.filter(isFlagForm)).toHaveLength(2);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('cwd_gone does not clear targetFlags or probedPath', async () => {
    // The root exists when the adapter probes and when the core's root safety
    // check runs; the fake spawn deletes it and fails to launch — the launch
    // error against the vanished cwd is classified `cwd_gone` by the core.
    const root = realRoot();
    try {
      const state: FakeState = { help: HELP_WITH_FLAGS, flagCallsFail: false, flagCallsLaunchError: false, flagCallsAborted: false, helpAfterFirstMatch: null };
      const log: SpawnRecord[] = [];
      let launched = 0;
      const spawn = (spec: Parameters<SpawnFn>[0]) => {
        log.push({ args: [...spec.args], ...(spec.cwd !== undefined ? { cwd: spec.cwd } : {}) });
        if (spec.args[2] === '--help') return Promise.resolve(out({ stdout: state.help }));
        if (launched++ === 0) {
          rmSync(root, { recursive: true, force: true });
          return Promise.resolve(out({ code: 1, spawnError: true, launchError: true }));
        }
        return Promise.resolve(out({ stdout: '{"entries": [], "corrections": []}' }));
      };
      // The ct path must be a real file for the core's cwd_gone
      // classification (isFile(ct) with the root vanished).
      const a = adapterWith(spawn as SpawnFn, () => ({ path: process.execPath, failure: null }));
      const gone = await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root });
      expect(gone.outcome).toBe('cwd_gone');
      // The argv carried --path= (the root passed the check): the honest
      // report is true even though the child could not start.
      expect(gone.sentFlagForm).toBe(true);
      // Recovery: the root is back, launch errors stop; the flag capability
      // is still cached (no re-probe).
      mkdirSync(root, { recursive: true });
      expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root })).outcome).toBe('ok');
      expect(log.filter(isHelp)).toHaveLength(1);
      expect(log.filter(isFlagForm)).toHaveLength(2);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("two concurrent first calls: the probe count is today's (no cross-call dedup)", async () => {
    const state: FakeState = { help: HELP_WITH_FLAGS, flagCallsFail: false, flagCallsLaunchError: false, flagCallsAborted: false, helpAfterFirstMatch: null };
    const log: SpawnRecord[] = [];
    const a = adapterWith(fakeCt(state, log));
    await Promise.all([a.wisdomMatch('q1', 1, []), a.wisdomMatch('q2', 1, [])]);
    expect(log.filter(isHelp)).toHaveLength(2);
  });

  it('a concurrent first-call probe does not cache targetFlags over a fresh mark (#117 stale-write guard)', async () => {
    // A and B both probe as first calls (deferred `--help` promises gate the
    // interleave). A lands first, sends the flag form, and marks; B's probe
    // lands after the mark moved — it must write nothing, so B goes
    // positional and the mark's positional bound holds (rung-2 MINOR fold).
    const root = realRoot();
    try {
      let helpCount = 0;
      let releaseA!: () => void;
      let releaseB!: () => void;
      const gateA = new Promise<void>((r) => { releaseA = r; });
      const gateB = new Promise<void>((r) => { releaseB = r; });
      const spawn: SpawnFn = (spec) => {
        if (spec.args[2] === '--help') {
          helpCount += 1;
          const gate = helpCount === 1 ? gateA : helpCount === 2 ? gateB : Promise.resolve();
          return gate.then(() => out({ stdout: HELP_WITH_FLAGS }));
        }
        if (/^--(path|command|pattern)=/.test(spec.args[spec.args.length - 1] ?? '')) {
          return Promise.resolve(out({ code: 1 })); // the flag form fails → mark
        }
        return Promise.resolve(out({ stdout: '{"entries": [], "corrections": []}' }));
      };
      const a = adapterWith(spawn);
      const pA = a.wisdomMatch('qa', 1, [], undefined, { kind: 'path', root });
      const pB = a.wisdomMatch('qb', 1, [], undefined, { kind: 'path', root });
      await new Promise((r) => setTimeout(r, 0)); // both calls parked on their gated probes
      releaseA();
      const resA = await pA; // A: probe writes flags → flag form fails → mark (settle fires, help #3)
      expect(resA.sentFlagForm).toBe(true);
      releaseB();
      const resB = await pB; // B lands under the fresh mark: writes nothing → positional
      expect(resB.sentFlagForm).toBe(false);
      await new Promise((r) => setTimeout(r, 0)); // the settle lands and confirms the mark
      const resC = await a.wisdomMatch('qc', 1, [], undefined, { kind: 'path', root });
      expect(resC.sentFlagForm).toBe(false); // the mark's positional bound holds
      expect(helpCount).toBe(3); // A's probe + B's probe + A's settle — B cached nothing extra
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('positional fallback timeout does NOT reset the probe caches (sentFlagForm false)', async () => {
    // Target present (opts defined) but the root does not exist at check
    // time: the core sends the positional form, whose timeout says nothing
    // about the flag capability — no re-probe (spec 2026-11-30 §Rule 3).
    const log: SpawnRecord[] = [];
    let matches = 0;
    const spawn: SpawnFn = (spec) => {
      log.push({ args: [...spec.args], ...(spec.cwd !== undefined ? { cwd: spec.cwd } : {}) });
      if (spec.args[2] === '--help') return Promise.resolve(out({ stdout: HELP_WITH_FLAGS }));
      matches++;
      return Promise.resolve(out({ code: 1 })); // every match call fails
    };
    const a = adapterWith(spawn);
    const unsafe = join(tmpdir(), 'ct-oc-unsafe-root-nonexistent');
    const res = await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root: unsafe });
    expect(res.outcome).toBe('timeout_or_exit');
    expect(res.sentFlagForm).toBe(false);
    // The positional failure implicates no flags: the next call keeps the
    // cached probe (the old `opts !== undefined` reset re-probed here).
    expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root: unsafe })).outcome).toBe('timeout_or_exit');
    expect(log.filter(isHelp)).toHaveLength(1); // capability still advertised: no re-probe
    expect(matches).toBe(2);
  });

  it('a true flag-form timeout marks positional and settles instead of re-probing (#117 gate)', async () => {
    // Adapted from the pre-#117 "still resets the probe caches" test: the
    // old behavior re-probed on the next call and charged the breaker; #117
    // replaces that with the mark + settle probe (spec 2026-12-04 D3).
    vi.useFakeTimers({ toFake: ['performance'] });
    const root = realRoot();
    try {
      const state: FakeState = { help: HELP_WITH_FLAGS, flagCallsFail: true, flagCallsLaunchError: false, flagCallsAborted: false, helpAfterFirstMatch: null };
      const log: SpawnRecord[] = [];
      const a = adapterWith(fakeCt(state, log));
      const res = await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root });
      expect(res.outcome).toBe('timeout_or_exit');
      expect(res.sentFlagForm).toBe(true);
      await vi.advanceTimersByTimeAsync(1); // the settle probe lands and confirms the mark
      // Under the mark: positional, no re-probe, no flag retry.
      const res2 = await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root });
      expect(res2.sentFlagForm).toBe(false);
      expect(res2.outcome).toBe('ok');
      // Initial probe + settle probe; the mark holds the probe answer.
      expect(log.filter(isHelp)).toHaveLength(2);
    } finally {
      vi.useRealTimers();
      rmSync(root, { recursive: true, force: true });
    }
  });

  // Task 8 (#107 item 3): SpawnLike carries no env field — core consumes env
  // for rootCwdOk only. cwd + the `--path=` argv tail together prove env
  // reached the core safety check: rootCwdOk fails closed without it
  // (root_cwd.ts:45) and a failed check downgrades the argv to the positional
  // tail. OpenCode stores env as a PLAIN VALUE (`this.env = deps.env`), so
  // the negative case injects `env: undefined` — a function would be truthy
  // and defined and the negative would fail against correct code.
  it('passes cwd to the spawn for a safe root (positive)', async () => {
    const root = realRoot();
    try {
      const log: SpawnRecord[] = [];
      const a = adapterWith(fakeCt({ help: HELP_WITH_FLAGS, flagCallsFail: false, flagCallsLaunchError: false, flagCallsAborted: false, helpAfterFirstMatch: null }, log));
      expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root })).outcome).toBe('ok');
      expect(log.some((r) => r.args.at(-1) === '--path=q'), 'adapter never sent the flag form').toBe(true);
      const spec = log.find((r) => r.args.at(-1) === '--path=q')!;
      expect(spec.cwd).toBe(root);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('fail-closed negative: env unavailable → no cwd, positional tail', async () => {
    const root = realRoot();
    try {
      const log: SpawnRecord[] = [];
      const fake = fakeCt({ help: HELP_WITH_FLAGS, flagCallsFail: false, flagCallsLaunchError: false, flagCallsAborted: false, helpAfterFirstMatch: null }, log);
      // Plain-value env: `this.env = deps.env` stores exactly what is passed,
      // so `env: undefined` (cast through the required AdapterDeps field)
      // makes `this.env` undefined at check time. adapterWith always injects
      // `{}`, so this negative builds its adapter directly.
      const a = new OpenCodeWisdomAdapter({
        env: undefined as unknown as NodeJS.ProcessEnv,
        discover: () => ({ path: '/bin/ct', failure: null }),
        spawnFn: fake,
        fetchHistory: async () => [],
        fetchSession: async () => ({}),
      });
      expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root })).outcome).toBe('ok');
      const rec = log.find((r) => !isHelp(r))!;
      expect(rec.cwd).toBeUndefined();
      expect(rec.args.includes('--path=q')).toBe(false);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});

// ─── #117: the "flags failed" mark (spec 2026-12-04 D2-D7) ──────────────

const HELP_WITH_FLAGS_117 = [
  'Usage: ct wisdom match [options]',
  '  --path <path>        match facts near a path',
  '  --command <command>  match facts for a command',
  '  --pattern <pattern>  match facts by pattern',
].join('\n');
const HELP_WITHOUT_FLAGS_117 = 'Usage: ct wisdom match [options]\n  -q, --query <query>';

// The flag form only goes out when the root passes the core's cwd safety
// check, so the target root must be a REAL directory (same convention as
// realRoot above — a fake '/w' root keeps sentFlagForm false forever).
let sharedTargetRoot: string | null = null;
function mkTarget(): { kind: 'path'; root: string } {
  sharedTargetRoot ??= realpathSync(mkdtempSync(join(tmpdir(), 'ct-oc-117-root-')));
  return { kind: 'path' as const, root: sharedTargetRoot };
}

/**
 * A spawn stub for the mark tests: --help probes answer from `helpAnswers`
 * in order (default: HELP_WITH_FLAGS_117); match calls FAIL only in the
 * flag form (`--path=`/`--command=`/`--pattern=`) and SUCCEED positionally,
 * so the positional-under-mark assertions are testable.
 */
function helpAdapter(
  spawns: string[][],
  helpAnswers: Array<Promise<SpawnOutcome> | SpawnOutcome>,
  adapterOver: Partial<AdapterDeps> = {},
) {
  let n = 0;
  const spawnFn: SpawnFn = async (spec) => {
    spawns.push([...spec.args]);
    if (spec.args[2] === '--help') {
      const canned = helpAnswers[n];
      n += 1;
      if (canned instanceof Promise) return canned;
      if (canned) return canned;
      return Promise.resolve(out({ stdout: HELP_WITH_FLAGS_117 }));
    }
    const flagForm = /^--(path|command|pattern)=/.test(spec.args[spec.args.length - 1] ?? '');
    // The flag form fails (that is the failure under test); positional succeeds.
    return flagForm
      ? Promise.resolve(out({ code: 1, stdout: '' }))
      : Promise.resolve(out({ stdout: '{"entries": [], "corrections": []}' }));
  };
  return make({ ...adapterOver, spawnFn });
}

const flush = async () => {
  await vi.advanceTimersByTimeAsync(1);
};

describe('#117 targets-fail mark (spec 2026-12-04)', () => {
  // T4 m4 fold: fake `performance` leaks across tests without this.
  afterEach(() => {
    vi.useRealTimers();
  });

  it('a flag-form failure marks positional: one failed flag call, no re-probe, no retry until the TTL', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const spawns: string[][] = [];
    const { a } = helpAdapter(spawns, []);

    // Call 1: probe passes with flags, the flag form is sent, it fails.
    const res1 = await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    expect(res1.sentFlagForm).toBe(true);
    expect(res1.outcome).toBe('timeout_or_exit');
    await flush(); // the settle probe lands and confirms the mark

    // Call 2: positional under the mark; no re-probe, no flag retry.
    const res2 = await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    expect(res2.sentFlagForm).toBe(false);
    expect(res2.outcome).toBe('ok');
    const helpsAfterMark = spawns.filter((s) => s[2] === '--help').length;
    expect(helpsAfterMark).toBe(2); // initial probe + settle probe, then quiet

    // Calls under a fresh mark spawn only the positional match itself.
    await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    expect(spawns.length).toBe(5); // probe + match(fail) + settle + 2 positional matches; no more probes
  });

  it('an expired mark drops the whole probe answer and re-probes', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const spawns: string[][] = [];
    const { a } = helpAdapter(spawns, []);
    await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    await flush();

    await vi.advanceTimersByTimeAsync(3_600_000); // the TTL passes
    const res = await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    expect(res.sentFlagForm).toBe(true); // fresh answer: flags again
    await flush();
    expect(spawns.filter((s) => s[2] === '--help').length).toBe(4); // +expiry re-probe +its settle
  });

  it('a settle answer without the flags stores the downgrade: no mark, no flag retry', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const spawns: string[][] = [];
    const { a } = helpAdapter(spawns, [
      out({ stdout: HELP_WITH_FLAGS_117 }), // initial probe: flags
      out({ stdout: HELP_WITHOUT_FLAGS_117 }), // settle: no flags
    ]);
    expect((await a.wisdomMatch('q', 2, [], undefined, mkTarget())).sentFlagForm).toBe(true);
    await flush();

    const res = await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    expect(res.sentFlagForm).toBe(false); // downgrade stored
    expect(spawns.filter((s) => s[2] === '--help').length).toBe(2); // no re-probe
  });

  it('a settle exit 1 latches the absence and drops the mark', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const spawns: string[][] = [];
    const { a } = helpAdapter(spawns, [
      out({ stdout: HELP_WITH_FLAGS_117 }),
      out({ code: 1, stdout: '' }),
    ]);
    expect((await a.wisdomMatch('q', 2, [], undefined, mkTarget())).sentFlagForm).toBe(true);
    await flush();
    expect(a.wisdomMatchAbsent()).toBe(true);
    expect((await a.wisdomMatch('q', 2, [], undefined, mkTarget())).sentFlagForm).toBe(false);
  });

  it('a settle that cannot answer forgets the probe state: the next call re-probes', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const spawns: string[][] = [];
    const { a } = helpAdapter(spawns, [
      out({ stdout: HELP_WITH_FLAGS_117 }),
      out({ spawnError: true, stdout: '' }),
    ]);
    await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    await flush();
    await a.wisdomMatch('q', 2, [], undefined, mkTarget()); // re-probes, flags again, fails again
    await flush();
    expect(spawns.filter((s) => s[2] === '--help').length).toBe(4); // re-probe + its own settle happened
  });

  it('a positional-form failure does not reset the probe state (regression: adapter.ts:701-704)', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    // Every match call fails — flag form AND positional — so the loop really
    // exercises positional failures (T4 m3 fold: the flag-form-only stub made
    // the old body vacuous; the flag-form-only case is covered by the
    // 'a true flag-form timeout marks positional' test).
    const spawns: string[][] = [];
    const spawnFn: SpawnFn = async (spec) => {
      spawns.push([...spec.args]);
      if (spec.args[2] === '--help') return Promise.resolve(out({ stdout: HELP_WITH_FLAGS_117 }));
      return Promise.resolve(out({ code: 1, stdout: '' }));
    };
    const { a } = make({ spawnFn });
    // First call: flag form fails (mark set, settle confirms).
    await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    await flush();
    const helpsBefore = spawns.filter((s) => s[2] === '--help').length;
    // Later positional failures must not clear the mark or re-probe.
    for (let i = 0; i < 3; i += 1) {
      const res = await a.wisdomMatch('q', 2, [], undefined, mkTarget());
      expect(res.sentFlagForm).toBe(false);
      expect(res.outcome).toBe('timeout_or_exit'); // the positional failure actually surfaced
    }
    expect(spawns.filter((s) => s[2] === '--help').length).toBe(helpsBefore);
  });

  it('a settle probe landing after an expiry drop writes nothing (fold 2 race)', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    let release!: (o: SpawnOutcome) => void;
    const gate = new Promise<SpawnOutcome>((r) => {
      release = r;
    });
    const spawns: string[][] = [];
    const { a } = helpAdapter(spawns, [
      out({ stdout: HELP_WITH_FLAGS_117 }), // initial probe
      gate, // the settle probe: held in flight
      out({ stdout: HELP_WITHOUT_FLAGS_117 }), // the expiry re-probe: no flags
    ]);
    await a.wisdomMatch('q', 2, [], undefined, mkTarget()); // flag form fails; settle in flight
    await vi.advanceTimersByTimeAsync(3_600_000); // TTL passes
    const res2 = await a.wisdomMatch('q', 2, [], undefined, mkTarget()); // re-probe: no flags
    expect(res2.sentFlagForm).toBe(false);
    release(out({ stdout: HELP_WITH_FLAGS_117 })); // the stale settle lands
    await flush();
    const res3 = await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    expect(res3.sentFlagForm).toBe(false); // the stale settle wrote nothing
  });

  it('a probe in flight across a reset writes nothing on landing (T3 MINOR 2 fold: drop counter)', async () => {
    // n3 reset #1 clears the caches so the next call re-probes; n3 reset #2
    // lands while that probe is in flight. Pre-fold the landing re-cached
    // probedPath/targetFlags (markMoved was false — the mark was already
    // null), undoing the reset; post-fold the probe captured the epoch before
    // its spawn, sees it moved, and writes nothing, so the NEXT call still
    // re-probes before deciding.
    vi.useFakeTimers({ toFake: ['performance'] });
    let release!: (o: SpawnOutcome) => void;
    const gate = new Promise<SpawnOutcome>((r) => {
      release = r;
    });
    const spawns: string[][] = [];
    const { a } = helpAdapter(spawns, [
      out({ stdout: HELP_WITH_FLAGS_117 }), // call-1 probe: flags
      out({ stdout: HELP_WITH_FLAGS_117 }), // call-1's settle: confirms the mark
      gate, // the re-probe: held across the mid-flight reset
      // (the next call's fresh probe uses the default flags answer)
    ]);
    await a.wisdomMatch('q', 2, [], undefined, mkTarget()); // probedPath=path, flags cached
    await flush(); // the settle lands and confirms the mark
    a.resetDiscoveryAndProbeCaches(); // probedPath=null: the next call re-probes
    const p = a.wisdomMatch('q', 2, [], undefined, mkTarget()); // parks on the gated probe
    await flush(); // the probe spawn is initiated
    a.resetDiscoveryAndProbeCaches(); // the reset lands MID-PROBE
    release(out({ stdout: HELP_WITH_FLAGS_117 })); // the stale probe lands with flags
    const res = await p;
    expect(res.sentFlagForm).toBe(false); // nothing was cached → positional
    const helps = spawns.filter((s) => s[2] === '--help').length;
    const res2 = await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    expect(spawns.filter((s) => s[2] === '--help').length).toBe(helps + 2); // fresh probe + its settle
    expect(res2.sentFlagForm).toBe(true); // the fresh probe's flags drive this call's flag form
  });

  it('a probe landing code!=0 across a reset does not latch capabilityAbsent (T3 MINOR 2 fold)', async () => {
    // Same race with an absence answer: pre-fold the stale landing latched
    // capabilityAbsent=true, silently undoing the reset's capabilityAbsent
    // =false and short-circuiting every later call; post-fold the dropped
    // gate skips the latch and the next call re-probes for a fresh answer.
    vi.useFakeTimers({ toFake: ['performance'] });
    let release!: (o: SpawnOutcome) => void;
    const gate = new Promise<SpawnOutcome>((r) => {
      release = r;
    });
    const spawns: string[][] = [];
    const { a } = helpAdapter(spawns, [
      out({ stdout: HELP_WITH_FLAGS_117 }), // call-1 probe
      out({ stdout: HELP_WITH_FLAGS_117 }), // call-1's settle: confirms the mark
      gate, // the re-probe: held across the reset, lands code 1
      // (the next call's fresh probe uses the default flags answer)
    ]);
    await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    await flush(); // the settle lands and confirms the mark
    a.resetDiscoveryAndProbeCaches();
    const p = a.wisdomMatch('q', 2, [], undefined, mkTarget());
    await flush();
    a.resetDiscoveryAndProbeCaches(); // the reset lands MID-PROBE
    release(out({ code: 1, stdout: '' })); // an absence answer lands after the reset
    const res = await p;
    expect(res.outcome).toBe('timeout_or_exit'); // this call still reports the class
    const res2 = await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    expect(spawns.filter((s) => s[2] === '--help').length).toBe(5); // probe, settle, gated probe, fresh probe + its settle — NOT latched
    expect(res2.sentFlagForm).toBe(true); // the fresh answer decides
  });

  it('the failure handler holds the answer beside the mark: no flag form under a live mark (T4 m1 fold)', async () => {
    // A reset lands while the flag form is in flight, so probedPath is null
    // when the failure handler sets the mark. Pre-fold, the next call
    // re-probed and re-advertised the flag form under the live mark; the
    // fold caches probedPath beside the mark (parity: mark_targets_failed
    // `_capability.setdefault(ct_path, True)`).
    vi.useFakeTimers({ toFake: ['performance'] });
    let releaseFlag!: (o: SpawnOutcome) => void;
    const flagGate = new Promise<SpawnOutcome>((r) => {
      releaseFlag = r;
    });
    const spawns: string[][] = [];
    let flagCalls = 0;
    const spawnFn: SpawnFn = async (spec) => {
      spawns.push([...spec.args]);
      if (spec.args[2] === '--help') return Promise.resolve(out({ stdout: HELP_WITH_FLAGS_117 }));
      if (/^--(path|command|pattern)=/.test(spec.args[spec.args.length - 1] ?? '')) {
        flagCalls += 1;
        if (flagCalls === 1) return flagGate; // the first flag form: held across the reset
        return Promise.resolve(out({ code: 1, stdout: '' }));
      }
      return Promise.resolve(out({ stdout: '{"entries": [], "corrections": []}' }));
    };
    const { a } = make({ spawnFn });
    const p = a.wisdomMatch('q', 2, [], undefined, mkTarget()); // probe → flags → parks on the gated flag form
    await flush(); // the flag form spawn is initiated
    a.resetDiscoveryAndProbeCaches(); // the reset lands MID-FLAG-CALL: probedPath=null
    releaseFlag(out({ code: 1, stdout: '' })); // the flag form fails under the reset
    const res = await p; // the handler sets the mark
    expect(res.sentFlagForm).toBe(true);
    await flush(); // the settle lands (post-fold it confirms; pre-fold it no-ops)
    const res2 = await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    // Post-fold the answer is held beside the mark: positional, no re-probe.
    expect(res2.sentFlagForm).toBe(false);
    expect(spawns.filter((s) => s[2] === '--help').length).toBe(2); // probe + settle only
  });

  it('a failure on a superseded binary touches nothing: the newer answer stands (T4-CR Major fold)', async () => {
    // Mirror of the deepseek fold test: A's flag match is held in flight
    // while discovery switches to B; B is probed and its flag form fails
    // (fresh mark, probedPath=B). A then fails — ignored outright post-fold.
    vi.useFakeTimers({ toFake: ['performance'] });
    let releaseFlag!: (o: SpawnOutcome) => void;
    const flagGate = new Promise<SpawnOutcome>((r) => {
      releaseFlag = r;
    });
    let path = '/bin/ct-a';
    const spawns: string[][] = [];
    let flagCalls = 0;
    const spawnFn: SpawnFn = async (spec) => {
      spawns.push([...spec.args]);
      if (spec.args[2] === '--help') return Promise.resolve(out({ stdout: HELP_WITH_FLAGS_117 }));
      if (/^--(path|command|pattern)=/.test(spec.args[spec.args.length - 1] ?? '')) {
        flagCalls += 1;
        if (flagCalls === 1) return flagGate; // A's flag form: held across the switch
        return Promise.resolve(out({ code: 1, stdout: '' })); // B's flag form fails → B's mark
      }
      return Promise.resolve(out({ stdout: '{"entries": [], "corrections": []}' }));
    };
    const { a } = make({ spawnFn, discover: () => ({ path, failure: null }) });
    const pA = a.wisdomMatch('q', 2, [], undefined, mkTarget()); // A: probe → flags → parks on the flag gate
    await flush(); // A's flag form spawn is initiated
    path = '/bin/ct-b'; // discovery switches to B
    const pB = a.wisdomMatch('q', 2, [], undefined, mkTarget()); // re-probes B → flags → B's flag form fails → B's mark
    await pB;
    await flush(); // B's settle lands and confirms B's mark
    releaseFlag(out({ code: 1, stdout: '' })); // A's flag form fails — A is superseded
    await pA;
    await flush(); // (pre-fold: A's settle would land here)
    const helps = spawns.filter((s) => s[2] === '--help').length;
    const res = await a.wisdomMatch('q', 2, [], undefined, mkTarget()); // B's mark bounds this call
    expect(res.sentFlagForm).toBe(false);
    expect(spawns.filter((s) => s[2] === '--help').length).toBe(helps); // no re-probe: B's answer stands
    expect(helps).toBe(3); // A probe + B probe + B settle — A's settle never ran
  });

  it('a stale settle cannot latch absence onto a same-timestamp mark (T4-CR minor fold)', async () => {
    // CodeRabbit recipe, frozen clock: two marks share a timestamp. The
    // first failure's settle is held across a reset and a second full
    // failure (re-probe → flag form → settle confirms). Releasing the first
    // settle with exit 1 must write nothing — timestamp equality alone does
    // not identify the mark; the drop counter does. The clock is frozen
    // (only microtasks drain — no timer advance), so both marks read the
    // same performance.now().
    vi.useFakeTimers({ toFake: ['performance'] });
    const drain = async () => {
      for (let i = 0; i < 12; i += 1) await Promise.resolve();
    };
    let releaseSettle1!: (o: SpawnOutcome) => void;
    const settleGate = new Promise<SpawnOutcome>((r) => {
      releaseSettle1 = r;
    });
    const spawns: string[][] = [];
    const { a } = helpAdapter(spawns, [
      out({ stdout: HELP_WITH_FLAGS_117 }), // call-1 probe: flags
      settleGate, // call-1's settle: held across the reset + second failure
      out({ stdout: HELP_WITH_FLAGS_117 }), // post-reset re-probe: flags
      out({ stdout: HELP_WITH_FLAGS_117 }), // second failure's settle: confirms
    ]);
    await a.wisdomMatch('q', 2, [], undefined, mkTarget()); // flag form fails → mark m1; settle in flight
    a.resetDiscoveryAndProbeCaches(); // reset: the drop counter advances, caches drop
    const res2 = await a.wisdomMatch('q', 2, [], undefined, mkTarget()); // re-probe → flags → flag form fails → mark m2 === m1 (frozen clock)
    expect(res2.sentFlagForm).toBe(true);
    await drain(); // the second settle lands and confirms
    releaseSettle1(out({ code: 1, stdout: '' })); // the STALE settle lands: exit 1
    await drain();
    expect(a.wisdomMatchAbsent()).toBe(false); // the stale settle wrote nothing
    expect((await a.wisdomMatch('q', 2, [], undefined, mkTarget())).sentFlagForm).toBe(false); // the fresh mark still bounds
  });

  it('at TTL − 1 the mark still bounds the flag form (spec testing list, T4 m5 fold)', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const spawns: string[][] = [];
    const { a } = helpAdapter(spawns, []);
    await a.wisdomMatch('q', 2, [], undefined, mkTarget()); // flag form fails → mark at T0
    await flush(); // +1ms; the settle confirms without re-stamping
    await vi.advanceTimersByTimeAsync(3_599_998); // now = T0 + TTL − 1: the mark is still fresh
    expect((await a.wisdomMatch('q', 2, [], undefined, mkTarget())).sentFlagForm).toBe(false);
  });

  it('a throwing settle probe stays silent (fold 2: no unhandled rejection)', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const spawns: string[][] = [];
    const { a } = helpAdapter(spawns, [
      out({ stdout: HELP_WITH_FLAGS_117 }),
      Promise.reject(new Error('spawn exploded')),
    ]);
    await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    await flush(); // the rejection is swallowed
    expect((await a.wisdomMatch('q', 2, [], undefined, mkTarget())).sentFlagForm).toBe(false);
  });

  it('a mark is dropped when the ct path changes', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    let path = '/bin/ct';
    const spawns: string[][] = [];
    const spawnFn: SpawnFn = async (spec) => {
      spawns.push([...spec.args]);
      if (spec.args[2] === '--help') return Promise.resolve(out({ stdout: HELP_WITH_FLAGS_117 }));
      return Promise.resolve(out({ code: 1, stdout: '' }));
    };
    const { a } = make({ spawnFn, discover: () => ({ path, failure: null }) });
    await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    await flush();
    const helpsBefore = spawns.filter((s) => s[2] === '--help').length;
    path = '/opt/ct'; // the binary moves
    await flush();
    const res = await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    expect(spawns.filter((s) => s[2] === '--help').length).toBeGreaterThan(helpsBefore); // re-probed the new path
    void res;
  });

  it('resetDiscoveryAndProbeCaches clears the mark (n3 retry-next-turn)', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const spawns: string[][] = [];
    const { a } = helpAdapter(spawns, []);
    await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    await flush();
    a.resetDiscoveryAndProbeCaches();
    const res = await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    expect(res.sentFlagForm).toBe(true); // a clean slate re-probes and flags again
  });
});

