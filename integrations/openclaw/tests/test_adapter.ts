import { mkdirSync, mkdtempSync, realpathSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { describe, it, expect, vi, afterEach } from 'vitest';
import type { SpawnFn, SpawnOutcome } from '@equational-applications/ct-wisdom-core';
import {
  OpenClawWisdomAdapter,
  isRecallToolName,
  snapshotScan,
} from '../src/wisdom/adapter.js';
import { CtLocator } from '../src/wisdom/discover.js';

const ok = (stdout: string, code = 0): SpawnOutcome => ({ code, stdout, stderr: '', spawnError: false, timedOut: false });

function adapterWith(fn: SpawnFn, over: Partial<ConstructorParameters<typeof OpenClawWisdomAdapter>[0]> = {}): OpenClawWisdomAdapter {
  const locator = new CtLocator({ env: {}, spawnFn: fn, candidates: () => ['/fake/ct'], usable: () => true });
  return new OpenClawWisdomAdapter({ spawnFn: fn, locator, ...over });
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
    expect(log.filter(isHelp)).toHaveLength(4); // reset also drops the locator cache: identity + probe again (#117 adds no settle: this flag call succeeded)
    expect(log.filter((r) => !isHelp(r))[1].args.slice(-2)).toEqual(['--', 'q']); // positional: no flags survived the reset
  });

  it('a flag call exiting non-zero marks positional: capable KEPT, positional next, no re-probe (#117: adapted)', async () => {
    // Adapted from the pre-#117 downgrade test (which re-probed): the mark
    // now holds the probe answer — no re-probe, no flag retry until TTL
    // (spec 2026-12-04 D3/D4); one settle probe confirms it.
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
    expect(log.filter(isHelp)).toHaveLength(3); // identity + one probe + one settle probe
    // under the fresh mark: positional, no re-probe, exactly one prior match spawn
    help = HELP_PLAIN;
    expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'command' })).outcome).toBe('ok');
    expect(log.filter(isHelp)).toHaveLength(3); // the mark keeps the probe answer: quiet
    expect(log.filter((r) => !isHelp(r))).toHaveLength(2); // the failed flag call + the positional call
    expect(log.filter((r) => !isHelp(r))[1].args.slice(-2)).toEqual(['--', 'q']); // positional under the mark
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

  it('a flag-form failure marks positional and settles instead of re-probing (#117: adapted from the pre-#117 reset test)', async () => {
    // Adapted (never deleted) from the pre-#117 "still resets capability and
    // targetFlags" test: #117 replaces the re-probe with the mark + settle
    // probe (spec 2026-12-04 D3) — capable is KEPT (the mark holds the
    // probe answer), the next call goes positional, and one settle decides.
    const root = realpathSync.native(mkdtempSync(join(tmpdir(), 'ocl-flags-reset-')));
    try {
      const log: Rec[] = [];
      const a = flagAdapter(HELP_WITH_FLAGS, { env: () => ({}), matchCode: 1 }, log);
      const res = await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root });
      expect(res.outcome).toBe('timeout_or_exit');
      expect(res.sentFlagForm).toBe(true);
      // The flag form was actually sent: the mark + settle fire (identity +
      // probe + settle), and the next call goes positional WITHOUT a re-probe.
      expect(log.filter(isHelp)).toHaveLength(3);
      const res2 = await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root });
      expect(res2.sentFlagForm).toBe(false); // positional under the fresh mark
      expect(res2.outcome).toBe('timeout_or_exit'); // matchCode 1 still fails
      expect(log.filter(isHelp)).toHaveLength(3); // no re-probe, no retry until TTL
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

// ─── #117: the "flags failed" mark (spec 2026-12-04 D2-D7) ──────────────

const HELP_WITH_FLAGS_117 = [
  'Usage: ct wisdom match [options]',
  '  --path=PATH      match facts relevant to a file path',
  '  --command=CMD    match facts relevant to a shell command',
  '  --pattern=PAT    match facts relevant to a search pattern',
].join('\n');
const HELP_WITHOUT_FLAGS_117 = 'Usage: ct wisdom match [options]\n  --json  emit JSON';

/** Fixture lesson from Tasks 2/3: the TARGET root must be a REAL directory — core's rootCwdOk rejects fake roots, so sentFlagForm never becomes true. */
const realRoot117 = (label: string) => realpathSync.native(mkdtempSync(join(tmpdir(), label)));
const target117 = (root: string) => ({ kind: 'path' as const, root });

const flush117 = async () => {
  await vi.advanceTimersByTimeAsync(1);
};

/**
 * Spawn stub (fixture lessons 2-3): fails ONLY flag-form match calls
 * (args carrying `--path=` / `--command=` / `--pattern=`), succeeds
 * positional ones, and serves `helpAnswers[n]` to the `wisdom match
 * --help` capability/settle probes (default: with flags). The locator
 * identity probe (`['--help']`) always succeeds and is counted
 * separately from the capability probes via `capabilityHelps()`.
 */
function helpAdapterWith117(
  helpAnswers: Array<Promise<SpawnOutcome> | SpawnOutcome> = [],
): { a: OpenClawWisdomAdapter; capabilityHelps: () => number } {
  let n = 0;
  let capHelps = 0;
  const fn: SpawnFn = async (spec) => {
    if (spec.args.length === 1 && spec.args[0] === '--help') return ok('Curated Thoughts CLI'); // locator identity probe
    if (spec.args[2] === '--help') {
      capHelps += 1;
      const canned = helpAnswers[n];
      n += 1;
      if (canned instanceof Promise) return canned;
      if (canned) return canned;
      return ok(HELP_WITH_FLAGS_117);
    }
    if (spec.args.some((a) => /^--(path|command|pattern)=/.test(a))) {
      return { code: 1, stdout: '', stderr: '', spawnError: false, timedOut: false };
    }
    return ok(JSON.stringify({ entries: [], corrections: [] }));
  };
  return { a: adapterWith(fn, { env: () => ({}) }), capabilityHelps: () => capHelps };
}

describe('#117 targets-fail mark (spec 2026-12-04)', () => {
  // T4 m4 fold: fake `performance` leaks across tests without this.
  afterEach(() => {
    vi.useRealTimers();
  });

  it('a flag-form failure marks positional: one failed flag call, no re-probe, no retry until the TTL', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const root = realRoot117('ocl-ttl-loop-');
    try {
      const { a, capabilityHelps } = helpAdapterWith117();

      // Call 1: probe passes with flags, the flag form is sent, it fails.
      const res1 = await a.wisdomMatch('q', 2, [], undefined, target117(root));
      expect(res1.sentFlagForm).toBe(true);
      expect(res1.outcome).toBe('timeout_or_exit');
      await flush117(); // the settle probe lands and confirms the mark

      // Call 2: positional under the mark; no re-probe, no flag retry.
      const res2 = await a.wisdomMatch('q', 2, [], undefined, target117(root));
      expect(res2.sentFlagForm).toBe(false);
      expect(res2.outcome).toBe('ok');
      expect(capabilityHelps()).toBe(2); // initial probe + settle probe, then quiet

      // Calls under a fresh mark spawn only the positional match itself.
      await a.wisdomMatch('q', 2, [], undefined, target117(root));
      expect(capabilityHelps()).toBe(2); // no more probes at all
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('an expired mark drops the whole probe answer and re-probes (through ready())', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const root = realRoot117('ocl-ttl-exp-');
    try {
      const { a, capabilityHelps } = helpAdapterWith117();
      await a.wisdomMatch('q', 2, [], undefined, target117(root));
      await flush117();
      expect(capabilityHelps()).toBe(2); // probe + settle

      await vi.advanceTimersByTimeAsync(3_600_000); // the TTL passes
      const res = await a.wisdomMatch('q', 2, [], undefined, target117(root));
      expect(res.sentFlagForm).toBe(true); // fresh answer: flags again
      await flush117();
      expect(capabilityHelps()).toBe(4); // re-probe + fresh failure's settle (fired without awaiting)
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('a settle answer without the flags stores the downgrade: no mark, no flag retry', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const root = realRoot117('ocl-ttl-dg-');
    try {
      const { a, capabilityHelps } = helpAdapterWith117([
        ok(HELP_WITH_FLAGS_117), // initial probe: flags
        ok(HELP_WITHOUT_FLAGS_117), // settle: no flags
      ]);
      expect((await a.wisdomMatch('q', 2, [], undefined, target117(root))).sentFlagForm).toBe(true);
      await flush117();

      const res = await a.wisdomMatch('q', 2, [], undefined, target117(root));
      expect(res.sentFlagForm).toBe(false); // downgrade stored
      expect(capabilityHelps()).toBe(2); // no re-probe
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('a settle exit 1 latches the absence and drops the mark', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const root = realRoot117('ocl-ttl-abs-');
    try {
      const { a } = helpAdapterWith117([
        ok(HELP_WITH_FLAGS_117),
        ok('', 1),
      ]);
      expect((await a.wisdomMatch('q', 2, [], undefined, target117(root))).sentFlagForm).toBe(true);
      await flush117();
      expect(a.wisdomMatchAbsent()).toBe(true);
      expect((await a.wisdomMatch('q', 2, [], undefined, target117(root))).sentFlagForm).toBe(false);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('a settle that cannot answer forgets the probe state: the next call re-probes', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const root = realRoot117('ocl-ttl-fg-');
    try {
      const { a, capabilityHelps } = helpAdapterWith117([
        ok(HELP_WITH_FLAGS_117),
        { code: 1, stdout: '', stderr: '', spawnError: true, timedOut: false },
      ]);
      await a.wisdomMatch('q', 2, [], undefined, target117(root));
      await flush117();
      await a.wisdomMatch('q', 2, [], undefined, target117(root)); // re-probes, flags again, fails again
      await flush117();
      expect(capabilityHelps()).toBe(4); // re-probe + its own settle happened
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('a settle probe landing after an expiry drop writes nothing (stale-settle race, deferred)', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const root = realRoot117('ocl-ttl-race-');
    try {
      let release!: (o: SpawnOutcome) => void;
      const gate = new Promise<SpawnOutcome>((r) => {
        release = r;
      });
      const { a, capabilityHelps } = helpAdapterWith117([
        ok(HELP_WITH_FLAGS_117), // initial probe
        gate, // the settle probe: held in flight
        ok(HELP_WITHOUT_FLAGS_117), // the expiry re-probe: no flags
      ]);
      await a.wisdomMatch('q', 2, [], undefined, target117(root)); // flag form fails; settle in flight
      await vi.advanceTimersByTimeAsync(3_600_000); // TTL passes
      const res2 = await a.wisdomMatch('q', 2, [], undefined, target117(root)); // re-probe: no flags
      expect(res2.sentFlagForm).toBe(false);
      release(ok(HELP_WITH_FLAGS_117)); // the stale settle lands
      await flush117();
      const res3 = await a.wisdomMatch('q', 2, [], undefined, target117(root));
      expect(res3.sentFlagForm).toBe(false); // the stale settle wrote nothing
      expect(capabilityHelps()).toBe(3); // no extra probe from the stale settle
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('a throwing settle probe stays silent (no unhandled rejection)', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const root = realRoot117('ocl-ttl-thr-');
    try {
      const { a } = helpAdapterWith117([
        ok(HELP_WITH_FLAGS_117),
        Promise.reject(new Error('spawn exploded')),
      ]);
      await a.wisdomMatch('q', 2, [], undefined, target117(root));
      await flush117(); // the rejection is swallowed
      expect((await a.wisdomMatch('q', 2, [], undefined, target117(root))).sentFlagForm).toBe(false);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('after an expiry drop, ready() re-probes: no stale memoized warm (fold 3)', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const root = realRoot117('ocl-ttl-warm-');
    try {
      let helpCalls = 0;
      const fn: SpawnFn = async (spec) => {
        if (spec.args.length === 1 && spec.args[0] === '--help') return ok('Curated Thoughts CLI'); // locator identity probe
        if (spec.args[2] === '--help') {
          helpCalls += 1;
          return ok(HELP_WITH_FLAGS_117);
        }
        if (spec.args.some((a) => /^--(path|command|pattern)=/.test(a))) {
          return { code: 1, stdout: '', stderr: '', spawnError: false, timedOut: false };
        }
        return ok(JSON.stringify({ entries: [], corrections: [] }));
      };
      const a = adapterWith(fn, { env: () => ({}) });
      await a.ready();
      expect(helpCalls).toBe(1);
      await a.wisdomMatch('q', 2, [], undefined, target117(root)); // flag form fails; settle lands
      await flush117();
      expect(helpCalls).toBe(2);
      await vi.advanceTimersByTimeAsync(3_600_000); // expiry: the drop happens on the next wisdomMatch
      const res = await a.wisdomMatch('q', 2, [], undefined, target117(root)); // drop → ready() re-probes → flags again → fails → settle
      expect(res.sentFlagForm).toBe(true);
      await flush117();
      expect(helpCalls).toBe(4); // re-probed after the drop (1 initial + 1 settle + 1 re-probe) + the fresh failure's settle
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("after a reset, the fresh probe's answer stands: the in-flight settle lands as a no-op (rung-2 MAJOR fold)", async () => {
    // Reset now clears the mark AND bumps the epoch. The settle launched
    // before the reset carries expectedMark m1, which the reset turned into
    // null — its landing is a no-op. The fresh probe launched after the reset
    // captured the new epoch and the null mark, so its answer legitimately
    // stands (pre-fold: the kept m1 made the settle land for real and the
    // probe's write get discarded — capabilityKnown stayed false).
    vi.useFakeTimers({ toFake: ['performance'] });
    const root = realRoot117('ocl-ttl-guard-');
    try {
      let releaseSettle!: (o: SpawnOutcome) => void;
      let releaseProbe!: (o: SpawnOutcome) => void;
      const settleGate = new Promise<SpawnOutcome>((r) => {
        releaseSettle = r;
      });
      const probeGate = new Promise<SpawnOutcome>((r) => {
        releaseProbe = r;
      });
      const { a } = helpAdapterWith117([
        ok(HELP_WITH_FLAGS_117), // initial probe: flags
        settleGate, // the settle probe: held in flight
        probeGate, // the fresh probe launched by ready() after the reset
      ]);
      await a.wisdomMatch('q', 2, [], undefined, target117(root)); // flag form fails; mark m1; settle in flight
      a.resetDiscoveryAndProbeCaches(); // the mark clears to null; the epoch bumps
      const warming = a.ready(); // fresh probe captures epoch e1 + expectedMark null, then waits
      releaseSettle(ok(HELP_WITHOUT_FLAGS_117)); // the stale settle lands: m1 ≠ null → no-op
      await flush117();
      releaseProbe(ok(HELP_WITH_FLAGS_117)); // the fresh probe lands: epoch e1, mark null → writes
      await warming;
      await flush117();
      expect(a.capabilityKnown()).toBe(true); // the fresh probe's answer stands
      const res = await a.wisdomMatch('q', 2, [], undefined, target117(root)); // flags stand → flag form sent once
      expect(res.sentFlagForm).toBe(true);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('fail with flags, reset, next call: re-probe then ONE bounded flag retry, positional after its settle', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const root = realRoot117('ocl-ttl-reset-');
    try {
      const { a, capabilityHelps } = helpAdapterWith117([
        ok(HELP_WITH_FLAGS_117), // initial probe: flags
        ok(HELP_WITH_FLAGS_117), // the first failure's settle: the mark is confirmed
        ok(HELP_WITH_FLAGS_117), // the post-reset re-probe: flags advertised
        ok(HELP_WITH_FLAGS_117), // the retry's own settle: confirms the fresh mark
      ]);
      await a.wisdomMatch('q', 2, [], undefined, target117(root)); // flag form fails; mark confirmed by settle
      await flush117();
      expect(capabilityHelps()).toBe(2); // initial probe + settle
      a.resetDiscoveryAndProbeCaches(); // clears the mark (rung-2 fold)
      const res = await a.wisdomMatch('q', 2, [], undefined, target117(root)); // re-probe (flags) → ONE flag retry → fails → fresh mark + settle
      expect(res.sentFlagForm).toBe(true);
      await flush117();
      expect(capabilityHelps()).toBe(4); // the retry is bounded: one re-probe + one settle, no more
      const res2 = await a.wisdomMatch('q', 2, [], undefined, target117(root)); // the retry's fresh mark holds: positional
      expect(res2.sentFlagForm).toBe(false);
      expect(capabilityHelps()).toBe(4); // the mark holds the probe answer: no re-probe
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('a reset landing during the warm re-warms: the discarded probe answer does not read as spawn (rung-3 MINOR fold)', async () => {
    // Reset bumps the epoch while the warm probe is in flight, so the probe's
    // answer is discarded (probe() returns null, ready() ignores it) and
    // `capable` stays null. Pre-fold, this call read the null as "no ct" and
    // returned a spurious `spawn`; now the fresh state gets one bounded
    // re-warm and the query proceeds on the re-warm's decision.
    vi.useFakeTimers({ toFake: ['performance'] });
    const root = realRoot117('ocl-ttl-discard-');
    try {
      let releaseProbe!: (o: SpawnOutcome) => void;
      const probeGate = new Promise<SpawnOutcome>((r) => {
        releaseProbe = r;
      });
      const { a, capabilityHelps } = helpAdapterWith117([
        probeGate, // the warm probe: held in flight across the reset
        ok(HELP_WITH_FLAGS_117), // the post-reset re-warm probe: flags advertised
        ok(HELP_WITH_FLAGS_117), // the failed flag form's settle: confirms the fresh mark
      ]);
      const pending = a.wisdomMatch('q', 2, [], undefined, target117(root)); // warm probe in flight
      await flush117(); // the warm's spawn is initiated
      a.resetDiscoveryAndProbeCaches(); // the epoch bumps: the in-flight answer will be discarded
      releaseProbe(ok(HELP_WITH_FLAGS_117));
      const res = await pending;
      expect(res.outcome).toBe('timeout_or_exit'); // NOT `spawn`: the re-warm decided flags → flag form
      expect(res.sentFlagForm).toBe(true);
      await flush117(); // the settle lands and confirms the mark
      expect(capabilityHelps()).toBe(3); // warm + re-warm + the failure's settle — bounded, no extra
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('the failure handler holds the answer beside the mark: no flag form under a live mark (T4 m1 fold)', async () => {
    // A reset lands while the flag form is in flight, so capable and
    // probedPath are null when the failure handler sets the mark. Pre-fold,
    // the next call re-warmed and re-advertised the flag form under the live
    // mark; the fold restores capable/probedPath beside the mark (parity:
    // mark_targets_failed `_capability.setdefault(ct_path, True)`).
    vi.useFakeTimers({ toFake: ['performance'] });
    const root = realRoot117('ocl-ttl-hold-');
    try {
      let releaseFlag!: (o: SpawnOutcome) => void;
      const flagGate = new Promise<SpawnOutcome>((r) => {
        releaseFlag = r;
      });
      let flagCalls = 0;
      let helpCount = 0;
      const fn: SpawnFn = async (spec) => {
        if (spec.args.length === 1 && spec.args[0] === '--help') return ok('Curated Thoughts CLI'); // locator identity probe
        if (spec.args[2] === '--help') {
          helpCount += 1;
          return ok(HELP_WITH_FLAGS_117);
        }
        if (spec.args.some((a) => /^--(path|command|pattern)=/.test(a))) {
          flagCalls += 1;
          if (flagCalls === 1) return flagGate; // the first flag form: held across the reset
          return { code: 1, stdout: '', stderr: '', spawnError: false, timedOut: false };
        }
        return ok(JSON.stringify({ entries: [], corrections: [] }));
      };
      const locator = new CtLocator({ env: {}, spawnFn: fn, candidates: () => ['/fake/ct'], usable: () => true });
      const a = new OpenClawWisdomAdapter({ spawnFn: fn, locator, env: () => ({}) });
      const p = a.wisdomMatch('q', 2, [], undefined, target117(root)); // warm → flags → parks on the flag gate
      await flush117(); // the flag form spawn is initiated
      a.resetDiscoveryAndProbeCaches(); // the reset lands MID-FLAG-CALL: capable=null, probedPath=null
      releaseFlag({ code: 1, stdout: '', stderr: '', spawnError: false, timedOut: false }); // fails → mark set
      const res = await p;
      expect(res.sentFlagForm).toBe(true);
      await flush117(); // the settle lands
      const res2 = await a.wisdomMatch('q', 2, [], undefined, target117(root));
      // Post-fold the answer is held beside the mark: positional, no re-warm.
      expect(res2.sentFlagForm).toBe(false);
      expect(helpCount).toBe(2); // warm probe + settle only — no re-warm under the live mark
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('a settle result from a superseded discovery generation writes nothing (T4-CR Major fold)', async () => {
    // A's settle is held in flight; bootstrap invalidates the shared locator
    // and discovery accepts B (B probed, B's flag form fails, fresh mark).
    // Releasing A's settle with exit 1 must not latch absence over B's
    // working answer — the settle is bound to the discovery generation.
    vi.useFakeTimers({ toFake: ['performance'] });
    const root = realRoot117('ocl-gen-');
    try {
      let candidates = '/fake/ct-a';
      let releaseSettle!: (o: SpawnOutcome) => void;
      const settleGate = new Promise<SpawnOutcome>((r) => {
        releaseSettle = r;
      });
      let helpCount = 0;
      const fn: SpawnFn = async (spec) => {
        if (spec.args.length === 1 && spec.args[0] === '--help') return ok('Curated Thoughts CLI'); // locator identity probe
        if (spec.args[2] === '--help') {
          helpCount += 1;
          if (helpCount === 2) return settleGate; // A's settle: held across the discovery change
          return ok(HELP_WITH_FLAGS_117);
        }
        if (spec.args.some((a) => /^--(path|command|pattern)=/.test(a))) {
          return { code: 1, stdout: '', stderr: '', spawnError: false, timedOut: false }; // flag forms fail
        }
        return ok(JSON.stringify({ entries: [], corrections: [] }));
      };
      const locator = new CtLocator({ env: {}, spawnFn: fn, candidates: () => [candidates], usable: () => true });
      const a = new OpenClawWisdomAdapter({ spawnFn: fn, locator, env: () => ({}) });
      await a.wisdomMatch('q', 2, [], undefined, target117(root)); // A: warm → flags → flag form fails → mark + settle (gated)
      locator.invalidate(); // bootstrap invalidates the shared locator
      candidates = '/fake/ct-b'; // discovery accepts B on the next walk
      const res2 = await a.wisdomMatch('q', 2, [], undefined, target117(root)); // stale answer dropped → re-warm B → flags → flag form fails → fresh mark
      expect(res2.sentFlagForm).toBe(true);
      releaseSettle({ code: 1, stdout: '', stderr: '', spawnError: false, timedOut: false }); // A's stale settle: exit 1
      await flush117(); // (A's settle rejected; B's settle lands and confirms)
      expect(a.wisdomMatchAbsent()).toBe(false); // the stale settle wrote nothing
      const res3 = await a.wisdomMatch('q', 2, [], undefined, target117(root));
      expect(res3.sentFlagForm).toBe(false); // B's fresh mark still bounds
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('a signal-ended settle (code null) forgets instead of latching absence (T4-CR minor fold)', async () => {
    // The production binding reports a signal-ended settle child as
    // `code: null` with no spawnError/timedOut/aborted flag. That is "no
    // answer" (D4 row 4), never a deterministic absence.
    vi.useFakeTimers({ toFake: ['performance'] });
    const root = realRoot117('ocl-null-');
    try {
      let releaseSettle!: (o: SpawnOutcome) => void;
      const settleGate = new Promise<SpawnOutcome>((r) => {
        releaseSettle = r;
      });
      const { a } = helpAdapterWith117([
        ok(HELP_WITH_FLAGS_117), // probe: flags
        settleGate, // the settle: released with code null
        ok(HELP_WITH_FLAGS_117), // the forget's next warm probe: flags
      ]);
      await a.wisdomMatch('q', 2, [], undefined, target117(root)); // flag form fails → mark + settle (gated)
      releaseSettle({ code: null, stdout: '', stderr: '', spawnError: false, timedOut: false });
      await flush117(); // the forget lands
      expect(a.wisdomMatchAbsent()).toBe(false); // no absence latch from an unanswered probe
      const res = await a.wisdomMatch('q', 2, [], undefined, target117(root));
      expect(res.sentFlagForm).toBe(true); // the forget's re-warm re-decides: flags again
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});

// ─── #117 fold (rung 1 MAJOR): path-change drop on the tracked path ─────────

describe('#117 path change (spec D6, rung-1 fold)', () => {
  const HELP_WITH_FLAGS = [
    'Usage: ct wisdom match [options]',
    '  --path <path>        match facts near a path',
    '  --command <command>  match facts for a command',
    '  --pattern <pattern>  match facts by pattern',
  ].join('\n');
  const TARGET = { kind: 'path' as const, root: tmpdir() };
  const flush = async () => {
    await vi.advanceTimersByTimeAsync(1);
  };

  it('a ct path change drops the mark and re-probes the new path', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    let ctPath = '/fake/ct';
    let helpCalls = 0;
    const fn: SpawnFn = async (spec) => {
      if (spec.args[0] === '--help') {
        // The locator's discovery probe: it accepts a candidate only when the
        // output names Curated Thoughts.
        return { code: 0, stdout: 'Curated Thoughts CLI', stderr: '', spawnError: false, timedOut: false };
      }
      if (spec.args.includes('--help')) {
        helpCalls += 1;
        return ok(HELP_WITH_FLAGS); // the adapter's capability probe
      }
      return { code: 1, stdout: '', stderr: '', spawnError: false, timedOut: false };
    };
    const locator = new CtLocator({ env: {}, spawnFn: fn, candidates: () => [ctPath], usable: () => true });
    const a = new OpenClawWisdomAdapter({ spawnFn: fn, locator, env: () => ({}) });
    await a.ready(); // probe #1 on /fake/ct
    await a.wisdomMatch('q', 2, [], undefined, TARGET); // flag form fails: mark + settle (probe #2)
    await flush();
    ctPath = '/opt/ct2'; // the binary moves
    locator.invalidate(); // discovery notices the move (production: n3/PATH re-walk)
    const res = await a.wisdomMatch('q', 2, [], undefined, TARGET); // drop + re-probe (probe #3)
    await flush();
    expect(helpCalls).toBe(4); // probe #1 + settle #2 + re-probe #3 + the fresh flag-form failure's settle #4
    expect(res.sentFlagForm).toBe(true); // fresh probe answers flags: flag form retried on the new path
  });
});
