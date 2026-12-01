# Activity targets: sent-form reporting, DA key release, leak pins — Implementation Plan (rev 2)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `match_wisdom` / TS `wisdomMatch` report which match form they actually sent, have every call site consume the report instead of recomputing, align Docker Agent's `capability_missing` key lifecycle with CC/Hermes (release), and close the activity leak-pin blind spots.

**Architecture:** One decision point per ecosystem stays where it is (Python `root_cwd_ok` inside `match_wisdom`; TS `rootCwdOk` inside `wisdomMatch`); the decision gains a report channel (third tuple element / `sentFlagForm` return field). Delivery layers switch from pre-call recompute to the report. DA gains a lock-safe release path for the activity key. Tests pin leaks field-wise with Windows-escaping coverage.

**Tech Stack:** Python 3 (pytest, no new deps), TypeScript (vitest for units; bun only for the real-binary contract gates, untouched), no new packages.

**Spec:** `docs/superpowers/specs/2026-11-30-activity-target-sent-form-design.md` (Approved, owner 2026-11-30; carries the #105 ruling, approval fixes 1–4, and the r1-review Addendum corrections — the plan argues from the spec as amended by that Addendum)

**Revision history:** rev 1 → rev 2 (2026-11-30): folded all 18 findings from the Opus plan review r1 (dispositions: `/tmp/cti-104-review/opus-r1-dispositions.md`): honest test fakes (B1), vanishing-root semantics (B2), spawn-spec assertion shape (B3), early returns + typecheck (B4), synthetic Windows-root case (M1), broader caller sweep (M2), spec-departure recording (M3), all-host suites in Task 3 (M4), nested-leak JSON check (M5), openclaw twin + core runner pins (M6), minors m1–m8. rev 2 → rev 2.1: folded the five APPROVE-WITH-NITS findings from the r2 delta review (exit-case built via the run-patch helper; Python vanishing-root assertion added; retry test advances the step past the same-step guard; per-adapter env-override shapes; spec Test-plan items 1/6 marked superseded by the Addendum).

## Global Constraints

- Branch: `spec/104-activity-target-sent-form`. No force-push, ever.
- Python `ct_wisdom_live.py` and `ct_wisdom.py` exist as three byte-for-byte copies (hermes, claude-code, docker-agent): **edit the Hermes copy first, then `cp` byte-for-byte to the other two.** Never edit the copies independently.
- Host reset rules stay: deepseek resets on any `timeout_or_exit`; opencode/openclaw reset only on a true flag-form call (now via `sentFlagForm`); Python hosts gate the target-drop/breaker reaction on the reported `sent_flag_form`.
- `sent_flag_form` / `sentFlagForm` is true only when the spawned argv carried `--<kind>=<text>`: true for `kind` in `("command", "pattern")` unconditionally, true for `kind == "path"` only when `root_cwd_ok` held, false when `kind` is None. A root that vanishes between the check and the spawn still spawned with `--path=`, so the honest report is `true` (outcome `cwd_gone`).
- DA release must re-read state under the store lock and remove only the target key if still present (preserve concurrent appends between Phase A and Phase B). Never raise.
- #106 (windows-runner flake) is out of scope: do not touch the DA randomized exactly-once test's timing design.
- No secret values anywhere; scratch brains only; `Closes #N` lines per resolved issue in the PR body.
- Reaction contract unchanged: on `exit` with a true flag-form report → `drop_ct_targets` + target forget + one breaker charge; every other failure class keeps its existing path.
- `tsc --noEmit` (each package's `typecheck` script) is part of green for every TS task; vitest alone is not green (r1 review B4).

---

### Task 1: TS core — `wisdomMatch` reports `sentFlagForm`

**Files:**
- Modify: `packages/ct-wisdom-core/src/match.ts:150-188` (the `wisdomMatch` function)
- Test: `packages/ct-wisdom-core/tests/match_targets.test.ts`

**Interfaces:**
- Produces: `wisdomMatch` returns `Promise<{ outcome: MatchOutcome; result?: WisdomMatchResult; sentFlagForm: boolean }>`. Every later TS task relies on `sentFlagForm` being present on every return path, including early returns.

- [ ] **Step 1: Write the failing truth-table tests**

Add to `packages/ct-wisdom-core/tests/match_targets.test.ts`, reusing that file's existing helpers — `makeRootAndCt()` (builds an absolute existing `root` and absolute existing `ctPath`; both are required by `rootCwdOk`, root_cwd.ts:44–53) and `recordingFn(specs, outcome)` (r1 review m5 — no `makeTempDir`/`okSpawn`/`FAKE_CT` exist):

```ts
describe('wisdomMatch sentFlagForm', () => {
  const outcome = { code: 0, stdout: '{}', stderr: '', spawnError: false, timedOut: false } as const;

  it('reports true for a safe path root', async () => {
    const { root, ctPath } = makeRootAndCt();
    const res = await wisdomMatch(ctPath, 'q', 3, [], recordingFn([], outcome), undefined,
      { kind: 'path', cwd: root, env: { CURATED_BRAIN_DIR: '/b', CURATED_BRAIN_DB: '/b/db', CURATED_BRAIN_CONFIG: '/b/c' } });
    expect(res.sentFlagForm).toBe(true);
  });

  it('reports false when env is undefined (fail closed)', async () => {
    const { root, ctPath } = makeRootAndCt();
    const res = await wisdomMatch(ctPath, 'q', 3, [], recordingFn([], outcome), undefined, { kind: 'path', cwd: root });
    expect(res.sentFlagForm).toBe(false);
  });

  it('reports false for a root missing at check time', async () => {
    const { ctPath } = makeRootAndCt();
    const res = await wisdomMatch(ctPath, 'q', 3, [], recordingFn([], outcome), undefined,
      { kind: 'path', cwd: join(ctPath, '..', 'nonexistent-root'), env: {} });
    expect(res.sentFlagForm).toBe(false);
  });

  it('reports false when kind is absent', async () => {
    const { ctPath } = makeRootAndCt();
    const res = await wisdomMatch(ctPath, 'q', 3, [], recordingFn([], outcome), undefined, undefined);
    expect(res.sentFlagForm).toBe(false);
  });

  it('reports true for command and pattern kinds unconditionally', async () => {
    const { ctPath } = makeRootAndCt();
    for (const kind of ['command', 'pattern'] as const) {
      const res = await wisdomMatch(ctPath, 'q', 3, [], recordingFn([], outcome), undefined, { kind });
      expect(res.sentFlagForm).toBe(true);
    }
  });

  it('root vanishing before spawn: cwd_gone with sentFlagForm true', async () => {
    // r1 review B2: the root passed the check and the argv carries --path=,
    // so the honest report is true even though the child could not start.
    const { root, ctPath } = makeRootAndCt();
    const res = await wisdomMatch(ctPath, 'q', 3, [], vanishingFn(), undefined,
      { kind: 'path', cwd: root, env: {} });
    expect(res.outcome).toBe('cwd_gone');
    expect(res.sentFlagForm).toBe(true);
  });
});
```

(`vanishingFn` already exists at match_targets.test.ts:215 — it deletes `spec.cwd` before resolving with a launch error, exactly this scenario. Read the file first and reuse its exact helper signatures.)

- [ ] **Step 2: Run to verify failure**

Run: `cd packages/ct-wisdom-core && npx vitest run tests/match_targets.test.ts`
Expected: FAIL — `sentFlagForm` undefined on every result.

- [ ] **Step 3: Implement**

In `match.ts`, change the signature return type and compute the flag once:

```ts
): Promise<{ outcome: MatchOutcome; result?: WisdomMatchResult; sentFlagForm: boolean }> {
  const kind = opts?.kind;
  let cwd: string | undefined;
  if (kind === 'path' && rootCwdOk(opts?.cwd, ctPath, opts?.env)) {
    cwd = opts?.cwd;
  }
  const sentFlagForm = kind !== undefined && (kind !== 'path' || cwd !== undefined);
```

Attach `sentFlagForm` to every return in the function: `{ outcome, sentFlagForm }`, `{ outcome: 'cwd_gone', sentFlagForm }`, `{ outcome, result, sentFlagForm }`.

- [ ] **Step 4: Run core suite + typecheck**

Run: `cd packages/ct-wisdom-core && npx vitest run && npm run typecheck`
Expected: both PASS.

- [ ] **Step 5: Commit**

```bash
git add packages/ct-wisdom-core/src/match.ts packages/ct-wisdom-core/tests/match_targets.test.ts
git commit -m "feat(core): wisdomMatch reports the sent match form (sentFlagForm)"
```

---

### Task 2: TS adapters — consume `sentFlagForm`

**Files:**
- Modify: `packages/ct-wisdom-core/src/types.ts:109-115` (host-interface `wisdomMatch` return: add optional `sentFlagForm?: boolean` — optional so the core test fakes in `activity.test.ts` / `engine.test.ts` stay valid)
- Modify: `integrations/openclaw/src/wisdom/adapter.ts:411-452` (early returns at 418, 421, 423; reset condition at 445; declared return type)
- Modify: `integrations/opencode/src/wisdom-live/adapter.ts:651-712` (early returns at 658, 660, 666, 667, 670; reset condition at 698; declared return type)
- Modify: `integrations/deepseek/src/wisdom-live/adapter.ts:320-392` (early returns at 327, 329, 341, 352, 356, 361; declared return type; reset at 381 stays unconditional)
- Test: `integrations/openclaw/tests/test_activity.ts`, `integrations/opencode/tests/test_wisdom_activity.ts`, `integrations/deepseek/tests/test_wisdom_live_adapter.ts`

**Interfaces:**
- Consumes: Task 1's `sentFlagForm: boolean` on the core return.
- Produces: adapter `wisdomMatch` returns the core result shape (pass-through); host interface keeps `sentFlagForm` optional.

- [ ] **Step 1: Write the failing reset-narrowing tests**

In each of opencode/openclaw's existing adapter test files, using that file's existing fixtures for a flags-advertised adapter and a recording spawn (assert "capability still advertised" via the same probe-count pattern the file's existing reset tests use):

```ts
it('positional fallback timeout does NOT reset capability or target flags', async () => {
  // target present (opts defined) but root unsafe at check time → core sent positional form
  const adapter = makeAdapterWithFlagsAdvertised();
  const res = await adapter.wisdomMatch('q', 3, [], undefined, { kind: 'path', root: unsafeRoot });
  expect(res.outcome).toBe('timeout_or_exit');
  expect(res.sentFlagForm).toBe(false);
  expect(capabilityStillAdvertised(adapter)).toBe(true);
});

it('true flag-form timeout still resets capability and target flags', async () => {
  const adapter = makeAdapterWithFlagsAdvertised();
  const res = await adapter.wisdomMatch('q', 3, [], undefined, { kind: 'path', root: safeRoot });
  expect(res.outcome).toBe('timeout_or_exit');
  expect(res.sentFlagForm).toBe(true);
  expect(capabilityStillAdvertised(adapter)).toBe(false); // next call re-probes
});

it('cwd_gone outcome does NOT reset (unchanged by this narrowing)', async () => {
  // openclaw adapter.ts:444 keeps cwd_gone out of the reset; pin it so the
  // narrowing cannot silently change that path (r1 review m7).
  const adapter = makeAdapterWithFlagsAdvertised();
  const res = await adapter.wisdomMatch('q', 3, [], undefined, { kind: 'path', root: vanishingRootFixture() });
  expect(res.outcome).toBe('cwd_gone');
  expect(capabilityStillAdvertised(adapter)).toBe(true);
});
```

DeepSeek gains one test: **any** `timeout_or_exit` resets, flag form or not (unchanged pin, now asserted explicitly alongside `sentFlagForm` in the result).

- [ ] **Step 2: Run to verify failure**

Run: `cd integrations/opencode && npx vitest run tests/test_wisdom_activity.ts` (repeat for openclaw, deepseek)
Expected: FAIL — current code resets on `opts !== undefined` regardless of form.

- [ ] **Step 3: Implement**

opencode (`adapter.ts:698`) and openclaw (`adapter.ts:445`) — replace the reset condition:

```ts
if (opts !== undefined && res.sentFlagForm && res.outcome === 'timeout_or_exit' && !signal?.aborted) {
```

Add `sentFlagForm: false` to **every early return** in all three adapters (openclaw 418/421/423; opencode 658/660/666/667/670; deepseek 327/329/341/352/356/361 — the final returns pass the core result through unchanged). Update each adapter's declared `wisdomMatch` return type to `Promise<{ outcome: MatchOutcome; result?: WisdomMatchResult; sentFlagForm: boolean }>` and the host interface in `types.ts:109-115` to add optional `sentFlagForm?: boolean`. Update the openclaw comment above line 445 (lines 436–444): the over-reset rationale is replaced by "reset only when the flag form was actually sent; a positional fallback timeout no longer implicates the flags (approved spec 2026-11-30 §Rule 3, r1 Addendum)". deepseek: leave line 381's condition untouched.

- [ ] **Step 4: Run all three adapter suites + typecheck**

Run `npx vitest run && npm run typecheck` in `integrations/opencode`, `integrations/openclaw`, `integrations/deepseek` — and re-run `npm run typecheck` in `packages/ct-wisdom-core` (types.ts changed).
Expected: PASS except the known 4+4 dev-host environment isolation failures in deepseek/opencode (pre-existing; Task 9 addresses the clean-env record). Count and quote them; they must not grow.

- [ ] **Step 5: Commit**

```bash
git add packages/ct-wisdom-core/src/types.ts integrations/openclaw/src/wisdom/adapter.ts integrations/opencode/src/wisdom-live/adapter.ts integrations/deepseek/src/wisdom-live/adapter.ts integrations/openclaw/tests integrations/opencode/tests integrations/deepseek/tests
git commit -m "feat(adapters): reset on the reported sent form; early returns carry the report; deepseek stays unconditional"
```

---

### Task 3: Python core — `match_wisdom` returns a 3-tuple (Hermes copy first, then sync; fakes go honest)

**Files:**
- Modify: `integrations/hermes/scripts/ct_wisdom_live.py:159-230` (`match_wisdom`) and `:453` (internal caller)
- Modify: `integrations/hermes/scripts/ct_wisdom_activity_delivery.py:330` (unpack only; consumption changes in Task 4)
- Modify: `integrations/claude-code/hooks/ct_wisdom_cc.py:515` and `integrations/docker-agent/hooks/ct_wisdom_da.py:867` (unpack only)
- Modify (byte-for-byte copies): `integrations/claude-code/scripts/ct_wisdom_live.py`, `integrations/docker-agent/scripts/ct_wisdom_live.py`
- Modify (test fakes standing in for `match_wisdom`, all 2-tuple today — r1 review B1):
  `integrations/docker-agent/tests/_support.py:118-128` (fake class, installed at `:145`); `integrations/claude-code/tests/test_activity_delivery_cc.py:93`, `test_exactly_once_cc.py:86`, `test_wisdom_cc.py:91,710,1080`; `integrations/hermes/tests/test_ct_wisdom_activity.py:1097,1762`, `test_exactly_once.py:97,234,255`, `test_ct_wisdom_live.py:512,707`
- Test: `integrations/hermes/tests/test_ct_wisdom_live.py` (all `result, cls =` unpacks)

**Interfaces:**
- Produces: `match_wisdom(ct_path, text, max_n, exclude, kind=None, cwd=None) -> (result | None, failure_class | None, sent_flag_form: bool)`. Tasks 4 and 5 consume the third element.

- [ ] **Step 1: Write the failing truth-table tests**

In `integrations/hermes/tests/test_ct_wisdom_live.py`, next to the existing `kind="path"` tests (lines ~302–430) — reuse the file's `CT` constant and root fixtures; build the failing `ct` per-test the way the existing exit test at ~394 does (no shared `FAILING_CT` exists; r1 review m6):

```python
def test_match_wisdom_reports_sent_flag_form(self):
    # safe root: --path= sent
    result, cls, sent = ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="path", cwd=self.root)
    self.assertTrue(sent)
    # unsafe root: positional fallback sent
    result, cls, sent = ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="path", cwd="relative/nope")
    self.assertFalse(sent)
    # no kind: positional form
    result, cls, sent = ct_wisdom_live.match_wisdom(CT, "q", 2, [])
    self.assertFalse(sent)
    # non-path kinds: flag form unconditionally
    self.assertTrue(ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="command", cwd=self.root)[2])
    self.assertTrue(ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="pattern")[2])
    # failure paths carry the report too (r2 review 1+2): exit — build it by
    # patching the child run to a non-zero returncode with the file's existing
    # run-patch helper (the test at ~394 is the cwd_gone case — do NOT copy
    # it); a root that vanishes before spawn still spawned with --path=
    with self._patch_run(returncode=2):  # match the file's existing helper name
        _, cls, sent = ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="path", cwd=self.root)
    self.assertEqual(cls, "exit")
    self.assertTrue(sent)
    # vanishing root (r2 review): the root exists at check time so the argv
    # carries --path=, and is removed INSIDE the run handler before the child
    # spawns — removing it before the call would fail root_cwd_ok at check
    # and report False with the positional form instead. The real mechanism
    # shipped in integrations/hermes/tests/test_ct_wisdom_live.py
    # test_match_wisdom_reports_sent_flag_form (~:439-456): a `vanish(cmd, …)`
    # run-patch that os.rmdir's self.root then raises OSError, installed via
    # the file's real `_patch_run` helper.
    with self._patch_run(vanish):  # vanish: remove root, raise OSError — see the shipped test above
        _, cls, sent = ct_wisdom_live.match_wisdom(CT, "q", 2, [], kind="path", cwd=self.root)
    self.assertEqual(cls, "cwd_gone")
    self.assertTrue(sent)
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest integrations/hermes/tests/test_ct_wisdom_live.py -v`
Expected: FAIL — `ValueError: not enough values to unpack` on the new tests.

- [ ] **Step 3: Implement in the Hermes copy**

`integrations/hermes/scripts/ct_wisdom_live.py` — update the docstring's return line, then:

```python
    home = os.path.expanduser("~")
    tail = ["--", text]
    spawn_cwd = home
    sent_flag_form = False
    if kind == "path":
        if ct_wisdom.root_cwd_ok(cwd, ct_path, os.environ):
            tail = ["--path=%s" % text]
            spawn_cwd = cwd
            sent_flag_form = True
    elif kind in ("command", "pattern"):
        tail = ["--%s=%s" % (kind, text)]
        sent_flag_form = True
```

Every return path after argv construction gains the third element:
`return None, "timeout", sent_flag_form` / `return None, "cwd_gone", sent_flag_form` / `return None, "spawn", sent_flag_form` / `return None, "exit", sent_flag_form` / both `parse_error` returns / final `return result, None, sent_flag_form`.

Update the internal caller at line 453: `result, rclass, _sent = match_wisdom(...)`. Update the hermes delivery unpack at `ct_wisdom_activity_delivery.py:330` to `answer, rclass, _sent = ...` (its recompute is removed in Task 4). Update the claude-code and docker-agent live-message unpacks (`ct_wisdom_cc.py:515`, `ct_wisdom_da.py:867`) to add the third variable — at this stage keep their `flag_call` recomputes untouched.

- [ ] **Step 4: Make every test fake honest (r1 review B1)**

Each fake must report the form the real function would — a blind `False` breaks the existing exit-reaction tests, a blind `True` hides Task 4's fix. For each fake in the Files list:

```python
    def match_wisdom(self, path, text, max_n, exclude, kind=None, cwd=None):
        self.calls.append(("match", text, max_n, list(exclude)))
        self.kinds.append((kind, cwd))
        # honest report: same decision as the real ct_wisdom_live.match_wisdom
        sent_flag_form = kind is not None and (
            kind != "path" or ct_wisdom.root_cwd_ok(cwd, path, os.environ))
        if self.fail:
            return None, self.fail, sent_flag_form
        ...
        return {...}, None, sent_flag_form
```

(`ct_wisdom` is imported in each of these test files already — verify per file and import if not.) For lambda / `fake_match =` style fakes, convert to the same honest shape or take `sent_flag_form` as an explicit fixture parameter the test sets.

- [ ] **Step 5: Byte-for-byte sync**

```bash
cp integrations/hermes/scripts/ct_wisdom_live.py integrations/claude-code/scripts/ct_wisdom_live.py
cp integrations/hermes/scripts/ct_wisdom_live.py integrations/docker-agent/scripts/ct_wisdom_live.py
diff integrations/hermes/scripts/ct_wisdom_live.py integrations/claude-code/scripts/ct_wisdom_live.py && echo SYNCED
```

- [ ] **Step 6: Run ALL THREE Python host suites (r1 review B1/M4)**

Run: `python -m pytest integrations/hermes/tests integrations/claude-code/tests integrations/docker-agent/tests -v`
Expected: PASS everywhere. A red Claude Code or Docker Agent suite here is exactly the B1 failure class (CC's `except Exception` at `ct_wisdom_cc.py:1119` masks unpack errors as `hook_failed` skips) — fix the fakes, do not skip.

- [ ] **Step 7: Commit**

```bash
git add integrations/hermes/scripts/ct_wisdom_live.py integrations/claude-code/scripts/ct_wisdom_live.py integrations/docker-agent/scripts/ct_wisdom_live.py integrations/hermes/scripts/ct_wisdom_activity_delivery.py integrations/claude-code/hooks/ct_wisdom_cc.py integrations/docker-agent/hooks/ct_wisdom_da.py integrations/hermes/tests integrations/claude-code/tests integrations/docker-agent/tests
git commit -m "feat(live): match_wisdom reports the sent form (3-tuple); copies synced; test fakes honest"
```

---

### Task 4: Python delivery layers — consume the report, delete the recompute

**Files:**
- Modify: `integrations/claude-code/hooks/ct_wisdom_cc.py:1097–1107` (comment block 1097–1100 + recompute 1098–1107)
- Modify: `integrations/docker-agent/hooks/ct_wisdom_da.py:1061–1071` (comment block 1061–1064 + recompute 1065–1071)
- Modify: `integrations/hermes/scripts/ct_wisdom_activity_delivery.py:326–338`
- Test: `integrations/claude-code/tests/test_activity_cc.py`, `integrations/claude-code/tests/test_activity_delivery_cc.py`, `integrations/docker-agent/tests/test_activity.py`, `integrations/hermes/tests/test_ct_wisdom_activity.py`

**Interfaces:**
- Consumes: Task 3's third tuple element `sent_flag_form`.
- Produces: no signature changes; the local `flag_call` in each hook now comes from the report.

- [ ] **Step 1: Write the failing TOCTOU-consumption tests**

In each host's activity test file, add one test (adapt fixture names to each file):

```python
def test_reaction_uses_reported_form_not_precall_guess(self):
    # The old code's pre-call recompute said flag_call=True (root safe when
    # checked) even when match_wisdom actually sent the positional form. The
    # reported form is False, so neither the target drop nor the breaker
    # charge may happen.
    with mock.patch.object(ct_wisdom_live, "match_wisdom",
                           return_value=(None, "exit", False)):
        out = self._run_activity_delivery(kind="path", root=self.safe_root)
    self.assertEqual(out["reason"], "exit")          # skip class unchanged
    self.assertNotIn("targets_dropped", out)          # no target drop
    self.assertEqual(self.breaker_failures(), 0)      # no breaker charge
```

And the mirror test with `return_value=(None, "exit", True)` asserting the reaction DID happen: `drop_ct_targets` called, forget command spawned, breaker charged once. Patch at the module boundary (`ct_wisdom_live.match_wisdom`) so the test exercises the hook's consumption, not the core.

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest integrations/claude-code/tests/test_activity_cc.py integrations/docker-agent/tests/test_activity.py integrations/hermes/tests/test_ct_wisdom_activity.py -v`
Expected: FAIL — the hooks still recompute `flag_call` before the call and react on the guess.

- [ ] **Step 3: Implement (three sites, same shape)**

Delete the pre-call block in each hook and rewrite the now-stale comment (r1 review m2 — the old comment explains the fallback as invisible; the form is reported now):

```python
        # match_wisdom reports which form it actually sent (3-tuple): a
        # `--path=` match only ran the flags when the root passed the safety
        # check at spawn time; an exit from a positional fallback says nothing
        # about the flags. The report, not a pre-call guess, drives the
        # reaction below.
        result, rclass, flag_call = ct_wisdom_live.match_wisdom(
            path, query, ct_wisdom_activity.ACTIVITY_MAX_PER_STEP, exclude,
            kind=kind, cwd=cwd)
```

The `if rclass == "exit" and flag_call:` reaction below stays byte-identical. Apply to `ct_wisdom_cc.py`, `ct_wisdom_da.py`, and `ct_wisdom_activity_delivery.py` (variable names there: `answer, rclass, flag_call = ...`).

- [ ] **Step 4: Run host suites**

Run: `python -m pytest integrations/claude-code/tests integrations/docker-agent/tests integrations/hermes/tests -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add integrations/claude-code/hooks/ct_wisdom_cc.py integrations/docker-agent/hooks/ct_wisdom_da.py integrations/hermes/scripts/ct_wisdom_activity_delivery.py integrations/claude-code/tests integrations/docker-agent/tests integrations/hermes/tests
git commit -m "feat(hooks): delivery layers consume the reported sent form (TOCTOU fix)"
```

---

### Task 5: DA releases the activity key on the Phase B `find_ct` failure

**Files:**
- Modify: `integrations/docker-agent/hooks/ct_wisdom_da.py` (add `_release_recent_key` near the other store helpers; wire at the Phase B `find_ct` failure, line ~1051–1053)
- Test: `integrations/docker-agent/tests/test_activity.py` (release path), `integrations/docker-agent/tests/test_exactly_once_da.py` (no regression)

**Interfaces:**
- Consumes: DA's existing `locked`, `session_path`, `load_store`, `save_store`, `recent_keys` list field.
- Produces: `_release_recent_key(wdir, sid, key) -> None`. Never raises.

- [ ] **Step 1: Write the failing tests**

```python
def test_capability_missing_releases_activity_key(self):
    # Phase A spent the key; find_ct fails in Phase B (capability_missing):
    # the key must be gone from recent_keys so a later step can retry
    # (spec Test plan item 3's "a later step retries" assertion).
    self._prime_store_with_spent_key(sid="s1", key="k1")
    with mock.patch.object(hook_mod, "find_ct", return_value=(None, "capability_missing")):
        hook_mod.run_hook(self.payload_with_activity())   # adapt to the file's entry point
    cur = self._load_store("s1")
    self.assertNotIn("k1", cur["recent_keys"])
    # and the retry path exists: advance the step first — the same-step guard
    # at ct_wisdom_da.py:1031 skips with step_used otherwise (the step counter
    # only advances in other hook events, lines ~765/~783) — then re-run with
    # find_ct healthy
    self._advance_step("s1")  # bump cur["step"] under the lock, or fire the step-advancing event
    with mock.patch.object(hook_mod, "find_ct", return_value=("/fake/ct", None)):
        hook_mod.run_hook(self.payload_with_activity())
    self.assertTrue(self._activity_ran_for("s1"))     # adapt to the file's observable

def test_release_re-reads_under_lock_and_preserves_concurrent_appends(self):
    # r1 review m1: prime [k1], let a concurrent step append k2, then ONE
    # release call must remove k1 and keep k2 — this exercises the
    # re-read-under-lock path, which a pre-appended release never does.
    self._prime_store_with_spent_key(sid="s1", key="k1")
    with locked(session_path(self.wdir, "s1")):
        cur = load_store(self.wdir, "s1")
        cur["recent_keys"].append("k2")   # concurrent step between Phase A and Phase B
        save_store(self.wdir, "s1", cur)
    hook_mod._release_recent_key(self.wdir, "s1", "k1")
    with locked(session_path(self.wdir, "s1")):
        cur = load_store(self.wdir, "s1")
        self.assertNotIn("k1", cur["recent_keys"])
        self.assertIn("k2", cur["recent_keys"])

def test_release_never_raises_on_missing_store(self):
    hook_mod._release_recent_key(self.wdir, "no-such-session", "k1")  # must not raise
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest integrations/docker-agent/tests/test_activity.py -v`
Expected: FAIL — `_release_recent_key` does not exist; the capability_missing test finds the key still spent.

- [ ] **Step 3: Implement**

Add near the other store helpers in `ct_wisdom_da.py`:

```python
def _release_recent_key(wdir, sid, key):
    """A started activity got no genuine answer: forget its key so a later
    step can try again after an install/upgrade (owner ruling 2026-11-30,
    CC `_release_key` parity). Re-reads the store under the lock and removes
    only `key` if still present, so keys appended by concurrent steps between
    Phase A and Phase B stay intact. Never raises."""
    try:
        with locked(session_path(wdir, sid)):
            cur = load_store(wdir, sid)
            if cur is not None and key in cur["recent_keys"]:
                cur["recent_keys"].remove(key)
                save_store(wdir, sid, cur)
    except Exception:
        logger.debug("wisdom-da: activity key release failed", exc_info=True)
```

Wire it at the Phase B failure (line ~1051–1053), passing the Phase A key variable in scope:

```python
        path, fclass = find_ct(wdir, view, need_match=True)
        if path is None:
            _release_recent_key(wdir, sid, key)
            _skip(view, sid, fclass, channel="activity", record=True, **act_base)
```

Scope note (approved spec): this releases on the `find_ct` failure path (`capability_missing`, `probe_timeout`, `discovery_miss`) — the ruling's exact scope. Release-on-budget/tclass parity with CC was not ruled and stays out.

- [ ] **Step 4: Run DA suites**

Run: `python -m pytest integrations/docker-agent/tests -v`
Expected: PASS (including `test_exactly_once_da.py` untouched-behavior pins).

- [ ] **Step 5: Commit**

```bash
git add integrations/docker-agent/hooks/ct_wisdom_da.py integrations/docker-agent/tests/test_activity.py
git commit -m "fix(da): release the activity key on a find_ct failure (CC parity, #105)"
```

---

### Task 6: Python field-wise leak pins (synthetic Windows-root case)

**Files:**
- Modify: `tests/tools/test_activity_target_vectors.py:190` (replace the single pin; add helper + synthetic case)

**Interfaces:** none (test-only).

- [ ] **Step 1: Write the failing pins (RED by construction)**

Replace the `assertNotIn(world.tmp, repr(a._replace(root=None)))` pin at line 190 with:

```python
                forms = _root_forms(world.tmp)
                # Every field except root, checked dynamically: a future
                # field that carries the root fails here automatically.
                for fname, fval in a._asdict().items():
                    if fname == "root":
                        continue
                    for form in forms:
                        self.assertNotIn(form, str(fval),
                                         "root leaked via field %s (%r)" % (fname, fval))
                masked = a._replace(root=None)
                for form in forms:
                    self.assertNotIn(form, repr(masked))
                    self.assertNotIn(form, str(masked))
```

with a module-level helper:

```python
def _root_forms(root):
    """All textual forms a Windows root can leak in: raw, repr-escaped
    (backslashes doubled), and slash-normalized."""
    return {root, root.replace("\\", "\\\\"), root.replace("\\", "/")}
```

Add a **synthetic unit case** (r1 review M1 — the shared `tests/fixtures/activity_targets.json` vectors carry real POSIX temp roots, so a fixture edit cannot carry the Windows-escaping cases on Linux CI):

```python
    def test_fieldwise_pins_windows_root_synthetic(self):
        # The activity object is constructed directly (not from the shared
        # fixture) so the Windows forms stay distinct on Linux CI.
        win_root = "C:\\tmp\\ww"
        a = act.Activity(<real field set>, verb="ran", target="x", key="k1",
                         line="ran x (_for: x_)", query="x", root=win_root)  # match the real namedtuple's exact fields
        forms = _root_forms(win_root)
        for fname, fval in a._asdict().items():
            if fname == "root":
                continue
            for form in forms:
                self.assertNotIn(form, str(fval), "leak via %s" % fname)
        masked = a._replace(root=None)
        for form in forms:
            self.assertNotIn(form, repr(masked))
            self.assertNotIn(form, str(masked))
        block = act.render_activity_block(
            {"id": "f1", "title": "T", "text": "x", "provenance": "p"}, [], a)
        for form in forms:
            self.assertNotIn(form, block)
```

(Construct with the real `Activity` namedtuple's exact field set — read the activity module and the fixture JSON at `tests/fixtures/activity_targets.json` for real instances.) Keep the existing rendered-block pin in the main loop, checking all three forms against `block`.

- [ ] **Step 2: Run**

Run: `python -m pytest tests/tools/test_activity_target_vectors.py -v`
Expected: PASS (if any pin fires, that is a real leak — stop and report, do not weaken the pin).

- [ ] **Step 3: Commit**

```bash
git add tests/tools/test_activity_target_vectors.py
git commit -m "test(vectors): field-wise leak pins with synthetic Windows-root escaping coverage"
```

---

### Task 7: TS field-wise leak pins (opencode + openclaw twin + core runner)

**Files:**
- Modify: `integrations/opencode/tests/test_wisdom_activity_vectors.ts:196` (replace the single `{ ...a, root: undefined }` pin)
- Modify: `integrations/openclaw/tests/test_activity_vectors.ts` (same pins — the twin the opencode runner's own comment names; r1 review M6)
- Modify: `packages/ct-wisdom-core/tests/activity_vectors.test.ts` (same pins at the core runner)

**Interfaces:** none (test-only).

- [ ] **Step 1: Write the failing pins (all three files, same shape)**

Replace the single pin with dynamic field-wise checks (r1 review M5 — `String({...})` is `"[object Object]"` and hides nested leaks, so pair it with `JSON.stringify(value)`):

```ts
const rootForms = (root: string): string[] =>
  [root, root.replaceAll('\\', '\\\\'), root.replaceAll('\\', '/')];

// inside the loop, where `a` is the activity object and `tmp` the root:
for (const [field, value] of Object.entries(a)) {
  if (field === 'root') continue;
  for (const form of rootForms(tmp)) {
    expect(String(value), `${c.name}: leaked via field ${field}`).not.toContain(form);
    expect(JSON.stringify(value), `${c.name}: leaked (JSON) via field ${field}`).not.toContain(form);
  }
}
const masked = { ...a, root: undefined };
for (const form of rootForms(tmp)) {
  expect(JSON.stringify(masked), c.name).not.toContain(form);
}
```

Add a **synthetic Windows-root unit case** per file (same M1 rationale as Task 6 — the shared fixture carries POSIX roots and the TS runners are `skipIf(win32)`): construct the activity object directly with `root: 'C:\\tmp\\ww'` and run the same three-form field-wise, masked-`JSON.stringify`, and rendered-block checks outside the shared-vector loop. Keep the existing rendered-block pin, checking all three forms against it.

- [ ] **Step 2: Run**

Run: `cd integrations/opencode && npx vitest run tests/test_wisdom_activity_vectors.ts` (repeat: `integrations/openclaw`, `packages/ct-wisdom-core`)
Expected: PASS (a fired pin is a real leak — stop and report).

- [ ] **Step 3: Commit**

```bash
git add integrations/opencode/tests/test_wisdom_activity_vectors.ts integrations/openclaw/tests/test_activity_vectors.ts packages/ct-wisdom-core/tests/activity_vectors.test.ts
git commit -m "test(vectors): field-wise leak pins across opencode, openclaw twin, and core runner"
```

---

### Task 8: Per-adapter env/cwd spawn assertions (adapter unit tests)

**Files:**
- Modify: `integrations/opencode/tests/test_wisdom_activity.ts`, `integrations/openclaw/tests/test_activity.ts`, `integrations/deepseek/tests/test_wisdom_live_adapter.ts`
- (The `tests/host/contract.test.ts` files are real-binary release gates — do NOT add unit assertions there. The spec Addendum records this relocation, r1 review M3/B3.)

**Interfaces:**
- Consumes: each adapter's injected `spawnFn` (record the `SpawnLike` spec it receives).

- [ ] **Step 1: Write the tests (one positive + one negative per adapter)**

In each adapter test file, using that file's existing recording fake spawn:

```ts
it('passes cwd to the spawn for a safe root (positive)', async () => {
  const spawn = recordingSpawn(okMatchOutput); // existing fixture; records every SpawnLike spec
  const adapter = makeAdapter({ spawnFn: spawn });
  await adapter.wisdomMatch('q', 3, [], undefined, { kind: 'path', root: safeRoot });
  const spec = spawn.specs.at(-1)!;
  // r1 review B3: SpawnLike carries no env field — core consumes env for
  // rootCwdOk only. cwd + the --path= argv tail together prove env reached
  // the core safety check: rootCwdOk fails closed without env (root_cwd.ts:45)
  // and a failed check downgrades the argv to the positional tail.
  expect(spec.cwd).toBe(safeRoot);
  expect(spec.args.at(-1)).toBe('--path=q');
});

it('fail-closed negative: env unavailable → no cwd, positional tail', async () => {
  const spawn = recordingSpawn(okMatchOutput);
  const adapter = makeAdapter({ spawnFn: spawn, env: () => undefined }); // spec Test plan item 6
  await adapter.wisdomMatch('q', 3, [], undefined, { kind: 'path', root: safeRoot });
  const spec = spawn.specs.at(-1)!;
  expect(spec.cwd).toBeUndefined();
  expect(spec.args.includes('--path=q')).toBe(false);
});
```

(`recordingSpawn` / `makeAdapter` names follow each file's existing fixtures — read them first and reuse. The negative case needs the adapter's env source injectable, and the shape differs per adapter (r2 review 4): openclaw reads a **getter** (`this.deps.env?.()`, adapter.ts:432), so `env: () => undefined` works there; deepseek and opencode store a **plain value** (`this.env = deps.env`, adapter.ts:210 / :376), so pass `env: undefined` for those two — a function would be truthy and defined, and the negative test would fail against correct code.)

- [ ] **Step 2: Run**

Run each adapter suite. Expected: PASS — all three adapters pass `env`/`cwd` today (deepseek at `adapter.ts:365–370`, opencode/openclaw analogous). If the positive case FAILS, that adapter forgot `env`/`cwd` — a real bug, fix the adapter. If the negative case FAILS, the adapter is not sourcing env through the injectable path — fix the test fixture, not the adapter.

- [ ] **Step 3: Commit**

```bash
git add integrations/opencode/tests integrations/openclaw/tests integrations/deepseek/tests
git commit -m "test(adapters): pin env/cwd spawn delivery for safe-root path matches (+ fail-closed negative)"
```

---

### Task 9: Clean-environment vitest re-run (investigation, spec Addendum)

**Files:**
- Modify: `docs/superpowers/specs/2026-11-30-activity-target-sent-form-design.md` (Addendum only)

- [ ] **Step 1: Re-run both suites in a clean environment** (fresh `HOME`, no dev-host env; r1 review m4 — define the home, take the date at run time):

```bash
clean_home=$(mktemp -d)
env -i HOME="$clean_home" PATH="$PATH" sh -c 'cd integrations/deepseek && npx vitest run' 2>&1 | tee /tmp/deepseek-clean.txt
env -i HOME="$clean_home" PATH="$PATH" sh -c 'cd integrations/opencode && npx vitest run' 2>&1 | tee /tmp/opencode-clean.txt
```

- [ ] **Step 2: Record the counts** in the spec Addendum, dated with the actual re-run date: if the 4+4 environment failures vanish clean, log "host-environment-only, confirmed clean"; if they persist, log them as pre-existing and out of scope. No code changes either way.

- [ ] **Step 3: Commit**

```bash
git add docs/superpowers/specs/2026-11-30-activity-target-sent-form-design.md
git commit -m "docs(spec): record clean-environment vitest re-run counts (#107 item 2)"
```

---

### Task 10: Versions, CHANGELOG, e2e, full suites, caller re-sweep, PR ready

**Files:**
- Modify: `CHANGELOG.md` + `integration.yaml` (`version:`) for every touched integration: hermes, claude-code, docker-agent, opencode, openclaw, deepseek — **plus each TS integration's `package.json` version and the README status row** (r1 review m3; CONTRIBUTING step 7 requires the README row). Check `packages/ct-wisdom-core/package.json` — bump only if the repo's convention versions it.
- Follow CONTRIBUTING steps 5 and 7 exactly.

- [ ] **Step 1: Re-run the caller sweep (r1 review M2 — broader net)** — a `grep -v "def match_wisdom"` filter misses `fake_match =` assignments, lambdas, and `mock.patch` targets; sweep the symbol, not the call:

```bash
grep -rnE "match_wisdom\b" integrations/ tests/ | grep -v "def match_wisdom"
```

Then audit EVERY hit's return arity: production unpacks must consume three elements; every fake (class method, `fake_match =`, lambda, `mock.patch` `return_value`) must return three. Quote the audit table in the PR.

- [ ] **Step 2: Full suites + typecheck**

```bash
python -m pytest tests/ integrations/hermes/tests integrations/claude-code/tests integrations/docker-agent/tests -q
cd packages/ct-wisdom-core && npx vitest run && npm run typecheck && cd ../..
for d in opencode openclaw deepseek; do (cd integrations/$d && npx vitest run && npm run typecheck); done
```

Read real output; quote pass/fail counts in the PR. Known pre-existing 4+4 environment failures must not grow.

- [ ] **Step 3: CONTRIBUTING step 5 — end-to-end run on a scratch profile** (r1 review m8). Run the repo's documented e2e on a scratch brain/profile; record the command and result in the PR.

- [ ] **Step 4: Bump versions + CHANGELOG entries + README row**, commit with explicit adds (no `git add -A`):

```bash
git add integrations/*/CHANGELOG.md integrations/*/integration.yaml integrations/*/package.json README.md
git commit -m "chore(release): version bumps, changelog entries, README row for the sent-form lane"
```

- [ ] **Step 5: PR hygiene** — CI green, CodeRabbit threads resolved (verify claims before acting), independent per-task reviews and a whole-branch review on the strongest model already done during execution, then ask the owner to merge. Keep the PR draft until the owner ask.
