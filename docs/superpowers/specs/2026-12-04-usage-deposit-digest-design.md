# The usage-skill deposit rules and the executive digest — design

**Date:** 2026-12-04
**Status:** Reviewed — owner sign-off 2026-12-04 (Discord msg
1578572187991023657, "Approved"); rulings + four detail folds in the
Addendum. Plan phase opens; merge/tag held for the owner's final word.
**Branch:** spec/98-usage-deposit-digest
**Priority:** normal
**Issue:** #98

Evidence marks: `[V]` = read on disk in this lane tree at `cf9f00a`
(`origin/main` at lane open, PR #121 merged). Citations into
curated-thoughts are marked `[CT]` and were verified live at that repo's
`origin/main` @ `9492cda1` on 2026-12-04 (merge commit of PR #438, the
#346 implementation). The plan's Step 0 re-verifies each citation before
code is written.

**Gate note.** Issue #98 was whole-requeued behind curated-thoughts#346
(owner ruling 2026-12-02, msg 1577693538823577711; re-affirmed 2026-12-04,
msg 1578420899298934906, gate condition = PR #438's merge). CT PR #438
merged 2026-12-05T00:15:24Z at `9492cda1`; CT #347 shipped earlier
(working-memory, v3.13.0). Both dependencies of #98 are now live, and the
owner directed this pickup. Tagging is further gated on CT publishing
v3.29.0 — draft at review time, the first release carrying #346's
correction attribution (T4-R1 M1). This spec covers the issue's full scope and carries the owner-ruled
split where CT-side ground truth is missing (§B, Addendum).

## Problem

Each integration ships a `usage` skill that teaches the agent how to use
Curated Thoughts safely. It says how to read and how to write, but not
**where** each kind of writing belongs. Today an agent can deposit a
session record beside a real lesson, and the Librarian then extracts
bookkeeping ("merged PR #X, stopped at step 3") into the wisdom layer,
where it stays forever. The reverse loss also exists: a lesson written
only inside a session handoff is never promoted, because the working
memory never feeds the Librarian.

Issue #98 rules where things go (owner rulings, 2026-11-13, recorded on
the issue), and adds one new duty for an executive agent: give the owner
a short digest of the contradiction report, where the owner works, only
when there is something new.

Nothing was implemented when this spec was first written; the first pass
is implemented on this branch (PR #123).

## Ground truth: what CT ships today (the skill only points at it)

- **Working memory is a configured vault folder, not a fixed name.** The
  owner tiers a folder `chunks-only` with `ingest.folder_tiers` and gives
  it an age with `ingest.folder_ages` (days). Chunks-only folders are
  searchable and the Librarian extracts nothing from them; after the age,
  their chunks drop out of search. The file stays in the vault and in git
  (`specs/2026-11-13-working-memory-age/spec.md` §1-§3 [CT], shipped
  v3.13.0).
- **The folder name is a CTI convention, and one vault path is a trap.**
  CT decided at OQ1 (owner, 2026-11-13): no code default in CT; the
  convention belongs to CTI. CT's vault walker prunes a root-level
  `records/` folder from ingestion — `records` is an excluded root dir,
  pruned at depth 1 only, and deeper same-named dirs are ordinary content
  (`walk_vault.rs:293-298`, `EXCLUDED_ROOT_DIRS` [CT]). So a working
  memory at plain `records/` would never be searchable. CT's own example
  uses `documents/records` (`specs/2026-11-13-working-memory-age/spec.md`
  §3.6 [CT]). The skill must name an ingestible prefix.
- **Lessons and decisions deposit through CT's own deposit tools.** The
  MCP sidecar exposes `wisdom_deposit` (append-only fact file under
  `immutable-source-files/agents/`, with an optional `kind` of rule,
  decision, lesson, or trap) and `wisdom_deposit_status`
  (`src-tauri/src/mcp_server.rs` tool registry [CT]). The CLI twin is
  `ct wisdom deposit --path --title --body [--tag]... [--repo-path]
  [--kind rule|decision|lesson|trap] [--yes]` (`tools/src/bin/ct.rs:449-479`
  [CT]).
- **A correction from the person is a supersession with attribution.**
  The MCP tool `wisdom_propose_supersession` gained attribution params in
  PR #438 (W6); the CLI twin is `ct wisdom propose-supersession
  --ref <token>|--fact-id <id> --title --body --reason
  --attributed-speaker <who> --attribution-kind verbatim|restated_at_direction
  --attribution-source <handle> --yes` (`tools/src/bin/ct.rs:482-508` [CT];
  the three attribution flags come together or not at all). CT's judge
  gives the person's correction precedence, so it takes effect at once
  (newest statement wins, #346 W1-W5 [CT]).
- **The signature that protects a correction is app-only.** The list of a
  person's corrections that await a signature is `signature_list`
  (`src-tauri/src/db/queue.rs:491-513`, W6.2 [CT]), surfaced in the app's
  QueueMode. Signing happens in the Curated Thoughts app. This is exactly
  what the issue rules: out of scope here, no signing screen is built.
- **The contradiction report is app-only.** `contradiction_report_cmd`
  serves the app's Timeline tab (`src-tauri/src/timeline_api.rs:17-27`,
  W8.2 [CT]). The reverse command's doc comment states the ruling
  directly: "App-only: no MCP or CLI surface (DD11)"
  (`timeline_api.rs:29` [CT]). The agent-facing MCP surface is 17 tools
  (`src-tauri/src/mcp_server.rs` [CT]); none of them reads the report or
  the signature list.
- **Five active ports.** The integrations that ship skills are
  claude-code, deepseek, hermes, openclaw, and opencode. docker-agent
  ships no usage skill and was untouched by the #97 lane (PR #121
  precedent). This lane follows the same five-port set.

## Design

### A. Deposit placement rules — in scope, unblocked

Each port's usage skill (`integrations/<port>/skills/curated-thoughts-usage/SKILL.md`,
named `usage` in claude-code) gains one new section, **"Where things go"**,
after the existing "Writing" section. The section is instructions only;
every mechanism it names is CT's own, never reimplemented (INTENT rule 7).

The section teaches three placements, in the issue's ruled order:

1. **Session records and handoffs go to the working-memory folder.** The
   skill is config-first: the agent uses the vault's configured
   working-memory folder when one is set, and falls back to the
   convention prefix **`documents/records/`** when it is not. The skill
   states the one configuration pair that makes the folder working
   memory: `ingest.folder_tiers` set to `chunks-only` on the folder's
   prefix, and `ingest.folder_ages` set to the folder's age in days. The
   skill adds the untiered-fallback check: before writing session
   records or handoffs there, the agent checks the brain's `config.json`
   (the brain config file that carries the `ingest` block) and confirms
   a `chunks-only` prefix covers the folder — the deepest matching prefix
   wins; if none does, the folder is ordinary Librarian-extracted
   content. Reading that file for the check is fine; editing it is not.
   If the tiering is missing, the agent sets the tier through CT's own
   command (`ct librarian set --tier <prefix>=chunks-only`), asks the
   person to set `ingest.folder_ages` in the brain's `config.json` — the
   age has no CLI setter, and the agent never edits CT config by hand —
   and it never writes handoffs into an untiered folder.
   CT makes a tiered folder searchable and extracts nothing from it. The
   skill keeps the explicit trap callout: a plain root-level `records/`
   folder is pruned from ingestion by CT's vault walker, so nobody
   configures a dead path. It also states what working memory never
   does: a lesson left only inside a handoff is never promoted to a
   fact.
2. **Lessons and decisions are deposited as their own notes at the end of
   a session**, in the normal deposit folder (`immutable-source-files/agents/`),
   through `wisdom_deposit` (MCP) or `ct wisdom deposit --kind` (CLI),
   so the Librarian reads them. The skill names the kinds that exist:
   rule, decision, lesson, trap. It sets the timing rule: deposit at
   session end, not mid-stream.
3. **A correction from the person is deposited as a correction note**,
   through `wisdom_propose_supersession` (MCP) or `ct wisdom
   propose-supersession` (CLI) with the three attribution fields filled
   from the person's own words, naming the statement it replaces. The
   skill states the two-step effect, refined against the shipped tool
   semantics (T4-R1 M1): on an agent-tier target the Librarian applies
   the replacement automatically; on a human-tier target it becomes a
   proposal the person resolves in the app. Either way the person's
   correction outranks the date, and it becomes protected only when the
   person signs it in the Curated Thoughts app. The agent never signs,
   never builds a signing surface, and never treats an unsigned
   correction as weaker than a signed one for precedence — with the
   strict-mode caveat stated, because INTENT rules that in strict mode a
   statement the person has signed cannot be retired by one nobody has
   signed. The skill notes the tool-surface mapping, the attribution
   version condition (the live schema check: attribution needs CT
   v3.29.0 or newer — on an older build the agent says so and deposits
   nothing, because an unattributed supersession reads as the agent's
   own claim), and the no-target fallback: if a search finds no existing
   fact to supersede — no `--ref`/`--fact-id` target exists — the
   statement deposits as a new note through `wisdom_deposit` instead,
   carrying the same attribution; the agent never invents a target
   token.

Each port's skill section is identical in substance. Only the frontmatter
and prose voice match the port's existing skill conventions, as the #97
lane did for the areas skill.

### B. The executive digest — ruled, but its read surface does not exist

The issue's items 4-5 rule the digest: the full record (retired
statements with what replaced them, promotions, partial conflicts,
corrections awaiting a signature) is a list in the Curated Thoughts app;
the executive agent gives a short digest where the person works, at most
once a day, skipped when nothing changed, sized by Rule 14's dial (the
rhythm is ruled in the issue's first comment).

The ground truth blocks the agent side of that ruling: both reads the
digest needs — the contradiction report and the corrections-awaiting-
signature list — are app commands only. CT's #346 design decision DD11
put them there on purpose. No CLI subcommand and no MCP tool reads them
today, and CTI cannot add one: integration code writes nothing to the
brain and the digest only reads, but there is nothing for it to read
through.

The owner ruled the split (OQ-1, 2026-12-04, option 1): **the deposit
rules ship now across all five active ports; the digest's agent side is a
follow-up CTI lane gated on a curated-thoughts issue.** This spec does
not create an executive skill pointing at a command that does not exist.
The follow-up lane needs two pieces, in order:

1. A curated-thoughts issue asking for a **strictly read-only**,
   agent-facing surface over both reads the digest needs: the
   contradiction report and the pending-signature queue (a `ct wisdom
   contradictions --json` CLI read, an MCP tool, or both — CT's lane to
   choose). The ask is read-only by ruling: reversal and human signing
   stay app-only, keeping DD11's trust boundary intact. Only the read
   half crosses to agents.
2. A CTI lane that adds the executive skill (new
   `curated-thoughts-executive` skill beside the existing four on all
   five ports) with the digest rules: read through the read-only
   surface, tell the person what is new, at most once a day, skip when
   nothing changed, size by Rule 14's dial. The lane opens only when the
   curated-thoughts issue ships its surface.

## Files changed (the whole PR)

- `integrations/claude-code/skills/usage/SKILL.md` — gains the
  "Where things go" section.
- `integrations/deepseek/skills/curated-thoughts-usage/SKILL.md` — same.
- `integrations/hermes/skills/curated-thoughts-usage/SKILL.md` — same.
- `integrations/openclaw/skills/curated-thoughts-usage/SKILL.md` — same.
- `integrations/opencode/skills/curated-thoughts-usage/SKILL.md` — same.
- `integrations/<port>/integration.yaml` — one minor version bump per
  port (five bumps), per the tag-release lifecycle.
- `integrations/<port>/CHANGELOG.md` — one section per port describing
  the new deposit-placement guidance.
- READMEs that enumerate skills per port, if any list the usage skill's
  coverage — checked at plan time; the #97 lane touched them for the
  areas skill, so the same pass applies here.

docker-agent is untouched: it ships no usage skill (PR #121 precedent).

The executive skill (§B) lands in a follow-up lane, not this PR.

## Test plan

1. **Policy gates.** `python3 tools/ct_ci.py policy --base origin/main`
   passes (G-POLICY). Tag-drift check passes (`tests/tools/test_check_tag_drift.py`).
2. **Per-port suites.** The five ports' unit suites pass at the bump
   heads. The skill change is content-only; the suites that pin skill
   prose (claude-code's golden-rule and frontmatter pins) are extended,
   not rewritten — the lane adds a placement pin (T4-R1 m5), and the
   plan re-verifies each port's suite at its bump head.
3. **Content parity check.** A new lightweight check (or a plan-time
   manual diff) verifies the five skill sections carry the same three
   placements and the same two config keys, mirroring how the #97 lane
   kept the areas skill sections in parity.
4. **Citation re-verification.** The plan's Step 0 re-verifies every
   `[CT]` citation against CT `origin/main` before any skill text is
   written (ct-spec-authoring ground truth: cite path/file verification).
5. **Releases.** After merge, one `*-v*` tag per port per the
   `cti-tag-release-lifecycle` SOP: version triple agreement
   (integration.yaml / CHANGELOG / README), 2-asset release, notes =
   CHANGELOG head, sha256 verified.

## Alignment with INTENT.md

- **Rule 7 (agents deposit through CT's own tools).** Every mechanism the
  skill names is CT's own deposit path (`wisdom_deposit`,
  `wisdom_propose_supersession`, and their CLI twins). Integration code
  writes nothing to the brain; the digest, when it lands, only reads.
- **Out of scope stays out of scope.** No review or signing screen is
  built. Signing happens in the Curated Thoughts app; the skill only
  names it.
- **Rule 13 and rule 14 (routing and the dial).** Covered by #96, per the
  issue. The digest's sizing rule points at Rule 14's dial without
  redefining it.
- **CTI owns conventions.** The working-memory folder name is a
  convention, and CT's own working-memory spec assigns that convention to
  CTI (OQ1, owner 2026-11-13). This skill is the carrier. CT code keeps
  no hard-coded folder name from this lane.
- **From one agent to a team.** The executive digest is the first
  executive-agent duty in this repo's story (INTENT, "From one agent to a
  team"). Shipping its rules later, against a real read surface, keeps
  the story honest; shipping dead instructions now would not.

## Rejected alternatives

- **Ship the executive skill now, pointing at the app.** An agent cannot
  drive the app's Timeline tab. The skill would instruct a read that
  cannot happen, and every port would carry dead text until CT shipped a
  surface. Rejected.
- **Add the contradiction read to the MCP sidecar from CTI.** CTI writes
  no brain code; the sidecar ships from curated-thoughts. A CTI PR cannot
  add a CT tool. Rejected.
- **Hard-code `records/` as the working-memory folder.** CT's walker
  prunes a root-level `records/` folder from ingestion, so the ruling's
  "CT makes them searchable" would silently fail. The convention is
  `documents/records/`. Rejected.
- **Have the skill tell the agent to deposit session records as wisdom
  facts instead.** This is the exact failure #347 exists to stop:
  bookkeeping facts pollute the wisdom layer forever. Rejected.
- **Hold both halves in one PR until CT ships the read surface.** The
  deposit rules are a small, complete, owner-ruled unit; the digest
  waits on a CT lane with its own schedule. One PR per unblocked pass
  (the #116 precedent) covers this PR; the digest gets its own when its
  gate opens. Rejected holding the merge hostage to the CT lane.

## Addendum — owner rulings (2026-12-04, Discord msg 1578570402865741948)

- **OQ-1 (the split): option 1.** Ship the deposit rules ("Where things
  go") across all five active ports now. File the curated-thoughts issue
  requesting a **strictly read-only** MCP/CLI surface for the
  contradiction report and the pending-signature queue — reversal and
  human signing stay strictly app-only, per DD11's trust boundary. Track
  the executive digest skill as a follow-up CTI lane gated on that
  curated-thoughts issue (ruled into §B).
- **OQ-2 (the working-memory prefix): concrete default, config-first.**
  Keep `documents/records/` as the default convention, paired with
  config-first wording — the agent uses the vault's configured
  working-memory folder when set, defaulting to `documents/records/`,
  and keeps the explicit callout that root-level `records/` is pruned
  from CT's walk so nobody configures a dead path (folded into §A item
  1).

With this addendum folded, the spec is complete.

**Approved** — owner sign-off 2026-12-04, Discord msg 1578572187991023657,
with four detail folds, all landed in the body above:

1. **Untiered-fallback check (§A item 1).** The skill must have the agent
   confirm `chunks-only` is configured in the brain's `config.json`
   before writing session handoffs to the working-memory folder, and
   surface/configure it if missing — CT treats an untiered
   `documents/records/` as ordinary Librarian-extracted content. Plan
   Step 0 pins the exact config file path.
2. **MCP field names + no-target fallback (§A item 3).** Step 0 verifies
   the exact `wisdom_propose_supersession` MCP field names alongside the
   CLI flags; the skill notes the fallback to `wisdom_deposit` when no
   existing fact offers a supersede target.
3. **Rejected-alternatives lead-in (bullet 5)** retitled to "Hold both
   halves in one PR until CT ships the read surface" to match the body.
4. **Tracker hygiene.** The upstream curated-thoughts read-only-surface
   issue and the gated CTI executive-digest follow-up issue are opened at
   lane start, and PR #123 is linked as Part of #98 so items 4-5 stay
   tracked after merge.

Merge and tagging are held for the owner's final word (standing gate).

## Addendum — Tier-4 review round 1 (T4-R1) and its folds

**Verdict: REQUEST CHANGES — no blockers, 4 majors (M1-M4), 7 minors**
(Fable, 2026-12-04, $2.54, session `f6b8bc92`; full text at
`/mnt/kv-work/review-cti-98/t4-r1.log`). All findings adjudicated against
live ground truth and folded; the reviewer's own CT checkout was stale
(behind `9492cda1`), so its M1 line-citations were re-verified at CT
`origin/main` before folding:

- **M1 (valid, refined).** The live sidecar's `wisdom_propose_supersession`
  schema carries no `attribution` param (verified on this machine's
  deployed sidecar), and CT Latest at review time was v3.28.2 — v3.29.0
  (draft) is the first release carrying W6 attribution. Folded as the
  version condition + live-schema check in §A item 3 and the tagging gate
  in the header. The reviewer's "takes effect at once is wrong" is also
  valid for human-tier targets: the live tool description says agent-tier
  replacements apply automatically and human-tier targets become
  proposals the person resolves in the app — §A item 3 refined
  accordingly (the ruling's substance — the person's correction outranks
  the date — is unchanged).
- **M2 (valid).** The tier fix now names CT's own command
  (`ct librarian set --tier`, verified at `9492cda1`, ct.rs LibrarianCmd::Set);
  `folder_ages` has no CLI setter (verified: no grep hit in ct.rs), so the
  person sets it; the read-only config check is carved out against the
  golden rule. §A item 1 and the skill text carry it.
- **M3 (valid).** The fallback `wisdom_deposit` now carries the same
  attribution (the live `wisdom_deposit` schema accepts it — verified).
- **M4 (valid).** The usage skill's trigger description now covers the
  deposit-placement duties (same class as #97's T3-c2 M2).
- **m1-m7 (all folded).** The stale 14-tool tier list is trued up in the
  skill and in `shared/compat.yaml` (live 17-tool deposit generation;
  pre-3.29 tool names noted); the strict-mode caveat is stated; the
  deepest-prefix wording replaces "absent key"; the untiered-refusal and
  the record write mechanism (ordinary markdown file, no brain write) are
  named; the duplicate sentence, the double blank line, and the bare `90`
  are fixed; a placement pin lands in claude-code's
  `test_skills_content.py` (`WHERE_THINGS_GO_MARKERS`); the stale spec
  lines and the inaccurate test-plan claim are corrected.

Flagged for the owner (no ruling needed to merge, but worth eyes): §A
item 3's refinement of "takes effect at once" to the shipped
agent-tier/human-tier mechanics is a ground-truth refinement of the
2026-11-13 ruling's wording, not a change to its substance.

## Addendum — CodeRabbit round 1 (CR-R1) and its folds

**CHANGES_REQUESTED** at `effce29` (pre-T4-R1-fold), 2026-12-05 01:16Z.
Adjudicated against head `0f147c5`: the tier-listing, config-read
carve-out, inherited-tier (deepest-prefix), and human-tier-async findings
were already fixed by the T4-R1 fold. Still-valid findings folded:

- **`--kind` shell-pipe trap (valid).** The skill showed
  `--kind rule|decision|lesson|trap`; typed literally that is a shell
  pipe. Now shows one valid value and names the four as a menu.
- **Unprocessed-deposit signal (valid, verified).** `no_ingest_host` is a
  real deposit state (CT `wisdom_deposit.rs:493-516`). The skill now says:
  check `wisdom_deposit_status` after the deposit; on `no_ingest_host`,
  tell the person the note is saved but unprocessed until a generation
  host is configured — and the same status check gates reporting a
  correction as active (agent-tier application is a background kick).
- **Linked-Issues recording (valid).** The owner's OQ-1 option-1 ruling
  (2026-12-04) is recorded on issue #98: this PR narrows to the deposit
  rules and no longer closes #98 — #98 stays open as the umbrella for the
  digest half, which is tracked as #124 gated on curated-thoughts#440.
