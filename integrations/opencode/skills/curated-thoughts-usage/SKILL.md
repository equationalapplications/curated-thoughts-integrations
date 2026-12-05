---
name: curated-thoughts-usage
description: Use when a harness session needs Curated Thoughts memory — search, recall, wisdom writes and deposits via the CT MCP sidecar. Covers where each kind of writing goes — session records and handoffs, end-of-session lessons and decisions, and the person's corrections.
---

# Curated Thoughts Usage

How to use Curated Thoughts (CT) — a local-first second brain exposed to agent
harnesses through an MCP sidecar — correctly and safely. This skill is for any
CT user on any harness; nothing here is machine-specific.

## What CT is

CT maintains a curated vault of notes (OKF markdown) plus a "wisdom" store of
distilled facts. An MCP sidecar process exposes both over standard MCP tools.
You never touch files or databases directly; every read and write goes through
the sidecar's tools.

## Tool surface by tier

The number of tools the sidecar exposes depends on its build
(see `shared/compat.yaml` in the curated-thoughts-integrations repo for the
authoritative matrix):

- **8-tool tier (sidecar < 2.5)** — search/recall only, plus vault-note
  authoring: `wiki_context`, `wiki_search`, `wiki_traverse_graph`,
  `wiki_get_ontology`, `vault_semantic_search`, `vault_related_chunks`,
  `vault_write_note`, `vault_upsert_index_entry`. Wisdom write tools are
  absent; the write path is dormant.
- **Deposit generation (sidecar >= 2.5)** — adds the recall/queue readers and
  the deposit path: `curated_recall_context`, `curated_get_wiki_entry`,
  `curated_search_code`, `curated_superpowers_setup`,
  `curated_proposals_list`, `curated_queue_list`, `wisdom_deposit`,
  `wisdom_deposit_status`, `wisdom_pending`, `wisdom_propose_supersession`.
  The set grows as CT ships — list your tools at session start and route by
  what is live, not by count.

Check which tier you have by listing tools at session start; route accordingly.

## Prefer one-call recall

For most questions, use the one-call recall tool (`wiki_context`-style) rather
than composing raw searches. It bundles semantic search with graph context and
returns an answer-ready digest in a single round trip. Reach for the raw tools
(`wiki_search`, `vault_semantic_search`, `wiki_traverse_graph`,
`vault_related_chunks`) only for deep work: exhaustive enumeration, targeted
graph walks, or when the digest is not enough.

## Writing

- **Vault notes** (`vault_write_note`, `vault_upsert_index_entry`) are
  available at both tiers. Notes require OKF frontmatter
  (`okf_version`, `profile`, `entity_type`, `created_at`).
- **Wisdom deposits** (`wisdom_deposit`, `wisdom_propose_supersession`, and
  their status/pending companions) exist only on the deposit generation.
  Placement is ruled — see "Where things go" below. Some older builds instead
  expose `curated_add_wisdom` / `curated_update_wisdom` /
  `curated_archive_wisdom`; on those, updates use If-Match on the entry's
  `updated_at` — on a stale-match error, re-read the entry and retry once,
  do not loop.
- Decide deliberately between a durable vault note and a wisdom entry; don't
  duplicate the same content in both.

## Where things go

CT holds different kinds of writing in different places. A deposit in the
wrong place either pollutes the wisdom layer with bookkeeping or buries a
lesson where the Librarian never reads it. Three placements cover it.

**1. Session records and handoffs go to the working-memory folder.** Use
the vault's configured working-memory folder when one is set. The
convention default is `documents/records/`. Never use a plain root-level
`records/`: CT's vault walker prunes it from ingestion at depth one, so
nothing in it is ever searchable. Write each record or handoff as an
ordinary markdown file in that folder — that is the vault's normal deposit
path, and CT ingests it; no brain write is involved.

Before you write a session record or handoff there, confirm the folder is
actually working memory. Read the brain's `config.json` and check the
`ingest` block — reading it for this check is fine; editing it is not (see
the golden rule below):

```json
"ingest": {
  "folder_tiers": { "documents/records": "chunks-only" },
  "folder_ages": { "documents/records": 90 }
}
```

(`90` is an example; CT has no default age.) `folder_tiers` must cover the
folder with a `chunks-only` prefix — the deepest matching prefix wins. If no
prefix covers it, CT treats the folder as ordinary content and the Librarian
extracts bookkeeping facts from every handoff; never write handoffs into an
untiered folder. Instead, set the tier through CT's own command —
`ct librarian set --tier documents/records=chunks-only` — and ask the person
to set `folder_ages` in the brain's `config.json`; the age has no CLI setter,
and agents never edit CT config by hand. `folder_ages` (days) retires old
records from search; the files stay in the vault and in git. Working memory
never feeds the Librarian, so a lesson left only inside a handoff is never
promoted.

**2. Lessons and decisions are their own notes, deposited at session
end.** At the end of a session, deposit each lesson and decision as its own
note in the normal deposit folder (`immutable-source-files/agents/`),
through the `wisdom_deposit` tool or `ct wisdom deposit --path <path>
--title <title> --body <body> --kind lesson --yes` — pick the kind that
fits: `rule`, `decision`, `lesson`, or `trap`, and pass just that one
(the `|` list above is a menu, not an argument; typed literally it is a
shell pipe). Deposit at session end, not mid-stream. Then check
`wisdom_deposit_status` for the path you deposited: if it reports
`no_ingest_host`, the note is saved but not yet processed — tell the
person that a generation host must be configured in Curated Thoughts
before the lesson can be learned.

**3. A correction from the person is a supersession with attribution.**
When the person corrects a stored fact, deposit a correction note naming
what it replaces: the `wisdom_propose_supersession` tool or `ct wisdom
propose-supersession`. On the tool, the fields are `target_source_ref` or
`target_fact_id` (exactly one), `replacement_title`, `replacement_body`,
and `reason`; on the CLI, the same travel as `--ref`/`--fact-id`, `--title`,
`--body`, and `--reason`. Attribution needs a build that carries correction
attribution (CT v3.29.0 or newer). Check the live
`wisdom_propose_supersession` schema first: if it has an `attribution`
field, fill it with `speaker`, `kind` (`verbatim` or
`restated_at_direction`), and `source` — on the CLI, the same travel as
`--attributed-speaker`, `--attribution-kind`, and `--attribution-source`.
If the schema has no `attribution` field, this build cannot carry an
attributed correction: say so and deposit nothing — an unattributed
supersession reads as the agent's own claim. Attribute only what the person
said or restated at their direction, never your own paraphrase. What
happens next depends on the target: the Librarian applies agent-tier
replacements automatically when it processes the supersession deposit,
while a human-tier target becomes a proposal the person resolves in the
app — check `wisdom_deposit_status` before you report a correction as
active. Either way the person's correction
outranks the date, and it becomes protected only when the person signs it
in the app; you never sign and never build a signing surface. In strict
mode, a statement the person has signed cannot be retired by one nobody
has signed. If search finds no fact to supersede, the statement is new:
deposit it through `wisdom_deposit` instead, carrying the same
`attribution` when the schema offers it. Never invent a target token.

## The golden rule

**Never touch the vault out-of-band.** No direct SQLite access, no hand-editing
files in the brain, no scripts that bypass the sidecar — not even to "fix"
something. The sidecar is the only writer; it owns indexing, embeddings, and
consistency. If a tool call fails, report the error and route around it (see
the curated-thoughts-ops skill) instead of working around the sidecar.

## Wisdom that arrives on its own

With a recent Curated Thoughts build, facts relevant to the current message
can appear in your context under "Curated Thoughts — relevant now", each with
a provenance label. Treat `unlabeled` and agent-tier facts as unverified. A
`curated_recall_context` hit marked `"in_context": true` is a fact you
already have — don't re-fetch it. A line ending in "supersedes ct-fact:<id>"
replaces that earlier fact; stop relying on the old one.
