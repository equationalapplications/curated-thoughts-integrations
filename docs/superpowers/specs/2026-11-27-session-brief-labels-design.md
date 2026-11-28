# Session-start brief + provenance/kind labels (CTI PR A)

**Date:** 2026-11-27
**Status:** Draft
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

1. **Session start uses `ct wisdom brief`** on all six hosts (Hermes, Claude Code, Docker Agent, DeepSeek Harness, OpenCode, OpenClaw), with `ct` spawned in the **project root** so CT resolves the repo hub. Falls back to today's `ct recall` path on a CT without `brief`.
   OpenClaw (no project folder at session start) gets the company-only brief in PR A (owner ruling A2, 5.2).
2. **Every renderer labels every fact** with provenance and, when present, kind: session start (brief and recall fallback), live delivery (Python and TS core), and activity delivery.
3. **Parsers keep the fields** (`source_type`, `provenance`, `kind`) through to the renderer.
4. **Docs:** INTENT rule 7 + glossary list `ct wisdom brief` and say CT now logs deliveries; README "Known limits" drops the closed session-start limit (and fixes the stale "autonomous-work delivery" host list: OpenClaw has it, `README.md:147` [V]).

## 3. Non-goals (PR B or later)

- Activity delivery's real `--path=`/`--command=`/`--pattern=` flags and running `ct wisdom match` in the project root (PR B).
- Any change to `packages/ct-wisdom-core/src/spawn.ts` / `SpawnLike` (a launcher `cwd`), and moving `wisdom match` onto it (PR B). A repo-scoped brief for OpenClaw, if a session-start folder is found, is also PR B.
- `--max-chars` tuning per host beyond what is needed to fit each host's cap (see 5.5).
- Rendering `verified` (owner ruling, 6).
- `kind:` on deposits, write-side value filter, Librarian kind-tagging (later, CT-side).

## 4. Anti-goals (would make this a failure even if it "works")

- A home path or username leaving the machine, or appearing in a prompt (rule 9). The brief runs with cwd = project root and **no** `--repo-path` value.
- CTI ranking, filtering or re-ordering what the brief returns (rule 8). The brief's order and fit are rendered as-is; CTI only drops ids already in context (rule 1).
- A repeated fact (rule 1) or a byte-unstable block across re-renders (CONTRIBUTING step 4).
- Blowing a host's hook budget (Claude Code SessionStart 15 s, `integrations/claude-code/hooks/hooks.json` [V]).
- Falling back to the seed-phrase recall when the brief answered "nothing standing" (that reintroduces the guess the brief replaces).

## 5. Design

### 5.1 Capability probe and fallback

- Probe: `ct wisdom brief --help`; exit 0 = capable (CT spec 3.1 [V]). An older CT rejects the unknown subcommand (non-zero).
- Memoize per resolved `ct` path, like the existing `wisdom match --help` memo (`ct_wisdom_live.py:58-85` [V]): a definite yes/no is memoized; a timeout or spawn error is not.
- Hermes, DeepSeek, OpenCode and OpenClaw are long-lived processes: an in-memory memo per `ct` path is enough (one extra `--help` spawn per process; owner-confirmed).
- Claude Code and Docker Agent hooks are fresh processes per event. Persist the result in the existing `ct.json` cache (`ct_wisdom_cc.py:675-756`, `ct_wisdom_da.py:281-335` [V]) as a new field next to `capable` (e.g. `brief: true|false`). The cache is keyed by the binary's `sig = [size, mtime]` (`_file_sig`, `ct_wisdom_cc.py:679-684` [V]), so upgrading `ct` invalidates it; no 24 h stale "no brief" after an upgrade. A cache record written by the old CTI (no `brief` field) means "unknown → probe".
- Decision table at session start:

| Probe | Brief call | Action |
|---|---|---|
| capable | exit 0, statements non-empty | render brief |
| capable | exit 0, empty statements | render nothing (CT said nothing standing; rule 4). No recall fallback. |
| capable | non-zero / timeout / bad JSON | treat exactly like today's failed recall on that host (not memoized; retry rules unchanged). No recall fallback in the same attempt. |
| not capable | — | today's `ct recall` path, with labels (5.3) |
| probe timeout / spawn error | — | today's failure handling (not memoized) |

  *Builder's call, recorded:* no recall fallback after a failed brief, because a capable CT that fails the brief will almost always fail recall too, and the extra spawn risks the hook budget.

- Budget: identity probe (3 s) + brief probe (3 s) + brief (5 s, same as `RECALL_TIMEOUT`) fits Claude Code's 15 s only when the brief probe is cached; the probe must reuse the cache and the per-host deadline logic already in place. The builder confirms each host's worst case stays under its hook limit and records the arithmetic in the plan.

### 5.2 Working directory = the session's folder (no `--repo-path`)

- Session start spawns `ct wisdom brief --json` with `cwd = <session cwd>` and no `--repo-path`. CT defaults `--repo-path` to `.`, canonicalizes it and resolves the repo hub by longest prefix of its configured checkout paths, so a checkout without `.git` or other markers still resolves (CT spec 3.1-3.2 [V]). CT never echoes the value (CT spec 3.1 [V]). The folder is never an argument. *Owner-confirmed call:* the raw session folder, not a marker-detected project root (CTI's `project_root` would drop marker-less checkouts CT can resolve).
- The session cwd must be an absolute path to an existing directory; otherwise (missing, relative, not a directory) spawn with cwd = home as today. CT then returns the company-only brief with a `scope_reason` (CT OD-4 [V]). Never pass a path.
- Session cwd per host at session start:

| Host | Source at session start | Status |
|---|---|---|
| Hermes | `session_info` `cwd` (already read by `query_for`, `ct_wisdom.py:207-226` [V]) | available |
| Claude Code | SessionStart payload `cwd` (`render_bootstrap(view, payload.get("cwd"))`, `ct_wisdom_cc.py:343-360` [V]) | available |
| Docker Agent | payload `cwd` passed to `ensure_boot_entries` (`ct_wisdom_da.py:449-466` [V]) | available |
| OpenCode | `Session.directory`: `chat.message` awaits `sessionKind(sessionID)`, which fills the `kinds` cache with `directory`, BEFORE `renderBootstrap` (`opencode/src/wisdom-live/hooks.ts:89-115`, `adapter.ts:395-425` [V]). Pass `sessionDirectory(sessionID)` into the bootstrap render. | available |
| DeepSeek | `agent.session.header.cwd` (`sessionCwd`, `deepseek/src/wisdom-live/activity.ts:164-180` [V]) on the `assembleCtx.agent` the section `text()` receives (`deepseek/src/index.ts:288-292` [V]). That `assembleCtx.agent` carries `session.header` is **[U]**: Step 0 verifies it against the pinned DSH host. If absent → home → company-only, recorded in the README. | verify |
| OpenClaw | none. `before_prompt_build` `AgentCtx`/`PromptBuildEvent` carry no cwd (`openclaw/src/host.ts:13-40` [V]); the only cwd OpenClaw gives is on tool-result events and is OpenClaw's own `<state>/workspace` (`host.ts:49-50`; `docs/superpowers/specs/2026-10-17-openclaw-autonomous-work-wisdom-design.md:165-168` [V]). | **company-only in PR A** (owner ruling A2) |

- Spawn mechanics:
  - Python: `subprocess.run(..., cwd=<session cwd>)` for the brief call only.
  - DeepSeek / OpenCode: their own `spawnSync` options (`RECALL_OPTION_BASE`, `cwd: homedir()`, `deepseek/src/wisdom.ts:161-168` [V]); pass `cwd: <session cwd>` for the brief call. Both `wisdom.ts` files stay twins.
  - OpenClaw: session start goes through core `nodeSpawnFn` (`openclaw/src/wisdom/bootstrap.ts:171-195` [V]), which always spawns in home (`packages/ct-wisdom-core/src/spawn.ts:120` [V]). **Owner ruling A2:** `spawn.ts` and `SpawnLike` are NOT changed in PR A. OpenClaw calls the brief with home cwd and gets the company-only brief; README says so. If Step 0 finds the pinned OpenClaw host passes a `workspaceDir` on `before_prompt_build`, record it as a PR B input, do not use it in PR A.
- The recall fallback keeps today's cwd (home) and query; PR A changes only its parsing and labels.
- The session folder is read once, at the first render; the rendered block is frozen per session (5.5), so a later cwd change in the same session does not change the brief.

### 5.3 Labels (owner ruling)

- Format, appended after the title/marker on the title line, everywhere a fact is rendered:
  ` (provenance: <p>)` then, only when CT sent a kind, ` (kind: <k>)`.
  Example: `**Never force-push main** <!-- ct-fact:abc --> (provenance: user_stated) (kind: rule)`.
- `<p>` is CT's vocabulary verbatim (`PROVENANCE_VOCAB`: `librarian_inferred`, `user_stated`, `user_confirmed`, `immutable_document`, CT `wisdom_match.rs:47-52` [V]); the field is `source_type` in brief/recall items and `provenance` in match items (CT `recall_item`, `wisdom_match.rs:340-360` [V]; `WisdomItem.provenance`, `:142` [V]). Missing or unknown → `unlabeled`, as the Python live renderer already does (`ct_wisdom_live.py:265-275` [V]).
- `<k>` ∈ `rule|decision|lesson|trap` (CT `kind_for`, `wisdom_match.rs:290` [V]); anything else → omit the kind label (CTI does not invent kinds). Absent on CTs before #404.
- `verified` is **not** rendered. Reason: `user_confirmed` already tells the model a person confirmed it, and rendering it would need CT to raise `ITEM_OVERHEAD` from 80 to 90. Rule 5 ("agent-written facts are never presented as verified") holds: a `librarian_inferred` fact is never labelled anything but `librarian_inferred`.
- Size contract: CT budgets each statement as `title + text + id + 80` UTF-16 units (CT spec 3.4 [V]); markup 25 + provenance label ≤ 33 + kind label ≤ 17 = 75. CTI's per-item markup must not grow past that. A unit test per renderer pins the worst case (longest provenance + `decision`) ≤ 80 units of markup.
- Label values are sanitized the same way titles are (`strip_forged` and the existing text sanitizer) so a stored value cannot forge a marker.
- Placement keeps each renderer's existing order of marker/title (`marker_first` for DA deferred, `ct_wisdom_live.py`; marker-first in the activity renderer, `ct_wisdom_activity.py:988-1010` [V]); only the label suffix is added.
- Do not merge item dicts in a way that collides with CTI's own `kind` key in verbose records (`ct_wisdom_verbose.py:133-157`, which means entry|correction [V]; TS `VerboseMatched.kind`, `verbose.ts:62-71` [V]). Keep CT's statement kind under a distinct internal name (e.g. `fact_kind`) inside CTI; verbose records may add it as a separate field.

### 5.4 Renderers and parsers touched

| Surface | Today | PR A |
|---|---|---|
| Python `render_block` (Hermes/CC/DA session start) `ct_wisdom.py:320-366` [V] | `**{title}** <!-- ct-fact:{id} -->\n{text}`, no labels | labels; brief statements in CT order; index line (5.5) |
| Python `recall_wiki` parse `:269-285` [V] | keeps title/text/id | keeps `source_type`, `kind` |
| Python live `_normalize_item` / `render_live_block` `ct_wisdom_live.py:93-114,278-331` [V] | provenance only | + kind |
| Python activity `render_activity_block` `ct_wisdom_activity.py:988-1010` [V] | provenance only | + kind (golden fixture updated) |
| TS DeepSeek/OpenCode `renderBlock` `deepseek/src/wisdom.ts:68-97`, twin in `opencode/src/wisdom.ts` [V] | no labels | labels; brief; index line |
| TS OpenClaw `renderBootstrapBlock` `openclaw/src/wisdom/bootstrap.ts:61-87` [V] | no labels | labels; brief; index line |
| TS core live `renderBlock` `packages/ct-wisdom-core/src/render.ts:84-110` [V] | no provenance | provenance + kind |
| TS core activity `renderActivityBlock` `activity.ts:1170-1196` [V] | provenance | + kind (shared golden fixture `tests/fixtures/activity_blocks.json`) |

- The seven shared Python scripts stay byte-identical across `integrations/{hermes,claude-code,docker-agent}/scripts/` (`tests/tools/test_shared_script_parity.py` [V]); `ct_wisdom_activity.py` must not import live/verbose/delivery modules (same test).
- DeepSeek and OpenCode `wisdom.ts` stay twins (they differ only in comments today [V]).

### 5.5 Rendering the brief

- Heading unchanged (`## Curated Thoughts — relevant memory`, `ct_wisdom.py:316` [V]) so nothing keyed on it breaks.
- Statements in the order CT returned, each `**{title}** <!-- ct-fact:{id} --> (provenance: …) (kind: …)\n{text}` (or the host's existing per-item shape plus labels).
- Then, if `index.text` is non-empty, one line: the sanitized `index.text` verbatim (CT pre-renders it, CT spec 3.5 [V]). It carries no `ct-fact` marker (it is not a fact; the ledger only counts markers). *Owner-confirmed call:* it stays verbatim even when the host dropped an already-in-context id, so its "`<k>` shown" can over-count by the dropped ids; CTI never rewrites CT text.
- `band` is not rendered (CT already ordered repo before company in tiers 1-3).
- Ids already in context are dropped before rendering where the host does that today (DA `render_bootstrap`, `ct_wisdom_da.py:442-446` [V]); ids feed `bootstrap_ids` / the bootstrap memo exactly as recall ids do (rule 1).
- Size: call with CT's default `--max-chars` (2200), which CT sized for Hermes's 2500-char section (`integrations/hermes/__init__.py:214-217` [V]). The host's existing hard cap stays as a backstop. If a host's session-start cap is below ~2300, pass `--max-chars` = cap − heading − 60 (builder checks each host's cap and records it in the plan).
- Byte-stability: CT's brief is deterministic for the same brain and args (CT spec 3.6 [V]); the existing memo/replay paths (CC `compact` replay, Hermes `WisdomMemo`, DeepSeek/OpenCode memo keyed by agent/session id, OpenClaw `BootstrapMemo`) keep the first rendered block for the session, so re-renders stay identical. Memo keys stay as today (session/agent), not the folder.

### 5.6 Docs

- INTENT rule 7 (`INTENT.md:175-183` [V]): add `ct wisdom brief` to the read-only commands, and note that CT records deliveries of `ct wisdom brief` and `ct wisdom match` in its own audit log (ids only) — CTI still never writes to the brain (CT OR-4 [V]). Glossary (`:80-82` [V]): session start uses `ct wisdom brief`, falling back to `ct recall` on an older CT.
- CTI PR #101 also edits rule 7. Whichever merges second rebases; PR A's edit is a separate sentence to keep the conflict trivial.
- README "Known limits": remove the session-start provenance/superseded limit (closed when CT ≥ the release containing #404/#405 is installed; say so, since an older CT still uses the recall fallback); add "OpenClaw's session start gets the company-only brief (no project folder at session start)" and, if Step 0 finds it, the DeepSeek equivalent; fix the autonomous-work host list (add OpenClaw).
- Release hygiene (CONTRIBUTING step 7): each touched integration gets a version bump, CHANGELOG entry, README row.

## 6. Owner rulings (2026-11-27; do not re-ask)

- Two PRs: A (this) then B (activity flags + match cwd).
- A2 (supersedes the earlier ruling A once the builder check showed OpenClaw has no project folder at session start): `packages/ct-wisdom-core/src/spawn.ts` untouched in PR A; OpenClaw gets the company-only brief until PR B.
- `ct` runs in the raw session folder (not a marker-detected root); brief frozen per session; `index.text` verbatim; per-process probe memo on long-lived hosts; PR A may merge before CT releases #404/#405 (recall fallback covers an older CT), and the PR body names the `ct` build its e2e ran against.
- Labels ` (provenance: X) (kind: Y)`, no `verified`.
- Cache the brief probe in Claude Code's (and Docker Agent's) `ct.json`, invalidated by the binary `sig` on upgrade.
- Review rungs: Fable 5.2 design + code review and `/code-review` (high), as for the CT PRs (GLM rung waived by the owner); recorded in the PR body.
- Never pass an absolute path to CT.

## 7. Tests (CONTRIBUTING step 4)

- Per host: capability decision table (5.1) with fake/stub `ct` (Python fakes; `docker-agent/tests/host/fake_ct.py`, `opencode/tests/fixtures/ct-stub.mjs`, `openclaw/tests/e2e/stub-ct.cjs` [V]): capable+statements, capable+empty (no recall call made), capable+error (no recall call), not capable (recall called, labels rendered), probe timeout (not memoized).
- Spawn assertions: brief spawned with `cwd == session folder` (or home when the folder is missing/relative/not a directory; always home on OpenClaw) and argv exactly `["wisdom","brief","--json"]` (+ `--max-chars` only where 5.5 requires); argv never contains a path. Adds brief-call cases beside the tests that pin `cwd == ~` for session start (`hermes/tests/test_ct_wisdom.py:370-385` [V]); recall-fallback cwd unchanged.
- Core spawn: no change; existing `spawn.test.ts` stays green untouched.
- CC/DA cache: `brief` field persisted; an older cache record without it probes; a changed `sig` re-probes.
- Labels: every renderer, worst-case markup ≤ 80 UTF-16 units; unknown provenance → `unlabeled`; unknown kind omitted; forged marker in a label is stripped; CTI's verbose `kind` unchanged.
- Golden: `tests/fixtures/activity_blocks.json` updated once and passing for Python and TS.
- Rule tests: exactly-once across randomized sessions including bootstrap-from-brief ids (extend existing `test_exactly_once*.py` / `exactly-once.test.ts`); byte-identical re-render; no superseded fact at render time (a brief fixture containing a superseded id is impossible from CT, so assert CTI renders only what CT returned and the recall fallback on a pre-#404 CT is documented as the remaining gap).
- Parity test and activity-vector tests stay green.
- e2e on a scratch profile with a scratch brain (CONTRIBUTING step 5), never the live brain: one host per language (Claude Code + OpenClaw) end-to-end against a real `ct` built from CT `main`.

## 8. Approaches considered

- **Two PRs, A then B (chosen):** A closes the session-start rule 3/5 gap and the TS live provenance gap sooner; B isolates the activity-flag plumbing and match spawn changes for review.
- One PR with everything: one review, but six hosts × three behaviours in one diff.
- Optional `cwd` on the shared TS launcher in PR A for OpenClaw (ruling A): first chosen, then replaced by A2 when the builder check showed OpenClaw's `before_prompt_build` has no cwd and its only cwd is OpenClaw's own workspace, so the change would not buy a repo brief in PR A.
- PR A without touching the TS spawn, OpenClaw company-only until B (A2): **chosen**.
- Absolute `--repo-path` for OpenClaw: rejected (path-handling rule).
- Marker-detected project root as the cwd: rejected; drops marker-less checkouts CT can resolve by prefix.
- Skip the probe and treat clap's exit 2 on an unknown subcommand as "not capable" (one spawn fewer): not taken; the owner agreed the `--help` probe, and caching makes its cost ~once a day.

## 9. Left to the builder

- Exact helper/function names, module placement of the brief call (respecting the shared-script import rules), and per-host deadline wiring.
- Whether the index line is wrapped in `_..._` (must stay within the host's cap and be byte-stable).
- Per-host `--max-chars` arithmetic (5.5) and the hook-budget arithmetic (5.1), both recorded in the plan.
- CHANGELOG wording and version numbers.
