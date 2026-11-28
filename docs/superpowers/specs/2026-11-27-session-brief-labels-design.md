# Session-start brief + provenance/kind labels (CTI PR A)

**Date:** 2026-11-27
**Status:** Implemented (feat/session-brief, 2026-11-28). Reviewed (Fable 5.2: APPROVE WITH NITS on rev 4, nits folded inline; rev 4: Fable delta re-review folded, 1 MAJOR / 3 MINOR / nits; rev 3: owner ruling A on rule 6; rev 2: folds Fable 5.2 design review, REQUEST CHANGES, 5 MAJOR / 7 MINOR / nits, 2026-11-27)
**Depends on:** curated-thoughts #404 (`ct recall` eligibility + provenance + `kind`) and #405 (`ct wisdom brief`). PR A is tested against a `ct` built from CT `main` once both merge; until then, against `feat/wisdom-brief`.
**Followed by:** CTI PR B (real `--path=`/`--command=`/`--pattern=` activity delivery, `wisdom match` spawned in the project root).

Evidence marks: `[V]` = read on disk in this repo at `origin/main` 50e095e (2026-11-27), or in CT on `feat/wisdom-brief` 8f3aebb4.

## 1. Why

Owner goal: a high-signal CT wiki ("sharper memory") whose relevant parts reach agents automatically ("intuitive wisdom"). Today session start is a guess and breaks two rules:

- Every host's session start asks `ct recall` for the top 3 facts matching a fixed seed phrase (`SEED_QUERY`, `integrations/hermes/scripts/ct_wisdom.py:58` [V]), plus the cwd basename on the Python hosts only (`query_for`, `:207-226` [V]). There is no conversation yet, so a project's rules and traps can lose to whatever matches the seed words.
- The session-start block shows no provenance (rule 5) and, on a CT before #404, may include a superseded fact (rule 3). README "Known limits" records this (`README.md:253-278` [V]).
- Labels are dropped before rendering even where CT sends them: Python `_normalize_item` keeps id/title/text/supersedes/provenance/score only (`ct_wisdom_live.py:93-114` [V]); `recall_wiki` keeps `(title, text, id)` (`ct_wisdom.py:269-285` [V]); TS `recallWiki`/`parseRecall` keep id/title/text [V]. The TS core live renderer prints no provenance at all (`packages/ct-wisdom-core/src/render.ts:39-62` [V]), a rule 5 gap on DeepSeek, OpenCode and OpenClaw live delivery.

CT now has `ct wisdom brief`: the project's standing statements (repo hub + company hub), tier-ordered (rule+trap, decision, lesson, untyped), fitted to a size cap, with a covered-topics index, and no query or embedding (CT spec `specs/2026-11-28-wisdom-brief/spec.md` [V]). Rule 8 says relevance is CT's job; this PR makes CTI use it.

## 2. Goals

1. **Session start uses `ct wisdom brief`** on all six hosts (Hermes, Claude Code, Docker Agent, DeepSeek Harness, OpenCode, OpenClaw), with `ct` spawned in the **session folder** so CT resolves the repo hub. Falls back to today's `ct recall` path on a CT without `brief`, and on a brain with no hubs configured (`scope: "none"`, rule 10).
   OpenClaw (no project folder at session start) gets the company-only brief in PR A (owner ruling A2, 6.2).
2. **Every renderer labels every fact** with provenance and, when present, kind: session start (brief and recall fallback), live delivery (Python and TS core), and activity delivery.
3. **Parsers keep the fields** (`source_type`, `provenance`, `kind`) through to the renderer: Python live/recall and all bootstrap parsers. (The TS core match parser already passes `kind` through, `packages/ct-wisdom-core/src/types.ts:10-15` [V].)
4. **Docs:** INTENT rule 7 + glossary list `ct wisdom brief` and say CT now logs deliveries; README "Known limits" drops the closed session-start limit (and fixes the stale "autonomous-work delivery" host list: OpenClaw has it, `README.md:147` [V]).

## 3. Non-goals (PR B or later)

- Activity delivery's real `--path=`/`--command=`/`--pattern=` flags and running `ct wisdom match` in the project root (PR B).
- Any change to `packages/ct-wisdom-core/src/spawn.ts` / `SpawnLike` (a launcher `cwd`), and moving `wisdom match` onto it (PR B). A repo-scoped brief for OpenClaw, if a session-start folder is found, is also PR B.
- Per-host `--max-chars` tuning: not needed, all session-start caps are 2500 (6.5).
- Rendering `verified` (owner ruling, 6).
- `kind:` on deposits, write-side value filter, Librarian kind-tagging (later, CT-side).

## 4. Anti-goals (would make this a failure even if it "works")

- A home path or username leaving the machine, or appearing in a prompt, log, verbose record or store (rule 9). The brief runs with cwd = session folder and **no** `--repo-path` value; the folder and the brief's stderr are never logged or stored (CT does not cover config-derived paths in stderr, CT spec 3.1 [V]).
- CTI ranking, filtering or re-ordering what the brief returns (rule 8). The brief's order and fit are rendered as-is; CTI only drops ids already in context (rule 1).
- A repeated fact (rule 1) or a byte-unstable block across re-renders (CONTRIBUTING step 4).
- Blowing a host's hook budget (Claude Code SessionStart 15 s, `integrations/claude-code/hooks/hooks.json` [V]).
- Falling back to the seed-phrase recall when the brief answered "nothing standing" for a configured brain (that reintroduces the guess the brief replaces). An unconfigured brain (`scope: "none"`) is different: rule 10 requires it keep today's session start, so it falls back (6.1).

## 5. Alignment with INTENT.md (AGENTS.md rule 2)

- **Serves:** rule 1 (exactly-once: brief ids join the bootstrap ledger like recall ids), rule 3 (no superseded fact: CT's eligibility arms), rule 4 (nothing to say → nothing), rule 5 (provenance on every delivered fact, now including session start and TS live), rule 8 (CT orders and fits; CTI renders), rule 9 (no path in argv or prompt), rule 10 (an unconfigured brain keeps today's behaviour).
- **Departure, rule 7** (`INTENT.md:175-183` [V]): rule 7 lists only `ct recall` and `ct wisdom match` as the commands CTI reads through, and calls them read-only. This PR adds `ct wisdom brief`, and CT now appends delivery audit rows (ids only) for brief and match. Human approval: owner ruling CT OR-4 (CT spec §8, 2026-11-27 [V]: "the later CTI PR amends CTI's glossary and rule 7"). The amendment text is in 6.6.
- **Departure, rule 6** (`INTENT.md:164-170` [V]): "fixed limits on size and count". Today's start count is k=3; the brief is bounded by size (CT `--max-chars` 2200 inside the host's 2500 cap) with no count. **Owner ruling A (2026-11-27): size only.** Standing rules and traps are not similarity guesses; a count cap would drop short, high-value rules while budget remains. Rule 6 is amended in this PR (6.6); the `ct recall` fallback keeps its k=3 count.

## 6. Design

### 6.1 Capability probe and fallback

- Probe: `ct wisdom brief --help`; exit 0 = capable (CT spec 3.1 [V]). An older CT rejects the unknown subcommand with a positive exit code.
- Memo per resolved `ct` path, like the existing `wisdom match --help` memo (`ct_wisdom_live.py:58-85` [V]): exit 0 → "yes"; a **positive** exit code → "no"; a timeout, spawn error, or signal kill (negative/null code) → not memoized.
- Hermes, DeepSeek, OpenCode and OpenClaw are long-lived processes: an in-memory memo per `ct` path (one extra `--help` spawn per process; owner-confirmed). On OpenClaw a definite "no" is a normal answer: it takes the recall path and must not call `fail()` or tick the circuit breaker (`openclaw/src/wisdom/bootstrap.ts:159-169` [V]).
- Claude Code and Docker Agent hooks are fresh processes per event. Persist the answer in the existing `ct.json` cache (`ct_wisdom_cc.py:675-756`, `ct_wisdom_da.py:281-335` [V]) as a field `brief: true|false` beside `capable`, keyed by the binary `sig = [size, mtime]` (`_file_sig`, `ct_wisdom_cc.py:679-684` [V]), so upgrading `ct` invalidates it.
  - Today `read_ct_cache` rejects a record without a bool `capable` (`ct_wisdom_cc.py:706`; DA `:313` [V]), and `write_ct_cache` / `write_ct_miss` overwrite the whole record (`:716`, `:744` [V]). Change: `capable` and `brief` are each independently optional (absent = unknown → probe that one); `write_ct_cache` merges into the existing record only when `path`, `sig` and `view` all match an unexpired record (else replaces it); `write_ct_miss` keeps replacing the whole record (`find_ct` reads the cache before a miss, `ct_wisdom_cc.py:763-766` [V]; keeping the old path would serve a `ct` discovery just failed to find; cost: one 3 s re-probe later). A `sig` change drops both fields. Docker Agent has no miss writer.
  - On Claude Code, SessionStart does not use `ct.json` today (`render_bootstrap` calls `discover_ct` directly, `ct_wisdom_cc.py:343-349` [V]); it starts reading and writing the `brief` field. When there is no data dir (`CLAUDE_PLUGIN_DATA` unset) there is no cache: probe each time (budget below still fits).
- Decision table at session start:

| Probe | Brief call | Action |
|---|---|---|
| yes | exit 0, `schema == 1`, `scope != "none"`, statements non-empty | render brief (6.5) |
| yes | exit 0, `schema == 1`, `scope != "none"`, statements empty (even if `index.text` is non-empty, e.g. only area facts exist) | render nothing (rule 4). No recall fallback. *Call:* an index-only block is not rendered (no fact to deliver). |
| yes | exit 0, `schema == 1`, `scope == "none"` (no hub configured; `wisdom_brief.rs:426` [V]) | today's `ct recall` path, with labels (rule 10: an unconfigured brain keeps today's behaviour), **only if `RECALL_TIMEOUT` (5 s) still fits before the host deadline** (on DA `user_prompt_submit`, the match after it must fit too). Otherwise "not started" for the recall: no attempt counted, no breaker tick; the next eligible hook retries. |
| yes | exit 0 but unparseable JSON, or `schema != 1` | parse error: final, exactly like today's recall parse error on that host (`ct_wisdom.py:241`; `openclaw/src/wisdom/bootstrap.ts:192` [V]) |
| yes | non-zero exit / timeout / spawn error | today's failed-recall handling on that host (not memoized; retry rules unchanged). No recall fallback in the same attempt. |
| no | — | today's `ct recall` path, with labels (6.3) |
| unknown and the hook may not probe (DA `user_prompt_submit`, below) | — | not started: no attempt counted, no breaker tick; the next eligible hook does it |
| probe timeout / spawn error / signal | — | today's failure handling (not memoized) |

  *Call, recorded:* no recall fallback after a failed brief: a capable CT that fails the brief will almost always fail recall too, and the extra spawn risks the hook budget.

- Budgets (worst case, uncached):
  - Claude Code SessionStart (15 s hook, `hooks.json` [V]): identity probe 3 + brief probe 3 + brief 5 = **11 s**; not-capable path 3 + 3 + recall 5 = 11 s. The `scope=="none"` path would be 3 + 3 + 5 + 5 = 16 s uncached (13 s with the probe cached), so its recall is gated: it starts only when ≥ 5 s remain before a 14 s internal deadline (1 s margin under the hook); otherwise not started. On Claude Code that means **no session-start block for that session**: `render_bootstrap` runs only from SessionStart (`ct_wisdom_cc.py:343,385` [V]) and its result, even `""`, is stored as `bootstrap_block` and replayed on `compact` (`:401,429-438` [V]). This is rule 4 (fail quiet); do NOT add a late bootstrap to UserPromptSubmit. It only happens on an unconfigured brain with an uncached probe (with the probe cached, 3 + 5 + 5 = 13 s fits).
  - Docker Agent `before_llm_call` (20 s): 3 + 3 + 3 + 5 = 14 s fits; with the `scope=="none"` recall 19 s. `before_llm_call` has no deadline today (only `user_prompt_submit` has `PROMPT_BUDGET`, `ct_wisdom_da.py:665` [V]), so PR A adds an **18 s internal deadline** under the 20 s hook; the `scope=="none"` recall starts only if ≥ 5 s remain. "Not started" maps onto the existing `bootstrap_retry` path: the session stays pending and is retried on the next model call. *Call:* when `user_prompt_submit` gets `scope=="none"`, it records a per-session `brief_scope_none` flag in the DA session store, so `before_llm_call` goes straight to recall instead of running the brief a second time.
  - Docker Agent `user_prompt_submit` (`PROMPT_BUDGET` 8 s under a 10 s hook, `ct_wisdom_da.py:73` [V]): today cached recall 5 + match 3 = 8; an unknown `brief` would make it 11-17 s. **This hook never probes.** If `brief` is unknown in `ct.json`, it skips the bootstrap prefetch (no attempt counted, no breaker tick) and still runs its match; `before_llm_call` probes and fetches. If `brief` is known yes, the prefetch runs the brief (5 s) in place of recall; a `scope=="none"` answer does NOT run recall here (5 + 5 + 3 = 13 s > 8 s): it is left to `before_llm_call` (not started, no attempt counted, no breaker tick).
  - OpenClaw `before_prompt_build` (20 s): fits. Hermes / DeepSeek / OpenCode: the brief replaces recall at the same 5 s timeout plus one memoized probe per process; the builder records each host's arithmetic in the plan.

### 6.2 Working directory = the session's folder (no `--repo-path`)

- Session start spawns `ct wisdom brief --json` with `cwd = <session cwd>` and no `--repo-path`. CT defaults `--repo-path` to `.`, canonicalizes it and resolves the repo hub by longest prefix of its configured checkout paths, so a checkout without `.git` or other markers still resolves (CT spec 3.1-3.2 [V]). CT never echoes the value (CT spec 3.1 [V]). The folder is never an argument. *Owner-confirmed call:* the raw session folder, not a marker-detected project root (CTI's `project_root` would drop marker-less checkouts CT can resolve).
- The session cwd is used only when ALL hold; otherwise spawn with cwd = home as today (CT then returns the company-only brief with a `scope_reason`, CT OD-4 [V]). Never pass a path.
  - it is an absolute path to an existing directory;
  - the resolved `ct` path is absolute (Python accepts a relative hit from `shutil.which`, `ct_wisdom.py:181-194` [V]; a relative `ct` would resolve against the repo and could run a repo-planted binary);
  - none of `CURATED_BRAIN_DIR`, `CURATED_BRAIN_DB`, `CURATED_BRAIN_CONFIG` (`integrations/hermes/scripts/ct_env.py:42-44`; CT `resolve_brain_paths` [V]) is set to a relative path (it would resolve against the repo and read a repo-planted brain). The check runs on the environment actually passed to the child (DeepSeek/OpenCode pass `wisdomEnv`, not `process.env`).
- Session cwd per host at session start:

| Host | Source at session start | Status |
|---|---|---|
| Hermes | `session_info` `cwd` (already read by `query_for`, `ct_wisdom.py:207-226` [V]) | available |
| Claude Code | SessionStart payload `cwd` (`render_bootstrap(view, payload.get("cwd"))`, `ct_wisdom_cc.py:343-360` [V]) | available |
| Docker Agent | payload `cwd` passed to `ensure_boot_entries` (`ct_wisdom_da.py:449-466` [V]) | available |
| OpenCode | `Session.directory`: `chat.message` awaits `sessionKind(sessionID)`, which fills the `kinds` cache with `directory`, BEFORE `renderBootstrap` (`opencode/src/wisdom-live/hooks.ts:89-115`, `adapter.ts:395-425` [V]). Pass `sessionDirectory(sessionID)` into the bootstrap render. | available |
| DeepSeek | `agent.session.header.cwd` read with the existing `sessionCwd` (`deepseek/src/wisdom-live/activity.ts:164-180` [V]) from the `assembleCtx.agent` the section `text()` receives (`deepseek/src/index.ts:288-292` [V]). **[U], evidence both ways:** the section callback gets `{ agent: Agent; scope: Agent; signal? }` and the 2026-09-30 DSH design says reaching `session.header.cwd` "would need new service injections in the render path" (`docs/superpowers/specs/2026-09-30-wisdom-auto-inclusion-dsh-design.md:30-32,84-88` [V]); the later activity work reads `exec.agent.session.header.cwd` on the same `Agent` type [V]. The pinned DSH host source is not on disk, so the spec cannot settle it. Design: read it defensively via `sessionCwd(assembleCtx.agent)`; `null` → home → company-only. The scratch-profile e2e records which one happens; the README states the result. Either outcome is safe. | verify in e2e |
| OpenClaw | none. `before_prompt_build` `AgentCtx`/`PromptBuildEvent` carry no cwd (`openclaw/src/host.ts:13-40` [V]); the only cwd OpenClaw gives is on tool-result events and is OpenClaw's own `<state>/workspace` (`host.ts:49-50`; `docs/superpowers/specs/2026-10-17-openclaw-autonomous-work-wisdom-design.md:165-168` [V]). | **company-only in PR A** (owner ruling A2) |

- Spawn mechanics:
  - Python: `subprocess.run(..., cwd=<session cwd>)` for the brief call only.
  - DeepSeek / OpenCode: their own `spawnSync` options (`RECALL_OPTION_BASE`, `cwd: homedir()`, `deepseek/src/wisdom.ts:161-168` [V]); pass `cwd: <session cwd>` for the brief call. Both `wisdom.ts` files stay twins.
  - OpenClaw: session start goes through core `nodeSpawnFn` (`openclaw/src/wisdom/bootstrap.ts:171-195` [V]), which always spawns in home (`packages/ct-wisdom-core/src/spawn.ts:120` [V]). **Owner ruling A2:** `spawn.ts` and `SpawnLike` are NOT changed in PR A. OpenClaw calls the brief with home cwd and gets the company-only brief; README says so. If Step 0 finds the pinned OpenClaw host passes a `workspaceDir` on `before_prompt_build`, record it as a PR B input, do not use it in PR A.
- The recall fallback keeps today's cwd (home) and query; PR A changes only its parsing and labels.
- The session folder is read once, at the first render; the rendered block is frozen per session (6.5), so a later cwd change in the same session does not change the brief.

### 6.3 Labels (owner ruling)

- Format, appended after the title/marker on the title line, everywhere a fact is rendered:
  ` (provenance: <p>)` then, only when CT sent a kind, ` (kind: <k>)`.
  Example: `**Never force-push main** <!-- ct-fact:abc --> (provenance: user_stated) (kind: rule)`.
- `<p>` is CT's vocabulary verbatim (`PROVENANCE_VOCAB`: `librarian_inferred`, `user_stated`, `user_confirmed`, `immutable_document`, CT `wisdom_match.rs:47-52` [V]); the field is `source_type` in brief/recall items and `provenance` in match items (CT `recall_item`, `wisdom_match.rs:340-360` [V]; `WisdomItem.provenance`, `:142` [V]). **Behaviour change:** a value outside `PROVENANCE_VOCAB` (or missing/blank) renders `unlabeled`. Today only missing/blank gives `unlabeled` and any other string renders verbatim (`ct_wisdom_live.py:268`, `ct_wisdom_activity.py:1001`, TS `renderActivityBlock` [V]). The allowlist is what makes the 33-unit bound true. The shared golden fixture uses `"stated"`, which is outside the vocabulary (`tests/fixtures/make_activity_blocks.py:29,40,43,46` [V]); those cases move to `user_stated` and one case pins an out-of-vocabulary value → `unlabeled`. A future CT vocabulary word renders `unlabeled` until CTI adds it (safe direction).
- `<k>` ∈ `rule|decision|lesson|trap` (CT `kind_for`, `wisdom_match.rs:290` [V]); anything else → omit the kind label (CTI does not invent kinds). Absent on CTs before #404.
- `verified` is **not** rendered. Reason: `user_confirmed` already tells the model a person confirmed it, and rendering it would need CT to raise `ITEM_OVERHEAD` from 80 to 90. Rule 5 ("agent-written facts are never presented as verified") holds: a `librarian_inferred` fact is never labelled anything but `librarian_inferred`.
- Size contract: CT budgets each brief statement as `title + text + id + 80` UTF-16 units (CT spec 3.4 [V]); markup 25 + provenance label ≤ 33 + kind label ≤ 17 = 75. The 25 already contains the whole marker literal (`<!-- ct-fact:` + ` -->`), the `**…**` title wrap, the separating space and the newline; the id inside the marker is CT's separate `+ id` term (CT spec 3.4 derivation [V]). So CT's `--max-chars` packing covers marker + labels and cannot overshoot the host cap per item. The pin applies to the renderers that render brief statements: Python `render_block`, DeepSeek/OpenCode `renderBlock`, OpenClaw `renderBootstrapBlock` — a unit test in each pins worst-case markup (longest provenance + `decision`) ≤ 80 units + id. Live, activity and correction forms never render brief statements and are not bound by it (their `— supersedes ct-fact:<sid>` / correction forms run 95-118 + |sid|, `ct_wisdom_live.py:273-274`, `ct_wisdom_activity.py:1002-1003`, `render.ts:56-60` [V]); their existing per-turn caps apply.
- Order inside a title line: `(provenance: …) (kind: …)` then any existing `— supersedes …` clause (labels before supersedes, everywhere, including the shared golden fixture).
- Label values are sanitized the same way titles are (`strip_forged` and the existing text sanitizer) so a stored value cannot forge a marker.
- Placement keeps each renderer's existing order of marker/title (`marker_first` for DA deferred, `ct_wisdom_live.py`; marker-first in the activity renderer, `ct_wisdom_activity.py:988-1010` [V]); only the label suffix is added.
- Do not merge item dicts in a way that collides with CTI's own `kind` key in verbose records (`ct_wisdom_verbose.py:133-157`, which means entry|correction [V]; TS `VerboseMatched.kind`, `verbose.ts:62-71` [V]). Keep CT's statement kind under a distinct internal name (e.g. `fact_kind`) inside CTI; verbose records may add it as a separate field.

### 6.4 Renderers and parsers touched

| Surface | Today | PR A |
|---|---|---|
| Python `render_block` (Hermes/CC/DA session start) `ct_wisdom.py:320-366` [V] | `**{title}** <!-- ct-fact:{id} -->\n{text}`, no labels | labels; brief statements in CT order; index line (6.5) |
| TS `recallWiki` / `parseRecall` (DeepSeek/OpenCode `wisdom.ts:534-582`; OpenClaw `bootstrap.ts`) [V] | keep id/title/text | keep `source_type`, `kind` (recall fallback is labelled too) |
| TS brief parse (new, DeepSeek/OpenCode/OpenClaw) | — | `statements[]` with `source_type`, `kind`; `index.text`; `scope`; `schema` |
| Docker Agent boot store `boot_entries` `ct_wisdom_da.py:231-235,568-583` [V] | 3-string lists `(title, text, id)` or the store is invalid | new shape (6.5) |
| Python `recall_wiki` parse `:269-285` [V] | keeps title/text/id | keeps `source_type`, `kind` |
| Python live `_normalize_item` / `render_live_block` `ct_wisdom_live.py:93-114,278-331` [V] | provenance only | + kind |
| Python activity `render_activity_block` `ct_wisdom_activity.py:988-1010` [V] | provenance only | + kind (golden fixture updated) |
| TS DeepSeek/OpenCode `renderBlock` `deepseek/src/wisdom.ts:68-97`, twin in `opencode/src/wisdom.ts` [V] | no labels | labels; brief; index line |
| TS OpenClaw `renderBootstrapBlock` `openclaw/src/wisdom/bootstrap.ts:61-87` [V] | no labels | labels; brief; index line |
| TS core live `renderBlock` `packages/ct-wisdom-core/src/render.ts:84-110` [V] | no provenance | provenance + kind |
| TS core activity `renderActivityBlock` `activity.ts:1170-1196` [V] | provenance | + kind (shared golden fixture `tests/fixtures/activity_blocks.json`) |

- The nine shared Python scripts (`tests/tools/test_shared_script_parity.py:49-66` [V]) stay byte-identical across `integrations/{hermes,claude-code,docker-agent}/scripts/` (`tests/tools/test_shared_script_parity.py` [V]); `ct_wisdom_activity.py` must not import live/verbose/delivery modules (same test).
- DeepSeek and OpenCode `wisdom.ts` stay twins (they differ only in comments today [V]).

### 6.5 Rendering the brief

- Heading unchanged (`## Curated Thoughts — relevant memory`, `ct_wisdom.py:316` [V]) so nothing keyed on it breaks.
- Statements in the order CT returned, each `**{title}** <!-- ct-fact:{id} --> (provenance: …) (kind: …)\n{text}` (or the host's existing per-item shape plus labels).
- Then, if `index.text` is non-empty, one line: the sanitized `index.text` verbatim (CT pre-renders it, CT spec 3.5 [V]). It carries no `ct-fact` marker (it is not a fact; the ledger only counts markers). *Owner-confirmed call:* it stays verbatim even when the host dropped an already-in-context id, so its "`<k>` shown" can over-count by the dropped ids; CTI never rewrites CT text.
- `band` is not rendered (CT already ordered repo before company in tiers 1-3).
- A brief whose statements were all dropped as already in context renders nothing, index line included.
- Ids already in context are dropped before rendering where the host does that today (DA `render_bootstrap`, `ct_wisdom_da.py:442-446` [V]); ids feed `bootstrap_ids` / the bootstrap memo exactly as recall ids do (rule 1).
- Size: all three session-start caps are 2500 (`ct_wisdom.py:62`, `deepseek/src/wisdom.ts:7`, `openclaw/src/wisdom/bootstrap.ts:21` [V]), so every host calls with CT's default `--max-chars` (2200) and no host passes `--max-chars`. The host's hard cap stays as a backstop; Hermes drops an over-length section (`ct_wisdom.py:324-326` [V]), so the renderer reserves the index line's length inside the cap before fitting statements and renders the index line plainly (CT budgets it at exactly `+2`; no `_..._` wrap, which would eat the slack). `index.text` is plain text from CT (CT spec 3.5 [V]) but carries user-authored hub and area names, so it is sanitized exactly like fact text (forged-marker strip, the host's frame sanitizer, collapsed to one line) and otherwise unchanged; the reserve uses the post-sanitize length (the TS sanitizer can grow `{{`). If a host's backstop cap ever has to cut a brief, it drops whole trailing statements; it never cuts the index line or a statement mid-line. This applies to the brief only; the recall fallback keeps today's truncate-the-first-overflow rule (`ct_wisdom.py:353-362` [V]).
- Docker Agent store: `boot_entries` items become `[title, text, id, provenance, kind]` (provenance/kind as rendered strings, `""` when absent), plus a store-level `boot_index` string. Old 3-string items still load and render as `unlabeled` with no kind and no index. `STORE_VERSION` is unchanged (old readers are replaced in the same release; a mixed-version reader never sees the new shape because the store is per-install). DA's re-render at `before_llm_call` (`ct_wisdom_da.py:568-583` [V]) uses the stored labels and index so bytes are identical across turns.
- Byte-stability: CT's brief is deterministic for the same brain and args (CT spec 3.6 [V]); the existing memo/replay paths (CC `compact` replay, Hermes `WisdomMemo`, Docker Agent boot store, DeepSeek/OpenCode memo keyed by agent/session id, OpenClaw `BootstrapMemo`) keep the first rendered block for the session, so re-renders stay identical. Memo keys stay as today (session/agent), not the folder.

### 6.6 Docs

- INTENT rule 7 (`INTENT.md:175-183` [V]): add `ct wisdom brief` to the read-only commands, and note that CT records deliveries of `ct wisdom brief` and `ct wisdom match` in its own audit log (ids only) — CTI still never writes to the brain (CT OR-4 [V]). Glossary (`:80-82` [V]): session start uses `ct wisdom brief`, falling back to `ct recall` on an older CT.
- INTENT rule 6 (`:164-170` [V]): reword the first sentence so the session-start limit reads as a fixed size limit (for Hermes: 2500 chars), with a count limit only on the `ct recall` fallback (3 facts) and on each live delivery (unchanged: at most 2 facts and 1200 chars). Keep "Never raise a limit to make up for weak matching" and the *Why* unchanged. This is an owner-made intent change (AGENTS.md rule 3).
- CTI PR #101 also edits rule 7. Whichever merges second rebases; PR A's edit is a separate sentence to keep the conflict trivial.
- README "Known limits": remove the session-start provenance/superseded limit (closed when CT ≥ the release containing #404/#405 is installed; say so, since an older CT still uses the recall fallback); add "OpenClaw's session start gets the company-only brief (no project folder at session start)" and, if the e2e finds it, the DeepSeek equivalent; "a CT without `ct wisdom brief`, or a brain with no hubs configured, keeps the seed-phrase recall at session start"; fix the autonomous-work host list (add OpenClaw).
- Release hygiene (CONTRIBUTING step 7): each touched integration gets a version bump, CHANGELOG entry, README row.

## 7. Owner rulings (2026-11-27; do not re-ask)

- Rule 6: session start from `ct wisdom brief` is bounded by size only (CT `--max-chars` inside the host cap, no count); the `ct recall` fallback keeps k=3. INTENT rule 6 amended in this PR (6.6).

- Two PRs: A (this) then B (activity flags + match cwd).
- A2 (supersedes the earlier ruling A once the builder check showed OpenClaw has no project folder at session start): `packages/ct-wisdom-core/src/spawn.ts` untouched in PR A; OpenClaw gets the company-only brief until PR B.
- `ct` runs in the raw session folder (not a marker-detected root); brief frozen per session; `index.text` verbatim; per-process probe memo on long-lived hosts; PR A may merge before CT releases #404/#405 (recall fallback covers an older CT), and the PR body names the `ct` build its e2e ran against.
- Labels ` (provenance: X) (kind: Y)`, no `verified`.
- Cache the brief probe in Claude Code's (and Docker Agent's) `ct.json`, invalidated by the binary `sig` on upgrade.
- Review rungs: Fable 5.2 design + code review and `/code-review` (high), as for the CT PRs (GLM rung waived by the owner); recorded in the PR body.
- Never pass an absolute path to CT.

- Rule 7 amendment approved via CT OR-4 (section 5).

## 8. Tests (CONTRIBUTING step 4)

- Per host, with fake/stub `ct` (Python fakes; `docker-agent/tests/host/fake_ct.py`, `opencode/tests/fixtures/ct-stub.mjs`, `openclaw/tests/e2e/stub-ct.cjs` [V]), every row of the decision table (6.1): capable + statements → brief rendered; capable + empty → nothing, no recall call; capable + index-only → nothing; `scope == "none"` → recall with labels when the budget allows, "not started" (no attempt, no breaker tick) when it does not (CC deadline, DA `user_prompt_submit`); unparseable / `schema != 1` → parse error; capable + error → no recall call; not capable → recall with labels; probe timeout or signal kill → not memoized; OpenClaw "no" → no breaker tick; DA `user_prompt_submit` with unknown `brief` → no probe, no attempt counted.
- Spawn assertions: brief spawned with `cwd == session folder` (or home when the folder is missing/relative/not a directory; always home on OpenClaw) and argv exactly `["wisdom","brief","--json"]`; argv never contains a path. Adds brief-call cases beside the tests that pin `cwd == ~` for session start (`hermes/tests/test_ct_wisdom.py:370-385` [V]); recall-fallback cwd unchanged.
- Core spawn: no change; existing `spawn.test.ts` stays green untouched.
- CC/DA cache: `brief` field persisted; a record without `capable` or without `brief` is accepted and probes only the missing one; the PostToolBatch `find_ct` write preserves `brief` when `path`/`sig`/`view` match; a miss write drops it; a changed `sig` drops both; no data dir → probe each time.
- cwd safety: relative `ct` path, or a relative brain-path variable → home cwd; the session folder and the brief's stderr never appear in logs, verbose records or stores.
- Docker Agent: old 3-item `boot_entries` load as `unlabeled`; re-render at `before_llm_call` is byte-identical with labels and index.
- Labels: the three brief renderers, worst-case markup ≤ 80 UTF-16 units + id; out-of-vocabulary provenance → `unlabeled`; labels before any supersedes clause; unknown kind omitted; forged marker in a label is stripped; CTI's verbose `kind` unchanged.
- Golden: `tests/fixtures/activity_blocks.json` updated once and passing for Python and TS.
- Rule tests: exactly-once across randomized sessions including bootstrap-from-brief ids (extend existing `test_exactly_once*.py` / `exactly-once.test.ts`); byte-identical re-render; no superseded fact at render time, asserted three separate ways: (a) unit: CTI renders exactly the ids CT returned, never adds or re-surfaces one (brief and recall fallback); (b) e2e on CT ≥ #404/#405: neither `brief` nor the `recall` fallback delivers a superseded, expired or forgotten fact; (c) pre-#404 CT: documented limitation only (CTI does no filtering of its own, rule 8). For (b) the e2e seeds a superseded hub fact (and its successor) in the scratch brain and asserts the superseded id is absent from the rendered block; unit tests assert CTI renders only what CT returned; the recall fallback on a pre-#404 CT is documented as the remaining gap.
- Parity test and activity-vector tests stay green.
- e2e on a scratch profile with a scratch brain (CONTRIBUTING step 5), never the live brain: one host per language (Claude Code + OpenClaw) end-to-end against a real `ct` built from CT `main`.

## 9. Approaches considered

- **Two PRs, A then B (chosen):** A closes the session-start rule 3/5 gap and the TS live provenance gap sooner; B isolates the activity-flag plumbing and match spawn changes for review.
- One PR with everything: one review, but six hosts × three behaviours in one diff.
- Optional `cwd` on the shared TS launcher in PR A for OpenClaw (ruling A): first chosen, then replaced by A2 when the builder check showed OpenClaw's `before_prompt_build` has no cwd and its only cwd is OpenClaw's own workspace, so the change would not buy a repo brief in PR A.
- PR A without touching the TS spawn, OpenClaw company-only until B (A2): **chosen**.
- Absolute `--repo-path` for OpenClaw: rejected (path-handling rule).
- Marker-detected project root as the cwd: rejected; drops marker-less checkouts CT can resolve by prefix.
- Skip the probe and treat clap's exit 2 on an unknown subcommand as "not capable" (one spawn fewer): not taken; the owner agreed the `--help` probe, and caching makes its cost ~once a day.

## 10. Left to the builder

- Exact helper/function names, module placement of the brief call (respecting the shared-script import rules), and per-host deadline wiring.
- Hermes / DeepSeek / OpenCode hook-budget arithmetic (6.1), recorded in the plan.
- CHANGELOG wording and version numbers.
