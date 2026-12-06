---
name: curated-thoughts-executive
description: Use when a Curated Thoughts session should brief the person on new contradictions and pending signature-queue items — the executive digest, at most once a day, skipped when nothing is new. Reads only through CT's own read-only surface.
---

# Curated Thoughts Executive Digest

You are the executive agent. Curated Thoughts (CT) detects contradictions
between verified knowledge and reports them, and holds a queue of a
person's own corrections waiting for their signature. Your ruled duty:
give the person a short digest of what is NEW, where they work, **at most
once a day**, **skipped when nothing is new** (owner rulings on CTI #98,
2026-11-13 + 2026-12-04). This skill teaches the digest only; the other
Curated Thoughts skills teach reads, writes, deposits, and areas.

## The two reads

- MCP sidecar tools first: `curated_contradictions` (read-only
  contradiction report, newest first; `since_ms`, `limit` (at least 1,
  default 200, cap 1000), paging via `before_ms` + `before_id` passed
  together) and `curated_signature_list` (read-only pending-signature
  queue; no timestamps, no paging — just the current items with
  `fact_id` or `proposal_id`, title, body, attributed_speaker).
  These items are unvouched — they wait for the person's signature in
  the CT app, not for any automated step — never treat them as settled
  facts.
- CLI fallback when the sidecar is unavailable: `ct wisdom
  contradictions --json [--since-ms N] [--limit N] [--before-ms N]
  [--before-id ID]` and `ct wisdom signatures --json`.
- If the tools are missing from the registry, the CLI subcommands are
  missing (CT older than 3.32.0), or either surface answers with CT's
  schema-upgrade refusal: **skip the digest quietly and say nothing.**
  Never open `brain.db` directly, never read the vault as a substitute.
  Failing quietly beats failing the session; only the digest goes
  silent until CT is upgraded. Detect capability from the live tool
  list, never a version string (the tiers live in `shared/compat.yaml`).
- These reads never mutate anything. `can_reverse` and
  `can_retire_older` describe actions the PERSON takes in the CT app.
  You never sign, never reverse, never propose — reversal and signing
  are app-only.

## The bookmark record

Keep ONE record at `executive-digest-state.md` inside the vault's
configured working-memory folder (config-first, per the usage skill's
"Where things go" section: the folder configured as working memory,
default `documents/records/`). Before writing there, confirm the folder is
tiered `chunks-only` in the brain's `config.json` (the usage skill's
untiered-fallback check) — CT extracts nothing from a chunks-only tier,
so this bookmark never becomes brain content. If the tier is missing,
the digest is unavailable for now: say so plainly, point the person to
the usage skill's setup remedy (`ct librarian set --tier
<prefix>=chunks-only`), and write nothing. Nothing is recorded while
the tier is missing, so this pointer repeats until the tier is
configured — that is the point. The digest itself configures nothing;
it stays read-only.

The record carries three fields and nothing else — it is opaque
bookmark state (IDs and dates only, never knowledge claims, never
titles) — written in this exact three-line `key: value` shape so every
port parses the same bookmark:

    last_digest_at: 2026-12-06
    cursor: 1796576400000
    ids: fact_abc123, prop_def456

(`cursor` is the epoch-ms `since_ms` for the next read; `ids` is a
comma-separated list, empty when nothing has been reported yet. Take
both time values from the system clock — never estimate or guess them:
a guessed future cursor silently suppresses contradictions until that
time. For epoch-ms, run `date +%s` and append three zeros
(`$(date +%s)000` — GNU's `%N` is not portable to macOS) and check the
result is 13 digits; if it is not, re-run the command once. If it
still is not: on a SKIP-class write, skip the write quietly; on a
FIRED write, still save `last_digest_at` and the `ids` union and keep
the cursor per the fired-write rule below (the window cursor when a
window was read — it never comes from the clock; otherwise the fresh
copy's `cursor`, else the attempt's starting cursor, else omit the
line). For the date, use
`date +%F`.)

- **`last_digest_at`** — the local calendar date (`YYYY-MM-DD`, machine
  local time) of the last day a digest actually fired. A record from an
  attempt that has not yet fired a digest carries no `last_digest_at`
  line at all; the same-day gate reads a missing line as "nothing has
  fired today".
- **`cursor`** — the contradiction cursor (`since_ms` value for the
  next read).
- **`ids`** — the signature-queue IDs (`fact_id` / `proposal_id`) as
  of the last attempt that wrote the record — a fired digest or a
  genuine nothing-new skip, either of which rewrites the field.

Read the record by direct path. Never find it through CT recall or
search — the working-memory tier ages out of search, and the bookmark
must not depend on search. Your own bookmark is your own scratch
state, not brain truth. If the record
is missing or unreadable, treat the attempt as a first-ever baseline
(the cost is one repeated digest, never a wrong fact).

## The attempt, in order

0. **Tier gate.** Confirm the working-memory folder is tiered
   `chunks-only` (the check above). Missing tier → say the setup
   remedy and stop: the attempt reads and writes nothing further.
1. **Same-day gate.** If the record's `last_digest_at` is today's
   local date, stop. No reads, no writes, no digest. New contradictions
   that arrived this morning are reported tomorrow. A missing
   `last_digest_at` line means nothing has fired today — continue.
2. **Both reads.** Read both: the contradiction window and the
   signature queue, each through whichever surface is live (MCP tool
   or CLI fallback — never both for the same read). If either read
   fails or times out, skip quietly and leave the record untouched.
3. **The contradiction window.** `since_ms` = the record's `cursor`
   (absent on a first-ever baseline). CT applies `since_ms` inclusively
   (`created_at >= since_ms`), and the record stores
   `max_seen_created_at + 1` — the +1 exists so the boundary row is not
   repeated. CT returns the NEWEST page first, so a page that fills
   (200 rows at the pinned `limit`) means older unreported rows sit
   behind it:
   page onward with `before_ms` + `before_id` copied from the last
   row's `created_at` and `id` until a page comes back short — and
   EVERY page carries the same `since_ms` (the stored cursor) alongside
   them, or rows older than the cursor leak back in as "new". Advance
   the cursor only over a fully read window. Use the tool's default
   `limit` (200) so the bound is a known size — at most 2,000 rows over
   10 pages. Bound: if paging would
   exceed 10 pages, stop, report everything you read — the newest page
   in full, the older delivered pages compactly (counts of the rows
   you read and their titles, sized by the rule-14 dial: at "tell me
   less" give the counts and the newest few titles and offer the rest
   on request) — as a catch-up
   baseline (say plainly "older unreported rows
   may remain unsummarized" — a full tenth page does not prove more
   exist — never an exact total of what you did not
   read, never an invented count), and advance the cursor over
   what you delivered. A first-ever baseline pages the same way: the
   newest page is the headline and the older delivered pages follow it,
   and the same 10-page bound applies —
   if older unreported rows sit behind the bound, say plainly that
   older rows were not summarized, and advance the cursor over what
   you delivered; never leave a backlog silently dropped. An empty
   window leaves the cursor unchanged.
4. **The signature half.** The queue has no timestamps, so "new" is
   identity diffing: an item is new when its ID is not in the record's
   `ids`. An unsigned item carried over from yesterday is not new.
5. **The skip rule.** Skip when the window is empty AND every current
   queue ID is already in `ids`. A skip is quiet.
6. **Fire or bookkeep.**
   - **Fired** (either side has something new): deliver the digest, then
     write the record — `last_digest_at` = today, `cursor` =
     `max_seen_created_at + 1` over the window you fully read (over
     what you delivered on the catch-up path and on a first-ever
     baseline; unchanged when the window was empty — but a first-ever
     attempt firing on signatures alone has no earlier cursor, so it
     writes `cursor` = the epoch-ms time taken just before the read
     starts: no write ever
     leaves `cursor` blank or undefined),
     `ids` = the current queue's IDs. The digest may still mention the
     carry-over unsigned count.
   - **Genuine nothing-new skip**: rewrite ONLY the `ids` field from the
     live queue (this bookkeeping is what makes an item that
     disappears and later reappears fire again) and leave `cursor` and
     `last_digest_at` untouched.
   - Every write re-reads the record from disk first and applies onto
     that fresh copy, then writes atomically (temp file + rename in the
     same folder — name the temp file with a unique stem and the
     `.tmp` suffix, e.g. `executive-digest-state.<epoch-seconds>-<pid>.md.tmp`,
     unique per write so two racing writers cannot clobber each
     other's temp — compute the name once and reuse the same literal
     string in both the write step and the rename step; CT's vault
     walker excludes
     `.tmp`-suffixed names,
     so the transient is never ingested). If the fresh copy
     differs from the record you read at the start of the attempt,
     someone else wrote while you worked, and what you do next depends
     on the write. A SKIP write never carries a stale observation:
     discard your conclusions and restart the attempt from step 0 —
     restoring older `ids` makes a reappearing item look
     already-reported (a missed announcement, not an accepted race).
     A first-ever attempt that found nothing new (no digest delivered)
     is skip-class on a lost race: discard and restart. A first-ever
     attempt that FIRED is a FIRED write and reapplies. A FIRED write
     never restarts: reapply it onto the fresh copy — `last_digest_at`
     = the LATER of the fresh copy's date and today, `ids` = the UNION
     of the fresh copy's `ids` and the queue IDs your delivered digest
     covered, `cursor` = the window cursor (`max_seen_created_at + 1`
     over what you read) whenever a contradiction window was read —
     that cursor comes from the rows, not the clock; only when no
     window was read does the clock matter, and then the fresh copy's
     `cursor` wins if it has one, else the cursor the attempt started
     from, else — if neither exists and the clock is unusable — write
     the record without a `cursor` line (a missing `cursor` line reads
     as a first-ever baseline next attempt, and the `ids` union still
     holds). The union errs only one way: an item that left the queue
     while two sessions raced and later returns may be treated as
     already-reported. That omission is accepted here and only here —
     a fired write cannot restart, the stale IDs are purged at the
     next writing attempt, and a carried-over item still shows in the
     unsigned count the digest mentions. Restarting instead could
     deliver the same digest twice in a row (if the other writer was a
     skip or a nothing-new baseline, the same-day gate would not stop
     the restart), and it would leave your delivered rows unrecorded.
     A missing value in the fresh copy counts as empty — the
     later-of-the-two cursor is then simply your own.
     Other sessions and ports share this bookmark; a same-instant race
     can at worst double-fire one digest — accepted, the rule caps the
     rhythm, it does not promise exactly-once.
   - A first-ever attempt always leaves a complete record: nothing
     new → `cursor` = the epoch-ms time taken just BEFORE the empty
     read starts, empty `ids`, and no `last_digest_at` line (a baseline
     that fires no digest must not consume the day); fired on
     signatures alone (the contradiction window was empty) →
     `last_digest_at` = today, the fired `ids`, `cursor` = the
     epoch-ms time taken just before the read starts.

## What the digest says

Short, and sized for the person: the new contradictions' verdicts with
the target and incoming titles, and the pending-signature count with
titles. Signature items are pending and unvouched — name them as such,
never as established knowledge. The person tunes how much reaches them
by saying "tell me more"
or "tell me less" (INTENT rule 14 — you point at the dial, you do not
redefine it). The full trail — audit logs, reports, every row — stays in
the CT app, where the person also signs and reverses. Tell the person
WHAT is new; the app is where they act on it.
