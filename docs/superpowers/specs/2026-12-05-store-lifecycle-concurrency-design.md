# Store-lifecycle concurrency: the #128 window and the #129 swallowed hook failure — design

**Date:** 2026-12-05
**Status:** Reviewed — owner-approved with rulings and 4 mechanical folds (msg 1578936374403407953). Implementation authorized per D9, starting at Step 0.
**Branch:** spec/128-w2-store-lifecycle
**Priority:** high. Both symptoms are exactly-once failures (rule 1) or silent
failures (rule 4) on a supported platform.
**Issues:** #128 (fact-visibility window), #129 (swallowed hook failure)

Evidence marks: `[V]` = read on disk in this worktree at `01ca8ab` (the
branch base, `origin/main`). A claim about Windows, NTFS or GitHub behavior
that this worktree cannot show carries no `[V]`. The text names it as
platform behavior, and Step 0 or the evidence run checks it.

**Terms, defined once.** They keep the meanings of the previous lane's spec
(`2026-12-05-exactly-once-windows-class-design.md:24-44` [V]).

- A **window** is one request in which one fact id is visible twice.
- A **hook failure** is a hook call that logs `wisdom-da: hook failed`
  (Docker Agent, `ct_wisdom_da.py:1278-1280` [V]) or one of Claude Code's
  per-handler `... failed` lines (`ct_wisdom_cc.py:485`, `:1055` [V]), and
  returns `None`.
- The **store** is one session's JSON file, `session_path(...)`. A **store
  open** is any `open()` of that file: a read in `load_store`, or the
  `os.replace` onto it in `save_store`.
- A **locked section** is the body of a `with locked(session_path(...))`.
- The **evidence workflow** is `.github/workflows/exactly-once-evidence.yml`
  [V]. A **leg** is one job of its matrix.
- **Step 0** runs before any product code changes. **Step M** runs after.

**Scope.** Product code in both wisdom hooks and in the shared
`atomic_write` helper, plus tests, one workflow edit and release notes. The
lock primitives are out of scope by owner ruling (see "Fixed ground").

## Problem

### The two symptoms

1. **#128, a window.** PR-CI run `47556396098`, `windows-latest` / Python
   3.13, plain mode: facts `f09` and `f12` were visible twice in session
   `s21`. Free-running lane, `N = 40`, session seed 21, `flag_capable`
   shape. It is intermittent. The previous lane's errata 5 records that the
   scheduled replay cannot reproduce it
   (`2026-12-05-exactly-once-windows-class-design.md:910-916` [V]).
2. **#129, a swallowed hook failure.** Evidence-workflow dispatch run
   `47580115983`, `windows-latest` / 3.13, plain mode, dispatch defaults
   `N = 400`, `K = 2000` (`exactly-once-evidence.yml:10-16` [V]): one call
   logged `wisdom-da: hook failed` at session seed 330, after 320 clean
   sessions (the `[progress]` trail in the run log). The lane's detector
   (`_support.py:196-214` [V]; checked at
   `test_exactly_once_da.py:528-534` [V]) failed the lane, as designed.

### Fixed ground (do not re-litigate)

The file lock is proven. The cross-process test (P = 4, K = 2000, 8,000
cycles per leg) gave violations 0, timeouts 0 and infra 0 on all six
dispatch legs. W-T1, W-T2 and W-T3 passed everywhere, and
`_same_file(fresh lock)=True` was recorded. **Owner ruling: O1 stays
closed.** `locked`, `_try_lock`, `_unlock`, `_same_file`,
`_remove_free_lock` and `ct_hook_store.py:131` are not touched
(`ct_hook_store.py:87-168` [V]). The locked sections are correct as
critical sections. This spec changes only what happens *around* them.

### Where the exposure lives

Three code facts, the same in both hooks unless noted.

**F1. Some store reads run outside the lock.** Docker Agent reads the store
with no lock at `ct_wisdom_da.py:705` (`ensure_boot_entries`), `:824`
(`before_llm_call`) and `:1076` (`tool_response_transform`) [V]. Claude
Code does the same at `ct_wisdom_cc.py:420` (`_session_start`), `:497`
(`_user_prompt_submit`) and `:1067` (`_post_tool_batch`) [V]. Every
mutation re-reads under the lock, so the *logic* is safe. The *file
handle* is not. An unlocked reader holds the store open while a locked
writer in another thread or process runs `os.replace` onto it
(`ct_hook_store.py:76-84` [V]).

Platform behavior (no `[V]`): on Windows, `os.replace` maps to
`MoveFileExW(..., MOVEFILE_REPLACE_EXISTING)`. It fails with
`ERROR_ACCESS_DENIED` / a sharing violation (Python `PermissionError`)
while another handle has the target open without `FILE_SHARE_DELETE`.
CPython's `open()` does not pass `FILE_SHARE_DELETE`. Third-party openers
such as Defender or the search indexer cause the same failure. The
Docker Agent reader already retries this case
(`ct_wisdom_da.py:260-290`, docstring at `:268-271` [V]). **No writer
retries it.** `atomic_write` calls `os.replace` once.

**F2. A failed write escapes to the generic swallow.** Most `save_store`
calls sit in locked sections that catch only `LockTimeout` or nothing at
all. Examples: `ct_wisdom_da.py:927`, `:975`, `:985`, `:1037`, `:1134`,
`:1247`, and `:869-876` (catches `LockTimeout` only) [V];
`ct_wisdom_cc.py:539`, `:658` [V]. An `OSError` from `os.replace`
therefore reaches `handle()`, which logs `hook failed` and returns `None`
(`ct_wisdom_da.py:1268-1280` [V]). That is the #129 signature. In the
free-running lane, a batch is `n` threads that run `da.handle` at once for
one session (`test_exactly_once_da.py:100-130` [V]). So two threads of the
same session are exactly an F1 reader racing a writer.

**F3. A store that exists but cannot be read is treated as absent, and is
then overwritten.** Docker Agent's `load_store` returns `None` for a
missing file, bad JSON, an invalid shape, *and* an `OSError` that outlives
its five tries (`ct_wisdom_da.py:273-286` [V]). Three call sites turn
`None` into a fresh store and save it:

- `ensure_boot_entries`: `load_store(...) or new_store(sid)`, then
  `save_store` (`:712`, `:733-734` [V]);
- the `before_llm_call` confirm: `load_store(...) or new_store(sid)`, then
  `save_store` (`:846`, `:856` [V]);
- `user_prompt_submit`: `if store is None: store = new_store(sid)`, then
  `save_store` (`:921-927` [V]).

A fresh store has empty `bootstrap_ids`, `delivered_ids`, `tool_ids` and
`seen_ids` (`:160-198` [V]), so the ledger (`ledger_of`, `:210-212` [V])
is wiped. Overwriting an ON session's store with it lets facts that are
already in context be delivered again. That is a window: the #128 class.
(`:830` also uses `or new_store`, but it latches the session OFF, which is
the safe direction.) Claude Code has no F3 overwrite on an ON path. Its
`or` fallbacks either keep the earlier read (`ct_wisdom_cc.py:440` [V]) or
create an OFF store (`:456-458` [V]). But its `load_store` does not retry
at all (`:247-253` [V]), so every transient read failure becomes a missed
delivery or a `store_changed` skip.

**F4 (harness-amplified).** `atomic_write` names its temp file
`"%s.%d.tmp" % (path, os.getpid())` (`ct_hook_store.py:81` [V]). Threads
in one process share the name. Session stores are written only in locked
sections, so they are safe. The ct cache (`ct_wisdom_da.py:434`, `:466`;
`ct_wisdom_cc.py:795`, `:829`, `:898` [V]) and the breaker
(`ct_hook_store.py:236-240` [V]) are written with no lock. Two threads can
then truncate and rename each other's temp file. In production every hook
is its own process (the CC comment at `ct_wisdom_cc.py:695-696` [V]), so
F4 bites only threaded callers such as the harness. Their writes already
catch `OSError`, so F4 cannot cause #129. The `flag_capable` shape is the
one that writes the ct cache's target memo, so F4 is cheap to close and
removes a confounder from #128.

### What is known and what is not

#129 fits F1 → F2 exactly. #128 fits F1/F3: a read that outlives its
retries, then an overwrite that resets the ledger. The run log alone does
not show which interleaving produced `f09`/`f12`. One reason is that the
detector's failure message prints `getMessage()` only, with no traceback
(`test_exactly_once_da.py:530-534` [V]). Another: the window assertion
fires during the session, before the lane checks `hook_failures` at the
end of `run_session` (`:497-534` [V]). So a swallowed failure earlier in
session `s21` would be invisible in #128's log. This design closes F1-F4
together. Step 0 (D9) still captures the exception class first, so the
fix is checked against the real mechanism and not only against a
hypothesis.

## Alignment with INTENT.md

- **Rule 1 (a fact appears at most once).** F3 is a direct rule-1 breach:
  a wiped ledger re-delivers facts already in context. D2 makes an
  unreadable store fail closed: the hook delivers nothing rather than
  guess. That is the rule's own wording: "When an integration can't tell
  what is already in context ..., it delivers nothing rather than risk a
  repeat."
- **Rule 2 (never edit the system prompt).** Docker Agent re-inserts the
  frozen block on every model call. Today the unlocked read exists so that
  a lock timeout never drops the block (`ct_wisdom_da.py:864-866` [V]).
  D1 keeps that guarantee with a single documented unlocked fallback.
- **Rule 4 (failing quietly).** A store I/O failure still never breaks the
  session. The retries are bounded (D3: at most about 80 ms added inside a
  locked section, well inside `LOCK_WAIT = 2.0` s,
  `ct_hook_store.py:56` [V]). Failures stay logged locally. D4 only
  changes *which* log line and skip class names them, so tests can count
  them and they are not lost in a generic catch-all.
- **Rule 7 (never write to the brain).** Untouched. The store is the
  integration's own local file.
- **Rule 10 (one agent alone works perfectly).** The fix is internal to
  the single-agent path and adds no settings.
- **CONTRIBUTING "Test the rules"** (`CONTRIBUTING.md:40-44` [V]):
  exactly-once across randomized sessions stays the gate (D6), and grows
  deterministic fault-injection tests that do not depend on Windows
  timing.

**Departures:** none. One decision needs an owner check (O-A, D10): D2
latches a session OFF when its store holds invalid content, which includes
an old `STORE_VERSION` after an upgrade mid-session. Rule 1 supports it,
but it changes what a user sees.

## Design

### D1. Every store read runs inside a locked section

**Invariant:** in both hooks, every `load_store` call runs inside
`locked(session_path(...))`, with one exception per hook (below). Each of
the six unlocked pre-reads in F1 becomes a short locked section that only
reads, then releases the lock. The lock is still never held across a CT
call. The pre-reads in `ensure_boot_entries`, `tool_response_transform`
and `_post_tool_batch` all come before a CT call, so they get their own
short section. The plan may merge a pre-read into an adjacent locked
section when no CT call sits between them.

*Why this design and not the others.* Once reads and writes of one store
are serialized by the proven lock, no hook-held handle can overlap a
hook's `os.replace`. That removes the F1 collision at its source, across
threads and processes alike, and it uses the primitive the owner ruled
correct. Two rejected alternatives:

- *Single-writer serialization* (one owner process). Hooks are
  short-lived fresh processes on both hosts, so nothing could own the
  writes.
- *Retries only* (D3 alone). That shrinks the window but leaves
  hook-against-hook collisions, which are the frequent case, to timing
  luck.

The locked read adds one lock round-trip per hook call. Locked sections
are file-sized, and the lock test's wall times show the cost is
milliseconds.

**The exception: the frozen-block paths (rule 2).** Two reads may fall
back to an unlocked read, and only when taking the lock raises
`LockTimeout`:

- Docker Agent's `before_llm_call` pre-read (`ct_wisdom_da.py:824` [V]),
  which supplies the block re-inserted into every model call;
- Claude Code's `_session_start` pre-read (`ct_wisdom_cc.py:420` [V]),
  whose `compact` path replays the stored block byte for byte (`:422-426`
  [V]).

Each fallback line carries the marker comment
`# unlocked-read: rule-2 fallback`. The conformance test (D7) allows an
unlocked `load_store` only on a line with that marker. No other unlocked
read is allowed.

**Per-site table.** "Pre" = the unlocked pre-read today. "Sec" = a locked
section today. "Write fails" = what D4 does when `save_store` raises after
D3's retries.

| # | Docker Agent site (`ct_wisdom_da.py` [V]) | Today | Change |
|---|---|---|---|
| A1 | `_release_recent_key` :315-321 | Sec; catches all | D2 tri-state. Write fails → logged as a store I/O failure (D4); still never raises |
| A2 | `ensure_boot_entries` pre :705 | Pre | Short locked read. `LockTimeout` propagates to the callers' existing handlers |
| A3 | `ensure_boot_entries` :711-734 | Sec; `or new_store` | Absent → `new_store`. Unreadable → raise `StoreUnreadable` (D2). Never overwrite |
| A4 | `before_llm_call` pre :824 | Pre | Short locked read. `LockTimeout` → the one marked unlocked fallback |
| A5 | `before_llm_call` off-latch :829-832 | Sec; `or new_store` (OFF) | Keeps writing OFF (safe direction). Write fails → `store_failed` skip |
| A6 | `before_llm_call` confirm :845-862 | Sec; `or new_store`; catches all as `store_failed` | Absent → `new_store`. Unreadable → `store_busy` skip. Write fails → `store_failed` (already the class) with the D4 log line |
| A7 | `before_llm_call` step tick :869-876 | Sec; catches `LockTimeout` only | Write fails → `store_failed` skip; the block is still inserted (the tick is not load-bearing, the same reasoning as `:864-866`) |
| A8 | `user_prompt_submit` expire :920-927 | Sec; `None` → `new_store` | Absent → `new_store`. Unreadable → `store_busy` skip, no write. Write fails → `store_failed` |
| A9 | `user_prompt_submit` deliver :964-985 | Sec | Write fails → `store_failed` skip; nothing emitted (write-before-emit holds) |
| A10 | `_recall_dedup` :1031-1037 | Sec | Write fails → `store_failed`; return the stubbed response (see D4, residual R1) |
| A11 | `release_claim` :1050-1061 | Sec; catches `LockTimeout` only | Write fails / unreadable → `store_failed` / `store_busy` skip |
| A12 | `tool_response_transform` pre :1076 | Pre | Short locked read. `LockTimeout` → `lock_timeout` skip (no block is at stake here) |
| A13 | Phase A :1111-1135 | Sec | Write fails → `store_failed` skip, returned at once. Nothing was claimed, so `live` / `run_activity` are discarded |
| A14 | Phase C :1186-1247 | Sec | Write fails → `store_failed`; return `None`, emit nothing |

| # | Claude Code site (`ct_wisdom_cc.py` [V]) | Today | Change |
|---|---|---|---|
| C1 | `_session_start` pre :420 | Pre | Short locked read. `LockTimeout` → the one marked unlocked fallback |
| C2 | startup / clear-new :431-435 | Sec; blind write; `except` → `_forget` | Unchanged; D3 retries apply |
| C3 | resume :439-445 | Sec; `or store` | Unreadable → keep `store` (today's behavior, OFF latch) |
| C4 | clear/fork :455-465 | Sec; `None` → OFF store | Unchanged (safe direction) |
| C5 | `_user_prompt_submit` pre :497 | Pre | Short locked read |
| C6 | deliver :530-539 | Sec | Write fails → `store_failed` skip; nothing emitted |
| C7 | `_post_tool_use` :647-658 | Sec | Write fails → `store_failed`; return the stubbed output (R1) |
| C8 | `record_executed` :683-688 | Sec; catches all | D4 log line; unchanged otherwise |
| C9 | `_release_key` :1031-1037 | Sec; catches all | D4 log line; unchanged otherwise |
| C10 | `_post_tool_batch` pre :1067 | Pre | Short locked read |
| C11 | Phase A :1099-1137 | Sec; catches `LockTimeout` | Write fails → `store_failed` skip, returned at once |
| C12 | Phase C :1198-1218 | Sec; catches `LockTimeout` | Write fails → `store_failed`; emit nothing |

Step 0 re-confirms these line numbers against the plan's base. The plan
cites them per task.

### D2. `load_store` tells "absent" apart from "unreadable"

Both hooks get the same contract:

- **Absent** (`FileNotFoundError`) → returns `None`, as today.
- **Present but unreadable** (`OSError` after the retries) → raises
  `StoreUnreadable`, a new exception class defined in each hook file (not
  in the shared module). It is not an `OSError` subclass, so no existing
  `except OSError` swallows it by accident.
- **Present but invalid** (bad JSON, `_valid_store` false, including a
  `STORE_VERSION` mismatch) → returns the sentinel `INVALID`. Callers treat
  `INVALID` by site (owner fold 3):
  - **Mid-session create/resume callers (A3, A6, A8, C3) latch OFF:**
    they write `new_store(sid, state="off")` with
    `off_reason="invalid_store"`. A ledger we cannot interpret mid-session
    is one whose delivered-ids we cannot know — the F3 hazard — so the
    session stops delivering instead of guessing.
  - **Session start (C2, `startup`/`clear-new`):** a brand-new session has
    nothing in context yet, so `INVALID` initializes a fresh ON store
    cleanly — a `STORE_VERSION` upgrade mid-deploy must not brick a
    session that never accumulated state. This overrides the generic
    latch-OFF rule for C2 only.
  - **The unlocked Rule-2 fallbacks (A4, C1) never write an OFF latch:**
    their fallback path runs outside the lock (rule 2), so on `INVALID`
    they treat it like `None` (skip / read-only behavior) and return
    without any store write.
  Other callers treat `INVALID` like `None` (skip). Today the Docker Agent
  code overwrites such a store with a fresh ON-capable one (A3, A6, A8),
  which is the F3 hazard. Per rule 1, a store we cannot interpret is one
  whose ledger we cannot know.

Claude Code's `load_store` gains Docker Agent's bounded read retry
(`_READ_TRIES = 5`, `_READ_RETRY_WAIT = 0.02`, `ct_wisdom_da.py:260-261`
[V]), so the two hooks retry the same way.

`StoreUnreadable` raised inside a handler becomes a `store_busy` skip at
that handler's level (D4). It never reaches `handle()`.

### D3. `atomic_write` (shared module): a unique temp name and a bounded replace retry

This is the only change to `ct_hook_store.py`, and it is confined to
`atomic_write` (`:76-84` [V]):

1. **A unique temp name per call:**
   `"%s.%d.%d.%d.tmp" % (path, os.getpid(), threading.get_ident(), n)`,
   where `n` is a module-level `itertools.count()`. The name still ends in
   `.tmp`, so `prune`'s `TMP_MAX_AGE` sweep (`:194-196` [V]) still covers
   leftovers. This closes F4.
2. **A bounded retry of `os.replace` on `PermissionError` only:** 5 tries,
   20 ms apart, the same budget as the reader (`ct_wisdom_da.py:260-261`
   [V]). This handles third-party openers such as Defender and the
   indexer, which D1 cannot serialize. Any other `OSError` is raised at
   once.
3. **Cleanup on final failure:** best-effort `os.remove(tmp)`, then
   re-raise the original error.
4. **The tmp fd is closed before any `os.replace` (owner fold 4):** the
   write happens inside its own `with open(tmp, ...)` block, so our own
   handle is closed before the replace attempt — including across every
   retry. On Windows an open local handle would make `MoveFileExW` fail
   with a sharing violation that no retry can clear; the retry loop must
   never hold it.

**No verify-after-replace.** Reading the file back opens a handle on the
very path the next writer replaces, which recreates F1. A successful
`os.replace` is already the atomicity guarantee.

**No change to the lock layer.** `locked`, `_same_file`,
`_remove_free_lock` and `:131` stay byte-for-byte the same. The file stays
byte-identical in both copies (`test_shared_script_parity.py:72-75` [V]).
Because the module changed, the D4 cross-process test is re-run at
dispatch scale (D9 Step M), even though the lock code did not change.

### D4. The swallow contract

1. **`handle()` keeps swallowing** (rule 4). It never raises, and it still
   logs `wisdom-da: hook failed` for anything unexpected. Claude Code's
   per-handler catches stay as they are (`ct_wisdom_cc.py:485`, `:1055`
   [V]).
2. **Expected store I/O failures no longer reach it.** After D1-D3, a
   failed store write or an unreadable store is caught at the site (the
   D1 table) and turned into a classified skip: `store_failed` (a write
   failed) or `store_busy` (a read failed). Each skip goes through the
   existing `_skip` / `_act_skip` path, and each also logs exactly one
   line: `wisdom-da: store io failed (<class>)` or
   `wisdom-cc: store io failed (<class>)`, with `exc_info`.
3. **Write before emit is preserved.** A site whose write failed emits
   nothing, except the two dedup sites A10 and C7. Their stubbed output
   only *removes* repeats from a tool result the agent receives anyway, so
   returning it is strictly better than the raw result.
4. **The harness counts store I/O failures as failures.** Classifying the
   failures must not hide them. `captured_hook_failures`
   (`_support.py:196-214` [V]) widens its match to
   `"wisdom-da: hook failed"` **or** `"wisdom-da: store io failed"`. Its
   failure message gains the formatted `exc_info` of each record. The
   existing test `test_swallowed_hook_failure_fails_the_lane`
   (`test_exactly_once_da.py:578` [V]) must keep passing unchanged.

**Residual R1, stated plainly.** If a dedup write (A10, C7) fails after
its retries, the recall's new ids reach the context unrecorded, and a
later live delivery could repeat one of them. This exists today too, as a
swallowed exception. D4 makes it counted rather than silent. Fixing it
fully would mean latching OFF on a failed write, which is itself a write.

### D5. Claude Code gets contention coverage

Claude Code's suite *does* run on `windows-latest`, 3.9 and 3.13
(`integrations/claude-code/integration.yaml:20-30` [V]). (The brief for
this lane said it had no Windows leg; that is corrected here.) But its
exactly-once lanes are sequential (`test_exactly_once_cc.py`, three
`test_no_fact_twice_*` tests, no threads [V]). So no Claude Code CI leg
exercises F1.

Decision: add a free-running concurrent lane to
`test_exactly_once_cc.py`, modelled on Docker Agent's:

- Each batch runs its `PostToolUse` calls (and, where the session
  generator emits one, a concurrent `UserPromptSubmit`) on `n` threads,
  then `PostToolBatch`. The code itself expects a parallel `PostToolUse`
  during `UserPromptSubmit` (`ct_wisdom_cc.py:527-528` [V]).
- It honors the same knobs, `CT_EO_FREE_SESSIONS` and
  `CT_EO_FREE_CONTEND`, with the same parse rules, and uses a Claude Code
  copy of the widened detector (D4.4).
- The default is `N = 40` sessions. That keeps default CI cost within the
  previous lane's D6 budget; the plan's Step M records the wall time on
  each leg.

The evidence workflow gains one step that runs this lane on its existing
six legs, after the Docker Agent lane. Its matrix and its knob defaults
are unchanged (`exactly-once-evidence.yml:45-53`, `:10-16` [V]).

**Timeout (owner fold 2):** measured on the first dispatch (run
`47580115983`, N=400/K=2000): the slowest Windows leg stacked xproc
(90–93 s) plus the Docker Agent lane (64.5 s) well inside the 45-minute
cap — but the D5 lane adds a third stacked block on the same legs and its
runtime is unmeasured. `timeout-minutes` rises **45 → 75** when the CC
lane lands (an implementation change to `exactly-once-evidence.yml`), and
the CC lane splits into its own matrix leg if a leg approaches the cap.
The plan's Step M records per-leg wall times.

### D6. Tests

**Deterministic fault injection.** These run on every OS, in default CI.
They do not depend on Windows timing.

- `StoreLifecycleTests` in each hook's test tree. The Docker Agent and
  Claude Code classes mirror each other; they are not parity-enforced (D7
  covers drift).
- `atomic_write` tests go in `test_hook_store.py`, which must stay
  byte-identical in both trees (the previous lane's Testing item 13).

**Regression for the reproduced symptoms.**

- The Docker Agent free-running lane stays the gate, with D4's widened
  detector. #129 reproduced at dispatch defaults on the first dispatch,
  so dispatch defaults are the regression bar (D9).
- #128 does not reproduce reliably at `N = 40`. Its regression is the
  deterministic F3 test (Testing item 5), plus the dispatch lane at scale.
- Replay is not used for #128 (previous lane's errata 5).

### D7. Drift between the two hooks

`ct_wisdom_da.py` and `ct_wisdom_cc.py` are host-specific and **not**
parity-enforced. Only `ct_hook_store.py` and the shared scripts are
(`test_shared_script_parity.py:45-46`, `:72-75` [V]). The fix lands in
both hooks, so they can drift.

Mitigation: a new structural test, `tests/tools/test_store_lifecycle_conformance.py`.
For each of the two hook files it parses the AST and asserts:

1. Every call to `load_store` sits lexically inside a `with` whose context
   expression is a call to `locked`. The only exception is a line carrying
   the `# unlocked-read: rule-2 fallback` marker, and each file has exactly
   one such line.
2. No expression of the form `load_store(...) or new_store(...)` exists.
   No `if <x> is None: <x> = new_store(...)` follows a `load_store`
   assignment **unless the same function also handles the `INVALID`
   sentinel** (amended per the implemented D7 test + owner-accepted
   reading: an ABSENT store may become `new_store` — that is the D1
   table's own A3/A6/A8/C4 design — provided the function distinguishes
   `INVALID` from absent, per D2).
3. Both files define `StoreUnreadable`, and their `load_store` refer to
   `_READ_TRIES` and `_READ_RETRY_WAIT`.

It runs in the `policy` job (`.github/workflows/ci.yml:263`, `python -m
unittest discover -s tests/tools` [V]) on every PR. A future edit that
reintroduces F1 or F3 in either hook then fails CI.

### D8. Release

Both hooks change behavior, so both integrations release:

- `docker-agent` 0.4.0 → **0.4.1** (`integrations/docker-agent/integration.yaml:9` [V]);
- `claude-code` 0.9.0 → **0.9.1** (`integrations/claude-code/integration.yaml:13` [V]).

Each gets its `version_mirror` updated (`plugin.json`, `.claude-plugin/plugin.json`,
`integration.yaml:14`, `:18` [V]). Each gets a `## <version> — <date>`
CHANGELOG section as the first `##` heading, with no `Unreleased` section
(`CONTRIBUTING.md:50-55` [V]), and its README row updated. Each release
note names #128 and #129, the new skip classes `store_busy` and
`store_failed`, and the OFF latch on an invalid store (D2).

Patch bumps, because no setting, output format or host contract changes.

### D9. Order of work and verification

1. **Step 0 (test-only, no product change).**
   - Widen the detector message to include tracebacks (D4.4, its
     message half only).
   - Dispatch the evidence workflow at defaults on that commit, ALWAYS
     with `--ref spec/128-w2-store-lifecycle` (owner fold 1: never
     dispatch `main` from a lane branch).
   - Record the exception class and site of any `hook failed`; F1 → F2
      predicts `PermissionError` from `os.replace` inside `save_store`.
   - Re-confirm the D1 table's line numbers.
   - Pull run `47556396098`'s log and record whether it shows anything
      beyond the window assertion.

   If Step 0 shows a different class or site, implementation stops. The
   new evidence goes to the owner before any product code is written,
   following the previous lane's D5 stop rule.
2. **Shared module (D3)** in both copies. Then run `diff -u` on both
   copies of `ct_hook_store.py` and of `test_hook_store.py`; both must exit
   0.
3. **Docker Agent: D1, D2 and D4**, site by site, following the table.
4. **Claude Code: the mirror (D1, D2, D4)**, then its lane (D5).
5. **Conformance test (D7).** It must fail on the base commit and pass on
   the fix.
6. **Step M.**
   - Default CI must be green on every leg.
   - Then three evidence dispatches at defaults (N = 400, K = 2000), all
     six legs, each dispatched with
     `--ref spec/128-w2-store-lifecycle` (owner fold 1).
   - Verdict: zero windows, zero hook failures, zero store I/O failures,
     and D4 cross-process violations, timeouts and infra all 0 in every
     dispatch.

   Three dispatches give three times the exposure that reproduced #129
   (first failure at seed 330 of 400). Clean dispatches are evidence, not
   proof; the deterministic tests are the proof of mechanism.
7. **Version/changelog bumps (D8) on the branch** — BEFORE the final PR
   CI and review ladder (owner fold 1: the exact commit under review is
   the release-ready tree). Git tags and releases stay post-merge as
   usual.
8. **Final PR CI + review ladder.** The PR goes through the two-review
   rule (`CONTRIBUTING.md:46-49` [V]). It closes #128 and #129 only on
   the owner's word after the owner reviews the Step M verdict (O-C).

### D10. Owner-decision items

- **O-A. RESOLVED (owner, yes):** D2 latches a session OFF when its store
  holds invalid content, including a `STORE_VERSION` mismatch after an
  upgrade mid-session, with `off_reason = "invalid_store"` (rule 1).
  Testing item 6 pins it.
- **O-B. RESOLVED (owner, yes):** the Claude Code lane runs in the
  evidence workflow (D5), with `timeout-minutes` raised per the measured
  data in D5.
- **O-C. RESOLVED (owner, hold):** #128 and #129 closure waits for the
  owner's review of the Step M verdict at merge/release time; #106 stays
  open under the D7 KEEP (narrowed / linked) disposition (#106 comment,
  2026-12-05: lock primitives proven, lifecycle exposure tracked via
  #128 + #129).
- **Residual R1 (A10/C7): ACCEPTED as written** — `store_failed` logged
  and counted by the harness detector while returning the already-stubbed
  output.
- **O1** (previous lane) stays closed. Nothing here touches the lock
  layer.

## Rejected alternatives

- **Hold one lock across the whole hook, CT calls included.** That would
  violate "never held across a ct call" (`ct_wisdom_da.py:1108` [V]).
  A hung CT would then stall every hook of the session for up to `LOCK_WAIT`.
- **A reader-side lock only for Windows.** It would fork the code paths
  by OS. The POSIX path needs the same discipline for the F3 logic anyway.
- **Opening the store with `FILE_SHARE_DELETE` via `CreateFileW`/`ctypes`.**
  It is Windows-only native code in a stdlib-only module
  (`integrations/claude-code/integration.yaml:25` [V]), and it does not help against third-party
  openers.
- **Propagating store failures out of `handle()`.** That violates rule 4.
  A host may treat a raising hook as a broken session.
- **Changing `ct_hook_store.py:131` or the `_same_file` path.** The owner
  ruled it out (O1), and the evidence shows it is not the cause.

## Testing

Each item restates a decision. The drift check below maps it back.

1. **Atomic write: unique temp (D3).** Two threads call `atomic_write` on
   one path 200 times each, with `os.replace` slowed by a patch. They
   never share a temp name, and the final file is valid JSON from one of
   the writers. No `.tmp` is left behind.
2. **Atomic write: retry (D3).** With `os.replace` patched to raise
   `PermissionError` k times: for k = 4 the write succeeds after 5 calls;
   for k = 5 it raises `PermissionError`, the temp file is gone, and the
   target is unchanged. Any other `OSError` raises after exactly one call.
3. **Parity (D3).** `diff -u` of the two `ct_hook_store.py` copies and of
   the two `test_hook_store.py` copies exits 0. The existing parity test
   passes.
4. **Locked reads (D1).** In each hook, with `locked` wrapped by a
   thread-local depth counter, every `load_store` during a full randomized
   session sees depth ≥ 1. The exception is the marked fallback, which is
   driven by patching `locked` to raise `LockTimeout` and still inserts
   (DA) or replays (CC) the frozen block.
5. **No overwrite of an unreadable store (D2, #128 class).** For DA sites
   A3, A6 and A8: with an ON store holding `delivered_ids`, make `open` on
   the store path raise `PermissionError` on every try. The hook returns a
   `store_busy` skip and emits nothing, and the file on disk is
   byte-identical afterwards.
6. **Invalid store by site (D2, owner fold 3).** A store with bad JSON,
   or with `v != STORE_VERSION`, is classified `INVALID` in both hooks,
   then: (a) mid-session callers A3/A6/A8/C3 latch it
   `state == "off"` / `off_reason == "invalid_store"` and no later call
   delivers; (b) session start C2 initializes a fresh ON store instead
   (clean upgrade for a session with nothing in context); (c) the
   unlocked fallbacks A4/C1 skip read-only and never write an OFF latch
   (their store file is byte-identical afterwards).
7. **Write failure classified (D4, #129 class).** For each D1 table row
   with "Write fails": with `os.replace` patched to always raise
   `PermissionError`, the hook does not log `hook failed`. It logs one
   `store io failed (store_failed)` line and emits nothing (A10 and C7
   emit only the stubbed output).
8. **Detector (D4.4).** A lane that logs `store io failed` fails, and its
   message includes the traceback. `test_swallowed_hook_failure_fails_the_lane`
   passes unchanged.
9. **CC read retry (D2).** `open` raising `PermissionError` 4 times then
   succeeding returns the store; 5 times raises `StoreUnreadable`.
10. **CC lane (D5).** The CC free-running lane at default `N = 40` passes
    on every default-CI leg. Its knob parse tests match DA's
    (`KnobParseTests`, `test_exactly_once_da.py:1070-1090` [V]).
11. **Conformance (D7).** The test fails against `01ca8ab`: it finds the
    six unlocked reads and the three `or new_store` / `is None` patterns.
    It passes on the fix.
12. **Release (D8).** `tools/ct_ci.py` (which reads the version CHANGELOG section, `:116` [V]) and the existing release checks pass
    for both integrations.
13. **Step M verdict (D9.6).** Three dispatches, all legs clean on the
    four counts listed there.

## Drift check: Testing against the decisions

| Item | Source sentence | Match |
|---|---|---|
| 1 | D3.1 "a unique temp name per call" | yes |
| 2 | D3.2 "PermissionError only: 5 tries, 20 ms apart"; D3.3 "best-effort `os.remove(tmp)`, then re-raise" | yes |
| 3 | D3 "stays byte-identical in both copies" | yes |
| 4 | D1 "every `load_store` call runs inside `locked`", and its rule-2 exception | yes |
| 5 | D2 "Unreadable → raises `StoreUnreadable`"; table rows A3, A6, A8 | yes |
| 6 | D2 "Present but invalid ... latch OFF ... `invalid_store`" | yes |
| 7 | D4.2 and D4.3; table "Write fails" rows | yes |
| 8 | D4.4 | yes |
| 9 | D2 "Claude Code's `load_store` gains Docker Agent's bounded read retry" | yes |
| 10 | D5 | yes |
| 11 | D7 assertions 1-2 | yes |
| 12 | D8 | yes |
| 13 | D9 step 6 | yes |

Two decisions have no Testing item of their own, on purpose. D9 step 1
(Step 0) is a procedure with a stop rule, not code. D10 holds owner
items.

**Check against the previous lane.** Nothing here reopens its D3 or D4
results or its O1 ruling. Its errata 5 (replay cannot reproduce #128) is
respected: D6 uses deterministic injection and the free-running lane, not
replay. Its "never cut the free-running lane" property holds, since D4
only adds a detector condition.

## Out of scope / Open questions for the owner

**Out of scope.** The lock primitives and `:131` (O1). Hermes, which keeps
its session state in memory (`test_shared_script_parity.py:68-70` [V]).
The TypeScript hosts. A cross-process harness for `da.handle` (the
previous lane's standing residual 1): D1 serializes threads and processes
alike through the same lock, so the thread lane plus the cross-process
lock test cover the mechanism.

**Open questions.** O-A, O-B and O-C (D10). Residual R1 (D4) is accepted
unless the owner asks for a latch-OFF-on-write-failure design.

## Errata (implementation-time)

1. **D3 retry schedule** — shipped as exponential backoff 20/40/80/160 ms
   (5 tries), not the flat 20 ms the section was written with. Evidence:
   the Step M dispatch run `47597157224` (windows-latest 3.9 plain leg)
   recorded one `PermissionError(13)` surviving the flat schedule's
   ~100 ms total under the evidence harness's adversarial replace
   contention; the primitive raised per its bounded-retry contract and
   the D3 unit test caught it. Recorded per the D5 discipline (no
   re-run to green); backoff keeps the bounded shape (~620 ms worst
   case) while absorbing AV/indexer holds of realistic length.
