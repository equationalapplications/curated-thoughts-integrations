#!/usr/bin/env bash
# scoping.sh — Claude Code opt-in scoping e2e (spec 2026-11-28-activity-targets,
# Task 11). Controller-run, NOT in CI.
#
# GATED: without CT_E2E_REAL_CT=<absolute path to a ct built from CT main> this
# prints SKIP and exits 0. With it, the harness runs the REAL Claude Code hook
# (hooks/ct_wisdom_cc.py) on synthetic PostToolBatch payloads against a REAL
# `ct wisdom match --path=/--command=`, under `mktemp -d` with a scratch HOME,
# a scratch CURATED_BRAIN_DIR and CURATED_EMBED_STUB=constant8 — never the
# live brain.
#
# The seven scenarios:
#   1. brain setup: scratch brain (config wisdom.areas_paths: one checkout, an
#      area covering only nested/), an org hub, a repo fact, an area fact and a
#      foreign-hub fact — the fixture of CT's own tools/tests/common/mod.rs
#      (with_scoped_brain), seeded with CT's own commands (ingest) + sqlite3
#      into the scratch brain only.
#   2. tap: a transparent `ct` first on PATH (modelled on
#      integrations/deepseek/tests/e2e/e2e.sh:678-690) that records every
#      `ct wisdom match` argv, RC, stdout and its own PWD. Never alters a result.
#   3. scoped read: the hook, from a session whose cwd is the checkout, reads a
#      file in the checkout — CT receives `--path=<relative target>` with the
#      child at the checkout root; every raw entries item carries band ∈
#      {area, repo, org}.
#   4. unscoped control: a separate session in an outside folder (its own
#      marker, its own store) reads the same file name — no entries item has a
#      band (the UNSCOPED fence).
#   5. nested session: a session reading a file under nested/ (the only
#      configured area) delivers an entry with band == "area".
#   6. shell command: `--command=` — the child always runs at $HOME (the tap's
#      recorded PWD proves it).
#   7. leak check: the verbose and debug records never contain the checkout
#      path — the whole lane's core privacy rule, proven e2e.
#
# The hook process is always started from a cwd that is NOT the checkout.
# Exit 0 = every scenario passed; 1 = at least one failed (or setup died).

set -uo pipefail

if [ -z "${CT_E2E_REAL_CT:-}" ]; then
  echo "SKIP: set CT_E2E_REAL_CT=<absolute path to a ct built from CT main>"
  exit 0
fi

case "$CT_E2E_REAL_CT" in
  /*) ;;
  *)
    echo "FAIL setup: CT_E2E_REAL_CT must be an ABSOLUTE path, got: $CT_E2E_REAL_CT"
    exit 1
    ;;
esac
CT="$CT_E2E_REAL_CT"
if [ ! -x "$CT" ]; then
  echo "FAIL setup: CT_E2E_REAL_CT is not an executable file: $CT_E2E_REAL_CT"
  exit 1
fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOOK="$HERE/../../hooks/ct_wisdom_cc.py"
SESSION_HOOK="$HERE/../../hooks/session-start.py"
if [ ! -f "$HOOK" ] || [ ! -f "$SESSION_HOOK" ]; then
  echo "FAIL setup: hooks not found at $HOOK / $SESSION_HOOK"
  exit 1
fi

WORK="$(mktemp -d "${TMPDIR:-/tmp}/ct-cc-scoping-XXXXXX")"
KEEP_WORK=1 # cleared to 0 ONLY on the fully-passing path, so aborts keep the evidence
cleanup() {
  if [ "$KEEP_WORK" -eq 1 ]; then
    echo "failure evidence kept in: $WORK"
  else
    rm -rf "$WORK"
  fi
}
trap cleanup EXIT

HOME_S="$WORK/home"
BRAIN="$WORK/brain"
VAULT="$WORK/vault"
CHECKOUT="$WORK/checkout"
OUTSIDE="$WORK/outside"
DATA="$WORK/plugin-data"
OUT="$WORK/out"
mkdir -p "$HOME_S" "$BRAIN" "$VAULT" "$DATA" "$OUT" \
  "$CHECKOUT/.git" "$CHECKOUT/nested" "$CHECKOUT/docs" "$OUTSIDE/.git"

fails=0
section() { printf '\n== %s ==\n' "$*"; }
check() { # check <name> <command...> — on failure, print the command's captured output.
  local name="$1" out; shift
  if out="$("$@" 2>&1)"; then
    echo "ok    $name"
  else
    echo "FAIL  $name"
    if [ -n "$out" ]; then
      printf '%s\n' "$out" | sed 's/^/      /' | head -20
    fi
    fails=$((fails + 1))
  fi
}
die() { KEEP_WORK=1; echo "FAIL setup: $*"; exit 1; }
fixture_count() { # fixture_count <db> <table> <expected> — prints the real count so a failure shows the number.
  # <table> is interpolated into SQL: callers pass a literal table name from
  # this script, never a value from outside. The pattern check enforces it.
  [[ "$2" =~ ^[a-z_]+$ ]] || { echo "fixture_count: bad table name: $2"; return 2; }
  local n; n=$(sqlite3 "$1" "select count(*) from $2") || { echo "fixture_count: sqlite3 failed on $2"; return 2; }
  printf 'got %s, expected %s\n' "$n" "$3"
  [ "$n" -eq "$3" ]
}
delivered_marker() { # delivered_marker <out>: the directive's additionalContext carries the area-fact MARKER.
  local ctx
  ctx="$(jq -r '.hookSpecificOutput.additionalContext // empty' "$1")" || return 1
  [[ "$ctx" == *'ct-fact:a-area-fact'* ]]
}

# --------------------------------------------------------------------------
# Scenario 1: scratch brain (one configured checkout, area covers nested/
# only; org hub; repo fact; area fact; foreign-hub fact). Fixture values are
# the ones CT's own integration fixture uses (tools/tests/common/mod.rs).
# --------------------------------------------------------------------------
section 'scenario 1: scratch brain setup (never the live brain)'

printf '# Seed note\n\nScratch seed note for the scoping e2e.\n' >"$VAULT/seed.md"
# The wisdom block BEFORE the first ingest: areas_paths names the hub entity
# id directly (owner ruling 2026-11-16) with the checkout's areas file; the
# area covers only nested/. org_entity_id configures the org band.
jq -n --arg vp "$VAULT" --arg areas "$CHECKOUT/.ct-areas.yaml" \
  '{vault_path: $vp,
    wisdom: {areas_paths: {"hub-demo": $areas}, org_entity_id: "org-demo"}}' \
  >"$BRAIN/config.json" || die 'brain config write'
cat >"$CHECKOUT/.ct-areas.yaml" <<'EOF'
areas:
  demo:
    - "nested/**"
EOF
# Sanitized environment for the DIRECT ct invocations (brain setup + smoke
# match): `env -i` carries only the scratch variables, so an exported
# CURATED_BRAIN_DB in the operator's shell (which takes precedence over
# CURATED_BRAIN_DIR at CT d537c15b) can never point brain setup or matching
# at the live brain. Sanitizing HOOK_ENV alone happens too late to protect
# these setup calls.
CT_E2E_ENV=(env -i PATH="$PATH" HOME="$HOME_S" TMPDIR="${TMPDIR:-/tmp}"
  CURATED_BRAIN_DIR="$BRAIN" CURATED_EMBED_STUB=constant8)
"${CT_E2E_ENV[@]}" "$CT" ingest --yes >"$OUT/ingest.log" 2>&1 \
  || die "ingest failed (see $OUT/ingest.log)"
[ -f "$BRAIN/brain.db" ] || die 'brain.db was not created'

# Fixture rows: entities (hub-demo, org-demo, hub-other) and facts with the
# constant 8-float embedding blob, in the SCRATCH brain only. Fact ids are
# ordered so the id tie-break (equal stub scores sort by id) makes the area
# fact the top hit: the nested scenario asserts its band.
if ! sqlite3 "$BRAIN/brain.db" <<SQL
INSERT INTO curated_entities (id, name, entity_type, summary, created_at, updated_at)
  VALUES ('hub-demo', 'hub-demo', 'repo', '', 100, 100),
         ('org-demo', 'org-demo', 'repo', '', 100, 100),
         ('hub-other', 'hub-other', 'repo', '', 100, 100);
INSERT INTO llm_wiki_entries
  (id, entity_id, area, title, body, tags, confidence, source_type,
   created_at, updated_at, access_count, embedding_blob)
VALUES
 ('a-area-fact',   'hub-demo',  'demo', 'Nested module owns the parser',
  'The nested/ module owns the parser; changes there need the area owner.',
  '[]', 'inferred', 'librarian_inferred', 100, 100, 0,
  X'0000803F00000000000000000000000000000000000000000000000000000000'),
 ('b-repo-fact-01','hub-demo',  NULL,   'Run pnpm test before every commit',
  'In this repository, always run pnpm test before committing.',
  '[]', 'inferred', 'librarian_inferred', 100, 100, 0,
  X'0000803F00000000000000000000000000000000000000000000000000000000'),
 ('b-repo-fact-02','hub-demo',  NULL,   'Python is formatted with ruff',
  'In this repository Python code is formatted with ruff at line length 100.',
  '[]', 'inferred', 'librarian_inferred', 100, 100, 0,
  X'0000803F00000000000000000000000000000000000000000000000000000000'),
 ('b-repo-fact-03','hub-demo',  NULL,   'CI rejects pushes when tests fail',
  'In this repository CI rejects pushes when the test suite fails.',
  '[]', 'inferred', 'librarian_inferred', 100, 100, 0,
  X'0000803F00000000000000000000000000000000000000000000000000000000'),
 ('b-repo-fact-04','hub-demo',  NULL,   'The docs folder holds guides',
  'In this repository the docs folder holds user guides, not specs.',
  '[]', 'inferred', 'librarian_inferred', 100, 100, 0,
  X'0000803F00000000000000000000000000000000000000000000000000000000'),
 ('b-repo-fact-05','hub-demo',  NULL,   'Reviews need two approvals',
  'In this repository every PR needs two approving reviews before merge.',
  '[]', 'inferred', 'librarian_inferred', 100, 100, 0,
  X'0000803F00000000000000000000000000000000000000000000000000000000'),
 ('b-repo-fact-06','hub-demo',  NULL,   'Commits use conventional style',
  'In this repository commit messages follow the conventional commits style.',
  '[]', 'inferred', 'librarian_inferred', 100, 100, 0,
  X'0000803F00000000000000000000000000000000000000000000000000000000'),
 ('b-repo-fact-07','hub-demo',  NULL,   'The ledger is append only',
  'In this repository the stated ledger is append only; repairs add new rows.',
  '[]', 'inferred', 'librarian_inferred', 100, 100, 0,
  X'0000803F00000000000000000000000000000000000000000000000000000000'),
 ('b-repo-fact-08','hub-demo',  NULL,   'Secrets live in Bitwarden',
  'In this repository secrets live in Bitwarden, never in the tree.',
  '[]', 'inferred', 'librarian_inferred', 100, 100, 0,
  X'0000803F00000000000000000000000000000000000000000000000000000000'),
 ('b-repo-fact-09','hub-demo',  NULL,   'Deploys need a window',
  'In this repository deploys run only inside the scheduled window.',
  '[]', 'inferred', 'librarian_inferred', 100, 100, 0,
  X'0000803F00000000000000000000000000000000000000000000000000000000'),
 ('b-repo-fact-10','hub-demo',  NULL,   'The wiki mirrors the vault',
  'In this repository the wiki directory mirrors the OKF vault.',
  '[]', 'inferred', 'librarian_inferred', 100, 100, 0,
  X'0000803F00000000000000000000000000000000000000000000000000000000'),
 ('b-repo-fact-11','hub-demo',  NULL,   'Fixtures are deterministic',
  'In this repository test fixtures are deterministic and seeded.',
  '[]', 'inferred', 'librarian_inferred', 100, 100, 0,
  X'0000803F00000000000000000000000000000000000000000000000000000000'),
 ('b-repo-fact-12','hub-demo',  NULL,   'Changelog updates ship per PR',
  'In this repository every PR updates the changelog.',
  '[]', 'inferred', 'librarian_inferred', 100, 100, 0,
  X'0000803F00000000000000000000000000000000000000000000000000000000'),
 ('c-org-fact',    'org-demo',  NULL,   'Org deploy freeze on Fridays',
  'The org freezes deploys from Friday 15:00 to Monday 09:00.',
  '[]', 'inferred', 'librarian_inferred', 100, 100, 0,
  X'0000803F00000000000000000000000000000000000000000000000000000000'),
 ('z-foreign-fact','hub-other', NULL,   'Foreign repo uses cargo make',
  'The other repository builds with cargo make, not pnpm.',
  '[]', 'inferred', 'librarian_inferred', 100, 100, 0,
  X'0000803F00000000000000000000000000000000000000000000000000000000');
SQL
then
  die 'scratch brain fixture seed failed'
fi

# Smoke: the real gate opens under the stub and returns exactly one entry.
# Same sanitized env as the ingest: never the live brain.
"${CT_E2E_ENV[@]}" \
  "$CT" wisdom match --json --max 1 -- pnpm test >"$OUT/smoke.json" 2>"$OUT/smoke.err" \
  || die "smoke match failed: $(cat "$OUT/smoke.err")"
check '1 brain: config, areas file (nested/ only), ingest + fixture facts (area, 12 repo, org, foreign); the real gate opens' \
  jq -e '.entries | length == 1' "$OUT/smoke.json"
check '1 fixture count: exactly 15 wisdom facts seeded (1 area + 12 repo + org + foreign)' \
  fixture_count "$BRAIN/brain.db" llm_wiki_entries 15
check '1 fixture count: exactly 3 entities seeded (hub-demo, org-demo, hub-other)' \
  fixture_count "$BRAIN/brain.db" curated_entities 3

# --------------------------------------------------------------------------
# Scenario 2: the tap — a transparent `ct` first on PATH (deepseek e2e model)
# that records ARGV, its own PWD, RC and CT's stdout for every wisdom match.
# --------------------------------------------------------------------------
section 'scenario 2: the tap (records argv, PWD, rc, stdout)'
TAP="$OUT/tap.log"
: >"$TAP"
mkdir -p "$HOME_S/ct-tap"
# The tap script is generated with printf %q so any ct path or tap path
# (even one containing single quotes) is safely quoted inside it.
{
  printf '#!/usr/bin/env bash\n'
  printf '# e2e tap: exec the real ct; record wisdom-match traffic only. Never alters it.\n'
  printf 'CT=%q\n' "$CT"
  printf 'TAP=%q\n' "$TAP"
  cat <<'EOF'
if [ "$1" = wisdom ] && [ "$2" = match ] && [ "${3:-}" != --help ]; then
  o=$(mktemp); e=$(mktemp)
  "$CT" "$@" >"$o" 2>"$e"; rc=$?
  { printf 'ARGV'; for a in "$@"; do printf '\t%s' "$a"; done; printf '\n'
    printf 'PWD\t%s\n' "$PWD"
    printf 'RC\t%s\n' "$rc"
    printf 'OUT\t%s\n' "$(jq -c . "$o" 2>/dev/null || cat "$o")"; } >>"$TAP"
  cat "$o"; cat "$e" >&2; rm -f "$o" "$e"; exit "$rc"
fi
exec "$CT" "$@"
EOF
} >"$HOME_S/ct-tap/ct"
chmod +x "$HOME_S/ct-tap/ct"
TAPPATH="$HOME_S/ct-tap:$PATH"
echo "tap installed in front of $CT"

# --------------------------------------------------------------------------
# The hook driver: synthetic CC payloads on stdin. The hook process always
# starts from $WORK (not the checkout), in a minimal, sanitized environment —
# the ambient host env (CT_WISDOM_VERBOSE*) never leaks in; verbose is ON
# deliberately, to feed the scenario-7 leak check.
# --------------------------------------------------------------------------
HOOK_ENV=(env -i PATH="$TAPPATH" HOME="$HOME_S" TMPDIR="$WORK" USER="e2e"
  CURATED_BRAIN_DIR="$BRAIN" CURATED_EMBED_STUB=constant8
  CLAUDE_PLUGIN_DATA="$DATA" CT_WISDOM_VERBOSE=1)

payload() { # payload <tag> <script> <json>
  local tag="$1" script="$2" json="$3"
  (cd "$WORK" && "${HOOK_ENV[@]}" python3 "$script" \
    >"$OUT/$tag.out" 2>"$OUT/$tag.err" <<<"$json")
}

session() { # session <tag> <sid> <cwd> — the REAL SessionStart entry
  # (hooks/session-start.py) creates the ON store; ct_wisdom_cc.py itself
  # does not dispatch SessionStart (it is only the library).
  local json
  json="$(jq -nc --arg sid "$2" --arg cwd "$3" \
    '{hook_event_name: "SessionStart", session_id: $sid, source: "startup", cwd: $cwd}')"
  payload "$1" "$SESSION_HOOK" "$json"
}

executed() { # executed <tag> <sid> <uid> <tool> <json-args> — PostToolUse D3 record.
  local json
  json="$(jq -nc --arg sid "$2" --arg uid "$3" --arg tool "$4" --argjson args "$5" \
    '{hook_event_name: "PostToolUse", session_id: $sid, tool_use_id: $uid,
      tool_name: $tool, tool_input: $args, tool_response: "ok"}')"
  payload "$1" "$HOOK" "$json"
}

batch() { # batch <tag> <sid> <cwd> <uid> <tool> <json-args> — PostToolBatch delivery.
  local json
  json="$(jq -nc --arg sid "$2" --arg cwd "$3" --arg uid "$4" --arg tool "$5" \
    --argjson args "$6" \
    '{hook_event_name: "PostToolBatch", session_id: $sid, cwd: $cwd,
      tool_calls: [{tool_name: $tool, tool_use_id: $uid, tool_input: $args,
                    tool_response: "ok"}]}')"
  payload "$1" "$HOOK" "$json"
}

delivered() { # delivered <tag>: the directive carries an activity block with a fact marker.
  grep -q 'ct-fact:' "$OUT/$1.out" 2>/dev/null
}

tap_last_out() { awk -F'\t' '/^OUT\t/{last=$0} END{sub(/^OUT\t/, "", last); print last}' "$TAP"; }
tap_has_argv() { grep -qF -- "$1" "$TAP"; }
tap_last_pwd() { awk -F'\t' '/^PWD\t/{p=$NF} END{print p}' "$TAP"; }

# --------------------------------------------------------------------------
# Scenario 3: scoped read — session cwd IS the checkout.
# --------------------------------------------------------------------------
section 'scenario 3: scoped read (session cwd = the checkout)'
: >"$TAP" # per-scenario tap: argv checks see only THIS scenario's records
printf 'notes\n' >"$CHECKOUT/docs/notes.md"
SID_ROOT="scoped-root-$$"
session s3-boot "$SID_ROOT" "$CHECKOUT"
sessions_dir="$DATA/wisdom/sessions"
check '3 a session store exists under the scratch data dir (SessionStart ran)' \
  test -n "$(ls "$sessions_dir" 2>/dev/null)"
executed s3-exec "$SID_ROOT" uid-scoped Read \
  "{\"file_path\": \"$CHECKOUT/docs/notes.md\"}"
batch s3-batch "$SID_ROOT" "$CHECKOUT" uid-scoped Read \
  "{\"file_path\": \"$CHECKOUT/docs/notes.md\"}"
check '3 an activity block was delivered (ct-fact marker in the directive)' \
  delivered s3-batch
check '3 CT received --path=<relative target> (never the absolute checkout path)' \
  tap_has_argv '--path=docs/notes.md'
check '3 the tap recorded its own cwd as the checkout root (the child ran there)' \
  test "$(tap_last_pwd)" = "$CHECKOUT"
tap_last_out >"$OUT/s3-ct.json"
check '3 every raw entries item carries band ∈ {area, repo, org}' \
  jq -e '(.entries | length) >= 1
         and ([.entries[].band] | all(. == "area" or . == "repo" or . == "org"))' \
    "$OUT/s3-ct.json"

# --------------------------------------------------------------------------
# Scenario 4: unscoped control — separate session, outside folder, its own
# marker, same file name. UNSCOPED fence: no band anywhere in entries.
# --------------------------------------------------------------------------
section 'scenario 4: unscoped control (outside folder, same file name)'
: >"$TAP" # per-scenario tap
printf 'notes\n' >"$OUTSIDE/notes.md"
SID_OUT="outside-$$"
session s4-boot "$SID_OUT" "$OUTSIDE"
executed s4-exec "$SID_OUT" uid-outside Read "{\"file_path\": \"$OUTSIDE/notes.md\"}"
batch s4-batch "$SID_OUT" "$OUTSIDE" uid-outside Read \
  "{\"file_path\": \"$OUTSIDE/notes.md\"}"
check '4 an activity block was delivered (the gate still works unscoped)' \
  delivered s4-batch
tap_last_out >"$OUT/s4-ct.json"
check '4 no entries item has a band (the UNSCOPED fence held)' \
  jq -e '(.entries | length) >= 1 and ([.entries[].band] | all(. == null))' \
    "$OUT/s4-ct.json"
check '4 the unscoped call sent the bare relative target' \
  tap_has_argv '--path=notes.md'

# --------------------------------------------------------------------------
# Scenario 5: nested session — a file under nested/ (the only configured
# area) delivers an area-band entry.
# --------------------------------------------------------------------------
section 'scenario 5: nested session (band == area)'
: >"$TAP" # per-scenario tap
printf 'notes\n' >"$CHECKOUT/nested/notes.md"
SID_NESTED="nested-$$"
session s5-boot "$SID_NESTED" "$CHECKOUT"
executed s5-exec "$SID_NESTED" uid-nested Read \
  "{\"file_path\": \"$CHECKOUT/nested/notes.md\"}"
batch s5-batch "$SID_NESTED" "$CHECKOUT" uid-nested Read \
  "{\"file_path\": \"$CHECKOUT/nested/notes.md\"}"
check '5 an activity block was delivered' delivered s5-batch
tap_last_out >"$OUT/s5-ct.json"
check '5 the delivered entry has band == "area"' \
  jq -e '.entries[0].band == "area"' "$OUT/s5-ct.json"
check '5 the DELIVERED block pins the area fact: ct-fact:a-area-fact inside additionalContext' \
  delivered_marker "$OUT/s5-batch.out"
check '5 CT received the nested relative target' \
  tap_has_argv '--path=nested/notes.md'

# --------------------------------------------------------------------------
# Scenario 6: shell command — --command= runs at $HOME.
# --------------------------------------------------------------------------
section 'scenario 6: shell command (--command= at scratch HOME)'
: >"$TAP" # per-scenario tap
SID_SHELL="shell-$$"
session s6-boot "$SID_SHELL" "$CHECKOUT"
executed s6-exec "$SID_SHELL" uid-shell Bash '{"command": "pnpm test"}'
batch s6-batch "$SID_SHELL" "$CHECKOUT" uid-shell Bash '{"command": "pnpm test"}'
check '6 an activity block was delivered' delivered s6-batch
check '6 CT received --command=pnpm test' \
  tap_has_argv '--command=pnpm test'
check '6 the tap recorded its own cwd as the scratch HOME (the child ran at home)' \
  test "$(tap_last_pwd)" = "$HOME_S"

# --------------------------------------------------------------------------
# Scenario 7: leak check — the checkout path in NO log the hook writes.
# --------------------------------------------------------------------------
section 'scenario 7: leak check (checkout path in no verbose/debug record)'
# EVERY captured stdout/stderr stream the hook produced — including the
# per-scenario *.out files where CT_WISDOM_VERBOSE notices land in the
# top-level systemMessage (s*-exec.out, s*-batch.out, s*-boot.out) — plus
# every store/cache file under the plugin data dir. (The tap log is the
# harness's own evidence file, not a hook log; it records only relative
# targets and the tap's cwd.)
shopt -s nullglob
outs=("$OUT"/s[0-9]*.out)
errs=("$OUT"/s[0-9]*.err)
shopt -u nullglob
streams=()
[ "${#outs[@]}" -gt 0 ] && streams+=("${outs[@]}")
[ "${#errs[@]}" -gt 0 ] && streams+=("${errs[@]}")
if [ "${#streams[@]}" -eq 0 ]; then
  echo "FAIL  7 no captured hook stdout/stderr in $OUT; cannot prove the privacy rule"
  fails=$((fails + 1))
else
  echo "      7 leak grep over ${#outs[@]} .out files, ${#errs[@]} .err files and $DATA"
  grep -R -F "$CHECKOUT" "$DATA" "${streams[@]}" \
    2>"$OUT/leak-grep.err" >"$OUT/leak-hits.txt"
  rc=$? # rc 1 = no hit (pass); rc >= 2 = grep error (missing dir, unreadable file) — FAIL, do not treat as "no leak"
  if [ "$rc" -ge 2 ]; then
    echo "FAIL  7 leak grep errored (rc=$rc); cannot prove the privacy rule:"
    sed 's/^/      /' "$OUT/leak-grep.err" | head -5
    # rc 2 can hide a real hit: GNU grep returns 2 on any error, even
    # when it also matched. So show the hits too.
    if [ -s "$OUT/leak-hits.txt" ]; then
      echo "      … and grep also matched (a leak):"
      sed 's/^/      /' "$OUT/leak-hits.txt" | head -5
    fi
    fails=$((fails + 1))
  elif [ -s "$OUT/leak-hits.txt" ]; then
    echo "FAIL  7 the checkout path leaked into a hook stdout/stderr stream, log or store:"
    sed 's/^/      /' "$OUT/leak-hits.txt" | head -5
    fails=$((fails + 1))
  else
    echo "ok    7 no verbose record, stdout/stderr stream, debug log, store or ct.json names the checkout path"
  fi
fi

echo
echo "scenarios: 7  failures: $fails"
if [ "$fails" -eq 0 ]; then
  KEEP_WORK=0 # the only path that clears the keep-on-failure default
  rm -rf "$WORK"
  echo "RESULT PASS"
else
  KEEP_WORK=1
  exit 1
fi
