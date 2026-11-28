# Session brief and labels: e2e results

CT build: `feat/wisdom-brief` at `8f3aebb40c2b03e26f459df12a4943bb5a142195` (CT #405 still open),
`cargo build -p curated-thoughts-tools --bin ct` into the shared target dir (debug profile).
The e2e `ct` build contains #404's recall commits (57797a58 is an ancestor of 8f3aebb4).
CT #404 (`ct recall` supersession/provenance/kind) is merged. CT #405 (`ct wisdom brief`) is still open, hence the
`feat/wisdom-brief` build.

Every run used a scratch brain (`CURATED_BRAIN_DIR=<tmp>/brain`, `CURATED_EMBED_STUB=constant8`) and a temp checkout
(`<tmp>/checkout`). The live brain was never touched. The Claude Code runs also used a temp `HOME` and a temp
`CLAUDE_PLUGIN_DATA`. The OpenClaw run used the shipped harness's own scratch work directory.

Run date: 2026-11-28. Branch `feat/session-brief`. Each run states its commit:

- Suites and the first e2e (Steps 1 to 6): CTI `b08ca9c`.
- Fix-round e2e (Claude Code verbose log, OpenClaw through the shipped harness): CTI `57afa1a`.
- Final-wave suites (Step 7): CTI `abaaced`; later commits change docs only.

## Step 1: suites at b08ca9c (all PASS)

| Suite | Result |
|---|---|
| hermes `unittest discover -s tests` + ruff | 594 tests OK; ruff clean |
| claude-code `unittest discover -s tests` + ruff | 396 tests OK; ruff clean |
| docker-agent `unittest discover -s tests` + ruff | 145 tests OK; ruff clean |
| `tests/tools` (policy, parity, golden) | 145 tests OK |
| `packages/ct-wisdom-core` build + test | 13 files, 222 passed, 3 skipped |
| deepseek build + test + `tsc --noEmit` | 338 passed; tsc clean |
| opencode build + test + `tsc --noEmit` | 340 passed, 7 skipped; tsc clean |
| openclaw build + test + `tsc --noEmit` | 307 passed; tsc clean |

Skipped tests (read from their skip conditions): the 3 core skips are the Windows-only `nodeSpawnFn abort`
process-tree tests in `tests/spawn.test.ts`. The 7 OpenCode skips are `tests/test_archive.ts` release-archive tests,
skipped only when `python3` has no PyYAML. Both are environmental, not failures.

## Step 2: scratch brain

Repo hub (`hub-repo`) and org hub (`hub-org`, `wisdom.org_entity_id`); `wisdom.areas_paths` maps the repo hub to
`<tmp>/checkout/.ct-areas.yaml`. Repo hub facts: rule `f-rule` (user_stated), decision `f-decision` (user_confirmed),
untyped `f-plain` (librarian_inferred), superseded `f-old` with successor `f-new`. Org fact `f-org`. The fix-round runs
added an org-hub superseded fact `f-oldorg` (superseded by `f-neworg`, a user_confirmed rule) and an area fact `f-auth`.
`ct wisdom brief --json` from the checkout: scope `repo+org`, statements ordered rule, decision, successor, org, plain.

## Step 3: Claude Code e2e at b08ca9c (`hooks/session-start.py`, `startup`, cwd = `<tmp>/checkout`)

| Assertion | Result |
|---|---|
| rule listed before decision | PASS |
| labels present, e.g. `**Never force push** <!-- ct-fact:f-rule --> (provenance: user_stated) (kind: rule)` | PASS |
| superseded `f-old` absent, successor `f-new` present | PASS |
| index line (`Covered: repo Repo Hub (4 statements, 4 shown); org Org Hub ...`) present | PASS |
| `ct.json` has `"brief": true` | PASS |
| store (`$CLAUDE_PLUGIN_DATA`) and HOME contain no checkout path | PASS |

The verbose-log check is in Step 4.

## Step 4: Claude Code verbose log at 57afa1a

Run with `CT_WISDOM_VERBOSE=1` and a fresh scratch setup. The log is `${CLAUDE_PLUGIN_DATA}/wisdom/ct-wisdom-verbose.jsonl`.

| Assertion | Result |
|---|---|
| (a) after `SessionStart` alone, `ct-wisdom-verbose.jsonl` does not exist (session start logs nothing, by design) | PASS |
| (b) after a genuine `UserPromptSubmit` (`hook_event_name`, `session_id`, `prompt_id`, plain `prompt`), the log exists and its entry is `event: skip`, `reason: no_match`, with `query: "how often do auth tokens rotate"`, `gate`, `matched: []`, `ledger_size: 6` | PASS |
| the log contains no `<tmp>/checkout` path or the word `checkout`; the store and HOME hold no checkout path | PASS |

Limit: with the stub embedder the fixture facts did not match the prompt, so the entry records `matched: []` rather than a
`block`. It does carry the user query and match fields that could leak a path, and none did.

## Step 5: OpenClaw e2e through the shipped harness at 57afa1a (real `ct`)

Command: `CURATED_BRAIN_DIR=<tmp>/brain CURATED_EMBED_STUB=constant8 bash <tmp>/run_real.sh <tmp>/work`, run from
`integrations/openclaw/tests/e2e`. `run_real.sh` is `tests/e2e/run.sh` with exactly two lines changed: `HERE` pinned to the
real e2e directory, and the `cp stub-ct.cjs` line replaced by a copy of a 4-line wrapper that logs argv to
`ct-calls.jsonl`, pins the scratch `CURATED_BRAIN_DIR` / `CURATED_EMBED_STUB`, and execs the real `ct`. It installed the
pinned openclaw and used the live ZAI model through the recording proxy (scratch facts only; the key is passed by name and
was not found in `wire.jsonl` or the run output).

Harness verdict: `wire_verdict.py` exits 2 ("expected exactly 2 model requests, found 6"): the real model made tool calls,
so each turn issued several requests. Its live-block checks assume the stub, so only the bootstrap part is judged here,
from `wire.jsonl` directly (6 POST `/v1/messages`).

Argv seen by `ct` (exhaustive): `--help`, `wisdom brief --help`, `wisdom brief --json` (run in HOME, no path, no
`--repo-path`), and the `wisdom match` calls made during the live turns.

| Assertion | Result |
|---|---|
| every request's system prompt carries the company-only block | PASS (6/6) |
| system prompt identical across all requests, both turns (compared in the run; no hash recorded) | PASS |
| labels: `**New org policy** <!-- ct-fact:f-neworg --> (provenance: user_confirmed) (kind: rule)` and `**Org fact** ... (provenance: user_stated)`, plus the index line | PASS |
| superseded org fact `f-oldorg` / "Old org policy" absent, successor `f-neworg` present | PASS |
| repo-hub facts (`Never force push`, `f-old`) absent (company-only brief) | PASS |

Not judged: the harness's live-block and exactly-once checks (stub-specific).

## Step 6: DeepSeek real host: NOT RUN (open item)

`docker info` reports the daemon unreachable (no `docker.sock`), so the pinned DSH 0.2.0-rc.2 harness could not run.
The local `dsh` is 0.1.5-rc.2 (not the pin) and was not used as evidence. Whether `assembleCtx.agent.session.header.cwd`
is present on a live host is therefore unverified.

## Extra host checks

- Docker Agent host contract (`tests/host/test_host_contract.py`, local docker-agent v1.157.2; CI pins v1.150.0): 6 tests OK,
  including `test_brief_starts_the_session_with_labels_and_the_index`.
- OpenCode host contract: not run locally (needs `bun` and `opencode`, not installed); CI covers it.

## Coverage note

The e2e runs cover one behaviour from spec section 8(b): a superseded fact is absent and its successor present, via the brief.
Not covered end to end: the `ct recall` fallback path, and expired or forgotten facts. Unit and fixture tests cover those.

## Step 7: final-wave suites at abaaced (all PASS)

| Suite | Result |
|---|---|
| hermes `unittest discover -s tests` + ruff | 597 tests OK; ruff clean |
| claude-code `unittest discover -s tests` + ruff | 397 tests OK; ruff clean |
| docker-agent `unittest discover -s tests` + ruff | 145 tests OK; ruff clean |
| `tests/tools` (policy, parity, golden) | 145 tests OK; `ct_ci.py policy --base origin/main` ok (architecture, compat, versions) |
| shared-script byte parity (`cmp`, 9 scripts, 3 hosts) | identical |
| `packages/ct-wisdom-core` build + test | 13 files, 223 passed, 3 skipped |
| deepseek build + test + `tsc --noEmit` | 341 passed; tsc clean |
| opencode build + test + `tsc --noEmit` | 341 passed, 7 skipped; tsc clean |
| openclaw build + test + `tsc --noEmit` | 307 passed; tsc clean |
| Docker Agent host contract (local v1.157.2, temp HOME) | 6 tests OK |
| DeepSeek / OpenCode `wisdom.ts` twin check | identical apart from the pre-existing JSDoc lines |

## Known limits for the PR body

- TS live truncation can cut a label (the per-turn cap can end a block mid-label).
- OpenClaw's first turn takes up to about 19 s on an unconfigured brain (locate 3 + probe 3 + brief 5 + recall 5 + match 3),
  and about 14 s on a configured one.
- The DeepSeek session folder is unverified on a live host (Step 6).
- The OpenCode host contract has never run locally; CI is its first run.
- The Docker Agent host contract was verified locally only on v1.157.2; CI pins v1.150.0.
