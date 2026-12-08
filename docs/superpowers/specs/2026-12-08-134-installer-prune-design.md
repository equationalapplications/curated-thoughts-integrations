# Design: #134 — installer shipped-set prune + doctor install-drift check

Status: Reviewed — conditional approve (Kurt 2026-12-08, msg 1579706932321591357;
three owner pins folded at 27f98b9). T3 Opus plan review r1 folded (1B/4M/5m,
$0.88, at 0272792). **Option B ruled** (Kurt 2026-12-08, msg 1579711447880044606):
run line inside the existing `registry-liveness-run` region — no REGIONED
change, no sibling-port edits, no carrier bumps; **hermes 0.16.0 only**.
Implementation in progress; merge held for owner word.
Date: 2026-12-08
Lane: kanban `t_f278b019` (board `curated-thoughts`, CTI session, thread 1576279384430481560)
Issues: closes #134
Base: origin/main @ e3823cf (post-#137). Tags cut at base: hermes-v0.15.0,
claude-code-v0.11.0, docker-agent-v0.5.0, deepseek-v0.13.0, openclaw-v0.10.0,
opencode-v0.11.0. **This PR bumps hermes ONLY (0.16.0)** — under Option B,
claude-code, docker-agent and the TS ports are byte-identical before and
after (no bumps; see "Version bumps and files").

## Problem

`integrations/hermes/scripts/install.sh` is a merge-copy
(`cp -R "${SCRIPT_SRC}/." "${DEST_DIR}/"`, install.sh install_plugin_files)
that prunes only `__pycache__`, `.git`, the stale `plugin.json`, and
`hooks/hooks.json`. Two consequences observed on a real dogfood machine that
had upgraded in place since ~0.2.x (issue #134, filed from the
cti-dogfood-install-2026-12-06 investigation):

1. **Upgrade drift.** Files no longer shipped survive every upgrade. The
   machine accumulated `skills/curated-thoughts-{ops,sidecar,usage}/references/`
   folders (an older layout), a dev script `scripts/ct_wisdom_dev.py`
   self-described as "LOCAL-ONLY … NOT part of curated-thoughts-integrations",
   and a `ct_wisdom.py.bak-20261018`. Hermes' skill loader lists
   `references/*.md` as linked files, so the upgraded machine's agent was
   served stale vendor docs the shipped release never contained.
2. **Clone installs carry gitignored files.** `cp -R` copies everything in a
   repo checkout except the two pruned names (e.g. `.ruff_cache/` landed in
   the plugin dir). The release tarball does NOT have this problem:
   `tools/ct_ci_package.py::_selected_files` filters a closed cache list
   (`__pycache__`, `.ruff_cache`, `.pytest_cache`, `.mypy_cache`, `.pyc`,
   `.pyo`) and applies the integration's `package:` include/exclude rules —
   the clone install path simply bypasses all of it.

Tutorial step 5 promises the installer is "safe to run again any time"; on
upgrades it silently accumulates drift instead.

The #136 upgrade-liveness scope addendum (stale skill REGISTRY after upgrade)
already shipped; this lane is the original merge-copy pruning scope, which
#136 explicitly left tracked here (re-open receipt: #134 comment
2026-12-06T22:32:48Z).

## Root cause with evidence

- The copy is a merge, not a mirror: `install.sh` keeps "existing extra files
  in place" by design (`say "refreshing plugin files (existing extra files
  are left in place)"`), with only the four named prunes.
- The shipped-set definition already exists in the repo — the release
  pipeline's `_selected_files` (tools/ct_ci_package.py:60-77, built on the
  `CACHE_DIR_NAMES` / `CACHE_SUFFIXES` closed lists at :50-51) — but nothing
  consumes it at install time.
- For a git checkout, the tracked-file set (`git ls-files`) is exactly what
  the hermes release tarball contains: hermes `integration.yaml` `package:`
  is `include: ["**"]` with only cache exclusions, and hermes ships no built
  gitignored artifacts (python port; the vendored `lib/ct-wisdom-core` build
  is a node-port-only step in release.yml).

## Amendment log (T3 Opus plan review r1, 2026-12-08, $0.88, verdict
## REQUEST CHANGES — 1 BLOCKER / 4 MAJOR / 5 MINOR, all verified against
## source and folded)

- **B1 (blocker):** the git-path gate below now requires the repo to
  actually TRACK the plugin (`git ls-files --error-unmatch plugin.yaml`),
  not merely be inside a work tree — `rev-parse --is-inside-work-tree`
  succeeds under ANY enclosing repo (tarball unpacked in `~/src/` of
  another repo; `$HOME` under dotfiles git), where `ls-files` returns
  nothing and an empty `S` would prune the entire freshly-copied plugin.
  Plus a hard guard: `S` empty or missing `plugin.yaml` → skip the prune,
  `warn`. Bash test case added (tarball-style source nested in an unrelated
  `git init` dir: every file must land).
- **M1:** the single-new-region placement was wrong — `registry-liveness-run`
  sits INSIDE `run_checks()` (ct_doctor.py:2199-2201), so a region placed
  after it would nest the function. Corrected: `check_install_drift` def
  goes inside the EXISTING hermes-only `registration-check` region; the run
  line goes in a NEW `install-drift` run region directly after
  `registry-liveness-run` (REGIONED tuple gains `"install-drift"` LAST —
  the parity test checks region ORDER, test_shared_script_parity.py:213-221).
  **(SUPERSEDED by Option B, ruled 2026-12-08: no new run region, no
  REGIONED change — the run line was appended inside the EXISTING
  `registry-liveness-run` region instead.)**
  Owner note: an alternative (run line inside the existing
  `registry-liveness-run` region) needs NO REGIONED change, NO sibling-port
  edits and NO carrier bumps — flagged to the owner; ruled Option B the
  same day (see the SUPERSEDED marker above).
- **M2:** symlink unlink moves BEFORE the copy — `cp -R` follows a DEST
  symlink whose name matches a shipped file/dir (`DEST/skills`,
  `DEST/plugin.yaml`) and writes through it before the prune could unlink
  it; the existing `hooks/` guard generalizes to
  `find "$DEST_DIR" -type l -exec rm -f {} +` pre-copy. Bash test now
  plants symlinks at SHIPPED names.
- **M3:** the equivalence test now drives the REAL installer: pristine tree
  built with `git archive HEAD integrations/hermes | tar -x`, expected set
  from `_selected_files(tmp, package)` (package loaded via `ct_ci_manifest`,
  `tools/` on `sys.path` per test_ct_ci_discover.py:10), actual from the
  `files.manifest` a real `install.sh` run produces — not a Python
  re-implementation of the bash logic. Git-path cases (incl. deleted
  working-tree file) live in a separate synthetic temp repo.
- **M4:** install.sh contains NO version parsing today (the plan's
  "existing sed/awk parsing" claim was wrong; `version_mirror` is CI
  tooling). Specified: minimal `awk -F': *' '/^version:/{print $2; exit}'`
  on the copied `plugin.yaml`, quotes stripped, version omitted from the
  header on parse failure.
- **m1:** matrix includes `macos-latest` (bash 3.2: no `declare -A`, no
  `mapfile`; `comm -z` is GNU-only) — the S/prune set operations are pinned
  portable: sorted NUL lists + `sort -z` + while-read merge, or delegation
  to `python3 -I` (install.sh already probes python3).
- **m2:** under `set -euo pipefail` a failing `git` in a pipeline aborts the
  installer — the git path gets explicit `|| fallback` handling; test with
  `git` absent from PATH.
- **m4:** stale line pins corrected (`CACHE_DIR_NAMES`/`CACHE_SUFFIXES` at
  ct_ci_package.py:50-51, `_selected_files` at 60-77; registry-liveness
  resolution at ct_doctor.py:1363-1368).
- **m5:** the full-run exit test narrowed to `exit_code_for` semantics plus
  a `run_checks` stub (a full `check` run would need sidecar/MCP/brain
  stubs).
- **Owner ruling — Option B (msg 1579711447880044606):** run line inside
  the existing `registry-liveness-run` region; no `REGIONED` change, no
  sibling-port edits, no carrier bumps — **hermes 0.16.0 is the only bump
  in this lane**. Plan Tasks 3 and the CC/DA parts of Task 7 dropped;
  parity suite runs as a regression guard only.

## Proposed change

### Part A — installer shipped-set prune + manifest (hermes port only)

After the merge-copy and the existing four prunes, `install_plugin_files`
gains a **mirror prune** driven by the shipped set `S`:

1. **Derive `S` from the source:**
   - **Git-path gate (B1 fix):** the git path is taken ONLY when the
     enclosing repo actually tracks the plugin:
     `git -C "$SCRIPT_SRC" ls-files --error-unmatch plugin.yaml >/dev/null
     2>&1`. (`rev-parse --is-inside-work-tree` alone succeeds under ANY
     enclosing repo — a tarball unpacked inside another repo, or `$HOME`
     under dotfiles git — where `ls-files` yields nothing and an empty `S`
     would delete the entire freshly-copied plugin.) If so:
     `S` = (`git -C "$SCRIPT_SRC" ls-files` output) ∩ (files actually
     present in `SCRIPT_SRC`) — this is the tarball set, and it excludes ALL
     gitignored junk, the exact issue-2 class.
   - Otherwise (release-tarball extract, no `.git`): `S` = recursive walk of
     `SCRIPT_SRC` minus the closed cache filter mirrored from
     `ct_ci_package.py` (`__pycache__`, `.ruff_cache`, `.pytest_cache`,
     `.mypy_cache`, `.pyc`, `.pyo`) and minus `.git`.
   - If `git` is absent or the rev-parse fails unexpectedly: fall back to the
     walk path with a one-line `say` note. The installer never hard-fails
     because drift detection degraded. The same walk fallback covers a git
     listing that comes back WITHOUT `plugin.yaml` (T4 Fable r1 MINOR 2):
     defence in depth only — the regular-file refusal and the git leg's
     `-f` filter mean this is reachable solely through a broken or faked
     git listing (test 11's empty stub). The installer announces it and
     walks, so a partial/empty set can never be recorded as a manifest.
   - **Existence filter (owner pin 1b, 2026-12-08 msg 1579706932321591357):**
     `S` = (`git ls-files` output) ∩ (files actually present in
     `SCRIPT_SRC`). `git ls-files` reads the INDEX: a working-tree `rm`
     without `git rm` still lists the file even though `cp -R` did not copy
     it — leaving it in `S` would write a phantom `files.manifest` line that
     immediately trips Part B's missing-file WARN on the very next doctor
     run. Filter to existing files so the manifest records only what the
     install actually put on disk.
   - **Equivalence guarantee (owner pin 1a):** for a pristine checkout of
     `integrations/hermes`, the `S` derivation must produce EXACTLY the same
     path set as `ct_ci_package.py::_selected_files` — clone installs and
     release-tarball installs must never disagree on `files.manifest`. Pinned
     by a test (test plan item 15).
2. **Prune:** any file or directory under `DEST_DIR` not in `S` is removed;
   directories that lose their last entry are removed too. Hard safety rules:
   - **Empty-`S` hard guard (B1):** if `S` is empty or does not contain
     `plugin.yaml`, SKIP the prune entirely with a `warn` (never delete on a
     derivation the installer cannot vouch for).
   - **No-regular-`plugin.yaml` source refusal (T4 delta r1 MINOR 1, delta
     r2 MINOR 4/5):** a source whose `SCRIPT_SRC/plugin.yaml` is missing —
     or not a regular file (e.g. a symlink, which the walk's `find -type f`
     would silently drop) — is refused BEFORE anything is touched, BELOW the
     source-directory check so "source directory not found" still wins.
     Installing such a source would leave a broken plugin (no `plugin.yaml`
     on a fresh install, a stale one on upgrade) and no honest manifest.
   - **Manifest requires a vouched set (T4 delta r1 MINOR 1):**
     `write_manifest` refuses to write when `S` lacks `plugin.yaml` — a set
     the installer cannot vouch for must never be recorded, or the doctor
     would flag every installed file as "extra" and the re-install hint
     would reproduce the same state. On an upgrade an existing manifest is
     deliberately left as-is (T4 delta r2 MINOR 4, delta r3 MINOR 5); the
     guard is reachable only if the SOURCE WALK ITSELF FAILS (a `find`
     error, or the source mutating mid-run) — the regular-file refusal
     covers every real shape — so it stands as defence in depth, covered by
     code inspection + the T4 delta review, not a bash case.
   - **Symlinked-destination logical-path check (T4 Fable r1 MINOR 1):**
     when `DEST_DIR` is a symlink, the resolved-target overlap check sees
     the link's TARGET; the LOGICAL path the new directory will occupy is
     additionally checked against the source BEFORE the link is replaced
     (`dest_virtual_overlap_check`, shared with the first-install branch),
     so a layout like `HERMES_HOME=<checkout>/.hermes` with a symlinked
     plugin dir pointing elsewhere is refused while the link still exists.
   - **Symlinks unlinked BEFORE the copy (M2):** `cp -R` follows a DEST
     symlink whose name matches a shipped file or directory (`DEST/skills`,
     `DEST/plugin.yaml`) and writes through it — generalize the existing
     `hooks/` guard: `find "$DEST_DIR" -type l -exec rm -f {} +` before
     `cp -R` (unlinks links only, never targets). The prune additionally
     never follows or traverses a symlink.
   - The prune operates ONLY inside `DEST_DIR` (plugin-owned; the existing
     prunes already establish this contract).
   - Never follow a symlink during the prune: a symlink entry inside
     `DEST_DIR` is unlinked itself, never traversed (the `hooks/` symlink
     unlink above the copy keeps this reachable).
   - `files.manifest` (below) is written after the prune and never pruned by
     the same run.
3. **Write the manifest:** `DEST_DIR/files.manifest` — sorted relative paths,
   one per line, LF endings, header line
   `# cti-shipped-manifest <version>` with `<version>` read from the copied
   `plugin.yaml` (omitted if unreadable). The manifest is plugin-owned data,
   regenerated by every install.

The post-install reload + verify block from #136 runs unchanged after the
prune, so an upgrade that removes stale skills ends with the same
"reload and prove liveness" step the stale files would otherwise poison.

### First upgrade from pre-0.16.0 (no prior manifest) — sequencing

Part A needs no prior manifest: the shipped set `S` is derived from
`SCRIPT_SRC` fresh at every install, so the FIRST 0.16.0 upgrade prunes
against `S` directly and writes the first `files.manifest` at the end. Part B
only consults the manifest, so the order that matters is installer-then-
doctor — which is already the taught order (tutorial step 5: install, then
`ct_doctor.py check`). The observable first-upgrade sequence on a drifted
machine: doctor before upgrade → new `install-drift` WARN (pre-manifest
install); run installer → stale files pruned, manifest recorded; doctor
after → PASS. The WARN is a waypoint in the taught flow, never a dead end.

### Runtime-state audit of DEST_DIR (why pruning is safe)

The prune assumes DEST_DIR holds only shipped plugin files plus bytecode
caches. Verified against origin/main e3823cf:

- `ct_doctor.py` performs NO file writes into the plugin dir — its only
  `open(..., "w/a")`-mode usage in the shipped script is none (the sole
  `open()` target is a read of `/proc/stat`). The #136 registration-evidence
  ledger lives at `~/.hermes/cache/ct-plugin-evidence/registrations.jsonl` —
  under the Hermes home cache dir, OUTSIDE the plugin dir.
- `install.sh` writes into `DEST_DIR` only via the copy itself (plus the
  prune of named build junk); nothing else in the script targets it.
- `hooks/session-start.py` uses `Path(__file__)` only to LOCATE `scripts/`
  for imports — a read path, never a write target.
- The plugin's runtime state otherwise lives outside the plugin dir by
  design: session ledgers are in-context `<!-- ct-fact:... -->` markers,
  brain writes go to CT (rule 7), and the sidecar owns the brain paths.
- The one runtime-generated thing that DOES appear inside the plugin dir is
  Python bytecode (`__pycache__/`, `*.pyc`) — bytecode is ignored by the
  Part B diff (bytecode-only ignore list, owner pin 2b); dev caches are not
  ignored there because Part A removes them at install time.
- Corroboration from the field: the cti-dogfood-install-2026-12-06 receipts
  found ONLY vendor files in the drifted dir (old-generation `references/`,
  a dev script, a `.bak`) — no user or runtime state, exactly the shape this
  audit predicts.

The implementation still pins all of this in tests: the inherited byte-
identity contract (fake HERMES_HOME outside DEST_DIR unchanged) and new
cases asserting `__pycache__` regen neither breaks the prune nor trips the
doctor.


### Part B — doctor check `install-drift` (WARN-only, hermes port)

New WARN-only doctor check comparing the installed plugin dir against the
manifest:

- **Manifest missing** (every install made before this release): WARN with a
  remediation hint — "install predates drift detection; re-run install.sh to
  record the shipped-file manifest". This matches the registry-liveness
  rollout precedent: the doctor refuses a false all-green on installs whose
  generation it cannot vouch for, and names the one action that fixes it.
  EXCEPTION (T4 Fable r1 MINOR 3, delta r1-r3): a SYMLINKED plugin dir with
  NO manifest is a no-op PASS ("dev checkout install") — there is nothing
  to diff. T4 delta r3 MINOR 4: "no manifest" is gated on
  `os.path.lexists(files.manifest)` being false, NOT on the read returning
  None (which also covers EACCES/dangling links) — an UNREADABLE manifest
  warns as "no usable shipped-file manifest" even through a symlink, never
  a false-green PASS. A symlinked dir WITH a usable manifest (stow/dotfiles
  layout) is a real install and is diffed; a manifest without the
  installer's header warns regardless of symlinks (it is drift, not a dev
  checkout).
- **Manifest present:** diff the current plugin tree against the manifest,
  with manifest names matched BYTE-FOR-BYTE: the manifest is read with
  `newline=""` (no universal-newline translation) and
  `errors="surrogateescape"` (matching `os.walk`'s surrogate-escaped names)
  and split on LF only. Two directions (T4 delta r3 MINOR 2): a NAME
  containing `\r`, `\x0c`, U+2028 or non-UTF-8 bytes matches itself — no
  phantom drift; a MANIFEST differing from the tree only in such bytes
  (e.g. CRLF line endings) is drift — no phantom agreement. Drift paths
  are escaped with `isprintable()` (not just control chars) so a lone
  surrogate can never raise UnicodeEncodeError at print time (T4 delta r3
  MINOR 1).
  - Extra file (on disk, not in manifest) → WARN, path named.
  - Missing file (in manifest, not on disk) → WARN, path named.
  - `files.manifest` itself is EXCLUDED from the on-disk walk (owner pin 2a):
    the manifest is written by the installer next to the files it describes;
    diffing the tree against its own entries must never self-WARN the
    manifest as an extra file.
  - **Bytecode-only ignore (owner pin 2b):** the ignore list on the on-disk
    side is ONLY runtime Python bytecode — `__pycache__/`, `*.pyc`, `*.pyo`.
    Dev caches (`.ruff_cache/`, `.pytest_cache/`, `.mypy_cache/`) found in
    DEST_DIR are NOT ignored: Part A prunes them at install (closed cache
    list), so their presence in an installed plugin is genuine drift and
    DOES WARN as extra files. (The dev-cache names still apply on the
    SOURCE-side derivation in Part A.1's no-git walk — that filters what
    ships, not what the doctor tolerates.)
- **Plugin-dir resolution (owner pin 3):** `check_install_drift` resolves the
  installed plugin directory under `HERMES_HOME` (the same resolution path
  the `registry-liveness` check uses for its plugin dir), NEVER
  `Path(__file__)`'s parent — running
  `python3 integrations/hermes/scripts/ct_doctor.py check` from a git
  checkout must inspect the INSTALLED plugin in `HERMES_HOME`, not warn on
  the source checkout lacking a manifest.
- **Uninstalled machine:** if the installed plugin dir does not exist under
  `HERMES_HOME`, the check is a no-op PASS with a one-line note
  ("plugin not installed — install-drift not applicable"); it contributes no
  WARN and no FAIL (rule 4: an uninstalled machine must not fail the doctor
  over drift that cannot exist).
- Output carries plugin-relative paths only, never file contents.
- Exit contract: identical to `config-credentials` — a WARN-only check;
  WARN + 0 FAIL = exit 2, clean = 0 (py `exit_code_for`, ct_doctor.py
  `exit_code_for` helper; same semantics verified across ports in the #132
  lane).

Placement in the parity layout (ground truth from origin/main e3823cf):

- The check function's def lives INSIDE the EXISTING hermes-only
  `registration-check` region of hermes `ct_doctor.py` (that is where the
  precedent actually puts `check_registry_liveness`, def at 1354 within
  regions 1077-1832). Its run line goes INSIDE the EXISTING
  `registry-liveness-run` region (which sits inside `run_checks()` — the
  only kind of content that region can hold), appended after the existing
  registry-liveness run line.
  **Option B ruled by the owner (msg 1579711447880044606):** NO new region,
  NO `REGIONED` allowlist change, NO claude-code/docker-agent edits, NO
  carrier bumps — hermes `ct_doctor.py` is the only doctor file that
  changes, and it is not parity-gated against siblings for region-set
  changes because regions are normalized away; hermes-only content inside
  existing hermes-only regions keeps every other port's shipped files
  byte-identical. The `registry-liveness-run` region now carries two run
  lines; its name stays (renaming would touch all three ports for no
  behavioral gain — noted in the PR description as accepted cosmetic debt).
- claude-code and docker-agent `ct_doctor.py`: UNTOUCHED in this lane (no
  empty markers, no bumps).

### Sibling-port survey (required by Kurt, recorded here)

Re-verified at 3534998 (T4 Fable r1 MAJOR 1 correction — the earlier survey
here wrongly claimed only hermes ships an installer): **all six**
integrations ship `scripts/install.sh`, but only hermes merge-copies plugin
content into a persistent plugin-owned directory — the only shape that can
accumulate upgrade drift:

- hermes: `cp -R` merge-copy into `HERMES_HOME/plugins/curated-thoughts`
  (persistent, plugin-owned) — the sole drift surface; Part A/B are
  hermes-only for this reason.
- claude-code: install.sh only shells out to `claude mcp add` (absolute
  sidecar path in the config); it never copies plugin content.
- docker-agent: install.sh writes one config drop-in file (`mv -f` of a
  temp file into `DROPIN_DIR`); no plugin content copy.
- opencode: install.sh writes the `mcp` config entry; no plugin content
  copy.
- deepseek: `cp -R` into a DISPOSABLE stage under `INSTALL_TMP` packaged as
  an npm tarball (the script's own comment: "the stage is disposable; the
  checkout is never modified") — nothing persistent to prune.
- openclaw: `cp -R` into a disposable staging dir, then delegates to
  `openclaw plugins install <stage> --force` — the openclaw CLI owns the
  installed location and the stage is discarded.

With Option B ruled, sibling-port work in this lane is ZERO — not even
carrier bumps: their shipped files are byte-identical before and after.

### Version bumps and files

- `integrations/hermes`: 0.15.0 → **0.16.0** (minor: new installer behavior +
  new doctor check). Files: `integration.yaml`, mirror `plugin.yaml`,
  `CHANGELOG.md` (new `## 0.16.0 — 2026-12-08` section below the intro),
  `scripts/install.sh`, `scripts/ct_doctor.py`, tests.
- **claude-code, docker-agent: NO bump (Option B).** Their shipped files are
  byte-identical before and after this lane — no region markers, no
  REGIONED change, no carrier bumps. The earlier carrier-bump rationale
  (0.10.1/0.4.2 precedent) applied to the two-region design; it is moot
  under Option B.
- deepseek/openclaw/opencode (TS): no change, no bump (no installer, no
  doctor surface).
- `python3 tools/ct_ci.py readme` regenerated + `readme --check` green.
- Policy gate `python3 tools/ct_ci.py policy --base origin/main` run locally
  before push — hermes is the only port whose shipped files change, so it
  is the only bump the gate demands.
- EXPECTED_CHECKS: hermes tuple gains `"install-drift"` (12 → 13);
  claude-code tuple unchanged; docker-agent's test asserts counts in its own
  form (no `EXPECTED_CHECKS` tuple on origin/main) — sweep it during
  implementation and keep its count assertion true. Sweep for check-count and
  check-name pins in BOTH assertion and prose forms across the test tree and
  `.github/` before adding the name (lane-start checklist). (r1 M1 note: the
  ci.yml clean-room name list is such a pin — it was swept and updated during
  implementation.)

## Test plan

Bash installer tests (new `integrations/hermes/tests/test_install_prune.sh`,
modeled on the existing `test_install_collision_check.sh` PASS/FAIL harness;
each case runs the real `install.sh` against a fake `HERMES_HOME`):

1. Upgrade over a drifted destination: DEST pre-seeded with stale
   `skills/x/references/old.md`, `scripts/ct_wisdom_dev.py`,
   `ct_wisdom.py.bak`, and a now-unshipped script → after install none of
   them exist; empty parent dirs removed; all shipped files present.
2. Clone-install junk: source tree is a real `git init` clone with
   `.ruff_cache/`, `__pycache__/`, `*.pyc`, and a gitignored scratch file →
   none land in DEST; tracked files all land.
3. Tarball-style source (no `.git`, clean tree) → everything lands, nothing
   pruned.
4. Tracked-but-locally-modified file → copied content matches the working
   tree (content as-is, never regenerated).
5. files.manifest exists, is sorted, header carries the plugin.yaml version,
   and lists exactly the post-prune tree (cache names excluded).
6. Existence filter (owner pin 1b): source clone containing a tracked file
   deleted from the working tree (`rm` without `git rm`) → the file lands in
   neither DEST nor files.manifest — no phantom manifest line.
7. Byte-identity + symlink (item 7, M2-hardened): sha256 manifest of
   everything in the fake HERMES_HOME OUTSIDE DEST_DIR is identical
   before/after — the prune never escapes the plugin dir. Symlink cases
   plant links at SHIPPED names (`DEST/skills` → outside dir,
   `DEST/plugin.yaml` → outside file): both unlinked before the copy, the
   shipped real files installed in their place, targets untouched.

Doctor tests (extend `integrations/hermes/tests/test_ct_doctor.py` + new
`test_ct_doctor_install_drift.py`):

8. Manifest missing → WARN, hint names re-running install.sh.
9. Extra file → WARN naming the plugin-relative path; missing file → WARN;
   clean tree → PASS.
10. Bytecode-only ignore (owner pin 2b): `__pycache__/` or `*.pyc` on disk →
    no WARN; a dev cache in DEST (`.ruff_cache/`, `.pytest_cache/`) → WARN
    as extra-file drift.
11. Manifest self-exclusion (owner pin 2a): `files.manifest` itself never
    appears as an extra-file WARN.
12. Plugin-dir resolution (owner pin 3): with `HERMES_HOME` pointed at a
    fake home, running the doctor from a source checkout inspects the
    INSTALLED plugin dir under `HERMES_HOME`, never the checkout; on an
    uninstalled machine (no plugin dir) the check is a no-op PASS note —
    no WARN, no FAIL.
13. Exit contract (m5-narrowed): unit-test `exit_code_for` semantics (WARN
    + 0 FAIL → 2, clean → 0) plus a `run_checks` stub — NOT a full `check`
    run (that would need sidecar/MCP/brain stubs); `--json` shape lists
    the check with WARN status and no file contents anywhere in output.
14. Count pins: hermes `EXPECTED_CHECKS` = 13 with `install-drift` last;
    claude-code unchanged; docker-agent's own assertion still true.

Shipped-set equivalence (owner pin 1a, M3-corrected — drives the REAL
installer, not a re-implementation):

15. New `tests/tools/test_shipped_set_equivalence.py`: build a pristine
    tree with `git archive HEAD integrations/hermes | tar -x -C tmp`
    (no `.git` → exercises the walk path), compute expected =
    `_selected_files(tmp, package)` (package loaded via `ct_ci_manifest`,
    `tools/` on `sys.path` per test_ct_discover precedent), run the REAL
    `install.sh` against that source with a fake `HERMES_HOME`, and assert
    the produced `files.manifest` body equals the expected set exactly.

Parity gate (Option B: regression-only):

16. `tests/tools/test_shared_script_parity.py` runs UNCHANGED and green —
    no `REGIONED` edit, no sibling markers (Option B keeps the region SET
    identical; hermes-only content lives inside existing hermes-only
    regions, which normalization strips before the byte-identity
    comparison). Any parity failure during implementation means content
    leaked outside a region — fix the placement, never weaken the gate.

T3 r1 additions (amendment log items):

17. B1 case: tarball-style source (no `.git`, clean) nested INSIDE an
    unrelated `git init` directory → installer takes the walk path (git
    gate fails: plugin not tracked there), every file lands, nothing
    pruned.
18. m2 case: `git` absent from PATH (PATH stripped) → installer falls back
    to the walk with the `say` note and completes successfully; no
    `set -e` abort.

Local gates before push: per-port scoped suites for the three py ports +
`ct_ci.py readme --check` + `ct_ci.py policy --base origin/main` + bash
installer suites. Live dogfood receipt on this machine at the end of the
lane: doctor run before reinstall shows the new WARN (pre-manifest install),
install.sh upgrade runs, prune is a no-op on the already-clean tree (the
2026-12-06 remediation hand-removed the drift), manifest recorded, doctor
13 PASS exit 0.

## Rejected alternatives

- **Doctor-only (no installer prune).** Drift persists on disk and the agent
  keeps loading stale references until a human re-installs; the doctor would
  be reporting harm it could have removed. The issue names both mechanisms;
  the installer prune is the one that fixes the state.
- **Wipe-and-recopy (`rm -rf DEST_DIR` + fresh copy).** Destroys the
  destination in a window where a failure leaves NO plugin installed, and
  discards the merge-copy's gentle upgrade semantics the upgrade-liveness
  block now leans on. A mirror prune reaches the same end state with no
  window.
- **`git clean`-based source cleaning before the copy.** Mutates the user's
  checkout — violates the installer's never-touch-user-files contract.
- **Package-time manifest shipped inside the tarball only.** Leaves clone
  installs (the issue's second half) with no manifest and no prune set; the
  installer-side derivation covers both source shapes with one rule.
- **Prune by mtime/age heuristics.** Value-based discrimination on shared
  state; identity (membership in the shipped set) is exact and cheap here.

## Alignment with INTENT.md

- **Rule 4 (failing quietly beats failing the session)** — cut both ways:
  the installer must not fail a session over drift (git-less fallback, `say`
  note, no hard fail), but the harm itself was quiet — stale vendor files
  silently served to the agent. The doctor check makes that quiet failure
  loud without breaking anything.
- **Rule 6 (keep it small)** — one closed cache list, one derivation rule,
  one manifest file; no new config surface.
- **Rule 7 (integrations never write to the brain; only CT's commands)** —
  unchanged; the manifest lives in the plugin's own directory, which is
  integration-owned state, not brain state.
- **Glossary "Dogfood"** — this lane exists because a real dogfood upgrade
  (2026-12-06 investigation) shipped stale content to a working agent; the
  fix makes the taught "safe to run again any time" promise true.
