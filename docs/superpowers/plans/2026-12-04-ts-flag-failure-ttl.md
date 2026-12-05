# TS-hosts flag-failure TTL marker (#117) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Bring the shipped #108 "flags failed" mark to the DeepSeek, OpenCode, and OpenClaw adapters, so a flag-form failure costs one failed call per hour instead of looping until the breaker opens.

**Architecture:** One frozen constant and two pure clock helpers land in the shared core (`packages/ct-wisdom-core`). Each adapter gains a `targetsFailedAt` mark, a stale-write-guarded settle probe fired without awaiting, and an expiry drop that re-probes. DeepSeek's failure handler is narrowed to the flag form. No persistence; no new dependency.

**Tech Stack:** TypeScript (ESM, `tsc`), Vitest 4, pnpm workspace.

**Spec:** `docs/superpowers/specs/2026-12-04-ts-flag-failure-ttl-design.md` (Status: Reviewed — the plan argues from the spec; executors read both).

## Global Constraints

- `TARGETS_FAIL_TTL_MS = 3_600_000`, frozen, in `packages/ct-wisdom-core/src/constants.ts` beside `BREAKER_PAUSE_MS` (spec D1).
- The mark means "send the positional form". It never claims `ct` lost the flags (spec D7).
- Settle probe: `ct wisdom match --help`, `timeoutMs: 3000`, fired without awaiting, stale-write guarded, `.catch(() => {})` on the detached promise (spec D3; owner folds 1-2).
- `markExpired(mark, now)` is `mark !== null && !isMarkFresh(mark, now)` — a future-dated mark is expired, never wedged (spec D1, owner fold 1).
- Positional-form failures never touch target state (spec D7; DeepSeek fix).
- No persistence; the mark lives in process memory (spec D2).
- No new runtime dependency; no new config surface.
- Prose in code comments follows the repo register; the spec governs semantics.
- Commit message convention: `feat(#117): ...`, `test(#117): ...`, `chore(release): ...` (matches repo history).
- Version bumps are minor, one per port, in Task 6 only: DeepSeek 0.10.0 → 0.11.0, OpenCode 0.8.0 → 0.9.0, OpenClaw 0.7.0 → 0.8.0 (read each `package.json` first and confirm; the file is the truth).

---

### Task 0: Step 0 — citation re-verification and tooling spike

No code. Run before any implementation, per the spec's evidence discipline.

**Files:** none (read-only).

**Interfaces:**
- Consumes: the spec's `[V]` citations.
- Produces: a go/no-go for every citation; the fake-timers mode the tests use.

- [x] **Step 1: Re-verify the spec citations on disk**

Run from the repo root, on branch `spec/117-ts-flag-failure-ttl`:

```bash
sed -n '381,384p' integrations/deepseek/src/wisdom-live/adapter.ts
sed -n '701,704p' integrations/opencode/src/wisdom-live/adapter.ts
sed -n '448,451p' integrations/openclaw/src/wisdom/adapter.ts
sed -n '200,204p' integrations/deepseek/src/wisdom-live/adapter.ts
sed -n '353,360p' integrations/opencode/src/wisdom-live/adapter.ts
sed -n '224,233p' integrations/openclaw/src/wisdom/adapter.ts
sed -n '330,363p' integrations/deepseek/src/wisdom-live/adapter.ts
sed -n '369,409p' integrations/openclaw/src/wisdom/adapter.ts
grep -n 'BREAKER_PAUSE_MS' packages/ct-wisdom-core/src/constants.ts
grep -n 'export \*' packages/ct-wisdom-core/src/index.ts
```

Expected: each citation shows the reset sites (`timeout_or_exit` handlers), the probe-state fields, the one-shot OpenClaw warm with `.finally(() => { this.warming = null; })`, `BREAKER_PAUSE_MS = 300_000`, and the `export *` list in the core index. If any line has moved, re-read the surrounding block and note the new line numbers in the plan margins.

- [x] **Step 2: Spike the fake-timers mode**

Vitest fake timers must advance `performance.now()`, because the mark reads it. Confirm once in the core package:

```bash
cd packages/ct-wisdom-core && cat > /tmp/perf-spike.test.ts <<'EOF'
import { describe, expect, it, vi } from 'vitest';

describe('spike', () => {
  it('fake timers advance performance.now', () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const before = performance.now();
    vi.advanceTimersByTime(3_600_000);
    expect(performance.now()).toBeGreaterThanOrEqual(before + 3_600_000);
    vi.useRealTimers();
  });
});
EOF
cp /tmp/perf-spike.test.ts tests/perf-spike.test.ts && npx vitest run tests/perf-spike.test.ts; rm tests/perf-spike.test.ts
```

Expected: PASS. If it fails on this vitest version, fall back to `toFake: ['performance', 'Date']`; if that also fails, add an optional `now?: () => number` to each adapter's deps (default `() => performance.now()`) and use injected clocks in tests instead. Record which mode works; Tasks 2-4 assume the fake-timers mode.

- [x] **Step 3: Build the core once** (the ports' `vendor_core.mjs` needs it)

```bash
cd packages/ct-wisdom-core && pnpm install --frozen-lockfile && pnpm run build
```

Expected: exit 0.

---

### Task 1: Core — constant, helpers, exports, unit tests

**Files:**
- Modify: `packages/ct-wisdom-core/src/constants.ts` (after `BREAKER_PAUSE_MS`)
- Create: `packages/ct-wisdom-core/src/targets_fail.ts`
- Modify: `packages/ct-wisdom-core/src/index.ts`
- Test: `packages/ct-wisdom-core/tests/targets_fail.test.ts`

**Interfaces:**
- Consumes: nothing new.
- Produces (all three adapter tasks import these):
  - `TARGETS_FAIL_TTL_MS: number` (from `constants.js`)
  - `isMarkFresh(mark: number | null, now: number): boolean`
  - `markExpired(mark: number | null, now: number): boolean`

- [x] **Step 1: Write the failing test**

Create `packages/ct-wisdom-core/tests/targets_fail.test.ts`:

```ts
import { describe, expect, it } from 'vitest';
import { TARGETS_FAIL_TTL_MS, isMarkFresh, markExpired } from '../src/targets_fail.js';

describe('targets-fail mark clock arithmetic (spec 2026-12-04 D1)', () => {
  const t0 = 1_000_000;

  it('exposes the frozen TTL: one hour', () => {
    expect(TARGETS_FAIL_TTL_MS).toBe(3_600_000);
  });

  it('is fresh at zero age and just inside the TTL', () => {
    expect(isMarkFresh(t0, t0)).toBe(true);
    expect(isMarkFresh(t0, t0 + TARGETS_FAIL_TTL_MS - 1)).toBe(true);
  });

  it('is not fresh at the TTL or beyond', () => {
    expect(isMarkFresh(t0, t0 + TARGETS_FAIL_TTL_MS)).toBe(false);
    expect(isMarkFresh(t0, t0 + TARGETS_FAIL_TTL_MS + 60_000)).toBe(false);
  });

  it('rejects a negative age: a future-dated mark is never fresh (fold 1)', () => {
    expect(isMarkFresh(t0 + 5_000, t0)).toBe(false);
  });

  it('is expired at the TTL', () => {
    expect(markExpired(t0, t0 + TARGETS_FAIL_TTL_MS)).toBe(true);
    expect(markExpired(t0, t0 + TARGETS_FAIL_TTL_MS - 1)).toBe(false);
  });

  it('is expired when future-dated, so a wedged mark cannot survive (fold 1)', () => {
    expect(markExpired(t0 + 5_000, t0)).toBe(true);
  });

  it('a null mark is neither fresh nor expired', () => {
    expect(isMarkFresh(null, t0)).toBe(false);
    expect(markExpired(null, t0)).toBe(false);
  });
});
```

- [x] **Step 2: Run it to verify it fails**

Run: `cd packages/ct-wisdom-core && npx vitest run tests/targets_fail.test.ts`
Expected: FAIL — module `../src/targets_fail.js` does not exist.

- [x] **Step 3: Add the constant to `constants.ts`**

In `packages/ct-wisdom-core/src/constants.ts`, directly after the `BREAKER_PAUSE_MS` declaration, add:

```ts

/** Milliseconds a failed flag form stays off (spec 2026-12-04 D1; parity:
 *  TARGETS_FAIL_TTL = 3600 s, spec 2026-12-01 D1). */
export const TARGETS_FAIL_TTL_MS = 3_600_000;
```

- [x] **Step 4: Create `targets_fail.ts`**

```ts
/**
 * targets_fail.ts — the "flags failed" mark (spec 2026-12-04 D1; parity:
 * TARGETS_FAIL_TTL = 3600 s, spec 2026-12-01 D1). Pure clock arithmetic;
 * the adapters hold the state and read these helpers.
 */
import { TARGETS_FAIL_TTL_MS } from './constants.js';

/**
 * A live mark means "send the positional form". It never claims that `ct`
 * lost the flags (spec 2026-12-04 D7). The `0 <=` lower bound is the
 * clock-skew guard, matching the Python read (ct_wisdom_cc.py:750-753).
 */
export function isMarkFresh(mark: number | null, now: number): boolean {
  return mark !== null && 0 <= now - mark && now - mark < TARGETS_FAIL_TTL_MS;
}

/** Expired: the TTL has passed, or the mark is future-dated (owner fold 1). */
export function markExpired(mark: number | null, now: number): boolean {
  return mark !== null && !isMarkFresh(mark, now);
}
```

- [x] **Step 5: Export the module from the core index**

In `packages/ct-wisdom-core/src/index.ts`, add after the `breaker.js` line:

```ts
export * from './targets_fail.js';
```

- [x] **Step 6: Run the test to verify it passes, then the whole core suite**

Run: `cd packages/ct-wisdom-core && npx vitest run tests/targets_fail.test.ts && npx vitest run && pnpm run build && pnpm run typecheck`
Expected: all PASS; build emits `lib/`.

- [x] **Step 7: Commit**

```bash
git add packages/ct-wisdom-core/src/constants.ts packages/ct-wisdom-core/src/targets_fail.ts packages/ct-wisdom-core/src/index.ts packages/ct-wisdom-core/tests/targets_fail.test.ts
git commit -m "feat(#117): core targets-fail mark constant + clock helpers"
```

---

### Task 2: DeepSeek adapter — mark, flag-form gate, settle probe, expiry

**Files:**
- Modify: `integrations/deepseek/src/wisdom-live/adapter.ts`
- Test: `integrations/deepseek/tests/test_wisdom_live_adapter.ts`

**Interfaces:**
- Consumes: `TARGETS_FAIL_TTL_MS` (only via helpers), `isMarkFresh`, `markExpired` from the core; `hasTargetFlags` already imported (`adapter.ts:31`).
- Produces: private state `targetsFailedAt: number | null`; private method `settleTargetsFailure(path: string, expectedMark: number): void`. No public API change.

Behavior contract (spec D2-D6): a flag-form `timeout_or_exit` sets the mark and `targetFlags = false`, keeps `probedPath`, and fires one settle probe; the settle matrix confirms/replaces/drops the mark under the stale-write guard; an expired mark drops the whole probe answer; a path change clears the mark and re-probes; positional failures touch nothing.

- [x] **Step 1: Write the failing tests**

Append to `integrations/deepseek/tests/test_wisdom_live_adapter.ts` (the file already has `spawnOutcome` and `adapter` helpers):

```ts
// ─── #117: the "flags failed" mark (spec 2026-12-04 D2-D7) ──────────────

const HELP_WITH_FLAGS = [
  'Usage: ct wisdom match [options]',
  '  --path <path>        match facts near a path',
  '  --command <command>  match facts for a command',
  '  --pattern <pattern>  match facts by pattern',
].join('\n');
const HELP_WITHOUT_FLAGS = 'Usage: ct wisdom match [options]\n  -q, --query <query>';
const TARGET = { kind: 'path' as const, root: '/w' };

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
    return spawnOutcome({ code: 1, stdout: '' });
  };
  return { spawns, spawnFn };
}

const flush = async () => {
  await vi.advanceTimersByTimeAsync(1);
};

describe('#117 targets-fail mark (spec 2026-12-04)', () => {
  it('a flag-form failure marks positional: one failed flag call, no re-probe, no retry until the TTL', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const { spawns, spawnFn } = helpScenario(HELP_WITH_FLAGS);
    const { a } = adapter({ spawnFn });

    // Call 1: probe passes with flags, the flag form is sent, it fails.
    const res1 = await a.wisdomMatch('q', 2, [], undefined, TARGET);
    expect(res1.sentFlagForm).toBe(true);
    expect(res1.outcome).toBe('timeout_or_exit');
    await flush(); // the settle probe lands and confirms the mark

    // Call 2: positional under the mark; no re-probe, no flag retry.
    const res2 = await a.wisdomMatch('q', 2, [], undefined, TARGET);
    expect(res2.sentFlagForm).toBe(false);
    expect(res2.outcome).toBe('ok');
    const helpsAfterMark = spawns.filter((s) => s[2] === '--help').length;
    expect(helpsAfterMark).toBe(2); // initial probe + settle probe, then quiet

    // Calls under a fresh mark spawn nothing new at all.
    await a.wisdomMatch('q', 2, [], undefined, TARGET);
    expect(spawns.length).toBe(3); // probe + match(fail) + settle; call 2/3 matched positionally
  });

  it('an expired mark drops the whole probe answer and re-probes', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const { spawns, spawnFn } = helpScenario(HELP_WITH_FLAGS);
    const { a } = adapter({ spawnFn });
    await a.wisdomMatch('q', 2, [], undefined, TARGET);
    await flush();

    await vi.advanceTimersByTimeAsync(3_600_000); // the TTL passes
    const res = await a.wisdomMatch('q', 2, [], undefined, TARGET);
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
    expect((await a.wisdomMatch('q', 2, [], undefined, TARGET)).sentFlagForm).toBe(true);
    await flush();

    const res = await a.wisdomMatch('q', 2, [], undefined, TARGET);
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
    expect((await a.wisdomMatch('q', 2, [], undefined, TARGET)).sentFlagForm).toBe(true);
    await flush();
    expect(a.wisdomMatchAbsent()).toBe(true);
    expect((await a.wisdomMatch('q', 2, [], undefined, TARGET)).sentFlagForm).toBe(false);
  });

  it('a settle that cannot answer forgets the probe state: the next call re-probes', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const { spawns, spawnFn } = helpScenario(HELP_WITH_FLAGS, [
      spawnOutcome({ stdout: HELP_WITH_FLAGS }),
      spawnOutcome({ spawnError: true, stdout: '' }),
    ]);
    const { a } = adapter({ spawnFn });
    await a.wisdomMatch('q', 2, [], undefined, TARGET);
    await flush();
    await a.wisdomMatch('q', 2, [], undefined, TARGET); // re-probes, flags again, fails again
    await flush();
    expect(spawns.filter((s) => s[2] === '--help').length).toBe(3); // re-probe happened
  });

  it('a positional-form failure does not reset the probe state (regression: adapter.ts:381-384)', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const { spawns, spawnFn } = helpScenario(HELP_WITH_FLAGS);
    const { a } = adapter({ spawnFn });
    // First call: flag form fails (mark set, settle confirms).
    await a.wisdomMatch('q', 2, [], undefined, TARGET);
    await flush();
    const helpsBefore = spawns.filter((s) => s[2] === '--help').length;
    // Later positional failures must not clear the mark or re-probe.
    for (let i = 0; i < 3; i += 1) {
      const res = await a.wisdomMatch('q', 2, [], undefined, TARGET);
      expect(res.sentFlagForm).toBe(false);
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
    await a.wisdomMatch('q', 2, [], undefined, TARGET); // flag form fails; settle in flight
    await vi.advanceTimersByTimeAsync(3_600_000); // TTL passes
    const res2 = await a.wisdomMatch('q', 2, [], undefined, TARGET); // re-probe: no flags
    expect(res2.sentFlagForm).toBe(false);
    release(spawnOutcome({ stdout: HELP_WITH_FLAGS })); // the stale settle lands
    await flush();
    const res3 = await a.wisdomMatch('q', 2, [], undefined, TARGET);
    expect(res3.sentFlagForm).toBe(false); // the stale settle wrote nothing
  });

  it('a throwing settle probe stays silent (fold 2: no unhandled rejection)', async () => {
    vi.useFakeTimers({ toFake: ['performance'] });
    const { spawns, spawnFn } = helpScenario(HELP_WITH_FLAGS, [
      spawnOutcome({ stdout: HELP_WITH_FLAGS }),
      Promise.reject(new Error('spawn exploded')),
    ]);
    const { a } = adapter({ spawnFn });
    await a.wisdomMatch('q', 2, [], undefined, TARGET);
    await flush(); // the rejection is swallowed
    expect((await a.wisdomMatch('q', 2, [], undefined, TARGET)).sentFlagForm).toBe(false);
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
    await a.wisdomMatch('q', 2, [], undefined, TARGET);
    await flush();
    const helpsBefore = spawns.filter((s) => s[2] === '--help').length;
    path = '/opt/ct'; // the binary moves
    await flush();
    const res = await a.wisdomMatch('q', 2, [], undefined, TARGET);
    expect(spawns.filter((s) => s[2] === '--help').length).toBeGreaterThan(helpsBefore); // re-probed the new path
    void res;
  });
});
```

Note before writing: `vi` must be imported from `vitest` in the test file (extend the existing `import { describe, it, expect } from 'vitest'` with `vi`). If the file imports it already, keep one import.

- [x] **Step 2: Run the suite to verify the new tests fail**

Run: `cd integrations/deepseek && npx vitest run tests/test_wisdom_live_adapter.ts`
Expected: FAIL — `sentFlagForm` is still `true` on the second call (the loop), no settle spawns, `spawns` counts differ.

- [x] **Step 3: Add the mark field and expiry drop in `adapter.ts`**

Extend the core import at `adapter.ts:31-40` with `isMarkFresh` and `markExpired`. Add the field after `targetFlags` (`adapter.ts:203`):

```ts
  /** Timestamp (performance.now) of the last confirmed flag-form failure, or null (spec 2026-12-04 D2). */
  private targetsFailedAt: number | null = null;
```

At the top of `wisdomMatch`, after `capabilityAbsent` short-circuit and after `path` resolves, before the `if (this.probedPath !== path)` branch (`adapter.ts:330`), insert:

```ts
    if (markExpired(this.targetsFailedAt, performance.now())) {
      // The mark expired (or is future-dated): drop the whole probe answer
      // so this same call re-probes (spec 2026-12-04 D5).
      this.targetsFailedAt = null;
      this.probedPath = null;
      this.targetFlags = false;
    }
    if (this.probedPath !== path) {
      // A new ct path: any mark refers to the old binary. Drop it (D6).
      this.targetsFailedAt = null;
```

(keep the rest of the existing branch body as-is).

- [x] **Step 4: Replace the failure handler (`adapter.ts:373-384`)**

Keep the existing rationale comments (downgrade latch, core-cancel guard) and replace the reset block:

```ts
    if (res.sentFlagForm && res.outcome === 'timeout_or_exit' && !signal?.aborted) {
      // A confirmed flag-form exit: mark positional for TARGETS_FAIL_TTL_MS
      // (spec 2026-12-04 D3; parity: mark_targets_failed, spec 2026-12-01 D1).
      // The mark holds the probe answer: no re-probe, no flag retry until TTL.
      this.targetsFailedAt = performance.now();
      this.targetFlags = false;
      this.settleTargetsFailure(path, this.targetsFailedAt);
    }
    return res;
```

- [x] **Step 5: Add the settle method**

Add after `wisdomMatch`:

```ts
  /**
   * One settle probe after a failed flag form (spec 2026-12-04 D3/D4; parity:
   * settle_flag_exit, spec 2026-12-01 D1). Fired without awaiting; the
   * write-back no-ops when the mark or the path has moved (owner fold 2);
   * a rejection is swallowed (`.catch`), so the host never sees one.
   */
  private settleTargetsFailure(path: string, expectedMark: number): void {
    void this.spawnFn({ command: path, args: ['wisdom', 'match', '--help'], timeoutMs: 3000 })
      .then((probe) => {
        if (this.targetsFailedAt !== expectedMark || this.probedPath !== path) return;
        if (probe.spawnError || probe.timedOut || probe.aborted === true) {
          // No answer: forget the whole probe answer (today's rule; D4 row 4).
          this.targetsFailedAt = null;
          this.probedPath = null;
          this.targetFlags = false;
          return;
        }
        if (probe.code !== 0) {
          // Deterministic absence: latch OFF, no mark (D4 row 3).
          this.targetsFailedAt = null;
          this.probedPath = null;
          this.targetFlags = false;
          this.capabilityAbsent = true;
          return;
        }
        if (!hasTargetFlags(probe.stdout)) {
          // Capable without the flags: the downgrade is stored, no mark (D4 row 2).
          this.targetsFailedAt = null;
          this.targetFlags = false;
          return;
        }
        // Capable with the flags: the mark stands; positional until the TTL (D4 row 1).
      })
      .catch(() => {});
  }
```

- [x] **Step 6: Run the suite to verify it passes**

Run: `cd integrations/deepseek && npx vitest run tests/test_wisdom_live_adapter.ts && npx vitest run && npx tsc --noEmit`
Expected: all PASS, including every pre-existing test.

- [x] **Step 7: Commit**

```bash
git add integrations/deepseek/src/wisdom-live/adapter.ts integrations/deepseek/tests/test_wisdom_live_adapter.ts
git commit -m "feat(#117): deepseek flag-form failure mark + settle probe"
```

---

### Task 3: OpenCode adapter — the same mark on its fields

**Files:**
- Modify: `integrations/opencode/src/wisdom-live/adapter.ts`
- Test: `integrations/opencode/tests/test_wisdom_live_adapter.ts`

**Interfaces:**
- Consumes: `isMarkFresh`, `markExpired` from the core; `hasTargetFlags` already imported (`adapter.ts:43`).
- Produces: private state `targetsFailedAt: number | null`; private method `settleTargetsFailure(path: string, expectedMark: number): void`. `resetDiscoveryAndProbeCaches()` also clears the mark.

- [x] **Step 1: Write the failing tests**

The OpenCode suite's helpers differ (`out`, `make` instead of `spawnOutcome`, `adapter`). Append a block that mirrors the DeepSeek tests, with the helper names substituted and the adapter constructor args the OpenCode way:

```ts
// ─── #117: the "flags failed" mark (spec 2026-12-04 D2-D7) ──────────────

const HELP_WITH_FLAGS = [
  'Usage: ct wisdom match [options]',
  '  --path <path>        match facts near a path',
  '  --command <command>  match facts for a command',
  '  --pattern <pattern>  match facts by pattern',
].join('\n');
const HELP_WITHOUT_FLAGS = 'Usage: ct wisdom match [options]\n  -q, --query <query>';
const TARGET = { kind: 'path' as const, root: '/w' };

const flush = async () => {
  await vi.advanceTimersByTimeAsync(1);
};

function helpAdapter(spawns: string[][], helpAnswers: Array<Promise<SpawnOutcome> | SpawnOutcome>, adapterOver: Partial<AdapterDeps> = {}) {
  let n = 0;
  const spawnFn: SpawnFn = async (spec) => {
    spawns.push(spec.args);
    if (spec.args.includes('--help')) {
      const canned = helpAnswers[n];
      n += 1;
      if (canned instanceof Promise) return canned;
      if (canned) return canned;
      return Promise.resolve(out({ stdout: HELP_WITH_FLAGS }));
    }
    return Promise.resolve(out({ code: 1, stdout: '' }));
  };
  return make({ ...adapterOver, spawnFn });
}
```

Then the same eight behaviors as Task 2 Step 1, with `out(...)` for outcomes and `make(...)` for the adapter (loop-and-TTL, expiry re-probe, downgrade settle, absence settle, forget settle, positional-failure regression against `adapter.ts:701-704`, stale-settle race, throwing settle). Plus one OpenCode-specific regression:

```ts
it('resetDiscoveryAndProbeCaches clears the mark (n3 retry-next-turn)', async () => {
  vi.useFakeTimers({ toFake: ['performance'] });
  const spawns: string[][] = [];
  const { a } = helpAdapter(spawns, []);
  await a.wisdomMatch('q', 2, [], undefined, TARGET);
  await flush();
  a.resetDiscoveryAndProbeCaches();
  const res = await a.wisdomMatch('q', 2, [], undefined, TARGET);
  expect(res.sentFlagForm).toBe(true); // a clean slate re-probes and flags again
});
```

- [x] **Step 2: Run to verify the new tests fail**

Run: `cd integrations/opencode && npx vitest run tests/test_wisdom_live_adapter.ts`
Expected: FAIL on the loop test (sentFlagForm stays true) and on the reset test (state kept).

- [x] **Step 3: Implement**

Extend the core import (`adapter.ts:43-53`) with `isMarkFresh`, `markExpired`. Add after `targetFlags` (`adapter.ts:359`):

```ts
  /** Timestamp (performance.now) of the last confirmed flag-form failure, or null (spec 2026-12-04 D2). */
  private targetsFailedAt: number | null = null;
```

In `wisdomMatch`, insert the expiry drop before the probe branch at `adapter.ts:661`, and clear the mark at the top of the `probedPath !== path` branch (same shape as Task 2 Step 3).

Replace the handler at `adapter.ts:701-704`:

```ts
    if (res.sentFlagForm && res.outcome === 'timeout_or_exit' && !signal?.aborted) {
      // A confirmed flag-form exit: mark positional for TARGETS_FAIL_TTL_MS
      // (spec 2026-12-04 D3). The mark holds the probe answer.
      this.targetsFailedAt = performance.now();
      this.targetFlags = false;
      this.settleTargetsFailure(path, this.targetsFailedAt);
    }
```

Add `this.targetsFailedAt = null;` to `resetDiscoveryAndProbeCaches()` (`adapter.ts:709-714`) beside the `probedPath = null` line.

Add `settleTargetsFailure` — the identical method body from Task 2 Step 5 (OpenCode's spawn access is `this.spawnFn`, the absence latch is `capabilityAbsent`).

- [x] **Step 4: Run to verify green**

Run: `cd integrations/opencode && npx vitest run && npx tsc --noEmit`
Expected: all PASS, including pre-existing suites.

- [x] **Step 5: Commit**

```bash
git add integrations/opencode/src/wisdom-live/adapter.ts integrations/opencode/tests/test_wisdom_live_adapter.ts
git commit -m "feat(#117): opencode flag-form failure mark + settle probe"
```

---

### Task 4: OpenClaw adapter — mark on the tri-state design

**Files:**
- Modify: `integrations/openclaw/src/wisdom/adapter.ts`
- Test: `integrations/openclaw/tests/test_adapter.ts`

**Interfaces:**
- Consumes: `isMarkFresh`, `markExpired` from the core; `hasTargetFlags` already imported (`adapter.ts:31`).
- Produces: private state `targetsFailedAt: number | null`; private method `settleTargetsFailure(path: string, expectedMark: number): void`; a stale-write guard inside `probe()`.

Behavior contract: the handler keeps `capable = true` (the mark holds the probe answer), sets `targetFlags = false` plus the mark, and fires the settle probe; `probe()` discards its write when a mark moved over it; expiry (or the D4 forget rows) nulls `capable`, and `ready()` re-probes because `warming` is already null after its `finally`.

- [x] **Step 1: Write the failing tests**

Append to `integrations/openclaw/tests/test_adapter.ts` (helpers: `ok`, `adapterWith`, `noSpawn`). The OpenClaw adapter resolves `ct` through an injected `CtLocator`, so the spawn stub drives both probe and match:

```ts
// ─── #117: the "flags failed" mark (spec 2026-12-04 D2-D7) ──────────────

const HELP_WITH_FLAGS = [
  'Usage: ct wisdom match [options]',
  '  --path <path>        match facts near a path',
  '  --command <command>  match facts for a command',
  '  --pattern <pattern>  match facts by pattern',
].join('\n');
const HELP_WITHOUT_FLAGS = 'Usage: ct wisdom match [options]\n  -q, --query <query>';
const TARGET = { kind: 'path' as const, root: '/w' };

const flush = async () => {
  await vi.advanceTimersByTimeAsync(1);
};

function helpAdapterWith(
  helpAnswers: Array<Promise<SpawnOutcome> | SpawnOutcome>,
): ReturnType<typeof adapterWith> {
  let n = 0;
  const fn: SpawnFn = async (spec) => {
    if (spec.args.includes('--help')) {
      const canned = helpAnswers[n];
      n += 1;
      if (canned instanceof Promise) return canned;
      if (canned) return canned;
      return ok(HELP_WITH_FLAGS);
    }
    return { code: 1, stdout: '', stderr: '', spawnError: false, timedOut: false };
  };
  return adapterWith(fn);
}
```

Then the behaviors, asserted through OpenClaw's public surface (`wisdomMatch`, `capabilityKnown`, `wisdomMatchAbsent`): loop-and-TTL (flag form once, positional under the mark, quiet spawns), expiry re-probe, downgrade settle, absence settle, forget settle, stale-settle race (same deferred-promise shape as Task 2), throwing settle, and the fold-3 pair:

```ts
it('after an expiry drop, ready() re-probes: no stale memoized warm (fold 3)', async () => {
  vi.useFakeTimers({ toFake: ['performance'] });
  let helpCalls = 0;
  const fn: SpawnFn = async (spec) => {
    if (spec.args.includes('--help')) {
      helpCalls += 1;
      return ok(HELP_WITH_FLAGS);
    }
    return { code: 1, stdout: '', stderr: '', spawnError: false, timedOut: false };
  };
  const a = adapterWith(fn);
  await a.ready();
  expect(helpCalls).toBe(1);
  await a.wisdomMatch('q', 2, [], undefined, TARGET); // flag form fails; settle lands (helpCalls 2)
  await flush();
  await vi.advanceTimersByTimeAsync(3_600_000); // expiry: capable nulled on the next call
  await a.ready();
  expect(helpCalls).toBe(3); // re-probed after the drop (1 initial + 1 settle + 1 re-probe)
});

it('a probe launched before a mark discards its write when it lands (fold 3 guard)', async () => {
  vi.useFakeTimers({ toFake: ['performance'] });
  let releaseProbe!: (o: SpawnOutcome) => void;
  const gated = new Promise<SpawnOutcome>((r) => {
    releaseProbe = r;
  });
  let n = 0;
  const fn: SpawnFn = async (spec) => {
    if (spec.args.includes('--help')) {
      n += 1;
      if (n === 1) return gated; // the warm's probe: held in flight
      return ok(HELP_WITH_FLAGS);
    }
    return { code: 1, stdout: '', stderr: '', spawnError: false, timedOut: false };
  };
  const a = adapterWith(fn);
  const warming = a.ready(); // probe #1 in flight
  // The match path fails a flag-form call and marks while the probe runs.
  void a.wisdomMatch('q', 2, [], undefined, TARGET);
  await flush();
  releaseProbe(ok(HELP_WITH_FLAGS));
  await warming;
  await flush();
  expect(a.capabilityKnown()).toBe(true);
  const res = await a.wisdomMatch('q', 2, [], undefined, TARGET);
  expect(res.sentFlagForm).toBe(false); // the mark survived the landing probe
});
```

(If `ready()`'s returned promise or `capabilityKnown()` mismatches the actual file, read the exact signatures at `adapter.ts:369-387` before writing — Task 0 Step 1 re-verifies them.)

- [x] **Step 2: Run to verify the new tests fail**

Run: `cd integrations/openclaw && npx vitest run tests/test_adapter.ts`
Expected: FAIL — today's handler nulls `capable` (no mark), so the second call re-probes and retries the flag form.

- [x] **Step 3: Implement**

Extend the core import (`adapter.ts:31-44`) with `isMarkFresh`, `markExpired`. Add after `targetFlags` (`adapter.ts:229`):

```ts
  /** Timestamp (performance.now) of the last confirmed flag-form failure, or null (spec 2026-12-04 D2). */
  private targetsFailedAt: number | null = null;
```

In `wisdomMatch` (`adapter.ts:411`), insert the expiry drop as the first statement (before the `capable === false` short-circuit at `:412`):

```ts
    if (markExpired(this.targetsFailedAt, performance.now())) {
      // Expired (or future-dated): drop the whole probe answer; ready() re-probes (D5, D6).
      this.targetsFailedAt = null;
      this.capable = null;
      this.targetFlags = null;
    }
```

Replace the handler at `adapter.ts:448-451` (keep the surrounding rationale comments — cancel guard, `cwd_gone`):

```ts
    if (res.sentFlagForm && res.outcome === 'timeout_or_exit' && !signal?.aborted) {
      // A confirmed flag-form exit: mark positional for TARGETS_FAIL_TTL_MS
      // (spec 2026-12-04 D3). The mark holds the probe answer: capable stays.
      this.targetsFailedAt = performance.now();
      this.targetFlags = false;
      this.settleTargetsFailure(path, this.targetsFailedAt);
    }
```

Add the stale-write guard to `probe()` — capture before the spawn, check before the writes (`adapter.ts:392-409`):

```ts
  private async probe(path: string, signal?: AbortSignal): Promise<MatchOutcome | null> {
    if (this.capable !== null) return null;
    const expectedMark = this.targetsFailedAt;
    const probe = await this.deps.spawnFn({
      command: path,
      args: ['wisdom', 'match', '--help'],
      timeoutMs: 3000,
      ...(signal ? { signal } : {}),
    });
    if (signal?.aborted) return 'spawn'; // abandoned: decide nothing
    if (probe.spawnError || probe.timedOut) return 'spawn';
    // A mark set while this probe ran owns the state; discard this answer
    // (spec 2026-12-04 D6, owner fold 3).
    if (this.targetsFailedAt !== expectedMark) return null;
    this.capable = probe.code === 0;
    this.targetFlags = probe.code === 0 && hasTargetFlags(probe.stdout);
    return null;
  }
```

Add the settle method (OpenClaw accesses spawns as `this.deps.spawnFn`; the absence latch is `capable = false`):

```ts
  /**
   * One settle probe after a failed flag form (spec 2026-12-04 D3/D4). Fired
   * without awaiting; the write-back no-ops when the mark has moved (owner
   * fold 2); a rejection is swallowed.
   */
  private settleTargetsFailure(path: string, expectedMark: number): void {
    void this.deps.spawnFn({ command: path, args: ['wisdom', 'match', '--help'], timeoutMs: 3000 })
      .then((probe) => {
        if (this.targetsFailedAt !== expectedMark) return;
        if (probe.spawnError || probe.timedOut || probe.aborted === true) {
          // No answer: forget the whole probe answer (D4 row 4).
          this.targetsFailedAt = null;
          this.capable = null;
          this.targetFlags = null;
          return;
        }
        if (probe.code !== 0) {
          // Deterministic absence: latch OFF, no mark (D4 row 3).
          this.targetsFailedAt = null;
          this.capable = false;
          this.targetFlags = null;
          return;
        }
        if (!hasTargetFlags(probe.stdout)) {
          // Capable without the flags: the downgrade is stored, no mark (D4 row 2).
          this.targetsFailedAt = null;
          this.targetFlags = false;
          return;
        }
        // Capable with the flags: the mark stands; positional until the TTL (D4 row 1).
      })
      .catch(() => {});
  }
```

- [x] **Step 4: Run to verify green**

Run: `cd integrations/openclaw && npx vitest run && npx tsc --noEmit`
Expected: all PASS, including pre-existing suites.

- [x] **Step 5: Commit**

```bash
git add integrations/openclaw/src/wisdom/adapter.ts integrations/openclaw/tests/test_adapter.ts
git commit -m "feat(#117): openclaw flag-form failure mark + settle probe"
```

---

### Task 5: Full verification pass

**Files:** none (verification only).

**Interfaces:**
- Consumes: Tasks 1-4.
- Produces: receipts for the plan checkboxes and the PR body.

- [x] **Step 1: Run every affected suite**

```bash
cd packages/ct-wisdom-core && npx vitest run && cd ../../integrations/deepseek && npx vitest run && cd ../opencode && npx vitest run && cd ../openclaw && npx vitest run
```

Expected: all green.

- [x] **Step 2: Typecheck all four packages**

```bash
cd packages/ct-wisdom-core && npx tsc --noEmit && cd ../../integrations/deepseek && npx tsc --noEmit && cd ../opencode && npx tsc --noEmit && cd ../openclaw && npx tsc --noEmit
```

Expected: exit 0 everywhere.

- [x] **Step 3: Walk the #117 loop by hand and record the receipt**

From the green runs, write into the PR body: the failing-call count under a fresh mark (must be 1 per hour), the `--help` count per mark (must be 1 settle), and the OpenClaw fold-3 receipts (no stale warm; landing probe discards).

- [x] **Step 4: Tick the plan checkboxes** for Tasks 0-4 with the run receipts, and commit:

```bash
git add docs/superpowers/plans/2026-12-04-ts-flag-failure-ttl.md
git commit -m "docs(plan): #117 — tick Tasks 0-5 with verification receipts"
```

---


**Task 5 receipts (2026-12-04):** Stability bar: openclaw full suite 5/5 green (`/tmp/bar-openclaw-{1..5}.log`) + `tests/test_adapter.ts` alone 3/3 green; loadavg ~10-17 throughout, no orphan vitest. Suites: core 2 known pre-existing fails (activity.test.ts), deepseek 4 known pre-existing + `test_wisdom_live_exactly_once` 5000ms timeout (fails identically at pre-lane base 3f3b644 — pre-existing, not a regression; `/tmp/verify-deepseek-exactlyonce-{iso,base}.log`), opencode known pre-existing + one `test_ct_doctor --json` flake (green in isolation at HEAD, lane touches neither file; `/tmp/verify-opencode-doctor-iso.log`), openclaw green. Typecheck: `npx tsc --noEmit` exit 0 in all four packages.

### Task 6: Changelogs, version bumps, docs

**Files:**
- Modify: `integrations/deepseek/CHANGELOG.md`, `integrations/deepseek/package.json`
- Modify: `integrations/opencode/CHANGELOG.md`, `integrations/opencode/package.json`
- Modify: `integrations/openclaw/CHANGELOG.md`, `integrations/openclaw/package.json`
- Check: `README.md` (the version table — update the three rows if the table lists versions)

**Interfaces:**
- Consumes: Tasks 1-4 merged into the branch.
- Produces: three release-ready minor bumps.

- [ ] **Step 1: Read the current versions and confirm the minor bump targets**

```bash
grep '"version"' integrations/deepseek/package.json integrations/opencode/package.json integrations/openclaw/package.json
```

Expected: 0.10.0 / 0.8.0 / 0.7.0 (the #98 releases). If any differs, the file is the truth: bump the minor of what is there.

- [ ] **Step 2: Bump each version and add a changelog entry**

Each changelog gets, at the top of its entries, one entry in the file's established style:

```markdown
- Added: a flag-form `timeout_or_exit` records a "flags failed" mark: the
  adapter sends the positional form for one hour, one `ct wisdom match
  --help` settle probe decides the stored answer, and the breaker no longer
  opens from this cause alone (#117).
```

Adjust wording per changelog voice; keep one entry per port.

- [ ] **Step 3: Update the README table** if it lists per-port versions (the #98 lane maintained it).

- [ ] **Step 4: Run the three port suites once more** (bumps touch `package.json`, which vitest config or install scripts may read).

```bash
cd integrations/deepseek && npx vitest run && cd ../opencode && npx vitest run && cd ../openclaw && npx vitest run
```

Expected: all green.

- [ ] **Step 5: Commit**

```bash
git add integrations/deepseek integrations/opencode integrations/openclaw README.md
git commit -m "chore(release): three minor bumps for the targets-fail mark (#117)"
```

- [ ] **Step 6: Post-merge (owner merges per flow). Cut the three annotated tags one at a time at the merge commit and verify each release run** (`deepseek-v0.11.0`, `opencode-v0.9.0`, `openclaw-v0.8.0`), each verified by its 2-asset set + fresh-download `sha256sum -c` per the tag-release lifecycle.

---

## Self-Review

- **Spec coverage:** D1 constant + helpers (Task 1), D2 fields (Tasks 2-4 Step 3), D3 handler + settle + guard (Tasks 2-4), D4 matrix (settle method, tested per row), D5 expiry read (Tasks 2-4 expiry drops + tests), D6 path change (Task 2 test; probe guard Task 4), D7 strictness (positional-regression tests, absent-latch tests), D8 releases (Task 6). All spec sections have tasks; the core-bundling confirmation needs no code (existing build ships it — verified in the spec).
- **Placeholder scan:** no TBDs; every code step carries its code.
- **Type consistency:** `settleTargetsFailure(path: string, expectedMark: number)` matches across Tasks 2-4; `isMarkFresh`/`markExpired` signatures match Task 1; `TARGETS_FAIL_TTL_MS` used only inside the core module.
