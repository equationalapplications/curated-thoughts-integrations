/**
 * root_cwd.ts — the one root safety check shared by `wisdomMatch` (the
 * `--path` working directory) and `briefCwd` (spec
 * 2026-11-28-activity-targets §6.2). A path is spawnable as a working
 * directory only when it is an absolute existing directory, the CT entry
 * point is absolute, and no brain path variable in `env` is set to a
 * non-absolute value (empty included: CT resolves an empty one against the
 * working folder). Anything else downgrades to the positional/home form, so
 * no relative path and no working folder leak into CT's argv or cwd.
 */

import { statSync } from 'node:fs';
import { isAbsolute } from 'node:path';

/** Brain path variables whose values must be absolute for a spawnable root. */
export const BRAIN_PATH_VARS: readonly string[] = [
  'CURATED_BRAIN_DIR',
  'CURATED_BRAIN_DB',
  'CURATED_BRAIN_CONFIG',
];

export function isDir(path: string): boolean {
  try {
    return statSync(path).isDirectory();
  } catch {
    return false;
  }
}

export function isFile(path: string): boolean {
  try {
    return statSync(path).isFile();
  } catch {
    return false;
  }
}

/**
 * True when `dir` may be used as the child's working directory: an absolute
 * existing directory, an absolute `ctPath`, and `env` present with no brain
 * path variable set to a non-absolute value. `env === undefined` is unsafe
 * (the caller cannot prove the brain paths are absolute).
 */
export function rootCwdOk(dir: unknown, ctPath: unknown, env: NodeJS.ProcessEnv | undefined): boolean {
  if (env === undefined) return false;
  if (typeof dir !== 'string' || !dir) return false;
  if (!isAbsolute(dir) || !isDir(dir)) return false;
  if (typeof ctPath !== 'string' || !isAbsolute(ctPath)) return false;
  for (const name of BRAIN_PATH_VARS) {
    const value = env[name];
    if (value !== undefined && !(typeof value === 'string' && isAbsolute(value))) return false;
  }
  return true;
}
