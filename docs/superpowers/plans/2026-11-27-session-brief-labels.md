# Session-start brief + provenance/kind labels (CTI PR A) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every CTI host's session start uses `ct wisdom brief` (falling back to today's `ct recall`), and every renderer labels every fact with ` (provenance: X) (kind: Y)`.

**Architecture:** One brief client per language: Python in the shared `ct_wisdom.py` (used by Hermes, Claude Code, Docker Agent), TypeScript in `packages/ct-wisdom-core` (used by DeepSeek, OpenCode, OpenClaw). Each host keeps its own orchestration (memo, store, breaker, budget) and only swaps "recall" for "fetch bootstrap". Labels come from one helper per language. A shared golden fixture holds the two activity renderers to the same bytes.

**Tech Stack:** Python 3 stdlib (unittest, subprocess), TypeScript (Node 22, vitest, pnpm), `ct` CLI JSON.

**Spec:** `docs/superpowers/specs/2026-11-27-session-brief-labels-design.md` (status Reviewed, `efcab2b`). Section numbers below (6.1, 6.2, …) refer to it. Executors read both documents.

## Global Constraints

- The 9 shared Python scripts must stay byte-identical across `integrations/{hermes,claude-code,docker-agent}/scripts/`: `ct_env.py ct_status.py ct_preflight.py ct_ledger.py ct_wisdom.py ct_wisdom_live.py ct_wisdom_verbose.py ct_wisdom_log.py ct_wisdom_activity.py`. Edit the Hermes copy, then `cp` it to the other two. `ct_wisdom_activity.py` imports only `ct_ledger` and `ct_wisdom` (`tests/tools/test_shared_script_parity.py`). `hooks/ct_hook_store.py` must be identical between claude-code and docker-agent.
- `integrations/deepseek/src/wisdom.ts` and `integrations/opencode/src/wisdom.ts` stay twins: identical apart from comments.
- Do NOT change `packages/ct-wisdom-core/src/spawn.ts` or `SpawnLike` (owner ruling A2).
- Never pass `--repo-path` or `--max-chars` to `ct`. Brief argv is exactly `["wisdom","brief","--json"]`; probe argv is exactly `["wisdom","brief","--help"]`. A path never appears in argv.
- Brief JSON (CT `BRIEF_SCHEMA_VERSION = 1`): `{"schema":1,"scope":"repo+org"|"repo"|"org"|"none","scope_reason":str|null,"budget":{...},"statements":[{"id","entity_id","title","text","source_ref","confidence","source_type"?,"verified"?,"kind"?,"band"}],"index":{"text":str,"areas":[...],"counts":{...}},"omitted":{...}}`. CTI reads only `schema`, `scope`, `statements[].{id,title,text,source_type,kind}` and `index.text`.
- `PROVENANCE_VOCAB = ("librarian_inferred", "user_stated", "user_confirmed", "immutable_document")`; anything else (or missing/blank) renders `unlabeled`.
- `FACT_KINDS = ("rule", "decision", "lesson", "trap")`; anything else → no kind label.
- The label suffix is exactly ` (provenance: <p>)` + (` (kind: <k>)` only if the kind is valid), placed after the title/marker and **before** any `— supersedes …` clause. `verified` is never rendered.
- `ITEM_OVERHEAD = 80`: in the three brief renderers, worst-case per-item markup excluding id is ≤ 80 UTF-16 units.
- Timeouts: `PROBE_TIMEOUT` 3 s, brief 5 s (same as `RECALL_TIMEOUT`). Session-start caps stay at 2500.
- Spawn cwd for the brief comes from `brief_cwd` / `briefCwd` (6.2); the recall fallback keeps cwd = home. OpenClaw's brief always runs in home.
- The session folder and the brief's stderr are never logged, recorded in verbose, or stored.
- Every commit ends with its own last paragraph `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` (use a second `-m`). Never push.

**Test commands** (from each `integration.yaml` and `.github/workflows/ci.yml`):
- Python host: `cd integrations/<host> && python -m unittest discover -s tests` and `ruff check --select E9,F63,F7,F82,F401 .`
- Policy/parity/golden: `python -m unittest discover -s tests/tools -v` (repo root)
- Core: `cd packages/ct-wisdom-core && pnpm install --frozen-lockfile && pnpm run build && pnpm test`
- TS host: `cd integrations/<host> && pnpm run build && pnpm run test` and `pnpm exec tsc --noEmit`

## Review Focus

1. **The session folder disappears between the check and the spawn.** Python `subprocess.run(cwd=…)` raises `FileNotFoundError`, which is today's `"spawn"` class and would reset discovery. Expected: classed `"exit"` (transient, no discovery reset), retried next render. Test in Task 2 (`test_vanished_cwd_is_transient_not_spawn`); TS equivalent in Task 5 (`ENOENT on cwd → 'exit'`).
2. **A session folder with spaces or non-ASCII characters.** Expected: used as cwd unchanged, never in argv. Tests in Task 2 and Task 5.
3. **Brief statements with an invalid id, or empty title and text.** Expected: skipped, never counted, and the block still byte-stable across renders. Test in Task 2 (`test_brief_skips_invalid_and_empty_statements`); OpenClaw in Task 7.
4. **A Docker Agent store written by the previous CTI version mid-session** (3-item `boot_entries`, no `boot_source`/`boot_index`/`brief_scope_none`). Expected: loads, renders `(provenance: unlabeled)`, no crash, no reset to pending. Test in Task 4.
5. **Two concurrent first renders for one session** (Hermes `WisdomMemo` race; OpenClaw `inflight`). Expected: one brief spawn, identical bytes. Tests in Task 2 and Task 7.

---

### Task 1: Python label helper and label-carrying parsers (shared scripts)

**Files:**
- Modify: `integrations/hermes/scripts/ct_wisdom.py` (constants near `:58-63`; `recall_wiki` `:234-286`; `render_block` `:320-366`)
- Modify: `integrations/hermes/scripts/ct_wisdom_live.py` (`_normalize_item` `:93-114`, `_title_line` `:265-275`)
- Copy both to `integrations/claude-code/scripts/` and `integrations/docker-agent/scripts/`
- Test: `integrations/hermes/tests/test_ct_wisdom.py`, `integrations/hermes/tests/test_ct_wisdom_live.py`

**Interfaces:**
- Produces (in `ct_wisdom`): `PROVENANCE_VOCAB: tuple[str, ...]`, `FACT_KINDS: tuple[str, ...]`, `label_suffix(provenance, kind) -> str`.
- Produces: `recall_wiki(ct_path, query)` now returns entries as 5-tuples `(title, text, fact_id, provenance | None, kind | None)`, read from `source_type` and `kind`. The failure classes are unchanged.
- Produces: `render_block(entries, index_text="", whole_only=False)`. It accepts 3-tuples (provenance `None`, so rendered `unlabeled`) and 5-tuples. Each title line becomes `**{title}** <!-- ct-fact:{id} -->` + `label_suffix(p, k)`.
- Produces: `_normalize_item` adds the key `"kind"`: CT's statement kind if it is in `FACT_KINDS`, else `None`. (Decision: the key stays `kind`, matching CT's JSON, so the shared golden fixture item has one shape in both languages. The verbose collision the spec warns about cannot happen, because `ct_wisdom_verbose._matched` builds fresh dicts with explicit keys, `ct_wisdom_verbose.py:133-157`.)
- Produces: `_title_line` emits `label_suffix(item["provenance"], item.get("kind"))` before the supersedes clause.

- [ ] **Step 1: Write failing tests**

```python
# test_ct_wisdom.py
def test_label_suffix_vocab_and_kind(self):
    self.assertEqual(ct_wisdom.label_suffix("user_stated", "rule"), " (provenance: user_stated) (kind: rule)")
    self.assertEqual(ct_wisdom.label_suffix("stated", None), " (provenance: unlabeled)")
    self.assertEqual(ct_wisdom.label_suffix("", "bogus"), " (provenance: unlabeled)")
    self.assertEqual(ct_wisdom.label_suffix(None, "trap"), " (provenance: unlabeled) (kind: trap)")

def test_recall_wiki_keeps_source_type_and_kind(self):  # fake ct prints {"wiki":[{id,title,text,source_type:"user_confirmed",kind:"decision"}]}
    entries, cls = ct_wisdom.recall_wiki(fake, "q")
    self.assertEqual(entries[0][3:], ("user_confirmed", "decision"))

def test_render_block_labels_and_old_triples(self):
    block = ct_wisdom.render_block([("T", "x", "f1", "user_stated", "rule"), ("U", "y", "f2")])
    self.assertIn("**T** <!-- ct-fact:f1 --> (provenance: user_stated) (kind: rule)\nx", block)
    self.assertIn("**U** <!-- ct-fact:f2 --> (provenance: unlabeled)\ny", block)

def test_brief_markup_within_item_overhead(self):
    # CT budgets title + text + id + 80 (UTF-16 units); markup = rendered item minus title, text, id
    u16 = lambda s: len(s.encode("utf-16-le")) // 2
    title, text, fid = "t", "x", "i"
    item = ct_wisdom.render_block([(title, text, fid, "immutable_document", "decision")]).split("\n\n", 1)[1]
    self.assertLessEqual(u16(item) + 2 - u16(title) - u16(text) - u16(fid), 80)  # +2: blank-line separator

def test_forged_marker_in_label_is_stripped(self):
    self.assertNotIn("ct-fact:", ct_wisdom.label_suffix("ct-fact:x", None))

def test_verbose_kind_still_entry_or_correction(self):  # spec 6.3: CT kind never overwrites CTI's verbose kind
    rec = ct_wisdom_verbose._matched({"entries": [{"id": "a", "kind": "rule"}], "corrections": []}, set(), set())
    self.assertEqual(rec[0]["kind"], "entry")
```

```python
# test_ct_wisdom_live.py
def test_title_line_kind_before_supersedes(self):
    item = {"id": "c1", "title": "T", "provenance": "librarian_inferred", "kind": "lesson"}
    self.assertEqual(ct_wisdom_live._title_line(item, ["o1"]),
        "**T** <!-- ct-fact:c1 --> (provenance: librarian_inferred) (kind: lesson) — supersedes ct-fact:o1")

def test_normalize_item_kind_allowlist(self):
    self.assertEqual(ct_wisdom_live._normalize_item({"id": "a", "kind": "rule"})["kind"], "rule")
    self.assertIsNone(ct_wisdom_live._normalize_item({"id": "a", "kind": "fact"})["kind"])

def test_out_of_vocab_provenance_renders_unlabeled(self):  # behaviour change (spec 6.3)
    self.assertIn("(provenance: unlabeled)", ct_wisdom_live._title_line({"id": "a", "title": "T", "provenance": "stated"}, []))
```

- [ ] **Step 2: Run to confirm they fail.** `cd integrations/hermes && python -m unittest tests.test_ct_wisdom tests.test_ct_wisdom_live`. Expected: FAIL (`label_suffix` is not defined).
- [ ] **Step 3: Implement.** Label values pass through `_sanitize` and `.strip()` with newlines collapsed. `render_block` keeps today's truncate-one rule when `whole_only=False`; `index_text` and `whole_only` are wired in Task 2. Then update existing assertions that pin unlabeled bootstrap bytes: every recall-based block now carries `(provenance: …)`.
- [ ] **Step 4: Copy and run every Python suite.** `cp integrations/hermes/scripts/{ct_wisdom,ct_wisdom_live}.py integrations/claude-code/scripts/ && cp integrations/hermes/scripts/{ct_wisdom,ct_wisdom_live}.py integrations/docker-agent/scripts/`. Then run each host suite and `python -m unittest discover -s tests/tools -v`. Expected: PASS. The activity golden test still passes because activity is untouched until Task 9.
- [ ] **Step 5: Commit.** `git commit -am "feat(wisdom): provenance/kind labels in Python bootstrap and live" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"`

### Task 2: Python brief client and Hermes session start (shared scripts)

**Files:**
- Modify: `integrations/hermes/scripts/ct_wisdom.py` (new section after `recall_wiki`; `render_block`; `_RecallOutcome.recall` `:500-540`), then copy to both other `scripts/` directories
- Test: `integrations/hermes/tests/test_ct_wisdom.py` (new class `TestBrief`), `integrations/hermes/tests/test_exactly_once.py`

**Interfaces:**
- Consumes: Task 1 `label_suffix`, 5-tuple entries, `render_block(entries, index_text, whole_only)`.
- Produces, in `ct_wisdom`:
  - `BRIEF_SCHEMA = 1` and `BRIEF_TIMEOUT = 5`.
  - `BRAIN_PATH_VARS = ("CURATED_BRAIN_DIR", "CURATED_BRAIN_DB", "CURATED_BRAIN_CONFIG")`.
  - `has_brief_capability(ct_path) -> bool | None`. Memoized per path in process: exit 0 → `True`, positive exit → `False`; timeout, OSError or negative exit → `None`, not memoized. `reset_brief_capability_cache()`.
  - `brief_cwd(session_cwd, ct_path, env) -> str`. Returns `session_cwd` only when all three hold: it is an absolute existing directory, `ct_path` is absolute, and every `BRAIN_PATH_VARS` variable present in `env` is an absolute path (a relative value or the empty string `""` sends `ct` home; an absent variable does not). Otherwise it returns `os.path.expanduser("~")`.
  - `run_brief(ct_path, cwd) -> (Brief | None, failure_class | None)`. `Brief = namedtuple("Brief", "scope entries index")`, where `entries` is a list of 5-tuples. A parse error or `schema != 1` gives `(None, None)`. `"timeout"` / `"exit"` / `"spawn"` mean what they do in `recall_wiki`, except that an OSError while the cwd is not a directory is classed `"exit"`.
  - `fetch_bootstrap(ct_path, session_cwd, *, env=None, deadline=None, brief_capable=None, may_probe=True, scope_none=False, recall_on_none=True) -> BootResult`.
- `BootResult = namedtuple("BootResult", "entries index source failure brief scope_none")`:
  - `entries`: a list of 5-tuples, `[]` for nothing, or `None` when it failed or was not started.
  - `index`: `str`.
  - `source`: `"brief" | "recall" | None`.
  - `failure`: `None | "timeout" | "exit" | "spawn" | "parse_error" | "probe_timeout" | "not_started"`.
  - `brief`: the capability learned (`True | False | None`).
  - `scope_none`: `bool`.
- `deadline` is a `time.monotonic()` value; `None` means no limit. Each step starts only if its timeout fits before `deadline`; otherwise the result is `not_started`.
- Order of `fetch_bootstrap`:
  1. Get capability: a known `brief_capable`, else probe when `may_probe` (else `not_started`).
  2. If capable and not `scope_none`: `run_brief(ct_path, brief_cwd(session_cwd, ct_path, env))`.
  3. On `scope == "none"`, or when told `scope_none=True`: if `recall_on_none`, run `recall_wiki(path, query_for({"cwd": session_cwd}))`; otherwise return `not_started` with `scope_none=True`.
  4. Not capable: `recall_wiki(…)`.
- `render_block(entries, index_text, whole_only=True)` for a brief:
  - Reserve `len(index_line) + 2` inside `MAX_BLOCK_CHARS` first.
  - Then add whole statements only, stopping at the first that does not fit.
  - Append `index_line` (`_sanitize(index_text)` collapsed to one line) after a blank line, only when at least one statement rendered.
- Hermes `_RecallOutcome.recall` calls `fetch_bootstrap(path, session_info cwd)` with no deadline and maps the outcome to the memo:

| Outcome | Memoized? |
|---|---|
| `not_started` | no |
| `probe_timeout` | no |
| `timeout` / `exit` / `spawn` | no, as today (`spawn` resets discovery) |
| `parse_error` | yes |
| `[]` | yes |
| success | yes |

- [ ] **Step 1: Write failing tests (`TestBrief`).** Use a fake `ct` script that records its argv and cwd to a file and prints scripted JSON or exit codes, using the existing fake-ct helper style in `test_ct_wisdom.py`. Tests:
  - `test_probe_memo`: exit 0 → True (one spawn across two calls); exit 2 → False (memoized); a sleep past the timeout → None, with a second call probing again; a self-kill (`kill -9 $$`) → None, not memoized.
  - `test_brief_argv_and_cwd`: argv `== ["wisdom","brief","--json"]`; recorded cwd `== session folder`; with `CURATED_BRAIN_DB=rel.db` in env → cwd `== ~`; a relative `ct_path` → `~`; a folder with a space and `é` → used as-is.
  - `test_decision_table`: one case per spec 6.1 row.
    - statements → `source == "brief"` and labelled entries.
    - empty statements with non-empty index → `entries == []` and no recall spawn.
    - `scope "none"` → recall spawned with cwd `~`.
    - `scope "none"` with `recall_on_none=False` → `not_started` and `scope_none=True`.
    - `schema 2` → `parse_error`.
    - exit 1 → `exit` and no recall spawn.
    - not capable → recall.
    - `may_probe=False` with unknown capability → `not_started` and no spawn.
    - a deadline 4 s away with capability known → `not_started` (brief 5 s does not fit).
  - `test_vanished_cwd_is_transient_not_spawn` (Review Focus 1): `brief_cwd` accepted a temp dir, which is deleted before `run_brief` → `failure == "exit"`, and the discovery cache is untouched.
  - `test_brief_skips_invalid_and_empty_statements` (Review Focus 3).
  - `test_brief_render_whole_only_and_index`: 30 statements whose total exceeds 2500 → the block length is ≤ 2500, the last line is the sanitized index, and no statement ends in `…`. An index containing `ct-fact:zz` renders without `ct-fact:zz`.
  - `test_brief_renders_exactly_ct_ids` (spec 8 (a)): `ct_ledger.scan_ids(block)` equals the statement ids CT returned, in order, for the brief and for the recall fallback.
  - `test_all_dropped_renders_nothing`: `render_block([], "Covered: …", whole_only=True) == ""`.
  - `test_hermes_memo_concurrent_first_render` (Review Focus 5): two threads render one session → one brief spawn and equal bytes.
  - In `test_exactly_once.py`, extend the randomized-session test so the bootstrap comes from a brief stub: the brief ids join the ledger and no id is delivered twice.
- [ ] **Step 2: Run to confirm they fail.** `cd integrations/hermes && python -m unittest tests.test_ct_wisdom tests.test_exactly_once`. Expected: FAIL.
- [ ] **Step 3: Implement** the `Interfaces` items. `run_brief` uses `subprocess.run(..., stdin=DEVNULL, capture_output=True, timeout=BRIEF_TIMEOUT, cwd=cwd)` and never logs `cwd` or stderr. Keep the old `cwd == ~` recall tests (`test_ct_wisdom.py:370-385`) passing unchanged.
- [ ] **Step 4: Copy, then run all three Python suites plus `tests/tools`.** Expected: PASS. Record the Hermes budget in this task's commit body: identity 3 + probe 3 + brief 5 (+ recall 5 on `scope none`) = 11–16 s, once per session. Hermes renders are memoized and its section has no hook limit.
- [ ] **Step 5: Commit.** `git commit -am "feat(wisdom): ct wisdom brief client and Hermes session start" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"`

### Task 3: Claude Code SessionStart and `ct.json` cache

**Files:**
- Modify: `integrations/claude-code/hooks/ct_wisdom_cc.py`. Change `render_bootstrap` (`:341-358`), `read_ct_cache` / `write_ct_cache` / `write_ct_miss` / `find_ct` (`:694-783`), and the constants near `:80`.
- Test: `integrations/claude-code/tests/test_wisdom_cc.py`, `integrations/claude-code/tests/test_exactly_once_cc.py`

**Interfaces:**
- Consumes: Task 2 `fetch_bootstrap`, `BootResult` and `render_block`.
- Produces:
  - `SESSION_START_BUDGET = 14.0`, measured from `render_bootstrap` entry. `ct_status.context_section` runs no subprocess.
  - `read_ct_cache(wdir, view, now=None) -> dict | None`. The dict is `{"path": str, "capable": bool | None, "brief": bool | None}`. The record needs a valid `path`, `sig`, `at` and `view`; `capable` and `brief` are each optional.
  - `write_ct_cache(wdir, view, path, capable=None, brief=None)`. It merges into an unexpired record with the same `path`, `sig` and `view`; otherwise it replaces the record.
  - `write_ct_miss` is unchanged: it still replaces the whole record.
  - `find_ct` treats `capable is None` as unknown: it probes match capability, then calls `write_ct_cache(..., capable=…)`.
  - `render_bootstrap(view, cwd, ddir=None) -> str`. The path comes from `read_ct_cache` when available, else `discover_ct`. It calls `fetch_bootstrap(path, cwd, env=view, deadline=_clock() + SESSION_START_BUDGET, brief_capable=cached brief)`. When `brief` was learned and `ddir` exists, it persists it with `write_ct_cache(_wdir(ddir), view, path, brief=…)`. It renders with `whole_only = (source == "brief")`. Any failure or `not_started` → `""`.
  - `_session_start` passes `ddir` through to `render_bootstrap`. No other SessionStart rule changes, and UserPromptSubmit gains no bootstrap path (spec 6.1).

- [ ] **Step 1: Write failing tests:**
  - `test_cache_record_without_capable_is_accepted`.
  - `test_cache_merge_preserves_brief_on_match_write`: write `brief=True`, then `find_ct` writes `capable=True` → both are present.
  - `test_miss_write_drops_brief`.
  - `test_sig_change_drops_both` (touch the binary).
  - `test_view_mismatch_replaces`.
  - `test_no_data_dir_probes_each_time`: `CLAUDE_PLUGIN_DATA` unset → the probe spawns on every SessionStart.
  - `test_session_start_brief_rendered_and_stored`: `startup` → the store's `bootstrap_block` has labels and `bootstrap_ids` equals the brief ids.
  - `test_compact_replays_brief_bytes`.
  - `test_scope_none_uncached_budget_not_started`: a fake clock leaves less than 5 s before the deadline after the brief → `""`, no recall spawn, and a later UserPromptSubmit delivers no bootstrap.
  - `test_scope_none_cached_recall_runs`.
  - `test_brief_stderr_and_cwd_not_in_verbose_or_store`: grep the store and verbose log for the session folder string and the fake stderr text → absent.
  - In `test_exactly_once_cc.py`, run with a brief-stub bootstrap.
- [ ] **Step 2: Run to confirm they fail.** `cd integrations/claude-code && python -m unittest discover -s tests`. Expected: FAIL.
- [ ] **Step 3: Implement** the Interfaces items. Every existing caller of `read_ct_cache` moves to the dict form.
- [ ] **Step 4: Run the claude-code suite, ruff, and `tests/tools` (for `ct_hook_store.py` parity).** Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -am "feat(claude-code): session start from ct wisdom brief; brief in ct.json" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"`

### Task 4: Docker Agent bootstrap store, budgets and cache

**Files:**
- Modify: `integrations/docker-agent/hooks/ct_wisdom_da.py`. Change `new_store` / `_valid_store` (`:155-235`), the cache helpers (`:301-327`), `find_ct` (`:338-356`), `recall_bootstrap` / `render_bootstrap` / `ensure_boot_entries` (`:416-466`), `before_llm_call` (`:549-614`) and `user_prompt_submit` (`:641-713`).
- Test: `integrations/docker-agent/tests/test_hook_events.py`, `test_exactly_once_da.py`, `host/test_host_contract.py` (fake `ct` in `host/fake_ct.py`: add `wisdom brief` support).

**Interfaces:**
- Consumes: Task 2 `fetch_bootstrap`, `BootResult`, `render_block`; Task 3's cache shape (this module has its own copy, with the same semantics and no miss writer).
- Produces:
  - `BOOTSTRAP_BUDGET = 18.0`.
  - New store fields: `boot_source: "brief" | "recall"` (default `"recall"`), `boot_index: str` (default `""`) and `brief_scope_none: bool` (default `False`). A missing field is valid and takes its default.
  - `boot_entries` items are `[title, text, id, provenance, kind]` (strings, `""` when absent). 3-item lists stay valid. `STORE_VERSION` is unchanged.
  - `recall_bootstrap(view, wdir, cwd, *, deadline=None, may_probe=True, recall_on_none=True, scope_none=False) -> BootResult`. It wraps `fetch_bootstrap` with the breaker (`timeout`/`exit` → `record_failure`, `spawn` → `_after_ct_failure`; `not_started` touches nothing) and the cache, persisting a learned `brief`.
  - `ensure_boot_entries(view, wdir, sid, cwd, *, deadline=None, may_probe=True, recall_on_none=True) -> (entries | None, store)`:
    - `not_started` neither increments `boot_attempts` nor stores entries.
    - A `scope_none=True` result sets `brief_scope_none`; later calls pass `scope_none=True`.
    - Success stores `boot_entries`, `boot_source` and `boot_index`.
  - `render_bootstrap(entries, exclude, index="", source="recall") -> str` calls `render_block(kept, index if source == "brief" else "", whole_only=source == "brief")`. When every entry is excluded, the result is `""`, index included.
  - `before_llm_call` passes `deadline=_clock() + BOOTSTRAP_BUDGET` and uses the stored index and source.
  - `user_prompt_submit` calls `ensure_boot_entries(..., may_probe=False, recall_on_none=False, deadline=deadline)`. It never probes, and it still runs its match.

- [ ] **Step 1: Write failing tests:**
  - `test_old_three_item_store_loads_unlabeled` (Review Focus 4): a hand-written v1 store with 3-item `boot_entries` and no new fields → `before_llm_call` inserts a block containing `(provenance: unlabeled)` and the state becomes `on`.
  - `test_ups_unknown_brief_skips_prefetch`: no cache → no `--help` spawn, `boot_attempts == 0`, and the match still runs.
  - `test_ups_scope_none_sets_flag_no_recall`.
  - `test_before_llm_call_scope_none_goes_to_recall`: the flag is set → brief is not spawned again and recall is spawned.
  - `test_before_llm_call_deadline_not_started`: a fake clock leaves less than 5 s → the `bootstrap_retry` skip, `boot_attempts` unchanged.
  - `test_rerender_byte_identical_with_labels_and_index`.
  - `test_brief_ids_excluded_from_first_match`.
  - Exactly-once with a brief stub.
- [ ] **Step 2: Run to confirm they fail.** `cd integrations/docker-agent && python -m unittest discover -s tests`. Expected: FAIL.
- [ ] **Step 3: Implement** the Interfaces items.
- [ ] **Step 4: Run the docker-agent suite, ruff, and `tests/tools`.** Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -am "feat(docker-agent): session start from ct wisdom brief; budgets and labelled store" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"`

### Task 5: Core TS label helper and brief client pieces

**Files:**
- Create: `packages/ct-wisdom-core/src/brief.ts` (exported from `src/index.ts`)
- Test: `packages/ct-wisdom-core/tests/brief.test.ts`

**Interfaces:**
- Produces:
  - `PROVENANCE_VOCAB: readonly string[]` and `FACT_KINDS: readonly string[]`.
  - `labelSuffix(provenance: unknown, kind: unknown): string`. Same bytes as Python `label_suffix`; values pass through `stripForged`, are trimmed, and are collapsed to one line.
  - `BRIEF_ARGS = ['wisdom','brief','--json']`, `BRIEF_PROBE_ARGS = ['wisdom','brief','--help']`, `BRIEF_SCHEMA = 1` and `BRIEF_TIMEOUT_MS = 5000`.
  - `interface BriefEntry { id: string; title: string; text: string; source_type?: string; kind?: string }`.
  - `interface Brief { scope: string; entries: BriefEntry[]; index: string }`.
  - `parseBrief(stdout: string): Brief | null`. It returns `null` on malformed JSON or `schema !== 1`, and drops statements with an invalid id.
  - `BRAIN_PATH_VARS = ['CURATED_BRAIN_DIR','CURATED_BRAIN_DB','CURATED_BRAIN_CONFIG']`.
  - `briefCwd(sessionCwd: string | null, ctPath: string, env: NodeJS.ProcessEnv, home: string): string`. Same rule as Python `brief_cwd`.
  - `classifyBriefSpawnError(err, cwd, home): 'exit' | 'spawn'`. ENOENT while `cwd !== home` and `cwd` is not a directory → `'exit'`.

- [ ] **Step 1: Write failing tests:**
  - `labelSuffix` cases equal to Task 1's.
  - `parseBrief` on a real CT sample (copy one `ct wisdom brief --json` output into `tests/fixtures/brief_sample.json`; build `ct` from CT `feat/wisdom-brief` on a scratch brain).
  - `schema 2` → `null`; an invalid id is dropped.
  - `briefCwd`: relative env var → home; relative `ctPath` → home; missing dir → home; a dir with a space and `é` → unchanged.
  - `classifyBriefSpawnError` → `'exit'` for a vanished cwd (Review Focus 1).
- [ ] **Step 2: Run to confirm they fail.** `cd packages/ct-wisdom-core && pnpm run build && pnpm test`. Expected: FAIL.
- [ ] **Step 3: Implement** `brief.ts`.
- [ ] **Step 4: Run.** `pnpm install --frozen-lockfile && pnpm run build && pnpm test`. Expected: PASS.
- [ ] **Step 5: Commit.** `git add packages/ct-wisdom-core && git commit -m "feat(core): labelSuffix and ct wisdom brief parsing" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"`

### Task 6: DeepSeek and OpenCode session start (twins)

**Files:**
- Modify: `integrations/deepseek/src/wisdom.ts`, then mirror into `integrations/opencode/src/wisdom.ts`:
  - `WikiEntry` (`:23`)
  - `renderBlock` (`:68-97`)
  - `RecallDeps` (`:383-391`)
  - `renderWisdom` (`:412-520`)
  - `recallWiki` (`:534-582`)
- Modify: `integrations/deepseek/src/index.ts:288-292` (pass `cwd: sessionCwd(assembleCtx.agent)`), `integrations/opencode/src/wisdom-live/hooks.ts:61-62` (pass `cwd: wisdomAdapter.sessionDirectory(sessionId)`)
- Test: `integrations/deepseek/tests/test_wisdom.ts`, `test_wisdom_fixtures.ts`, `test_wisdom_live_exactly_once.test.ts`; `integrations/opencode/tests/test_wisdom_hooks.ts` (stub `tests/fixtures/ct-stub.mjs`: add `wisdom brief`), `test_wisdom_live_exactly_once.test.ts`

**Interfaces:**
- Consumes: Task 5 `labelSuffix`, `parseBrief`, `briefCwd`, `classifyBriefSpawnError`, `BRIEF_*`.
- Produces:
  - `WikiEntry` gains `source_type?: string; kind?: string`.
  - `recallWiki` keeps `source_type` and `kind`.
  - `renderBlock(entries: WikiEntry[], indexText = '', wholeOnly = false): string` follows the same rules as Python `render_block`, with labels on every entry.
  - `RecallDeps` gains `cwd?: string | null`.
  - `hasBriefCapability(ctPath, deps): boolean | null` uses a module-level memo `Map`, with the same rules as Python; `resetDiscoveryCachesForTests` clears it.
  - `runBrief(ctPath, deps): { brief: Brief | null; failure: 'timeout' | 'exit' | 'spawn' | null }` uses `RECALL_OPTION_BASE` with `cwd: briefCwd(deps.cwd ?? null, ctPath, deps.env ?? process.env, homedir())`.
  - `renderWisdom` follows the spec 6.1 table:
    - Brief failures map onto the existing recall failure classes and governor calls.
    - A probe `null` is `probe_timeout`.
    - `false` → today's recall.
    - `scope "none"` → recall (no deadline gate: these hosts have no hook limit).
- Decision recorded in the commit body: DeepSeek reads `sessionCwd(assembleCtx.agent)` defensively, and `null` sends `ct` to home. Budget: identity 3 + probe 3 + brief 5 (+ recall 5) = 11–16 s once per agent, memoized.

- [ ] **Step 1: Write failing tests:**
  - DeepSeek: `brief rendered with labels and index`, `argv is exactly BRIEF_ARGS and cwd is the header cwd`, `missing header cwd → home`, `empty statements → '' and no recall spawn`, `scope none → recall`, `not capable → labelled recall`, `probe exit 2 memoized; probe timeout retried`, `memo returns identical bytes`, `worst-case markup (immutable_document + decision) ≤ 80 UTF-16 units + id` (ITEM_OVERHEAD pin).
  - OpenCode: `first-turn bootstrap uses Session.directory as cwd`.
  - Exactly-once suites: run them with a brief stub.
- [ ] **Step 2: Run to confirm they fail.** `cd integrations/deepseek && pnpm run build && pnpm run test`. Expected: FAIL.
- [ ] **Step 3: Implement** in DeepSeek, then copy the code into OpenCode's twin, keeping its comments. Check with `diff <(sed 's://.*$::' integrations/deepseek/src/wisdom.ts) <(sed 's://.*$::' integrations/opencode/src/wisdom.ts)`; the only differences are the existing comment lines.
- [ ] **Step 4: Run both hosts' test and lint commands.** Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -am "feat(deepseek,opencode): session start from ct wisdom brief with labels" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"`

### Task 7: OpenClaw session start (company-only brief)

**Files:**
- Modify: `integrations/openclaw/src/wisdom/bootstrap.ts` (`WikiEntry` `:32`, `renderBootstrapBlock` `:61-87`, `parseRecall` `:90-110`, `BootstrapMemo.render` `:171-195`)
- Test: `integrations/openclaw/tests/test_bootstrap.ts`, `test_exactly_once.test.ts` (stub `tests/e2e/stub-ct.cjs`: add `wisdom brief`)

**Interfaces:**
- Consumes: Task 5 `labelSuffix`, `parseBrief`, `BRIEF_ARGS`, `BRIEF_PROBE_ARGS`, `BRIEF_TIMEOUT_MS`.
- Produces:
  - `WikiEntry` gains `source_type?` and `kind?`; `parseRecall` keeps them.
  - `renderBootstrapBlock(entries, indexText = '', wholeOnly = false)`.
  - `BootstrapMemo` gains `private briefCapable: boolean | null`.
  - `render(key)`:
    1. Locate `ct`.
    2. If `briefCapable === null`, probe with `BRIEF_PROBE_ARGS` (3000 ms). `code === 0` → true; a positive code → false; a timeout or spawn error → `fail(key)`.
    3. If true, spawn `BRIEF_ARGS`. The core `spawnFn` cwd stays home (ruling A2).
    4. `scope "none"` or false → today's recall.
  - A definite false never calls `fail()` and never ticks the breaker.
  - Brief exit or timeout → `fail(key)`, as recall does today.
  - Brief parse error → `settle(EMPTY)`.

- [ ] **Step 1: Write failing tests:** `brief rendered with labels and index`, `probe false takes recall without breaker tick`, `argv exactly BRIEF_ARGS, no cwd field in the spawn spec`, `scope none → recall`, `brief parse error settles empty`, `concurrent ensure → one brief spawn, same bytes` (Review Focus 5), `invalid-id / empty statements skipped` (Review Focus 3), `worst-case markup ≤ 80 UTF-16 units + id` (ITEM_OVERHEAD pin).
- [ ] **Step 2: Run to confirm they fail.** `cd integrations/openclaw && pnpm run build && pnpm run test`. Expected: FAIL.
- [ ] **Step 3: Implement** the Interfaces items.
- [ ] **Step 4: Run the test and lint commands.** Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -am "feat(openclaw): session start from ct wisdom brief (company-only) with labels" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"`

### Task 8: Core live renderer labels (DeepSeek, OpenCode, OpenClaw live delivery)

**Files:**
- Modify: `packages/ct-wisdom-core/src/render.ts` (`renderEntry` `:39-46`, `renderCorrection` `:48-62`)
- Test: `packages/ct-wisdom-core/tests/unit.test.ts`, `engine.test.ts`; then each TS host's live tests (update any pinned bytes)

**Interfaces:**
- Consumes: Task 5 `labelSuffix`.
- Produces:
  - Entry title line: `**{title}** <!-- ct-fact:{id} -->` + `labelSuffix(entry.provenance, entry.kind)`.
  - Correction title line: `**Correction: {title}** <!-- ct-fact:{id} -->` + `labelSuffix(…)` + the existing ` (supersedes …)`.
  - An invalid-id entry still gets labels, but no marker.

- [ ] **Step 1: Write failing tests:** `entry line carries provenance and kind`, `correction labels precede supersedes`, `out-of-vocab provenance → unlabeled`, `truncateBlock still keeps delivered-id bookkeeping correct with longer lines`.
- [ ] **Step 2: Run to confirm they fail.** `cd packages/ct-wisdom-core && pnpm run build && pnpm test`. Expected: FAIL.
- [ ] **Step 3: Implement** the two title-line changes.
- [ ] **Step 4: Run core, then each TS host's `pnpm run build && pnpm run test`.** Expected: PASS once pinned live bytes are updated.
- [ ] **Step 5: Commit.** `git commit -am "feat(core): provenance and kind labels in live delivery" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"`

### Task 9: Activity renderers (Python and TS) and the shared golden fixture

**Files:**
- Modify: `integrations/hermes/scripts/ct_wisdom_activity.py` (`render_activity_block` `:988-1010`), then copy it to the other two `scripts/` dirs
- Modify: `packages/ct-wisdom-core/src/activity.ts` (`renderActivityBlock` `:1170-1196`)
- Modify: `tests/fixtures/make_activity_blocks.py` (`CASES`), then regenerate `tests/fixtures/activity_blocks.json`
- Test: `tests/tools/test_activity_block_golden.py`, `packages/ct-wisdom-core/tests/activity_blocks.test.ts`

**Interfaces:**
- Consumes: Task 1 `ct_wisdom.label_suffix`, Task 5 `labelSuffix`.
- Produces: the activity title line `<!-- ct-fact:{id} --> **{title}**` + label suffix + the existing ` — supersedes …`. Both languages read `item.provenance` and `item.kind`.

- [ ] **Step 1: Update `CASES`.**
  - Every `"provenance": "stated"` becomes `"user_stated"`.
  - Add `"kind": "rule"` to the `entry` case and `"kind": "decision"` to the `correction` case.
  - Add a case `"out-of-vocabulary provenance"` with `"provenance": "stated", "kind": "fact"`, whose expected output has `(provenance: unlabeled)` and no kind.
  - Widen the TS `BlockCase.item` type to include `kind?: string`.
- [ ] **Step 2: Run the golden tests to confirm they fail.** `python -m unittest tests.tools.test_activity_block_golden -v`. Expected: FAIL.
- [ ] **Step 3: Implement both renderers, then regenerate the fixture.** `python tests/fixtures/make_activity_blocks.py`. Inspect the diff: only the label suffixes changed.
- [ ] **Step 4: Run every suite that touches activity:**
  - `python -m unittest discover -s tests/tools -v`
  - the three Python host suites
  - core `pnpm test`
  - `activity_vectors` / host activity tests in deepseek, opencode, openclaw

  Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -am "feat(activity): kind label and provenance allowlist in activity blocks" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"`

### Task 10: Docs and release hygiene

**Files:**
- Modify: `INTENT.md`:
  - glossary `:80-82`: session start uses `ct wisdom brief`, falling back to `ct recall`
  - rule 6 `:164-170`: as spec 6.6, keeping the last sentence and *Why*
  - rule 7 `:175-183`: a separate added sentence listing `ct wisdom brief`, plus "CT records deliveries of `ct wisdom brief` and `ct wisdom match` in its own audit log (fact ids only); integrations still never write to the brain"
- Modify: `README.md` "Known limits" (`:253-278`) and the autonomous-work host list (`:147`):
  - remove the session-start provenance/superseded limit, noting that it needs CT with `ct wisdom brief`
  - add the OpenClaw company-only line
  - add the unconfigured-brain / older-CT recall line
  - add OpenClaw to the host list
  - leave a `DeepSeek: <TBD by Task 11 e2e>` placeholder line, which Task 11 resolves
- Modify, for each of the six integrations:
  - `integration.yaml` `version` and its `version_mirror` file, with a patch bump on each: hermes 0.7.2→0.7.3, claude-code 0.4.4→0.4.5, docker-agent 0.1.3→0.1.4, deepseek 0.6.11→0.6.12, opencode 0.4.11→0.4.12, openclaw 0.3.7→0.3.8
  - `CHANGELOG.md`, with an entry
  - its README row

**Interfaces:** none.

- [ ] **Step 1: Edit the docs.** Keep INTENT edits intent-only (AGENTS.md rule 4: no versions or status).
- [ ] **Step 2: Run the version and README policy tests.** `python -m unittest discover -s tests/tools -v`, which covers `test_ct_ci_policy_version`, `test_ct_ci_readme` and `test_check_tag_drift`. Expected: PASS.
- [ ] **Step 3: Commit.** `git commit -am "docs: INTENT rules 6/7 and glossary for ct wisdom brief; README limits; release notes" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"`

### Task 11: Final gate — every suite, parity, and scratch-profile e2e

**Files:**
- Modify: `README.md`, to resolve the DeepSeek placeholder from Task 10
- Create: `docs/superpowers/plans/2026-11-27-session-brief-labels-e2e.md` (results log; deleted in the PR's cleanup commit after its numbers move into the PR body)

**Interfaces:** none.

- [ ] **Step 1: Run every CI command listed in Global Constraints**, for all six integrations plus core plus `tests/tools`. Expected: all PASS, and ruff and `tsc --noEmit` clean.
- [ ] **Step 2: Build `ct`** from CT `main` if #404 and #405 have merged, else from `feat/wisdom-brief` (`curated-thoughts/.worktrees/wisdom-brief`). Use the shared target `CARGO_TARGET_DIR=/Users/equationalapplications/code/src/github.com/equationalapplications/curated-thoughts/.cargo-shared-target`. Record the commit sha.
- [ ] **Step 3: Create a scratch brain** (`CURATED_BRAIN_DIR` pointing at a temp dir; never the live brain) with:
  - a repo hub and an org hub;
  - `wisdom.areas_paths` pointing at a temp checkout;
  - one `rule`, one `decision` and one untyped fact on the repo hub;
  - one org fact;
  - a superseded repo fact plus its successor.
- [ ] **Step 4: Claude Code e2e** on a scratch profile (`CLAUDE_PLUGIN_DATA` in a temp dir): pipe a `startup` SessionStart payload with `cwd` = the temp checkout into `hooks/session-start.py`. Assert:
  - the block lists the rule before the decision;
  - labels are present;
  - the superseded id is absent and the successor present;
  - the index line is present;
  - `ct.json` has `brief: true`;
  - neither the store nor the verbose log contains the checkout path.
- [ ] **Step 5: OpenClaw e2e**, using the existing `tests/e2e` harness with the real `ct` in place of `stub-ct.cjs`. Assert the company-only brief is rendered with labels and the superseded id is absent.
- [ ] **Step 6: Check DeepSeek's header cwd against a real host only.** A hand-built `assembleCtx` proves nothing, because we would be choosing its shape. Run the plugin inside the pinned DSH host on a scratch profile, if it can be installed. Record whether `assembleCtx.agent.session.header.cwd` is present, and replace the README placeholder with what you observed: "repo brief" or "company-only brief (no session folder at session start)". If no real DSH host can run here, the README line reads "DeepSeek: repo-scoped when the host passes the session folder to the prompt section, otherwise company-only (not yet verified on a live host)", and the PR body lists this as an open item.
- [ ] **Step 7: Commit.** `git commit -am "test(e2e): session brief e2e results; README DeepSeek outcome" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"`
