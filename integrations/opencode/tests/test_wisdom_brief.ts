import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { homedir, tmpdir } from 'node:os';
import { mkdtempSync, realpathSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { _resetWisdomStateForTests, renderWisdom, type RecallDeps } from '../src/wisdom.js';

const BRIEF = JSON.stringify({
  schema: 1,
  scope: 'repo',
  scope_reason: null,
  statements: [{ id: 'b1', title: 'Rule one', text: 'always X', source_type: 'user_confirmed', kind: 'rule' }],
  index: { text: 'Areas: alpha' },
});

const shape = (stdout = '') => ({
  status: 0,
  signal: null,
  stdout: Buffer.from(stdout),
  stderr: Buffer.alloc(0),
});

function host() {
  const fn = vi.fn((_cmd: string, args: readonly string[], _opts: object) => {
    if (args[0] === 'wisdom' && args[2] === '--help') return shape();
    if (args[0] === 'wisdom') return shape(BRIEF);
    return shape('Curated Thoughts');
  });
  const brief = () => fn.mock.calls.filter((c) => c[1][0] === 'wisdom' && c[1][2] === '--json');
  return { fn, brief };
}

describe('OpenCode brief cwd (host-level)', () => {
  const tmps: string[] = [];
  beforeEach(() => _resetWisdomStateForTests());
  afterEach(() => {
    for (const d of tmps.splice(0)) rmSync(d, { recursive: true, force: true });
  });
  const CT = process.platform === 'win32' ? 'C:\\x\\ct-real.exe' : '/x/ct-real';
  const deps = (h: ReturnType<typeof host>, o: Partial<RecallDeps>): RecallDeps => ({
    spawnSync: h.fn as never,
    probe: () => 'ok',
    candidates: [CT],
    usable: () => true,
    env: {} as NodeJS.ProcessEnv,
    now: () => 0,
    ...o,
  });

  it('uses the session folder, but a relative or empty brain variable sends it home', () => {
    const cwd = realpathSync(mkdtempSync(join(tmpdir(), 'ct-oc-brief-')));
    tmps.push(cwd);
    const ok = host();
    renderWisdom({ agent: { id: 'ok' } }, deps(ok, { cwd }));
    expect((ok.brief()[0]![2] as { cwd: string }).cwd).toBe(cwd);
    for (const [i, env] of [{ CURATED_BRAIN_DIR: 'rel/brain' }, { CURATED_BRAIN_DB: '' }].entries()) {
      const h = host();
      renderWisdom({ agent: { id: `e${i}` } }, deps(h, { cwd, env: env as NodeJS.ProcessEnv }));
      expect((h.brief()[0]![2] as { cwd: string }).cwd).toBe(homedir());
    }
  });
});
