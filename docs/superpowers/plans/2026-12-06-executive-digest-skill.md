# Plan — executive digest skill (curated-thoughts-executive, five ports)

**Date:** 2026-12-06
**Spec:** `docs/superpowers/specs/2026-12-06-executive-digest-skill-design.md`
(Status: Reviewed; T1.5 ladder converged — 3 rungs, all findings
dispositioned, spend $0.187)
**Branch:** spec/124-executive-digest
**Issue:** #124 (Part of #98)

## Ground rules (inherited from the spec; not restated)

D1 record contract (three fields, write rule, write safety, by-path
read, chunks-only tier guard), D2 older-CT quiet skip, D3 exact page
totals, exhaustion + 10-page catch-up bound, five-port parity with
claude-code name/frontmatter adaptation. The plan re-derives nothing the
spec pins; where a Step finds the spec wrong, STOP and fold a spec
revision first.

## Task 0 — Step 0 citation re-verification (before any skill text)

Re-verify every `[CT]` claim live against curated-thoughts `origin/main`
and record receipts in LEDGER.md:

1. `curated_contradictions` / `curated_signature_list` still in the
   sidecar registry (19 names) with the descriptions the spec quotes.
2. `ct wisdom contradictions` / `ct wisdom signatures` CLI arms +
   `--json` flags exist with the spec's option sets.
3. `contradiction::report` WHERE: `created_at >= since_ms`; page cap
   `clamp(0, 1000)`; ORDER BY `created_at DESC, rowid DESC`; cursor
   `before_ms` strict `<` with rowid tie-break vs `before_id`.
4. `contradiction::append` sole-writer doc comment + `ms_now()` stamp.
5. Usage skill's "Where things go" working-memory wording (config-first,
   `documents/records/`, chunks-only untiered-fallback check) — the
   digest skill inherits its phrasing.
6. `shared/compat.yaml` tier commentary still says "ship 17" (the fold
   target) and `tools: 14` minimum.

**Gate:** every receipt checked off in LEDGER.md; any mismatch = spec
revision before Task 1.

## Task 1 — the skill bodies (four byte-identical ports)

Write `integrations/<port>/skills/curated-thoughts-executive/SKILL.md`
for hermes, deepseek, openclaw, opencode — byte-identical bodies
(`md5sum`-equal at Task 4). Content per spec §2, in this order:

1. frontmatter: `name: curated-thoughts-executive`, description covers
   the trigger ("when new contradictions or pending signatures should
   reach the person — the once-a-day executive digest").
2. What the digest is; the owner rulings it implements (once/day, skip
   when nothing new, rule-14 sizing).
3. The record contract: `executive-digest-state.md` in the configured
   working-memory folder (config-first `documents/records/`), three
   fields, by-path read, chunks-only tier guard, write rule (3 cases)
   + write safety (re-read, temp+rename, accepted race residual).
4. The reads: MCP tools first, CLI fallback; D2 quiet skip on absence
   or refusal; never open brain.db.
5. Cursor + paging: inclusive `since_ms`, `max_seen + 1` advance after
   exhaustion, `(before_ms, before_id)` mechanics, 10-page catch-up
   bound with honest labeling.
6. Signature half: no timestamps — ID-set diffing, rewrite-on-genuine-
   skip, reappearance fires.
7. What it never does: no signing, no reversal, no mutation (app-only),
   sizing points at the INTENT rule-14 dial.

**Gate — WALKED, outcomes recorded (impl rung-3 fold; case (i) added by
the T3 cycle-1 fold; cases (j)-(k) added by the CodeRabbit r1 folds).**
The case walkthrough (spec test plan item 5, amended to eight cases by
the impl ladder, nine by the T3 cycle-1 fold, eleven by the CodeRabbit
r1 folds) was walked against the frozen text; the deciding text and
outcome per case:

- (a) empty window + unchanged set → skip; cursor/date unchanged; `ids`
  rewritten from the live queue (decided by attempt step 5 + step 6
  genuine-skip arm).
- (b) new contradictions within one page → fires; cursor =
  `max_seen_created_at + 1`; `last_digest_at` = today (steps 3, 6 fired
  arm).
- (c) carry-over unsigned item, no new contradictions → skip; `ids`
  rewritten (steps 4-6).
- (d) filled first page → EVERY page carries the same `since_ms` plus
  `(before_ms, before_id)` (impl rung-3 amendment); exhaustion to a
  short page; exact total; cursor advanced only after the short page
  (step 3).
- (e) same-day second attempt → step 1 gate: no reads, no write.
- (f) one read fails → step 2: record untouched, quiet skip.
- (g) window past the 10-page bound → catch-up baseline over the newest
  page, label "older unreported rows were not summarized" (no count —
  impl rung-3 amendment), cursor advanced over what was delivered
  (step 3 bound).
- (h) working-memory folder not `chunks-only` → say so plainly, point
  the person at the usage skill's setup remedy, write nothing; the
  pointer repeats until the tier is configured (bookmark-record
  section + attempt step 0, T3 cycle-1 fold m1).
- (i) first-ever attempt, signatures new, contradiction window empty →
  fires; `cursor` = the epoch-ms time taken just before the read
  starts, so the record never carries a blank cursor — a blank would
  read as an unreadable record, discard the carried `ids`, and re-fire
  the same items daily (T3 cycle-1 fold M1).
- (j) the record changed since the attempt started → depends on the
  write: a SKIP write discards its conclusions and restarts from
  step 0 (the tier gate — the skill's "step 0" and the spec's "first
  step" are the same step); a first-ever attempt that found nothing
  new is skip-class (no digest delivered → discard and restart),
  while a first-ever attempt that FIRED is a fired write and
  reapplies; a FIRED write never restarts — it reapplies onto the
  fresh copy (`last_digest_at` = today, `ids` = the UNION of the
  fresh copy's `ids` and the queue IDs the delivered digest covered,
  `cursor` = the later of the two cursors) and writes, so there is no
  immediate re-delivery and the delivered rows stay recorded; the
  union's one error (a raced leave-and-return item may look
  already-reported) is an accepted omission residual — scoped to this
  arm, since a fired write cannot restart and the item still shows in
  the carry-over count (write-safety bullet + spec write-safety
  paragraph, CR r1 + T4 cycle-1/2/3 folds).
- (k) first-ever attempt, nothing new anywhere → the record carries
  `cursor` (taken just before the empty read) and empty `ids` but NO
  `last_digest_at` line, so the same-day gate stays open and a later
  attempt the same day can still fire (first-ever bullet + record
  fields + attempt step 1, CR r1 fold).

Every case is decidable from the shipped text alone.

## Task 2 — claude-code adaptation

`integrations/claude-code/skills/executive/SKILL.md` — same body, name
and frontmatter adapted per the claude-code convention (compare against
the port's existing `usage/SKILL.md` head). No other body edits.

## Task 3 — version bumps, mirrors, compat, README, changelogs

1. Five `integration.yaml` minor bumps: claude-code 0.10.0, deepseek
   0.12.0, hermes 0.13.0, openclaw 0.9.0, opencode 0.10.0.
2. The five `version_mirror` manifests move with them (claude-code
   `.claude-plugin/plugin.json`, deepseek `package.json`, hermes
   `plugin.yaml`, openclaw `package.json`, opencode `package.json`).
   Check each port for a SECOND mirrored manifest (e.g. openclaw's
   `openclaw.plugin.json` moved with the #117 lane bumps) and move it
   too.
3. `shared/compat.yaml`: `v2.5-full` notes — "current CT builds (3.29.x)
   ship 17" → "CT v3.32.0+ ships 19 — adding curated_contradictions and
   curated_signature_list (issue #440's read surface)". `tools: 14`
   UNCHANGED.
4. Five CHANGELOG sections (new-skill description, one per port).
5. README: skills bullet + any per-port enumerations gain the fifth
   skill; per-port version rows move (re-check the rows the #97 lane
   touched).
6. docker-agent untouched.

## Task 4 — controller-run gates (all green before the review ladder)

1. `python3 tools/ct_ci.py policy --base origin/main` (G-POLICY).
2. Tag-drift check (`tests/tools/test_check_tag_drift.py`).
3. compat.yaml validates against `shared/compat.schema.json` (pin the
   exact runner — locate the schema-validation entry point during Task
   0; if none exists, the policy gate's own schema load is the check).
4. Per-port unit suites at the bump heads, judged by baseline parity
   (cti-lane-start known-env set; isolation + clean-HEAD receipts for
   any failure).
5. `md5sum` parity across the four non-claude-code bodies; the
   claude-code diff is name/frontmatter-only.

## Task 5 — implementation review + closeout

1. T1.5 review-depth ladder fresh-full on the implementation diff
   (haiku high → sonnet effort-high xhigh → haiku max), stage gate
   between rungs; fold + verify.
2. Bot-gauntlet sweep (all surfaces; private-repo visibility checked
   first; never request a review).
3. Same-PR cleanup flip (draft → ready) with spec Status and plan
   checkboxes finalized.
4. **Merge ask → HELD for Kurt's final word.** Post-merge: five tags one
   at a time with 2-asset release verification + `sha256sum -c` — also
   HELD until Kurt says go after merge.

## Deviations

(None during implementation — every deviation from the spec is a
STOP-and-fold, not a local fix. Recorded in-PR spec amendments: the
impl-ladder rungs folded cursor/catch-up/tier-missing wording into the
spec (rung receipts in the LEDGER); the T3 cycle-1 review fold amended
the first-ever cursor rule and added an owner question under the
spec's Open questions (T3 receipts in the LEDGER).)
