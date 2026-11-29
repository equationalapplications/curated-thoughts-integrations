# Claude Code scoping e2e — `scoping.sh`

An opt-in, controller-run (NOT in CI) end-to-end harness for the CC
autonomous-work wisdom lane's **opt-in scoping** behavior: the real hook
(`hooks/ct_wisdom_cc.py`) driven by synthetic PostToolBatch payloads against a
real `ct wisdom match --path=` / `--command=`.

## Run it

```bash
# Gate 1 — the SKIP gate (nothing runs, exit 0):
bash integrations/claude-code/tests/e2e/scoping.sh

# Policy gate:
shellcheck integrations/claude-code/tests/e2e/scoping.sh

# The real run — CT_E2E_REAL_CT must be an ABSOLUTE path to a `ct` built from
# CT main that advertises the target flags (`ct wisdom match --help` shows
# --path/--command/--pattern):
CT_E2E_REAL_CT=/path/to/curated-thoughts/target/release/ct \
  bash integrations/claude-code/tests/e2e/scoping.sh
```

Exit 0 = all seven scenarios passed.

## What it isolates

Everything runs under `mktemp -d` with a **scratch HOME**, a scratch
`CURATED_BRAIN_DIR` and `CURATED_EMBED_STUB=constant8` — the live brain is
never touched. The hook runs in a minimal sanitized environment
(`env -i`; ambient `CT_WISDOM_VERBOSE*` never leaks in; verbose is switched on
by the harness itself only to feed the leak check), and the hook process is
always started from a cwd that is NOT the checkout.

## The seven scenarios

1. **Brain setup** — scratch brain with one configured checkout
   (`wisdom.areas_paths`; the area covers only `nested/`), an org hub, repo
   facts, an area fact and a foreign-hub fact. The schema comes from CT's own
   `ct ingest`; the fixture rows mirror CT's own Rust fixture
   (`tools/tests/common/mod.rs`, `with_scoped_brain`) and are seeded with
   sqlite3 into the scratch brain ONLY.
2. **Tap** — a transparent `ct` first on PATH (modelled on
   `integrations/deepseek/tests/e2e/e2e.sh`) records every `ct wisdom match`
   argv, its own PWD, rc and CT's stdout. It never alters a result.
3. **Scoped read** — a session whose cwd is the checkout reads a file in the
   checkout: CT receives `--path=<relative target>`, the child runs at the
   checkout root, and every raw `entries` item carries `band` ∈ {area, repo,
   org}.
4. **Unscoped control** — a separate session in an outside folder (own
   project marker, own store) reads the same file name: no `entries` item has
   a band (the UNSCOPED fence).
5. **Nested session** — reading a file under `nested/` (the only configured
   area) delivers an entry with `band == "area"`.
6. **Shell command** — `--command=pnpm test`: the child always runs at
   `$HOME` (the tap's recorded PWD proves it).
7. **Leak check** — no verbose record, captured stdout/stderr stream (every
   `s*.out` / `s*.err` file, where verbose notices land), session store or
   `ct.json` ever names the checkout path: the lane's core privacy rule,
   proven e2e.

## Notes

- Requires on PATH: `bash`, `python3`, `jq`, `sqlite3` (for the scratch-brain
  fixture seed), and the `ct` binary pointed at by `CT_E2E_REAL_CT`.
- Intermediate artifacts (tap log, CT stdout per scenario, hook stdout/stderr,
  verbose JSONL) live under the harness's temp dir. Each failed check prints
  its captured output inline before the failure is recorded, and on a failing
  run (or failed setup) the temp dir is KEPT — its path is printed so the
  operator can inspect the tap log, CT JSON and hook stderr; only a fully
  passing run removes it.
- If a scenario fails, the harness exits 1, names the failing check, prints
  the captured evidence and keeps the workdir (path printed) — for a hook or
  script bug, STOP and report with the printed evidence; do not fix
  shared scripts/hooks in a task that only owns this harness.
