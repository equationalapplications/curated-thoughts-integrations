import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterAll, describe, expect, it } from 'vitest';

import * as core from '../src/index.js';

describe('rootCwdOk env divergence pin (Fable MINOR 1)', () => {
  const dir = mkdtempSync(join(tmpdir(), 'ct-root-cwd-'));
  const ct = join(dir, 'ct');

  afterAll(() => {
    rmSync(dir, { recursive: true, force: true });
  });

  it('fails closed on env === undefined (TS: the caller cannot prove the brain paths are absolute)', () => {
    expect(core.rootCwdOk(dir, ct, undefined)).toBe(false);
  });

  it('accepts the same root when an explicit env without brain-path vars is given', () => {
    expect(core.rootCwdOk(dir, ct, {})).toBe(true);
  });

  it('still rejects a relative dir with an explicit env (control)', () => {
    expect(core.rootCwdOk('rel/dir', ct, {})).toBe(false);
  });

  it('exports BRAIN_PATH_VARS alongside rootCwdOk, and no longer exports isDir/isFile (the package-root export surface)', () => {
    expect(core.rootCwdOk).toBeDefined();
    expect(core.BRAIN_PATH_VARS).toContain('CURATED_BRAIN_DIR');
    expect(core.BRAIN_PATH_VARS).toContain('CURATED_BRAIN_DB');
    expect(core.BRAIN_PATH_VARS).toContain('CURATED_BRAIN_CONFIG');
    expect('isDir' in core).toBe(false);
    expect('isFile' in core).toBe(false);
  });
});
