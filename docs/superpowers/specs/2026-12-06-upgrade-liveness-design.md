# Upgrade liveness: doctor registry check + installer activation step — design

**Date:** 2026-12-06
**Status:** Reviewed — owner approved both the design and the
disable→enable wording correction, and ordered four engineering folds
(Discord msgs 1579187077235343474, 1579187133334290583,
1579187141270044874, 2026-12-06; folded into Ground truth and Design
below). Implementation authorized, ladder ceiling ~$15.
**Branch:** spec/upgrade-liveness
**Issue:** #134 (scope addendum, comment issuecomment-7460870328) + #135
(tutorial half ships in the company-in-a-box-tutorial repo, separate PR)

Evidence marks: `[V]` = verified live on this machine or read in this
worktree at `7d6de2c` (branch base, `origin/main`) on 2026-12-06. Claims
about the installed hermes CLI are pinned to the machine's installed trees
(install tree `~/.hermes/installs/…/hermes_cli` and gateway checkout
`~/.hermes/hermes-agent`, code_version 0.23.4) and to the published
hermes-agent docs, all read 2026-12-06.

## Problem

After an in-place plugin file upgrade, the running Hermes gateway keeps
serving the OLD skill registry. New sessions never see the new version's
skills, every disk-based check stays green, and the upgrade is silently
dead until something reloads the gateway. Hit for real during the
0.12.0 → 0.13.0 dogfood upgrade on 2026-12-06: on-disk `plugin.yaml` read
0.13.0, `ct_doctor.py check` reported 10 PASS / 0 FAIL, yet the live
registry exposed only 2 of 5 skills. Filed upstream as hermes-agent
#165078. The upstream fix is out of scope for this lane; #134's
owner-approved scope addendum asks for two CTI-side mitigations:

1. An upgrade-completion step: the installer's upgrade path runs or
   instructs the activation, so an upgrade goes live.
2. A doctor check comparing the LIVE gateway's registered skill set
   against the on-disk `plugin.yaml` + shipped `SKILL.md` set, producing
   WARN/FAIL with a fix hint, instead of a false all-green.

## Ground truth: how the gateway registry really works `[V]`

These facts decide the design. Each was verified on 2026-12-06 against
the installed trees; the spec's first job was resolving them.

- Plugin skills register once at gateway process start. Plugin
  `register(ctx)` calls `ctx.register_skill()`
  (`hermes_cli/plugins_content.py`), which fills
  `manager._plugin_skills`. Sessions served by the gateway inherit that
  registry. A fresh process importing the plugin manager shows 0 skills.
- The gateway control socket (`gateway/control_socket.py`) answers
  `identify` and `status` plus these verbs: `pause-for-update`,
  `rescan-profiles`, `migrate-profile-identity`, `unserve-profile`,
  `serve-profile`, `purge-profile-identity`, `active-work`,
  `reload-plugins`, `relay-link`, and the webapp verbs. The ONLY
  plugin-aware verb is `reload-plugins` (`gateway/run_plugin_rewire.py`).
  It answers `{"reloaded", "plugins", "activations", ...}` — but it
  MUTATES: it runs `discover_plugins(force=True)` in the gateway and
  re-wires live adapters. A doctor must observe, not mutate, so this
  verb cannot be the check.
- `status` is answered from `read_runtime_status()`, which persists to
  `${HERMES_HOME}/gateway_state.json`. That record carries pid, start
  time, code version, platform state — NO plugin or skill data. There is
  no durable on-disk record of what the gateway has registered.
- **`hermes plugins activate <name>` does not exist.** Verified: the
  command is refused ("'activate' is not a `hermes plugins` command") in
  the installed 0.23.4 CLI; neither installed tree's source defines it
  (grep over both `hermes_cli/` trees); the published hermes-agent docs
  list install/enable/update as the only plugin commands. The #134 scope
  addendum and the dogfood verdict cite this command; the dogfood
  verdict's own parenthetical "(→ `activate_plugin_now`)" points at the
  FUNCTION, not a CLI command. The real mid-run activation surfaces
  (`hermes_cli/plugins_cmd*.py`) are: `plugins install` (installs and
  enables), `plugins update` (after a real update), and `plugins enable`
  (from the disabled state) — each ends in
  `activate_plugin_now(name)`, which reloads the running gateway over
  the control socket (`gateway_reloaded: true`).
  `plugins enable` on an already-enabled plugin prints "already enabled"
  and does NOT reload. So the real, verified no-restart reload command
  for an installed-and-enabled plugin is a disable→enable cycle:
  `hermes plugins disable curated-thoughts && hermes plugins enable curated-thoughts`.
  The deterministic alternative is `hermes gateway restart`.
- `${HERMES_HOME}/gateway.pid` is a JSON record:
  `{"pid", "kind", "argv", "start_time", "hermes_home", "pidns"}`.
  `start_time` is the process start in RAW CLOCK TICKS
  (`/proc/<pid>/stat` field 22), NOT seconds — verified on this
  machine: pid 2627's `start_time` is 2381, and field 22 ÷
  `SC_CLK_TCK` (100) is 23.81 s since boot `[V]`. Boot itself
  (`btime` 1796483728) was Dec 5 10:15:28 EST and the gateway started
  ~24 s later, so pid 2627 has served ~26 h. The doctor confirms
  liveness with `os.kill(pid, 0)` plus an exact `start_time` ==
  field-22 match (both sides raw jiffies, same kernel).
- **Force rediscovery re-executes the plugin `__init__.py` from disk —
  but sibling script modules survive it, so script changes are
  detected by CONTENT HASH, not by reload.**
  `hermes_cli/plugins_loader.py::_load_directory_module` evicts the
  plugin module and every `module_name.*` submodule from `sys.modules`
  on every load (the comment names "an earlier force reload" as a
  trigger), then re-imports `__init__.py` via `spec_from_file_location`
  + `exec_module`. BUT the plugin's helpers are imported as TOP-LEVEL
  modules through the `sys.path` insert in `__init__.py` (`import
  ct_status`, `ct_wisdom`, `ct_wisdom_live`, `ct_registry_evidence`,
  …) — those names are NOT `module_name.*`, so they SURVIVE the
  eviction and a disable→enable reload keeps serving the OLD sibling
  code (T4 stage-close M1, 2026-12-06). A self-eviction at exec time
  was tried and REVERTED the same day: it resets module state
  mid-process (10 test regressions) and splits the live gateway between
  held references and fresh instances. BINDING design instead: the
  evidence record carries `script_hashes` (a `{relative path: sha256}`
  map over `scripts/*.py` + `__init__.py`), and the doctor treats a
  hash mismatch as script-code staleness — rule 3 FAIL with a
  RESTART-only hint, because the taught cycle genuinely cannot refresh
  those modules; skills-only upgrades (hashes unchanged) keep the
  cycle hint. SCOPE (T3 delta-4 M2, 2026-12-06): the hash map covers
  only the modules the GATEWAY actually loads — the explicit list
  derived from `__init__.py`'s imports (`ct_status`, `ct_wisdom`,
  `ct_wisdom_live`, `ct_wisdom_activity_delivery`, `ct_tool_dedup`,
  `ct_registry_evidence`) — NOT every `scripts/*.py`: hashing
  CLI-side tools (`ct_doctor.py`, `ct_env.py`, `ct_ledger.py`,
  `ct_preflight.py`, `ct_wisdom_log.py`, `ct_wisdom_verbose.py`) would
  force a restart on nearly every release and undercut the ruled
  cycle-as-primary fix. `__init__.py` is EXCLUDED from the hash map
  (T3 delta-3 MINOR 1, 2026-12-06): a force reload re-executes it, so
  its staleness is cycle-fixable and is already covered by the
  record-`ts` vs load-bearing-mtime comparison.
  FIRST-IMPORT SENTINEL (T3 delta-4 M1, 2026-12-06): at the evidence
  module's import, if any gateway-loaded sibling was ALREADY in
  `sys.modules` (a 0.13-era gateway's first post-upgrade cycle: the
  fresh evidence import snapshots the NEW disk while those siblings
  still run OLD code), the record's `script_hashes` is the sentinel
  string `"unknown-preloaded"`, and the doctor returns WARN with the
  restart hint — never a false PASS on exactly the upgrade path this
  PR ships for. A gateway boot that loads the current evidence code
  fresh records real hashes and can PASS. The writer itself being
  stale until a restart (record-format evolution caveat): records
  written by an older cached writer carry no `script_hashes`, and the
  doctor treats that as hash-unknown, never a false PASS.
  Consequence for `register()`: version from the manifest the loader
  passes (re-parsed from `plugin.yaml` fresh every load) — never
  a module-level constant; when the context lacks a manifest, fall
  back to reading `plugin.yaml` fresh (the plan's Task 1 fallback).
- This machine right now is the exact false-positive case for a naive
  check: the gateway started 2026-12-05 10:15, the plugin files were
  written 2026-12-06 10:58, and the live registry IS fresh (an 11:29
  reload registered the new files; a session opened 11:57 resolves all
  five `curated-thoughts:*` skills). A check that only compares gateway
  start time against file mtimes would warn forever on this healthy
  machine. The design must survive this state.

## Design

Three pieces ship in one PR: a registration-evidence record written by
the plugin itself, a doctor check that consumes it, and an installer
upgrade-completion step.

### 1. Registration evidence (plugin `__init__.py`)

On every successful `register(ctx)`, the plugin appends one JSON line to
`${HERMES_HOME}/cache/ct-plugin-evidence/registrations.jsonl`:

- `ts` — `time.time()` at registration.
- `pid` — `os.getpid()` of the loading process.
- `pid_start` — raw clock ticks since boot (`/proc/self/stat` field
  22, stored verbatim; same unit as `gateway.pid`'s `start_time`;
  `None` where `/proc` is absent).
- `home` — the resolved Hermes home directory.
- `plugin_path` — the plugin directory's resolved path.
- `version` — the manifest version.
- `skills` — the sorted qualified skill names actually registered.

Rules:

- The write is best-effort and fail-safe: any error (missing dir,
  permission, full disk) logs to stderr and never fails plugin load.
- The evidence directory is created with mode 0700. The file is appended
  with a single small `write()` (O_APPEND semantics on Linux), so
  concurrent loaders do not corrupt each other's lines.
- The log stays bounded: the writer trims `registrations.jsonl` to the
  last 100 lines whenever it grows past 150 (rewrite via temp file +
  rename in the same directory), holding an `fcntl.flock` LOCK_EX
  (non-blocking with a short bounded retry, then skip the write — the
  plugin-load path must never block indefinitely) on a SIBLING
  `registrations.jsonl.lock` file for the whole append-or-trim critical
  section (locking the evidence file itself would be orphaned by the
  trim's `os.replace`; the in-process lock alone does not cover other
  processes — every Hermes CLI process that loads the plugin also
  appends; T3/T4 stage-close findings, 2026-12-06). On platforms
  without `fcntl`, append without the lock. Trim is ALIVE-AWARE:
  besides recency, the newest record of each distinct `(pid, pid_start)`
  whose pid is still alive always survives the trim, so a healthy
  gateway's registration cannot be pushed out by CLI loads (T4
  MAJOR 2). The record key contract is ts, pid, pid_start, home,
  plugin_path, version, skills, script_hashes (T3 delta-3 MINOR 3).
- `version` comes from the manifest the loader passes to `register()`
  (re-parsed from `plugin.yaml` on every load, including force reloads
  — see the sys.modules receipt in Ground truth), never from a
  module-level constant.
- The plugin writes ONLY inside `${HERMES_HOME}/cache/`. It never writes
  under `~/.hermes/plugins/` (standing rule: the plugin dir is
  installer-owned; evidence is runtime state, and hermes owns cache
  pruning).
- The registered skill names come from what `register()` actually
  registered, not from a directory scan — the record describes the live
  registry content by construction.

### 2. Doctor check: `check_registry_liveness`

A new check function in `scripts/ct_doctor.py`, added to `run_checks`.
Stdlib only, like every other check. Name: `registry-liveness`.

Observation inputs:

- Gateway identity from `${HERMES_HOME}/gateway.pid`, filtered by
  `hermes_home` matching the doctor's effective home; a pid that fails
  `os.kill(pid, 0)` (or whose `/proc/<pid>/stat` start disagrees with
  the record's `start_time`, on Linux) counts as NO gateway.
- Newest mtime over the plugin dir's registry-load-bearing files:
  `plugin.yaml`, `__init__.py`, `skills/**/*.md`, `scripts/**/*.py`,
  and `hooks/**` — excluding `__pycache__/` and `tests/`. (A user
  editing a test file must not trip the check.)
- The expected on-disk skill set: the qualified
  `<plugin.yaml name>:<skill name>` names the plugin actually
  registers — derived from the `SKILLS` tuple in the plugin's
  `__init__.py` (stdlib parse), because that is the same source
  `register()` uses; a stale skill folder the merge-copy left behind
  must NOT enter the expected set (it would make every future skill
  removal permanently FAIL, unfixable by reload). If the tuple cannot
  be parsed, fall back to the `skills/*/SKILL.md` folder scan and
  downgrade any evidence-mismatch verdict from FAIL to WARN
  (added after the T3 stage-close M1 finding, 2026-12-06).
- The evidence file from part 1, filtered to entries whose `home`,
  `plugin_path`, `pid`, and `pid_start` all match the live gateway.
  Repeated reloads append multiple records for the same gateway pid, so
  the check inspects the LATEST matching record only. Unit conversions
  are pinned: `start_time` (gateway.pid) and the evidence record's
  `pid_start` are RAW CLOCK TICKS (`/proc/<pid>/stat` field 22; the
  writer stores field 22 verbatim so the doctor compares them exactly);
  file mtimes and evidence `ts` are Unix epoch seconds. The doctor
  never compares the two units directly — it converts the gateway's
  start to epoch as `btime + start_time / SC_CLK_TCK` (boot time plus
  the process's seconds-after-boot; uptime is NOT part of the formula —
  the earlier `btime + (uptime − start_time / SC_CLK_TCK)` shape was a
  caught-and-fixed error that computed "now minus 24 s" and would have
  made rule 5 false-PASS on the main upgrade path, caught by the T3
  stage-close review 2026-12-06 and re-verified by probe: btime
  1796483728 + 2381 ticks ÷ 100 = 1796483751.81 = Dec 5 10:15:51 EST,
  matching `ps -o lstart` within 1 s). `btime` comes from `/proc/stat`,
  `SC_CLK_TCK` via `os.sysconf`.
  Non-Linux (`/proc` absent): derive the gateway's start epoch by
  parsing `ps -p <pid> -o lstart=`; evidence identity matching then
  uses pid alone (no `/proc` start signature), and any verdict that
  rests on pid-only matching is capped at WARN with an "identity
  unverified on this platform" detail — the doctor must never compare
  boot ticks against epoch seconds or crash on a missing `/proc`.
  Cap lift (T4 MINOR 7, 2026-12-06): when `_ps_start_epoch(pid) <=
  record ts`, the live process demonstrably wrote the record — the
  cap lifts and the verdict is decided on the merits.

Decision table:

1. No live gateway → PASS. Nothing can go stale; a gateway starting
   later loads the current files at boot.
2. A gateway-matching evidence entry exists, is at least as new as the
   newest load-bearing mtime, and its `skills` and `version` match disk
   → PASS. The gateway provably registered the current files.
3. A gateway-matching evidence entry exists but is stale (older than
   newest mtime, or `skills`/`version` mismatch with disk) → FAIL with
   the fix hint. The live registry provably predates the current files.
4. No gateway-matching entry, the plugin is listed under
   `plugins.enabled`, and the gateway started BEFORE the newest
   load-bearing mtime → WARN with the fix hint: the gateway predates
   the files, and the plugin version on disk carries no evidence code
   (a pre-evidence install) or the evidence was pruned — the registry
   is unverifiable, not proven fresh.
5. No gateway-matching entry but the gateway started AFTER the newest
   load-bearing mtime → PASS. Boot-time discovery necessarily loaded
   the current files (the gateway registers every enabled plugin at
   start). This covers pruned/missing evidence.
6. No gateway-matching entry, gateway predates the files, plugin NOT
   enabled → PASS for this check. Enablement state is already covered
   by the existing `hermes-registration` check; this check must not
   double-report.
7. No evidence AND the gateway start epoch is unreadable (neither
   `/proc` nor `ps` yields it) → WARN "registry unverifiable" with the
   hint (extension pinned 2026-12-06 after Task 3 review: conservative
   by design). When the plugin is also NOT enabled, this resolves to
   the rule 6 PASS instead — an unenabled plugin has no live registry
   to be stale. The detail line is prefixed `rule 7:` like every other
   rule, and the check's docstring says rules 1-7. Identity edges
   (T4 MINOR 5, 2026-12-06): an alive pid with an unreadable
   `/proc/<pid>/stat` is unverifiable (this WARN), not "no gateway";
   on Windows the wording is "not observable"; and the enablement
   resolution to rule 6 PASS applies to every unverifiable path.

Fix hint (single wording, shared by doctor, installer, and tutorial).
It is ONE line — the fenced block below shows it wrapped for reading;
the canonical string joins the two display lines with a single space
(pinned 2026-12-06 after Task 2 review flagged the ambiguity; the
doctor's `fix:` output uses the single-line form verbatim). The
INSTALLER presents the same wording as a short terminal block whose
COMMAND LINES are the pinned commands byte-for-byte (installer block
amended per T3 delta MINOR 6, 2026-12-06; surrounding prose may wrap
for readability but the two commands and the doctor line are exact):

```
run: hermes plugins disable curated-thoughts && hermes plugins enable curated-thoughts (the enable step reloads the running gateway), or restart the gateway: hermes gateway restart
```

The check reports its evidence basis in the detail line (which of
rules 1–7 fired), so a WARN is never silently upgraded to a PASS by
a reader. Expected-set edges (T4 MINOR 8, 2026-12-06): a `SKILLS`
tuple entry whose `SKILL.md` folder is missing cannot register, so
it is excluded from the expected set (registry staleness FAILs must
be fixable by the hint); the missing-file condition is reported in
the detail as an installation defect instead.

### 3. Installer upgrade-completion step (`scripts/install.sh`)

`install_plugin_files` already detects the upgrade shape (`DEST_DIR`
existed). The installer captures that fact and, in the `== Done ==`
section only when the install was upgrade-shaped, prints:

- One sentence naming the gap: copied files do not go live until the
  running gateway reloads or restarts.
- The fix hint above (same wording as the doctor).
- The verify command: `python3 ~/.hermes/plugins/curated-thoughts/scripts/ct_doctor.py check`,
  noting that the new `registry-liveness` check must PASS (not just
  `0 FAIL`).

The fresh-install path keeps its current output unchanged.

### Versioning

One minor bump of the hermes integration (`0.13.0` → `0.14.0`) with a
CHANGELOG entry, per the per-integration tag lifecycle. Tags are cut in
the post-merge release pass, not in this PR.

## Test plan

- Python ports use `python3 -m unittest discover -s tests` from the port
  dir; judge by BASELINE PARITY against a clean main clone, not by green
  (documented environment-dependent failures exist on main).
- New unit tests for `check_registry_liveness` (tmpdir `HERMES_HOME`
  fixtures, one per decision-table rule): no gateway → PASS; fresh
  matching evidence → PASS; stale evidence entry → FAIL with hint;
  evidence entry with mismatched skill set → FAIL with hint; no entry +
  gateway predates files + enabled → WARN; no entry + gateway postdates
  files → PASS; disabled + no entry → PASS. Plus owner-ordered fold
  tests: multiple evidence records for the same gateway pid → the
  LATEST decides (fresh last record over a stale earlier one → PASS);
  log trim keeps the last 100 lines and never crashes under a forced
  concurrent append (trimmed under an fcntl.flock cross-process lock);
  the `btime + start_time / SC_CLK_TCK` conversion
  reproduces a known wall-clock start from fixture values (raw ticks
  in, epoch out: 1796483728 + 2381/100 = 1796483751.81); a Linux test
  compares `_gateway_start_epoch` against the `_ps_start_epoch`
  fallback for the CURRENT process within ~2 s (guards the formula
  against regressions — the T3 review's B1); a non-Linux
  fixture (no `/proc`, ps-derived start) produces the pid-only WARN cap
  instead of a unit-mismatch comparison.
- New unit tests for the evidence writer: happy-path line shape
  (version taken from the passed manifest, not any module constant);
  a forced write failure does not raise out of `register()`; concurrent
  appends do not lose lines (two writer processes, line count == 2).
- Existing hermes-port tests that pin the registered skill list stay
  green unchanged — the evidence write must not alter registration.
- Installer: a fixture run against a temp `HERMES_HOME` with a
  pre-existing `DEST_DIR` must print the activation hint; a fresh
  install must NOT print it.
- Live verification on this machine before the ready flip, exercising
  the real upgrade path: install the `0.14.0` tarball over the live
  `0.13.0` copy, run the disable→enable cycle, then
  `ct_doctor.py check` — expect `registry-liveness` PASS via rule 2
  (the cycle's force rediscovery re-executes the new `__init__.py` in
  the gateway per the sys.modules receipt, so the fresh registration
  record exists with the gateway's pid), total tally `0 FAIL`, exit
  code 0. Before the cycle (after the copy, before any reload) the same
  check must WARN via rule 4 — the negative control proving the check
  catches the real upgrade window on this machine. RE-CAPTURED after
  the T3 B1 formula fix (2026-12-06): with the correct formula the
  negative control works at ANY delay between copy and doctor run; the
  original capture only warned because the broken formula's
  "doctor time − 24 s" happened to undercut the copy mtime within the
  24 s window. The re-capture (later run) shows rule 3 FAIL — a
  gateway-matching evidence record from the earlier reload now predates
  the re-copied files, the stronger and correct verdict.
  Freshness basis (T3 delta MAJOR 1, 2026-12-06): the newest
  load-bearing mtime is `max(st_mtime, st_ctime)` per file — tar/rsync
  -a/cp -p preserve source mtimes, and ctime cannot be set from
  userspace, so a timestamp-preserving copy can no longer hide an
  upgrade.
  Enablement scope (T3 delta MINOR 4, 2026-12-06): the rule 4/6/7
  enablement probe reads the HOME-SCOPED config
  (`$HERMES_CONFIG` override, else `<resolved home>/config.yaml`) —
  deliberately NOT `check_hermes_registration`'s ambient constant, so
  profile-scoped installs judge their own config. Rule 6's detail
  points at the hermes-registration check for enablement state; the
  two may read different files on a non-default home, and that is
  the pinned design (this check is the more precise one).
- The tutorial's positive skill-resolution check (`hermes -s …`) is
  verified live in the tutorial lane before that page ships; its
  command shape (`Error: unknown_skill` on a bad name) is already
  verified `[V]`.

## Alignment with INTENT.md

- INTENT rule (installation accuracy): the tutorial and installer teach
  only verified commands. This spec removes a phantom command
  (`hermes plugins activate`) from the lane's surfaces and replaces it
  with a verified disable→enable reload. The correction is flagged to
  the owner in the same message that presents this spec.
- INTENT goal (Intuitive Wisdom at session start): a stale registry
  silently breaks the session-start delivery of wisdom facts for EVERY
  session until a manual reload — the exact failure class this lane
  detects and repairs.
- The doctor stays read-only and advisory: it never reloads, restarts,
  or writes outside its own report; the human (or agent) runs the
  activation. Consistent with the standing rule that the plugin dir is
  never written by check code — the evidence write lives in the
  plugin's own registration path under hermes' cache area.

## Rejected alternatives

1. **Naive gateway-start-vs-mtime check (no evidence record).**
   Simplest possible check, but it warns forever on a machine that
   fixed itself with a reload instead of a restart — proven on this
   machine right now (gateway Dec 5, files Dec 6, registry fresh). It
   also contradicts the very flow this lane teaches (reload after
   upgrade, then verify with the doctor). Rejected as the primary
   check; its logic survives as decision rule 4's shape.
2. **Query the gateway control socket with `reload-plugins` and read
   the answer's `activations`.** Gives the exact live registry, but the
   verb mutates (forced re-discovery + adapter re-wire). A doctor that
   fixes what it diagnoses cannot distinguish "was stale, now fixed"
   from "was fresh all along", and re-running it changes state. The
   doctor must observe. Rejected.
3. **Extend the gateway with a read-only registry verb (upstream
   change).** The clean fix, but upstream is out of scope for this lane
   by owner ruling; the CTI-side mitigation must work without it.
   Surfaced to the owner as a recommendation when this lane lands.
4. **Have the installer run the reload automatically.** Rejected: the
   installer must stay non-destructive and must not restart or mutate a
   running gateway the user did not ask it to touch (other sessions may
   be live on it).
5. **Teach only `hermes gateway restart` as the fix.** Deterministic
   and simplest to verify, but far heavier than a disable→enable cycle
   (drops all gateway state mid-day, disrupts live sessions), and the
   cycle is verified to reload the gateway in the same CLI release.
   Restart stays in the hint as the deterministic fallback.

## Open questions

1. **Owner: activation wording.** The owner-approved scope addendum
   cites `hermes plugins activate curated-thoughts`, which does not
   exist in any installed or documented hermes surface `[V]`. This spec
   replaces it with the verified disable→enable cycle (primary) and
   `hermes gateway restart` (fallback). Owner approval of this wording
   is requested with the spec review; every surface (doctor hint,
   installer output, tutorial page, and the eventual #134/#135
   completion comments) will use the ruled wording.
