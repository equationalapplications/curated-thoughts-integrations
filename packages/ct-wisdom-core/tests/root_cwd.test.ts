import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterAll, describe, expect, it } from 'vitest';

import { BRAIN_PATH_VARS, rootCwdOk } from '../src/root_cwd.js';

describe('rootCwdOk env divergence pin (Fable MINOR 1)', () => {
  const dir = mkdtempSync(join(tmpdir(), 'ct-root-cwd-'));
  const ct = join(dir, 'ct');

  afterAll(() => {
    rmSync(dir, { recursive: true, force: true });
  });

  it('fails closed on env === undefined (TS: the caller cannot prove the brain paths are absolute)', () => {
    expect(rootCwdOk(dir, ct, undefined)).toBe(false);
  });

  it('accepts the same root when an explicit env without brain-path vars is given', () => {
    expect(rootCwdOk(dir, ct, {})).toBe(true);
  });

  it('still rejects a relative dir with an explicit env (control)', () => {
    expect(rootCwdOk('rel/dir', ct, {})).toBe(false);
  });

  it('exports BRAIN_PATH_VARS alongside rootCwdOk (the package-root export surface)', () => {
    expect(BRAIN_PATH_VARS).toContain('CURATED_BRAIN_DIR');
    expect(BRAIN_PATH_VARS).toContain('CURATED_BRAIN_DB');
    expect(BRAIN_PATH_VARS).toContain('CURATED_BRAIN_CONFIG');
  });
});
