/**
 * brief.ts — `ct wisdom brief --json` client pieces (port of the label and
 * brief helpers in `integrations/hermes/scripts/ct_wisdom.py`).
 */

import { statSync } from 'node:fs';
import { isAbsolute } from 'node:path';
import { validId } from './ledger.js';

export const PROVENANCE_VOCAB: readonly string[] = [
  'librarian_inferred',
  'user_stated',
  'user_confirmed',
  'immutable_document',
];
export const FACT_KINDS: readonly string[] = ['rule', 'decision', 'lesson', 'trap'];

export const BRIEF_ARGS: readonly string[] = ['wisdom', 'brief', '--json'];
export const BRIEF_PROBE_ARGS: readonly string[] = ['wisdom', 'brief', '--help'];
export const BRIEF_SCHEMA = 1;
export const BRIEF_TIMEOUT_MS = 5000;
export const BRAIN_PATH_VARS: readonly string[] = [
  'CURATED_BRAIN_DIR',
  'CURATED_BRAIN_DB',
  'CURATED_BRAIN_CONFIG',
];

/** ` (provenance: P)` + (` (kind: K)` if K valid); out-of-vocab provenance -> unlabeled. */
export function labelSuffix(provenance: unknown, kind: unknown): string {
  // The allowlist is checked against the trimmed RAW value: sanitizing first
  // could splice a forged marker out of the middle of a value into a valid one.
  const p = typeof provenance === 'string' ? provenance.trim() : '';
  const k = typeof kind === 'string' ? kind.trim() : '';
  let out = ` (provenance: ${PROVENANCE_VOCAB.includes(p) ? p : 'unlabeled'})`;
  if (FACT_KINDS.includes(k)) out += ` (kind: ${k})`;
  return out;
}

export interface BriefEntry {
  id: string;
  title: string;
  text: string;
  source_type?: string;
  kind?: string;
}

export interface Brief {
  scope: string;
  entries: BriefEntry[];
  index: string;
}

/** Parse `ct wisdom brief --json` stdout; null on malformed JSON or wrong schema. */
export function parseBrief(stdout: string): Brief | null {
  let data: unknown;
  try {
    data = JSON.parse(stdout);
  } catch {
    return null;
  }
  if (typeof data !== 'object' || data === null || Array.isArray(data)) return null;
  const d = data as Record<string, unknown>;
  if (d.schema !== BRIEF_SCHEMA) return null;
  if (!Array.isArray(d.statements)) return null;
  if (typeof d.scope !== 'string') return null;
  const entries: BriefEntry[] = [];
  for (const st of d.statements) {
    if (typeof st !== 'object' || st === null || Array.isArray(st)) continue;
    const s = st as Record<string, unknown>;
    if (!validId(s.id)) continue;
    const title = typeof s.title === 'string' ? s.title : '';
    const text = typeof s.text === 'string' ? s.text : '';
    if (!title.trim() && !text.trim()) continue;
    const entry: BriefEntry = { id: s.id, title, text };
    if (typeof s.source_type === 'string') entry.source_type = s.source_type;
    if (typeof s.kind === 'string') entry.kind = s.kind;
    entries.push(entry);
  }
  const idx = d.index as { text?: unknown } | null | undefined;
  const indexText = typeof idx === 'object' && idx !== null ? idx.text : undefined;
  return { scope: d.scope, entries, index: typeof indexText === 'string' ? indexText : '' };
}

function isDir(path: string): boolean {
  try {
    return statSync(path).isDirectory();
  } catch {
    return false;
  }
}

/**
 * The folder to spawn `ct wisdom brief` in: the session folder only when it
 * is an absolute existing directory, `ctPath` is absolute and no brain path
 * variable in `env` is set to a non-absolute value (empty included: CT
 * resolves an empty one against the working folder); else `home`.
 */
export function briefCwd(
  sessionCwd: string | null,
  ctPath: string,
  env: NodeJS.ProcessEnv,
  home: string,
): string {
  if (typeof sessionCwd !== 'string' || !sessionCwd) return home;
  if (!isAbsolute(sessionCwd) || !isDir(sessionCwd)) return home;
  if (typeof ctPath !== 'string' || !isAbsolute(ctPath)) return home;
  for (const name of BRAIN_PATH_VARS) {
    const value = env?.[name];
    if (value !== undefined && !(typeof value === 'string' && isAbsolute(value))) return home;
  }
  return sessionCwd;
}

/**
 * Class of a failed brief spawn: ENOENT while `cwd` (not home) has vanished
 * is transient ('exit'); everything else is 'spawn'.
 */
export function classifyBriefSpawnError(err: unknown, cwd: string, home: string): 'exit' | 'spawn' {
  const code = (err as { code?: unknown } | null | undefined)?.code;
  if (code === 'ENOENT' && cwd !== home && !isDir(cwd)) return 'exit';
  return 'spawn';
}
