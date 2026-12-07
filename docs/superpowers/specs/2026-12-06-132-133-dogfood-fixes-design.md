# Design: #132 + #133 — doctor literal-credential warning and installer collision recursion

Status: Reviewed (conditional approve, Kurt 2026-12-06, msgs 1579265869161173023 + 1579265875515547741; four amendment items folded)
Date: 2026-12-06
Lane: kanban `t_11f36ad4` (board `curated-thoughts`, CTI session, thread 1576279384430481560)
Issues: closes #132, closes #133
Base: origin/main @ 831ed71 (post-#136). Tags already cut: hermes-v0.14.0,
claude-code-v0.10.1, docker-agent-v0.4.2, deepseek-v0.12.0, openclaw-v0.9.0,
opencode-v0.10.0. This PR bumps all six ports to the next minor.

## Problem

Two findings from the 2026-12-06 dogfood install review of hermes v0.13.0.

**#132.** A user (or an early installer generation) can paste a literal API key
into the host config instead of the `"${VAR}"` placeholder form.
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

### Where exactly the #132 key sat (review item 1, resolved)

The verdict record pins the finding as "literal OpenRouter API key in
`~/.hermes/config.yaml`" paired with the installer's
`"${OPENROUTER_API_KEY}"` env-placeholder form
(records/investigations/cti-dogfood-install-2026-12-06/c1-verdict.md,
finding 1). The records do not state whether the literal sat inside the
`mcp_servers.*.env` block or a provider-style `api_key` entry, and the
machine's config is since remediated, so the original block is no longer
inspectable. The check therefore inspects BOTH shapes in `HERMES_CONFIG`:
every `mcp_servers.*.env` entry and every other scalar entry whose key name
carries a credential-bearing word (including `api_key`, e.g. a provider
block). This guarantees the check catches the exact reproduction shape from
#132 regardless of which block held it.

## Proposed change

### Part A — new doctor check `config-credentials` (#132)

Each port's doctor gains one WARN-only check named `config-credentials`.
It reads the host config and inspects credential-bearing scalar values.
It never writes anything.

Ports and config surfaces (verified on origin/main 831ed71):

| Port | Doctor | Config surface |
|---|---|---|
| hermes | scripts/ct_doctor.py | HERMES_CONFIG yaml: `mcp_servers.<key>.env` entries + any `api_key` / credential-named scalar anywhere in the file |
| claude-code | scripts/ct_doctor.py (mirror) | `~/.claude.json` (root `mcpServers.*.env` and `projects[<cwd>].mcpServers.*.env`; `CLAUDE_CONFIG_DIR` relocates both) + `<cwd>/.mcp.json` `mcpServers.*.env` (project scope, added per Opus delta review r1 MINOR 3 — the scope most likely to be committed with a literal key) |
| docker-agent | scripts/ct_doctor.py (mirror) | `<config_dir>/hooks.d/50-curated-thoughts.yaml` scalar values + any env block (`$DOCKER_AGENT_CONFIG_DIR` else `$CAGENT_CONFIG_DIR` else `~/.config/cagent`; Docker Agent has no global MCP config — ct_doctor.py:891) |
| deepseek | scripts/ct_doctor.ts | `~/.hermes/config.yaml` `mcp_servers:` block + credential-named scalars (same surface as hermes) |
| openclaw | scripts/ct_doctor.ts | openclaw.json JSON5, `mcp.servers["curated-thoughts"]` env |
| opencode | scripts/ct_doctor.ts | global opencode.json[c] MCP entry env |

Shared-script parity (tests/tools/test_shared_script_parity.py) must stay
green; TS ports add per-port tests mirroring the Python cases.

Scan scope per port follows the surface table above and is a
config-ownership call made at spec time: hermes and deepseek scan their
whole config because that file IS the plugin's own host surface; the
claude-code doctor already parses `.claude.json` wholesale for
registration, so the credentials check shares that scope; openclaw and
opencode global configs are multi-tenant MCP registries whose
registration checks already pin the `curated-thoughts` entry, and the
credentials check follows that same pinned entry. Per-port comments must
cite this table rather than a blanket principle (Opus delta review r1,
MINOR 6).

### Detection rules (deterministic; review items 1-2 folded)

For each credential-bearing entry (config path + key name + value), strip
quotes, then:

- Clean (never warn) when the value: is empty; matches the placeholder form
  `^\$\{(env[.:])?[A-Za-z_][A-Za-z0-9_]*(:-[^}]*)?\}$` — `${VAR}`, the bash-default
  `${VAR:-default}`, and Hermes's `${env:VAR}` / Docker Agent's `${env.VAR}`
  forms (existing `_ENV_REF` accepts the `env:` and `env.` prefixes) all count
  as clean placeholder forms — WITH
  the r3 amendment (CodeRabbit review r3 MAJOR): a `:-default` form is
  only as clean as its default text. The inner variable name and the
  default go through the same name-word and shape rules as a literal
  pair, so `${API_KEY:-sk-...}` fires. A bare `${VAR}` (no default) stays
  clean; is one of
  the benign tokens `ollama`, `none`, `local`, `true`, `false`, `unset`
  (case-insensitive); contains `://` (a URL); or starts with `/` or `~`
  (a path).
- Shape rule — fires on ANY key name, regardless of the key's name: the
  value starts with a known key shape: `sk-or-`, `sk-`, `sk-ant-`, `ghp_`,
  `gho_`, `github_pat_`, `glpat-`, `xoxb-`, `xoxp-`, `xoxa-`, `AKIA`,
  `AIza`, `hf_`.
- YAML scalar extraction (text-YAML ports: hermes, docker-agent,
  deepseek): block scalars (`|`, `|-`, `|+`, `>`, `>-`, ...) go through the
  FULL credential classifier on their joined text — the key name can
  contribute the credential word (token rule), a known prefix fires under
  any name (shape rule), and `${VAR:-default}` references inside the block
  are evaluated like inline values (CodeRabbit review r3 MAJOR for the
  name case, r4 for the prefix and default cases). The block text feeds
  the same value rules and is never printed. Unquoted `${VAR...}` scalars
  are kept whole: the plain-value alternative stops at the closing brace,
  which truncated the reference and hid a credential-shaped `:-default`
  (CodeRabbit review r4); quoted and unquoted defaults are both tested.
  The docker-agent placeholder form `${env.VAR}` (and its `:-default`
  variant) is accepted by the shared reference matcher alongside Hermes's
  `${env:VAR}` (CodeRabbit review r4). Quoted YAML scalars have their
  escapes decoded (`\x54` etc.) before detection and redaction so the
  value compared is the value YAML means (CodeRabbit review r4).
- Token rule — fires ONLY when the entry's key NAME carries a
  credential-bearing word: the name is split into words on
  non-alphanumeric separators and camelCase boundaries (`API_KEY`,
  `apiKey`, `AUTH-TOKEN` all yield whole words), and the match is
  whole-word equality (case-insensitive) against `KEY`, `TOKEN`,
  `SECRET`, `PASSWORD`, `PASSWD`, `CREDENTIAL`, `AUTH`, `BEARER`, `PAT`,
  plus the glued compound words `APIKEY`, `AUTHTOKEN`, `ACCESSTOKEN`,
  `REFRESHTOKEN`, `APPSECRET`, `CLIENTSECRET` (Opus delta review r2,
  MAJOR 1 — the substring rule used to catch `apikey:`/`authtoken:`,
  and the word-split alone does not). Accepted gap, recorded: any other
  glued name outside the compound list (e.g. `mytoken`, `prodsecret`)
  is not flagged; the compound list is preferred over suffix matching
  (`endswith("KEY")`) because suffix matching re-creates the r1 false
  positives (`MONKEY`, `HOCKEY` end in `KEY`).
  Plain substring matching is rejected (Opus delta review r1, MAJOR 2 —
  verified live): it false-positives on `DISPATCH` (contains `PAT`),
  `TOKENIZER`, `AUTHOR`, `MONKEY`, `HOTKEY`, `COMPAT` and `SPATIAL`,
  which is the same class of false positive the spec rejected for
  `MODEL=claude-3-5-sonnet-20241022`. The value must be 24+ characters
  drawn only from
  `[A-Za-z0-9_.=-]` (dot included so dotted/JWT-style tokens match) and
  contain both a letter and a digit, AND must not be a standard UUID
  (`8-4-4-4-12` hex). This scoping is required: `MODEL=claude-3-5-sonnet-20241022`
  (26 chars, letters + digits, key name MODEL) must not warn; a UUID in a
  config must not warn; `dispatch_model`, `tokenizer`, `author`,
  `monkey` and `hotkey` keys must not warn.
- Everything else is clean. No entropy scoring.

### Accepted detection gaps (T4 3-3 review cycle 1, MINORs 1-2)

Recorded as accepted gaps with owner-visible rationale; closing any of them
is a follow-up lane, not a mid-lane fold (detection-semantics change):

- `Authorization: "Bearer <token>"` header values are not scanned — the
  claude-code port reads only `env` blocks, and a value containing a space
  fails both the prefix and token rules.
- The token charset excludes `+` and `/`, so standard-base64 secrets (a
  typical `AWS_SECRET_ACCESS_KEY`) do not match.
- A value starting with `/` is treated as a path, so a path-shaped secret
  stays clean.
- The known-prefix rule has no minimum length: short values after a
  credential-shaped prefix (`BACKEND: sk-learn`, `CACHE_NAME: hf_cache`)
  warn. A length floor was considered and rejected mid-lane — it is a
  detection-semantics change needing its own review round (false-negative
  tradeoff); recorded here per the false-positive rule's spirit.

### Redaction rules (hard requirement)

Doctor output is read by agents and captured in logs. On a warn, the output
MUST NOT contain any character, prefix, or substring of the suspected secret
value — in human output and in `--json` output alike. The warn names only:
the config file path, the env variable NAME, the affected MCP server key,
and the remediation hint. When the env variable NAME is itself a substring
of the value (e.g. `SERVICE_TOKEN=SERVICE_TOKEN...`), printing the name
would leak part of the secret, so the warn names the server and reports the
variable as `credential-like env var (name withheld)` instead, on every
port and in both output surfaces (CodeRabbit review r2). Opus delta review
r3 widens this to partial overlaps: when ANY 4-character window of the
value appears in the env name, the server key, or the config path, that
field is withheld from the output too (name -> `credential-like env var
(name withheld)`, server/path -> omitted or `<path withheld>`), since
printing it would emit windows of the secret. Clarification (T4 3-3
review cycle 1 MAJOR 1 + cycle 2 MINOR 3): for a `${VAR:-default}` form
the detected "value" for all withholding comparisons is the classified
default text only — never the whole reference, whose variable-name
windows would withhold non-secret names and paths. A value shorter than 4
characters has no full window; substring matching is used instead. The
hint must say:
move the value to the host env file, use the port's own placeholder form —
`"${VAR}"` on Hermes and Claude Code, `"${env.VAR}"` on Docker Agent,
`"{env:VAR}"` on OpenCode — and rotate the key, because it
sat in plaintext. A length or fingerprint of the value is also forbidden.
Tests must pin this on every port: plant a fake secret, run the check, and
assert that no substring of the fake secret (any 4-character window)
appears in stdout and in the JSON — including the human (non-JSON) output
on the Python ports, where the CLI renders both (Opus delta review r1,
MINOR 7). Every output field is checked against EVERY detected value, not
just the field's own entry: one entry's name can embed a window of another
entry's secret (CodeRabbit review r4, MAJOR). This applies to labels, the
server key, the config path, and unread-config paths alike. Scope of the
window scan (CodeRabbit review r3, MINOR): it
covers every value-derived output field — labels, detail lines, JSON
values. The static remediation hint is fixed boilerplate identical for
every finding and carries no secret-derived content; the scan includes it
anyway (defense in depth), so a planted fixture must avoid windows that
collide with hint words — fixture choice, not an output exemption.

### Exit-code parity (review item 3, verified on origin/main 831ed71)

WARN with zero FAIL exits 2 on every port today, and all implementations are
identical: Python `exit_code_for` (hermes ct_doctor.py lines 1829-1833) and
`exitCodeFor` in all three TS ports (deepseek line 1098, openclaw line 1371,
opencode line 1410): 1 if any FAIL, else 2 if any WARN, else 0. The new
check is WARN-only, so a clean machine keeps exit 0 and `0 FAIL` exit-0
callers only see a change when a literal key is actually present (exit 2).
No caller-contract change; this parity stays pinned by existing tests.
The opencode doctor additionally carries a fourth status UNKNOWN, which its
`exitCodeFor` ignores (a WARN-only check never emits it; harmless here).

### Part B — installer collision recursion (#133, hermes port only)

`check_skill_collisions` in hermes `scripts/install.sh` becomes a two-pass scan.
It must never modify user files (existing contract, unchanged).

Pass 1 keeps the current top-level path checks.

Pass 2 adds:

- Enumerate shipped names: read `name:` from the frontmatter of every
  `${SCRIPT_SRC}/skills/*/SKILL.md`, plus `${PLUGIN_NAME}` itself.
- Enumerate local skills: `find "${HERMES_HOME}/skills" -name SKILL.md` at
  any depth. For each, extract the `name:` declared in its frontmatter.
  Frontmatter parsing rules (review item 4): parse frontmatter ONLY when
  line 1 of the SKILL.md is exactly `---`; stop at the closing `---`; take
  the first `name:` line inside that block; strip a trailing YAML comment
  (whitespace + `#` to end of line) before trimming surrounding whitespace
  and `'...'` / `"..."` quotes from the value (T4 3-3 review cycle 1,
  MINOR 5). When the file has no frontmatter or no `name:` line, fall back
  to the parent directory basename. Accepted gap: a quoted value that
  itself contains ` #` (`name: "a # b"`) truncates at the comment strip —
  implausible for a skill name, recorded rather than quote-aware parsed
  (T4 3-3 review cycle 2, MINOR 3).
- WARN when a local declared name equals a shipped name. The warn prints the
  local path and the declared name and suggests renaming the local skill.
- Deduplicate Pass 1 and Pass 2 (review item 4): a path already reported by
  Pass 1 never reports again in Pass 2 — each colliding path emits exactly
  one warning.
- Skip the plugin's own destination directory if it appears under the scan
  root, so a prior install does not self-collide.

A bash test mirrors `tests/test_install_upgrade_hint.sh`: build a fake
HERMES_HOME with a nested category skill declaring a shipped name, run the
check, and assert the warn fires with the path and fires exactly once; then
a benign case where the local name differs and no warn fires; plus a
no-frontmatter fallback case.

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
   False-positive cases must include: `MODEL=claude-3-5-sonnet-20241022`,
   a config UUID (`8-4-4-4-12` hex), `KEY=${VAR}`, `KEY=${VAR:-default}`,
   and the benign token list.
2. Python (hermes, claude-code, docker-agent): run each port's pytest suite;
   run tests/tools/test_shared_script_parity.py. Read the real output.
3. TypeScript (deepseek, openclaw, opencode): run each port's test script.
4. Bash: new installer collision test + existing test_install_upgrade_hint.sh.
5. Full repo CI gates locally before any push (prettier format:check on
   touched files runs before push if the repo gates it).
6. Dogfood check: run hermes ct_doctor.py check against this machine's
   config; expect the new check visible and PASS on the remediated config
   (placeholder form present), exit code unchanged.

## Rejected alternatives

- Fold #134 (merge-copy pruning) into this lane. Rejected: different
  mechanism, single-purpose PR principle. #134 was verified unimplemented by
  #136 and re-opened with an evidence comment (7466225825) instead.
- Parse the config with a YAML/JSON5 library in the Python doctors. Rejected:
  the doctor is stdlib-only by design; check_hermes_registration already sets
  the regex-on-text precedent. TS ports use their existing config readers.
- Shannon-entropy scoring for unknown key shapes. Rejected: opaque threshold,
  false positives on model IDs and base URLs. The shape list plus the
  name-scoped token rule is auditable and testable line by line.
- FAIL instead of WARN for a literal key. Rejected: the value may be
  intentional; the doctor's WARN tier (exit 2, verified identical on all six
  ports) surfaces it without breaking automation.
- Unscoped 24+ char token rule. Rejected in review: fires on model IDs
  (`claude-3-5-sonnet-20241022`) and UUIDs. Replaced by the key-name-scoped
  token rule with UUID exclusion.
- Add collision scans to the five sibling installers. Rejected: none has a
  scan today and copy-style installs have no shadow mechanism; recorded as a
  survey finding, not a code change.
- Substring matching for the token rule's credential words. Rejected in the
  Opus delta review (r1, MAJOR 2, verified live): whole-word matching on
  separator/camelCase-delimited names keeps `API_KEY`/`AUTH_TOKEN` firing
  while `dispatch_model`, `tokenizer`, `author`, `monkey`, `hotkey`,
  `compat` and `spatial` stay clean.

## Alignment

INTENT.md scope: integrations repo, doctor and installer are core surfaces;
this PR adds no new product surface. Correction (T4 3-3 review cycle 1,
MAJOR 2; cycle 2 MINOR 4): this lane is doctor/installer hygiene and is
NOT enumerated by INTENT.md's numbered rules — no numbered rule names
doctor checks or the installer. Two rules apply BY ANALOGY (both govern
other surfaces, not this one):

- Rule 7 ("Integrations never write to the brain, and only use CT's
  commands") is scoped to the brain (INTENT.md:179-200); its read-only
  posture is the analogy: the check is WARN-only and writes nothing, and
  the installer collision scan warns and never moves, renames or deletes —
  the sha256 never-modify test pins that contract, which is this lane's
  own, not a restatement of the rule.
- Rule 4 ("Failing quietly beats failing the session", INTENT.md:148) is
  scoped to CT calls inside an agent session; by analogy, a malformed
  config value must degrade one diagnostic, never abort the doctor run —
  the escape-decode range guards and the guarded `Path.resolve()` exist
  for exactly that.
- The **Dogfood** principle (INTENT.md glossary, not a rule): the lane
  exists because the 2026-12-06 dogfood install planted a literal
  credential in a config env block (c1-verdict.md, finding 1); the check
  catches that exact shape.
- Six-port parity and deterministic detection are this lane's own
  engineering requirements (owner-directed in Discord chat: msgs
  1579264024481235046 and 1579270580178395227 — chat-only references, not
  verifiable from this repo), enforced by the REGIONED byte-identity gate
  for the shared doctor core and per-port mirrors for the rest — they are
  not INTENT.md rules and are no longer cited as such.

Kurt's redaction and false-positive
rules from msgs 1579264024481235046, 1579265869161173023 and
1579265875515547741 are honored verbatim in the Detection and Redaction
sections (the token rule's whole-word amendment strengthens the
false-positive rule; see Rejected alternatives). Merge is held for Kurt's
word.

## Implementation departures recorded (review r1)

- OpenCode's remediation hint names `{env:VAR}` — OpenCode's native
  env-reference form (brace form, no `$`), a deliberate departure from the
  generic `${VAR}` hint text; its clean-placeholder set also accepts the
  brace form. Owner-flagged and agreed in-lane (msg 1579264024481235046
  thread, implementation report).
- The installer collision scan needs no unconditional `DEST_DIR` skip in
  the scan itself: `find` walks `${HERMES_HOME}/skills` and `DEST_DIR`
  (`${HERMES_HOME}/plugins/${PLUGIN_NAME}`) is never directly under it, so
  a claimed skip branch there was dead code and was removed (Opus delta
  review r1, MINOR 4); CHANGELOG wording corrected to match. Because
  `find -L` follows symlinks, an alias of `DEST_DIR` CAN appear under
  `skills/`; the resolved-path exclusion (`readlink -f` comparison,
  CodeRabbit review r2) covers that case, which scenario 7 of the bash
  test pins.
