# Activity targets: `--path=` / `--command=` / `--pattern=`, and `--path=` run in the project root (CTI PR B)

**Date:** 2026-11-28
**Status:** Approved by the owner 2026-11-28 (rev 2: owner checks folded into 6.2 and 6.5; builder-check calls in section 10 confirmed). Next: the Fable 5.2 design review. The plan is written after it, because its findings could change the 6.1–6.3 interfaces every plan task builds on.
**Depends on:** CT `ct wisdom match` activity-target flags (CT v3.8.0+, scoped `--path=` from v3.14.0, delivery-log `target` kind from v3.21.0). Tested against a `ct` built from CT `main` (v3.21.0, `c0959527`).
**Follows:** CTI PR A (#102, `b9c944f`), whose spec lists this work as its non-goals (`docs/superpowers/specs/2026-11-27-session-brief-labels-design.md` sections 3 and 7 [V]).

Evidence marks: `[V]` = read on disk in this repo at `main` `b9c944f`; still current at `217aade`, which adds only #101's INTENT.md rule 7 edit. `[R]` = from a read-only research pass: CT claims at CT `origin/main` `c0959527` (v3.21.0), and CTI claims not re-read for this draft. The plan's Step 0 re-verifies every `[R]` claim before code is written.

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
| Python, in process | `_capability[path] = bool` [V] | The same memo also keeps `targets` (bool). A new `has_target_flags(ct_path)` reads it. Timeout or spawn failure: not memoized, as today. |
| Claude Code and Docker Agent `ct.json` | `capable`, `brief`; bound to `path`, `sig` and `view`; merged by `write_ct_cache` (`ct_wisdom_da.py:368-392` [V]) | A third field, `targets`, follows the same merge, miss-drop and `sig` rules. It is written from the same probe as `capable`, using the pre-probe `sig` (the PR A fix in `c0a6ff8` [V]). A record without `targets` is accepted, and only the missing answer is probed. |
| TS adapters | `probedPath` / `capabilityAbsent` latch [V] | The probe that sets `probedPath` also records `targetFlags` for that path. The existing re-probe after a failed match (`deepseek adapter.ts:349-360` [V]) refreshes both, so an in-place downgrade drops back to positional. |

When `targets` is false or unknown, activity calls use today's positional argv, and nothing else changes.

### 6.2 Argv and cwd per call

| Call | Target-capable `ct` | Otherwise |
|---|---|---|
| Activity read/write/edit | `… --path=<q>`, cwd = **project root** (if the safety check passes; else the right column) | `… -- <q>`, cwd = home (today) |
| Activity run | `… --command=<q>`, cwd = home | `… -- <q>`, cwd = home (today) |
| Activity search | `… --pattern=<q>`, cwd = home | `… -- <q>`, cwd = home (today) |
| User-turn live match | `… -- <text>`, cwd = home (unchanged) | same |

`<q>` is today's `activityQuery(activity)` / `query_for(activity)` [V], and `…` is today's prefix: `wisdom match --json --max N --exclude=<id>…`. The target is the last argument, and no `--` is sent with a flag target (CT rejects a positional mixed with a flag [R]).

**Which root.** The relative path is computed against `projectRoot(<session cwd>)`, the nearest marker directory above the session folder (`.git`, `package.json`, … `ROOT_MARKERS`), and not against the touched file's folder (`resolvePath`, `packages/ct-wisdom-core/src/activity.ts:752-779` [V]; Python `_resolve` / `normalize_path` [R]). `ct` must run in exactly that directory. Hosts compute it today and drop it. PR B keeps it:

- **TS:** `Activity` gains `root?: string`, set only by `buildActivity` for path verbs. The builder sends a path only when a root exists (`resolvePath` returns null without one [V]), so a path activity always has a root. `reportActivity` builds the verbose record from `query` and `line` only (`activity.ts:1325-1342` [V]), so the root never reaches verbose.
- **Python:** `Activity` gains a sixth field, `root`, with a `None` default (`namedtuple(..., defaults=(None,))`), so the existing five-argument constructions and tests keep working (`ct_wisdom_activity.py:53`, `:931-952` [V]). Only `activity.key` is ever stored (`json.dumps(list(activity.key))`, `ct_wisdom_da.py:966`, `ct_wisdom_cc.py:982` [V]).
- **Same invocation, never rehydrated** (owner check, verified): the root lives only on the in-memory `Activity` that the match uses, inside the same hook invocation. On Claude Code, PostToolBatch builds the candidates and calls `match_wisdom` in one call (`ct_wisdom_cc.py:938-1025` [V]). On Docker Agent, `tool_response_transform` builds the activity and runs Phase B's `match_wisdom` in one call (`ct_wisdom_da.py:940-995` [V]); its stored `pending_live` is a user-turn match result, not an activity (written at `:830` as `{"query", "result"}`, consumed at `:961-963` [V]). On Hermes, the plan object holds the `Activity` itself (`_Plan.activity`, `ct_wisdom_activity_delivery.py:243-249` [V]) and the prefetch thread matches from it in the same process (`:298-324` [V]). The only stored part of an activity is its rate-rule `key`, for dedup. No code rebuilds an `Activity` from a stored key, and the plan must keep it that way: a match must never run from an `Activity` whose `root` was lost (a path activity without a root goes positional in home, 6.2).
- **Hermes:** the cwd is `project_root(session_cwd(task_id))`, the root Hermes's `_resolve` already makes paths relative to. It is not the `session_cwd` folder itself (`ct_wisdom_activity.py:740-762` [V]). Whatever folder `session_cwd` picks, the path and the cwd come from the same root.

This differs from PR A on purpose. The brief runs in the raw session folder, because CT resolves `--repo-path` by prefix, and PR A rejected a marker root for it (PR A spec section 9 [V]). A `--path=` value is root-relative, so its cwd must be that root.

**Safety check for the `--path=` cwd.** This reuses PR A's helper (`briefCwd`, `packages/ct-wisdom-core/src/brief.ts:98-112` [R]; Python `brief_cwd`, `ct_wisdom.py:476-492` [V]) with the root as the folder:

- the root is an absolute, existing directory;
- the `ct` path is absolute;
- every `CURATED_BRAIN_DIR` / `_DB` / `_CONFIG` present in the child's environment is absolute (empty counts as present).

Python checks `os.environ`, because `match_wisdom` passes no `env` [V]. TS checks the adapter's spawn env.

When the check fails, the call is sent **positionally in home**, byte-identical to today (my call; see section 10).

### 6.3 Core and adapter interfaces (TS)

- `SpawnLike` gains `cwd?: string`. `nodeSpawnFn` uses `spec.cwd` when it is a non-empty string, and otherwise today's `env.HOME || env.USERPROFILE || '.'` (`spawn.ts:120` [V]). No other launcher behaviour changes.
- Core `matchArgs(query, max, exclude, kind?)`:
  - `kind ∈ {'path','command','pattern'}` emits `--<kind>=<query>` as the last argument;
  - no `kind` keeps today's `--`, `query`.
- Core `wisdomMatch(..., signal?, opts?: { kind?, cwd? })` passes these through to the spawn.
- `HostAdapter.wisdomMatch(query, max, exclude, signal?, target?)` gains `target?: { kind, root?: string }`. The adapter owns the decision:
  - when `targetFlags` is true for the accepted path, it sends `kind`, plus `cwd = root` for a path kind that passes the safety check;
  - otherwise it calls exactly as today.
- `runActivityMatch` (`activity.ts:1245-1261` [V]) passes `target` from the activity's verb and root.
- The user-turn engine call (`engine.ts` [R]) passes no target.
- **OpenClaw:** activity cwd comes from the tool-result middleware event (`host.ts:49-50` [R]). That is OpenClaw's own `<state>/workspace`, usually without a marker, so path activities are usually absent there, as today [R]. When the workspace does have a root, the generic path applies. No host-specific code beyond passing `target` through its adapter.

### 6.4 Python call sites

`match_wisdom(ct_path, text, max_n, exclude, kind=None, cwd=None)` is the shared, byte-identical module ×3. Its default keeps today's argv and home cwd. The three activity call sites pass `kind` from the verb, plus `cwd` (the activity root, when the safety check passes):

- Hermes `ct_wisdom_activity_delivery.py:323-324`
- Claude Code `ct_wisdom_cc.py:1023-1024`
- Docker Agent `ct_wisdom_da.py:991-992`

(line numbers [R]). Each call site first checks `targets`, from `has_target_flags` or the `ct.json` field. User-turn call sites are unchanged. Test fakes with the four-argument `match_wisdom(path, text, max_n, exclude)` signature gain the keyword arguments (`docker-agent/tests/_support.py:98` [V]; others [R]).

### 6.5 Results, failures and the breaker

- **JSON:** the shape is identical for every form (`{schema, gate, entries, corrections}`). Scoped items may add `band` and `area` [R], and the parsers already ignore unknown keys (`_normalize_item` [V]; `parseMatchStdout` [V]). The `gate` label differs on the activity path, and verbose records it as today.
- **stderr:** activity calls add `wisdom_two_stage_audit`, and `--path=` may add `wisdom_scoped_diagnostic` lines [R]. Both are ignored, as stderr is today.
- **Exit codes:** unchanged: 0 on success, including zero hits and every fallback; 1 on error [R]. Failure classes and breaker accounting are unchanged. The probe guard (6.1) is what keeps an older CT from producing new exit-1s.
- **Scoped empty:** silence, recorded as `zero_hits` like any empty match (owner ruling 4).
- **Root gone before the spawn:** the root is checked, then removed, before `ct` starts, so the spawn fails because its cwd is missing. When a spawn error happens on a call that set `cwd`, that directory no longer exists (`not isdir(cwd)`), **and** the `ct` binary is still a file (`isfile(ct_path)`), the call is **silent**. Both checks are needed because a missing cwd and a missing `ct` binary raise the same `ENOENT` / `FileNotFoundError` in Node and Python (owner check). A vanished binary therefore keeps today's `spawn` handling: `ct.json` is dropped and discovery and probe caches are reset. It gets a new skip reason, `cwd_gone`: no breaker charge, no `ct.json` drop, no discovery or probe reset. Every other spawn error keeps today's `spawn` handling. This is my call. Today's `spawn` rule would wipe caches and re-run discovery's blocking walk for what is a project-folder event, and PR A's brief rule (`exit`) would charge the shared breaker. Either one would break the "today's call or silence" anti-goal.
- **Latency:** activity mode is a two-stage query, and the `--path=` form also loads the brain config and binds a checkout [R]. The 3 s match budget and the shared breaker stay **unchanged**. Plan Step 0 times target-flag calls against message calls on a scratch brain of realistic size, with the same `ct` build as the e2e. If target-flag p95 is close to the budget, or above CT's 1.5 s delivery-log cut-off (`SKIP_AFTER`, CT `tools/src/delivery_log.rs` [R]), the numbers go to the owner before the plan builds on them. CTI does not retune the budget on its own.

### 6.6 Docs and releases

- **README "Known limits":** replace the activity-mode bullet (`README.md:288-293` [V]) with the new behaviour:
  - activity calls use CT's activity mode on CT 3.8+;
  - path activity is scoped to the configured project on CT 3.14+;
  - concept-level reach needs a calibrated activity floor for the brain's embedding profile [R];
  - on Windows, scoping is unverified, because CT's own scoped tests are POSIX-only [R].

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
  - one spawn serves both answers.
- **Argv and cwd**, per host, with fakes or stubs (`docker-agent/tests/host/fake_ct.py`, `opencode/tests/fixtures/ct-stub.mjs`, `openclaw/tests/e2e/stub-ct.cjs` [R]), one case per row of the 6.2 table:
  - target-capable: read/edit/write → `--path=<q>` last, no `--`, cwd = root; run → `--command=<q>`, cwd = home; search → `--pattern=<q>` (pattern only), cwd = home;
  - not target-capable: every activity → `-- <q>`, cwd = home, byte-identical to today;
  - user turn → `-- <text>`, cwd = home, on both kinds of `ct`.
- **Safety check:** a relative `ct` path, or a relative or empty brain-path variable → a positional call in home. A root that no longer exists at check time → a positional call in home. A root removed between the check and the spawn → silent `cwd_gone` (no breaker charge, no cache or discovery reset), in Python and in each TS adapter. The `ct` binary removed with the root still present → today's `spawn` (cache drop, rediscovery). Both removed → `spawn`. Assert all three.
- **Root consistency:**
  - a nested project ("nested: nearest root" vector, `tests/fixtures/activity_targets.json:886` [R]) sends `--path=src/x.ts` with cwd = the nested root, not the session folder;
  - Hermes: a session folder nested inside a project (`repo/sub`) sends the path relative to `repo` with cwd = `repo`, never cwd = `repo/sub`.
- **Leak checks:** the root, and any absolute path, never appear in argv, verbose records, debug lines or stores. Assert by grepping argv and records for the root string.
- **CC/DA `ct.json`:**
  - `targets` is persisted and merged with `capable` and `brief`;
  - a record without `targets` probes once;
  - a `sig` change drops it, and a miss write drops it;
  - a binary replaced during the probe stores no `targets` (the `c0a6ff8` rule).
- **Core:**
  - `spawn.test.ts`: `cwd` honoured, and absent → today's home rule;
  - `matchArgs` with and without `kind`;
  - `runActivityMatch` passes `target`, and the engine passes none.
- **In-place downgrade (TS):** a failed match re-probes, and with no flags it goes back to positional.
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
  - **Claude Code:** a scratch brain with one configured checkout, `wisdom.areas_paths`, an org hub, and a fact on a foreign hub matching the same file. A read of a file in the checkout delivers the repo or org fact and never the foreign-hub fact; a shell command still delivers through `--command=`; the verbose log never contains the checkout path.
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
