# Executive digest skill (curated-thoughts-executive, five ports) — design

**Date:** 2026-12-06
**Status:** Reviewed — owner approved D1's working-memory carrier and ordered
three #440 consumer-handoff folds (msgs 1579084777783566428 +
1579084785811333201, 2026-12-06; see the addendum). Implementation authorized
after the T1.5 ladder.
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
  2026-12-06):** the skill directs the agent to keep one digest record in
  the vault's configured working-memory folder (config-first, default
  `documents/records/`, per the usage skill's §A-1 wording this lane
  inherits), and that record carries **both** diff inputs the digest
  needs:
  - **The contradiction cursor.** `since_ms` set to the digest record's
    stored cursor value. The boundary is **inclusive**: CT's read applies
    `?1 IS NULL OR c.created_at >= ?1`
    (`src-tauri/src/db/contradiction.rs`, `contradiction::report` SQL
    WHERE clause [CT], verified live 2026-12-06), so the record stores
    **`max_seen_created_at + 1`** after the window has been fully read
    (the advance rule is pinned below). A first-ever digest runs with no
    `since_ms` and reads the newest page only — it is the headline
    baseline, not a backfill, so nothing below that first page is owed —
    and stores the same `max_seen_created_at + 1`.
  - **The daily window is read to exhaustion before the cursor advances
    (supersedes the owner ruling's "say 200+" alternative — strictly
    narrower, disclosed 2026-12-06).** CT's read returns the **newest**
    page of the window first (`ORDER BY created_at DESC … LIMIT` [CT]).
    If a daily window's first page fills (`min(limit, 1000)` rows), the
    unreported oldest rows sit BEHIND it, and a cursor advanced to
    `max_seen + 1` after a filled first page would skip them forever.
    The skill therefore pins: when a page fills, page onward with
    `(before_ms, before_id)` copied from the last row's `created_at` and
    `id` until a page comes back short; only then is the window
    exhausted, the total exact, and the cursor advanced. A filled page
    is never reported as a total (no "200", no "200+") and never left
    behind an advanced cursor. The "say 200+" presentation the owner's
    fold allowed is retired as unsafe with this cursor rule; the exact
    count the same ruling's paging option produces is the shipped
    behavior. The daily window is bounded by one day of one brain's
    contradiction volume, so exhaustion paging is a small local read.
  - **The last-reported signature ID set.** The signature queue has no
    timestamps and no `since_ms` parameter (`curated_signature_list` /
    `ct wisdom signatures` return `fact_id` / `proposal_id`-keyed items
    only [CT]), so "what is new" on that half is identity diffing: the
    record stores the set of `fact_id` / `proposal_id` values it last
    reported. An unsigned item carried over from yesterday must not
    re-trigger the daily digest. **The recorded set is rewritten from the
    current queue listing on EVERY digest attempt — fired or skipped.**
    Overwriting on skips is what makes a reappearing item fire again: if
    the set were only rewritten when the digest fires, an item that
    disappears (signed) while its ID lingers in the recorded set could
    reappear later and stay silent.
  - **The skip rule combines both:** skip when the new-contradictions
    read is empty **and** the current signature ID set contains no IDs
    outside the recorded set. When the digest fires (either side has
    something new), it may still mention the carry-over unsigned count.
  This adds no new convention: the carrier is the working-memory record
  #98 §A already established, the mechanisms are existing tool
  parameters plus set membership. The alternative — storing the cursor
  in the brain — violates rule 7 (integration never writes).
- **What it says:** a short digest — the new contradiction rows' verdicts
  with target and incoming titles, and the pending-signature queue's
  count with titles. Sized by INTENT rule 14's dial: the skill points at
  the dial ("tell me more" / "tell me less" changes what reaches the
  person) without redefining it. The full trail stays in the CT app
  (rule 14).
- **Page counts are always exact (D3, rewritten by the T1.5 fold).** A
  page that fills (`min(limit, 1000)` rows — default page is 200) means
  more rows exist; the skill's only honest moves are to page onward with
  `(before_ms, before_id)` until a short page — the daily window's
  canonical path above — or, for the first-ever baseline page, to treat
  the read as the headline baseline rather than a total. Reporting a
  filled page as an exact total ("200") or as a vague total ("200+") is
  pinned out. (Paging contract verified live [CT]: `before_ms` is a
  strict `< created_at` with a `rowid` tie-break against `before_id`.)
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
  minors; the plan re-checks the exact rows the #97 lane touched.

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
4. **Digest-rule walkthrough fixture (T1.5 fold).** Because the skip,
   cursor, and paging logic lives in skill text, the implementer walks a
   four-case worked example through the skill's rules BEFORE the text
   freezes and records the walked outcomes in the plan: (a) empty window
   + unchanged signature set → skip; (b) new contradictions within one
   page → digest fires, cursor stores `max_seen_created_at + 1`; (c)
   carry-over unsigned item + no new contradictions → skip, recorded set
   rewritten from the live queue; (d) filled first page → exhaustion
   paging via `(before_ms, before_id)`, exact total, cursor advanced only
   after the short page. Each case's outcome must be derivable from the
   skill text alone — any case the text cannot decide is a text defect.
5. **Releases.** After merge, five `*-v*` tags per the
   `cti-tag-release-lifecycle` SOP: version triple agreement
   (integration.yaml / CHANGELOG / README), 2-asset release, notes =
   CHANGELOG head, sha256 verified.

## Alignment with INTENT.md

- **Rule 7 (integrations never write to the brain, and only use CT's
  commands).** The digest reads through CT's own read-only surface; D1's
  cursor record is a working-memory file, not a brain write. No mutation
  surface is named or improvised.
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
7. **Signature-set rewrite-on-every-attempt folded (T1.5 rung 1
   MINOR).** The recorded set is rewritten from the live queue on every
   digest attempt, fired or skipped, so an item that disappears and
   reappears re-triggers the digest.

## Open questions

None. The behavior was ruled on #98 (2026-11-13 + 2026-12-04); the read
surface exists and is pinned above; D1 (approved), D2, and D3 compose
existing, shipped mechanisms only.
