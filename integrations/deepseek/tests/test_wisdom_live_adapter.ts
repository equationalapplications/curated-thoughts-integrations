/**
 * test_wisdom_live_adapter.ts — unit suite for the DSH HostAdapter binding
 * (spec: 2026-10-09 cross-harness parity, DSH leg). All spawns are injected;
 * no real `ct` is executed here (real-executable fixtures live in
 * test_wisdom_fixtures.ts).
 */

import { mkdirSync, mkdtempSync, realpathSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { describe, it, expect, vi, afterEach } from 'vitest';

import {
  DshWisdomAdapter,
  userMessageText,
  isRecallToolName,
  type AdapterDeps,
} from '../src/wisdom-live/adapter.js';
import { DshActivity } from '../src/wisdom-live/activity.js';
import { Breaker } from '@equational-applications/ct-wisdom-core';
import type {
  Ledger,
  SpawnFn,
  SpawnOutcome,
} from '@equational-applications/ct-wisdom-core';

function spawnOutcome(o: Partial<SpawnOutcome>): SpawnOutcome {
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

function adapter(over: Partial<AdapterDeps> & { spawnFn?: SpawnFn } = {}) {
  const spawns: Array<{ command: string; args: string[]; timeoutMs: number }> = [];
  const defaultSpawn: SpawnFn = (spec) => {
    spawns.push(spec);
    // Default: a healthy ct — --help exits 0, wisdom match returns nothing.
    return Promise.resolve(
      spec.args[0] === '--help'
        ? spawnOutcome({})
        : spawnOutcome({ stdout: '{"entries": [], "corrections": []}' }),
    );
  };
  const a = new DshWisdomAdapter({
    env: {},
    discover: () => ({ path: '/bin/ct', failure: null }),
    ...over,
    spawnFn: over.spawnFn ?? defaultSpawn,
  });
  return { a, spawns };
}

const LEDGER_SHAPE = (ids: string[]): Ledger => {
  const set = new Set(ids);
  return { idsMostRecentFirst: ids, has: (id) => set.has(id), knownBootstrap: false };
};

describe('userMessageText', () => {
  it('joins text blocks; ignores non-text blocks and garbage', () => {
    expect(
      userMessageText({
        content: [
          { type: 'text', text: 'hello' },
          { type: 'image', url: 'x' },
          { type: 'text', text: 'world' },
        ],
      }),
    ).toBe('hello\nworld');
    expect(userMessageText(null)).toBe('');
    expect(userMessageText({ content: 'plain string is not blocks' })).toBe('');
    expect(userMessageText(42)).toBe('');
  });
});

describe('adapter abort plumbing', { timeout: 30_000 }, () => {
  const alive = (pid: number): boolean => {
    try {
      process.kill(pid, 0);
      return true;
    } catch {
      return false;
    }
  };
  const waitFor = async (cond: () => boolean, ms: number): Promise<boolean> => {
    const end = Date.now() + ms;
    while (Date.now() < end) {
      if (cond()) return true;
      await new Promise((r) => setTimeout(r, 25));
    }
    return cond();
  };

  /** A fake ct whose `--help` exits 0 and whose match forks a grandchild and hangs. */
  async function hangingCt() {
    const { mkdtempSync, writeFileSync, chmodSync, rmSync, readFileSync, existsSync } = await import('node:fs');
    const { tmpdir } = await import('node:os');
    const { join } = await import('node:path');
    const dir = mkdtempSync(join(tmpdir(), 'ct-spawn-abort-'));
    const pidFile = join(dir, 'grandchild.pid');
    const script = join(dir, 'ct');
    writeFileSync(
      script,
      '#!/bin/sh\n'
        + 'case "$*" in *--help*) exit 0;; esac\n'
        + `sleep 30 &\necho $! > '${pidFile}'\nwait\n`,
    );
    chmodSync(script, 0o755);
    const grandchild = async (): Promise<number> => {
      await waitFor(() => existsSync(pidFile) && readFileSync(pidFile, 'utf8').trim() !== '', 5000);
      return Number(readFileSync(pidFile, 'utf8').trim());
    };
    return { script, grandchild, cleanup: () => rmSync(dir, { recursive: true, force: true }) };
  }

  it('a plan cancel("abandoned") kills a real hanging ct child and its grandchild (activity level; no breaker failure)', async () => {
    if (process.platform === 'win32') return;
    const ct = await hangingCt();
    try {
      const a = new DshWisdomAdapter({ env: { ...process.env }, discover: () => ({ path: ct.script, failure: null }) });
      const breaker = new Breaker();
      let failures = 0;
      const recordFailure = breaker.recordFailure.bind(breaker);
      breaker.recordFailure = () => { failures++; recordFailure(); };
      const activity = new DshActivity({ adapter: a, breaker, env: { USER: 'alice', HOME: '/Users/alice' } });
      const mk = (n: number) => {
        const callId = `call-${n}`;
        const log = [
          { id: `u${n}`, role: 'user', source: { kind: 'user' }, content: [{ type: 'text', text: 'task' }] },
          {
            id: `a${n}`, role: 'assistant', source: { kind: 'model', provider: 'p', model: 'm' },
            content: [{ type: 'tool-call', id: callId, name: 'bash', arguments: JSON.stringify({ command: `pnpm test${n}` }) }],
          },
        ];
        return { callId, agent: { id: 'agent-1', session: { deriveMessages: () => [...log], header: { cwd: tmpdir() } } } };
      };
      const one = mk(1);
      activity.prefetch({ callId: one.callId, name: 'bash', arguments: { command: 'pnpm test1' }, agent: one.agent });
      const gpid = await ct.grandchild();
      expect(alive(gpid)).toBe(true);
      const firstPlan = (activity as unknown as { slots: Map<string, { plan: { promise: Promise<unknown> } | null }> }).slots.get('agent-1')!.plan!;
      // A newer step replaces the slot: the first plan is abandoned.
      const two = mk(2);
      activity.prefetch({ callId: two.callId, name: 'bash', arguments: { command: 'pnpm test2' }, agent: two.agent });
      expect(await waitFor(() => !alive(gpid), 3000)).toBe(true);
      await firstPlan.promise; // the abandoned match settles
      // Cancel the second plan too (its own real hanging child) and let it settle.
      const secondPlan = (activity as unknown as { slots: Map<string, { plan: { promise: Promise<unknown>; cancel: (r: 'abandoned') => void } | null }> }).slots.get('agent-1')!.plan!;
      secondPlan.cancel('abandoned');
      await secondPlan.promise;
      expect(failures).toBe(0); // abandoned is never a breaker failure
    } finally {
      ct.cleanup();
    }
  });

  it('DshWisdomAdapter.wisdomMatch passes the signal: abort → outcome aborted, capability not latched', async () => {
    if (process.platform === 'win32') return;
    const ct = await hangingCt();
    try {
      const a = new DshWisdomAdapter({ env: { ...process.env }, discover: () => ({ path: ct.script, failure: null }) });
      const abort = new AbortController();
      const pending = a.wisdomMatch('pnpm test', 1, [], abort.signal);
      const gpid = await ct.grandchild();
      abort.abort();
      expect((await pending).outcome).toBe('aborted');
      expect(a.wisdomMatchAbsent()).toBe(false);
      expect(await waitFor(() => !alive(gpid), 3000)).toBe(true);
    } finally {
      ct.cleanup();
    }
  });
});

describe('ledger rebuild (m5: session-log source of truth)', () => {
  it('scans user + tool roles from the derived log, newest first', () => {
    const { a } = adapter();
    a.sessionMessages.set('s1', [
      { role: 'user', content: [{ type: 'text', text: 'q1 <!-- ct-fact:aa -->' }] },
      { role: 'assistant', content: [{ type: 'text', text: 'ignored <!-- ct-fact:zz -->' }] },
      { role: 'tool', content: [{ type: 'text', text: 'trailer <!-- ct-fact:bb -->' }] },
      { role: 'user', content: [{ type: 'text', text: 'later <!-- ct-fact:aa --> <!-- ct-fact:cc -->' }] },
    ]);
    const ledger = a.rebuildLedger({ id: 's1' });
    expect(ledger.idsMostRecentFirst).toEqual(['aa', 'cc', 'bb']);
    expect(ledger.has('aa')).toBe(true);
    expect(ledger.has('zz')).toBe(false);
    // knownBootstrap: log markers alone prove a bootstrap existed
    expect(ledger.knownBootstrap).toBe(true);
  });

  it('unions the memo bootstrap ids after the session-log scan', () => {
    const { a } = adapter();
    a.bootstrapMemo['s2'] = { block: '**B** <!-- ct-fact:boot1 -->', ids: ['boot1'] };
    a.sessionMessages.set('s2', [
      { role: 'user', content: [{ type: 'text', text: '<!-- ct-fact:live1 --> <!-- ct-fact:live2 -->' }] },
      { role: 'tool', content: [{ type: 'text', text: '<!-- ct-fact:toolonly -->' }] },
    ]);
    const ledger = a.rebuildLedger({ id: 's2' });
    // newest MESSAGE first: the tool trailer is the newest message, then the
    // user message; memo bootstrap ids append after the log scan.
    expect(ledger.idsMostRecentFirst).toEqual(['toolonly', 'live1', 'live2', 'boot1']);
    expect(ledger.knownBootstrap).toBe(true);
  });

  it('scans each frozen message once; new or unfrozen messages are always scanned (review of PR #56)', () => {
    const { a } = adapter();
    let reads = 0;
    const frozen = (role: string, text: string) => {
      const msg = { role, get content() { reads++; return [{ type: 'text', text }]; } };
      return Object.freeze(msg);
    };
    const log: unknown[] = [frozen('user', '<!-- ct-fact:a1 -->'), frozen('tool', '<!-- ct-fact:t1 -->')];
    a.snapshotMessages('s3', [...log]);
    expect(a.rebuildLedger({ id: 's3' }).idsMostRecentFirst).toEqual(['t1', 'a1']);
    expect(reads).toBe(2);
    expect(a.rebuildLedger({ id: 's3' }).idsMostRecentFirst).toEqual(['t1', 'a1']);
    expect(reads).toBe(2); // memoized by frozen message identity
    log.push(frozen('tool', '<!-- ct-fact:t2 -->'));
    a.snapshotMessages('s3', [...log]); // a tool result arrived after the plan
    expect(a.rebuildLedger({ id: 's3' }).idsMostRecentFirst).toEqual(['t2', 't1', 'a1']);
    expect(reads).toBe(3); // only the new message was scanned
    log.splice(0, 1); // compaction drops the oldest message
    a.snapshotMessages('s3', [...log]);
    expect(a.rebuildLedger({ id: 's3' }).idsMostRecentFirst).toEqual(['t2', 't1']);
    // an unfrozen (mutable) message is never memoized
    const mutable = { role: 'user', content: [{ type: 'text', text: '<!-- ct-fact:m1 -->' }] };
    a.snapshotMessages('s4', [mutable]);
    expect(a.rebuildLedger({ id: 's4' }).idsMostRecentFirst).toEqual(['m1']);
    mutable.content = [{ type: 'text', text: '<!-- ct-fact:m2 -->' }];
    expect(a.rebuildLedger({ id: 's4' }).idsMostRecentFirst).toEqual(['m2']);
  });

  it('an unseen session yields the empty ledger (fail-closed)', () => {
    const { a } = adapter();
    const ledger = a.rebuildLedger({ id: 'never-seen' });
    expect(ledger.idsMostRecentFirst).toEqual([]);
    expect(ledger.knownBootstrap).toBe(false);
    expect(a.restored({ id: 'never-seen' })).toBe(false);
    expect(a.deliveryEnabled({ id: 'never-seen' })).toBe(true);
  });

  it('caches before early return (m1) and serves it back (m2)', () => {
    const { a } = adapter();
    a.cacheLedger({ id: 's3' }, LEDGER_SHAPE(['x']));
    expect(a.cachedLedger({ id: 's3'})?.idsMostRecentFirst).toEqual(['x']);
    expect(a.cachedLedger({ id: 'other' })).toBeNull();
  });
});

describe('capability probe + wisdomMatch', () => {
  it('probes capability, then runs the core match argv with --exclude bound', async () => {
    const seen: string[][] = [];
    const spawns: SpawnFn = (spec) => {
      seen.push(spec.args);
      if (spec.args[2] === '--help') {
        // capability gate: `ct wisdom match --help` exits 0
        return Promise.resolve(spawnOutcome({}));
      }
      // the core's matchArgs contract (CT 3.3.0): --json, --exclude= ids,
      // query last after --
      expect(spec.args.slice(0, 5)).toEqual(['wisdom', 'match', '--json', '--max', '2']);
      expect(spec.args.slice(5)).toEqual(['--exclude=ex1', '--', 'q']);
      expect(spec.timeoutMs).toBe(3000);
      return Promise.resolve(
        spawnOutcome({ stdout: '{"entries": [{"id": "e1", "title": "T", "text": "B"}], "corrections": []}' }),
      );
    };
    const { a } = adapter({ spawnFn: spawns });
    const res = await a.wisdomMatch('q', 2, ['ex1']);
    expect(res.outcome).toBe('ok');
    expect(res.result?.entries.map((e) => e.id)).toEqual(['e1']);
    expect(seen[0]).toEqual(['wisdom', 'match', '--help']);
  });

  it('a timeout_or_exit that surfaces after a cancel keeps the probe cache (no re-probe)', async () => {
    const seen: string[][] = [];
    const ctl = new AbortController();
    let matches = 0;
    const spawns: SpawnFn = (spec) => {
      seen.push(spec.args);
      if (spec.args[2] === '--help') return Promise.resolve(spawnOutcome({}));
      matches++;
      if (matches === 1) {
        ctl.abort(); // the core cancels; the child had already exited non-zero
        return Promise.resolve(spawnOutcome({ code: 2 }));
      }
      return Promise.resolve(spawnOutcome({ stdout: '{"entries": [], "corrections": []}' }));
    };
    const { a } = adapter({ spawnFn: spawns });
    expect((await a.wisdomMatch('q', 1, [], ctl.signal)).outcome).toBe('timeout_or_exit');
    expect((await a.wisdomMatch('q', 1, [])).outcome).toBe('ok');
    expect(seen.filter((x) => x[2] === '--help')).toHaveLength(1); // probed once, not again
  });

  it('absent subcommand (exit 1) latches OFF for the process (n3 probe semantics)', async () => {
    const spawns: SpawnFn = (spec) =>
      Promise.resolve(spec.args[2] === '--help' ? spawnOutcome({ code: 1 }) : spawnOutcome({}));
    const { a } = adapter({ spawnFn: spawns });
    expect((await a.wisdomMatch('q', 2, [])).outcome).toBe('timeout_or_exit');
    expect(a.wisdomMatchAbsent()).toBe(true);
    // Latched: no further spawns at all.
    expect((await a.wisdomMatch('q2', 2, [])).outcome).toBe('timeout_or_exit');
  });

  it('spawn failure returns spawn class (engine resets caches), not a latch', async () => {
    const spawns: SpawnFn = () => Promise.resolve(spawnOutcome({ spawnError: true }));
    const { a } = adapter({ spawnFn: spawns });
    expect((await a.wisdomMatch('q', 2, [])).outcome).toBe('spawn');
    expect(a.wisdomMatchAbsent()).toBe(false);
    a.resetDiscoveryAndProbeCaches();
    expect(a.wisdomMatchAbsent()).toBe(false);
  });

  it('discovery miss → spawn class (n3 retry next turn)', async () => {
    const { a } = adapter({ discover: () => ({ path: null, failure: null }) });
    expect((await a.wisdomMatch('q', 2, [])).outcome).toBe('spawn');
  });

  it('probes the capability once per resolved ct path, not on every call (PR #71 review)', async () => {
    const { a, spawns } = adapter();
    await a.wisdomMatch('q1', 1, []);
    await a.wisdomMatch('q2', 1, []);
    await a.wisdomMatch('q3', 1, []);
    expect(spawns.filter((s) => s.args[2] === '--help')).toHaveLength(1);
    expect(spawns.filter((s) => s.args[2] === '--json')).toHaveLength(3);
  });

  it('re-probes after a discovery reset and when the resolved path changes', async () => {
    let path = '/bin/ct';
    const { a, spawns } = adapter({ discover: () => ({ path, failure: null }) });
    const helps = () => spawns.filter((s) => s.args[2] === '--help').map((s) => s.command);
    await a.wisdomMatch('q', 1, []);
    a.resetDiscoveryAndProbeCaches();
    await a.wisdomMatch('q', 1, []);
    path = '/opt/ct';
    await a.wisdomMatch('q', 1, []);
    await a.wisdomMatch('q', 1, []);
    expect(helps()).toEqual(['/bin/ct', '/bin/ct', '/opt/ct']);
    a._resetForTests();
    await a.wisdomMatch('q', 1, []);
    expect(helps()).toHaveLength(4);
  });

  it('a spawn-class reset also invalidates discovery, so a moved ct is found again (PR #71 re-review)', async () => {
    let invalidations = 0;
    const { a, spawns } = adapter({ invalidateDiscovery: () => { invalidations++; } });
    await a.wisdomMatch('q', 1, []);
    a.resetDiscoveryAndProbeCaches();
    expect(invalidations).toBe(1);
    await a.wisdomMatch('q', 1, []);
    expect(spawns.filter((x) => x.args[2] === '--help')).toHaveLength(2);
  });

  it('a flag-form match that exits non-zero settles the probe: an in-place downgrade latches via the settle answer (#117 gate)', async () => {
    let downgraded = false;
    const seen: string[][] = [];
    const spawnFn: SpawnFn = (spec) => {
      seen.push(spec.args);
      if (spec.args[2] === '--help') return Promise.resolve(spawnOutcome({ code: downgraded ? 2 : 0, stdout: HELP_WITH_FLAGS }));
      if (downgraded) return Promise.resolve(spawnOutcome({ code: 2, stderr: "invalid choice: 'match'" }));
      return Promise.resolve(spawnOutcome({ stdout: '{"entries": [], "corrections": []}' }));
    };
    const { a } = adapter({ spawnFn });
    expect((await a.wisdomMatch('q', 1, [], undefined, mkTarget())).outcome).toBe('ok');
    downgraded = true;
    expect((await a.wisdomMatch('q', 1, [], undefined, mkTarget())).outcome).toBe('timeout_or_exit'); // one failed flag call
    await new Promise((r) => setTimeout(r, 0)); // the settle probe lands: help exits 2 → absent latch
    expect(a.wisdomMatchAbsent()).toBe(true);
    const n = seen.length;
    expect((await a.wisdomMatch('q', 1, [], undefined, mkTarget())).outcome).toBe('timeout_or_exit'); // latched
    expect(seen.length).toBe(n); // latched: no spawn at all
  });

  it('slow probes are charged to the breaker and never re-walk discovery (PR #71 third review)', async () => {
    const { Breaker, BREAKER_FAILS, buildActivity, runActivityMatch } = await import('@equational-applications/ct-wisdom-core');
    let invalidations = 0;
    let probes = 0;
    const spawnFn: SpawnFn = (spec) => {
      if (spec.args[2] === '--help') probes++;
      return Promise.resolve(spawnOutcome({ code: null, timedOut: true }));
    };
    // Discovery's accepted path stays cached unless it is invalidated; an
    // invalidation makes the next call re-run the blocking spawnSync walk.
    const { a } = adapter({ spawnFn, invalidateDiscovery: () => { invalidations++; } });
    const breaker = new Breaker();
    const activity = buildActivity({ verb: 'run', command: 'pnpm test' }, null, {})!;
    for (let i = 0; i < 20; i++) {
      if (breaker.isOpen()) continue;
      await runActivityMatch(a, activity, [], breaker);
    }
    expect(probes).toBe(BREAKER_FAILS); // then the breaker pauses everything
    expect(invalidations).toBe(0); // no blocking discovery re-walk
    expect(breaker.isOpen()).toBe(true);
  });

  it('a probe that passed is cached even when the abort lands right after it (PR #71 third review)', async () => {
    const abort = new AbortController();
    let helps = 0;
    const spawnFn: SpawnFn = (spec) => {
      if (spec.args[2] === '--help') {
        helps++;
        abort.abort(); // lands after the probe answered
        return Promise.resolve(spawnOutcome({}));
      }
      return Promise.resolve(spawnOutcome({ stdout: '{"entries": [], "corrections": []}' }));
    };
    const { a } = adapter({ spawnFn });
    expect((await a.wisdomMatch('q', 1, [], abort.signal)).outcome).toBe('aborted');
    await a.wisdomMatch('q', 1, []);
    expect(helps).toBe(1);
  });

  it('a probe spawn error with an aborted signal is class spawn, not aborted', async () => {
    const spawnFn: SpawnFn = () => Promise.resolve({ ...spawnOutcome({ code: null, spawnError: true }), aborted: true });
    const { a } = adapter({ spawnFn });
    const abort = new AbortController();
    abort.abort();
    expect((await a.wisdomMatch('q', 1, [], abort.signal)).outcome).toBe('spawn');
  });
});

describe('recall envelope (N3, m4)', () => {
  const ENVELOPE = {
    result: JSON.stringify({
      wiki_entries: [
        { id: 'f1', title: 'A', text: 'long text' },
        { id: 'f2', title: 'B', text: 'other' },
      ],
    }),
    structuredContent: { passthrough: true },
  };

  it('fires only on the curated_recall_context surface, never get_wiki_entry', () => {
    expect(isRecallToolName('mcp__ct__curated_recall_context')).toBe(true);
    expect(isRecallToolName('ct__curated_recall_context')).toBe(true);
    expect(isRecallToolName('mcp__ct__curated_get_wiki_entry')).toBe(false);
    expect(isRecallToolName(undefined)).toBe(false);
  });

  it('parses ids from the wiki_entries envelope; malformed → empty', () => {
    const { a } = adapter();
    expect(a.isCtRecallResult(ENVELOPE)).toBe(true);
    expect(a.envelopeFactIds(ENVELOPE)).toEqual(['f1', 'f2']);
    expect(a.isCtRecallResult({ nope: 1 })).toBe(false);
    expect(a.isCtRecallResult(null)).toBe(false);
    expect(a.isCtRecallResult({ result: 'not json' })).toBe(false);
    expect(a.isCtRecallResult({ result: '{"no_entries": []}' })).toBe(false);
    expect(a.envelopeFactIds({ result: 'not json' })).toEqual([]);
  });

  it('stubs repeats in place, preserves other outer keys, and leaves new ids alone', () => {
    const { a } = adapter();
    const rewritten = a.rewriteEnvelopeStub(ENVELOPE, ['f1'], []) as typeof ENVELOPE;
    expect(rewritten.structuredContent).toEqual({ passthrough: true });
    // No new ids → NO trailer: result stays pure JSON.
    const inner = JSON.parse(rewritten.result) as {
      wiki_entries: Array<Record<string, unknown>>;
    };
    expect(inner.wiki_entries[0]).toEqual({
      id: 'f1',
      in_context: true,
      note: 'already in context: ct-fact:f1',
    });
    expect(inner.wiki_entries[1]).toEqual({ id: 'f2', title: 'B', text: 'other' });
  });

  it('appends one ct-fact trailer line per NEW id, envelope JSON first', async () => {
    const { a } = adapter();
    const rewritten = a.rewriteEnvelopeStub(ENVELOPE, ['f1'], ['f2']) as typeof ENVELOPE;
    expect(rewritten.structuredContent).toEqual({ passthrough: true });
    // Mirror of ct_tool_dedup: result = json.dumps(inner) + trailer.
    expect(rewritten.result).toBe(
      JSON.stringify({
        wiki_entries: [
          {
            id: 'f1',
            in_context: true,
            note: 'already in context: ct-fact:f1',
          },
          { id: 'f2', title: 'B', text: 'other' },
        ],
      }) + '\n<!-- ct-fact:f2 -->',
    );
    // The trailer must be scannable by the ledger (next rebuild picks it up).
    // scanIds also picks the ct-fact token out of the stub NOTE — harmless,
    // f1 is a repeat — so expect both, in text order.
    const { scanIds } = await import('@equational-applications/ct-wisdom-core');
    expect(scanIds(rewritten.result)).toEqual(['f1', 'f2']);
  });

  it('trailers every new id in order when there are no repeats', () => {
    const { a } = adapter();
    const rewritten = a.rewriteEnvelopeStub(ENVELOPE, [], ['f1', 'f2']) as typeof ENVELOPE;
    expect(rewritten.result.endsWith('\n<!-- ct-fact:f1 -->\n<!-- ct-fact:f2 -->')).toBe(true);
  });

  it('keeps every other inner-envelope key, in order, byte-faithfully', () => {
    // CT's recall envelope carries more than wiki_entries (chunks, query
    // metadata, …). A stub/trailer rewrite must change ONLY the stubbed
    // entries and append the trailer — never drop or reorder sibling keys
    // (OpenCode leg parity: its envelope parse keeps the full object).
    const { a } = adapter();
    const innerIn = {
      schema: 2,
      query: 'tire pressure',
      chunks: [{ doc: 'n1', text: 'chunk text', score: 0.5 }],
      wiki_entries: [
        { id: 'f1', title: 'A', text: 'long text' },
        { id: 'f2', title: 'B', text: 'other' },
      ],
      provenance: { source: 'ct', tier: 'v2.5-full' },
      unknown_future_key: null,
    };
    const env = { result: JSON.stringify(innerIn) };
    const expectedInner = {
      ...innerIn,
      wiki_entries: [
        { id: 'f1', in_context: true, note: 'already in context: ct-fact:f1' },
        { id: 'f2', title: 'B', text: 'other' },
      ],
    };
    // Repeat-only rewrite: pure JSON, siblings intact, key order intact.
    const stubbed = a.rewriteEnvelopeStub(env, ['f1'], []) as { result: string };
    expect(stubbed.result).toBe(JSON.stringify(expectedInner));
    // Trailer rewrite: the same JSON line, then the marker lines.
    const trailed = a.rewriteEnvelopeStub(env, ['f1'], ['f2']) as { result: string };
    expect(trailed.result).toBe(JSON.stringify(expectedInner) + '\n<!-- ct-fact:f2 -->');
    // The input is never mutated.
    expect(JSON.parse(env.result)).toEqual(innerIn);
  });

  it('malformed envelope passes through untouched', () => {
    const { a } = adapter();
    expect(a.rewriteEnvelopeStub({ result: 'not json' }, ['f1'], [])).toEqual({ result: 'not json' });
    expect(a.rewriteEnvelopeStub(null, ['f1'], [])).toBeNull();
  });
});

describe('noteDelivered (N5 bookkeeping)', () => {
  it('extends the memo record ids; no record → no-op', () => {
    const { a } = adapter();
    a.bootstrapMemo['s5'] = { block: 'B', ids: ['old'] };
    a.noteDelivered({ id: 's5' }, ['new']);
    expect(a.bootstrapMemo['s5'].ids).toEqual(['old', 'new']);
    a.noteDelivered({ id: 'ghost' }, ['x']);
    expect(a.bootstrapMemo['ghost']).toBeUndefined();
  });
});

describe('core engine integration (injected spawn, no real ct)', () => {
  it('delivers a rendered block through the full onUserTurn path', async () => {
    const spawns: SpawnFn = (spec) =>
      spec.args[0] === '--help'
        ? Promise.resolve(spawnOutcome({}))
        : Promise.resolve(
            spawnOutcome({
              stdout: JSON.stringify({
                entries: [{ id: 'live1', title: 'Fresh fact', text: 'body <!-- ct-fact: forged? no -->' }],
                corrections: [],
              }),
            }),
          );
    const { a } = adapter({ spawnFn: spawns });
    a.sessionMessages.set('s6', []);
    const { onUserTurn } = await import('@equational-applications/ct-wisdom-core');
    const { Breaker } = await import('@equational-applications/ct-wisdom-core');
    const block = await onUserTurn(a, { id: 's6' }, 'what about fresh facts?', new Breaker());
    expect(block).toContain('**Fresh fact**');
    expect(block).toContain('<!-- ct-fact:live1 -->');
    // Forged token stripped from the body
    expect(block).not.toContain('ct-fact: forged');
    // Same-turn cache sees the delivered id (m1)
    expect(a.cachedLedger({ id: 's6' })?.has('live1')).toBe(true);
  });

  it('exactly-once: a recall envelope repeating a delivered id is stubbed', async () => {
    const spawns: SpawnFn = (spec) =>
      spec.args[0] === '--help'
        ? Promise.resolve(spawnOutcome({}))
        : Promise.resolve(
            spawnOutcome({
              stdout: JSON.stringify({
                entries: [{ id: 'dup1', title: 'D', text: 'x' }],
                corrections: [],
              }),
            }),
          );
    const { a } = adapter({ spawnFn: spawns });
    a.sessionMessages.set('s7', []);
    const { onUserTurn, onToolResult } = await import('@equational-applications/ct-wisdom-core');
    const { Breaker } = await import('@equational-applications/ct-wisdom-core');
    const block = await onUserTurn(a, { id: 's7' }, 'find dup1', new Breaker());
    expect(block).not.toBeNull();

    const envelope = {
      result: JSON.stringify({ wiki_entries: [{ id: 'dup1', title: 'D', text: 'full text again' }] }),
    };
    const rewritten = onToolResult(a, { id: 's7' }, envelope) as typeof envelope;
    const inner = JSON.parse(rewritten.result) as { wiki_entries: Array<Record<string, unknown>> };
    expect(inner.wiki_entries[0]).toEqual({
      id: 'dup1',
      in_context: true,
      note: 'already in context: ct-fact:dup1',
    });
  });

  it('exactly-once: a recall envelope with a NEW id gets the ct-fact trailer through onToolResult', async () => {
    // Recall of an id the ledger has never seen: the persisted tool result
    // must carry its marker (the next ledger rebuild picks it up) — the
    // production rewrite appends it, not the host.
    const { a } = adapter();
    a.sessionMessages.set('s8', []);
    const { onToolResult, scanIds } = await import('@equational-applications/ct-wisdom-core');
    const envelope = {
      result: JSON.stringify({
        wiki_entries: [{ id: 'brand_new', title: 'N', text: 'first appearance' }],
      }),
    };
    const rewritten = onToolResult(a, { id: 's8' }, envelope) as typeof envelope;
    // Envelope JSON first, one trailer line per new id after it.
    expect(rewritten.result).toBe(
      JSON.stringify({
        wiki_entries: [{ id: 'brand_new', title: 'N', text: 'first appearance' }],
      }) + '\n<!-- ct-fact:brand_new -->',
    );
    // And the next ledger scan sees it — the reason the trailer exists.
    expect(scanIds(rewritten.result)).toEqual(['brand_new']);
  });

  it('empty session id → silent no-op (invariant 3)', async () => {
    const { onUserTurn } = await import('@equational-applications/ct-wisdom-core');
    const { Breaker } = await import('@equational-applications/ct-wisdom-core');
    const { a } = adapter();
    expect(await onUserTurn(a, { id: '' }, 'hello', new Breaker())).toBeNull();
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
        return Promise.resolve(spawnOutcome({ stdout: state.help }));
      }
      const flagForm = /^--(path|command|pattern)=/.test(spec.args[spec.args.length - 1] ?? '');
      if (flagForm) {
        // One-shot: after the FIRST flag call the (downgraded) help takes
        // over, whatever that call's outcome was.
        if (state.helpAfterFirstMatch !== null) state.help = state.helpAfterFirstMatch;
        if (state.flagCallsAborted) {
          // One-shot abort (the caller's budget ran out mid-child once).
          state.flagCallsAborted = false;
          return Promise.resolve(spawnOutcome({ code: 1, aborted: true }));
        }
        if (state.flagCallsLaunchError) {
          return Promise.resolve(spawnOutcome({ code: 1, spawnError: true, launchError: true }));
        }
        if (state.flagCallsFail) {
          return Promise.resolve(spawnOutcome({ code: 1 }));
        }
      }
      return Promise.resolve(spawnOutcome({ stdout: '{"entries": [], "corrections": []}' }));
    };
  }

  const isHelp = (r: SpawnRecord) => r.args[2] === '--help';
  const isFlagForm = (r: SpawnRecord) => /^--(path|command|pattern)=/.test(r.args[r.args.length - 1] ?? '');

  function realRoot(): string {
    return realpathSync.native(mkdtempSync(join(tmpdir(), 'ct-dsh-flags-root-')));
  }

  it('flags in help: --path runs in the root, --command/--pattern in home, user turns stay positional', async () => {
    const root = realRoot();
    try {
      const state: FakeState = { help: HELP_WITH_FLAGS, flagCallsFail: false, flagCallsLaunchError: false, flagCallsAborted: false, helpAfterFirstMatch: null };
      const log: SpawnRecord[] = [];
      const { a } = adapter({ spawnFn: fakeCt(state, log) });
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
      const { a } = adapter({ spawnFn: fakeCt(state, log) });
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
        const { a } = adapter({ spawnFn: fakeCt(state, log) });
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
        const { a } = adapter({ spawnFn: fakeCt(state, log) });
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
      const { a } = adapter({ spawnFn: fakeCt(state, log) });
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
      const { a } = adapter({ spawnFn: fakeCt(state, log) });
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
        if (spec.args[2] === '--help') return Promise.resolve(spawnOutcome({ stdout: state.help }));
        if (launched++ === 0) {
          rmSync(root, { recursive: true, force: true });
          return Promise.resolve(spawnOutcome({ code: 1, spawnError: true, launchError: true }));
        }
        return Promise.resolve(spawnOutcome({ stdout: '{"entries": [], "corrections": []}' }));
      };
      // The ct path must be a real file for the core's cwd_gone
      // classification (isFile(ct) with the root vanished).
      const { a } = adapter({ spawnFn: spawn as SpawnFn, discover: () => ({ path: process.execPath, failure: null }) });
      expect((await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root })).outcome).toBe('cwd_gone');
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

  it('only a flag-form timeout_or_exit resets: positional failures keep the probe state (#117 gate)', async () => {
    const root = realRoot();
    try {
      const log: SpawnRecord[] = [];
      const spawn: SpawnFn = (spec) => {
        log.push({ args: [...spec.args], ...(spec.cwd !== undefined ? { cwd: spec.cwd } : {}) });
        if (spec.args[2] === '--help') return Promise.resolve(spawnOutcome({ stdout: HELP_WITH_FLAGS }));
        return Promise.resolve(spawnOutcome({ code: 1 })); // every match call fails
      };
      const { a } = adapter({ spawnFn: spawn, discover: () => ({ path: process.execPath, failure: null }) });
      // Flag form actually sent: mark + settle probe (and reports true).
      const flagRes = await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root });
      expect(flagRes.outcome).toBe('timeout_or_exit');
      expect(flagRes.sentFlagForm).toBe(true);
      await new Promise((r) => setTimeout(r, 0)); // the settle probe lands and confirms the mark
      expect(log.filter(isHelp)).toHaveLength(2); // initial probe + settle probe: no reset re-probe
      // Positional fallback (an unsafe root: no cwd was ever set): touches
      // nothing — a positional failure never resets probe state (spec D7).
      const posRes = await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root: join(tmpdir(), 'ct-dsh-unsafe-root-nonexistent') });
      expect(posRes.outcome).toBe('timeout_or_exit');
      expect(posRes.sentFlagForm).toBe(false);
      // The unsafe root keeps this call positional + timing out inside the
      // fake spawn; the assertion target is the probe count, not the timeout
      // mechanics — if root-safety handling changes, revisit this fixture.
      expect(log.filter(isHelp)).toHaveLength(2); // no re-probe: the sentFlagForm gate is ported from opencode/openclaw
      const thirdRes = await a.wisdomMatch('q', 1, [], undefined, { kind: 'path', root: join(tmpdir(), 'ct-dsh-unsafe-root-nonexistent') });
      expect(thirdRes.outcome).toBe('timeout_or_exit');
      expect(thirdRes.sentFlagForm).toBe(false);
      expect(log.filter(isHelp)).toHaveLength(2); // the mark still holds: positional until the TTL
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("two concurrent first calls: the probe count is today's (no cross-call dedup)", async () => {
    const state: FakeState = { help: HELP_WITH_FLAGS, flagCallsFail: false, flagCallsLaunchError: false, flagCallsAborted: false, helpAfterFirstMatch: null };
    const log: SpawnRecord[] = [];
    const { a } = adapter({ spawnFn: fakeCt(state, log) });
    // Neither call sets probedPath before the other starts (the probe is
    // awaited inside each call): today the adapter spawns one `--help` per
    // concurrent call — this test pins that count so a later dedup changes
    // it deliberately.
    await Promise.all([
      a.wisdomMatch('q1', 1, []),
      a.wisdomMatch('q2', 1, []),
    ]);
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
          return gate.then(() => spawnOutcome({ stdout: HELP_WITH_FLAGS }));
        }
        if (/^--(path|command|pattern)=/.test(spec.args[spec.args.length - 1] ?? '')) {
          return Promise.resolve(spawnOutcome({ code: 1 })); // the flag form fails → mark
        }
        return Promise.resolve(spawnOutcome({ stdout: '{"entries": [], "corrections": []}' }));
      };
      const { a } = adapter({ spawnFn: spawn, discover: () => ({ path: process.execPath, failure: null }) });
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

  // Task 8 (#107 item 3): SpawnLike carries no env field — core consumes env
  // for rootCwdOk only. cwd + the `--path=` argv tail together prove env
  // reached the core safety check: rootCwdOk fails closed without it
  // (root_cwd.ts:45) and a failed check downgrades the argv to the positional
  // tail. DSH stores env as a PLAIN VALUE (`this.env = deps.env`), so the
  // negative case injects `env: undefined` — a function would be truthy and
  // defined and the negative would fail against correct code.
  it('passes cwd to the spawn for a safe root (positive)', async () => {
    const root = realRoot();
    try {
      const log: SpawnRecord[] = [];
      const { a } = adapter({ spawnFn: fakeCt({ help: HELP_WITH_FLAGS, flagCallsFail: false, flagCallsLaunchError: false, flagCallsAborted: false, helpAfterFirstMatch: null }, log) });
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
      const { a } = adapter({
        spawnFn: fakeCt({ help: HELP_WITH_FLAGS, flagCallsFail: false, flagCallsLaunchError: false, flagCallsAborted: false, helpAfterFirstMatch: null }, log),
        env: undefined, // plain-value env: `this.env` is undefined at check time
      } as Partial<AdapterDeps>);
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

const HELP_WITH_FLAGS = [
  'Usage: ct wisdom match [options]',
  '  --path <path>        match facts near a path',
  '  --command <command>  match facts for a command',
  '  --pattern <pattern>  match facts by pattern',
].join('\n');
const HELP_WITHOUT_FLAGS = 'Usage: ct wisdom match [options]\n  -q, --query <query>';
// The flag form only goes out when the root passes the cwd safety check, so
// the target root must be a real directory (same convention as realRoot above).
let sharedTargetRoot: string | null = null;
function mkTarget(): { kind: 'path'; root: string } {
  sharedTargetRoot ??= realpathSync.native(mkdtempSync(join(tmpdir(), 'ct-dsh-flags-root-')));
  return { kind: 'path' as const, root: sharedTargetRoot };
}

/** A spawn stub: --help answers `help`, match calls exit `matchCode`. */
function helpScenario(help: string, helpCalls?: Array<Promise<SpawnOutcome> | SpawnOutcome>): {
  spawns: string[][];
  spawnFn: SpawnFn;
} {
  const spawns: string[][] = [];
  let n = 0;
  const spawnFn: SpawnFn = async (spec) => {
    spawns.push([...spec.args]);
    if (spec.args[2] === '--help') {
      const canned = helpCalls?.[n];
      n += 1;
      if (canned instanceof Promise) return canned;
      if (canned) return canned;
      return spawnOutcome({ stdout: help });
    }
    // The flag form fails (that is the failure under test); positional succeeds.
    const flagForm = spec.args.some((a) => a.startsWith('--path=') || a.startsWith('--command=') || a.startsWith('--pattern='));
    return flagForm ? spawnOutcome({ code: 1, stdout: '' }) : spawnOutcome({ stdout: '{"entries": [], "corrections": []}' });
  };
  return { spawns, spawnFn };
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
    const { spawns, spawnFn } = helpScenario(HELP_WITH_FLAGS);
    const { a } = adapter({ spawnFn });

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
    const { spawns, spawnFn } = helpScenario(HELP_WITH_FLAGS);
    const { a } = adapter({ spawnFn });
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
    const { spawns, spawnFn } = helpScenario(HELP_WITH_FLAGS, [
      spawnOutcome({ stdout: HELP_WITH_FLAGS }), // initial probe: flags
      spawnOutcome({ stdout: HELP_WITHOUT_FLAGS }), // settle: no flags
    ]);
    const { a } = adapter({ spawnFn });
    expect((await a.wisdomMatch('q', 2, [], undefined, mkTarget())).sentFlagForm).toBe(true);
    await flush();

    const res = await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    expect(res.sentFlagForm).toBe(false); // downgrade stored
    expect(spawns.filter((s) => s[2] === '--help').length).toBe(2); // no re-probe
  });

  it('a settle exit 1 latches the absence and drops the mark', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const { spawnFn } = helpScenario(HELP_WITH_FLAGS, [
      spawnOutcome({ stdout: HELP_WITH_FLAGS }),
      spawnOutcome({ code: 1, stdout: '' }),
    ]);
    const { a } = adapter({ spawnFn });
    expect((await a.wisdomMatch('q', 2, [], undefined, mkTarget())).sentFlagForm).toBe(true);
    await flush();
    expect(a.wisdomMatchAbsent()).toBe(true);
    expect((await a.wisdomMatch('q', 2, [], undefined, mkTarget())).sentFlagForm).toBe(false);
  });

  it('a settle that cannot answer forgets the probe state: the next call re-probes', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const { spawns, spawnFn } = helpScenario(HELP_WITH_FLAGS, [
      spawnOutcome({ stdout: HELP_WITH_FLAGS }),
      spawnOutcome({ spawnError: true, stdout: '' }),
    ]);
    const { a } = adapter({ spawnFn });
    await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    await flush();
    await a.wisdomMatch('q', 2, [], undefined, mkTarget()); // re-probes, flags again, fails again
    await flush();
    expect(spawns.filter((s) => s[2] === '--help').length).toBe(4); // re-probe + its own settle happened
  });

  it('a positional-form failure does not reset the probe state (regression: adapter.ts:381-384)', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    // Every match call fails — flag form AND positional — so the loop really
    // exercises positional failures (T4 m3 fold: the flag-form-only stub made
    // the old body vacuous; the flag-form-only case is covered by the
    // 'only a flag-form timeout_or_exit resets' test).
    const spawns: string[][] = [];
    const spawnFn: SpawnFn = async (spec) => {
      spawns.push([...spec.args]);
      if (spec.args[2] === '--help') return spawnOutcome({ stdout: HELP_WITH_FLAGS });
      return spawnOutcome({ code: 1, stdout: '' });
    };
    const { a } = adapter({ spawnFn });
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
    const { spawnFn } = helpScenario(HELP_WITH_FLAGS, [
      spawnOutcome({ stdout: HELP_WITH_FLAGS }), // initial probe
      gate, // the settle probe: held in flight
      spawnOutcome({ stdout: HELP_WITHOUT_FLAGS }), // the expiry re-probe: no flags
    ]);
    const { a } = adapter({ spawnFn });
    await a.wisdomMatch('q', 2, [], undefined, mkTarget()); // flag form fails; settle in flight
    await vi.advanceTimersByTimeAsync(3_600_000); // TTL passes
    const res2 = await a.wisdomMatch('q', 2, [], undefined, mkTarget()); // re-probe: no flags
    expect(res2.sentFlagForm).toBe(false);
    release(spawnOutcome({ stdout: HELP_WITH_FLAGS })); // the stale settle lands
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
    const { spawns, spawnFn } = helpScenario(HELP_WITH_FLAGS, [
      spawnOutcome({ stdout: HELP_WITH_FLAGS }), // call-1 probe: flags
      spawnOutcome({ stdout: HELP_WITH_FLAGS }), // call-1's settle: confirms the mark
      gate, // the re-probe: held across the mid-flight reset
      // (the next call's fresh probe uses the default flags answer)
    ]);
    const { a } = adapter({ spawnFn });
    await a.wisdomMatch('q', 2, [], undefined, mkTarget()); // probedPath=path, flags cached
    await flush(); // the settle lands and confirms the mark
    a.resetDiscoveryAndProbeCaches(); // probedPath=null: the next call re-probes
    const p = a.wisdomMatch('q', 2, [], undefined, mkTarget()); // parks on the gated probe
    await flush(); // the probe spawn is initiated
    a.resetDiscoveryAndProbeCaches(); // the reset lands MID-PROBE
    release(spawnOutcome({ stdout: HELP_WITH_FLAGS })); // the stale probe lands with flags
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
    const { spawns, spawnFn } = helpScenario(HELP_WITH_FLAGS, [
      spawnOutcome({ stdout: HELP_WITH_FLAGS }), // call-1 probe
      spawnOutcome({ stdout: HELP_WITH_FLAGS }), // call-1's settle: confirms the mark
      gate, // the re-probe: held across the reset, lands code 1
      // (the next call's fresh probe uses the default flags answer)
    ]);
    const { a } = adapter({ spawnFn });
    await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    await flush(); // the settle lands and confirms the mark
    a.resetDiscoveryAndProbeCaches();
    const p = a.wisdomMatch('q', 2, [], undefined, mkTarget());
    await flush();
    a.resetDiscoveryAndProbeCaches(); // the reset lands MID-PROBE
    release(spawnOutcome({ code: 1, stdout: '' })); // an absence answer lands after the reset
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
      if (spec.args[2] === '--help') return spawnOutcome({ stdout: HELP_WITH_FLAGS });
      if (spec.args.some((a) => /^--(path|command|pattern)=/.test(a))) {
        flagCalls += 1;
        if (flagCalls === 1) return flagGate; // the first flag form: held across the reset
        return spawnOutcome({ code: 1, stdout: '' });
      }
      return spawnOutcome({ stdout: '{"entries": [], "corrections": []}' });
    };
    const { a } = adapter({ spawnFn });
    const p = a.wisdomMatch('q', 2, [], undefined, mkTarget()); // probe → flags → parks on the gated flag form
    await flush(); // the flag form spawn is initiated
    a.resetDiscoveryAndProbeCaches(); // the reset lands MID-FLAG-CALL: probedPath=null
    releaseFlag(spawnOutcome({ code: 1, stdout: '' })); // the flag form fails under the reset
    const res = await p; // the handler sets the mark
    expect(res.sentFlagForm).toBe(true);
    await flush(); // the settle lands (post-fold it confirms; pre-fold it no-ops)
    const res2 = await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    // Post-fold the answer is held beside the mark: positional, no re-probe.
    expect(res2.sentFlagForm).toBe(false);
    expect(spawns.filter((s) => s[2] === '--help').length).toBe(2); // probe + settle only
  });

  it('a failure on a superseded binary touches nothing: the newer answer stands (T4-CR Major fold)', async () => {
    // A's flag match is held in flight while discovery switches to B. B is
    // probed and its flag form fails (fresh mark, probedPath=B). A then
    // fails: pre-fold the handler installed A's path over B and ran A's
    // settle, so the next call re-probed and re-failed on B; post-fold the
    // superseded failure is ignored outright and B's state stands.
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
      if (spec.args[2] === '--help') return spawnOutcome({ stdout: HELP_WITH_FLAGS });
      if (spec.args.some((a) => /^--(path|command|pattern)=/.test(a))) {
        flagCalls += 1;
        if (flagCalls === 1) return flagGate; // A's flag form: held across the switch
        return spawnOutcome({ code: 1, stdout: '' }); // B's flag form fails → B's mark
      }
      return spawnOutcome({ stdout: '{"entries": [], "corrections": []}' });
    };
    const { a } = adapter({ spawnFn, discover: () => ({ path, failure: null }) });
    const pA = a.wisdomMatch('q', 2, [], undefined, mkTarget()); // A: probe → flags → parks on the flag gate
    await flush(); // A's flag form spawn is initiated
    path = '/bin/ct-b'; // discovery switches to B
    const pB = a.wisdomMatch('q', 2, [], undefined, mkTarget()); // re-probes B → flags → B's flag form fails → B's mark
    await pB;
    await flush(); // B's settle lands and confirms B's mark
    releaseFlag(spawnOutcome({ code: 1, stdout: '' })); // A's flag form fails — A is superseded
    await pA;
    await flush(); // (pre-fold: A's settle would land here)
    const helps = spawns.filter((s) => s[2] === '--help').length;
    const res = await a.wisdomMatch('q', 2, [], undefined, mkTarget()); // B's mark bounds this call
    expect(res.sentFlagForm).toBe(false);
    expect(spawns.filter((s) => s[2] === '--help').length).toBe(helps); // no re-probe: B's answer stands
    expect(helps).toBe(3); // A probe + B probe + B settle — A's settle never ran
  });

  it('at TTL − 1 the mark still bounds the flag form (spec testing list, T4 m5 fold)', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const { spawnFn } = helpScenario(HELP_WITH_FLAGS);
    const { a } = adapter({ spawnFn });
    await a.wisdomMatch('q', 2, [], undefined, mkTarget()); // flag form fails → mark at T0
    await flush(); // +1ms; the settle confirms without re-stamping
    await vi.advanceTimersByTimeAsync(3_599_998); // now = T0 + TTL − 1: the mark is still fresh
    expect((await a.wisdomMatch('q', 2, [], undefined, mkTarget())).sentFlagForm).toBe(false);
  });

  it('a throwing settle probe stays silent (fold 2: no unhandled rejection)', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const { spawns, spawnFn } = helpScenario(HELP_WITH_FLAGS, [
      spawnOutcome({ stdout: HELP_WITH_FLAGS }),
      Promise.reject(new Error('spawn exploded')),
    ]);
    const { a } = adapter({ spawnFn });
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
      if (spec.args[2] === '--help') return spawnOutcome({ stdout: HELP_WITH_FLAGS });
      return spawnOutcome({ code: 1, stdout: '' });
    };
    const { a } = adapter({ spawnFn, discover: () => ({ path, failure: null }) });
    await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    await flush();
    const helpsBefore = spawns.filter((s) => s[2] === '--help').length;
    path = '/opt/ct'; // the binary moves
    await flush();
    const res = await a.wisdomMatch('q', 2, [], undefined, mkTarget());
    expect(spawns.filter((s) => s[2] === '--help').length).toBeGreaterThan(helpsBefore); // re-probed the new path
    expect(res.sentFlagForm).toBe(true); // the new path's capability is decided, not bounded by the old mark
  });
});
