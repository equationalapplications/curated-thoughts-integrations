# Session brief and labels: e2e results

CT build: `feat/wisdom-brief` at `8f3aebb40c2b03e26f459df12a4943bb5a142195` (CT #405 still open),
`cargo build -p curated-thoughts-tools --bin ct` into the shared target dir (debug profile).
All runs used a scratch brain (`CURATED_BRAIN_DIR=<tmp>/brain`, `CURATED_EMBED_STUB=constant8`),
a temp HOME, a temp `CLAUDE_PLUGIN_DATA` and a temp checkout (`<tmp>/checkout`). The live brain was never touched.

Run date: 2026-11-28. CTI commit the suites and e2e ran at: `57afa1a` (branch `feat/session-brief`; the e2e doc itself was added after
the suites ran at `b08ca9c`, with no source changes in between). CT #404 (`ct recall` supersession/provenance/kind): MERGED 2026-11-28.
CT #405 (`ct wisdom brief`): still open, hence the `feat/wisdom-brief` build.

Skipped tests (read from their skip conditions): core 3 are the Windows-only `nodeSpawnFn abort` process-tree tests in `tests/spawn.test.ts`;
OpenCode 7 are `tests/test_archive.ts` release-archive tests, skipped when the archive is not built (`requireArchive`: no python3 with PyYAML, or the
tarball build was unavailable on this runner). Both are environmental, not failures.

## Step 1: suites (all PASS)

| Suite | Result |
|---|---|
| hermes `unittest discover -s tests` + ruff | 594 tests OK; ruff clean |
| claude-code `unittest discover -s tests` + ruff | 396 tests OK; ruff clean |
| docker-agent `unittest discover -s tests` + ruff | 145 tests OK; ruff clean |
| `tests/tools` (policy, parity, golden) | 145 tests OK |
| `packages/ct-wisdom-core` build + test | 13 files, 222 passed, 3 skipped (pre-existing) |
| deepseek build + test + `tsc --noEmit` | 338 passed; tsc clean |
| opencode build + test + `tsc --noEmit` | 340 passed, 7 skipped; tsc clean |
| openclaw build + test + `tsc --noEmit` | 307 passed; tsc clean |

## Step 3: scratch brain

Repo hub (`hub-repo`) and org hub (`hub-org`, `wisdom.org_entity_id`); `wisdom.areas_paths` maps the repo hub to
`<tmp>/checkout/.ct-areas.yaml`. Repo hub facts: rule `f-rule` (user_stated), decision `f-decision` (user_confirmed),
untyped `f-plain` (librarian_inferred), superseded `f-old` with successor `f-new`. Org fact `f-org`.
`ct wisdom brief --json` from the checkout: scope `repo+org`, statements ordered rule, decision, successor, org, plain.

## Step 4: Claude Code e2e (`hooks/session-start.py`, `startup`, cwd = `<tmp>/checkout`)

| Assertion | Result |
|---|---|
| rule listed before decision | PASS |
| labels present, e.g. `**Never force push** <!-- ct-fact:f-rule --> (provenance: user_stated) (kind: rule)` | PASS |
| superseded `f-old` absent, successor `f-new` present | PASS |
| index line (`Covered: repo Repo Hub (4 statements, 4 shown); org Org Hub ...`) present | PASS |
| `ct.json` has `"brief": true` | PASS |
| store (`$CLAUDE_PLUGIN_DATA`) and HOME contain no checkout path | PASS |
| verbose log (`CT_WISDOM_VERBOSE=1`) contains no checkout path | PASS (see re-run below) |

### Step 4 re-run: verbose log (fresh scratch setup, same brain shape)

Verbose mode is `CT_WISDOM_VERBOSE=1`; the log is `${CLAUDE_PLUGIN_DATA}/wisdom/ct-wisdom-verbose.jsonl`. It records live-delivery
decisions only, so `SessionStart` itself writes no entry (by design). The run was: `SessionStart` (startup, cwd = `<tmp>/checkout`),
then a `UserPromptSubmit` for the same session id and cwd, both with verbose on.

| Assertion | Result |
|---|---|
| verbose log exists and is non-empty (161 bytes, mode 0600) | PASS |
| contains this session's entry (`channel: UserPromptSubmit`, `session_id: e2e-2`, `event: skip`, `reason: provenance`) | PASS |
| no `<tmp>/checkout` path (or the word `checkout`) in the log; none in the store or HOME | PASS |

Note: the `skip`/`provenance` reason is the prompt hook's normal outcome for this fixture and is not part of this assertion.

## Step 5: OpenClaw e2e (real `ct`)

The shipped `run.sh` is a live-model harness (needs `ZAI_API_KEY`, a network install of the pinned host); it was not
run. Instead the real plugin (`createPlugin`, default spawn and locator) handled `before_prompt_build` with the real
`ct` on PATH. Argv seen by `ct`: `--help`, `wisdom brief --help`, `wisdom brief --json` (run in HOME), no path in argv.

| Assertion | Result |
|---|---|
| company-only brief rendered in `prependSystemContext` with `**Org fact** <!-- ct-fact:f-org --> (provenance: user_stated)` and the index line | PASS |
| superseded `f-old` / "Old approach" absent | PASS |
| repo-hub facts absent (company-only) | PASS |

## Step 6: DeepSeek real host: NOT RUN (open item)

`docker info` reports the daemon unreachable (no `docker.sock`), so the pinned DSH 0.2.0-rc.2 harness could not run.
The local `dsh` is 0.1.5-rc.2 (not the pin) and was not used as evidence. Whether
`assembleCtx.agent.session.header.cwd` is present on a live host is therefore unverified. README line used:
"DeepSeek: repo-scoped when the host passes the session folder to the prompt section, otherwise company-only (not yet verified on a live host)".
Open item for the PR body.

## Extra host checks

- Docker Agent host contract (`tests/host/test_host_contract.py`, local docker-agent v1.157.2; CI pins v1.150.0): 6 tests OK, including `test_brief_starts_the_session_with_labels_and_the_index`.
- OpenCode host contract: not run locally (needs `bun` and `opencode`, not installed); CI covers it.

## Fix round 1 results

Seed for these runs added an org-hub superseded fact `f-oldorg` (superseded by `f-neworg`, a user_confirmed rule), and an area fact `f-auth`.

### Claude Code verbose log (replaces the earlier vacuous check)

The earlier `skip`/`provenance` entry came from a payload without `prompt_id`, which fails `is_genuine_user_turn`; it is built from constants and
proves nothing. Re-run with `CT_WISDOM_VERBOSE=1`, fresh scratch setup:

| Assertion | Result |
|---|---|
| (a) after `SessionStart` alone, `ct-wisdom-verbose.jsonl` does not exist | PASS |
| (b) after a genuine `UserPromptSubmit` (`hook_event_name`, `session_id`, `prompt_id`, plain `prompt`), the log exists and its entry is `event: skip`, `reason: no_match`, with `query: "how often do auth tokens rotate"`, `gate`, `matched: []`, `ledger_size: 6` | PASS |
| the log contains no `<tmp>/checkout` path or the word `checkout`; the store and HOME hold no checkout path | PASS |

Limit: with the stub embedder the fixture facts did not match the prompt, so the entry records `matched: []` rather than a `block`.
It does carry the user query and match fields that could leak a path, and none did. The earlier "Step 4" table row and the
"Step 4 re-run" section above are superseded by this one.

### OpenClaw e2e through the shipped harness

Command: `CURATED_BRAIN_DIR=<tmp>/brain CURATED_EMBED_STUB=constant8 bash <tmp>/run_real.sh <tmp>/work`, run from
`integrations/openclaw/tests/e2e`. `run_real.sh` is `tests/e2e/run.sh` with exactly two lines changed: `HERE` pinned to the real e2e directory, and
the `cp stub-ct.cjs` line replaced by a copy of a 4-line wrapper that logs argv to `ct-calls.jsonl`, pins the scratch `CURATED_BRAIN_DIR` /
`CURATED_EMBED_STUB`, and execs the real `ct` (feat/wisdom-brief build). It installed the pinned openclaw, used the live ZAI model through the recording
proxy (scratch facts only; the key is passed by name and was not found in `wire.jsonl` or the run output).

Harness verdict: `wire_verdict.py` exits 2 ("expected exactly 2 model requests, found 6"): the real model made tool calls, so each turn issued several
requests. Its live-block checks assume the stub, so only the bootstrap part is judged here, from `wire.jsonl` directly (6 POST `/v1/messages`).

| Assertion | Result |
|---|---|
| ct argv: `wisdom brief --help`, `wisdom brief --json` (no path, no `--repo-path`) | PASS |
| every request's system prompt carries the company-only block | PASS (6/6) |
| system prompt byte-identical across all requests, both turns (one sha256) | PASS |
| labels: `**New org policy** <!-- ct-fact:f-neworg --> (provenance: user_confirmed) (kind: rule)` and `**Org fact** ... (provenance: user_stated)`, plus the index line | PASS |
| superseded org fact `f-oldorg` / "Old org policy" absent, successor `f-neworg` present | PASS |
| repo-hub facts (`Never force push`, `f-old`) absent | PASS |

The earlier in-process OpenClaw run (and its `f-old` assertion, which was vacuous for a company-only brief) is superseded by this section.
Not judged: the harness's live-block / exactly-once checks (stub-specific).
