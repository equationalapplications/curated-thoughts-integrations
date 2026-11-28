# Activity targets: `--path=` / `--command=` / `--pattern=`, and `--path=` run in the project root (CTI PR B)

**Date:** 2026-11-28
**Status:** Approved by the owner 2026-11-28. Rev 4 folds the Fable 5.2 delta re-review of rev 3 (APPROVE WITH NITS: 3 new MINOR, 8 NIT; no owner ruling reopened). Rev 3 folded the Fable 5.2 design review (REQUEST CHANGES: 3 MAJOR, 7 MINOR, 7 NIT). Rev 2 folded the owner's checks into 6.2 and 6.5 and confirmed the section 10 calls. Spec rides in the implementation PR, as PR A's did (owner, 2026-11-28). Next: the plan.
**Depends on:** CT `ct wisdom match` activity-target flags (CT v3.8.0+, scoped `--path=` from v3.14.0, delivery-log `target` kind from v3.21.0). Tested against a `ct` built from CT `main` (v3.21.0, `c0959527`).
**Follows:** CTI PR A (#102, `b9c944f`), whose spec lists this work as its non-goals (`docs/superpowers/specs/2026-11-27-session-brief-labels-design.md` sections 3 and 7 [V]).

Evidence marks: `[V]` = read on disk in this repo at `main` `b9c944f`; still current at `217aade`, which adds only #101's INTENT.md rule 7 edit. `[R]` = from a read-only research pass: CT claims at CT `origin/main` `c0959527` (v3.21.0), and CTI claims not re-read for this draft. The plan's Step 0 re-verifies **every** cited claim, `[V]` and `[R]` alike, before code is written. Two `[V]`-marked CTI claims in rev 2 were wrong (Fable M1, MINOR 2).

## 1. Why

Activity delivery is the half of "intuitive wisdom" that fires when the agent acts: it reads or edits a file, runs a command, or searches. On all six hosts it sends the activity's bare target to `ct wisdom match` as positional text after `--`, with `ct` running in the home folder:

- Python: `match_wisdom` builds `[ct, "wisdom", "match", "--json", "--max", N, "--exclude=<id>"..., "--", text]` and spawns with `cwd=os.path.expanduser("~")` (`integrations/hermes/scripts/ct_wisdom_live.py:118-136` [V]; byte-identical copies in Claude Code and Docker Agent).
- TS: core `matchArgs` builds the same argv (`packages/ct-wisdom-core/src/match.ts:48-60` [V]). `nodeSpawnFn` hard-codes `cwd: env.HOME || env.USERPROFILE || '.'` (`packages/ct-wisdom-core/src/spawn.ts:120` [V]), and `SpawnLike` has no `cwd` field (`match.ts:15-25` [V]). DeepSeek, OpenCode and OpenClaw all match through it [R].

CT has had real activity-target flags since v3.8.0 (issue #282) [R]:

- `--path=<p>`, `--command=<c>` and `--pattern=<s>`. Exactly one target per call, including the positional message, and the `=` form is required (CT `tools/src/bin/ct.rs:435-482`, `:897-906` [R]).
- Activity targets use CT's activity query mode (a two-stage path with its own calibrated floor). They fall back to the message path when no activity floor fits the brain's profile (CT `tools/src/queries.rs:1027-1124` [R]).
- `--path=` alone is **scoped**. CT resolves a relative path against **its own process cwd**, binds the configured checkout whose root is the longest prefix, and then filters results to that repo's area, repo and org bands. It is a filter, not a boost. A path outside every configured checkout is `NoPrefix`, which means unscoped: today's behaviour (CT `queries.rs:983-1020`, `hub_resolver.rs:297-333`, `wisdom_match.rs:701-760` [R]).
- `--command=` and `--pattern=` are never scoped, and the positional message never is. Their results do not depend on cwd [R].

So today CTI gets neither CT's activity mode nor project scoping (INTENT rule 8: relevance is CT's job). It also can't get scoping by sending the same relative path while `ct` runs in home: from home, `src/x.ts` resolves to `~/src/x.ts`, which is `NoPrefix` [R]. README "Known limits" records the activity-mode gap (`README.md:288-293` [V]).

## 2. Goals

1. **Activity calls send CT's target flags** on all six hosts when `ct` supports them:
   - read / write / edit → `--path=<path relative to the project root>`;
   - run → `--command=<program[ subcommand]>`;
   - search → `--pattern=<pattern>`.

   The target strings are exactly today's (`activityQuery` / `query_for` [V]). Only the argv form changes.
2. **`--path=` calls run in the detected project root**: the same root the relative path was computed against (6.2). `--command=`, `--pattern=` and every user-turn match keep `cwd = home`.
3. **User-turn live matches stay positional** (`-- <text>`), unchanged.
4. **Older CT keeps working:**
   - The existing `ct wisdom match --help` probe also tells CTI whether the target flags exist.
   - Without them, activity calls use today's positional form, byte-identical to today.
   - The answer is cached per `ct` path, and on Claude Code and Docker Agent also in `ct.json` under the binary `sig`.
5. **`SpawnLike` gains an optional `cwd`.** `nodeSpawnFn` uses it when given and falls back to today's home rule otherwise. OpenClaw passes its workspace root on `--path=` activity calls when it has one.
6. **Docs:** README's activity-mode known limit and the matching host README notes are rewritten for the new behaviour (6.6).

## 3. Non-goals

- A repo-scoped brief for OpenClaw. It is blocked on the host, because OpenClaw 2026.10.3 gives no project folder at `before_prompt_build` (`integrations/openclaw/tests/host/compatibility.json:27,29` [R]). Owner ruling, section 7.
- Any change to the target strings, the 290 activity vectors (`tests/fixtures/activity_targets.json` [R]), the activity rate rules, the golden blocks, or the user-turn query.
- A whole-brain fallback when a scoped `--path=` match returns nothing (owner ruling, section 7).
- A new verbose field, such as a target kind (owner-approved default, section 7).
- CT-side changes. The flags, scoping and help text already ship.
- The PR A follow-ups ledgered in #102's body (twin dedup into core, the Docker Agent prompt pre-fetch budget, the `fetch_bootstrap` clock argument, a long index line crowding statements).

## 4. Anti-goals (would make this a failure even if it "works")

- **An absolute path or the project root reaching CT's argv, a prompt, a log, a verbose record or a store.** The root is passed only as the child's process cwd. CT's stderr (scoped diagnostics can include configured directory paths [R]) stays unlogged, as today (Python ignores `proc.stderr`; core `match.ts` ignores `stderr` [V]). PR A's ruling still holds: never pass an absolute path to CT.
- **Wrong scope.** A `--path=` call must not run with a cwd other than the root its relative path was computed against. That would bind a different checkout, or none.
- **Breaker charges caused by CTI on an older CT.** CT before 3.8 rejects unknown flags with exit 1, the same code as a runtime error [R]. Sending flags without knowing they exist would trip the shared breaker and pause user-turn delivery too.
- **A changed delivery contract.** A changed target string, a repeated fact (rule 1) or a byte-unstable block (CONTRIBUTING step 4) would each count as a failure.
- **CTI widening or narrowing results itself (rule 8).** Scoping is CT's. CTI adds no fallback and does no filtering.

## 5. Alignment with INTENT.md

- **Rule 8:** CTI hands CT a better-typed query and lets CT scope it, adding no relevance logic. An empty scoped result is delivered as silence.
- **Rule 9:** the strings sent are unchanged: a root-relative path, a program and subcommand, or a search pattern. No home path leaves the machine, because the root goes only to cwd.
- **Rule 4:** an unsupported CT, an unsafe cwd and every new failure all degrade to today's call or to silence, never an error.
- **Rules 1, 3 and 5:** delivery, the ledger, labels and supersession handling are untouched. Only the query form and the spawn folder change.
- **Rule 7:** still reads only through `ct wisdom match`. No INTENT text changes. The glossary's description of match is still accurate.

## 6. Design

### 6.1 Capability probe: one probe, two answers

The existing probe already runs `ct wisdom match --help` and captures stdout:

- Python: `has_match_capability` keeps only `returncode == 0` (`ct_wisdom_live.py:68-84` [V]).
- TS adapters probe once per accepted path (`integrations/deepseek/src/wisdom-live/adapter.ts:323-347` [V]; OpenCode `adapter.ts:656` [V]; OpenClaw `wisdom/adapter.ts:381` [V]).

PR B reads the same stdout. A ct is **target-capable** when the probe exits 0 **and** stdout contains each of `--path`, `--command` and `--pattern`. CT pins this in `help_advertises_the_three_activity_flags` (CT `tools/tests/ct_wisdom_match.rs:331` [R]), and CT's issue #282 spec names the `--help` probe as the integrations' capability check [R]. No new spawn. The match is on the flag tokens as words (`--path` followed by a space, `=`, `<` or end of line), so a longer flag such as `--repo-path` can never satisfy it (builder's call, recorded).

**Memo and cache:**

| Where | Today | PR B |
|---|---|---|
| Python, in process | `_capability[path] = bool` [V] | `_capability[path]` stays a bool. Hermes's `_ct_warm` reads `_capability.get(path) is True`, and many tests seed it as a bool (`ct_wisdom_activity_delivery.py:226-235` [R]). The target answer goes in a **parallel** `_targets[path]` dict under the same lock, filled from the same probe and cleared by `reset_capability_cache()`. A new `has_target_flags(ct_path)` reads it. Timeout or spawn failure: neither dict is memoized, as today. |
| Claude Code and Docker Agent `ct.json` | `capable`, `brief`; bound to `path`, `sig` and `view`; merged by `write_ct_cache` (`ct_wisdom_da.py:368-392` [V]). Only the brief write passes a pre-probe `sig`; the match-probe write in `find_ct` does not (`ct_wisdom_cc.py:835-837`, `ct_wisdom_da.py:418-420` [V]). | A third field, `targets`, follows the same merge, miss-drop and `sig` rules. PR B adds a pre-probe `sig` to the **match-probe** write as well, so `capable` and `targets` are both stored only under the binary that answered (the `c0a6ff8` rule, extended). A record without `targets` is accepted; see "Targets unknown, capable cached" below. |
| TS adapters | DeepSeek: `probedPath` / `capabilityAbsent`, re-probes after a failed match (call at `deepseek adapter.ts:353`, re-probe line `:362` with its `!signal?.aborted` guard [V]). OpenCode: `probedPath`, reset only on a spawn-class outcome; returns `coreWisdomMatch` directly (`opencode adapter.ts:643-676` [V]). OpenClaw: a `capable` latch, cleared only by `resetDiscoveryAndProbeCaches` (`openclaw wisdom/adapter.ts:377-405`, `:452-455` [V]). | The probe that decides capability also records `targetFlags` for that `ct` path. Each adapter clears it wherever it clears its probe answer today. |

When `targets` is false or unknown, activity calls use today's positional argv, and nothing else changes.

**In-place downgrade: one rule for all six hosts** (Fable M1; extended to Claude Code and Docker Agent by re-review MINOR C). If `ct` is replaced at the same path by a build before 3.8, a stale "targets = yes" turns every activity call into exit 1. Each one charges the shared breaker, which then pauses user-turn delivery that CT fully supports, again in every pause window until restart (anti-goal 3). Rule: after an exit-class failure of a call that **carried a target flag**, forget the target answer for that `ct` path so the next call re-probes. The failing call itself is still charged once, as DeepSeek does today. The class is host-specific:

- TS hosts have one `timeout_or_exit` class, so they forget on it, guarded by `!signal?.aborted` as DeepSeek's line is;
- Python hosts have separate `timeout` and `exit` classes and forget on `exit` only. A pre-3.8 `ct` rejects the flag at once, and a timeout would needlessly send Hermes cold.

Per host:

- DeepSeek: the existing re-probe line, extended to clear `targetFlags`;
- OpenCode: `probedPath = null` plus `targetFlags` cleared, with the same abort guard;
- OpenClaw: `capable = null` and targets unknown, with `resetDiscoveryAndProbeCaches` also clearing targets, with the same abort guard;
- Hermes: pop the path from `_capability` and `_targets`;
- Claude Code and Docker Agent: drop `targets` from `ct.json` (keeping `capable` and `brief`) and from the in-process memo. The next activity call takes the "targets unknown" path below.

`sig` is not enough on its own for the last two. It is `[st_size, int(st_mtime)]` of the `ct` path (`ct_wisdom_da.py:323-328` [V]), so a downgrade behind a wrapper or shim at that path leaves it unchanged. The stale record would then live up to `CT_CACHE_MAX_AGE` (24 h, `ct_wisdom_da.py:70` [V]). `capable` and `brief` already share that weakness; PR B does not widen it.

**Targets unknown, capable cached** (Claude Code and Docker Agent; Fable MINOR 3, narrowed by re-review MINOR A). This is the first run after the CTI upgrade, or the run after the downgrade rule dropped `targets`: `ct.json` holds `capable: true` and no `targets`, and the in-process memo is empty in a fresh hook. **Only the activity call site asks for targets.** User-turn and brief callers accept a record without `targets` and never probe for it, so a cached `capable: true` still means no probe there, as today. Docker Agent's `find_ct(wdir, view, need_match)` is shared by the brief (`:500`), the user turn (`:783`) and activity (`:987`) and has no deadline (`ct_wisdom_da.py:405-425` [V]); Claude Code's is `find_ct(wdir, view, deadline)` (`ct_wisdom_cc.py:814-840` [V]). The plan widens both so that only the activity caller requests the targets probe. On the activity path, one spawn through `has_match_capability` gives both answers. Outcomes:

- probe answers capable → write `capable` and `targets` under the pre-probe `sig`, then use the answer;
- probe says not capable, contradicting the cache → write `capable: false` and skip as `capability_missing`, today's handling for a not-capable probe;
- probe timeout or spawn failure → **this call goes positional**, uncharged and unwritten. The next activity hook retries the probe. Today's call, not a skip. On Claude Code, "no deadline left for a probe plus the match" goes positional too. Docker Agent has no such branch: the probe's own timeout is the bound.

### 6.2 Argv and cwd per call

| Call | Target-capable `ct` | Otherwise |
|---|---|---|
| Activity read/write/edit | `… --path=<q>`, cwd = **project root** (if the safety check passes; else the right column) | `… -- <q>`, cwd = home (today) |
| Activity run | `… --command=<q>`, cwd = home | `… -- <q>`, cwd = home (today) |
| Activity search | `… --pattern=<q>`, cwd = home | `… -- <q>`, cwd = home (today) |
| User-turn live match | `… -- <text>`, cwd = home (unchanged) | same |

`<q>` is today's `activityQuery(activity)` / `query_for(activity)` [V], and `…` is today's prefix: `wisdom match --json --max N --exclude=<id>…`. The target is the last argument, and no `--` is sent with a flag target (CT rejects a positional mixed with a flag [R]).

**Which root.** The relative path is computed against `projectRoot(<session cwd>)`, the nearest marker directory above the session folder (`.git`, `package.json`, … `ROOT_MARKERS`), and not against the touched file's folder (`resolvePath`, `packages/ct-wisdom-core/src/activity.ts:752-779` [V]; Python `_resolve` / `normalize_path` [R]). `ct` must run in exactly that directory. Hosts compute it today and drop it. PR B keeps it:

- **TS:** `Activity` gains `root?: string`, set only by `buildActivity` for path verbs, taken from the **same** `resolvePath` call that produced the relative path (`activity.ts:752-776` [V]). `resolvePath` computes the root but does not return it today, so the plan widens its return value. There is no second `projectRoot` call, whose 30 s cache could expire in between. The builder sends a path only when a root exists (`resolvePath` returns null without one [V]), so a path activity always has a root. `reportActivity` builds the verbose record from `query` and `line` only (`activity.ts:1325-1342` [V]), so the root never reaches verbose.
- **Python:** `Activity` gains a sixth field, `root`, taken from the same `_resolve` call that produced the path (`ct_wisdom_activity.py:657-690` [R]), with a `None` default (`namedtuple(..., defaults=(None,))`), so the existing five-argument constructions and tests keep working (`ct_wisdom_activity.py:53`, `:931-952` [V]). Only `activity.key` is ever stored (`json.dumps(list(activity.key))`, `ct_wisdom_da.py:966`, `ct_wisdom_cc.py:982` [V]).
- **Same invocation, never rehydrated** (owner check, verified): the root lives only on the in-memory `Activity` that the match uses, inside the same hook invocation. On Claude Code, PostToolBatch builds the candidates and calls `match_wisdom` in one call (`ct_wisdom_cc.py:938-1025` [V]). On Docker Agent, `tool_response_transform` builds the activity and runs Phase B's `match_wisdom` in one call (`ct_wisdom_da.py:940-995` [V]); its stored `pending_live` is a user-turn match result, not an activity (written at `:830` as `{"query", "result"}`, consumed at `:961-963` [V]). On Hermes, the plan object holds the `Activity` itself (`_Prefetch.activity`, `ct_wisdom_activity_delivery.py:238-257` [V]) and the prefetch thread matches from it in the same process (`:298-324` [V]). The only stored part of an activity is its rate-rule `key`, for dedup. No code rebuilds an `Activity` from a stored key, and the plan must keep it that way: a match must never run from an `Activity` whose `root` was lost (a path activity without a root goes positional in home, 6.2).
- **Hermes:** the cwd is `project_root(session_cwd(task_id))`, the root Hermes's `_resolve` already makes paths relative to. It is not the `session_cwd` folder itself (`ct_wisdom_activity.py:740-762` [V]). Whatever folder `session_cwd` picks, the path and the cwd come from the same root. On a non-local terminal backend, `session_cwd` may name a remote folder. The root walk is local, so a remote path finds no local marker and no path is sent, as today. A same-named local folder could only bind if it holds a marker. In that case it also passes the safety check, which is the existing rule for relative paths (Fable nit; the Hermes pin is not on disk to check further).
- **Never serialized** (Fable MINOR 7): no code may format, `repr`, log or serialize a whole `Activity`, since a namedtuple `repr` would print `root`. Today none does; the plan keeps it that way.

This differs from PR A on purpose. The brief runs in the raw session folder, because CT resolves `--repo-path` by prefix, and PR A rejected a marker root for it (PR A spec section 9 [V]). A `--path=` value is root-relative, so its cwd must be that root.

**Safety check for the `--path=` cwd.** This reuses PR A's helper (`briefCwd`, `packages/ct-wisdom-core/src/brief.ts:98-112` [R]; Python `brief_cwd`, `ct_wisdom.py:476-492` [V]) with the root as the folder:

- the root is an absolute, existing directory;
- the `ct` path is absolute;
- every `CURATED_BRAIN_DIR` / `_DB` / `_CONFIG` present in the child's environment is absolute (empty counts as present).

Python checks `os.environ`, because `match_wisdom` passes no `env` [V]. TS checks the adapter's spawn env: DeepSeek and OpenCode pass `deps.env ?? process.env`, their spawn env (`adapter.ts:207`, `:364` [R]), and OpenClaw passes its env getter (6.3). If core `wisdomMatch` gets `kind: 'path'` and a `cwd` but no `env`, it **fails closed** to positional in home; it never defaults to `process.env`.

When the check fails, the call is sent **positionally in home**, byte-identical to today (confirmed by the owner; section 10).

**Enforced in one place** (Fable MINOR 4): the downgrade "a path kind without a safe root cwd goes positional in home" lives in the two shared entry points, not in six call sites. Those are Python `match_wisdom` (6.4) and core `wisdomMatch` (6.3), and each runs the safety check itself. So `match_wisdom(kind="path", cwd=None)` and core `wisdomMatch({kind: 'path'})` without a safe cwd can never emit `--path=` in home. Unit tests pin this at the shared layer.

### 6.3 Core and adapter interfaces (TS)

- `SpawnLike` gains `cwd?: string`. `nodeSpawnFn` uses `spec.cwd` when it is a non-empty string, and otherwise today's `env.HOME || env.USERPROFILE || '.'` (`spawn.ts:120` [V]). No other launcher behaviour changes.
- Core `matchArgs(query, max, exclude, kind?)`:
  - `kind ∈ {'path','command','pattern'}` emits `--<kind>=<query>` as the last argument;
  - no `kind` keeps today's `--`, `query`.
- Core `wisdomMatch(..., signal?, opts?: { kind?, cwd?, env? })`:
  - runs the safety check for `kind: 'path'` (6.2) and downgrades to positional when it fails, by omitting `cwd` so `nodeSpawnFn`'s own home rule applies (no `home` option is needed);
  - passes `kind` and `cwd` through to the spawn otherwise.
- **`cwd_gone` carrier** (Fable M2): `MatchOutcome` gains `'cwd_gone'` (`types.ts:42` [V]). `nodeSpawnFn` reports a missing cwd and a missing binary alike as `spawnError: true` with no errno: synchronously from the `catch` at `spawn.ts:132-135`, and asynchronously from `child.on('error')` at `:289-291` [V, re-review]. It also sets `spawnError` on output overflow (`:137-139`), where the child did start. So core `wisdomMatch`, which has both `ctPath` and `cwd`, decides it after a **launch** failure only: the **effective** spawn cwd (after any downgrade) is the root, `!isdir(cwd)` and `isfile(ctPath)` → `'cwd_gone'`; otherwise `'spawn'`. The plan gives the launch-failure paths a marker the overflow path lacks, so an overflow is never classed `cwd_gone`. A call downgraded to home is never `cwd_gone`. One implementation serves all three TS hosts.
  - `runActivityMatch` (`activity.ts:1250-1293` [V]) gets a branch for it: no `resetDiscoveryAndProbeCaches`, no breaker call, `failure: 'cwd_gone'`, and the rate key released like any no-delivery outcome.
  - DeepSeek's re-probe-after-failure line ignores `cwd_gone`.
- `HostAdapter.wisdomMatch(query, max, exclude, signal?, target?)` gains `target?: { kind, root?: string }`. The adapter owns the decision:
  - when `targetFlags` is true for the accepted path, it passes `kind`, and for a path kind the root as `cwd`, to core `wisdomMatch`, which runs the safety check (6.2). The adapter does no safety check of its own;
  - otherwise it calls exactly as today.
- `runActivityMatch` (`activity.ts:1245-1261` [V]) passes `target` from the activity's verb and root. Every wrapper on the way must forward it: OpenCode's `activityHost` wrapper forwards four arguments today (`integrations/opencode/src/wisdom-live/activity.ts:141` [R]) and would silently drop `target`. The section 8 per-host argv tests catch that.
- The user-turn engine call (`engine.ts` [R]) passes no target.
- **OpenClaw:** activity cwd comes from the tool-result middleware event (`host.ts:49-50` [R]). That is OpenClaw's own `<state>/workspace`, usually without a marker, so path activities are usually absent there, as today [R]. When the workspace does have a root, the generic path applies.
  - The adapter has no env of its own: `spawnFn` is injected, and the env is a getter (`openclaw/src/index.ts:162` [R]; Fable MINOR 5).
  - `index.ts` therefore passes the same env getter into the adapter's deps.
  - The adapter reads it per call and hands it to core `wisdomMatch`'s `env`, so the safety check sees exactly the env the child gets.

### 6.4 Python call sites

`match_wisdom(ct_path, text, max_n, exclude, kind=None, cwd=None)` is the shared, byte-identical module ×3. Its default keeps today's argv and home cwd. The three activity call sites pass `kind` from the verb, plus `cwd` (the activity root) for a path kind. `match_wisdom` runs the safety check; call sites do not:

- Hermes `ct_wisdom_activity_delivery.py:323-324`
- Claude Code `ct_wisdom_cc.py:1023-1024`
- Docker Agent `ct_wisdom_da.py:991-992`

(line numbers [R]). Each call site first checks `targets`, from `has_target_flags` or the `ct.json` field. `match_wisdom` runs the safety check itself (6.2). User-turn call sites are unchanged.

`cwd_gone` in Python: after an `OSError` on a call whose effective cwd (after any downgrade) was the root, `match_wisdom` returns `(None, "cwd_gone")` when `not os.path.isdir(cwd)` and `os.path.isfile(ct_path)`, and `(None, "spawn")` otherwise. The research pass found that every caller's failure handling (`_after_ct_failure` on Claude Code and Docker Agent, Hermes `_run_prefetch` and `_UNUSABLE_CLASSES`) falls through for an unknown class, with no charge and no reset [R]. Step 0 re-verifies that, and the plan adds an explicit `cwd_gone` skip where a host records skip reasons.

**The exception text is never logged** (Fable MINOR 7). Python's `OSError` for a missing cwd carries the absolute root in its message. `match_wisdom` keeps swallowing it, as today (`ct_wisdom_live.py:139-140` [V]), and returns only the class. Outer handlers that log with `exc_info=True` (`ct_wisdom_activity_delivery.py:334-335`, `ct_wisdom_cc.py:1030-1031`, `ct_wisdom_da.py:1097` [V, re-review]) must never receive it. The TS core already discards the spawn error. Test fakes with the four-argument `match_wisdom(path, text, max_n, exclude)` signature gain the keyword arguments (`docker-agent/tests/_support.py:98` [V]; others [R]).

### 6.5 Results, failures and the breaker

- **JSON:** the shape is identical for every form (`{schema, gate, entries, corrections}`). Scoped items may add `band` and `area` [R], and the parsers already ignore unknown keys (`_normalize_item` [V]; `parseMatchStdout` [V]). The `gate` label differs on the activity path, and verbose records it as today.
- **stderr:** activity calls add `wisdom_two_stage_audit`, and `--path=` may add `wisdom_scoped_diagnostic` lines [R]. Both are ignored, as stderr is today.
- **Exit codes:** unchanged: 0 on success, including zero hits and every fallback; 1 on error [R]. Failure classes and breaker accounting are unchanged. The probe guard (6.1) is what keeps an older CT from producing new exit-1s.
- **Scoped empty:** silence, recorded as `zero_hits` like any empty match (owner ruling 4).
- **Root gone before the spawn → `cwd_gone`, silent.** The root passes the check, then is removed before `ct` starts, so the spawn fails on its missing cwd. The class is `cwd_gone` only when all three hold: the call set `cwd`, that directory no longer exists (`not isdir(cwd)`), and the `ct` binary is still a file (`isfile(ct_path)`). The binary check is needed because a missing cwd and a missing binary raise the same `ENOENT` / `FileNotFoundError` in Node and Python (owner check). `cwd_gone` means no breaker charge, no `ct.json` drop, and no discovery or probe reset. Every other spawn error, including a vanished binary, keeps today's `spawn` handling: `ct.json` is dropped and discovery and probe caches are reset. Carriers: core 6.3, Python 6.4. Why: today's `spawn` rule would wipe caches and re-run discovery's blocking walk for what is a project-folder event, and PR A's brief rule (`exit`) would charge the shared breaker. Either would break the "today's call or silence" anti-goal. (Builder-check call, owner-confirmed.)
- **CT `Unresolved` scope** (a configured-checkout collision, a symlink tie, or an unusable areas file): CT runs the query unscoped, exits 0 and adds stderr lines [R]. For CTI this is the same as `NoPrefix`: delivered as today, stderr ignored.
- **Latency:** activity mode is a two-stage query, and the `--path=` form also loads the brain config and binds a checkout [R]. The 3 s match budget and the shared breaker stay **unchanged**. Plan Step 0 times target-flag calls against message calls, cold and warm, on a scratch brain of realistic size. Activity mode is live only for the `external:qwen/qwen3-embedding-4b` profile under the raw scheme (CT `src-tauri/src/wisdom_match.rs:88-131` [V, re-review]; the stub's floors are `#[cfg(test)]` only, `:172-195`). The embed stub does no embedding call and never enters activity mode in a release `ct`, so it cannot measure this (Fable MINOR 6). The timing therefore uses that profile, and includes `--path=` against a bound checkout. That needs an API key for the external profile and a scratch brain embedded under it. If either is unavailable, Step 0 stops and asks the owner how to proceed. If target-flag p95 is close to the budget, or above CT's 1.5 s delivery-log cut-off (`SKIP_AFTER`, CT `tools/src/delivery_log.rs:16` [V, re-review]), the numbers go to the owner before the plan builds on them. CTI does not retune the budget on its own.

### 6.6 Docs and releases

- **README "Known limits":** replace the activity-mode bullet (`README.md:288-293` [V]) with the new behaviour:
  - activity calls use CT's activity mode on CT 3.8+;
  - path activity is scoped to the configured project on CT 3.14+;
  - concept-level reach needs a calibrated activity floor for the brain's embedding profile [R];
  - on Windows, scoping is unverified, because CT's own scoped tests are POSIX-only [R]. Also on Windows, a running `ct` whose cwd is the project root blocks renaming or removing that folder for the call's short life (standard Windows behaviour; Fable nit).

  Also extend the existing "Long-lived hosts keep the brief-probe answer…" bullet to cover the target-flag answer.
- **Host READMEs** carrying the same #282 note: OpenCode `:77-80`, Claude Code `:140-142`, DeepSeek `~:137`, and OpenClaw `:149-153` (OpenClaw scoping only when its workspace has a project marker) [R].
- **Releases:** each changed integration gets a version bump and a CHANGELOG entry (CONTRIBUTING step 7 [V]).

## 7. Owner rulings (2026-11-28; do not re-ask)

1. **Probe:** the target flags are detected from `ct wisdom match --help`, cached per `ct` path (and in `ct.json` under `sig` on Claude Code and Docker Agent). Fall back to `-- <text>` on CT < 3.8.
2. **Cwd and flags:** only `--path=` calls run with `cwd = <detected project root>`, the root the relative path was computed against. `--command=`, `--pattern=` and user-turn matches keep `cwd = home`. `--command=` and `--pattern=` are still sent as flags on activity calls when `ct` supports them. Only user-turn live matches keep positional `--`.
3. **OpenClaw:** add `SpawnLike.cwd` generically, and let OpenClaw pass its workspace root when it has one on activity. A repo-scoped OpenClaw brief is dropped from PR B as blocked on OpenClaw 2026.10.3.
4. **Scoped empty:** this is the intended outcome. No whole-brain fallback when a repo-scoped `--path=` match returns empty (silence is rule 4; scoping is CT's, rule 8).
5. **Review ladder:** same as PR A: Fable 5.2 design + code review and `/code-review` (high). GLM waived.
6. **Approved defaults:**
   - an unsafe root cwd means no scoping, as today (6.2);
   - verbose records are unchanged, with the root and `ct`'s stderr never logged;
   - the README #282 limit and the matching host notes are updated (6.6).

## 8. Tests (CONTRIBUTING step 4)

- **Probe parse**, Python and each TS adapter:
  - exit 0 with all three flags → targets;
  - exit 0 missing any one → no targets;
  - non-zero exit → not capable, as today;
  - timeout or spawn failure → not memoized (Python), and no latch (TS);
  - one spawn serves both answers;
  - negatives: help text where each flag appears only as a longer flag (`--path-prefix`, `--command-line`, `--pattern-file`) → no targets. These are the cases a naive substring check would wrongly pass; `--repo-path` is not one, since it doesn't contain `--path`;
  - positive on real clap output (`--path <PATH>`, as CT prints it);
  - Hermes: `_capability[path]` stays a bool, and `_ct_warm()` is true after a probe on a target-capable `ct` (Fable MINOR 1).
- **Argv and cwd**, per host, with fakes or stubs (`docker-agent/tests/host/fake_ct.py`, `opencode/tests/fixtures/ct-stub.mjs`, `openclaw/tests/e2e/stub-ct.cjs` [R]), one case per row of the 6.2 table:
  - target-capable: read/edit/write → `--path=<q>` last, no `--`, cwd = root; run → `--command=<q>`, cwd = home; search → `--pattern=<q>` (pattern only), cwd = home;
  - not target-capable: every activity → `-- <q>`, cwd = home, byte-identical to today;
  - user turn → `-- <text>`, cwd = home, on both kinds of `ct`.
- **Shared-layer enforcement:** `match_wisdom(kind="path")` and core `wisdomMatch({kind: 'path'})` with no cwd, or with an unsafe one, emit positional `--` in home, never `--path=`.
- **Safety check:** a relative `ct` path, or a relative or empty brain-path variable → a positional call in home. A root that no longer exists at check time → a positional call in home. A root removed between the check and the spawn → silent `cwd_gone` (no breaker charge, no cache or discovery reset), in Python and in each TS adapter. The `ct` binary removed with the root still present → today's `spawn` (cache drop, rediscovery). Both removed → `spawn`. Assert all three.
- **Root consistency:**
  - a nested project ("nested: nearest root" vector, `tests/fixtures/activity_targets.json:886` [R]) sends `--path=src/x.ts` with cwd = the nested root, not the session folder;
  - Hermes: a session folder nested inside a project (`repo/sub`) sends the path relative to `repo` with cwd = `repo`, never cwd = `repo/sub`.
- **Leak checks:** the root, and any absolute path, never appear in argv, verbose records, debug lines or stores. Assert by grepping argv and records for the root string, and by capturing debug logging during the `cwd_gone` and `spawn` cases (the Python `OSError` text carries the root; Fable MINOR 7).
- **CC/DA `ct.json`:**
  - `targets` is persisted and merged with `capable` and `brief`;
  - a record without `targets` probes once, on the activity path only; the user turn and the brief accept it without probing (Docker Agent: a slow `--help` on the user turn never spends `PROMPT_BUDGET`);
  - an exit-class failure of a flag call drops `targets` (keeping `capable` and `brief`), and the next activity call re-probes;
  - a `sig` change drops it, and a miss write drops it;
  - a binary replaced during the match probe stores neither `capable` nor `targets` (the `c0a6ff8` rule, extended to the match probe);
  - `capable` cached with `targets` missing: a capable probe writes both; a not-capable probe writes `capable: false` and skips; a probe timeout, a spawn failure or no budget sends this call positionally, with no charge and no write.
- **Core:**
  - `spawn.test.ts`: `cwd` honoured, and absent → today's home rule;
  - `matchArgs` with and without `kind`;
  - `runActivityMatch` passes `target`, and the engine passes none;
  - `wisdomMatch` maps a launch failure with the effective cwd = root, that root gone and `ct` present to `'cwd_gone'`, and anything else to `'spawn'`: an output overflow with the root gone, and a call downgraded to home, are never `'cwd_gone'`. `kind: 'path'` with a `cwd` and no `env` → positional in home. `runActivityMatch` on `'cwd_gone'` makes no reset and no breaker call.
- **In-place downgrade (all six hosts)** (Fable M1, re-review MINOR C): with "targets = yes" cached, `ct` replaced by a stub without the flags (on Claude Code and Docker Agent, a wrapper whose `sig` does not change):
  - the first flag call fails and is charged once;
  - the next call re-probes and goes positional;
  - with sequential calls, the breaker never reaches three failures from this cause (calls already in flight may each fail once before the answer is forgotten);
  - `cwd_gone` does not trigger a re-probe; on Python hosts, a `timeout` does not either; on TS hosts, an aborted call does not.
- **Rule tests:**
  - exactly-once across randomized sessions with activity, extending the existing `test_exactly_once*.py` / `exactly-once.test.ts` so that some sessions run target-capable;
  - blocks byte-identical across re-renders;
  - no superseded fact (CTI renders only what CT returned, as in PR A section 8).
- **Unchanged pins:** the activity-vector and golden-block suites stay green, and so does the shared-script parity test. The tests that pin today's argv or cwd are updated deliberately, never deleted:
  - Hermes `tests/test_ct_wisdom_live.py:84-98`;
  - core `unit.test.ts:47-70`;
  - DeepSeek `test_wisdom_live_adapter.ts:261-264` and `tests/e2e/e2e.sh:879,918-919`;
  - OpenCode `test_wisdom_activity.ts:285,414` and `test_wisdom_hooks.ts:299`;
  - OpenClaw `test_adapter.ts:160`, `test_index.ts:59,152`, `fake_host.ts:52,67` and `tests/e2e/stub-ct.cjs:32` [R].
- **E2E** on a scratch profile and scratch brain (CONTRIBUTING step 5), never the live brain, against a real `ct` built from CT `main`:
  - **Claude Code, scoping proof** (Fable M3). The release `ct` opens the gate only for `external:qwen/qwen3-embedding-4b` or `CURATED_EMBED_STUB=constant8`. The stub embeds every text in the same direction, so all facts tie, and a wrong cwd is silently unscoped (CT `src-tauri/src/wisdom_match.rs:88-131`, `src-tauri/src/embedder/mod.rs:219-236`, `tools/src/queries.rs:983-1019` [V, re-review]). So "the foreign-hub fact is never delivered" proves nothing on its own.

    This is a **new harness** (re-review MINOR B): there is no Claude Code e2e today (e2e folders exist only for DeepSeek, OpenCode, Hermes and OpenClaw), and CTI does not use `CURATED_EMBED_STUB` anywhere yet. It drives `ct_wisdom_cc.py` with synthetic PostToolBatch payloads under a scratch HOME, started from a cwd that is not the checkout. Steps:
    - run with `CURATED_EMBED_STUB=constant8` on a scratch brain with one configured checkout (`wisdom.areas_paths`), an org hub, a repo fact, and a foreign-hub fact;
    - put a transparent tap in front of `ct` (the pattern at `integrations/deepseek/tests/e2e/e2e.sh:609-611, 681` [V, re-review]). The tap records argv, stdout and stderr, as DeepSeek's does, **plus `$PWD`**. Assert on CT's raw JSON and on the recorded cwd;
    - a read of a file in the checkout: the tap's cwd is the checkout root, and every raw item in `entries` carries `band` with one of `area`, `repo` or `org` (CT `src-tauri/src/wisdom_match.rs:143-149` [V, re-review]). Corrections never carry `band`, so they are not asserted. This is the deterministic proof of binding;
    - an unscoped control, run as a separate session in a folder outside the checkout with its own marker: a file with the same name gives `entries` items with no `band`;
    - a session folder nested inside the configured checkout, with its own marker, still binds. A wrong cwd still inside the checkout would also give `band`, so this case configures an area covering only the nested subtree and asserts `band: "area"`;
    - a shell command goes through `--command=` with the tap's cwd = home;
    - the verbose log and the debug log never contain the checkout path.

    Opt-in, gated like the other hosts' real-`ct` e2e runs. The PR body records that it ran, with the `ct` build.
  - **OpenClaw:** through `tests/e2e/run.sh` with the stub ct: `--command=` on shell activity, positional on user turns, and the old-CT stub (no flags in `--help`) staying positional.

## 9. Approaches considered

- **Flags per kind, with `--path=` run in the detected root and the capability read from the existing `--help` probe (chosen).** It gets scoping and activity mode with no new spawn, and an older CT is untouched.
- **Absolute `--path=`, cwd unchanged:** rejected. The absolute path would reach CT's embedder (rule 9; PR A ruling "never pass an absolute path to CT"), and it can bind a different checkout than the session's [R].
- **Run every match in the root:** rejected (owner ruling 2). Only `--path=` depends on cwd [R], so moving the others adds churn without changing results.
- **Send the flags and treat exit 1 as "not supported," then retry positionally:** rejected. Exit 1 also means a runtime error [R], each miss would spend a spawn out of the 3 s budget, and the breaker would count it.
- **A separate probe for the target flags:** rejected. The same `--help` stdout answers it.
- **Recompute `projectRoot` at call time instead of keeping it on the activity:** rejected. The 30 s cache usually agrees, but a marker created between build and call could silently change the binding. Keeping the build-time root ties the cwd to the exact root the path came from.

## 10. Left to the builder

- Helper names, placement inside the shared-script import rules, and how each TS adapter stores `targetFlags`.
- **My call, flagged for the owner's read:** when the safety check fails, the `--path=` call goes positional in home rather than `--path=` in home. A relative path in home could bind an unexpected configured checkout under home (CT resolves `src/x` to `~/src/x` [R]), and positional is exactly today's call.
- **Minor/patch bumps** per integration, and the CHANGELOG wording.
- Whether CT 3.8–3.13 (flags but no scoping) needs a README line. Behaviour there is activity mode, unscoped, like today's scope.
- **Builder-check calls (rev 1), confirmed by the owner 2026-11-28:**
  - the probe's word-boundary flag match (6.1);
  - the silent `cwd_gone` class (6.5);
  - the Step 0 latency check, with an owner decision point if it is close (6.5);
  - Hermes cwd = `project_root(session_cwd)` (6.2).
- **Rev 3 calls (Fable review), for the owner's read:**
  - the in-place downgrade rule: forget the probe answer after an exit-class failure of a flag call (6.1, M1);
  - `cwd_gone` decided in core `wisdomMatch` and Python `match_wisdom` (6.3, 6.4, M2);
  - the opt-in, tap-based scoping e2e on the embed stub (8, M3);
  - targets-unknown on Claude Code and Docker Agent sends the call positional rather than skipping it (6.1, MINOR 3);
  - Windows keeps the same behaviour as POSIX, with a README note rather than a positional-only rule on win32 (6.6).
- **Rev 4 calls (Fable delta re-review), for the owner's read:**
  - the downgrade rule extended to Claude Code and Docker Agent: an exit-class failure of a flag call drops `targets` from `ct.json`, because `sig` misses a downgrade behind a wrapper (6.1, MINOR C). It is now one rule on six hosts. Python hosts forget on `exit` only; TS on `timeout_or_exit` unless aborted (NIT 1);
  - only the activity call site asks for the targets probe; user-turn and brief callers accept a record without `targets` (6.1, MINOR A);
  - the Claude Code scoping e2e is a new harness, with a cwd-recording tap and an area-band nested case (8, MINOR B).
