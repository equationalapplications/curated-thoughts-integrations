# The usage-skill deposit rules (#98) — Implementation Plan (r1)

> **For agentic workers:** REQUIRED SUB-SKILL: Use
> superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps
> use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Teach each of the five active ports' usage skills where each
kind of writing belongs — a new "Where things go" section carrying the
three owner-ruled placements — with five minor version bumps in one PR,
no runtime logic, and the tracker issues for the digest follow-up opened
(spec §A; §B is a follow-up lane, not this PR).

**Spec (authority):** `docs/superpowers/specs/2026-12-04-usage-deposit-digest-design.md`
on this branch (Status: **Reviewed**, owner sign-off 2026-12-04, Discord
msg 1578572187991023657; addendum carries the OQ rulings and the four
detail folds). Every task below traces to a §A placement, the Files
changed list, or the Test plan in that spec.

**Branch / PR:** ALL work lands on this lane branch
`spec/98-usage-deposit-digest` and PR **#123** (plan-on-same-branch
convention). No new branch. No force-push. Commits use explicit
`git add <paths>` (no `-A`).

**Owner rulings (binding):**
- **APPROVED** (owner, 2026-12-04, msg 1578572187991023657) with four
  detail folds, folded into the spec (Addendum, items 1-4).
- **OQ-1 option 1 / OQ-2 config-first + `documents/records/` default**
  (owner, 2026-12-04, msg 1578570402865741948); folded into the spec.
- **Merge only on the owner's explicit word** (standing gate; the owner
  restated it at approval — hold merge and tagging).

**Intent:** `INTENT.md` rule 7 (deposit through CT's own tools), plus the
"Out of scope stays out of scope" check (no signing surface). No
INTENT.md edit in this lane (AGENTS.md rule 3).

**Status:** executing — Tasks 0-4 complete; Task 5 pushed, CI in flight.
Review ladder: Opus round satisfied (owner-stated); **T4-R1 (Fable):
REQUEST CHANGES — 0 blockers, 4 majors, 7 minors — adjudicated and folded**
(live-schema + CT-release re-verification before folding; see the spec
Addendum "Tier-4 review round 1"). CodeRabbit round 1 pending. Merge/tag
HELD for the owner (now double-gated: owner word + CT v3.29.0 published).

## Task outline (dependency order)

- **Task 0 — Step 0 (no code).** Re-verify, live, at CT `origin/main`
  @ `9492cda1`:
  - [x] (a) `ingest.folder_tiers` / `ingest.folder_ages` semantics:
        chunks-only folders are searchable and never extracted; absent
        key = full extraction (`config/mod.rs:531` "Absent from
        config.json = every path `full`"); aging hides chunks from
        search, never deletes files (`specs/2026-11-13-working-memory-age/spec.md`
        §1-§3).
  - [x] (b) The brain config file path: `<brain-dir>/config.json`
        (`config/mod.rs:3622` — `brain.path().join("config.json")`;
        default brain dir `~/.brain`). This is the file the skill names
        for the untiered-fallback check (owner fold 1).
  - [x] (c) Root-level `records/` pruning at depth 1 only
        (`walk_vault.rs:293-298`, `EXCLUDED_ROOT_DIRS`); `documents/records/`
        is an ordinary ingestible prefix.
  - [x] (d) MCP field names on `wisdom_propose_supersession`
        (`src-tauri/src/wisdom_deposit.rs:79-98`,
        `WisdomProposeSupersessionParams`): `target_source_ref` |
        `target_fact_id` (exactly one), `replacement_title`,
        `replacement_body`, `reason`, `attribution{speaker, kind,
        source}`; kind ∈ {verbatim, restated_at_direction}; attribution
        is agent-asserted shape-only (S2 not machine-enforced)
        (`wisdom_deposit.rs:104-113`). CLI twin flags: `--ref`/`--fact-id`,
        `--title`, `--body`, `--reason`, `--attributed-speaker`,
        `--attribution-kind`, `--attribution-source`, `--yes`
        (`tools/src/bin/ct.rs:482-508`).
  - [x] (e) No-target fallback legality: `wisdom_deposit` accepts a new
        fact file with `kind` and no target; `wisdom_propose_supersession`
        requires exactly one target. The skill's fallback rule matches
        the tool contracts.
  - [x] (f) The contradiction report / signature list have no CLI or MCP
        read (`timeline_api.rs:29` DD11 comment; `mcp_server.rs` 17-tool
        registry) — §B stays a follow-up lane.
  - [x] (g) Five-port usage-skill parity: hermes/deepseek/openclaw/opencode
        bodies byte-identical (md5 `ff5f0abe`), claude-code differs in
        frontmatter/naming only (md5 `7580c41c`).
- **Task 1 — Tracker hygiene (owner fold 4).**
  - [x] Open the curated-thoughts issue: strictly read-only agent-facing
        surface over the contradiction report + pending-signature queue
        (reversal and signing stay app-only per DD11).
  - [x] Open the CTI follow-up issue: the executive digest skill
        (`curated-thoughts-executive`, five ports), gated on the CT
        issue; reference PR #123 as Part of #98.
  - [x] Verify issue numbers and states read back after creation.
- **Task 2 — The "Where things go" section (five ports).**
  - [x] Write the section into
        `integrations/hermes/skills/curated-thoughts-usage/SKILL.md`
        (reference body), then port byte-identically to deepseek,
        openclaw, opencode (`curated-thoughts-usage`), and claude-code
        (`skills/usage/SKILL.md`, matching its frontmatter/naming
        conventions). Placement: after the "Writing" section. Content =
        spec §A items 1-3 exactly (config-first working memory with the
        `chunks-only` pre-check against `<brain>/config.json`; the
        root-level `records/` trap; own-note lessons/decisions at
        session end via the deposit tools with the four kinds; person
        corrections as attributed supersessions with the field/flag
        mapping, the at-once/protected-on-signature effect, and the
        `wisdom_deposit` no-target fallback). MD5 parity check across
        the four `curated-thoughts-usage` copies after the write.
  - [x] Commit with explicit paths.
- **Task 3 — Version bumps + changelogs.**
  - [x] Bump one minor per port, mirror files included:
        claude-code `0.8.0 → 0.9.0` (mirror
        `.claude-plugin/plugin.json`), deepseek `0.9.0 → 0.10.0`
        (mirror `package.json`), hermes `0.11.0 → 0.12.0` (mirror
        `plugin.yaml`), openclaw `0.6.0 → 0.7.0` (mirror
        `package.json`), opencode `0.7.0 → 0.8.0` (mirror
        `package.json`).
  - [x] One CHANGELOG entry per port under the existing heading
        convention (`## <version> — <date>` is load-bearing per the
        hermes CHANGELOG header note); describe the deposit-placement
        guidance.
  - [x] README pass: the "Four skills" enumerations stay correct (no
        skill count change); touch a README only if the version-policy
        gate requires the version triple there.
  - [x] Commit with explicit paths.
- **Task 4 — Gates.**
  - [x] `python3 tools/ct_ci.py policy --base origin/main` green.
  - [x] `tests/tools/test_check_tag_drift.py` green.
  - [x] Per-port suites green at the bump heads (claude-code, deepseek,
        hermes, openclaw, opencode); re-verify the spec's claim that no
        port suite pins usage-skill prose.
  - [x] `python3 tools/ct_ci.py doctor` smoke if the repo wires it into
        CI for content-only lanes (checked at run time; not load-bearing
        if not wired).
- **Task 5 — Closeout (merge/tag held).**
  - [ ] Push; CI green on PR #123.
  - [ ] Kanban card `t_81a3730a` updated with gate receipts.
  - [ ] **STOP — merge and `*-v*` tags wait for the owner's explicit
        word** (standing gate; then the `cti-tag-release-lifecycle` SOP:
        one tag per port, 2-asset release, notes = CHANGELOG head,
        sha256 verified).

## Re-verification note

Every `[CT]` citation was verified live at CT `origin/main` @ `9492cda1`
on 2026-12-04 during lane recon (Task 0 marks). If CT main moves before
merge, Task 4 re-runs the citation spot-checks against the new head
before closeout.
