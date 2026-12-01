/**
 * types.ts — shared types for the Annex A algorithm and the host adapter
 * interface. Host adapters implement the `host.*` operations; the core owns
 * all policy (budgets, breaker, rendering, sanitize, corrections rule).
 */

import type { VerboseTurn } from './verbose.js';

/** The CT >= 3.8 match target kinds (`ct wisdom match --path/--command/--pattern`). */
export type TargetKind = 'path' | 'command' | 'pattern';

/** A wiki fact as returned by `ct wisdom match` (subset the core needs). */
export interface FactEntry {
  id: string;
  title?: string;
  text?: string;
  [key: string]: unknown;
}

/** A supersession correction (exempt from the exclude post-filter). */
export interface Correction {
  id: string;
  supersedes?: string[];
  title?: string;
  text?: string;
  [key: string]: unknown;
}

/** Parsed result of one `ct wisdom match` invocation. */
export interface WisdomMatchResult {
  entries: FactEntry[];
  corrections: Correction[];
  /**
   * CT's `gate` field (`semantic-v1:<model>` or `uncalibrated`), kept for
   * verbose mode only. Rendering never reads it (INTENT rule 8).
   */
  gate?: string;
}

/**
 * Outcome class of a subprocess attempt — drives breaker vs cache reset.
 * `aborted`: the caller's budget ran out and it killed the child (the spawn
 * reported `aborted: true`). Never a breaker failure: it says nothing about CT.
 * `cwd_gone`: a `--path` call whose working directory (the session root)
 * passed the safety check but vanished before the child started (a launch
 * error against a now-missing directory). Transient — not a breaker failure.
 */
export type MatchOutcome = 'ok' | 'timeout_or_exit' | 'spawn' | 'aborted' | 'cwd_gone';

/** The ledger: ids present in the session's context, newest first. */
export interface Ledger {
  /** Unique fact ids visible in context right now, most recent first. */
  idsMostRecentFirst: string[];
  /** O(1) membership mirror of {@link idsMostRecentFirst}. */
  has(id: string): boolean;
  /** True when this session's bootstrap block ids are in the ledger (N5). */
  knownBootstrap: boolean;
}

export const EMPTY_LEDGER: Ledger = {
  idsMostRecentFirst: [],
  has: () => false,
  knownBootstrap: false,
};

/**
 * The match target for one activity: which CT flag carries the query
 * (`--path` / `--command` / `--pattern`) and, for `--path` calls, the real
 * project root the child runs in. The root is process-cwd material only —
 * never logged, never serialized into a verbose record or a store.
 */
export interface ActivityTarget {
  kind: TargetKind;
  root?: string;
}

/** Anything a host must supply for one turn of the algorithm. */
export interface HostAdapter {
  /**
   * Latching OFF switch (GLM r2). CC marks resumed sessions OFF-for-life in
   * its store, so this fires before any bootstrap check. Hosts without a
   * latch return `true` unconditionally.
   */
  deliveryEnabled(session: SessionRef): boolean;

  /** True when the session was restored rather than started fresh. */
  restored(session: SessionRef): boolean;

  /** N4 source of truth: rebuild the ledger from host-persisted context. */
  rebuildLedger(session: SessionRef): Ledger;

  /**
   * Cache the rebuilt ledger BEFORE any early return (m1): the N3 transform
   * must be able to dedup agent-initiated CT calls even on turns that deliver
   * nothing — degraded turns still dedup.
   */
  cacheLedger(session: SessionRef, ledger: Ledger): void;

  /** Cached ledger from the current turn's N1 rebuild, if any (m2). */
  cachedLedger?(session: SessionRef): Ledger | null;

  /**
   * Run `ct wisdom match` under the core's timeout; never throws. `signal`
   * (optional; activity delivery passes it) aborts the call and kills the
   * child when the caller's budget runs out. `target` (optional; activity
   * delivery passes it) selects the flag form and, for `--path`, the root
   * the child's cwd is safety-checked against.
   */
  wisdomMatch(
    query: string,
    max: number,
    exclude: string[],
    signal?: AbortSignal,
    target?: ActivityTarget,
  ): Promise<{ outcome: MatchOutcome; result?: WisdomMatchResult; sentFlagForm?: boolean }>;
  /** `sentFlagForm` is optional on the HOST interface only so pre-existing
   * core test fakes stay valid; the spec (rule 3) and all three adapters
   * produce it required. */

  /** True when a tool result is an agent-initiated CT recall (m4). */
  isCtRecallResult(result: unknown): boolean;

  /** Fact ids carried by a CT recall envelope (parse; empty on malformed). */
  envelopeFactIds(result: unknown): string[];

  /**
   * Rewrite a CT recall envelope per the reference dedup
   * (ct_tool_dedup.transform_tool_result): (a) stub every REPEATED id
   * (already in context — option A), and (b) append a `ct-fact:<id>`
   * trailer line for every NEW valid id, so the host's persisted tool
   * result carries the markers the next ledger scan picks up. Order is
   * normative: the envelope JSON first, then one trailer line per new id
   * (`outer['result'] = json.dumps(inner) + trailer`). Called when either
   * list is non-empty; `repeats` and `newIds` are disjoint.
   */
  rewriteEnvelopeStub(
    result: unknown,
    repeats: string[],
    newIds: string[],
  ): unknown;

  /** n3: retry next turn — drop discovery/probe caches after a spawn failure. */
  resetDiscoveryAndProbeCaches(): void;

  /** Capability probe: is the `wisdom_match` subcommand present? */
  wisdomMatchAbsent(): boolean;

  /** N2 delivery (channel="append"); host persists. */
  deliver(session: SessionRef, block: string): void;

  /** Per-host delivered-id bookkeeping (A.1); called after a live delivery. */
  noteDelivered(session: SessionRef, ids: string[]): void;

  /**
   * Verbose mode (spec 2026-10-16-wisdom-verbose-mode-design.md): when set,
   * the engine reports every exit of onUserTurn here. Adapters set it only
   * when CT_WISDOM_VERBOSE is on (createVerboseRecorder). It must never feed
   * back into delivery; the engine swallows anything it throws.
   */
  recordVerbose?(turn: VerboseTurn): void;
}

/** Minimal session handle the host supplies on every hook. */
export interface SessionRef {
  /** Host-stable session id; empty string disables everything (invariant 3). */
  id: string;
}
