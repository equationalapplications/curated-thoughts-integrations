# Activity targets: sent-form reporting, DA key release, leak pins — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `match_wisdom` / TS `wisdomMatch` report which match form they actually sent, have every call site consume the report instead of recomputing, align Docker Agent's `capability_missing` key lifecycle with CC/Hermes (release), and close the activity leak-pin blind spots.

**Architecture:** One decision point per ecosystem stays where it is (Python `root_cwd_ok` inside `match_wisdom`; TS `rootCwdOk` inside `wisdomMatch`); the decision gains a report channel (third tuple element / `sentFlagForm` return field). Delivery layers switch from pre-call recompute to the report. DA gains a lock-safe release path for the activity key. Tests pin leaks field-wise with Windows-escaping coverage.

**Tech Stack:** Python 3 (pytest, no new deps), TypeScript (vitest for units; bun only for the real-binary contract gates, untouched), no new packages.

**Spec:** `docs/superpowers/specs/2026-11-30-activity-target-sent-form-design.md` (Approved, owner 2026-11-30; carries the #105 ruling and approval fixes 1–4)

## Global Constraints

- Branch: `spec/104-activity-target-sent-form`. No force-push, ever.
- Python `ct_wisdom_live.py` and `ct_wisdom.py` exist as three byte-for-byte copies (hermes, claude-code, docker-agent): **edit the Hermes copy first, then `cp` byte-for-byte to the other two.** Never edit the copies independently.
- Host reset rules stay: deepseek resets on any `timeout_or_exit`; opencode/openclaw reset only on a true flag-form call (now via `sentFlagForm`); Python hosts gate the target-drop/breaker reaction on the reported `sent_flag_form`.
- `sent_flag_form` is true only when the spawned argv carried `--<kind>=<text>`: true for `kind` in `("command", "pattern")` unconditionally, true for `kind == "path"` only when `root_cwd_ok` held, false when `kind` is None.
- DA release must re-read state under the store lock and remove only the target key if still present (preserve concurrent appends between Phase A and Phase B). Never raise.
- #106 (windows-runner flake) is out of scope: do not touch the DA randomized exactly-once test's timing design.
- No secret values anywhere; scratch brains only; `Closes #N` lines per resolved issue in the PR body.
- Reaction contract unchanged: on `exit` with a true flag-form report → `drop_ct_targets` + target forget + one breaker charge; every other failure class keeps its existing path.

---

### Task 1: TS core — `wisdomMatch` reports `sentFlagForm`

**Files:**
- Modify: `packages/ct-wisdom-core/src/match.ts:150-188` (the `wisdomMatch` function)
- Test: `packages/ct-wisdom-core/tests/match_targets.test.ts`

**Interfaces:**
- Produces: `wisdomMatch` returns `Promise<{ outcome: MatchOutcome; result?: WisdomMatchResult; sentFlagForm: boolean }>`. Every later TS task relies on `sentFlagForm` being present on every return path.

- [ ] **Step 1: Write the failing truth-table tests**

Add to `packages/ct-wisdom-core/tests/match_targets.test.ts` (reuse the file's existing fake `spawnFn`/fixture helpers):

```ts
describe('wisdomMatch sentFlagForm', () => {
  const safeRoot = makeTempDir(); // reuse the file's existing temp-dir helper
  const baseOpts = { kind: 'path' as const, cwd: safeRoot, env: { CURATED_BRAIN_DIR: '/b', CURATED_BRAIN_DB: '/b/db', CURATED_BRAIN_CONFIG: '/b/c' } };

  it('reports true for a safe path root', async () => {
    const res = await wisdomMatch(FAKE_CT, 'q', 3, [], okSpawn, undefined, baseOpts);
    expect(res.sentFlagForm).toBe(true);
  });

  it('reports false when env is undefined (fail closed)', async () => {
    const res = await wisdomMatch(FAKE_CT, 'q', 3, [], okSpawn, undefined, { kind: 'path', cwd: safeRoot });
    expect(res.sentFlagForm).toBe(false);
  });

  it('reports false for a missing root dir', async () => {
    const res = await wisdomMatch(FAKE_CT, 'q', 3, [], okSpawn, undefined, { ...baseOpts, cwd: join(safeRoot, 'gone') });
    expect(res.sentFlagForm).toBe(false);
  });

  it('reports false when kind is absent', async () => {
    const res = await wisdomMatch(FAKE_CT, 'q', 3, [], okSpawn, undefined, undefined);
    expect(res.sentFlagForm).toBe(false);
  });

  it('reports true for command and pattern kinds unconditionally', async () => {
    for (const kind of ['command', 'pattern'] as const) {
      const res = await wisdomMatch(FAKE_CT, 'q', 3, [], okSpawn, undefined, { kind });
      expect(res.sentFlagForm).toBe(true);
    }
  });

  it('reports false when the root vanishes before spawn (TOCTOU)', async () => {
    const root = makeTempDir();
    const res = await wisdomMatch(FAKE_CT, 'q', 3, [], okSpawn, undefined, { ...baseOpts, cwd: root });
    rmSync(root, { recursive: true, force: true });
    expect(res.sentFlagForm).toBe(false);
  });
});
```

(Names `makeTempDir`, `okSpawn`, `FAKE_CT` must match the helpers already in that test file — read the file first and reuse its exact names; do not invent parallel helpers.)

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

- [ ] **Step 4: Run core suite**

Run: `cd packages/ct-wisdom-core && npx vitest run`
Expected: PASS (existing suites keep passing — the added field is additive).

- [ ] **Step 5: Commit**

```bash
git add packages/ct-wisdom-core/src/match.ts packages/ct-wisdom-core/tests/match_targets.test.ts
git commit -m "feat(core): wisdomMatch reports the sent match form (sentFlagForm)"
```

---

### Task 2: TS adapters — consume `sentFlagForm`

**Files:**
- Modify: `integrations/openclaw/src/wisdom/adapter.ts:445` (reset condition) and its `wisdomMatch` declared return type (~line 411)
- Modify: `integrations/opencode/src/wisdom-live/adapter.ts:698` (reset condition) and its declared return type (~line 651)
- Modify: `integrations/deepseek/src/wisdom-live/adapter.ts:320` (declared return type only; reset at line 381 stays unconditional)
- Test: `integrations/openclaw/tests/test_activity.ts` (or the file that already drives `adapter.wisdomMatch` with a fake spawn), `integrations/opencode/tests/test_wisdom_activity.ts`, `integrations/deepseek/tests/test_wisdom_live_adapter.ts`

**Interfaces:**
- Consumes: Task 1's `sentFlagForm: boolean` on the core return.
- Produces: adapter `wisdomMatch` returns the core result unchanged (pass-through). No new names.

- [ ] **Step 1: Write the failing reset-narrowing tests**

In each of opencode/openclaw's existing adapter test files, add two cases (adapt names to each file's existing fake-spawn fixtures):

```ts
it('positional fallback timeout does NOT reset capability or target flags', async () => {
  // target present (opts defined) but root unsafe → core sent positional form
  const adapter = makeAdapterWithFlagsAdvertised(); // existing fixture: targetFlags latched on
  const res = await adapter.wisdomMatch('q', 3, [], undefined, { kind: 'path', root: unsafeRoot });
  expect(res.outcome).toBe('timeout_or_exit');
  expect(res.sentFlagForm).toBe(false);
  expect(adapter.capabilityStillAdvertised()).toBe(true); // expose or assert via next call's probe count
});

it('true flag-form timeout still resets capability and target flags', async () => {
  const adapter = makeAdapterWithFlagsAdvertised();
  const res = await adapter.wisdomMatch('q', 3, [], undefined, { kind: 'path', root: safeRoot });
  expect(res.outcome).toBe('timeout_or_exit');
  expect(res.sentFlagForm).toBe(true);
  expect(adapter.capabilityStillAdvertised()).toBe(false); // next call re-probes
});
```

The "capability still advertised" assertion must use the pattern already used by that file's existing reset tests (probe-count on the fake spawn, or a public latch accessor). DeepSeek gains one test: **any** `timeout_or_exit` resets, flag form or not (unchanged pin, now asserted explicitly alongside `sentFlagForm` in the result).

- [ ] **Step 2: Run to verify failure**

Run: `cd integrations/opencode && npx vitest run tests/test_wisdom_activity.ts` (repeat for openclaw, deepseek)
Expected: FAIL — current code resets on `opts !== undefined` regardless of form.

- [ ] **Step 3: Implement**

opencode (`adapter.ts:698`) and openclaw (`adapter.ts:445`) — replace the reset condition:

```ts
if (opts !== undefined && res.sentFlagForm && res.outcome === 'timeout_or_exit' && !signal?.aborted) {
```

Update each adapter's declared `wisdomMatch` return type to the core shape (add `sentFlagForm: boolean`). Update the openclaw comment above line 445 (lines 436–444): the over-reset rationale is replaced by "reset only when the flag form was actually sent; a positional fallback timeout no longer implicates the flags (approved spec 2026-11-30 §Rule 3)". deepseek: update only the declared return type; leave line 381's condition untouched.

- [ ] **Step 4: Run all three adapter suites + core**

Run: `npx vitest run` in `packages/ct-wisdom-core`, `integrations/opencode`, `integrations/openclaw`, `integrations/deepseek`
Expected: PASS except the known 4+4 dev-host environment isolation failures in deepseek/opencode (pre-existing; Task 9 addresses the clean-env record). Count and quote them; they must not grow.

- [ ] **Step 5: Commit**

```bash
git add integrations/openclaw/src/wisdom/adapter.ts integrations/opencode/src/wisdom-live/adapter.ts integrations/deepseek/src/wisdom-live/adapter.ts integrations/openclaw/tests integrations/opencode/tests integrations/deepseek/tests
git commit -m "feat(adapters): reset on the reported sent form; deepseek stays unconditional"
```

---

### Task 3: Python core — `match_wisdom` returns a 3-tuple (Hermes copy first, then sync)

**Files:**
- Modify: `integrations/hermes/scripts/ct_wisdom_live.py:159-230` (`match_wisdom`) and `:453` (internal caller)
- Modify: `integrations/hermes/scripts/ct_wisdom_activity_delivery.py:330` (unpack only; consumption changes in Task 4)
- Modify: `integrations/claude-code/hooks/ct_wisdom_cc.py:515` and `integrations/docker-agent/hooks/ct_wisdom_da.py:867` (unpack only)
- Modify (byte-for-byte copies): `integrations/claude-code/scripts/ct_wisdom_live.py`, `integrations/docker-agent/scripts/ct_wisdom_live.py`
- Test: `integrations/hermes/tests/test_ct_wisdom_live.py` (all `result, cls =` unpacks)

**Interfaces:**
- Produces: `match_wisdom(ct_path, text, max_n, exclude, kind=None, cwd=None) -> (result | None, failure_class | None, sent_flag_form: bool)`. Tasks 4 and 5 consume the third element.

- [ ] **Step 1: Write the failing truth-table tests**

In `integrations/hermes/tests/test_ct_wisdom_live.py`, next to the existing `kind="path"` tests (lines ~302–430), add (reuse the file's `CT` fake and root fixtures):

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
    # failure paths carry the report too (exit with safe root)
    _, cls, sent = ct_wisdom_live.match_wisdom(FAILING_CT, "q", 2, [], kind="path", cwd=self.root)
    self.assertEqual(cls, "exit")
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

- [ ] **Step 4: Byte-for-byte sync**

```bash
cp integrations/hermes/scripts/ct_wisdom_live.py integrations/claude-code/scripts/ct_wisdom_live.py
cp integrations/hermes/scripts/ct_wisdom_live.py integrations/docker-agent/scripts/ct_wisdom_live.py
diff integrations/hermes/scripts/ct_wisdom_live.py integrations/claude-code/scripts/ct_wisdom_live.py && echo SYNCED
```

- [ ] **Step 5: Run hermes suite**

Run: `python -m pytest integrations/hermes/tests/ -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add integrations/hermes/scripts/ct_wisdom_live.py integrations/claude-code/scripts/ct_wisdom_live.py integrations/docker-agent/scripts/ct_wisdom_live.py integrations/hermes/scripts/ct_wisdom_activity_delivery.py integrations/claude-code/hooks/ct_wisdom_cc.py integrations/docker-agent/hooks/ct_wisdom_da.py integrations/hermes/tests/test_ct_wisdom_live.py
git commit -m "feat(live): match_wisdom reports the sent form (3-tuple); copies synced"
```

---

### Task 4: Python delivery layers — consume the report, delete the recompute

**Files:**
- Modify: `integrations/claude-code/hooks/ct_wisdom_cc.py:1098–1107`
- Modify: `integrations/docker-agent/hooks/ct_wisdom_da.py:1062–1071`
- Modify: `integrations/hermes/scripts/ct_wisdom_activity_delivery.py:326–338`
- Test: `integrations/claude-code/tests/test_activity_cc.py`, `integrations/claude-code/tests/test_activity_delivery_cc.py`, `integrations/docker-agent/tests/test_activity.py`, `integrations/hermes/tests/test_ct_wisdom_activity.py`

**Interfaces:**
- Consumes: Task 3's third tuple element `sent_flag_form`.
- Produces: no signature changes; the local `flag_call` in each hook now comes from the report.

- [ ] **Step 1: Write the failing TOCTOU-consumption tests**

In each host's activity test file, add one test (adapt fixture names to each file):

```python
def test_reaction_uses_reported_form_not_precall_guess(self):
    # kind="path", root deleted AFTER match_wisdom built its argv but the
    # call still fails with "exit": the old code's pre-call recompute said
    # flag_call=True (root was safe when checked) and would drop targets and
    # charge the breaker for a positional failure. The reported form is
    # False, so neither may happen.
    with mock.patch.object(ct_wisdom_live, "match_wisdom",
                           return_value=(None, "exit", False)):
        # activity_targets() succeeds; kind resolves to "path"; root exists
        # at recompute time but is removed before the patched call runs:
        out = self._run_activity_delivery_with_root_removed_midflight()
    self.assertEqual(out["reason"], "exit")          # skip class unchanged
    self.assertNotIn("targets_dropped", out)          # no target drop
    self.assertEqual(self.breaker_failures(), 0)      # no breaker charge
```

And the mirror test with `return_value=(None, "exit", True)` asserting the reaction DID happen: `drop_ct_targets` called, forget command spawned, breaker charged once. Patch at the module boundary (`ct_wisdom_live.match_wisdom`) so the test exercises the hook's consumption, not the core.

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest integrations/claude-code/tests/test_activity_cc.py integrations/docker-agent/tests/test_activity.py integrations/hermes/tests/test_ct_wisdom_activity.py -v`
Expected: FAIL — the hooks still recompute `flag_call` before the call and react on the guess.

- [ ] **Step 3: Implement (three sites, same shape)**

Delete the pre-call block in each hook:

```python
        # DELETED (reported by match_wisdom now):
        # flag_call = kind is not None and (kind != "path"
        #                                   or ct_wisdom.root_cwd_ok(cwd, path, os.environ))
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
    # the key must be gone from recent_keys so a later step can retry.
    self._prime_store_with_spent_key(sid="s1", key="k1")
    with mock.patch.object(hook_mod, "find_ct", return_value=(None, "capability_missing")):
        hook_mod.run_hook(self.payload_with_activity())   # adapt to the file's entry point
    cur = self._load_store("s1")
    self.assertNotIn("k1", cur["recent_keys"])

def test_release_preserves_concurrent_appends(self):
    # keys appended between Phase A and Phase B stay; only the target key goes
    self._prime_store_with_spent_key(sid="s1", key="k1")
    hook_mod._release_recent_key(self.wdir, "s1", "k1")
    with locked(session_path(self.wdir, "s1")):
        cur = load_store(self.wdir, "s1")
        cur["recent_keys"].append("k2")   # concurrent step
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

### Task 6: Python field-wise leak pins

**Files:**
- Modify: `tests/tools/test_activity_target_vectors.py:190` (replace the single pin)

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

Extend the loop's root fixture so at least one case carries a Windows-style root (`C:\tmp\ww` — backslashes literal). Keep the existing rendered-block pin, but check all three forms against `block`.

- [ ] **Step 2: Run**

Run: `python -m pytest tests/tools/test_activity_target_vectors.py -v`
Expected: PASS (if any pin fires, that is a real leak — stop and report, do not weaken the pin).

- [ ] **Step 3: Commit**

```bash
git add tests/tools/test_activity_target_vectors.py
git commit -m "test(vectors): field-wise leak pins with Windows escaping coverage"
```

---

### Task 7: TS field-wise leak pins (opencode vectors)

**Files:**
- Modify: `integrations/opencode/tests/test_wisdom_activity_vectors.ts:196` (replace the single `{ ...a, root: undefined }` pin)

**Interfaces:** none (test-only).

- [ ] **Step 1: Write the failing pins**

Replace the pin at line 196 with:

```ts
const rootForms = (root: string): string[] =>
  [root, root.replaceAll('\\', '\\\\'), root.replaceAll('\\', '/')];

// inside the loop, where `a` is the activity object and `tmp` the root:
for (const [field, value] of Object.entries(a)) {
  if (field === 'root') continue;
  for (const form of rootForms(tmp)) {
    expect(String(value), `${c.name}: leaked via field ${field}`).not.toContain(form);
  }
}
const masked = { ...a, root: undefined };
for (const form of rootForms(tmp)) {
  expect(JSON.stringify(masked), c.name).not.toContain(form);
}
```

Extend the case fixtures with a Windows-style root (`C:\\tmp\\ww`). Keep the existing rendered-block pin and check all three forms against it.

- [ ] **Step 2: Run**

Run: `cd integrations/opencode && npx vitest run tests/test_wisdom_activity_vectors.ts`
Expected: PASS (a fired pin is a real leak — stop and report).

- [ ] **Step 3: Commit**

```bash
git add integrations/opencode/tests/test_wisdom_activity_vectors.ts
git commit -m "test(opencode): field-wise leak pins with Windows escaping coverage"
```

---

### Task 8: Per-adapter env/cwd spawn assertions

**Files:**
- Modify: `integrations/opencode/tests/test_wisdom_activity.ts`, `integrations/openclaw/tests/test_activity.ts`, `integrations/deepseek/tests/test_wisdom_live_adapter.ts`
- (The `tests/host/contract.test.ts` files are real-binary release gates — do NOT add unit assertions there.)

**Interfaces:**
- Consumes: each adapter's injected `spawnFn` (record the `SpawnLike` spec it receives).

- [ ] **Step 1: Write the failing tests (one per adapter)**

In each adapter test file, using that file's existing recording fake spawn:

```ts
it('passes env and cwd to the spawn for a safe root', async () => {
  const spawn = recordingSpawn(okMatchOutput); // existing fixture; records every SpawnLike spec
  const adapter = makeAdapter({ spawnFn: spawn });
  await adapter.wisdomMatch('q', 3, [], undefined, { kind: 'path', root: safeRoot });
  const spec = spawn.specs.at(-1)!;
  expect(spec.cwd).toBe(safeRoot);
  expect(spec.env).toBeDefined();   // rootCwdOk fails closed on env === undefined
});
```

(`recordingSpawn` / `makeAdapter` names follow each file's existing fixtures — read them first and reuse.)

- [ ] **Step 2: Run to verify current behavior**

Run each adapter suite. Expected: these should PASS already (all three adapters pass `env`/`cwd` today — deepseek at `adapter.ts:365–370`, opencode/openclaw analogous). The test's job is to pin the behavior: if one FAILS, that adapter forgot `env`/`cwd` — that is a real bug, fix the adapter, not the test.

- [ ] **Step 3: Commit**

```bash
git add integrations/opencode/tests integrations/openclaw/tests integrations/deepseek/tests
git commit -m "test(adapters): pin env/cwd spawn delivery for safe-root path matches"
```

---

### Task 9: Clean-environment vitest re-run (investigation, spec Addendum)

**Files:**
- Modify: `docs/superpowers/specs/2026-11-30-activity-target-sent-form-design.md` (Addendum only)

- [ ] **Step 1: Re-run both suites in a clean environment** (fresh `HOME`/`TMPDIR`, no dev-host env):

```bash
env -i HOME="$clean_home" PATH="$PATH" sh -c 'cd integrations/deepseek && npx vitest run' 2>&1 | tee /tmp/deepseek-clean.txt
env -i HOME="$clean_home" PATH="$PATH" sh -c 'cd integrations/opencode && npx vitest run' 2>&1 | tee /tmp/opencode-clean.txt
```

- [ ] **Step 2: Record the counts** in the spec Addendum: if the 4+4 environment failures vanish clean, log "host-environment-only, confirmed clean on 2026-11-30"; if they persist, log them as pre-existing and out of scope. No code changes either way.

- [ ] **Step 3: Commit**

```bash
git add docs/superpowers/specs/2026-11-30-activity-target-sent-form-design.md
git commit -m "docs(spec): record clean-environment vitest re-run counts (#107 item 2)"
```

---

### Task 10: Versions, CHANGELOG, full suites, caller re-sweep, PR ready

**Files:**
- Modify: `CHANGELOG.md` + `integration.yaml` (`version:`) for every touched integration: hermes, claude-code, docker-agent, opencode, openclaw, deepseek; plus `packages/ct-wisdom-core`'s package version if the repo versions it (check `packages/ct-wisdom-core/package.json` — bump only if the repo's convention versions it).
- Follow CONTRIBUTING step 7 exactly (one bump + one CHANGELOG entry per integration).

- [ ] **Step 1: Re-run the caller sweep** — the grep from the spec must return zero two-tuple unpacks left:

```bash
grep -rn "match_wisdom(" integrations/ tests/ | grep -v "def match_wisdom" | grep -v "_sent\|, flag_call\|, sent"
```

Expected: only calls whose unpack consumes the third element remain. Quote the output in the PR.

- [ ] **Step 2: Full suites**

```bash
python -m pytest tests/ integrations/hermes/tests integrations/claude-code/tests integrations/docker-agent/tests -q
cd packages/ct-wisdom-core && npx vitest run && cd ../..
cd integrations/opencode && npx vitest run; cd ../openclaw && npx vitest run; cd ../deepseek && npx vitest run
```

Read real output; quote pass/fail counts in the PR. Known pre-existing 4+4 environment failures must not grow.

- [ ] **Step 3: Bump versions + CHANGELOG entries**, commit:

```bash
git add -A && git commit -m "chore(release): version bumps and changelog entries for the sent-form lane"
```

- [ ] **Step 4: PR hygiene** — CI green, CodeRabbit threads resolved (verify claims before acting), independent per-task reviews and a whole-branch review on the strongest model already done during execution, then ask the owner to merge. Keep the PR draft until the owner ask.
