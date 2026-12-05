/**
 * wisdom/adapter.ts — the OpenClaw HostAdapter binding for the shared
 * `ct-wisdom-core` algorithm (spec 2026-10-16 OpenClaw leg; parent spec
 * 2026-10-09 annex A, OpenClaw row).
 *
 * Mapping:
 *   N1 trigger   — `before_prompt_build` (wired in ../index.ts, gated there).
 *   N2 delivery  — the returned `prependContext`; the embedded runner folds it
 *                  into the current user message's model-prompt projection,
 *                  which the transcript recorder freezes once per admission
 *                  (spec F8). `deliver()` is therefore a no-op here.
 *   N3 transform — runtime-neutral tool-result middleware, rewriting the CT
 *                  recall envelope inside the AgentToolResult text blocks.
 *   Ledger       — rebuilt from the prompt hook's `messages` snapshot (what the
 *                  next trigger reads: user content + persisted projection +
 *                  tool results, spec F9), ∪ ids drained into THIS turn from
 *                  our own next-turn injections, ∪ the settled bootstrap ids.
 *                  Never from the adapter's own decision (m5).
 *                  Within a run there is no prompt hook between tool calls,
 *                  so the adapter also keeps a RUN LEDGER: every id that
 *                  entered context during the current run (the live block,
 *                  every tool result's markers, recall envelopes, activity
 *                  deliveries). It is reset by the next run's snapshot, which
 *                  then carries those tool results itself (spec 2026-10-17
 *                  OpenClaw autonomous work, A3).
 *   Session id   — OpenClaw `sessionKey` (stable across compaction).
 */

import {
  EXCLUDE_MAX,
  hasTargetFlags,
  markExpired,
  marker,
  validId,
  scanIds,
  wisdomMatch as coreWisdomMatch,
  type ActivityTarget,
  type HostAdapter,
  type Ledger,
  type MatchOutcome,
  type SessionRef,
  type VerboseTurn,
  type SpawnFn,
  type WisdomMatchResult,
} from '@equational-applications/ct-wisdom-core';
import type { CtLocator } from './discover.js';

const RECALL_TOOL_RE = /__curated_recall_context(-\d+)?$/;
export const STRUCTURED_PREFIX = 'structuredContent:\n';
const SNAPSHOT_SCAN_ROLES = new Set(['user', 'toolResult', 'tool']);

/** m4: the CT recall surface only — never curated_get_wiki_entry. */
export function isRecallToolName(name: unknown): boolean {
  return typeof name === 'string' && RECALL_TOOL_RE.test(name);
}

/** Text of every text part of a message or tool-result `content`. */
export function partTexts(content: unknown): string[] {
  if (typeof content === 'string') return [content];
  if (!Array.isArray(content)) return [];
  const out: string[] = [];
  for (const part of content) {
    if (typeof part === 'string') out.push(part);
    else if (part !== null && typeof part === 'object' && typeof (part as { text?: unknown }).text === 'string') {
      out.push((part as { text: string }).text);
    }
  }
  return out;
}

function projectionText(msg: Record<string, unknown>): string | null {
  const meta = msg.__openclaw;
  if (meta === null || typeof meta !== 'object') return null;
  const proj = (meta as { modelPromptProjection?: unknown }).modelPromptProjection;
  if (proj === null || typeof proj !== 'object') return null;
  const text = (proj as { text?: unknown }).text;
  return typeof text === 'string' ? text : null;
}

export interface SnapshotScan {
  /** Unique ids, newest message first. */
  all: string[];
}

/** Scan a prompt-hook `messages` snapshot for ct-fact markers. Never throws. */
export function snapshotScan(messages: unknown): SnapshotScan {
  const all: string[] = [];
  const seen = new Set<string>();
  if (!Array.isArray(messages)) return { all };
  for (let i = messages.length - 1; i >= 0; i--) {
    const msg = messages[i];
    if (msg === null || typeof msg !== 'object') continue;
    const m = msg as Record<string, unknown>;
    const role = typeof m.role === 'string' ? m.role : '';
    if (!SNAPSHOT_SCAN_ROLES.has(role)) continue;
    const texts = partTexts(m.content);
    if (role === 'user') {
      const p = projectionText(m);
      if (p !== null) texts.push(p);
    }
    for (const text of texts) {
      for (const id of scanIds(text)) {
        if (!seen.has(id)) {
          seen.add(id);
          all.push(id);
        }
      }
    }
  }
  return { all };
}

/** One recall-shaped text block inside an AgentToolResult. */
interface RecallBlock {
  index: number;
  prefix: string;
  inner: Record<string, unknown> & { wiki_entries: unknown[] };
}

interface ParsedResult {
  outer: Record<string, unknown> & { content: unknown[] };
  blocks: RecallBlock[];
}

function parseResult(result: unknown): ParsedResult | null {
  if (result === null || typeof result !== 'object' || Array.isArray(result)) return null;
  const outer = result as Record<string, unknown>;
  if (!Array.isArray(outer.content)) return null;
  const blocks: RecallBlock[] = [];
  outer.content.forEach((block, index) => {
    if (block === null || typeof block !== 'object') return;
    const b = block as { type?: unknown; text?: unknown };
    if (b.type !== 'text' || typeof b.text !== 'string') return;
    const prefix = b.text.startsWith(STRUCTURED_PREFIX) ? STRUCTURED_PREFIX : '';
    let inner: unknown;
    try {
      inner = JSON.parse(b.text.slice(prefix.length));
    } catch {
      return;
    }
    if (inner === null || typeof inner !== 'object' || Array.isArray(inner)) return;
    if (!Array.isArray((inner as { wiki_entries?: unknown }).wiki_entries)) return;
    blocks.push({ index, prefix, inner: inner as RecallBlock['inner'] });
  });
  if (blocks.length === 0) return null;
  return { outer: outer as ParsedResult['outer'], blocks };
}

function stubEntry(factId: string): Record<string, unknown> {
  return { id: factId, in_context: true, note: `already in context: ct-fact:${factId}` };
}

/** Per-turn inputs captured by the hook before the core runs. */
export interface TurnInput {
  /** The run this snapshot was taken for (`ctx.runId`); absent on legacy callers. */
  runId?: string;
  messages: unknown[];
  drained: string[];
  /** Settled bootstrap ids, or null while the bootstrap is unsettled. */
  bootstrapIds: string[] | null;
  restored: boolean;
}

export interface AdapterDeps {
  spawnFn: SpawnFn;
  locator: CtLocator;
  /** Verbose-mode recorder; set only when CT_WISDOM_VERBOSE is on. */
  recordVerbose?: (turn: VerboseTurn) => void;
  /**
   * The child env for a flag-form match (the root safety check reads the
   * brain path variables from it). Read per call; absent → core fails the
   * root-cwd safety check and every `--path` target downgrades to the
   * positional form in home.
   */
  env?: () => NodeJS.ProcessEnv;
}

const LRU_MAX = 256;

function lruSet<K, V>(map: Map<K, V>, key: K, value: V, max = LRU_MAX): void {
  map.delete(key);
  map.set(key, value);
  while (map.size > max) {
    const oldest = map.keys().next();
    if (oldest.done) break;
    map.delete(oldest.value);
  }
}

interface RunLedger {
  /** undefined: no run identity (legacy host) — nothing is run-scoped. */
  runId: string | undefined;
  /** Newest first; bounded at EXCLUDE_MAX (`ids` and `set` mirror each other). */
  ids: string[];
  set: Set<string>;
  /**
   * Why this process can no longer tell what the run shows (fail closed for
   * activity; N3 stubs nothing): `compacted` (compaction during the run),
   * `ledger_overflow` (more than EXCLUDE_MAX ids entered), `meta_unreadable`
   * (a CT recall through the `tool_call` meta tool we could not read).
   * Cleared by the next snapshot.
   */
  blind: string | null;
}

interface CachedLedger {
  runId: string | undefined;
  ledger: Ledger;
}

/** '' is no run id (legacy hosts): never a run scope. */
const runKey = (runId: string | undefined): string | undefined => (runId ? runId : undefined);

export class OpenClawWisdomAdapter implements HostAdapter {
  private readonly turns = new Map<string, TurnInput>();
  private readonly cache = new Map<string, CachedLedger>();
  private readonly runs = new Map<string, RunLedger>();
  /**
   * Per session: the ids the snapshot itself carries (scan ∪ drained ∪
   * bootstrap), computed once per snapshot. The run ledger holds only ids
   * NOT in here (review of 0.3.0: copying the snapshot into the run ledger
   * overflowed every session with > EXCLUDE_MAX ids in its history).
   */
  private readonly bases = new Map<string, { scan: string[]; set: Set<string> }>();
  /** null = not probed yet; true = `ct wisdom match` present; false = absent (latched). */
  private capable: boolean | null = null;
  /**
   * null = not probed yet; true = the probe's help advertised the target
   * flags (`--path/--command/--pattern`, spec §6.1/§6.3); false = present ct
   * without them. Decided alongside `capable` from the same help output.
   */
  private targetFlags: boolean | null = null;
  /** Timestamp (performance.now) of the last confirmed flag-form failure, or null (spec 2026-12-04 D2). */
  private targetsFailedAt: number | null = null;
  /** The path whose `--help` probe produced the current answer (spec 2026-12-04 D6). */
  private probedPath: string | null = null;
  /**
   * Bumped by every drop of the probe answer (reset, expiry). A probe captures
   * it at launch and discards its writes when it has changed, so a probe that
   * was in flight across a drop can never overwrite the fresh state (spec
   * 2026-12-04 D3/D6, rung-2 fold).
   */
  private probeEpoch = 0;
  /**
   * The locator generation the stored answer was computed against. Bootstrap
   * can invalidate the shared locator without touching the adapter; when the
   * generation has moved, the whole answer (including an absence latch) is
   * stale for the new binary and is dropped before it can block anything
   * (T4-CR Major fold).
   */
  private answerGeneration = 0;
  private warming: Promise<void> | null = null;

  /** Verbose mode only (absent when off, so the adapter is unchanged). */
  declare readonly recordVerbose?: (turn: VerboseTurn) => void;

  constructor(private readonly deps: AdapterDeps) {
    if (deps.recordVerbose) this.recordVerbose = deps.recordVerbose;
  }

  /**
   * Store a run's prompt-hook snapshot. A NEW runId, a missing one, or a run
   * that went blind (compaction, overflow) starts a fresh run ledger: the
   * snapshot itself now shows what is in context. Another attempt of the same
   * healthy run keeps it.
   */
  setTurn(sessionId: string, input: TurnInput): void {
    const runId = runKey(input.runId);
    lruSet(this.turns, sessionId, { ...input, runId });
    const scan = snapshotScan(input.messages).all;
    lruSet(this.bases, sessionId, { scan, set: new Set([...scan, ...input.drained, ...(input.bootstrapIds ?? [])]) });
    const run = this.runs.get(sessionId);
    if (run === undefined || runId === undefined || run.runId !== runId || run.blind !== null) {
      lruSet(this.runs, sessionId, { runId, ids: [], set: new Set<string>(), blind: null });
    }
  }

  private run(sessionId: string, runId: string | undefined): RunLedger | null {
    const key = runKey(runId);
    const run = this.runs.get(sessionId);
    return key !== undefined && run !== undefined && run.runId === key ? run : null;
  }

  /** True when this process holds a snapshot of `runId` for the session. */
  hasRun(sessionId: string, runId: string): boolean {
    const turn = this.turns.get(sessionId);
    return turn !== undefined && runKey(runId) !== undefined && turn.runId === runId;
  }

  /** Ids that entered context during `runId` (ignored for any other run, or none). */
  noteRunIds(sessionId: string, runId: string | undefined, ids: readonly string[]): void {
    const run = this.run(sessionId, runId);
    if (run === null) return;
    const base = this.bases.get(sessionId)?.set;
    const cached = this.cache.get(sessionId)?.ledger;
    for (const id of ids) {
      if (!validId(id) || base?.has(id)) continue; // the snapshot already shows it
      // An id the turn cache lacks (a refused tool_call part, PR #79 review)
      // drops the cache, so the next N3 rebuilds from the run ledger.
      if (cached !== undefined && !cached.has(id)) this.cache.delete(sessionId);
      if (run.set.has(id)) run.ids.splice(run.ids.indexOf(id), 1);
      run.ids.unshift(id);
      run.set.add(id);
    }
    if (run.ids.length > EXCLUDE_MAX) {
      // Bounded: forgetting an id in context could repeat it, so the run
      // goes blind instead (no activity delivery until the next snapshot).
      for (const id of run.ids.splice(EXCLUDE_MAX)) run.set.delete(id);
      run.blind ??= 'ledger_overflow';
    }
  }

  /** The run can no longer be trusted to know what is in context (see RunLedger.blind). */
  markBlind(sessionId: string, reason: string, runId?: string): void {
    const run = runId === undefined ? this.runs.get(sessionId) : this.run(sessionId, runId);
    if (run !== undefined && run !== null) run.blind ??= reason;
    this.cache.delete(sessionId);
  }

  /** Why the run is blind, or null. */
  blindReason(sessionId: string, runId: string): string | null {
    return this.run(sessionId, runId)?.blind ?? null;
  }

  /** TEST/inspection: did the run overflow its bound? */
  runOverflow(sessionId: string, runId: string): boolean {
    return this.run(sessionId, runId)?.blind === 'ledger_overflow';
  }

  deliveryEnabled(_session: SessionRef): boolean {
    return true; // no latching OFF switch on OpenClaw (decision 4d is claude-code-only)
  }

  restored(session: SessionRef): boolean {
    return this.turns.get(session.id)?.restored ?? false;
  }

  rebuildLedger(session: SessionRef): Ledger {
    const turn = this.turns.get(session.id);
    if (turn === undefined) {
      return { idsMostRecentFirst: [], has: () => false, knownBootstrap: false };
    }
    const run = this.run(session.id, turn.runId);
    if (run !== null && run.blind !== null) {
      // Unknown view: claim nothing is in context (N3 stubs nothing; the
      // activity path refuses blind runs before it gets here).
      return { idsMostRecentFirst: [], has: () => false, knownBootstrap: turn.bootstrapIds !== null };
    }
    const scan = this.bases.get(session.id)?.scan ?? snapshotScan(turn.messages).all;
    const merged: string[] = [];
    const seen = new Set<string>();
    const push = (id: string) => {
      if (validId(id) && !seen.has(id)) {
        seen.add(id);
        merged.push(id);
      }
    };
    run?.ids.forEach(push); // newest: entered context during this run (after the snapshot)
    turn.drained.forEach(push); // drained into this run's request
    scan.forEach(push);
    (turn.bootstrapIds ?? []).forEach(push); // oldest: system space
    return {
      idsMostRecentFirst: merged,
      has: (id) => seen.has(id),
      knownBootstrap: turn.bootstrapIds !== null,
    };
  }

  /** The N3 cache, scoped to the current run; its ids also join the run ledger. */
  cacheLedger(session: SessionRef, ledger: Ledger): void {
    const runId = this.turns.get(session.id)?.runId;
    lruSet(this.cache, session.id, { runId, ledger });
    this.noteRunIds(session.id, runId, [...ledger.idsMostRecentFirst].reverse());
  }

  /** null when the cache belongs to an earlier run or the run is blind (never a stale view). */
  cachedLedger(session: SessionRef): Ledger | null {
    const cached = this.cache.get(session.id);
    const turn = this.turns.get(session.id);
    if (cached === undefined || cached.runId !== turn?.runId) return null;
    return this.run(session.id, turn?.runId)?.blind ? null : cached.ledger;
  }

  /**
   * Drop the stored answer when discovery has moved on since it was written:
   * an answer — including an absence latch — computed against a superseded
   * binary must never block the new one (T4-CR Major fold).
   */
  private dropStaleAnswer(): void {
    if (this.answerGeneration === this.deps.locator.generation) return;
    this.targetsFailedAt = null;
    this.probedPath = null;
    this.capable = null;
    this.targetFlags = null;
    this.probeEpoch += 1;
  }

  /**
   * Warm the capability probe outside the caller's match budget covers the
   * match alone (review of PR #67). Warmed at prompt time; concurrent callers
   * share one attempt. Never throws.
   */
  ready(signal?: AbortSignal): Promise<void> {
    this.dropStaleAnswer();
    if (markExpired(this.targetsFailedAt, performance.now())) {
      // Expired (or future-dated): drop the answer here too, so the warm
      // re-probes even on the activity path (which calls ready() without a
      // budget and outside the match — spec 2026-12-04 D5, rung-2 fold).
      this.targetsFailedAt = null;
      this.capable = null;
      this.targetFlags = null;
      this.probeEpoch += 1;
    }
    if (this.capable !== null) return Promise.resolve();
    // A caller that STARTS the warm passes its signal to the probe; later
    // callers share the in-flight attempt.
    this.warming ??= (async () => {
      try {
        const path = await this.deps.locator.locate();
        if (path !== null) await this.probe(path, signal);
      } catch {
        /* fail quietly: the match reports the class */
      }
    })().finally(() => {
      this.warming = null;
    });
    return this.warming;
  }

  /** True once `ct wisdom match` is known present or absent and no mark is expired. */
  capabilityKnown(): boolean {
    // An expired mark means the stored answer is stale: report it unknown so
    // the activity warm (activity.ts: capabilityKnown) re-probes OUTSIDE the
    // match budget instead of leaving the re-probe inside wisdomMatch
    // (spec 2026-12-04 D5, rung-2 fold). An answer from a superseded
    // discovery generation is stale for the same reason (T4-CR Major fold).
    return (
      this.capable !== null &&
      this.answerGeneration === this.deps.locator.generation &&
      !markExpired(this.targetsFailedAt, performance.now())
    );
  }

  /**
   * Decides `capable` and returns null. Null also covers a discarded race —
   * a reset/expiry moved the epoch (or the mark) mid-probe, so this answer
   * is written nowhere and NO decision is made; the fresh state's own next
   * warm decides (rung-3 MINOR fold). Any other return is the outcome that
   * stopped the probe.
   */
  private async probe(path: string, signal?: AbortSignal): Promise<MatchOutcome | null> {
    if (this.capable !== null) return null;
    const expectedMark = this.targetsFailedAt;
    const epoch = this.probeEpoch;
    const gen = this.deps.locator.generation;
    const probe = await this.deps.spawnFn({
      command: path,
      args: ['wisdom', 'match', '--help'],
      timeoutMs: 3000,
      ...(signal ? { signal } : {}),
    });
    if (signal?.aborted) return 'spawn'; // abandoned: decide nothing
    if (probe.spawnError || probe.timedOut) return 'spawn';
    // A drop (reset, expiry: epoch), a mark set/moved while this probe ran,
    // or a discovery change (bootstrap invalidated the shared locator) owns
    // the state; discard this answer (spec 2026-12-04 D6, owner fold 3;
    // rung-2 fold adds the epoch so a probe launched before a drop cannot
    // overwrite the fresh state; T4-CR Major fold adds the locator
    // generation).
    if (this.probeEpoch !== epoch || this.targetsFailedAt !== expectedMark || this.deps.locator.generation !== gen) return null;
    // Non-zero exit: deterministic absence (CT < 3.3.0), latched OFF.
    this.probedPath = path;
    this.capable = probe.code === 0;
    this.answerGeneration = gen;
    // Whether the same ct understands the `--<kind>=<query>` target form,
    // read from the same help output (CRLF help included; `--path-prefix`
    // does not count as `--path`).
    this.targetFlags = probe.code === 0 && hasTargetFlags(probe.stdout);
    return null;
  }

  async wisdomMatch(
    query: string,
    max: number,
    exclude: string[],
    signal?: AbortSignal,
    target?: ActivityTarget,
  ): Promise<{ outcome: MatchOutcome; result?: WisdomMatchResult; sentFlagForm: boolean }> {
    this.dropStaleAnswer();
    if (markExpired(this.targetsFailedAt, performance.now())) {
      // Expired (or future-dated): drop the whole probe answer so ready()
      // re-probes on this same call (spec 2026-12-04 D5, D6; rung-2 fold
      // moves the re-probe out of the match budget via capabilityKnown).
      this.targetsFailedAt = null;
      this.capable = null;
      this.targetFlags = null;
      this.probeEpoch += 1;
    }
    if (this.capable === false) return { outcome: 'timeout_or_exit', sentFlagForm: false };
    const epochBeforeWarm = this.probeEpoch;
    await this.ready(); // the shared in-flight warm: one probe, never a second
    // A reset or expiry landing WHILE the warm ran discards its answer
    // (probe() returns null; ready() ignores it) and leaves `capable` null:
    // the dropped state is fresh, so one bounded re-warm decides it instead
    // of this query reporting a spurious `spawn` (rung-3 MINOR fold). A warm
    // that merely failed to decide (spawn error / timeout) does not re-warm:
    // the epoch is unchanged and the spawn-class outcome stands.
    let capable = this.capable as boolean | null;
    if (capable === null && this.probeEpoch !== epochBeforeWarm) {
      await this.ready();
      capable = this.capable as boolean | null;
    }
    if (capable === false) return { outcome: 'timeout_or_exit', sentFlagForm: false }; // just latched OFF
    let path = capable === true ? await this.deps.locator.locate() : null;
    if (path === null) return { outcome: 'spawn', sentFlagForm: false }; // no ct, or the probe could not run
    if (this.probedPath !== null && path !== this.probedPath) {
      // `ct` moved since the probe: drop the answer and any mark; ready()
      // re-probes the new path (spec 2026-12-04 D6, rung-1 fold).
      this.targetsFailedAt = null;
      this.probedPath = null;
      this.capable = null;
      this.targetFlags = null;
      this.probeEpoch += 1;
      await this.ready();
      const fresh = this.capable;
      if (fresh === false) return { outcome: 'timeout_or_exit', sentFlagForm: false };
      if (fresh === null) return { outcome: 'spawn', sentFlagForm: false }; // the re-probe could not run
      // The re-warm probed the locator's CURRENT path; spawn that one, not
      // this call's stale outer binding — the flag answer must belong to the
      // binary the command goes to (T4-CR minor fold, openclaw:491).
      path = this.probedPath ?? path;
    }
    // Flag form only when the probe advertised the flags; the env is read
    // per call (a missing one fails the root cwd check inside core, so a
    // `--path` target degrades to the positional form — never an unsafe cwd).
    const opts =
      target && this.targetFlags
        ? {
            kind: target.kind,
            ...(target.root ? { cwd: target.root } : {}),
            env: this.deps.env?.(),
          }
        : undefined;
    const res = await coreWisdomMatch(path, query, max, exclude, this.deps.spawnFn, signal, opts);
    // Reset only when the flag form was actually sent; a positional fallback
    // timeout no longer implicates the flags (approved spec 2026-11-30
    // §Rule 3, r1 Addendum). The failure RECORDS a "flags failed" mark (D3)
    // and keeps the probe answer: capable is KEPT, targetFlags goes false, so
    // no re-probe and no flag retry until the TTL — one settle probe decides
    // the stored answer (settleTargetsFailure), and the breaker no longer
    // opens from this cause alone. Not after a core cancel: a child that
    // exited non-zero inside the close grace as the cancel fired says nothing
    // about the capability, and the mark would spend the next query's budget.
    // A `cwd_gone` launch failure says nothing either and touches nothing.
    // sentFlagForm true implies a target was requested (core derives it from
    // opts?.kind — packages/ct-wisdom-core/src/match.ts), so this gates the
    // mark on a genuine flag-form call.
    if (res.sentFlagForm && res.outcome === 'timeout_or_exit' && !signal?.aborted) {
      // A confirmed flag-form exit: mark positional for TARGETS_FAIL_TTL_MS
      // (spec 2026-12-04 D3; parity: mark_targets_failed, spec 2026-12-01 D1).
      // The mark holds the probe answer: capable is KEPT, so no re-probe and
      // no flag retry until the TTL; one settle probe decides the stored
      // answer, and the breaker no longer opens from this cause alone.
      // A newer executable's cached answer owns probedPath: this stale
      // failure touches NOTHING (T4-CR Major fold) — the mark would wrongly
      // send the new binary positional and its settle could latch absence
      // over a working answer. Same path, or a discarded arrival (null):
      // mark, hold the answer beside it, and advance the drop counter so any
      // probe in flight across this failure cannot re-advertise flags over
      // the fresh state.
      if (this.probedPath === null || this.probedPath === path) {
        this.targetsFailedAt = performance.now();
        this.targetFlags = false;
        this.probeEpoch += 1;
        this.capable ??= true;
        this.probedPath ??= path;
        this.answerGeneration = this.deps.locator.generation;
        this.settleTargetsFailure(path, this.targetsFailedAt);
      }
    }
    return res;
  }

  /**
   * One settle probe after a failed flag form (spec 2026-12-04 D3/D4; parity:
   * settle_flag_exit, spec 2026-12-01 D1). Fired without awaiting; the
   * write-back no-ops when the mark has moved (owner fold 2); a rejection is
   * swallowed, so the host never sees one.
   */
  private settleTargetsFailure(path: string, expectedMark: number): void {
    // Bound to the mark generation that scheduled it (T4-CR folds): the
    // landing is rejected when the mark value moved, the drop counter
    // advanced, or discovery changed (bootstrap invalidated the shared
    // locator) — a superseded binary's settle result writes nothing.
    const expectedEpoch = this.probeEpoch;
    const expectedGen = this.deps.locator.generation;
    void Promise.resolve()
      .then(() => this.deps.spawnFn({ command: path, args: ['wisdom', 'match', '--help'], timeoutMs: 3000 }))
      .then((probe) => {
        if (this.targetsFailedAt !== expectedMark || this.probeEpoch !== expectedEpoch || this.deps.locator.generation !== expectedGen) return;
        if (probe.spawnError || probe.timedOut || probe.aborted === true || probe.code === null) {
          // No answer: forget the whole probe answer (D4 row 4). A null code
          // is a signal-ended child — no answer, never a deterministic
          // absence (T4-CR minor fold; bootstrap.ts already treats it as a
          // failed probe).
          this.targetsFailedAt = null;
          this.capable = null;
          this.targetFlags = null;
          // Pattern parity (T3 MINOR 3 fold): every other drop of the stored
          // answer bumps the epoch — so does this one, keeping any future
          // in-flight warm from writing across the forget.
          this.probeEpoch += 1;
          this.answerGeneration = this.deps.locator.generation;
          return;
        }
        if (probe.code !== 0) {
          // Deterministic absence: latch OFF, no mark (D4 row 3). The latch
          // is bound to the binary it answered via probedPath + the
          // answer generation.
          this.targetsFailedAt = null;
          this.probedPath ??= path;
          this.capable = false;
          this.targetFlags = null;
          this.answerGeneration = this.deps.locator.generation;
          return;
        }
        if (!hasTargetFlags(probe.stdout)) {
          // Capable without the flags: the downgrade is stored, no mark (D4 row 2).
          this.targetsFailedAt = null;
          this.targetFlags = false;
          this.answerGeneration = this.deps.locator.generation;
          return;
        }
        // Capable with the flags: the mark stands; positional until the TTL (D4 row 1).
      })
      .catch(() => {});
  }

  isCtRecallResult(result: unknown): boolean {
    return parseResult(result) !== null;
  }

  envelopeFactIds(result: unknown): string[] {
    const parsed = parseResult(result);
    if (parsed === null) return [];
    const ids: string[] = [];
    for (const block of parsed.blocks) {
      for (const entry of block.inner.wiki_entries) {
        const id = (entry as { id?: unknown } | null)?.id;
        if (validId(id) && !ids.includes(id)) ids.push(id);
      }
    }
    return ids;
  }

  /**
   * Reference dedup (ct_tool_dedup): stub repeated entries in every recall
   * block, then append one marker trailer line per NEW id to the first block —
   * envelope JSON first, trailer after it. Other blocks and `details` pass
   * through untouched.
   */
  rewriteEnvelopeStub(result: unknown, repeats: string[], newIds: string[]): unknown {
    const parsed = parseResult(result);
    if (parsed === null) return result;
    const stubs = new Set(repeats);
    const content = [...parsed.outer.content];
    parsed.blocks.forEach((block, n) => {
      const inner = {
        ...block.inner,
        wiki_entries: block.inner.wiki_entries.map((entry) => {
          const id = (entry as { id?: unknown } | null)?.id;
          return validId(id) && stubs.has(id) ? stubEntry(id) : entry;
        }),
      };
      const trailer = n === 0 ? newIds.map((id) => `\n${marker(id)}`).join('') : '';
      content[block.index] = {
        ...(content[block.index] as Record<string, unknown>),
        text: block.prefix + JSON.stringify(inner) + trailer,
      };
    });
    return { ...parsed.outer, content };
  }

  resetDiscoveryAndProbeCaches(): void {
    this.deps.locator.invalidate();
    // The mark goes WITH the caches (rung-2 MAJOR fold, spec D3/D6): a reset
    // on any spawn outcome must not leave a mark whose stale probe answer a
    // fresh probe would then overwrite. probeEpoch invalidates any probe that
    // was already in flight across this drop. The absence latch (`capable ===
    // false`) is kept: the binary answered, and a spawn-class reset says
    // nothing about it.
    if (this.capable === true) this.capable = null;
    if (this.targetFlags !== null) this.targetFlags = null;
    this.targetsFailedAt = null;
    this.probedPath = null;
    this.probeEpoch += 1;
  }

  wisdomMatchAbsent(): boolean {
    return this.capable === false;
  }

  deliver(_session: SessionRef, _block: string): void {
    // N2 is the hook's return value (prependContext); the host persists it.
  }

  noteDelivered(_session: SessionRef, _ids: string[]): void {
    // The ledger is rebuilt from the host snapshot each turn (m5).
  }
}
