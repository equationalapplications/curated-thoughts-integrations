# Design: #132 + #133 — doctor literal-credential warning and installer collision recursion

Status: Draft
Date: 2026-12-06
Lane: kanban `t_11f36ad4` (board `curated-thoughts`, CTI session, thread 1576279384430481560)
Issues: closes #132, closes #133
Base: origin/main @ 831ed71 (post-#136). Tags already cut: hermes-v0.14.0,
claude-code-v0.10.1, docker-agent-v0.4.2, deepseek-v0.12.0, openclaw-v0.9.0,
opencode-v0.10.0. This PR bumps all six ports to the next minor.

## Problem

Two findings from the 2026-12-06 dogfood install review of hermes v0.13.0.

**#132.** A user (or an early installer generation) can paste a literal API key
into the host config's MCP env block instead of the `"${VAR}"` placeholder form.
On a real machine a 73-char `sk-or-...` key sat in plaintext in config.yaml.
`ct_doctor.py check` reported 10 PASS / 0 WARN / 0 FAIL. No doctor check reads
env values, so the doctor misses this failure mode entirely.

**#133.** `install.sh`'s collision check (`check_skill_collisions`, hermes
install.sh ~line 280) scans only two top-level path shapes:
`${HERMES_HOME}/skills/${PLUGIN_NAME}` and `${PLUGIN_NAME}`-*. Hermes also
discovers skills in category folders (`~/.hermes/skills/<category>/<skill>/`).
A local skill in `devops/curated-thoughts-ops/` with `name: curated-thoughts-ops`
in its frontmatter shadows the shipped skill. The installer never saw it,
because the check compares directory basenames at the top level only.

## Root cause with evidence

- hermes `scripts/install.sh` (origin/main 831ed71) lines 280-297: the loop
  iterates exactly two glob shapes. It never reads `name:` frontmatter.
- hermes `scripts/ct_doctor.py` (origin/main 831ed71): `check_hermes_registration`
  (line 1260) reads HERMES_CONFIG text but only checks section presence and the
  command shape. No check parses `mcp_servers.*.env` values.
- Both findings reproduced on the dogfood machine this morning; receipts in
  the two issue bodies.

## Proposed change

### Part A — new doctor check `config-credentials` (#132)

Each port's doctor gains one WARN-only check named `config-credentials`.
It reads the host config and inspects every MCP server env entry's value.
It never writes anything.

Ports and config surfaces (verified on origin/main 831ed71):

| Port | Doctor | Config surface |
|---|---|---|
| hermes | scripts/ct_doctor.py | HERMES_CONFIG yaml, `mcp_servers.<key>.env` block |
| claude-code | scripts/ct_doctor.py (mirror) | same shape as its registration check reads |
| docker-agent | scripts/ct_doctor.py (mirror) | same shape as its registration check reads |
| deepseek | scripts/ct_doctor.ts | ~/.hermes/config.yaml `mcp_servers:` block |
| openclaw | scripts/ct_doctor.ts | openclaw.json JSON5, `mcp.servers["curated-thoughts"]` env |
| opencode | scripts/ct_doctor.ts | global opencode.json[c] MCP entry env |

Shared-script parity (tests/tools/test_shared_script_parity.py) must stay
green; TS ports add per-port tests mirroring the Python cases.

Detection must be deterministic. For each env entry value, strip quotes, then:

- Clean (never warn) when the value: is empty; matches the placeholder form
  `^$\{[A-Za-z_][A-Za-z0-9_]*\}$`; is one of the benign tokens `ollama`,
  `none`, `local`, `true`, `false`, `unset` (case-insensitive); contains
  `://` (a URL); or starts with `/` or `~` (a path).
- A credential (warn) when the value starts with a known key shape:
  `sk-or-`, `sk-`, `sk-ant-`, `ghp_`, `gho_`, `github_pat_`, `glpat-`,
  `xoxb-`, `xoxp-`, `xoxa-`, `AKIA`, `AIza`, `hf_`; or when the value is a
  token of 24+ characters drawn only from `[A-Za-z0-9_=-]` that contains
  both a letter and a digit.
- Everything else is clean. No entropy scoring.

### Redaction rules (hard requirement)

Doctor output is read by agents and captured in logs. On a warn, the output
MUST NOT contain any character, prefix, or substring of the suspected secret
value — in human output and in `--json` output alike. The warn names only:
the config file path, the env variable NAME, the affected MCP server key,
and the remediation hint. The hint must say: move the value to the host env
file, use the `"${VAR}"` placeholder form, and rotate the key, because it
sat in plaintext. A length or fingerprint of the value is also forbidden.
Tests must pin this: plant a fake secret, run the check, and assert that no
substring of the fake secret (any 4-character window) appears in stdout or
in the JSON.

### Part B — installer collision recursion (#133, hermes port only)

`check_skill_collisions` in hermes `scripts/install.sh` becomes a two-pass scan.
It must never modify user files (existing contract, unchanged).

Pass 1 keeps the current top-level path checks.

Pass 2 adds:

- Enumerate shipped names: read `name:` from the frontmatter of every
  `${SCRIPT_SRC}/skills/*/SKILL.md`, plus `${PLUGIN_NAME}` itself.
- Enumerate local skills: `find "${HERMES_HOME}/skills" -name SKILL.md` at
  any depth. For each, extract the `name:` declared in its frontmatter
  (the first `name:` line before the second `---`). Fall back to the parent
  directory basename when no frontmatter name exists.
- WARN when a local declared name equals a shipped name. The warn prints the
  local path and the declared name and suggests renaming the local skill.
- Skip the plugin's own destination directory if it appears under the scan
  root, so a prior install does not self-collide.

A bash test mirrors `tests/test_install_upgrade_hint.sh`: build a fake
HERMES_HOME with a nested category skill declaring a shipped name, run the
check, and assert the warn fires with the path; then a benign case where the
local name differs and no warn fires.

### Sibling-port survey (required by Kurt, recorded here)

No sibling port has any collision scan: claude-code, deepseek, and
docker-agent installers print instructions only; openclaw and opencode copy
skills into the host skill directory (overwrite semantics, no shadowing
mechanism). The top-level-only gap is therefore hermes-only. Out of scope:
adding scans to copy-style installers.

### Version bumps and files

All six ports bump to the next minor (new doctor check = feature):
hermes 0.15.0, claude-code 0.11.0, docker-agent 0.5.0, deepseek 0.13.0,
openclaw 0.10.0, opencode 0.11.0. Each port's CHANGELOG gains an entry. If
the TS tier matrix in shared/compat.yaml needs a row for the new check, the
CI-generated mirror files regenerate in this PR (generated artifacts are
regenerated, never hand-edited). Each port's integration.yaml version fields
update per that port's version_mirror pattern.

## Test plan

1. RED-first: write the failing redaction, false-positive, and detection
   tests before the Python implementation. Commit shows red, then green.
2. Python (hermes, claude-code, docker-agent): run each port's pytest suite;
   run tests/tools/test_shared_script_parity.py. Read the real output.
3. TypeScript (deepseek, openclaw, opencode): run each port's test script.
4. Bash: new installer collision test + existing test_install_upgrade_hint.sh.
5. Full repo CI gates locally before any push (prettier format:check on
   touched files runs before push if the repo gates it).
6. Dogfood check: run hermes ct_doctor.py check against this machine's
   config; expected 11 PASS / 0 WARN (placeholder form present) and the new
   check visible in output.

## Rejected alternatives

- Fold #134 (merge-copy pruning) into this lane. Rejected: different
  mechanism, single-purpose PR principle. #134 was verified unimplemented by
  #136 and re-opened with an evidence comment (7466225825) instead.
- Parse the config with a YAML/JSON5 library in the Python doctors. Rejected:
  the doctor is stdlib-only by design; check_hermes_registration already sets
  the regex-on-text precedent. TS ports use their existing config readers.
- Shannon-entropy scoring for unknown key shapes. Rejected: opaque threshold,
  false positives on model IDs and base URLs. The shape list plus the token
  rule is auditable and testable line by line.
- FAIL instead of WARN for a literal key. Rejected: the value may be
  intentional; the doctor's WARN tier (exit 2) already surfaces it without
  breaking automation.
- Add collision scans to the five sibling installers. Rejected: none has a
  scan today and copy-style installs have no shadow mechanism; recorded as a
  survey finding, not a code change.

## Alignment

INTENT.md scope: integrations repo, doctor and installer are core surfaces;
this PR adds no new product surface. Kurt's redaction and false-positive
rules from msg 1579264024481235046 are honored verbatim in the Redaction
rules section. Merge is held for Kurt's word.
