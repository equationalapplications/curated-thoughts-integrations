# LEDGER — executive digest skill lane (PR #131)

Lane: CTI #124 · branch spec/124-executive-digest · thread
1576279384430481560. Every row carries its receipt; scratch citations are
copied here because scratch is 24h-pruned.

## Spec stage

| Event | Receipt |
|---|---|
| Gate MET verified | CT#440 closed 2026-12-06T03:08:29Z; CT v3.32.0 published 2026-12-06T04:14:02Z (releases API read live) with `curated_contradictions` + `curated_signature_list` MCP tools and `ct wisdom contradictions/signatures` CLI |
| Spec drafted | commit 9ba48f6, PR #131 opened DRAFT |
| Owner folds (D1 approval + 3 consumer-handoff details) | msgs 1579084777783566428 + 1579084785811333201; folded at bba08ad; `since_ms >= ` boundary verified live in `contradiction.rs` report SQL before folding |
| T1.5 rung 1 (haiku depth-high) | $0.0059 / 3 turns — REQUEST CHANGES, 1 MAJOR + 3 MINOR, all REAL; folded at a09750a (cursor-advance supersession: exhaustion paging, "200+" retired; ID-set rewrite; walkthrough fixture) |
| T1.5 rung 2 (sonnet effort-high depth-xhigh) | $0.1743 / 7 turns — REQUEST CHANGES, 3 MAJOR + 3 MINOR, all REAL; folded at 5dbbb00 (`last_digest_at` mechanism; record filename + by-path read + rule-7 alignment; 10-page catch-up bound; record-write rule; empty-window cursor; numbering) |
| T1.5 rung 3 (haiku depth-max) | $0.0072 / 3 turns — REQUEST CHANGES, 2 MAJOR + 3 MINOR; folded at 17dc7e2 + 99a1d52 (chunks-only tier guard + opaque-state declaration; atomic write + re-read + accepted race residual; created_at-at-insert premise pinned from `contradiction::append` — MINOR adjudicated FP with receipt; first-ever-empty write; timezone pin) |
| Ladder total | $0.187 of the $1.50 announced ceiling |

## Implementation stage

| Task | Status | Receipt |
|---|---|---|
| 0 — citation re-verification | DONE 2026-12-06 | Registry: 19 `#[tool(` in CT origin/main `src-tauri/src/mcp_server.rs` (grep count). CLI: `Contradictions { json, since_ms(allow_negative_numbers), limit, before_ms, before_id }` + `Signatures { json }` (ct.rs:589, 1259). report SQL `>= since_ms` / clamp(0,1000) / DESC+rowid / strict `<` cursor tie-break — verified live this session. append: "The only writer of the log. Append-only" + `ms_now()` — verified live. usage-spec §A-1 wording + compat.yaml "ship 17"/tools:14 — read on this branch. Mirror inventory: openclaw carries a SECOND manifest `openclaw.plugin.json` (0.8.0) — Task 3.2 covers six files, not five |
| 1 — four byte-identical skill bodies | DONE | md5 6e496ef7... equal ×4 at task time (re-verified after the compat-tier sentence add); eight-case walkthrough (a-h) walked against the drafted text — all decidable. Hash moved to f8bd19db... with the tier-skip rewording and to f5f2ab14... with the T3 cycle-1 folds — parity re-verified ×4 at each step |
| 2 — claude-code adaptation | DONE | diff vs hermes body = name line only (frontmatter description-only per port convention) |
| 3 — bumps/mirrors/compat/README/changelogs | DONE | 16 version edits across 12 files + compat.yaml 17→19 + 5 changelog sections + README rows; 6 mirror manifests incl. openclaw openclaw.plugin.json; README prose count corrections incl. pre-existing stale opencode 'three skills' |
| 4 — controller-run gates | DONE | G-POLICY ok (architecture/compat/versions); tag-drift exit 0 (expected unreleased-minor warnings); hermes 681 tests = 2 failures (clean-main baseline, verified on primary at 84386ce); claude-code 19F+3E identical on clean main; deepseek 414 passed + 4 = documented env set (#117 adjudication); openclaw 392 passed/2 skipped 0F; opencode 443 passed + 3 = documented env set; md5 parity ×4 equal; tsc --noEmit ×3 clean; ruff E9/F ×2 clean; skill pins extended not rewritten: hermes SKILLS tuple + registration tests, opencode SKILL_NAMES ×3 + doctor fixture + install fixture, deepseek SKILL_NAMES/DESCRIPTIONS + resilience pins; opencode READ_ONLY_SKILLS exemption for the curated_add_wisdom write-path term (executive teaches compat tier, no writes) |
| 5 — implementation ladder + bot sweep + flip | LADDER CONVERGED; bot sweep + flip remain | Impl rung 1 haiku-high $0.028/30t REQUEST CHANGES 1 MAJOR+3 MINOR all REAL → folded c1c4afd (content/manifest pins on the other three ports, fixture delimiter, README/install counts, changelogs tailored). Impl rung 2 sonnet-xhigh $0.48/28t REQUEST CHANGES 1 BLOCKER+4 MINOR all REAL → folded ae2566e (ci.yml stub-host ==4 → ==5, controller-verified live; packaging lists; stale "four" sweep; skill-body tier-missing + record-format pins). Impl rung 3 haiku-max $0.034/25t REQUEST CHANGES 2 MAJOR+3 MINOR all REAL (m4 same-ms collision → documented residual, not cursor change: raw max_seen would re-report boundary rows daily) → folded with spec+plan amendments: since_ms on every page, catch-up label without count, tier-missing skip-and-point, walkthrough evidence recorded in plan (8 cases). Impl ladder spend $0.543; spec+impl ladder total $0.730. REMAINING: bot-gauntlet sweep, same-PR cleanup flip (draft→ready), merge ask — HELD for Kurt |
| Merge + tags | HELD for Kurt | |

## T3+ ladder — the 3-3 cycle (owner-ordered 2026-12-06, in-thread)

| Rung | Verdict | Spend | Dispositions |
|---|---|---|---|
| T3 cycle 1 (opus-high, whole-branch range `origin/main...origin/spec/124-executive-digest`, cap $2.50 announced) | REQUEST CHANGES — 0 BLOCKER, 2 MAJOR, 6 MINOR, 1 NIT | $1.157 / 23 turns | M1 REAL (first-ever signatures-only fire left `cursor` undefined → daily re-fires; folded: first-ever always writes a complete record + 10-page bound now applies to the first-ever baseline so no backlog is silently dropped — the reviewer's "cursor = now" alternative was rejected as it would exclude the whole backlog forever, contra D3). M2 REAL (opencode 0.10.0 CHANGELOG upgrade note missing vs 0.7.0 precedent; folded). m1 REAL (tier check: "skip quietly" contradiction + missing from attempt list; folded as step 0 + plain-say wording). m2 REAL (`ids` description didn't cover nothing-new rewrites; folded). m3 REAL (example record: `clog_` prefix + a 2024 epoch value; folded to `fact_`-shape + 1796576400000 = 2026-12-06 12:00 EST, controller-verified with `date`). m4 REAL (spec :252 stale counted label + :455 "cannot occur" vs the accepted residual; both folded). m5 REAL (INTENT rule-7 interpretation departure → recorded as the spec's Open questions owner item; disclosed in the merge ask per AGENTS.md rule 2). m6 REAL (LEDGER stale md5/case count + duplicated row; folded). NIT declined (deepseek SKILL_DESCRIPTIONS vs frontmatter divergence follows existing port precedent, receipt: sibling entries differ the same way) |
