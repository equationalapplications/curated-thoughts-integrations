/**
 * match.ts — the `ct wisdom match` subprocess contract.
 *
 * Ports the Hermes `ct_wisdom.match_wisdom` boundary: the plugin never
 * scores, ranks, or thresholds; CT stays read-only behind this single CLI
 * call (CT >= 3.3.0). The adapter for each host binds this to its own spawn
 * primitive; the core owns argument construction, the 3 s budget, and the
 * outcome classification (timeout_or_exit vs spawn) that drives the breaker
 * vs the discovery-cache reset.
 */

import { TIMEOUT_MS } from './constants.js';
import { isDir, isFile, rootCwdOk } from './root_cwd.js';
import type { MatchOutcome, TargetKind, WisdomMatchResult } from './types.js';

export interface SpawnLike {
  /** The CT entry point to execute (absolute ct path from discovery). */
  command: string;
  args: string[];
  timeoutMs: number;
  /**
   * Optional: abort kills the child (process tree). Bindings that ignore it
   * still end at `timeoutMs`.
   */
  signal?: AbortSignal;
  /**
   * Optional: the working directory for the child. Set only for a `--path`
   * call whose root passed the safety check (spec §6.2); absent → the
   * binding's home fallback. Never a relative or non-existent path.
   */
  cwd?: string;
}

export interface SpawnOutcome {
  /** Exit code; null on timeout or spawn error. */
  code: number | null;
  stdout: string;
  stderr: string;
  /** True when the binary could not be launched at all (ENOENT, EACCES). */
  spawnError: boolean;
  timedOut: boolean;
  /** True when the caller aborted the call (`SpawnLike.signal`) and the child was killed. */
  aborted?: boolean;
  /**
   * True only when the child never started: a sync throw in the binding, or
   * an `'error'` on a pid-less child. Never set on an output overflow (the
   * child ran; the kill came after it started).
   */
  launchError?: boolean;
}

export type SpawnFn = (spec: SpawnLike) => Promise<SpawnOutcome>;

// Re-export for existing consumers — TargetKind is defined in types.ts to keep
// the types.ts ↔ match.ts dependency one-way (no import cycle).
export type { TargetKind };

/** Optional target selection for one match call (spec §6.1/§6.3). */
export interface MatchOpts {
  kind?: TargetKind;
  /** Candidate working directory for `kind: 'path'`; used only when it passes the root safety check. */
  cwd?: string;
  /** The host env, read only for the root safety check (brain path variables). */
  env?: NodeJS.ProcessEnv;
}

/**
 * Build the argv for one `ct wisdom match` call — the shipped CT 3.3.0
 * contract (Hermes parity, ct_wisdom_live.match_wisdom): `--json` makes
 * stdout parseable, ids ride `--exclude=<id>` so they can never be read as
 * positional values, and the query goes LAST after `--` so arbitrary user
 * text can never parse as a flag.
 */
export function matchArgs(
  query: string,
  max: number,
  exclude: string[],
  kind?: TargetKind,
): string[] {
  const args = ['wisdom', 'match', '--json', '--max', String(max)];
  for (const id of exclude) {
    args.push(`--exclude=${id}`);
  }
  if (kind === undefined) {
    // CT 3.3.0 contract: the query rides LAST after `--` so arbitrary user
    // text can never parse as a flag.
    args.push('--', query);
  } else {
    // CT >= 3.8 target form: the value rides `--<kind>=<query>`, which is
    // just as unambiguous as `--` (nothing after `=` parses as a flag) and
    // keeps query text out of the positional slot.
    args.push(`--${kind}=${query}`);
  }
  return args;
}

/**
 * True when the CT help text advertises all three target flags
 * (`--path`, `--command`, `--pattern`). Approximate flag-name matching:
 * it finds each flag wherever it appears in the help text, so a mention
 * in prose counts, but it does respect where the flag name ends — a
 * longer flag that merely starts with one (`--path-prefix`) is not a match.
 */
export function hasTargetFlags(helpStdout: string): boolean {
  return (['path', 'command', 'pattern'] as const).every((flag) =>
    new RegExp(`(?:^|[\\s\\[,])--${flag}(?=[\\s=<\\]]|$)`, 'm').test(helpStdout),
  );
}

/** Classify a spawn outcome per Annex A (`res.failed` / breaker / n3). */
export function classify(outcome: SpawnOutcome): MatchOutcome {
  if (outcome.aborted === true) return 'aborted';
  if (outcome.spawnError) return 'spawn';
  if (outcome.timedOut || outcome.code !== 0) return 'timeout_or_exit';
  return 'ok';
}

/** Parse stdout into entries + corrections; null on malformed output. */
export function parseMatchStdout(stdout: string): WisdomMatchResult | null {
  try {
    const parsed: unknown = JSON.parse(stdout);
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return null;
    }
    const obj = parsed as Record<string, unknown>;
    const entries = Array.isArray(obj.entries) ? obj.entries : [];
    const corrections = Array.isArray(obj.corrections) ? obj.corrections : [];
    const gate = typeof obj.gate === 'string' ? { gate: obj.gate } : {};
    return {
      ...gate,
      entries: entries.filter(
        (e): e is WisdomMatchResult['entries'][number] =>
          e !== null && typeof e === 'object' && typeof (e as { id?: unknown }).id === 'string',
      ),
      corrections: corrections.filter(
        (c): c is WisdomMatchResult['corrections'][number] =>
          c !== null && typeof c === 'object' && typeof (c as { id?: unknown }).id === 'string',
      ),
    };
  } catch {
    return null;
  }
}

/**
 * Full subprocess call: `ct wisdom match` under the 3 s budget. Never
 * throws; outcome classification drives the engine's breaker/n3 handling.
 */
export async function wisdomMatch(
  ctPath: string,
  query: string,
  max: number,
  exclude: string[],
  spawnFn: SpawnFn,
  signal?: AbortSignal,
  opts?: MatchOpts,
): Promise<{ outcome: MatchOutcome; result?: WisdomMatchResult; sentFlagForm: boolean }> {
  // `kind: 'path'` is the only target that spawns in a working directory,
  // and only when the root passes the safety check; everything else (an
  // unsafe root included) downgrades to the exact CT 3.3.0 call: positional
  // query after `--`, cwd = home.
  const kind = opts?.kind;
  let cwd: string | undefined;
  if (kind === 'path' && rootCwdOk(opts?.cwd, ctPath, opts?.env)) {
    cwd = opts?.cwd;
  }
  // Honest report of what argv went out: did the call carry `--<kind>=<text>`?
  // command/pattern always do; path only when the root passed the check —
  // including a root that vanishes before spawn (still spawned with --path=).
  const sentFlagForm = kind !== undefined && (kind !== 'path' || cwd !== undefined);
  const spec: SpawnLike = {
    command: ctPath,
    args: matchArgs(query, max, exclude, kind !== 'path' || cwd !== undefined ? kind : undefined),
    timeoutMs: TIMEOUT_MS,
    ...(signal ? { signal } : {}),
    ...(cwd !== undefined ? { cwd } : {}),
  };
  const raw = await spawnFn(spec);
  let outcome = classify(raw);
  // A launch error against a working directory that has since vanished, with
  // the CT binary itself still present, is a vanished session root, not a
  // broken CT: transient, so the engine neither resets caches nor trips the
  // breaker for it (spec §6.5; runActivityMatch returns it before the 'spawn'
  // branch that resets).
  if (outcome === 'spawn' && raw.launchError === true && cwd !== undefined && !isDir(cwd) && isFile(ctPath)) {
    outcome = 'cwd_gone';
  }
  if (outcome !== 'ok') return { outcome, sentFlagForm };
  const result = parseMatchStdout(raw.stdout);
  if (result === null) return { outcome: 'timeout_or_exit', sentFlagForm };
  return { outcome, result, sentFlagForm };
}
