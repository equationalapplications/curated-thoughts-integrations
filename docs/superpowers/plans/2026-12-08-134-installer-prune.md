# Implementation plan: #134 — installer shipped-set prune + doctor install-drift check

Lane: kanban `t_f278b019` · PR #138 · branch `spec/134-installer-prune`
Spec: docs/superpowers/specs/2026-12-08-134-installer-prune-design.md
(Reviewed — conditional approve Kurt 2026-12-08 msg 1579706932321591357,
three pins folded at 27f98b9; T3 Opus plan review r1 folded — verdict
REQUEST CHANGES, 1 BLOCKER / 4 MAJOR / 5 MINOR, $0.88, session
d79572e6-8029-41ac-9bc1-65122d9c376a; amendment log in the spec)
Method: RED-first per task where behavior changes; every task ends with its
gate command run for real and its output read. **Merge held for Kurt.**

## Step 0 — re-verify base (before Task 1)

- `git fetch origin && git rebase origin/main` on the lane branch; confirm
  base is still e3823cf or rebase cleanly onto a newer main.
- Line pins (r1 m4-corrected): merge-copy + four prunes at install.sh
  `install_plugin_files` (~140-181); `CACHE_DIR_NAMES`/`CACHE_SUFFIXES` at
  tools/ct_ci_package.py:50-51 and `_selected_files` at :60-77; REGIONED
  allowlist at tests/tools/test_shared_script_parity.py:87-90 (region ORDER
  asserted at :213-221 — a new region name goes LAST in the tuple); hermes
  EXPECTED_CHECKS tuple (12 names) at integrations/hermes/tests/
  test_ct_doctor.py:93; `check_registry_liveness` def at ct_doctor.py:1354
  INSIDE the `registration-check` region (1077-1832); its plugin-dir
  resolution with the `Path(__file__)` fallback at ct_doctor.py:1363-1368;
  its run line inside `run_checks()` at ct_doctor.py:2199-2201. If any
  moved, amend the spec commit and note it on the PR before implementing.
- Resolution ground truth for owner pin 3: `registry-liveness` uses
  `installed = home/plugins/PLUGIN_NAME; pdir = installed if installed.is_dir()
  else Path(__file__).resolve().parents[1]` — the `Path(__file__)` FALLBACK
  is deliberate there (it must assess the running code). `install-drift`
  must NOT take that fallback: resolve `home/plugins/PLUGIN_NAME` and no-op
  PASS with a note when it does not exist.
- Region placement ground truth (r1 M1): a region placed after
  `registry-liveness-run` is INSIDE `run_checks()`'s body — it can hold only
  the run line. The function DEF must live inside the existing hermes-only
  `registration-check` region (where the registry-liveness precedent's def
  already lives). Two regions total: def in `registration-check` (existing),
  run line in new `install-drift`. OPEN OWNER QUESTION: run line inside the
  existing `registry-liveness-run` region instead → no REGIONED change, no
  sibling edits, no carrier bumps, Tasks 3 + 7 shrink. Default until ruled:
  two-region shape as spec'd.

## Task 1 — RED: doctor tests for `install-drift` (hermes port)

Add `integrations/hermes/tests/test_ct_doctor_install_drift.py` (spec test
items 8-13), building a fake `HERMES_HOME` with
`plugins/curated-thoughts/{plugin.yaml,skills/...,scripts/...}` fixtures:

1. Manifest missing (installed dir present, no files.manifest) → check
   result WARN, hint names re-running install.sh (item 8).
2. Extra file on disk → WARN naming the plugin-relative path; manifest file
   missing from disk → WARN; clean tree (tree == manifest) → PASS (item 9).
3. Bytecode-only ignore (pin 2b): `__pycache__/x.pyc` on disk → no WARN;
   `.ruff_cache/` or `.pytest_cache/` in DEST → WARN as extra-file drift.
4. Manifest self-exclusion (pin 2a): `files.manifest` present on disk but
   not listed inside itself → never reported as an extra file.
5. Plugin-dir resolution (pin 3): env `HERMES_HOME` pointed at the fake
   home while the test process runs from the repo checkout → the check
   inspects `$HERMES_HOME/plugins/curated-thoughts`, never
   `Path(__file__).parents[1]` (assert via a marker file planted only in the
   installed dir). Uninstalled machine (no plugin dir) → PASS note, no WARN,
   no FAIL.
6. Exit contract (item 13, r1 m5-narrowed): unit-test `exit_code_for`
   semantics (WARN + 0 FAIL → 2, clean → 0) plus a `run_checks` stub —
   NOT a full `check` run; `--json` lists the check with WARN and no file
   contents in any output.

Gate: `python3 -m pytest integrations/hermes/tests/test_ct_doctor_install_drift.py`
must FAIL (check missing) — capture the red output.

## Task 2 — GREEN: hermes `install-drift` check + wiring

In `integrations/hermes/scripts/ct_doctor.py`:

- `check_install_drift(env=None, plugin_dir=None)` DEF goes inside the
  existing `registration-check` region (module-level once regions are
  normalized — Task 1's tests import it directly), near the
  `check_registry_liveness` def it mirrors (r1 M1).
- Run line `results.append(check_install_drift(env=merged))` goes in a NEW
  region `install-drift` placed directly after `registry-liveness-run`
  inside `run_checks()` (two-region shape; if the owner rules for the
  single-existing-region option, the run line goes inside
  `registry-liveness-run` and Task 3 + the Task 7 carrier bumps are
  dropped).
- Resolution per Step 0: `home/plugins/PLUGIN_NAME` (via
  `_resolved_home(env HERMES_HOME)`), existence-checked, NO `__file__`
  fallback; missing dir → PASS note, no WARN/FAIL.
- Manifest parse: first line must match `# cti-shipped-manifest` (else
  treat as missing → the pre-manifest WARN); remaining non-empty lines are
  relative paths compared as a set against the walked tree.
- On-disk walk excludes ONLY: `files.manifest` itself (pin 2a),
  `__pycache__/` dirs and `*.pyc`/`*.pyo` files (pin 2b). Everything else
  extra → WARN; everything listed-but-absent → WARN. Paths in output are
  plugin-relative; contents never printed.
- `"install-drift"` appended to hermes `EXPECTED_CHECKS` (12 → 13, last).

Gate: Task 1 tests GREEN; hermes full suite
`python3 -m unittest discover -s tests` (from integrations/hermes) green.

## Task 3 — Python mirrors + parity (claude-code, docker-agent)

(Dropped entirely if the owner rules for the single-region option.)

- Add the SAME `# >>> harness-specific: install-drift` / `# <<<` markers at
  the same relative positions (directly after each port's
  `registry-liveness-run` region) in BOTH sibling `ct_doctor.py` copies,
  with EMPTY bodies. Byte-identical region markers across all three ports.
- `tests/tools/test_shared_script_parity.py`: add `"install-drift"` to the
  `REGIONED` allowlist for `ct_doctor.py`, LAST in the tuple (order is
  asserted at :213-221).
- claude-code EXPECTED_CHECKS tuple unchanged; docker-agent's count
  assertion re-run and kept true (locate its assertion form during this
  task and pin the finding in the PR description).

Gates: `python3 -m pytest tests/tools/test_shared_script_parity.py` green;
`python3 -m unittest discover -s tests` for claude-code and docker-agent
green.

## Task 4 — RED: bash installer prune tests (hermes port)

Add `integrations/hermes/tests/test_install_prune.sh` (PASS/FAIL harness in
the `test_install_collision_check.sh` style; every case runs the real
`install.sh` in a sandbox fake `HERMES_HOME`; spec items 1-7, 17, 18):

1. Drifted-destination upgrade (item 1): DEST pre-seeded with
   `skills/x/references/old.md`, `scripts/ct_wisdom_dev.py`,
   `ct_wisdom.py.bak-20261018`, `scripts/removed_check.py` → after install
   none exist, empty parents removed, all shipped files present.
2. Clone-install junk (item 2): `git init` source clone with tracked files
   + `.ruff_cache/`, `__pycache__/`, `*.pyc`, gitignored scratch → none land
   in DEST; tracked files all land.
3. Tarball-style source (item 3): plain directory source, no `.git`, no
   caches → everything lands, nothing pruned.
4. Tarball nested in an UNRELATED repo (r1 B1, item 17): the same clean
   source directory placed inside an outer `git init` tree (outer repo does
   NOT track the plugin) → installer takes the walk path; every file lands;
   nothing pruned.
5. Tracked-but-modified (item 4): locally modified tracked file → DEST copy
   matches the working-tree bytes.
6. Manifest shape (item 5, r1 M4): sorted, LF, header
   `# cti-shipped-manifest <version>` with the version parsed from
   plugin.yaml by the NEW minimal parse; assert the header value; corrupt
   plugin.yaml variant → header without version, install still succeeds.
7. Existence filter (item 6 / owner pin 1b): tracked file deleted from the
   working tree without `git rm` → absent from DEST AND from
   files.manifest.
8. Symlinks at SHIPPED names (item 7, r1 M2-hardened): `DEST/skills` →
   symlink to an outside dir, `DEST/plugin.yaml` → symlink to an outside
   file → both unlinked BEFORE the copy; real shipped files/dirs installed
   in their place; the outside targets byte-identical before/after.
9. Byte-identity (item 7): sha256 manifest of everything in the fake
   HERMES_HOME OUTSIDE DEST_DIR identical before/after — the prune never
   escapes the plugin dir.
10. Git missing (r1 m2, item 18): run with a PATH lacking `git` → walk
    fallback + `say` note, install completes, no `set -e` abort.

Gate: the script must FAIL pre-implementation (no prune logic) — capture
the red output.

## Task 5 — GREEN: installer shipped-set prune + manifest

In `integrations/hermes/scripts/install.sh` `install_plugin_files`:

- BEFORE the copy (r1 M2): `find "$DEST_DIR" -type l -exec rm -f {} +`
  (generalizes the existing `hooks/` symlink guard; unlinks links only,
  never targets). Keep the existing `hooks/` block — its `warn` messaging
  is user-visible.
- Derive `S` AFTER the copy:
  - Git gate (r1 B1): `git -C "$SCRIPT_SRC" ls-files --error-unmatch
    plugin.yaml >/dev/null 2>&1` — the enclosing repo must actually TRACK
    the plugin (never gate on `rev-parse --is-inside-work-tree` alone: it
    succeeds under ANY enclosing repo and an empty `S` would wipe the
    plugin). Every git invocation carries explicit `|| fallback` handling
    so `set -euo pipefail` (install.sh:26) never aborts on a missing or
    broken git (r1 m2).
  - Git leg: `git -C "$SCRIPT_SRC" ls-files -z` → NUL-safe existence filter
    (`[ -f ]` per path) — tarball set, excludes all gitignored junk.
  - Walk leg (no-git / fallback): `find` walk minus the closed cache list
    (`__pycache__ .ruff_cache .pytest_cache .mypy_cache *.pyc *.pyo`) and
    `.git`, with a one-line `say` note when reached via fallback.
  - Portability (r1 m1): the matrix includes `macos-latest` (bash 3.2 — no
    `declare -A`, no `mapfile`; `comm -z` is GNU-only). Set operations use
    sorted NUL lists + `sort -z` + a `while IFS= read -r -d ''` merge, or
    delegation to `python3 -I` (install.sh already probes python3) — pick
    ONE, pin the choice here, and note it in the PR.
- Empty-`S` hard guard (r1 B1): if `S` is empty or lacks `plugin.yaml` →
  skip the prune with a `warn`, proceed to the manifest write.
- Prune (NUL-safe loop): every file under DEST_DIR not in `S` → `rm -f`;
  then remove now-empty directories deepest-first; never traverse a
  symlink. `files.manifest` EXCLUDED from prune targets (r1 m3) — the old
  manifest is untracked (never in `S`) and must survive to be overwritten,
  not deleted-then-failed.
- Write `DEST_DIR/files.manifest` via temp file + `mv` (atomic, r1 m3):
  sorted, LF, header `# cti-shipped-manifest <version>` where the version
  comes from a NEW minimal parse of the copied plugin.yaml (r1 M4 —
  install.sh has NO version parsing today; `version_mirror` is CI tooling):
  `awk -F': *' '/^version:/{print $2; exit}'`, quotes stripped; version
  omitted from the header on parse failure.
- Keep the #136 reload + verify block untouched (it already runs after).

Gate: Task 4 suite GREEN; re-run `test_install_collision_check.sh` +
`test_install_upgrade_hint.sh` + `test_install.py` — all still green (the
prune must not disturb the collision scan or upgrade hint behavior).

## Task 6 — shipped-set equivalence test (owner pin 1a, r1 M3 shape)

Add `tests/tools/test_shipped_set_equivalence.py` (spec item 15): build a
pristine tree with `git archive HEAD integrations/hermes | tar -x -C tmp`
(no `.git` → exercises the walk path), expected =
`ct_ci_package._selected_files(tmp, package)` with `package` loaded via
`ct_ci_manifest` (`tools/` on `sys.path`, precedent test_ct_ci_discover.py),
ACTUAL = the `files.manifest` body produced by running the REAL `install.sh`
against that source with a fake `HERMES_HOME` — assert exact set equality.
The installer is the thing under test; no Python re-implementation of its
logic. (Deleted-working-tree-file and other git-leg cases live in the
Task 4 bash suite against synthetic temp repos.)

Gate: green on this machine (a real git checkout). Note in the PR: CI runs
from a git checkout, so `git archive HEAD` matches the packaged content.

## Task 7 — versions, changelogs, generated artifacts

(If the owner rules for the single-region option, claude-code and
docker-agent are NOT touched in this lane at all and this task shrinks to
hermes only.)

- hermes: `integration.yaml` + `plugin.yaml` 0.15.0 → 0.16.0; CHANGELOG new
  `## 0.16.0 — 2026-12-08` section (installer shipped-set prune +
  files.manifest; doctor `install-drift` WARN-only check; bytecode-only
  ignore; HERMES_HOME resolution), below the intro, above `## 0.15.0`.
- claude-code: 0.11.0 → 0.11.1; docker-agent: 0.5.0 → 0.5.1; both
  CHANGELOGs: "Carrier-only bump: the shared `ct_doctor.py` gained the
  Hermes install-drift check in harness-specific regions; this port's copy
  carries the empty regions (no behavior change here)" — wording mirroring
  the 0.10.1/0.4.2 precedent.
- `python3 tools/ct_ci.py readme` regenerate; `readme --check` green.

Gate: `python3 tools/ct_ci.py policy --base origin/main` green (this FAILS
before this task — capture that as the task's red state).

## Task 8 — full gates + live dogfood receipt

- Full scoped suites: hermes, claude-code, docker-agent unittest discovers;
  parity suite; bash installer suites (collision, upgrade-hint, prune);
  `readme --check`; `policy --base origin/main`.
- Live dogfood on THIS machine (real `~/.hermes`): run `ct_doctor.py check`
  first → capture the new `install-drift` WARN (pre-manifest install);
  run the installer (checkout source — also exercises the git gate path) →
  stale files pruned / manifest recorded; doctor again → 13 PASS, exit 0.
  Confirm doctor output contains no file contents and the prune touched
  nothing outside the plugin dir (spot-check `~/.hermes/config.yaml` mtime
  + skill settings).
- Push; CI green on the PR (CI-exact serial expectations per lane-start).
- **STOP: merge held for Kurt's word regardless of green CI.**

## Risks / watch-items

- macOS bash 3.2 (r1 m1): no `declare -A`/`mapfile`; `comm -z` GNU-only —
  the Task 5 portability pin is binding for the whole implementation.
- `set -euo pipefail` (install.sh:26): every git call in the derivation
  needs explicit fallback handling or the installer aborts instead of
  degrading (r1 m2, test case 10).
- Order sensitivity: symlink unlink → copy → derive S → prune → manifest
  write (temp + mv) → #136 reload block (r1 m3 ordering, explicit).
- Doctor's `EXPECTED_CHECKS` pins may also live in ci.yml or docs prose —
  full sweep before adding the name (lane-start checklist).
- hermes_time mixed-modules error on subagent spawns (from the 132/133
  handoff): if a spawned child trips on it, verify `hermes update` is not
  mid-flight; fall back to inline execution and report the incident.
