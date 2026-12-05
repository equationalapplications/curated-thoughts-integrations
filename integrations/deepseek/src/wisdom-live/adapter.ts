/**
 * wisdom-live/adapter.ts — the DSH HostAdapter binding for the shared
 * `ct-wisdom-core` algorithm (spec: 2026-10-09 cross-harness parity, DSH leg;
 * host evidence base: DSH 0.2.0-rc.2 tarballs, tests/host/compatibility.json).
 *
 * Mapping (spec "Per-host adapter contracts", DSH row):
 *   N1 trigger   — `agent/pre-step` (registered in ../index.ts; only the
 *                  firstAttempt step of a turn reaches onUserTurn here).
 *   N2 delivery  — our PreStepDecision appends a user message to the decision's
 *                  `messages`; agent-loop `step()` persists every firstAttempt
 *                  decision message verbatim via `session.append("user/message")`.
 *   N3 transform — `tools/post-execute` (MCP tools route through the harness
 *                  ToolRuntime), rewriting the result content blocks.
 *   Ledger       — rebuilt from `agent.session.deriveMessages()` — the exact
 *                  frozen Message[] the next trigger reads (m5: NEVER from the
 *                  pre-step decision, which is not yet persisted when it runs).
 *   Session id   — `agent.id` (stable across compaction; a fork gets a new id).
 *
 * The bootstrap ids (v1 auto-inclusion memo) join the ledger via
 * `bootstrapIdsFor`: the memo record's ids union the session-log scan, so the
 * knownBootstrap/restored semantics stay host-local (m2 advisory cache).
 */

import {
  lruSet,
  marker,
  nodeSpawnFn,
  onToolResult as coreOnToolResult,
  onUserTurn as coreOnUserTurn,
  wisdomMatch as coreWisdomMatch,
  hasTargetFlags,
  markExpired,
  type HostAdapter,
  type Ledger,
  type MatchOutcome,
  type SessionRef,
  type SpawnFn,
  type ActivityTarget,
  type VerboseTurn,
  type WisdomMatchResult,
} from '@equational-applications/ct-wisdom-core';
import { discoverCt, invalidateAcceptedPath } from '../wisdom.js';

/** One v1 memo record: the rendered block plus the fact ids it delivered. */
export interface MemoRecord {
  block: string;
  ids: string[];
}

/** The text block of a ContentBlock list (type: 'text' only). */
function blockTexts(content: unknown): string[] {
  if (!Array.isArray(content)) return [];
  const out: string[] = [];
  for (const block of content) {
    if (
      block !== null &&
      typeof block === 'object' &&
      (block as { type?: unknown }).type === 'text' &&
      typeof (block as { text?: unknown }).text === 'string'
    ) {
      out.push((block as { text: string }).text);
    }
  }
  return out;
}

/** The user message's text (string content or text parts), for the query. */
export function userMessageText(message: unknown): string {
  if (message === null || typeof message !== 'object') return '';
  return blockTexts((message as { content?: unknown }).content).join('\n');
}

// ─────────────────────────────────────────────────────────────────────────
// The curated_recall_context envelope (N3).
//
// A successful MCP call arrives as a ToolExecutionSuccess: `value` is the
// parsed JSON envelope and `content` its rendered blocks. The envelope's
// result payload is the CT recall shape — { result: "<CT JSON>" } whose inner
// wiki_entries carry fact ids (the Hermes investigation Target 5 shape).
// Anything else — errors, other shapes, other tools — passes through
// untouched.
// ─────────────────────────────────────────────────────────────────────────

export const RECALL_TOOL_SUFFIX = '__curated_recall_context';

/**
 * Inner recall envelope: the FULL parsed object (every CT key, in CT's key
 * order), of which N3 reads and rewrites only `wiki_entries`. Narrowing it to
 * `{ wiki_entries }` dropped every sibling key from the rewritten result.
 */
interface InnerEnvelope {
  wiki_entries: Array<Record<string, unknown>>;
  [key: string]: unknown;
}

function parseEnvelope(result: unknown):
  | { outer: Record<string, unknown>; inner: InnerEnvelope }
  | null {
  if (result === null || typeof result !== 'object' || Array.isArray(result)) {
    return null;
  }
  const outer = result as Record<string, unknown>;
  if (typeof outer.result !== 'string') return null;
  let inner: unknown;
  try {
    inner = JSON.parse(outer.result);
  } catch {
    return null;
  }
  if (inner === null || typeof inner !== 'object' || Array.isArray(inner)) {
    return null;
  }
  const obj = inner as Record<string, unknown>;
  if (!Array.isArray(obj.wiki_entries)) return null;
  // Keep the whole object: JSON.parse preserves key order, so re-serializing
  // it changes only what the rewrite replaces (OpenCode leg parity).
  return { outer, inner: obj as InnerEnvelope };
}

export function isRecallToolName(name: unknown): boolean {
  return typeof name === 'string' && name.endsWith(RECALL_TOOL_SUFFIX);
}

function stubEntry(factId: string): Record<string, unknown> {
  return {
    id: factId,
    in_context: true,
    note: `already in context: ct-fact:${factId}`,
  };
}

/**
 * Marker ids of one frozen message, memoized by object identity. DSH's
 * `deriveMessages()` returns shared, deep-frozen Message objects that are
 * reused across calls for unchanged history ("pure tail growth costs O(new
 * nodes)", dsh-session `Session.deriveMessages` at 0.2.0-rc.2), so a ledger
 * rebuild rescans only messages that are new since the last one: the tool
 * results that arrived after a plan, a compaction's replacement. A frozen
 * object cannot change, so the memo can never go stale; a mutable message is
 * scanned every time.
 */
const messageIdMemo = new WeakMap<object, readonly string[]>();

function messageIds(message: unknown): readonly string[] {
  if (message === null || typeof message !== 'object') return [];
  const memo = messageIdMemo.get(message);
  if (memo !== undefined) return memo;
  const msg = message as { role?: unknown; content?: unknown };
  const ids: string[] = [];
  if (msg.role === 'user' || msg.role === 'tool') { // N4 scan roles
    for (const text of blockTexts(msg.content)) {
      const re = /ct-fact:([A-Za-z0-9._:-]{1,128})/g;
      let m: RegExpExecArray | null;
      while ((m = re.exec(text)) !== null) if (!ids.includes(m[1])) ids.push(m[1]);
    }
  }
  if (Object.isFrozen(message)) messageIdMemo.set(message, ids);
  return ids;
}

/** Valid fact id per the core's CT guarantee (mirrors validId's charset). */
function isValidId(value: unknown): value is string {
  return typeof value === 'string' && /^[A-Za-z0-9._:-]{1,128}$/.test(value);
}

// ─────────────────────────────────────────────────────────────────────────
// DshWisdomAdapter
// ─────────────────────────────────────────────────────────────────────────

export interface AdapterDeps {
  /** Resolved brain env for discovery + spawns (CURATED_BRAIN_DIR carried). */
  env: NodeJS.ProcessEnv;
  /** Injected spawn (tests); defaults to the real nodeSpawnFn binding. */
  spawnFn?: SpawnFn;
  /** Injected discovery (tests); defaults to the v1 module discovery. */
  discover?: () => { path: string | null; failure: string | null };
  /** Injected clock for the breaker (tests). */
  now?: () => number;
  /** Injected discovery invalidation (tests); defaults to the v1 module's accepted-path reset. */
  invalidateDiscovery?: () => void;
  /** Verbose-mode recorder; set only when CT_WISDOM_VERBOSE is on. */
  recordVerbose?: (turn: VerboseTurn) => void;
}

/**
 * Per-turn state: the ledger rebuilt at N1, cached BEFORE any early return
 * (m1) so N3 can dedup even on turns that deliver nothing. Turn-scoped only —
 * the next turn's N1 rebuild is the source of truth (INTENT M1).
 */
interface TurnState {
  ledger: Ledger | null;
}

export class DshWisdomAdapter implements HostAdapter {
  private readonly env: NodeJS.ProcessEnv;
  private readonly spawnFn: SpawnFn;
  private readonly discover: () => { path: string | null; failure: string | null };
  private readonly now: () => number;
  private readonly invalidateDiscovery: () => void;
  private readonly turns = new Map<string, TurnState>();
  private capabilityAbsent = false;
  /** The ct path whose `wisdom match --help` probe passed (probe once per path). */
  private probedPath: string | null = null;
  /** True when the probe's help advertised the target flags (`--path/--command/--pattern`). */
  private targetFlags = false;
  /** Timestamp (performance.now) of the last confirmed flag-form failure, or null (spec 2026-12-04 D2). */
  private targetsFailedAt: number | null = null;
  /** Bumped on every reset: a probe launched before the reset discards its writes when this changed (T3 MINOR 2 fold, spec D6). */
  private probeEpoch = 0;
  /** Verbose mode only (absent when off, so the adapter is unchanged). */
  declare readonly recordVerbose?: (turn: VerboseTurn) => void;

  constructor(deps: AdapterDeps) {
    if (deps.recordVerbose) this.recordVerbose = deps.recordVerbose;
    this.env = deps.env;
    this.spawnFn = deps.spawnFn ?? nodeSpawnFn(deps.env);
    this.discover = deps.discover ?? (() => discoverCt(deps.env));
    this.now = deps.now ?? (() => Date.now());
    this.invalidateDiscovery = deps.invalidateDiscovery ?? invalidateAcceptedPath;
  }

  /** TEST-ONLY: drop all turn caches. */
  _resetForTests(): void {
    this.turns.clear();
    this.capabilityAbsent = false;
    this.probedPath = null;
    this.targetFlags = false;
    // Test hygiene (T4 m6 fold): a test reset must drop the mark and the
    // drop counter too, not just the probe caches.
    this.targetsFailedAt = null;
    this.probeEpoch = 0;
  }

  /**
   * The v1 memo record for this agent, when this process rendered one. The
   * index.ts wiring sets this before the N1 rebuild each turn.
   */
  bootstrapMemo: Record<string, MemoRecord> = {};

  /**
   * Bootstrap ids: the memo record's ids — recorded at render time — even
   * when the block text itself was compacted away (m2 advisory cache parity
   * with the Hermes `_last` store).
   */
  private bootstrapIdsFor(sessionId: string): string[] {
    const rec = this.bootstrapMemo[sessionId];
    return rec ? rec.ids : [];
  }

  deliveryEnabled(_session: SessionRef): boolean {
    // DSH has no resume-OFF latch (decision 4d is claude-code-only); the
    // restored+unknown-bootstrap fail-closed rule covers resume below.
    return true;
  }

  restored(_session: SessionRef): boolean {
    // No separate restore path on DSH (host row, Restore rule): resume reuses
    // the same session log, so knownBootstrap below carries the semantics.
    return false;
  }

  /**
   * m5 source of truth: rebuild from the session log the NEXT trigger reads —
   * agent.session.deriveMessages() — plus the memo bootstrap ids. Never from
   * the pre-step decision (its messages are not yet persisted when N1 runs).
   */
  rebuildLedger(session: SessionRef): Ledger {
    const logIds = this.sessionLogIds(session);
    const bootIds = this.bootstrapIdsFor(session.id);
    const merged: string[] = [...logIds];
    for (const id of bootIds) {
      if (!merged.includes(id)) merged.push(id);
    }
    const set = new Set(merged);
    const knownBootstrap = bootIds.length > 0 || logIds.length > 0;
    return {
      idsMostRecentFirst: merged,
      has: (id) => set.has(id),
      knownBootstrap,
    };
  }

  /**
   * Scan the agent's derived session log (user + tool roles) for ct-fact
   * markers, newest message first. The agent handle is registered per turn by
   * the index.ts listeners; a session we never saw is an empty ledger.
   */
  private sessionLogIds(session: SessionRef): string[] {
    const messages = this.sessionMessages.get(session.id);
    if (messages === undefined) return [];
    const out: string[] = [];
    const seen = new Set<string>();
    for (let i = messages.length - 1; i >= 0; i--) {
      for (const id of messageIds(messages[i])) {
        if (!seen.has(id)) {
          seen.add(id);
          out.push(id);
        }
      }
    }
    return out;
  }

  /** Registered per-agent derived-log snapshots (set through snapshotMessages). */
  sessionMessages: Map<string, unknown[]> = new Map();

  /**
   * Publish an agent's derived session log (what the next ledger rebuild
   * reads). The ONE place both the user-turn and the activity path record a
   * snapshot: LRU-refreshed, bounded to SNAPSHOTS_MAX agents.
   */
  snapshotMessages(agentId: string, messages: unknown[]): void {
    lruSet(this.sessionMessages, agentId, messages, DshWisdomAdapter.SNAPSHOTS_MAX);
  }

  /** Agents whose derived-log snapshot is kept. */
  static readonly SNAPSHOTS_MAX = 128;

  /** m1: cache the N1 rebuild before any early return. */
  cacheLedger(session: SessionRef, ledger: Ledger): void {
    lruSet(this.turns, session.id, { ledger }, 256);
  }

  /** m2: the N1 rebuild, when this turn produced one. */
  cachedLedger(session: SessionRef): Ledger | null {
    return this.turns.get(session.id)?.ledger ?? null;
  }

  async wisdomMatch(
    query: string,
    max: number,
    exclude: string[],
    signal?: AbortSignal,
    target?: ActivityTarget,
  ): Promise<{ outcome: MatchOutcome; result?: WisdomMatchResult; sentFlagForm: boolean }> {
    // The absence latch is bound to the binary it probed (T4-CR Major fold):
    // it blocks only that path. A different current path clears the latch and
    // re-probes, so a superseded binary's absence answer can never block a
    // working new one.
    const { path } = this.discover();
    if (path === null) return { outcome: 'spawn', sentFlagForm: false };
    if (this.capabilityAbsent) {
      if (this.probedPath === path) return { outcome: 'timeout_or_exit', sentFlagForm: false };
      this.capabilityAbsent = false;
      this.probedPath = null;
    }
    if (markExpired(this.targetsFailedAt, performance.now())) {
      // The mark expired (or is future-dated): drop the whole probe answer
      // so this same call re-probes (spec 2026-12-04 D5).
      this.targetsFailedAt = null;
      this.probedPath = null;
      this.targetFlags = false;
    }
    if (this.probedPath !== path) {
      // A ct path CHANGE drops the mark (D6): it refers to the old binary. A
      // null probedPath (first call, or an arrival discarded by the
      // stale-write guard) does not clear a mark — a mark set meanwhile
      // refers to THIS binary at THIS path (T3 MINOR 1 fold; parity with
      // OpenClaw's drop guard).
      if (this.probedPath !== null) this.targetsFailedAt = null;
      // Capability gate per the live-delivery spec: `ct wisdom match --help`
      // exits 0 (Hermes ct_wisdom_live.has_match_capability parity), once
      // per accepted path (OpenCode parity): a per-call probe would spend a
      // second spawn out of the same 3 s budget on every query.
      // Stale-write guard (rung-2 MINOR fold, spec D3): capture the mark
      // before the await; a mark set by a concurrent call while this probe
      // ran owns the state, so this landing writes nothing.
      const expectedMark = this.targetsFailedAt;
      const epoch = this.probeEpoch;
      const probe = await this.spawnFn({
        command: path,
        args: ['wisdom', 'match', '--help'],
        timeoutMs: 3000,
        ...(signal ? { signal } : {}),
      });
      if (probe.spawnError) return { outcome: 'spawn', sentFlagForm: false };
      // A probe that passed is cached even if an abort lands right after it —
      // but never over a mark that moved while it ran.
      const markMoved = this.targetsFailedAt !== expectedMark;
      const dropped = this.probeEpoch !== epoch; // a reset landed mid-probe: its state owns the answer
      const passed = probe.aborted !== true && !probe.timedOut && probe.code === 0;
      if (passed && !markMoved && !dropped) {
        this.probedPath = path;
        // Whether the ct understands the `--<kind>=<query>` target form: read
        // from the same help output, cached alongside the path.
        this.targetFlags = hasTargetFlags(probe.stdout);
      }
      // Aborted mid-probe (the activity budget ran out, or the plan was
      // cancelled): decide nothing about the capability.
      if (probe.aborted === true || signal?.aborted) return { outcome: 'aborted', sentFlagForm: false };
      // A slow probe is a CT failure the breaker counts, never `spawn`: a
      // spawn-class reset re-runs discovery's blocking walk, so a slow ct
      // would stall every step without ever pausing.
      if (probe.timedOut) return { outcome: 'timeout_or_exit', sentFlagForm: false };
      if (!passed) {
        // Deterministic absence of the subcommand: latch OFF for the process
        // (n3 retry-next-turn does not apply — the binary answered). Skipped
        // when the mark moved or a reset dropped the state mid-probe: the
        // fresh state owns the answer. The latch is bound to the binary it
        // answered via probedPath (T4-CR Major fold): a different current
        // path clears it and re-probes instead of blocking a working binary.
        if (!markMoved && !dropped) {
          this.capabilityAbsent = true;
          this.probedPath = path;
        }
        return { outcome: 'timeout_or_exit', sentFlagForm: false };
      }
    }
    // Flag form only when the probe advertised the flags AND the cached flag
    // answer belongs to the command path (T4-CR minor fold, opencode:704): a
    // discarded arrival must not ride a newer binary's flag knowledge — the
    // command query degrades to the positional form instead.
    const opts =
      target && this.targetFlags && this.probedPath === path
        ? {
            kind: target.kind,
            ...(target.root ? { cwd: target.root } : {}),
            env: this.env,
          }
        : undefined;
    const res = await coreWisdomMatch(path, query, max, exclude, this.spawnFn, signal, opts);
    // A confirmed flag-form `timeout_or_exit` records the "flags failed" mark
    // and keeps the probe answer (spec 2026-12-04 D3): no re-probe, no flag
    // retry until the TTL; the settle probe decides the stored answer. The
    // pre-#117 any-failure re-probe (which quietly latched OFF on an in-place
    // downgrade surfaced through positional failures) is gone — recorded as
    // an accepted residual in the spec, not coded: under the mark, positional
    // failures (including every user turn) never re-probe.
    // Not after a core cancel: a child that exited non-zero inside the close
    // grace as the cancel fired says nothing about the capability, and the
    // mark would spend the next query's budget.
    if (res.sentFlagForm && res.outcome === 'timeout_or_exit' && !signal?.aborted) {
      // A confirmed flag-form exit: mark positional for TARGETS_FAIL_TTL_MS
      // (spec 2026-12-04 D3; parity: mark_targets_failed, spec 2026-12-01 D1).
      // The mark holds the probe answer: no re-probe, no flag retry until TTL.
      // A newer executable's cached answer owns probedPath: this stale
      // failure touches NOTHING — no mark, no settle — because the mark
      // would wrongly send the new binary positional and its settle could
      // latch absence over a working answer (T4-CR Major fold). Same path,
      // or a discarded arrival (probedPath null): mark, hold the answer
      // beside it, and advance the drop counter so any probe in flight
      // across this failure cannot re-advertise flags over the fresh state.
      if (this.probedPath === null || this.probedPath === path) {
        this.targetsFailedAt = performance.now();
        this.targetFlags = false;
        this.probeEpoch += 1;
        this.probedPath ??= path;
        this.settleTargetsFailure(path, this.targetsFailedAt);
      }
    }
    return res;
  }

  /**
   * One settle probe after a failed flag form (spec 2026-12-04 D3/D4; parity:
   * settle_flag_exit, spec 2026-12-01 D1). Fired without awaiting; the
   * write-back no-ops when the mark or the path has moved (owner fold 2);
   * a rejection is swallowed (`.catch`), so the host never sees one.
   */
  private settleTargetsFailure(path: string, expectedMark: number): void {
    // Each settle is bound to the mark generation that scheduled it (T4-CR
    // folds): the landing is rejected when the mark value moved OR the drop
    // counter advanced — timestamp equality alone never identifies a mark.
    const expectedEpoch = this.probeEpoch;
    void Promise.resolve()
      .then(() => this.spawnFn({ command: path, args: ['wisdom', 'match', '--help'], timeoutMs: 3000 }))
      .then((probe) => {
        if (this.targetsFailedAt !== expectedMark || this.probeEpoch !== expectedEpoch || this.probedPath !== path) return;
        if (probe.spawnError || probe.timedOut || probe.aborted === true) {
          // No answer: forget the whole probe answer (today's rule; D4 row 4).
          this.targetsFailedAt = null;
          this.probedPath = null;
          this.targetFlags = false;
          this.probeEpoch += 1;
          return;
        }
        if (probe.code !== 0) {
          // Deterministic absence: latch OFF, no mark (D4 row 3). The latch
          // is bound to the binary it answered via probedPath.
          this.targetsFailedAt = null;
          this.probedPath = path;
          this.targetFlags = false;
          this.capabilityAbsent = true;
          this.probeEpoch += 1;
          return;
        }
        if (!hasTargetFlags(probe.stdout)) {
          // Capable without the flags: the downgrade is stored, no mark (D4 row 2).
          this.targetsFailedAt = null;
          this.targetFlags = false;
          this.probeEpoch += 1;
          return;
        }
        // Capable with the flags: the mark stands; positional until the TTL (D4 row 1).
      })
      .catch(() => {});
  }

  /** m4: N3 fires on the CT recall surface only, never get_wiki_entry. */
  isCtRecallResult(result: unknown): boolean {
    return parseEnvelope(result) !== null;
  }

  /** Fact ids carried by a recall envelope (empty on malformed). */
  envelopeFactIds(result: unknown): string[] {
    const parsed = parseEnvelope(result);
    if (parsed === null) return [];
    const ids: string[] = [];
    for (const entry of parsed.inner.wiki_entries) {
      const id = (entry as { id?: unknown } | null)?.id;
      if (isValidId(id) && !ids.includes(id)) ids.push(id);
    }
    return ids;
  }

  /**
   * Reference dedup (ct_tool_dedup.transform_tool_result): stub repeated
   * wiki entries down to one-line stubs (option A), then append a
   * `ct-fact:<id>` trailer line for every NEW id — envelope JSON first,
   * one trailer line per new id after it, exactly as the reference writes
   * `outer['result'] = json.dumps(inner) + trailer`. The persisted tool
   * result then carries the markers the next ledger scan picks up. Other
   * outer keys (`structuredContent`, ...) pass through verbatim; the
   * returned object replaces the result's `value` and its content blocks
   * are rebuilt by the caller (postExecute).
   */
  rewriteEnvelopeStub(result: unknown, repeats: string[], newIds: string[]): unknown {
    const parsed = parseEnvelope(result);
    if (parsed === null) return result;
    const stubs = new Set(repeats);
    parsed.inner.wiki_entries = parsed.inner.wiki_entries.map((entry) => {
      const id = (entry as { id?: unknown } | null)?.id;
      return isValidId(id) && stubs.has(id) ? stubEntry(id) : entry;
    });
    const trailer = newIds.map((id) => `\n${marker(id)}`).join('');
    return { ...parsed.outer, result: JSON.stringify(parsed.inner) + trailer };
  }

  /**
   * n3 (the core calls this on a spawn-class outcome): drop the capability
   * latch, the probe cache and discovery's accepted path, so a ct that moved
   * mid-process is found again (OpenCode parity).
   */
  resetDiscoveryAndProbeCaches(): void {
    this.capabilityAbsent = false;
    this.probedPath = null;
    this.targetFlags = false;
    // The mark goes WITH the caches (rung-3 MINOR fold, spec D3/D6): a reset
    // must not leave a mark whose stale probe answer survives the drop. The
    // next call's path/probe logic re-derives state either way; this makes
    // the contract explicit instead of incidental, matching OpenCode/OpenClaw.
    this.targetsFailedAt = null;
    // Every reset bumps the drop counter (T3 MINOR 2 fold, spec D6): a probe
    // in flight across this reset captured the old value and writes nothing
    // when it lands, so the reset's "retry next turn" (n3) is never undone —
    // including its capabilityAbsent = false.
    this.probeEpoch += 1;
    try {
      this.invalidateDiscovery();
    } catch {
      /* fail quietly */
    }
  }

  wisdomMatchAbsent(): boolean {
    return this.capabilityAbsent;
  }

  /**
   * N2 delivery: the BLOCK text is returned to index.ts (which builds the
   * pre-step message); here we only record the memo's delivered ids so the
   * ledger can find them even if the host never persisted our message
   * (fail-open bookkeeping — the session-log scan stays authoritative).
   */
  deliver(_session: SessionRef, _block: string): void {
    // No host-side write: the N2 channel is the returned block itself.
  }

  noteDelivered(session: SessionRef, ids: string[]): void {
    const rec = this.bootstrapMemo[session.id];
    if (rec) {
      for (const id of ids) if (!rec.ids.includes(id)) rec.ids.push(id);
    }
  }
}

// ─────────────────────────────────────────────────────────────────────────
// N1 / N3 entry points for index.ts (thin wrappers around the core so the
// adapter + Breaker pairing lives in one place).
// ─────────────────────────────────────────────────────────────────────────

export { coreOnUserTurn as runUserTurn, coreOnToolResult as runToolResult };
