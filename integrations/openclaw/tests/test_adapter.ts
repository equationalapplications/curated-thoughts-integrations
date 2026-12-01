import { mkdirSync, mkdtempSync, realpathSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { describe, it, expect } from 'vitest';
import type { SpawnFn, SpawnOutcome } from '@equational-applications/ct-wisdom-core';
import {
  OpenClawWisdomAdapter,
  isRecallToolName,
  snapshotScan,
} from '../src/wisdom/adapter.js';
import { CtLocator } from '../src/wisdom/discover.js';

const ok = (stdout: string, code = 0): SpawnOutcome => ({ code, stdout, stderr: '', spawnError: false, timedOut: false });

function adapterWith(fn: SpawnFn): OpenClawWisdomAdapter {
  const locator = new CtLocator({ env: {}, spawnFn: fn, candidates: () => ['/fake/ct'], usable: () => true });
  return new OpenClawWisdomAdapter({ spawnFn: fn, locator });
}
const noSpawn: SpawnFn = async () => ok('Curated Thoughts');

function recall(entries: Array<Record<string, unknown>>, prefix = ''): { content: Array<{ type: string; text: string }>; details: Record<string, unknown> } {
  return { content: [{ type: 'text', text: prefix + JSON.stringify({ wiki_entries: entries, chunks: [] }) }], details: { mcp: true } };
}

describe('snapshotScan (ledger source = before_prompt_build messages, F8/F9)', () => {
  it('reads user content, the persisted model-prompt projection, and tool results — newest first', () => {
    const messages = [
      { role: 'user', content: 'hi', __openclaw: { modelPromptProjection: { version: 1, text: '**A** <!-- ct-fact:a -->\n\nhi' } } },
      { role: 'assistant', content: [{ type: 'text', text: 'ct-fact:ignored-assistant' }] },
      { role: 'toolResult', content: [{ type: 'text', text: '{"wiki_entries":[]}\n<!-- ct-fact:t -->' }] },
      { role: 'user', content: [{ type: 'text', text: 'second <!-- ct-fact:b -->' }] },
    ];
    const scan = snapshotScan(messages);
    expect(scan.all).toEqual(['b', 't', 'a']);
  });

  it('tolerates junk without throwing', () => {
    expect(snapshotScan([null, 3, { role: 'user', content: 5 }, { role: 'user', __openclaw: { modelPromptProjection: 'x' } }]).all).toEqual([]);
    expect(snapshotScan('nope' as unknown as unknown[]).all).toEqual([]);
  });
});

describe('ledger rebuild', () => {
  it('unions snapshot, drained injection ids and bootstrap ids; bootstrap known only when settled', () => {
    const a = adapterWith(noSpawn);
    a.setTurn('s', { messages: [{ role: 'user', content: '<!-- ct-fact:m -->' }], drained: ['d'], bootstrapIds: ['boot'], restored: false });
    const l = a.rebuildLedger({ id: 's' });
    expect(l.idsMostRecentFirst).toEqual(['d', 'm', 'boot']);
    expect(l.has('boot')).toBe(true);
    expect(l.knownBootstrap).toBe(true);
    a.setTurn('s', { messages: [], drained: [], bootstrapIds: null, restored: true });
    expect(a.rebuildLedger({ id: 's' }).knownBootstrap).toBe(false);
    expect(a.restored({ id: 's' })).toBe(true);
  });

  it('an unknown session is an empty ledger', () => {
    expect(adapterWith(noSpawn).rebuildLedger({ id: 'nobody' }).idsMostRecentFirst).toEqual([]);
  });
});

describe('run ledger (autonomous-work spec 2026-10-17: ids that entered context during the run)', () => {
  const turn = (runId: string, ids: string[] = []) => ({
    runId,
    messages: ids.map((id) => ({ role: 'toolResult', content: [{ type: 'text', text: `<!-- ct-fact:${id} -->` }] })),
    drained: [] as string[],
    bootstrapIds: ['boot'],
    restored: false,
  });

  it('noteRunIds joins the ledger newest first, only for the current run', () => {
    const a = adapterWith(noSpawn);
    a.setTurn('s', turn('r1', ['snap']));
    expect(a.hasRun('s', 'r1')).toBe(true);
    expect(a.hasRun('s', 'r2')).toBe(false);
    expect(a.hasRun('other', 'r1')).toBe(false);
    a.noteRunIds('s', 'r1', ['x', 'bad id', 'y']);
    a.noteRunIds('s', 'r2', ['stale']);
    expect(a.rebuildLedger({ id: 's' }).idsMostRecentFirst).toEqual(['y', 'x', 'snap', 'boot']);
  });

  it('a new runId resets the run ledger (its tool results are in the next snapshot); the same runId keeps it', () => {
    const a = adapterWith(noSpawn);
    a.setTurn('s', turn('r1'));
    a.noteRunIds('s', 'r1', ['x']);
    a.setTurn('s', turn('r1')); // a second attempt of the same run
    expect(a.rebuildLedger({ id: 's' }).has('x')).toBe(true);
    a.setTurn('s', turn('r2', ['x']));
    a.noteRunIds('s', 'r2', ['z']);
    expect(a.rebuildLedger({ id: 's' }).idsMostRecentFirst).toEqual(['z', 'x', 'boot']);
  });

  it('cacheLedger unions into the run ledger; cachedLedger is scoped to the run', () => {
    const a = adapterWith(noSpawn);
    a.setTurn('s', turn('r1'));
    a.cacheLedger({ id: 's' }, { idsMostRecentFirst: ['c'], has: (id) => id === 'c', knownBootstrap: true });
    expect(a.cachedLedger({ id: 's' })?.idsMostRecentFirst).toEqual(['c']);
    expect(a.rebuildLedger({ id: 's' }).has('c')).toBe(true);
    a.setTurn('s', turn('r2'));
    expect(a.cachedLedger({ id: 's' })).toBeNull();
    expect(a.rebuildLedger({ id: 's' }).has('c')).toBe(false);
  });

  it('a turn without a runId (legacy callers) still caches for the session', () => {
    const a = adapterWith(noSpawn);
    a.setTurn('s', { messages: [], drained: [], bootstrapIds: null, restored: false });
    a.cacheLedger({ id: 's' }, { idsMostRecentFirst: ['c'], has: (id) => id === 'c', knownBootstrap: false });
    expect(a.cachedLedger({ id: 's' })?.has('c')).toBe(true);
  });
});

describe('N3 recall envelope (m4)', () => {
  it('matches only the projected curated_recall_context tool (incl. collision suffix)', () => {
    expect(isRecallToolName('curated-thoughts__curated_recall_context')).toBe(true);
    expect(isRecallToolName('ct__curated_recall_context-2')).toBe(true);
    expect(isRecallToolName('curated-thoughts__curated_get_wiki_entry')).toBe(false);
    expect(isRecallToolName('curated_recall_context')).toBe(false);
    expect(isRecallToolName(undefined)).toBe(false);
  });

  it('parses ids from plain and structuredContent-prefixed envelopes', () => {
    const a = adapterWith(noSpawn);
    expect(a.envelopeFactIds(recall([{ id: 'x' }, { id: 'y' }, { id: 'bad id' }]))).toEqual(['x', 'y']);
    expect(a.envelopeFactIds(recall([{ id: 'z' }], 'structuredContent:\n'))).toEqual(['z']);
    expect(a.isCtRecallResult({ content: [{ type: 'text', text: 'plain' }] })).toBe(false);
    expect(a.isCtRecallResult(null)).toBe(false);
  });

  it('stubs repeats and appends one marker trailer line per new id, keeping details', () => {
    const a = adapterWith(noSpawn);
    const out = a.rewriteEnvelopeStub(recall([{ id: 'old', text: 'secret' }, { id: 'new', text: 'fresh' }]), ['old'], ['new']) as ReturnType<typeof recall>;
    const text = out.content[0].text;
    const [json, ...trailer] = text.split('\n');
    const inner = JSON.parse(json);
    expect(inner.wiki_entries[0]).toEqual({ id: 'old', in_context: true, note: 'already in context: ct-fact:old' });
    expect(inner.wiki_entries[1].text).toBe('fresh');
    expect(inner.chunks).toEqual([]);
    expect(trailer).toEqual(['<!-- ct-fact:new -->']);
    expect(out.details).toEqual({ mcp: true });
  });

  it('keeps the structuredContent prefix when rewriting', () => {
    const a = adapterWith(noSpawn);
    const out = a.rewriteEnvelopeStub(recall([{ id: 'old' }], 'structuredContent:\n'), ['old'], []) as ReturnType<typeof recall>;
    expect(out.content[0].text.startsWith('structuredContent:\n{')).toBe(true);
  });
});

describe('wisdomMatch capability probe', () => {
  it('probes `ct wisdom match --help` once, then calls match with the core argv', async () => {
    const calls: string[][] = [];
    const fn: SpawnFn = async (spec) => {
      calls.push(spec.args);
      if (spec.args[0] === '--help') return ok('Curated Thoughts');
      if (spec.args.includes('--help')) return ok('usage');
      return ok(JSON.stringify({ entries: [{ id: 'w', title: 't', text: 'x' }], corrections: [] }));
    };
    const a = adapterWith(fn);
    const r1 = await a.wisdomMatch('q', 2, ['e1']);
    const r2 = await a.wisdomMatch('q', 2, []);
    expect(r1.outcome).toBe('ok');
    expect(r2.result?.entries[0].id).toBe('w');
    expect(calls.filter((c) => c.join(' ') === 'wisdom match --help')).toHaveLength(1);
    expect(calls).toContainEqual(['wisdom', 'match', '--json', '--max', '2', '--exclude=e1', '--', 'q']);
  });

  it('latches absent when the subcommand exits non-zero (older CT)', async () => {
    const fn: SpawnFn = async (spec) => (spec.args[0] === '--help' ? ok('Curated Thoughts') : ok('', 2));
    const a = adapterWith(fn);
    await a.wisdomMatch('q', 2, []);
    expect(a.wisdomMatchAbsent()).toBe(true);
  });

  it('reports spawn when no ct binary is found', async () => {
    const fn: SpawnFn = async () => ok('impostor');
    expect((await adapterWith(fn).wisdomMatch('q', 2, [])).outcome).toBe('spawn');
  });
});

describe('activity target flags (spec 2026-11-28 §4)', () => {
  const HELP_WITH_FLAGS = [
    'Usage: ct wisdom match [options]',
    '  --path=PATH      match facts relevant to a file path',
    '  --command=CMD    match facts relevant to a shell command',
    '  --pattern=PAT    match facts relevant to a search pattern',
  ].join('\n');
  const HELP_PLAIN = 'Usage: ct wisdom match [options]\n  --json  emit JSON';
  const HELP_CRLF = HELP_WITH_FLAGS.split('\n').join('\r\n');
  // `--path-prefix` must NOT count as `--path`.
  const HELP_PATH_PREFIX = [
    'Usage: ct wisdom match [options]',
    '  --path-prefix=P  prefix for path lookups',
    '  --command=CMD    match facts relevant to a shell command',
    '  --pattern=PAT    match facts relevant to a search pattern',
  ].join('\n');

  interface Rec { args: string[]; cwd?: string }

  function flagAdapter(help: string, opts: { env?: (() => NodeJS.ProcessEnv) | (() => undefined); matchCode?: number } = {}, log: Rec[] = []): OpenClawWisdomAdapter {
    const fn: SpawnFn = async (spec) => {
      log.push({ args: [...spec.args], ...(spec.cwd !== undefined ? { cwd: spec.cwd } : {}) });
      if (spec.args.length === 1 && spec.args[0] === '--help') return ok('Curated Thoughts CLI'); // locator identity probe
      if (spec.args[2] === '--help') return ok(help);
      return ok(JSON.stringify({ entries: [], corrections: [] }), opts.matchCode ?? 0);
    };
    const locator = new CtLocator({ env: {}, spawnFn: fn, candidates: () => ['/fake/ct'], usable: () => true });
    // An `() => undefined` env source is a legal runtime shape (the getter
    // answers undefined) but not representable in AdapterDeps — cast it
    // through so the fail-closed negative can inject it (r2 review 4).
    const envOpt = opts.env as (() => NodeJS.ProcessEnv) | undefined;
    return new OpenClawWisdomAdapter({ spawnFn: fn, locator, ...(envOpt ? { env: envOpt } : {}) });
  }

  const isHelp = (r: Rec) => r.args.at(-1) === '--help';

  it('two concurrent first calls share the warming promise: ONE --help spawn and both go flag form', async () => {
    const root = realpathSync.native(mkdtempSync(join(tmpdir(), 'ocl-flags-a-')));
    try {
      const log: Rec[] = [];
      const a = flagAdapter(HELP_WITH_FLAGS, { env: () => ({}) }, log);
      const [p, c] = await Promise.all([
        a.wisdomMatch('a.ts', 1, [], undefined, { kind: 'path', root }),
        a.wisdomMatch('pnpm test', 1, [], undefined, { kind: 'command' }),
      ]);
      expect(p.outcome).toBe('ok');
      expect(c.outcome).toBe('ok');
      expect(log.filter(isHelp)).toHaveLength(2); // locator identity probe + ONE capability probe
      const pathMatch = log.find((r) => r.args.at(-1) === '--path=a.ts');
      expect(pathMatch?.cwd).toBe(root);
      const cmdMatch = log.find((r) => r.args.at(-1) === '--command=pnpm test');
      expect(cmdMatch?.cwd).toBeUndefined();
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('with no env dep a read activity on a flag-capable ct goes positional (fails closed in core)', async () => {
    const root = realpathSync.native(mkdtempSync(join(tmpdir(), 'ocl-flags-b-')));
    try {
      const log: Rec[] = [];
      const a = flagAdapter(HELP_WITH_FLAGS, {}, log); // no `env` dep
      expect((await a.wisdomMatch('a.ts', 1, [], undefined, { kind: 'path', root })).outcome).toBe('ok');
      const rec = log.find((r) => !isHelp(r));
      expect(rec?.args.slice(rec.args.indexOf('--'))).toEqual(['--', 'a.ts']);
      expect(rec?.cwd).toBeUndefined();
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('resetDiscoveryAndProbeCaches clears targetFlags: flag knowledge does not survive the reset', async () => {
  const log: Rec[] = [];
  let help = HELP_WITH_FLAGS;
    const fn: SpawnFn = async (spec) => {
      log.push({ args: [...spec.args] });
      if (spec.args.length === 1 && spec.args[0] === '--help') return ok('Curated Thoughts CLI'); // locator identity probe
      if (spec.args[2] === '--help') return ok(help);
      return ok(JSON.stringify({ entries: [], corrections: [] }));
    };
    const locator = new CtLocator({ env: {}, spawnFn: fn, candidates: () => ['/fake/ct'], usable: () => true });
    const a = new OpenClawWisdomAdapter({ spawnFn: fn, locator, env: () => ({}) });
    expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'command' })).outcome).toBe('ok');
    expect(log.find((r) => !isHelp(r))?.args.at(-1)).toBe('--command=q'); // flag form before reset
    a.resetDiscoveryAndProbeCaches();
    help = HELP_PLAIN;
    expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'command' })).outcome).toBe('ok');
    expect(log.filter(isHelp)).toHaveLength(4); // reset also drops the locator cache: identity + probe again
    expect(log.filter((r) => !isHelp(r))[1].args.slice(-2)).toEqual(['--', 'q']); // positional: no flags survived the reset
  });

  it('downgrade: a flag call exiting non-zero (not aborted) clears capable and targetFlags; the next ready() re-probes', async () => {
    const log: Rec[] = [];
    let help = HELP_WITH_FLAGS;
    const fn: SpawnFn = async (spec) => {
      log.push({ args: [...spec.args] });
      if (spec.args.length === 1 && spec.args[0] === '--help') return ok('Curated Thoughts CLI'); // locator identity probe
      if (spec.args[2] === '--help') return ok(help);
      return ok(JSON.stringify({ entries: [], corrections: [] }), help === HELP_PLAIN ? 0 : 1);
    };
    const locator = new CtLocator({ env: {}, spawnFn: fn, candidates: () => ['/fake/ct'], usable: () => true });
    const a = new OpenClawWisdomAdapter({ spawnFn: fn, locator, env: () => ({}) });
    expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'command' })).outcome).toBe('timeout_or_exit');
    expect(log.filter(isHelp)).toHaveLength(2); // identity + one probe
    // the failed call is charged once: the next call re-probes once, gets plain
    // help (ct downgraded), and goes positional
    help = HELP_PLAIN;
    expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'command' })).outcome).toBe('ok');
    expect(log.filter(isHelp)).toHaveLength(3); // exactly one re-probe (the locator cache survives: capability probe only)
    expect(log.filter((r) => !isHelp(r))).toHaveLength(2); // no third match spawn
    expect(log.filter((r) => !isHelp(r))[1].args.slice(-2)).toEqual(['--', 'q']); // positional on the downgraded ct
  });

  it('an aborted flag call does not clear targetFlags (no re-probe, still flag form)', async () => {
    const log: Rec[] = [];
    const fn: SpawnFn = async (spec) => {
      log.push({ args: [...spec.args] });
      if (spec.args.length === 1 && spec.args[0] === '--help') return ok('Curated Thoughts CLI'); // locator identity probe
      if (spec.args[2] === '--help') return ok(HELP_WITH_FLAGS);
      if (spec.args.at(-1) === '--command=aborted-q') return { code: 1, stdout: '', stderr: '', spawnError: false, timedOut: false, aborted: true };
      return ok(JSON.stringify({ entries: [], corrections: [] }));
    };
    const locator = new CtLocator({ env: {}, spawnFn: fn, candidates: () => ['/fake/ct'], usable: () => true });
    const a = new OpenClawWisdomAdapter({ spawnFn: fn, locator, env: () => ({}) });
    expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'command' })).outcome).toBe('ok');
    const abort = new AbortController();
    abort.abort();
    expect((await a.wisdomMatch('aborted-q', 1, [], abort.signal, { kind: 'command' })).outcome).toBe('aborted');
    expect(log.filter(isHelp)).toHaveLength(2); // no re-probe
    expect((await a.wisdomMatch('r', 1, [], undefined, { kind: 'command' })).outcome).toBe('ok');
    expect(log.find((r) => r.args.at(-1) === '--command=r')).toBeTruthy(); // still flag form
    expect(log.filter(isHelp)).toHaveLength(2);
  });

  it('positional fallback timeout does NOT reset capability or targetFlags (sentFlagForm false)', async () => {
    // Target present (opts defined) but the root does not exist at check
    // time: the core sends the positional form, whose timeout says nothing
    // about the flags — no re-probe (approved spec 2026-11-30 §Rule 3).
    const log: Rec[] = [];
    const a = flagAdapter(HELP_WITH_FLAGS, { env: () => ({}), matchCode: 1 }, log);
    const res = await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root: join(tmpdir(), 'ocl-unsafe-root-nonexistent') });
    expect(res.outcome).toBe('timeout_or_exit');
    expect(res.sentFlagForm).toBe(false);
    // The positional failure implicates no flags: the next call keeps the
    // cached probe (the old `opts !== undefined` reset re-probed here).
    expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root: join(tmpdir(), 'ocl-unsafe-root-nonexistent') })).outcome).toBe('timeout_or_exit');
    expect(log.filter(isHelp)).toHaveLength(2); // locator identity + one probe: capability still advertised
  });

  it('true flag-form timeout still resets capability and targetFlags (sentFlagForm true)', async () => {
    const root = realpathSync.native(mkdtempSync(join(tmpdir(), 'ocl-flags-reset-')));
    try {
      const log: Rec[] = [];
      const a = flagAdapter(HELP_WITH_FLAGS, { env: () => ({}), matchCode: 1 }, log);
      const res = await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root });
      expect(res.outcome).toBe('timeout_or_exit');
      expect(res.sentFlagForm).toBe(true);
      // The flag form was actually sent: the next ready() re-probes once.
      expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root })).outcome).toBe('timeout_or_exit');
      expect(log.filter(isHelp)).toHaveLength(3); // identity + probe + one re-probe
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('cwd_gone does NOT reset capability or targetFlags (pin; sentFlagForm true)', async () => {
    // adapter.ts keeps cwd_gone out of the reset; pin it so the sent-form
    // narrowing cannot silently change that path (r1 review m7). The ct path
    // must be a real file for the core's cwd_gone classification.
    const root = realpathSync.native(mkdtempSync(join(tmpdir(), 'ocl-flags-gone-')));
    try {
      const log: Rec[] = [];
      const fn: SpawnFn = async (spec) => {
        log.push({ args: [...spec.args], ...(spec.cwd !== undefined ? { cwd: spec.cwd } : {}) });
        if (spec.args.length === 1 && spec.args[0] === '--help') return ok('Curated Thoughts CLI'); // locator identity probe
        if (spec.args[2] === '--help') return ok(HELP_WITH_FLAGS);
        rmSync(root, { recursive: true, force: true });
        return { code: 1, stdout: '', stderr: '', spawnError: true, timedOut: false, launchError: true };
      };
      const locator = new CtLocator({ env: {}, spawnFn: fn, candidates: () => [process.execPath], usable: () => true });
      const a = new OpenClawWisdomAdapter({ spawnFn: fn, locator, env: () => ({}) });
      const res = await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root });
      expect(res.outcome).toBe('cwd_gone');
      // The argv carried --path= (the root passed the check): honest report.
      expect(res.sentFlagForm).toBe(true);
      expect(log.filter(isHelp)).toHaveLength(2); // identity + one probe: no re-probe, flags kept
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('CRLF help still detects the flags; a --path-prefix-only help still rejects', async () => {
    const log: Rec[] = [];
    const a = flagAdapter(HELP_CRLF, { env: () => ({}) }, log);
    expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'pattern' })).outcome).toBe('ok');
    expect(log.find((r) => !isHelp(r))?.args.at(-1)).toBe('--pattern=q');
    const log2: Rec[] = [];
    const b = flagAdapter(HELP_PATH_PREFIX, { env: () => ({}) }, log2);
    expect((await b.wisdomMatch('q', 1, [], undefined, { kind: 'pattern' })).outcome).toBe('ok');
    expect(log2.find((r) => !isHelp(r))?.args.slice(-2)).toEqual(['--', 'q']);
  });

  it('a target that looks like a flag rides as ONE --path=<q> element, never split, never followed by --', async () => {
    const root = realpathSync.native(mkdtempSync(join(tmpdir(), 'ocl-flags-c-')));
    try {
      const log: Rec[] = [];
      const a = flagAdapter(HELP_WITH_FLAGS, { env: () => ({}) }, log);
      expect((await a.wisdomMatch('-weird', 1, [], undefined, { kind: 'path', root })).outcome).toBe('ok');
      const rec = log.find((r) => !isHelp(r));
      expect(rec?.args.at(-1)).toBe('--path=-weird');
      expect(rec?.args).not.toContain('--');
      expect((await a.wisdomMatch('--max 999', 1, [], undefined, { kind: 'path', root })).outcome).toBe('ok');
      expect(log.filter((r) => !isHelp(r))[1].args.at(-1)).toBe('--path=--max 999');
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  // Task 8 (#107 item 3): SpawnLike carries no env field — core consumes env
  // for rootCwdOk only. cwd + the `--path=` argv tail together prove env
  // reached the core safety check: rootCwdOk fails closed without it
  // (root_cwd.ts:45) and a failed check downgrades the argv to the positional
  // tail. OpenClaw reads env through a GETTER (`this.deps.env?.()`), so the
  // negative case injects `env: () => undefined`.
  it('passes cwd to the spawn for a safe root (positive)', async () => {
    const root = realpathSync.native(mkdtempSync(join(tmpdir(), 'ocl-env-cwd-')));
    try {
      const log: Rec[] = [];
      const a = flagAdapter(HELP_WITH_FLAGS, { env: () => ({}) }, log);
      expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root })).outcome).toBe('ok');
      const spec = log.find((r) => r.args.at(-1) === '--path=q')!;
      expect(spec.cwd).toBe(root);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('fail-closed negative: env unavailable → no cwd, positional tail', async () => {
    const root = realpathSync.native(mkdtempSync(join(tmpdir(), 'ocl-env-none-')));
    try {
      const log: Rec[] = [];
      const a = flagAdapter(HELP_WITH_FLAGS, { env: () => undefined }, log);
      expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root })).outcome).toBe('ok');
      const rec = log.find((r) => !isHelp(r))!;
      expect(rec.cwd).toBeUndefined();
      expect(rec.args.includes('--path=q')).toBe(false);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});
