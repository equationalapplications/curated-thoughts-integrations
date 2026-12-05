# Activity targets: the "flags failed" marker on the three TypeScript hosts (#117) — design

**Date:** 2026-12-04
**Status:** Reviewed (owner rulings OQ-1/OQ-2 and three detail folds signed
2026-12-04 — Discord msg 1578605451157971020: immediate un-awaited settle
probe; #108 transient-match parity cost confirmed; `markExpired` skew fix,
settle-probe stale-write guard, OpenClaw `ready()` re-probe confirmation)
**Branch:** spec/117-ts-flag-failure-ttl
**Priority:** normal
**Issue:** #117 (follow-up from #108, owner ruling Q1 of 2026-12-01)

Evidence marks: `[V]` = read on disk at the branch base `28f5349`
(`origin/main`, PR #123 merged). The plan re-verifies each citation before
code is written.

## Problem

After a flag-form call exits non-zero, each TypeScript adapter forgets its
probe answer, so the next call re-probes:

- DeepSeek resets on **any** match failure, positional or flag form
  (`integrations/deepseek/src/wisdom-live/adapter.ts:381-384` [V]).
- OpenCode resets on a flag-form failure only
  (`integrations/opencode/src/wisdom-live/adapter.ts:701-704` [V]).
- OpenClaw resets on a flag-form failure and nulls the capability latch too
  (`integrations/openclaw/src/wisdom/adapter.ts:448-451` [V]).

The re-probe reads the `--help` output. The flags are still advertised. The
adapter caches `targetFlags = true` and sends the flag form again. It fails
again. In a long-lived process this cycle repeats on every call until the
breaker opens (`BREAKER_FAILS = 3`, `BREAKER_PAUSE_MS = 300_000`,
`packages/ct-wisdom-core/src/constants.ts:30-34` [V]). DeepSeek's reset is
the widest surface: even a positional failure re-opens the cycle.

The Python hosts fixed this in #108 with a check probe and a time-limited
"flags failed" mark (spec `2026-12-01-activity-targets-hardening-design.md`,
D1). Owner ruling Q1 (2026-12-01) scoped the TS hosts out of #108 and
recorded this follow-up. Issue #117 carries it.

## The parity target (spec 2026-12-01 D1, restated)

The TS design mirrors the reference's **in-process memo layer**. Its rules:

1. `TARGETS_FAIL_TTL = 3600` seconds, one value for all hosts.
2. A flag-form exit sets a **provisional mark** and sends no flag form while
   the mark is fresh. (In the TS hosts this means any failed flag-form call —
   non-zero exit, timeout, or unparseable output; deliberate departure from
   the reference's exit-only trigger, acknowledged by the owner — see the D7
   departure note.)
3. One check probe (`ct wisdom match --help`, returncode-gated) settles the
   mark: `(capable, flags)` → keep the mark; `(capable, no flags)` → store
   the downgrade, no mark; `(not capable)` → store the absence, no mark;
   no answer (timeout, spawn failure) → forget the whole probe answer.
4. The mark holds the probe answer. No probe can overwrite it while fresh.
5. An expired mark is dropped with the whole probe answer, and the next
   call re-probes.
6. The mark means "stay positional"; it never claims that `ct` lost the flags.
7. The memo keys on the `ct` path alone. It carries no binary signature; a
   changed path re-probes at once, and a replaced binary at the same path is
   picked up when the mark expires.

## Alignment with INTENT.md

- **Rule 4 (failing quietly beats failing the session).** After this change,
  a persistent flag-form failure costs one failed call and one breaker
  charge per hour. The breaker never opens from this cause alone.
- **Rule 7 (only CT's commands).** The only CT command stays
  `ct wisdom match --help`. All new state lives in process memory.
- **Rule 8 (relevance is CT's job).** No item adds scoring or filtering.
  The mark picks the call form, not which facts to keep.

## Approach

| Item | Change | Hosts |
| --- | --- | --- |
| 1 | `TARGETS_FAIL_TTL_MS` constant and pure mark helpers in the shared core | all three |
| 2 | A `targetsFailedAt` mark, a settle probe, and the answer matrix in the adapter | all three |
| 3 | Gate the failure handler on the flag form; positional failures leave target state alone | DeepSeek |
| 4 | Releases: three minor bumps + changelogs, at ship | all three |

## Design

### D1. Constant and mark helpers (`packages/ct-wisdom-core`)

`packages/ct-wisdom-core/src/constants.ts` gains the constant beside
`BREAKER_PAUSE_MS`, frozen like its siblings:

```ts
/** Milliseconds a failed flag form stays off (spec 2026-12-04 D1;
 *  parity: TARGETS_FAIL_TTL = 3600 s, spec 2026-12-01 D1). */
export const TARGETS_FAIL_TTL_MS = 3_600_000;
```

A new module `packages/ct-wisdom-core/src/targets_fail.ts` holds two pure
helpers, so the clock arithmetic exists once:

```ts
export function isMarkFresh(mark: number | null, now: number): boolean {
  return mark !== null && 0 <= now - mark && now - mark < TARGETS_FAIL_TTL_MS;
}

export function markExpired(mark: number | null, now: number): boolean {
  return mark !== null && !isMarkFresh(mark, now);
}
```

`src/index.ts` re-exports the module. One hour bounds a persistent failure at
one failed call and one charge per hour. It also bounds a transient failure
at one hour of positional matching, which still delivers. `performance.now()`
is the clock; it is monotonic, like the Python memo's `time.monotonic`.
Vitest fake timers control it in tests.

A mark dated in the future (`mark > now`) is never fresh and always expired:
`isMarkFresh` rejects it on the `0 <=` lower bound, and `markExpired` drops
it, so a wedged future mark cannot survive (owner fold 1). A fresh mark
still means positional; an expired or future-dated mark means re-probe.

### D2. The mark field

Each adapter gains `private targetsFailedAt: number | null = null` beside its
probe state:

- DeepSeek: beside `probedPath` and `targetFlags`
  (`integrations/deepseek/src/wisdom-live/adapter.ts:200-203` [V]).
- OpenCode: beside `probedPath` and `targetFlags`
  (`integrations/opencode/src/wisdom-live/adapter.ts:357-359` [V]).
- OpenClaw: beside `capable` and `targetFlags`
  (`integrations/openclaw/src/wisdom/adapter.ts:224-229` [V]).

No mark is persisted anywhere. No TS port has a data-dir contract today, and
the reference's Hermes memo is also memory-only. A process restart clears the
mark; that cost is accepted.

### D3. The flag-form failure handler

All three hosts gate the handler on the flag form. The condition in every
adapter is:

```ts
res.sentFlagForm && res.outcome === 'timeout_or_exit' && !signal?.aborted
```

DeepSeek must add the `res.sentFlagForm` gate it lacks today
(`adapter.ts:381-384` [V]). OpenCode and OpenClaw already gate this way
(`:701-704` and `:448-451` [V]).

On a trigger, the adapter:

1. Sets `targetsFailedAt = performance.now()` (the provisional mark).
2. Sets `targetFlags = false`. It does **not** null `probedPath` (DeepSeek,
   OpenCode) or `capable` (OpenClaw). The mark holds the probe answer; no
   probe overwrites it while fresh.
3. Spawns one settle probe **without awaiting it**:
   `ct wisdom match --help`, `timeoutMs: 3000`, and applies the answer
   matrix below when it lands. The adapter returns the failed result at
   once; the settle probe costs no user-turn latency.

The settle probe is asynchronous, so it carries a **stale-write guard**
(owner fold 2). At launch, the handler captures the probed path and the
mark value at that moment (`expectedMark = this.targetsFailedAt`). When the
probe lands, the write-back is a **no-op** when either captured value has
moved: `this.targetsFailedAt !== expectedMark` (a newer failure, or a drop,
already owns the state), or the adapter's resolved path has changed while
`--help` was in flight. The detached promise carries `.catch(() => {})`, so
an unexpected settle error can never surface as an unhandled rejection.

A call that races inside the settle window reads the fresh mark and sends the
positional form. The probe costs at most one `--help` per failed flag call.

### D4. The answer matrix (the settle)

The settle probe lands with the shape the adapters already compute
(`passed = !probe.spawnError && probe.aborted !== true && !probe.timedOut
&& probe.code === 0`; DeepSeek `adapter.ts:346-352` [V], OpenClaw
`adapter.ts:392-409` [V]):

| Answer | Stored state |
| --- | --- |
| passed, `hasTargetFlags(stdout)` true | The mark stays: `targetFlags` stays `false`, `targetsFailedAt` stays set. Positional until the TTL. |
| passed, no flags | `targetFlags = false`, `targetsFailedAt = null`. The downgrade is stored; the loop ends until the path changes or the process restarts (rung-1 fold: no mark remains, so no TTL applies). |
| passed, probe reports not capable | The existing absence latch (`capabilityAbsent = true`, or `capable = false`); `targetsFailedAt = null`. |
| failed, timed out, or aborted | Drop `targetsFailedAt` and the whole probe answer (`probedPath = null` / `capable = null`, `targetFlags` reset). The next call re-probes. |

The last row is today's "forget everything" rule, and it keeps transient
probe failures from ever writing a mark.

### D5. Reading the mark

While `isMarkFresh(targetsFailedAt, now)` is true, the adapter sends the
positional form and does not re-probe. When `markExpired(...)` is true — the
TTL has passed, or the mark is future-dated — the adapter drops the mark and
the whole probe answer; the next call re-probes and stores a fresh answer
with no mark. The `0 <=` lower bound matches the Python read
(`ct_wisdom_cc.py:750-753`), and the drop-on-future rule is owner fold 1.

The same stale-write guard governs every matrix write-back (D3): a landing
probe whose `expectedMark` or path has moved writes nothing.

### D6. Binary-change invalidation (owner check 1)

- **A changed `ct` path** re-probes at once: DeepSeek and OpenCode probe when
  `probedPath !== path` (`adapter.ts:330`, `:661` [V]); the mark must be
  dropped when the path changes, so each adapter clears `targetsFailedAt`
  when it takes a new path.
- **A replaced binary at the same path** is picked up when the mark expires,
  at most one hour later, or when the process restarts. The in-process memo
  layer of the reference has no binary signature either (Hermes
  `ct_wisdom_live.py` keys on the path alone); the signature lives on the
  Python disk layer only, which no TS port has.
- **OpenClaw** probes once per process through the shared warm
  (`ready()`, `adapter.ts:369-384` [V]). Its mark is per-process by the same
  construction; expiry drops it, and the next `ready()` re-probes. Rung-1
  fold: OpenClaw also tracks `probedPath` beside the answer and, when a call
  locates a different path, drops the answer and any mark and re-probes —
  the D6 rule now holds on all three adapters.

**OpenClaw `ready()` re-probe, verified (owner fold 3).** The warm memoizes
only the in-flight attempt: `this.warming ??= ...` with
`.finally(() => { this.warming = null; })`
(`integrations/openclaw/src/wisdom/adapter.ts:373-381` [V]), and `ready()`
short-circuits on the answer, not the promise
(`if (this.capable !== null) return Promise.resolve()`, `:372` [V]). So a
completed or failed warm never leaves a stale memoized promise: once the
drop (D4 row 4) or the expiry (D5, D6) sets `capable = null`, the next call
re-enters the probe body and re-runs `--help`. One race remains and the
design closes it: `probe()` writes `capable` and `targetFlags`
unconditionally when it lands (`:403-407` [V]), so a probe launched before a
drop or a mark could overwrite the newer state. OpenClaw's `probe()` and the
settle probe both take the D3 guard: they capture the mark value at launch
and write nothing when it has moved.

Residual cost, accepted as in #108 Q4: a downgrade that lands inside the
mark's hour keeps the adapter positional until the TTL ends. Positional
matching still delivers; it is only unscoped.

**Reset clears the mark, and in-flight probes carry an epoch (rung-2 fold).**
The host-driven reset paths — OpenClaw's `resetDiscoveryAndProbeCaches()`
(called on any `spawn` outcome by `engine.ts`/`activity.ts`) and the
DeepSeek/OpenCode discovery invalidation — clear the mark along with the
probe caches (`targetsFailedAt = null`, `probedPath = null`), extending
owner fold 2. A reset that kept the mark would let the next probe read the
old mark as its `expectedMark`, pass the stale-write guard, and re-enable
the flag form under a fresh-looking state. Every drop also bumps an in-process
`probeEpoch`; OpenClaw's `probe()` captures it beside `expectedMark` before
its spawn and discards its writes when either changed, so a probe launched
before a drop cannot overwrite the fresh state. (Tier-3 review fold: DeepSeek
and OpenCode carry the same guard for their per-call probe — a `probeEpoch`
bumped by every `resetDiscoveryAndProbeCaches()`, captured beside
`expectedMark` and gating both the cache write and the `capabilityAbsent`
latch — so a reset's "retry next turn" is never undone by an in-flight
arrival on any host. The same fold guards the DeepSeek/OpenCode mark drop on
a null `probedPath`: only a real path change clears a mark, matching the
OpenClaw drop guard.) The expiry drops (D5) bump the epoch on OpenClaw —
whose `ready()` drops the expired answer itself, with `capabilityKnown()`
returning false on an expired mark so the activity warm re-probes outside
the match budget instead of leaving the re-probe inside `wisdomMatch`. The
DeepSeek/OpenCode expiry drops clear the mark to null without an epoch bump:
no separate counter is needed there, because the null mark trips the
mark-moved guard on any arrival in flight (T4 m6 scope note).

Second residual, accepted and recorded not coded (rung-2): DeepSeek's
pre-#117 any-failure re-probe quietly latched OFF on an in-place downgrade
surfaced through positional failures. Post-#117, positional failures do not
re-probe (D7 rule 1), so a downgraded `ct` at the same path stays flagged
until the process restarts, with the breaker counting each positional
failure. This matches the Python reference and #108's rule-4 alignment: if
positional calls fail too, CT itself is failing, and the breaker behaves as
it does today.

### D7. Strict flag-error matching (owner check 2)

The mark never claims that `ct` lost the flags. It means only "send the
positional form for `TARGETS_FAIL_TTL_MS`". Three strictness rules bound it:

1. A positional-form failure never writes or clears the mark and never
   resets target state. This is the DeepSeek fix; OpenCode and OpenClaw
   already gate on the flag form.
2. A probe that fails, times out, or is aborted never writes a mark, and
   `targetFlags` is never cached from it. The existing `passed` gate
   (`probe.code === 0`) already holds this at probe-write time.
3. Only two events touch the mark: a flag-form `timeout_or_exit` (it sets
   the mark), and the settle probe's matrix (it confirms, replaces, or
   drops it).

Stated plainly for the owner: a transient failure of a **match call** (a
busy vault, a runtime error) does trip the mark, because its flag form
exited and its settle probe passes. That is the reference's own accepted
cost: one hour of positional matching, which still delivers. What transient
errors never do is write the mark directly, clear capability knowledge, or
bring the flag form back inside the mark's hour. See OQ-2.

**Departure from the reference, deliberate (owner-acknowledged 2026-12-05,
Kurt, Discord msg 1578735324710834249 — T4 M1 resolution, option 1).**
Core's `timeout_or_exit` outcome covers three cases: a non-zero exit, a
spawn timeout, and an exit 0 with unparseable output. The TS hosts set the
mark on all three; the Python reference marks only on a non-zero exit
(`rclass == "exit" and flag_call` in `ct_wisdom_cc.py`) and merely charges
the breaker on its `timeout` and `parse_error` classes. The wider trigger
is kept on purpose: a slow or garbled flag answer is exactly when scoped
matching should not be trusted, the cost is the class OQ-2 already accepted
(at most one hour of positional matching on a transient failure), and
narrowing would require a new core outcome-classification API on a
release-ready lane. The parity restatement's "flag-form exit" (rule 2
above) reads as "any failed flag-form call" in the TS hosts.

### D8. Releases

At ship, three minor bumps with changelog entries, one per host, per the
tag-release lifecycle: DeepSeek, OpenCode, OpenClaw. Claude Code,
Docker Agent, and Hermes are untouched; their Python mark already ships.

**Core bundling, confirmed (owner fold 3).** Every port declares
`@equational-applications/ct-wisdom-core` as a `file:` dependency, builds
with `tsc`, then runs `scripts/vendor_core.mjs`, which copies the built core
`lib/` into `lib/ct-wisdom-core/` and rewrites the bare import specifier
(`integrations/openclaw/scripts/vendor_core.mjs:1-19` [V]; OpenCode vendors
the same way and also bundles its install script with esbuild). A new core
module exported through `src/index.ts` therefore ships in all three release
artifacts through the existing build. No packaging change is needed, and the
tests run against the same tree.

## Rejected alternatives

- **Persist the mark in a file per host.** No TS port has a data-dir
  contract today. A process restart already clears the memo; the file would
  add write races without removing that cost.
- **Stat the binary per call and key the mark on its signature.** The memo
  layer being mirrored keys on the path alone. A per-query stat adds a
  syscall on every call to cover a case the TTL already bounds.
- **Rate-limit only the probe, leave the retry.** The failed call and its
  breaker charge are the cost, not the probe. The reference rejected the
  same option (spec 2026-12-01 D1, option c).
- **Never probe again after a failure.** A single transient exit would cost
  positional matching until the process restarts, up to a day. The cost
  class is too large next to one `--help` per hour.

## Testing

Vitest, per host, with the injected `spawnFn` stub and fake timers. The
matrix mirrors the Python tests of #108 (`tests/test_wisdom_cc.py:712-754`,
`tests/test_ct_wisdom_live.py:296-313`):

- Flag-form failure, settle probe answers flags: the adapter sends positional
  until the TTL and sends no second flag form.
- Settle probe answers no flags: `targetFlags` stays `false` with no mark,
  and the flag form is not retried.
- Settle probe reports not capable: the absence latch holds; no mark.
- Settle probe times out or fails to spawn: state is forgotten; the next
  call re-probes; no mark exists.
- Boundary: positional at `TTL − 1`; at `TTL` the adapter re-probes and the
  fresh answer carries no mark.
- Skew (fold 1): a future-dated mark is not fresh and is expired; the adapter
  drops it and re-probes. It never wedges positional.
- Race (fold 2): a settle probe in flight while the mark moves — a newer
  failure, an expiry drop, or a path change — writes nothing on landing.
- Rejection (fold 2): a settle probe that throws stays silent; no unhandled
  rejection reaches the host process.
- Path change: the mark is dropped and the adapter probes the new path.
- DeepSeek regression: a positional-form failure leaves target state alone.
- Abort: a cancelled call decides nothing and writes no mark.
- Breaker: each failed flag call charges once; calls under a fresh mark
  charge nothing.
- OpenClaw (fold 3): after a drop or expiry, `ready()` re-runs the probe
  (no stale memoized promise); a probe launched before the drop discards its
  write when it lands.

## Owner rulings (2026-12-04, Discord msg 1578605451157971020)

- **OQ-1, ruled:** the settle probe fires immediately, un-awaited. CC/DA
  parity: at most one `--help` per mark, and a downgrade or uninstall is
  detected in seconds.
- **OQ-2, ruled:** the #108 parity cost is confirmed. One hour of positional
  matching on a transient flag-form match failure is strictly better under
  rule 4 than extra breaker charges and a possible five-minute full breaker
  trip.
- **Three folds, folded:** the `markExpired` skew fix (D1), the settle-probe
  stale-write guard with `.catch(() => {})` (D3), and the OpenClaw
  `ready()` re-probe verification plus core-bundling confirmation (D6, D8).
