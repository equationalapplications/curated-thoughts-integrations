---
name: curated-thoughts-usage
description: Use when a harness session needs Curated Thoughts memory — search, recall, or wisdom writes via the CT MCP sidecar.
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

The number of tools the sidecar exposes depends on its version
(see `shared/compat.yaml` in the curated-thoughts-integrations repo for the
authoritative matrix):

- **8-tool tier (sidecar < 2.5)** — search/recall only, plus vault-note
  authoring: `wiki_context`, `wiki_search`, `wiki_traverse_graph`,
  `wiki_get_ontology`, `vault_semantic_search`, `vault_related_chunks`,
  `vault_write_note`, `vault_upsert_index_entry`. Wisdom write tools are
  absent; the write path is dormant.
- **14-tool tier (sidecar >= 2.5)** — adds the wisdom write path:
  `curated_add_wisdom`, `curated_update_wisdom`, `curated_archive_wisdom`
  and companions. All read tools remain.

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
- **Wisdom writes** (`curated_add_wisdom` / `curated_update_wisdom` /
  `curated_archive_wisdom`) exist only at the 14-tool tier. Updates use
  If-Match on the entry's `updated_at`; on a stale-match error, re-read the
  entry and retry once — do not loop.
- Decide deliberately between a durable vault note and a wisdom entry; don't
  duplicate the same content in both.

## Where things go

CT holds different kinds of writing in different places. A deposit in the
wrong place either pollutes the wisdom layer with bookkeeping or buries a
lesson where the Librarian never reads it. Three placements cover it.

**1. Session records and handoffs go to the working-memory folder.** Use
the vault's configured working-memory folder when one is set. The
convention default is `documents/records/`. Never use a plain root-level
`records/`: CT's vault walker prunes it from ingestion, so nothing in it is
ever searchable.

Before you write a session record or handoff there, confirm the folder is
actually working memory. Read the brain's `config.json` (inside the brain
directory) and check the `ingest` block:

```json
"ingest": {
  "folder_tiers": { "documents/records": "chunks-only" },
  "folder_ages": { "documents/records": 90 }
}
```

`folder_tiers` must mark the folder `chunks-only`. An absent key means CT
treats the folder as ordinary content, and the Librarian extracts
bookkeeping facts from every handoff. If the tiering is missing, surface
that to the person and offer to add it before you deposit. `folder_ages`
(days) retires old records from search; the files stay in the vault and in
git. Working memory never feeds the Librarian: a lesson left only inside a
handoff is never promoted to a fact.

**2. Lessons and decisions are their own notes, deposited at session
end.** At the end of a session, deposit each lesson and decision as its own
note in the normal deposit folder (`immutable-source-files/agents/`),
through the `wisdom_deposit` tool or `ct wisdom deposit --path <path>
--title <title> --body <body> --kind rule|decision|lesson|trap --yes`.
Deposit at session end, not mid-stream. A lesson left only inside a handoff
is never promoted.

**3. A correction from the person is a supersession with attribution.**
When the person corrects a stored fact, deposit a correction note naming
what it replaces: the `wisdom_propose_supersession` tool or `ct wisdom
propose-supersession`. On the tool, the fields are `target_source_ref` or
`target_fact_id` (exactly one), `replacement_title`, `replacement_body`,
`reason`, and `attribution` with `speaker`, `kind`, and `source`. On the
CLI, the same travel as `--attributed-speaker`, `--attribution-kind`
(`verbatim` or `restated_at_direction`), and `--attribution-source`.
Attribute only what the person said or restated at their direction — never
your own paraphrase. The correction takes effect at once, because the
newest statement wins. It becomes protected only when the person signs it
in the Curated Thoughts app. You never sign and never build a signing
surface. If search finds no fact to supersede, the statement is new:
deposit it through `wisdom_deposit` instead. Never invent a target token.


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
