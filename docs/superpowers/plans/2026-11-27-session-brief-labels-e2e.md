# Session brief and labels: e2e results

CT build: `feat/wisdom-brief` at `8f3aebb40c2b03e26f459df12a4943bb5a142195` (CT #405 still open),
`cargo build -p curated-thoughts-tools --bin ct` into the shared target dir (debug profile).
All runs used a scratch brain (`CURATED_BRAIN_DIR=<tmp>/brain`, `CURATED_EMBED_STUB=constant8`),
a temp HOME, a temp `CLAUDE_PLUGIN_DATA` and a temp checkout (`<tmp>/checkout`). The live brain was never touched.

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
