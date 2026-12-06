# Upgrade-liveness Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use
> superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps
> use checkbox (`- [ ]`) syntax for tracking.

**Goal:** make plugin upgrades provably go live — the doctor detects a
stale gateway registry (WARN/FAIL + verified fix hint), the plugin
records registration evidence, and the installer teaches the reload on
upgrade-shaped installs.

**Architecture:** the plugin's `register()` appends a fail-safe JSONL
evidence record (pid, raw start ticks, home, version, registered skill
set) under `${HERMES_HOME}/cache/ct-plugin-evidence/`; a new stdlib-only
doctor check `registry-liveness` matches the latest gateway-pid record
against the on-disk plugin files (epoch-converted) and applies the
spec's six-rule decision table; `install.sh` prints the reload hint on
upgrade-shaped installs.

**Tech Stack:** Python 3 stdlib only (doctor + evidence writer), POSIX
bash (installer), unittest (tests).

**Spec:** `docs/superpowers/specs/2026-12-06-upgrade-liveness-design.md`
(Status: Reviewed — read it first; the six-rule decision table, unit
conversions, and owner folds live there and are normative).

## Global Constraints

> **SUPERSEDED SKETCHES (T3 stage-close, 2026-12-06):** the
> `_epoch_from`/conversion sketches below say
> `btime + (uptime − start_time / SC_CLK_TCK)` — WRONG, superseded by
> the spec's corrected `btime + start_time / SC_CLK_TCK` (uptime is
> not involved; commit 3a2ec77 is the shipped truth). The Task 1
> `evidence_path` sketch also drops the home path when `home` is
> given — the shipped function returns `base / cache / ct-plugin-evidence /
> registrations.jsonl` in both cases. Task 5's CHANGELOG entry ships
> with the em-dash heading and sits below the intro (T3 MINOR 2).


- Doctor and evidence writer: Python 3 stdlib only, no new deps.
- The plugin never writes under `~/.hermes/plugins/`; evidence goes to
  `${HERMES_HOME}/cache/ct-plugin-evidence/registrations.jsonl` only.
- `register()` must never fail because of the evidence write.
- Exact fix hint wording (one line, used verbatim in doctor + installer;
  owner-ruled):
  `run: hermes plugins disable curated-thoughts && hermes plugins enable curated-thoughts (the enable step reloads the running gateway), or restart the gateway: hermes gateway restart`
- Units: `gateway.pid` `start_time` and evidence `pid_start` are RAW
  CLOCK TICKS (`/proc/<pid>/stat` field 22, exact-match compare);
  mtimes and evidence `ts` are epoch seconds; conversion is
  `btime + start_time / SC_CLK_TCK` (uptime not involved).
- Evidence record keys, in order: `ts, pid, pid_start, home,
  plugin_path, version, skills, script_hashes`.
- Log bound: trim to last 100 lines when the file exceeds 150 lines.
- This PR is Part of #134 (addendum half only); PR #136 must not
  auto-close #134.
- Tests: `python3 -m unittest discover -s tests` from
  `integrations/hermes/`; judge by BASELINE PARITY against a clean main
  clone (documented environment-dependent failures exist on main).

---

### Task 1: Evidence writer + `register()` hook

**Files:**
- Create: `integrations/hermes/scripts/ct_registry_evidence.py`
- Modify: `integrations/hermes/__init__.py` (`register(ctx)`, ~line 178)
- Test: `integrations/hermes/tests/test_ct_registry_evidence.py`

**Interfaces:**
- Produces: `ct_registry_evidence.record(plugin_path, plugin_name,
  version, skills, *, home=None) -> None` (never raises);
  `ct_registry_evidence.evidence_path(home=None) -> Path`.
- Consumed by: Task 2/3's doctor (reads the file, does not import this
  module), and the live test in Task 6.

- [x] **Step 1: Write failing tests** (unittest, tmpdir `HERMES_HOME`)

```python
import json, os, tempfile, threading, unittest
from pathlib import Path
from ct_registry_evidence import evidence_path, record


class TestEvidence(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self._old = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = str(self.home)

    def tearDown(self):
        if self._old is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self._old
        self._tmp.cleanup()

    def test_record_writes_one_json_line(self):
        record(Path("/p"), "curated-thoughts", "0.14.0",
               ["curated-thoughts:b", "curated-thoughts:a"], home=self.home)
        lines = evidence_path(self.home).read_text().splitlines()
        self.assertEqual(len(lines), 1)
        e = json.loads(lines[0])
        self.assertEqual(list(e), ["ts", "pid", "pid_start", "home",
                                   "plugin_path", "version", "skills", "script_hashes"])
        self.assertEqual(e["skills"], ["curated-thoughts:a",
                                       "curated-thoughts:b"])  # sorted
        self.assertEqual(e["version"], "0.14.0")
        self.assertEqual(e["home"], str(self.home.resolve()))

    def test_record_never_raises(self):
        # read-only parent → write must fail internally, not raise
        locked = self.home / "ro"
        locked.mkdir()
        os.chmod(locked, 0o500)
        try:
            record(Path("/p"), "curated-thoughts", "0.14.0", ["x"],
                   home=locked)
        finally:
            os.chmod(locked, 0o700)

    def test_trim_keeps_last_100(self):
        for i in range(155):
            record(Path("/p"), "curated-thoughts", "1", [f"s{i}"],
                   home=self.home)
        lines = evidence_path(self.home).read_text().splitlines()
        self.assertLessEqual(len(lines), 100)
        self.assertTrue(lines[-1].endswith("s154\"}]"))

    def test_concurrent_appends_keep_all_lines(self):
        def writer(i):
            record(Path("/p"), "curated-thoughts", "1", [f"s{i}"],
                   home=self.home)
        threads = [threading.Thread(target=writer, args=(i,))
                   for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        lines = evidence_path(self.home).read_text().splitlines()
        self.assertEqual(len(lines), 8)
```

- [x] **Step 2: Run to verify failure** —
      `cd integrations/hermes && python3 -m unittest
      tests.test_ct_registry_evidence -v` → ImportError (module missing).

- [x] **Step 3: Implement `ct_registry_evidence.py`** (stdlib only;
      module docstring states the fail-safe contract and points at the
      spec):

```python
import json, logging, os, threading, time
from pathlib import Path

logger = logging.getLogger("curated-thoughts.evidence")
_DIR = "ct-plugin-evidence"
_FILE = "registrations.jsonl"
_TRIM_KEEP, _TRIM_OVER = 100, 150
_LOCK = threading.Lock()


def _hermes_home():
    return Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))


def evidence_path(home=None):
    return Path(home) if home else _hermes_home() / _DIR / _FILE


def _proc_start_ticks():
    """Raw /proc/self/stat field 22 (clock ticks); None where /proc is absent."""
    try:
        with open("/proc/self/stat", "rb") as f:
            return int(f.read().rsplit(b")", 1)[1].split()[19])
    except Exception:
        return None


def _maybe_trim(path):
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return
    if len(lines) <= _TRIM_OVER:
        return
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(lines[-_TRIM_KEEP:])
        os.replace(tmp, path)
    except OSError:
        with __import__("contextlib").suppress(OSError):
            tmp.unlink()


def record(plugin_path, plugin_name, version, skills, *, home=None):
    """Append one registration-evidence line. Best-effort: never raises."""
    try:
        base = Path(home) if home else _hermes_home()
        d = base / _DIR
        d.mkdir(parents=True, exist_ok=True)
        with __import__("contextlib").suppress(OSError):
            os.chmod(d, 0o700)
        entry = {
            "ts": time.time(),
            "pid": os.getpid(),
            "pid_start": _proc_start_ticks(),
            "home": str(base.resolve()),
            "plugin_path": str(Path(plugin_path).resolve()),
            "version": str(version),
            "skills": sorted(str(s) for s in skills),
            "script_hashes": dict(_LOADED_SCRIPT_HASHES),
        }
        path = d / _FILE
        with _LOCK:
            _maybe_trim(path)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, separators=(",", ":")) + "\n")
    except Exception:
        logger.warning("registration-evidence write failed", exc_info=True)
```

- [x] **Step 4: Wire the hook in `register(ctx)`** — the skills loop
      collects successes, then one guarded block AFTER the loop:

```python
    registered = []
    for skill in SKILLS:
        skill_md = PLUGIN_ROOT / "skills" / skill / "SKILL.md"
        if not skill_md.is_file():
            logger.warning("curated-thoughts: skill file missing: %s", skill_md)
            continue
        try:
            ctx.register_skill(skill, skill_md)
            registered.append(f"{ctx.manifest.name}:{skill}")
        except Exception:
            logger.warning("curated-thoughts: could not register skill %s", skill, exc_info=True)
```

then after the hook registrations (end of `register`):

```python
    try:
        import ct_registry_evidence

        ct_registry_evidence.record(
            plugin_path=PLUGIN_ROOT,
            plugin_name=ctx.manifest.name,
            version=ctx.manifest.version,   # from the loader-parsed manifest, never a module constant
            skills=registered,
        )
    except Exception:  # pragma: no cover - fail-safe by contract
        logger.warning("curated-thoughts: registration evidence failed", exc_info=True)
```

Verify `ctx.manifest.name`/`.version` exist on PluginContext (see
`hermes_cli/plugins_content.py::register_skill` using `self.manifest.name`)
before relying on them; if the context lacks one, read
`plugin.yaml` fresh from disk at call time instead (`yaml` scalar parse,
stdlib — mirror `ct_doctor._yaml_scalar`).

- [x] **Step 5: Run tests → PASS; also confirm the existing
      hermes-port suite's skill-list pins are untouched:**
      `python3 -m unittest discover -s tests -v 2>&1 | tail -5`.

- [x] **Step 6: Commit** — `feat(evidence): fail-safe registration
      evidence records (spec: upgrade-liveness Task 1)`.

### Task 2: Doctor — gateway identity, units, evidence reader

**Files:**
- Modify: `integrations/hermes/scripts/ct_doctor.py` (helpers section,
  before `run_checks`)
- Test: `integrations/hermes/tests/test_ct_doctor_liveness.py`

**Interfaces:**
- Produces (module-level, consumed by Task 3):
  `_gateway_record(home=None) -> dict|None` (validated pid+start_time,
  liveness-checked), `_proc_start_ticks(pid) -> int|None`,
  `_gateway_start_epoch(rec) -> float|None`
  (`btime + start_time / SC_CLK_TCK`; None off-Linux),
  `_ps_start_epoch(pid) -> float|None`, `_latest_evidence(home=None,
  plugin_path) -> dict|None` (latest record where `home`, `plugin_path`,
  `pid`, `pid_start` match), `_load_bearing_mtime(plugin_dir) -> float`
  (newest mtime over `plugin.yaml`, `__init__.py`, `skills/**/*.md`,
  `scripts/**/*.py`, `hooks/**`; skip `__pycache__/`, `tests/`),
  `REGISTRY_HINT` (the exact one-line wording from Global Constraints).
- Consumes: evidence file format from Task 1; the doctor's existing
  HERMES_HOME resolution helper (find it in Step 1; if none, resolve
  `os.environ.get("HERMES_HOME", ~/.hermes)` exactly like
  `ct_registry_evidence._hermes_home`).

- [x] **Step 1: Read the doctor's home-resolution + constants section**
      and note the exact helper name for reuse.

- [x] **Step 2: Write failing tests** — fixture home dir with a fake
      `gateway.pid` (`{"pid": <os.getpid()>, "kind": "hermes-gateway",
      "start_time": <this process's real field 22>, ...}` so liveness
      passes), fake `cache/ct-plugin-evidence/registrations.jsonl`
      lines, and a fake plugin tree (touch files with
      `os.utime(..., (t, t))` for old/new mtimes). Cover:
      (a) `_gateway_record` returns None for dead pid / missing file /
      non-matching `/proc` start (simulate by writing start_time 1);
      (b) `_gateway_start_epoch` equals `btime + ticks/CLK_TCK`
      for fixture values (monkeypatch reads or pass values via params —
      prefer parameterized helpers `_epoch_from(btime, ticks, clk)`);
      (c) `_latest_evidence` picks the LAST matching record when several
      share (home, plugin_path, pid, pid_start) and returns None when
      `pid_start` differs;
      (d) `_load_bearing_mtime` ignores a newer file under `tests/` and
      `__pycache__/` and still returns their dir mtimes from a real
      `skills/**/SKILL.md` change.

- [x] **Step 3: Run to failure** (`...tests.test_ct_doctor_liveness -v`
      → AttributeError), implement the helpers (each ≤ ~25 lines,
      stdlib only, every `/proc` read wrapped in try/except returning
      None; `ps -p <pid> -o lstart=` invoked with
      `env={"LC_ALL": "C", "PATH": os.environ.get("PATH", "")}` and
      parsed with `time.strptime(s, "%a %b %d %H:%M:%S %Y")` →
      `time.mktime`), run to PASS.

- [x] **Step 4: Commit** — `feat(doctor): gateway-identity + evidence
      helpers with pinned units (spec Task 2)`.

### Task 3: Doctor — `check_registry_liveness` decision table

**Files:**
- Modify: `integrations/hermes/scripts/ct_doctor.py` (new check fn +
  registration in `run_checks`; plugin dir = `Path(__file__).resolve().parents[1]`)
- Test: `integrations/hermes/tests/test_ct_doctor_liveness.py` (extend)

**Interfaces:**
- Produces: `check_registry_liveness(env=None, plugin_dir=None) ->
  CheckResult` named `"registry-liveness"`, appended to `run_checks`'
  results list (after `check_version_compat`). `plugin_dir` param is
  the test seam (defaults to the installed dir above).

- [x] **Step 1: Write failing tests per decision-table rule** (spec
      §Design 2, rules 1–6 — one test each, reusing Task 2 fixtures;
      status constants PASS/WARN/FAIL and `CheckResult` come from
      `ct_doctor` itself):
      1. no `gateway.pid` → PASS, detail mentions "no gateway";
      2. live gateway + latest matching evidence with `ts` ≥
         `_load_bearing_mtime`, `skills` == on-disk expected set
         (derived from `plugin_dir/skills/*/SKILL.md` as
         `<plugin.yaml name>:<dirname>`, name parsed from `plugin.yaml`
         via the existing `_yaml_scalar`), `version` == on-disk → PASS;
      3. same but stale `ts` → FAIL with hint `REGISTRY_HINT`;
         same-but-version-mismatch (`0.13.0` vs `0.14.0`) → FAIL;
         same-but-skill-set-mismatch → FAIL;
      4. no matching evidence + gateway epoch < newest mtime + plugin
         enabled in config → WARN with hint;
      5. no matching evidence + gateway epoch ≥ newest mtime → PASS;
      6. no matching evidence + gateway predates + NOT enabled → PASS
         (detail notes the hermes-registration check owns enablement);
      7. owner folds: several records same pid, last one fresh → PASS
         (rule 2 via latest-record); trim-race simulation not needed
         here (Task 1 covers the writer); non-Linux fixture (monkeypatch
         `_proc_start_ticks` → None and `_gateway_start_epoch` → None
         while a pid-only record matches) → verdict capped at WARN with
         "identity unverified" detail.
      Rule 4's "enabled" probe: reuse the same config read
      `check_hermes_registration` uses (find its helper in Step 0 of
      this task; do not re-parse config.yaml independently).

- [x] **Step 2: Run to failure; implement** `check_registry_liveness`
      exactly per the spec table (the detail line names which rule
      fired, e.g. `rule 2: gateway registration record covers current
      files`; every WARN/FAIL carries `hint=REGISTRY_HINT`); append to
      `run_checks` results.

- [x] **Step 3: Full suite** — `python3 -m unittest discover -s tests`
      PASS, and baseline parity: same suite on a clean main clone
      (`git -C ~/code/github/equationalapplications/curated-thoughts-integrations
      worktree add /tmp/cti-baseline main`) has the same
      environment-dependent failures before/after — no NEW failures.

- [x] **Step 4: Sweep for pinned check-counts** —
      `grep -rn "10 PASS\|ten PASS\|10 checks" integrations/ README*
      docs/` and update any doc/test that pins the check count to the
      new total.

- [x] **Step 5: Commit** — `feat(doctor): registry-liveness check with
      six-rule decision table (spec Task 3)`.

### Task 4: Installer upgrade-completion step

**Files:**
- Modify: `integrations/hermes/scripts/install.sh`
  (`install_plugin_files` upgrade detection + `== Done ==` section)
- Test: `integrations/hermes/tests/test_install_upgrade_hint.sh` (new)

**Interfaces:**
- Produces: on an upgrade-shaped run (DEST_DIR pre-existed), the Done
  output ends with the exact hint block; fresh installs unchanged.

- [x] **Step 1: Write failing test** — bash test harnessing install.sh
      against a temp `HERMES_HOME` (mirror how existing tests invoke
      it; if none exist, drive it directly): seed
      `$HOME_T/plugins/curated-thoughts/plugin.yaml`, run
      `HERMES_HOME=$HOME_T bash scripts/install.sh > out.txt`, assert
      `out.txt` contains the hint line
      `hermes plugins disable curated-thoughts && hermes plugins enable curated-thoughts`
      and `ct_doctor.py check`; then a fresh (no pre-existing dir) run
      asserts the hint is ABSENT and the doctor line still present.

- [x] **Step 2: Run to failure; implement** — capture `UPGRADE=1` where
      the existing upgrade detection decides (find the
      destination-exists branch in `install_plugin_files`), and print in
      the Done section when `UPGRADE=1`:

```bash
if [ "$UPGRADE" = "1" ]; then
  say ""
  say "UPGRADE: copied files do not go live until the running Hermes"
  say "reloads them. Finish the upgrade:"
  say "  hermes plugins disable curated-thoughts && hermes plugins enable curated-thoughts"
  say "(the enable step reloads the running gateway), or restart the gateway."
  say "Then verify — registry-liveness must PASS:"
  say "  python3 ~/.hermes/plugins/curated-thoughts/scripts/ct_doctor.py check"
fi
```

      (Adapt the doctor path to however the Done section already prints
      it, so the two stay consistent.)

- [x] **Step 3: Run to PASS; commit** — `feat(installer): upgrade
      completion step teaches the verified reload (spec Task 4)`.

### Task 5: Version bump + CHANGELOG

**Files:** `integrations/hermes/plugin.yaml` (0.13.0 → 0.14.0),
`integrations/hermes/CHANGELOG.md`.

- [x] Step 1: bump `version:`; add a CHANGELOG entry describing the
      doctor check, the evidence records (where they land), and the
      installer hint — one sentence each, dated 2026-12-06.
- [x] Step 2: `grep -rn "0\.13\.0" integrations/hermes/ README*` — fix
      only self-references of the plugin's own version that must track
      the release (leave tutorial/historical references).
- [x] Step 3: commit — `chore(hermes): 0.14.0 — upgrade-liveness`.

### Task 6: Live upgrade-path verification on this machine (owner-sanctioned)

The shared gateway IS the test subject; the disable→enable cycle
reloads plugins for all sessions (owner approved in spec review).

- [x] Step 1 (negative control): copy this branch's tree over the
      installed plugin the way install.sh does
      (`rsync -a --delete --exclude __pycache__ --exclude .git
      integrations/hermes/ ~/.hermes/plugins/curated-thoughts/`), then
      `python3 ~/.hermes/plugins/curated-thoughts/scripts/ct_doctor.py
      check --json` → `registry-liveness` must be WARN (rule 4: no
      evidence yet, gateway predates files). Record the JSON.
- [x] Step 2 (reload): run the ruled cycle — disable then enable,
      back-to-back. The enable's output must say the gateway reloaded.
- [x] Step 3 (positive): re-run the doctor → `registry-liveness` PASS
      via rule 2 (evidence record with the gateway's pid covers the
      copied files), tally `0 FAIL`, exit 0. Record the JSON + the
      evidence file's last line (pid must equal the gateway's).
- [x] Step 4: `hermes plugins list` still shows curated-thoughts
      enabled 0.14.0; skill count unchanged (5).
- [x] Step 5: record all receipts to the PR and flip READY per the
      review ladder (T1.5 → T3 → T4, ceiling ~$15); open questions to
      reviewers: decision-table rule parity with the spec, the
      fail-safe contract, and the installer text.

## Rollback

Single revert of the PR restores 0.13.0 behavior; the evidence file is
additive cache state and is ignored by 0.13.0 code.
