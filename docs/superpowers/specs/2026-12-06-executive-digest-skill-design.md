# Executive digest skill (curated-thoughts-executive, five ports) — design

**Date:** 2026-12-06
**Status:** Reviewed — owner approved D1's working-memory carrier and ordered
three #440 consumer-handoff folds (msgs 1579084777783566428 +
1579084785811333201, 2026-12-06; see the addendum). Implementation authorized
after the T1.5 ladder. Review ladders converged (T3 ×3 + T4 ×3 + final
Opus delta APPROVE WITH NITS); owner issued a **conditional GO to
merge** 2026-12-06 (msg 1579131595611443203) with all five merge-ask
disclosures ruled (addendum item 15) — merge gated on the full CI
matrix finishing green and CodeRabbit's re-review adjudicating clean.
**Branch:** spec/124-executive-digest
**Issue:** #124 (Part of #98 — items 4-5, the digest half)

Evidence marks: `[V]` = read on disk in this worktree at `84386ce` (the
branch base, `origin/main`), or fetched live from `curated-thoughts`
`origin/main` on 2026-12-06. Claims about CT behavior are pinned to CT
`origin/main` at the release that opened this gate (**v3.32.0**, published
2026-12-06T04:14:02Z — verified live via the releases API). Step 0 of the
plan re-verifies every `[CT]` citation before any skill text is written.

## Problem

#98 ruled the executive agent's digest duty: give the owner a short digest
of the contradiction report and pending signatures, where the owner works,
at most once a day, skipped when nothing is new (owner ruling 2026-11-13,
issue #98 first comment), sized by INTENT rule 14's dial. The ruling was
unimplementable then: both reads were app-only (CT #346 DD11), so the
#98/#123 spec (§B, OQ-1 option 1) gated the digest lane on a
curated-thoughts issue asking for a strictly read-only agent-facing
surface.

That gate is now MET. curated-thoughts#440 closed 2026-12-06T03:08:29Z and
its read-only surface shipped in CT v3.32.0. This lane adds the
`curated-thoughts-executive` skill on all five active ports, teaching the
ruled digest behavior through the surface that now exists.

## Ground truth: what CT ships today (the skill only points at it)

All `[CT]` claims verified live on curated-thoughts `origin/main` on
2026-12-06 (v3.32.0 lineage):

- **MCP tool `curated_contradictions`.** Read-only contradiction report,
  newest first. Params: `since_ms` (optional), `limit` (at least 1,
  default 200, capped at 1000). Paging: pass `before_ms` and `before_id`
  together, copied from the last row's `created_at` and `id`; stop when a
  page has fewer rows than `min(limit, 1000)`. Rows carry fact titles and
  the proposal's live status. `can_reverse` / `can_retire_older` describe
  desktop-app actions only — no mutation surface
  (`src-tauri/src/mcp_server.rs`, `#[tool(name = "curated_contradictions")]`
  description [CT]).
- **MCP tool `curated_signature_list`.** Read-only listing of the
  pending-signature queue: a person's own corrections waiting for their
  signature. Items carry `fact_id` or `proposal_id` with `item_ids`,
  title, body, `attributed_speaker`, `source_document`. They are
  unvouched, not trusted facts. Empty when confirmations are disabled. No
  mutation surface: signing lives in the desktop app only
  (`src-tauri/src/mcp_server.rs`, `#[tool(name = "curated_signature_list")]`
  description [CT]).
- **CLI twins.** `ct wisdom contradictions [--json] [--since-ms <ms>]
  [--limit <n>] [--before-ms <ms>] [--before-id <id>]` (read-only,
  newest first, same paging contract; negative values legal — epoch-
  relative cursors and validation parity) and `ct wisdom signatures
  [--json]` (listing only, no paging). Text mode prints one row per line:
  `created_at  id  verdict (reason)  target: <id> <title>  incoming:
  <id> <title>` for contradictions; `<id>  <title>: <body>` for
  signatures (`tools/src/bin/ct.rs` `WisdomCmd::Contradictions` /
  `WisdomCmd::Signatures`; `tools/src/cmds.rs`
  `wisdom_contradictions_cmd` / `wisdom_signatures_cmd` [CT]).
- **Both surfaces are agent-reachable in every port.** The MCP tools ride
  the CT sidecar each port's ops/sidecar skill already wires; the CLI
  ships in the `ct` binary. This satisfies the ct-spec-authoring
  agent-reachable-surface check with no new CT surface needed.
- **Config-reference rows exist.** `docs/config-reference.md` documents
  the reads alongside the app's queue rows [CT].
- **Five active ports and current versions** `[V]`: claude-code 0.9.1,
  deepseek 0.11.0, hermes 0.12.0, openclaw 0.8.0, opencode 0.9.0. Each
  port currently ships four skills: usage, ops, sidecar, areas
  (claude-code names them `usage`, `ops`, `sidecar`, `areas` — no
  `curated-thoughts-` prefix, per the established naming adaptation).
  docker-agent ships no skills and is untouched by this lane.

## Design

### 1. The new skill, one per port

`curated-thoughts-executive` joins the four existing skills on all five
active ports (claude-code's copy is named `executive`, adapted
frontmatter as usual — same contract as the #97 and #123 lanes).
No runtime logic ships: the digest is agent behavior taught by the skill,
reading through CT's surface. Skill bodies are byte-identical across
hermes, deepseek, openclaw, and opencode; claude-code differs only in
name/frontmatter (parity contract, `md5sum`-verified at implementation).

### 2. What the skill teaches (the ruled digest, nothing more)

- **When:** at most once a day, skipped when nothing is new (owner
  ruling 2026-11-13, issue #98 first comment). The skill states the rule
  and does not re-litigate it.
- **What it reads:** `curated_contradictions` and
  `curated_signature_list` through the CT MCP sidecar; the `ct wisdom
  contradictions --json` / `ct wisdom signatures --json` CLI as the
  fallback when the sidecar is unavailable. Nothing else. Rule 7 holds:
  the digest only reads; integration code writes nothing to the brain.
- **How it knows what is new (design decision D1, owner-approved
  2026-12-06; record contract completed by the T1.5 rung-2 fold):** the
  skill directs the agent to keep ONE digest record in the vault's
  configured working-memory folder (config-first, default
  `documents/records/`, per the usage skill's "Where things go" wording this lane
  inherits), at a stable filename the skill pins —
  `executive-digest-state.md` in that folder — so every session and port
  finds the same bookmark. The record carries three fields:
  - **`last_digest_at`** — the local date of the last day a digest
    actually FIRED. This is the "at most once a day" mechanism (owner
    ruling 2026-11-13): an attempt whose `last_digest_at` is today skips
    entirely — no reads, no record write — even if new contradictions
    arrived since the morning's digest; tomorrow's attempt reports them.
    The day is the machine's local calendar date (the person's working
    day is local — the digest reports "where the owner works"), stored
    as `YYYY-MM-DD`; a timezone or machine change shifts the rhythm by
    at most one day, an accepted residual.
  - **The contradiction cursor.** `since_ms` set to the digest record's
    stored cursor value. The boundary is **inclusive**: CT's read applies
    `?1 IS NULL OR c.created_at >= ?1`
    (`src-tauri/src/db/contradiction.rs`, `contradiction::report` SQL
    WHERE clause [CT], verified live 2026-12-06), so the record stores
    **`max_seen_created_at + 1`** after the window has been fully read
    (the advance rule is pinned below). The +1 arithmetic is safe
    because `created_at` is insertion time: `contradiction::append` is
    "The only writer of the log. Append-only" and stamps `ms_now()` at
    insert (`src-tauri/src/db/contradiction.rs` [CT], verified live
    2026-12-06), so no row can land below the cursor after the cursor
    passed it — except the same-millisecond edge: a second row stamped
    in the same ms as `max_seen` but committed after the read would sit
    below `max_seen + 1` and be skipped. Accepted residual (impl rung-3
    fold): CT's detector inserts are serialized per brain, the digest
    runs at most daily, and the alternative (raw `max_seen` cursor)
    re-reports boundary rows daily and breaks the skip rule. An empty
    window leaves the
    cursor unchanged — there is no `max_seen` to advance from. A
    first-ever digest (no record on disk) runs with no `since_ms` and
    pages the same way as any other read — newest page as the headline
    with its older delivered pages following in the digest, then
    backward under the same 10-page bound, reporting plainly that
    older rows were not summarized if the bound stops the paging (the
    backlog is capped, never silently dropped; T3 cycle-1 fold) — and
    stores `max_seen_created_at + 1` over what it delivered; if that
    first-ever read finds nothing new at all, the attempt still writes
    the record (empty set, cursor = the epoch-ms time taken just BEFORE
    the empty read starts, and NO `last_digest_at` line — a baseline
    that fires no digest must not consume the day; the same-day gate
    treats a missing line as "nothing has fired today", so a later
    attempt the same day can still fire), so everything landing
    afterwards is genuinely new.
  - **The last-reported signature ID set.** The signature queue has no
    timestamps and no `since_ms` parameter (`curated_signature_list` /
    `ct wisdom signatures` return `fact_id` / `proposal_id`-keyed items
    only [CT]), so "what is new" on that half is identity diffing: the
    record stores the set of `fact_id` / `proposal_id` values it last
    reported. An unsigned item carried over from yesterday must not
    re-trigger the daily digest.
  - **The record is read by direct path, never through recall or
    search.** The usage skill's working-memory tier is searchable and
    ages out of search (`ingest.folder_ages` [CT]); the bookmark must
    not depend on either. Reading the agent's OWN prior record by path
    does not cross rule 7's line — that rule guards trusting vault
    content CT has not yet ingested as brain truth, and this record is
    the agent's own bookmark, not brain state; the skill says so
    explicitly. When the record is missing or unreadable, the attempt
    quietly becomes a first-ever baseline (the cost of a lost bookmark
    is one repeated digest, never a wrong fact).
  - **The record never becomes brain content (rung-3 fold).** The record
    is written only into a folder the usage skill's untiered-
    fallback check (its "Where things go" section) has confirmed as `chunks-only`; if the tier is
    missing, the digest says so plainly, points the person at the
    usage skill's setup remedy, and writes nothing — the pointer
    repeats until the tier is configured (impl rung-3 fold, reworded by
    the T3 cycle-1 fold) — the executive skill configures nothing;
    CT extracts nothing
    from a chunks-only tier, and `folder_ages` only ages its chunks out
    of search, never into Librarian extraction ([CT]; the same trap the
    usage skill's untiered-fallback check exists for). Its content is
    deliberately opaque bookmark state — IDs and dates only — never
    knowledge claims, so even a mis-tiered folder would leak no
    unvouched material worth extracting; the signature queue's titles
    are listed in the delivered digest, not stored in the record.
  - **The record-write rule (rung-2 fold — no partial or mistimed
    writes).** Both reads must succeed before anything is written: if
    `curated_contradictions` or the signature listing fails or times
    out, the record is left untouched and the attempt skips quietly
    (rule 4 / D2). The three cases that write:
    1. **Fired** — something is new: write all three fields (cursor =
       `max_seen_created_at + 1` over the exhausted window, set = the
       current queue's IDs, `last_digest_at` = today).
    2. **Genuine nothing-new skip** — rewrite the signature ID set from
       the live queue and leave the cursor and `last_digest_at`
       unchanged. The rewrite is what makes a reappearing item fire
       again: an item that disappears (signed) would otherwise linger in
       the recorded set forever and stay silent when it reappears. (On
       a true nothing-new attempt the live set equals the recorded set,
       so the rewrite only ever shrinks it — the disappeared-item
       bookkeeping.)
    3. **Same-day skip** — no write at all (covered by the
       `last_digest_at` gate above; a same-day rewrite would silently
       absorb a reappeared item the person was never told about).
    **Write safety (rung-3 fold):** every write re-reads the record from
    disk first and applies onto the freshly read copy — a fired write
    sets all three fields of that copy, a genuine-skip rewrite touches
    only its set field — and lands as an atomic temp-file-plus-rename in
    the same folder, so a concurrent attempt never observes a half-
    written record. A skip decided from a queue observation taken
    earlier in the attempt must never be written over a record that
    changed meanwhile: if the freshly re-read copy differs from the
    record the attempt started from, the attempt restarts from its
    first step (step 0, the tier gate) — restoring older recorded IDs
    would make a reappearing item look already-reported, a missed
    announcement (CR r1 fold). A first-ever attempt that found nothing
    new (no digest delivered) is skip-class on a lost race: discard
    and restart; a first-ever attempt that FIRED is a fired write and
    reapplies (T4 cycle-3 M1 — an unscoped "baseline is skip-class"
    rule would have restarted a delivered digest). A FIRED write never
    restarts: it reapplies onto the fresh copy (date = the LATER of
    the fresh copy's date and today — a pre-midnight delivery must not
    overwrite a post-midnight date and reopen the other session's day;
    ids = the UNION of the fresh copy's ids and the queue IDs the
    delivered digest covered; cursor = the window cursor,
    `max_seen_created_at + 1` over what was read, whenever a
    contradiction window was read — that cursor comes from the rows,
    never the clock; only on an empty window does the clock matter,
    and then the fresh copy's cursor wins if present, else the
    attempt's starting cursor, else the record carries no `cursor`
    line and reads as a first-ever baseline on the next attempt, the
    ids union still holding) — a fired write that restarted could
    deliver the same digest twice in a row when the other writer was a
    skip or a nothing-new baseline (no digest day stops it), and would
    leave the delivered rows unrecorded. The ids union errs only one way: an item that
    left the queue while two sessions raced and later returns may be
    treated as already-reported. That omission is accepted here and
    only here — a fired write cannot restart, the stale IDs are purged
    at the next writing attempt, and a carried-over item still shows
    in the unsigned count the digest mentions (T4 cycle-2 M2, scoped
    by T4 cycle-3 m3: this is an omission residual, not the
    duplicate-delivery family). The atomic temp file carries a unique
    stem with the `.tmp` suffix — epoch-seconds plus a per-process
    discriminator (e.g.
    `executive-digest-state.<epoch-seconds>-<pid>.md.tmp`), since the
    portable clock has second resolution — so racing writers cannot
    clobber each other's temp — created and renamed in one command so
    the name is stable across the two steps; CT's vault walker
    excludes `.tmp`-suffixed names [CT, walk_vault.rs] — the transient
    is never ingested. A missing value in the fresh copy counts as
    empty (the later-of-the-two cursor is then the writer's own), and
    a malformed clock value never kills a fired write's bookkeeping:
    the date and ids union still save, the fresh cursor is kept — only
    skip-class writes drop the write entirely (final Opus delta
    APPROVE WITH NITS, minor 1).
    Sessions and ports share the bookmark, and two
    attempts racing inside the same instant remain possible; the
    accepted residual is one duplicate digest on a day two sessions
    raced (the atomic write keeps the record consistent either way),
    which the once-a-day rule tolerates — it caps the rhythm, it does
    not promise exactly-once delivery.
  - **The skip rule combines both:** skip when the new-contradictions
    read is empty **and** the current signature ID set contains no IDs
    outside the recorded set — and never on the same day a digest
    already fired. When the digest fires (either side has something
    new), it may still mention the carry-over unsigned count.
  This adds no new convention: the carrier is the working-memory record
  #98 §A already established, the mechanisms are existing tool
  parameters plus set membership. The alternative — storing the cursor
  in the brain — violates rule 7 (integration never writes).
- **The window is read to exhaustion before the cursor advances — with a
  bounded catch-up exception (rung folds; supersedes the owner ruling's
  "say 200+" alternative — strictly narrower, disclosed 2026-12-06).**
  CT's read returns the **newest** page of the window first
  (`ORDER BY created_at DESC … LIMIT` [CT]). If the window's first page
  fills (`min(limit, 1000)` rows), the unreported oldest rows sit BEHIND
  it, and a cursor advanced to `max_seen + 1` after a filled first page
  would skip them forever. The skill pins: when a page fills, page
  onward with `(before_ms, before_id)` copied from the last row's
  `created_at` and `id` until a page comes back short — and every page
  carries the same `since_ms` (the stored cursor) alongside them, or
  rows older than the cursor leak back in as "new" (CT's read applies
  both bounds together, verified live); only then is the window
  exhausted, the total exact, and the cursor advanced. A filled
  page inside a window is never reported as a total ("200", "200+") and
  never left behind an advanced cursor. The "say 200+" presentation the
  owner's fold allowed is retired as unsafe with this cursor rule; the
  exact count the same ruling's paging option produces is the shipped
  behavior. A normal daily window is one day of one brain's
  contradiction volume, so exhaustion paging is a small local read —
  but the window runs from the stored cursor to now, so after a long
  gap (machine off, record lost, vacation) it is not. **Backlog bound:**
  the skill pins the tool's default `limit` (200), so the bound is a
  known size — at most 2,000 rows over 10 pages — and if exhaustion
  paging would exceed 10 pages, the attempt stops, reports everything
  it read — the newest page in full, the older delivered pages
  compactly (counts of the rows read and their titles, sized by the
  rule-14 dial) — as a catch-up baseline (labeled as such — "older
  unreported rows MAY remain unsummarized": a full tenth page does not
  prove more exist; never an exact total or an invented count of what
  was not read), and advances the cursor over what was delivered.
  The backlog after a gap is stale history, not
  owed news; the honest label keeps D3 intact.
- **What it says:** a short digest — the new contradiction rows' verdicts
  with target and incoming titles, and the pending-signature queue's
  count with titles. Sized by INTENT rule 14's dial: the skill points at
  the dial ("tell me more" / "tell me less" changes what reaches the
  person) without redefining it. The full trail stays in the CT app
  (rule 14).
- **Page counts are always exact (D3, rewritten by the T1.5 folds).** A
  page that fills (`min(limit, 1000)` rows — default page is 200) means
  more rows exist. Inside a window the only honest move is to page
  onward with `(before_ms, before_id)` until a short page — the
  canonical path above. The two bounded exceptions label themselves as
  baselines, never as totals: the 10-page catch-up stop after a gap —
  which a first-ever baseline that hits the bound also takes (its
  headline page is the newest; anything behind the bound is labeled,
  not silently dropped; T3 cycle-1 + r2 folds) ("older rows were not
  summarized" — never a count; the impl rung-3 fold retired exact
  counts as incomputable).
  Reporting a filled page as an exact total ("200") or a vague total
  ("200+") is pinned out. (Paging contract verified live [CT]:
  `before_ms` is a strict `< created_at` with a `rowid` tie-break
  against `before_id`.)
- **Older CT degrades quietly (D2).** The digest skill may meet a CT
  install older than v3.32.0, or a sidecar whose tool registry predates
  the two read tools. If the MCP tools are absent from the registry, the
  CLI subcommands are missing, or either surface answers with CT's
  schema-upgrade refusal hint, the skill says: **skip the digest quietly
  (INTENT rule 4 — failing quietly beats failing the session) and never
  fall back to opening `brain.db` directly (rule 7 — CT's own commands
  only).** The agent's other CT skills keep working; only the digest is
  silent until CT is upgraded.
- **What it never does:** no signing, no reversal, no mutation of any
  kind. The skill names the app as the place a person signs or reverses
  (DD11's trust boundary; owner re-affirmed 2026-12-04). The signature
  list is surfaced so the person can act; the agent treats its items as
  unvouched, per the tool's own description.
- **Skip and empty states:** confirmations disabled (empty signature
  list) and no new contradictions means nothing is new — no digest is
  delivered.

### 3. Version bumps and files changed (the whole PR)

| Port | integration.yaml | CHANGELOG |
|---|---|---|
| claude-code | 0.9.1 → 0.10.0 | new 0.10.0 section |
| deepseek | 0.11.0 → 0.12.0 | new 0.12.0 section |
| hermes | 0.12.0 → 0.13.0 | new 0.13.0 section |
| openclaw | 0.8.0 → 0.9.0 | new 0.9.0 section |
| opencode | 0.9.0 → 0.10.0 | new 0.10.0 section |

Files:

- `integrations/<port>/skills/<executive-skill>/SKILL.md` — new, five
  ports (`curated-thoughts-executive`; claude-code: `executive`).
- `integrations/<port>/integration.yaml` — one minor bump per port
  (five bumps), mirrors above.
- **Each port's `version_mirror` manifest** — the mirrored version moves
  with its `integration.yaml` (claude-code
  `.claude-plugin/plugin.json`, deepseek `package.json`, hermes
  `plugin.yaml`, openclaw `package.json`, opencode `package.json`).
- `shared/compat.yaml` — the `v2.5-full` tier commentary updates from
  "current CT builds (3.29.x) ship 17" to **"CT v3.32.0+ ships 19"**
  (adding `curated_contradictions` and `curated_signature_list`, the
  #440 read surface). The `tools: 14` value is **unchanged** — it stays
  the tier minimum (the doctor's `>=` threshold), not the current
  generation count.
- `integrations/<port>/CHANGELOG.md` — one section per port describing
  the new skill.
- `README.md` — the skills bullet and any per-port skill enumerations
  gain the fifth skill; **the per-port version rows** move to the new
  minors; the plan re-checks the exact rows the #97 lane touched. The
  README also gains a Company in a Box tutorial link (owner-requested
  in-thread 2026-12-06; outside the original file list, added by owner
  direction).

docker-agent is untouched: it ships no skills (PR #121 / #123 precedent).
In-branch bumps are intentional (plan D8 ship-PR pattern, #117 precedent):
tags are cut POST-MERGE only, one at a time, each verified by its 2-asset
release set + fresh-download `sha256sum -c` per the tag-release lifecycle.

## Test plan

1. **Policy gates.** `python3 tools/ct_ci.py policy --base origin/main`
   passes (G-POLICY). Tag-drift check passes
   (`tests/tools/test_check_tag_drift.py`). `shared/compat.yaml`
   validates against `shared/compat.schema.json` (schema check /
   policy gate — the plan pins the exact runner).
2. **Per-port suites.** The five ports' unit suites pass at the bump
   heads, judged by baseline parity (cti-lane-start: equal failure counts
   against clean main for the known env-dependent set). Suites pinning
   skill lists or counts (claude-code's frontmatter/list pins, any port
   suite that enumerates skills) are extended, not rewritten.
3. **Content parity check.** `md5sum` across the four non-claude-code
   skill bodies is equal; the claude-code diff is name/frontmatter-only
   (same recipe as the #97 lane).
4. **Citation re-verification.** The plan's Step 0 re-verifies every
   `[CT]` citation against CT `origin/main` at implementation time, and
   re-checks the CT sidecar's tool registry still exposes both tools
   (registry pinned at 19 names [CT]) before the skill text freezes.
5. **Digest-rule walkthrough fixture (T1.5 folds; WALKED — outcomes
   recorded in the plan's Task 1 gate).** Because the skip, cursor, and
   paging logic lives in skill text, the implementer walks the worked-
   example case list through the skill's rules BEFORE the text freezes
   (eleven cases after the T3 cycle-1 and CodeRabbit r1 folds — the
   plan records the count and the walked outcomes) and
   records the walked outcomes in the plan: (a) empty window + unchanged
   signature set → skip, record's cursor and date unchanged, set
   rewritten from the live queue; (b) new contradictions within one page
   → digest fires, cursor stores `max_seen_created_at + 1`,
   `last_digest_at` = today; (c) carry-over unsigned item + no new
   contradictions → skip, recorded set rewritten from the live queue;
   (d) filled first page → exhaustion paging via `(before_ms,
   before_id)` with the SAME `since_ms` on every page (impl rung-3
   amendment), exact total, cursor advanced only after the short page;
   (e) second attempt on the same day as a fired digest → skip with no
   reads and no write (`last_digest_at` gate); (f) one read surface
   fails → record untouched, quiet skip (rule 4); (g) window older than
   the 10-page bound → catch-up baseline over the newest page, honest
   "older unreported rows were not summarized" label (no invented
   count), cursor advanced over what was delivered; (h) working-memory
   folder not `chunks-only` → say so plainly, point the person at the
   usage skill's setup remedy, and write nothing — the pointer repeats
   until the tier is configured (impl rung-3 fold, reworded by the T3
   cycle-1 fold); (i) first-ever attempt, signatures new, contradiction
   window empty → fires, `cursor` = the read-start time, the record
   never carries a blank cursor (T3 cycle-1 fold); (j) the record
   changed since the attempt started → a SKIP write discards its
   conclusions and restarts from step 0, a FIRED write reapplies onto
   the fresh copy (`cursor` = the later of the two cursors) — never a
   stale skip, never an immediate re-delivery (CR r1 + T4 cycle-1
   folds); (k) first-ever, nothing new → baseline record with no
   `last_digest_at` line, the same-day gate stays open (CR r1 fold).
   Each case's outcome
   must be derivable from the skill text alone — any case the text
   cannot decide is a text defect.
6. **Releases.** After merge, five `*-v*` tags per the
   `cti-tag-release-lifecycle` SOP: version triple agreement
   (integration.yaml / CHANGELOG / README), 2-asset release, notes =
   CHANGELOG head, sha256 verified.

## Alignment with INTENT.md

- **Rule 7 (integrations never write to the brain, and only use CT's
  commands) — OWNER RULED 2026-12-06 (Discord msg 1579131595611443203):
  CONFIRMED.** Rule 7 governs integration code and prohibits brain
  writes or direct `brain.db` access; agent-behavior skill text reading
  its own working-memory bookmark, `config.json` (config-first path
  lookup, per the usage skill precedent), and CT's own `ct wisdom` CLI
  is compliant. The digest reads through CT's own read-only surface;
  D1's record is a working-memory file, not a brain write, and no
  mutation surface is named or improvised.
- **Rule 13 (the human is the last rung).** Signing and reversal stay
  app-only; the skill says so explicitly.
- **Rule 14 (the owner decides how much reaches them).** Sizing points at
  the dial; the daily rhythm is the ruled starting default; the full
  trail stays in the app.
- **CTI owns conventions (Kurt ruling).** The digest rules, rhythm, and
  working-memory carrier are conventions carried by CTI's skills; CT
  code gains nothing from this lane.
- **From one agent to a team.** The executive digest is the first
  executive-agent duty in this repo's story (INTENT, "From one agent to a
  team"); shipping it against a real read surface keeps the story honest.

## Rejected alternatives

- **Skip the cursor record (D1) and digest "everything on the first
  page" every day.** Cannot honor "skipped when nothing is new" — the
  agent would have no way to tell new from already-reported. Rejected.
- **Store the digest cursor in the brain** (a deposited fact or a config
  write). Integration code never writes to the brain (rule 7); deposits
  are for knowledge, not agent bookkeeping. Rejected.
- **A scheduled timer inside the integration runtime** delivering the
  digest daily. This lane ships no runtime logic; the digest is agent
  behavior taught by a skill. Rejected.
- **Have the skill offer to sign or reverse items it reads.** Signing and
  reversal are app-only (DD11, owner re-affirmed 2026-12-04). Rejected.
- **Include docker-agent.** It ships no usage/executive skill; the
  five-port set is the established active set (#121, #123 precedent).
  Rejected.

## Addendum — owner rulings (2026-12-06, Discord msgs 1579084777783566428 +
1579084785811333201)

1. **D1 approved.** The working-memory carrier (`documents/records/` per
   #98 §A) rather than a brain write is ruled correct under rule 7.
2. **Signature-queue identity diffing folded into D1** (the record now
   carries the last-reported signature ID set beside the `since_ms`
   cursor, with the combined skip rule). Origin: the signature queue has
   no timestamps and no `since_ms`; only ID diffing can keep a carried-
   over unsigned item from re-triggering the daily digest.
3. **`since_ms` boundary pinned.** Step-0 verified the read applies
   `created_at >= since_ms` (`contradiction::report` WHERE clause [CT]),
   so the record stores `max_seen_created_at + 1`.
4. **`shared/compat.yaml` fold.** CT #440 handed the 17 → 19 tool-count
   commentary update to CTI #124; folded into §3's file list with the
   `tools: 14` tier minimum explicitly unchanged.
5. **D2 (older-CT quiet skip) folded** — refusal/absence skips the
   digest per rule 4, `brain.db` is never opened directly (rule 7).
6. **D3 rewritten by the T1.5 ladder (rung 1, haiku depth-high,
   2026-12-06).** The rung's MAJOR showed the "say 200+" alternative the
   owner's fold allowed is UNSAFE together with the `max_seen + 1`
   cursor: CT returns the newest page first, so a filled first page
   followed by an advanced cursor silently drops the unreported oldest
   rows of the window. Folded as a strictly-narrower supersession: the
   daily window is paged to exhaustion (short page) before the cursor
   advances; totals are always exact; "200+" is retired. The
   owner-approved parts of D1 (working-memory carrier, ID-set diffing,
   skip rule) are unchanged. Disclosure to the owner rides the next
   status update.
7. **Signature-set rewrite scoped by the record-write rule (T1.5 rung-2
   MINOR, amending rung-1's rewrite-on-every-attempt).** Both reads must
   succeed before any write; a same-day skip writes nothing; a genuine
   nothing-new skip rewrites only the signature ID set (the
   disappeared-item bookkeeping); only a fired digest writes all three
   fields. A partial read failure can no longer corrupt the record (the
   set is never rewritten from a half-read queue).
8. **Rung-2 record-contract folds (2026-12-06, sonnet effort-high
   depth-xhigh).** `last_digest_at` added as the once-a-day mechanism
   (owner ruling 2026-11-13 now has an enforcing field); the record's
   stable filename and by-path read pinned, with the rule-7 reading
   addressed in the alignment section; the "bounded by one day" claim
   corrected with the 10-page catch-up exception (the window runs from
   the stored cursor to now, not from yesterday); empty-window cursor
   left unchanged; test-plan numbering fixed and the walkthrough grown
   to seven cases (historical at rung-2; later folds grew it to eleven —
   items 10-12).
9. **Rung-3 folds (2026-12-06, haiku depth-max).** (a) The record is
   pinned to a confirmed chunks-only folder and declared opaque bookmark
   state (IDs and dates only — never knowledge claims, never stored
   queue titles), so it can never enter the brain through ingestion;
   `folder_ages` ages chunks out of search, never into Librarian
   extraction ([CT]). (b) Write-safety contract: re-read before every
   write, atomic temp+rename, and the accepted residual of one duplicate
   digest when two sessions race in the same instant (the once-a-day
   rule caps the rhythm; it is not an exactly-once promise). (c) The
   +1 cursor arithmetic is pinned to `created_at` being insertion time
   (`contradiction::append`, the log's only writer, stamps `ms_now()`
   [CT]) — an insert after the digest's read cannot carry an older
   `created_at`; the same-millisecond collision that can still skip a
   row is the accepted residual recorded in item 9 and in the cursor
   section above. (d) A
   first-ever attempt that finds nothing new still writes the record
   (empty set, cursor = the epoch-ms time taken just BEFORE the empty
   read starts so a row inserted during the read still surfaces in the
   next digest, and no digest-day: the record carries no
   `last_digest_at` line, leaving the same-day gate open).
   (e) "Local date" pinned to the machine's local calendar date, the
   timezone-change residual accepted (one shifted digest at most).
10. **Implementation-stage folds (2026-12-06, impl T1.5 rungs 1-3).**
   Rung 1 (haiku high, $0.028): content/manifest pins extended on the
   remaining three ports; fixture delimiter; README/install counts;
   changelogs tailored per port, read-only claim worded honestly (one
   bookmark write). Rung 2 (sonnet xhigh, $0.48): BLOCKER — the ci.yml
   Hermes stub-host step asserted four skills; fixed to five and
   controller-verified live; packaging lists (archive/build/e2e/install)
   extended; stale "four" wording swept; the skill pins the two
   undefined cases (tier-missing remedy; record format as a literal
   three-line example). Rung 3 (haiku max, $0.034): every paging request
   carries the same `since_ms`; the catch-up label drops the
   incomputable count; the tier remedy downgraded to skip-and-point (the
   executive skill configures nothing); the same-millisecond cursor edge
   documented as an accepted residual; walkthrough outcomes recorded in
   the plan.
11. **T3 cycle-1 + CodeRabbit r1 folds (2026-12-06).** From the T3
   whole-branch review (opus-high, $1.157): the first-ever write always
   carries a complete cursor, and the first-ever baseline pages under
   the same 10-page bound with the catch-up label (no silent backlog
   drop); the record example uses `fact_`-shaped IDs and a
   controller-verified 2026 epoch-ms cursor; the tier gate is attempt
   step 0; the spec's stale counted label and "cannot occur" phrasing
   corrected; the INTENT rule-7 interpretation moved to Open questions.
   From the CodeRabbit r1 review (on head cd4feb1, 2 MAJOR + 7 MINOR;
   one finding already covered by the T3 fold): signature items carry
   an explicit unvouched trust boundary in the read and output sections;
   a skip decided from a stale queue observation is never written (the
   attempt restarts when the record changed meanwhile — the accepted
   race covers duplicate digests, never missed announcements); a
   first-ever nothing-new baseline consumes no digest day (no
   `last_digest_at` line); empty-read cursor timestamps are taken just
   BEFORE the read starts; the opencode doctor's `not found` and
   `disabled` verdicts name missing skills (the disabled verdict also
   carries the reinstall hint); the release-note "once a day" claim is
   qualified for same-instant sessions on all five ports; the opencode
   changelog documents the manual resolution for the installer conflict
   on the updated ops skill (the installer's previous-content
   recognition remains an open design decision, flagged for the owner).
12. **T4 cycle-1 folds (2026-12-06, Fable whole-branch, $2.48, cap
   $3.00; its clock and temp-file pins superseded by item 13).** M1: the CR-r1 stale-write guard had been extended to fired
   writes as a restart — wrong: a fired write that restarts can deliver
   the same digest twice in a row (the other writer may have been a
   skip or a first-ever baseline, so no digest day stops the restart)
   and leaves the delivered rows unrecorded. Folded: skip writes
   restart from step 0; a fired write never restarts — it reapplies
   onto the fresh copy (`cursor` = the LATER of the fresh cursor and
   its own). M2: the Alignment section now states the rule-7 reading as
   a declared interpretation with the owner ruling pending (AGENTS.md
   rule 2), resolved at the merge ask. Minors folded: clock-source pin
   (`date +%s%3N`, never estimate), "§A-1" replaced with the usage
   skill's "Where things go", temp file pinned to
   `executive-digest-state.md.tmp` (CT walker excludes `.tmp` names,
   verified live), fired-arm cursor wording aligned, `limit` pinned to
   the 200 default with the report-everything rule, "both surfaces"
   reworded, spec walkthrough case list synced to eleven + item 8
   marked historical, hermes registration-test docstring "four"→"five",
   README tutorial link added to §3's file list. Declined with
   receipts: `item_ids` storage (queue.rs:683 — "a routed proposal
   carries exactly one item (W4)", so the outer key IS the identity),
   ops-skill one-word revert (would re-introduce the impl rung-2 stale
   "four" sweep). Noted for the owner: nothing schedules an attempt
   (frontmatter-trigger only) and the tier pointer repeats — both
   deliberate per spec, now disclosed.
13. **T4 cycle-2 folds (2026-12-06, Fable delta, $1.33).** The fired
   reapply's `ids` = "the live queue" reopened the stale-observation
   hole from either direction; folded to the UNION of the fresh copy's
   ids and the delivered digest's IDs, with the narrow
   raced-leave-and-return residual accepted. The clock pin became
   portable (`$(date +%s)000`, 13-digit check — `%N` is GNU-only and
   macOS is supported). First-ever baseline writes are explicitly
   skip-class on a lost race. Temp file stems are unique per write.
   Catch-up delivery is sized (newest page in full, older delivered
   pages counts + titles). Rule-7 wording unified between Alignment
   and Open questions; the at-merge ruling timing declared a stated
   departure; the skill's rule-7 line no longer reads as settled.
   `[CT]` provenance tags removed from agent-facing skill text
   (receipts live in the spec). Residual `§A-1` references swept; the
   skill's page-size wording aligned to the pinned 200-row limit.
14. **T4 cycle-3 + final-delta folds (2026-12-06).** T4 cycle 3
   ($1.197): skip-class scoped to nothing-new baselines (a fired
   first-ever reapplies); temp stem epoch-seconds + pid; the union
   residual relabeled an omission with its scoping justification;
   clock-failure outcome stated; catch-up counts scoped to rows read;
   item 12 pointer added. Final Opus delta APPROVE WITH NITS ($0.33):
   a malformed clock never unrecords a delivered digest (fired writes
   still save date + ids union); missing fresh-copy values count as
   empty; temp create + rename in one command. Full receipts in the
   LEDGER's T4 + final-delta rows.

15. **Owner rulings at the merge ask (2026-12-06, Discord msg
   1579131595611443203) — conditional GO to merge.** (1) D3
   supersession APPROVED — exact-count paging to exhaustion is
   strictly safer than truncating at "200+". (2) The +1-cursor
   same-millisecond residual ACCEPTED as documented (item 9). (3) The
   ci.yml Hermes stub-host gate (4 → 5 skills) APPROVED. (4) The INTENT
   rule-7 interpretation CONFIRMED: rule 7 governs integration code and
   prohibits brain writes or direct `brain.db` access; agent-behavior
   skill text reading its own working-memory bookmark, `config.json`
   (config-first path lookup, per the usage skill precedent), and CT's
   own `ct wisdom` CLI is compliant — recorded in the Alignment
   section; Open questions is now empty. (5) The opencode installer
   recognition gap and the optional reapply-union leave-and-return
   residual ACCEPTED as documented for this PR — manual upgrade notes
   suffice; #131 is not blocked on either. The other disclosed
   behaviors (frontmatter-trigger-only attempts, repeating tier
   pointer, README tutorial link) are fine as shipped. Merge method:
   merge commit (squash forbidden); five tags post-merge; #124 closes
   with the merge keyword.

## Open questions

None. The rule-7 interpretation question was **ruled by the owner
2026-12-06** (Discord msg 1579131595611443203): confirmed compliant —
rule 7 governs integration code and prohibits brain writes or direct
`brain.db` access; the skill's bookmark read, `config.json` lookup,
and CLI fallback are compliant (recorded in the Alignment section and
addendum item 15).

Everything else was ruled on #98 (2026-11-13 + 2026-12-04); the read
surface exists and is pinned above; D1 (approved), D2, and D3 compose
existing, shipped mechanisms only.
