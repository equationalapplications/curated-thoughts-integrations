# Implementation plan: #134 — installer shipped-set prune + doctor install-drift check

Lane: kanban `t_f278b019` · PR #138 · branch `spec/134-installer-prune`
Spec: docs/superpowers/specs/2026-12-08-134-installer-prune-design.md
(Reviewed — conditional approve Kurt 2026-12-08 msg 1579706932321591357,
three pins folded at 27f98b9)
Method: RED-first per task where behavior changes; every task ends with its
gate command run for real and its output read. **Merge held for Kurt.**

## Step 0 — re-verify base (before Task 1)

- `git fetch origin && git rebase origin/main` on the lane branch; confirm
  base is still e3823cf or rebase cleanly onto a newer main.
- Re-pin the spec's origin/main claims (all verified at lane open, e3823cf):
  merge-copy + four prunes at install.sh `install_plugin_files` (~140-181);
  `CACHE_DIR_NAMES`/`CACHE_SUFFIXES` + `_selected_files` at
  tools/ct_ci_package.py:53-76; REGIONED allowlist at
  tests/tools/test_shared_script_parity.py:87-90; hermes EXPECTED_CHECKS
  tuple (12 names) at integrations/hermes/tests/test_ct_doctor.py:93;
  `check_registry_liveness` plugin-dir resolution at ct_doctor.py:1361-1365.
  If any moved, amend the spec commit and note it on the PR before
  implementing.
- Resolution ground truth for owner pin 3: `registry-liveness` uses
  `installed = home/plugins/PLUGIN_NAME; pdir = installed if installed.is_dir()
  else Path(__file__).resolve().parents[1]` — the `Path(__file__)` FALLBACK
  is deliberate there (it must assess the running code). `install-drift`
  must NOT take that fallback: resolve `home/plugins/PLUGIN_NAME` and no-op
  PASS with a note when it does not exist.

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
6. Exit contract (item 13): full `check` run with only this check warning
   exits 2; clean run exits 0; `--json` lists the check with WARN and no
   file contents in any output.

Gate: `python3 -m pytest integrations/hermes/tests/test_ct_doctor_install_drift.py`
must FAIL (check missing) — capture the red output.

## Task 2 — GREEN: hermes `install-drift` check + wiring

In `integrations/hermes/scripts/ct_doctor.py`:

- New region `install-drift` (markers at the same relative position as
  `registry-liveness-run`, directly after it) containing
  `check_install_drift(env=None, plugin_dir=None)` and its run line
  `results.append(check_install_drift(env=merged))`. All logic INSIDE the
  region (hermes-only check; sibling ports stay empty). Resolution per
  Step 0 ground truth: `home/plugins/PLUGIN_NAME`, existence-filtered,
  NO `__file__` fallback.
- Manifest parse: first line must match `# cti-shipped-manifest` (else treat
  as missing → the pre-manifest WARN); remaining non-empty lines are
  relative paths, one per line, compared as a set against the walked tree.
- On-disk walk excludes ONLY: `files.manifest` itself (pin 2a),
  `__pycache__/` dirs and `*.pyc`/`*.pyo` files (pin 2b). Everything else
  extra → WARN; everything listed-but-absent → WARN. Paths in output are
  plugin-relative; contents never printed.
- `"install-drift"` appended to hermes `EXPECTED_CHECKS` (12 → 13, last).

Gate: Task 1 tests GREEN; hermes full suite
`python3 -m unittest discover -s tests` (from integrations/hermes) green.

## Task 3 — Python mirrors + parity (claude-code, docker-agent)

- Add the SAME `# >>> harness-specific: install-drift` / `# <<<` markers at
  the same relative positions (directly after each port's
  `registry-liveness-run` region) in BOTH sibling `ct_doctor.py` copies,
  with EMPTY bodies. Byte-identical region markers across all three ports.
- `tests/tools/test_shared_script_parity.py`: add `"install-drift"` to the
  `REGIONED` allowlist for `ct_doctor.py` (spec item 16).
- claude-code EXPECTED_CHECKS tuple unchanged; docker-agent's count
  assertion re-run and kept true (its own assertion form — locate it during
  this task and pin the finding in the PR description).

Gates: `python3 -m pytest tests/tools/test_shared_script_parity.py` green;
`python3 -m unittest discover -s tests` for claude-code and docker-agent
green.

## Task 4 — RED: bash installer prune tests (hermes port)

Add `integrations/hermes/tests/test_install_prune.sh` (PASS/FAIL harness in
the `test_install_collision_check.sh` style; every case runs the real
`install.sh` in a sandbox fake `HERMES_HOME`; spec items 1-7):

1. Drifted-destination upgrade (item 1): DEST pre-seeded with
   `skills/x/references/old.md`, `scripts/ct_wisdom_dev.py`,
   `ct_wisdom.py.bak-20261018`, `scripts/removed_check.py` → after install
   none exist, empty parents removed, all shipped files present.
2. Clone-install junk (item 2): `git init` source clone with tracked files
   + `.ruff_cache/`, `__pycache__/`, `*.pyc`, gitignored scratch → none land
   in DEST; tracked files all land.
3. Tarball-style source (item 3): plain directory source, no `.git`, no
   caches → everything lands, nothing pruned.
4. Tracked-but-modified (item 4): locally modified tracked file → DEST copy
   matches the working-tree bytes.
5. Manifest shape (item 5): sorted, LF, header
   `# cti-shipped-manifest <version from plugin.yaml>`, lists exactly the
   post-prune tree (cache names excluded).
6. Existence filter (item 6 / owner pin 1b): tracked file deleted from the
   working tree without `git rm` → absent from DEST AND from
   files.manifest.
7. Byte-identity + symlink (item 7): sha256 manifest of everything in the
   fake HERMES_HOME OUTSIDE DEST_DIR identical before/after; a symlink
   inside DEST pointing outside is unlinked with its target untouched.

Gate: the script must FAIL pre-implementation (no prune logic) — capture
the red output.

## Task 5 — GREEN: installer shipped-set prune + manifest

In `integrations/hermes/scripts/install.sh` `install_plugin_files`, after
the existing prunes:

- Derive `S`: `git -C "$SCRIPT_SRC" rev-parse --is-inside-work-tree` →
  `git ls-files -z` piped through an existence test (`[ -f ]`) into a
  NUL-safe list (spec pin 1b); else walk with `find` minus the closed cache
  names (`__pycache__ .ruff_cache .pytest_cache .mypy_cache *.pyc *.pyo`)
  and `.git`; on git failure fall back to the walk with a `say` note.
- Prune with a NUL-safe loop: for every file under DEST_DIR not in `S` →
  `rm -f`; then remove now-empty directories (deepest-first), never
  traversing symlinks (`find -type l -delete` on DEST-scope symlinks first,
  never following them). Never touch anything outside DEST_DIR.
- Write `DEST_DIR/files.manifest` (sorted, LF,
  `# cti-shipped-manifest <version>` header from plugin.yaml via the
  existing sed/awk parsing used for `version_mirror`).
- Keep the #136 reload + verify block untouched (it already runs after).

Gate: Task 4 suite GREEN; re-run `test_install_collision_check.sh` +
`test_install_upgrade_hint.sh` + `test_install.py` — all still green (the
prune must not disturb the collision scan or upgrade hint behavior).

## Task 6 — shipped-set equivalence test (owner pin 1a)

Add `tests/tools/test_shipped_set_equivalence.py` (spec item 15): import
`ct_ci_package._selected_files` against a pristine `integrations/hermes`
directory, run the same derivation the installer performs (subprocess
`git ls-files` + existence filter + cache filter), assert set equality.
Include the deleted-working-tree-file case in the equivalence test too.

Gate: green on this machine (a real git checkout). Note in the PR: CI runs
from a git checkout, so the test exercises the same path.

## Task 7 — versions, changelogs, generated artifacts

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
  run the installer (tarball from the tagged release or checkout source,
  checkout preferred: also exercises the git path) → stale files pruned /
  manifest recorded; doctor again → 13 PASS, exit 0. Confirm doctor output
  contains no file contents and the prune touched nothing outside the
  plugin dir (spot-check `~/.hermes/config.yaml` mtime + skill settings).
- Push; CI green on the PR (CI-exact serial expectations per lane-start).
- **STOP: merge held for Kurt's word regardless of green CI.**

## Risks / watch-items

- `cp -R` + `find -mindepth` interactions on macOS vs GNU find (bash test
  matrix runs on Linux in CI; installer is POSIX-ish — avoid GNU-only flags;
  the collision-check harness already deals with this).
- NUL-safety: plugin file names could contain spaces/newlines in theory —
  use `-z`/`-print0`/`-d ''` consistently in both derivation and prune.
- The prune runs BEFORE files.manifest exists in the flow — order: derive S
  → prune → write manifest (manifest never self-prunes on first install;
  on re-install the OLD manifest is a DEST file not in S... it IS in the
  old manifest's own listing — handle: exclude `files.manifest` from the
  prune target set explicitly, then overwrite it).
- Doctor's `EXPECTED_CHECKS` pins may also live in ci.yml or docs prose —
  full sweep before adding the name (lane-start checklist).
- hermes_time mixed-modules error on subagent spawns (from the 132/133
  handoff): if a spawned child trips on it, verify `hermes update` is not
  mid-flight; fall back to inline execution and report the incident.
