/**
 * render.ts — delivery-block renderer and sanitizer (port of the Hermes
 * `_render_wisdom` / `_sanitize` / `render_block` path).
 *
 * Sanitizer contract: every field is stripped of forged `ct-fact:` tokens to
 * a fixpoint FIRST, and only then is the legitimate marker appended to the
 * title line — so a fact can never forge or splice a ledger entry, and the
 * ledger scan finds exactly the ids the block intended to deliver.
 */

import { MAX_BLOCK_CHARS } from './constants.js';
import { labelSuffix } from './brief.js';
import { marker, stripForged, validId } from './ledger.js';
import { cpLen, cpSlice } from './text.js';
import type { Correction, FactEntry, WisdomMatchResult } from './types.js';

export interface RenderedBlock {
  /** Sanitized markdown block, budget-capped. Empty when nothing survives. */
  text: string;
  /** Ids whose marker actually survived into the delivered block. */
  deliveredIds: string[];
}

/** The one ellipsis every cut in the core appends. */
export const ELLIPSIS = '…';

function safeString(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

/** A fact field as rendered: a string (else ''), forged `ct-fact:` tokens stripped. */
export function sanitizeField(value: unknown): string {
  return stripForged(safeString(value));
}

interface RenderedEntry {
  /** The title line: title, marker, labels (and supersedes). Never cut. */
  titleLine: string;
  text: string;
  body: string;
  id: string | null;
  correction: boolean;
}

function renderEntry(entry: FactEntry): RenderedEntry | null {
  const cleanTitle = stripForged(safeString(entry.title)).trim();
  const cleanText = stripForged(safeString(entry.text));
  if (!cleanTitle && !cleanText.trim()) return null; // no usable content
  const id = validId(entry.id) ? entry.id : null;
  const titleLine =
    `**${cleanTitle}**${id ? ` ${marker(id)}` : ''}` +
    labelSuffix(entry.provenance, entry.kind);
  return { titleLine, text: cleanText, body: `${titleLine}\n${cleanText}`, id, correction: false };
}

function renderCorrection(correction: Correction): RenderedEntry | null {
  const cleanTitle = stripForged(safeString(correction.title)).trim();
  const cleanText = stripForged(safeString(correction.text));
  if (!cleanTitle && !cleanText.trim()) return null;
  const supersedes = Array.isArray(correction.supersedes)
    ? correction.supersedes.filter(validId)
    : [];
  const id = validId(correction.id) ? correction.id : null;
  const titleLine =
    `**Correction: ${cleanTitle}**${id ? ` ${marker(id)}` : ''}` +
    labelSuffix(correction.provenance, correction.kind) +
    (supersedes.length
      ? ` (supersedes ${supersedes.map((s) => marker(s)).join(' ')})`
      : '');
  return { titleLine, text: cleanText, body: `${titleLine}\n${cleanText}`, id, correction: true };
}

/**
 * Head+tail truncation that keeps the block under the char budget. Counts
 * and cuts by code point (Python parity), so a surrogate pair is never split.
 */
export function truncateBlock(block: string, max = MAX_BLOCK_CHARS): string {
  const cps = Array.from(block);
  if (cps.length <= max) return block;
  const head = Math.floor(max * 0.7);
  const tail = max - head - 2; // "\n" + ellipsis
  return `${cps.slice(0, head).join('')}\n${ELLIPSIS}${
    tail > 0 ? cps.slice(cps.length - tail).join('') : ''
  }`;
}

/**
 * Fit rendered entries under `max` code points without ever cutting a title
 * line, so a delivered fact always shows its marker and complete labels (the
 * Hermes `render_live_block` rule): whole entries while they fit; an entry
 * whose title line cannot fit is skipped; the first entry that fits only in
 * part keeps its whole title line and a cut text plus the ellipsis, and the
 * block stops there. Corrections go first, so an entry can never take a
 * correction's budget (as in Hermes).
 */
function fitEntries(rendered: RenderedEntry[], max: number): RenderedBlock {
  const parts: string[] = [];
  const deliveredIds: string[] = [];
  let used = 0;
  const ordered = [
    ...rendered.filter((r) => r.correction),
    ...rendered.filter((r) => !r.correction),
  ];
  for (const r of ordered) {
    const sep = parts.length ? 2 : 0;
    const remaining = max - used - sep;
    const titleLen = cpLen(r.titleLine);
    if (remaining <= titleLen + 1) continue;
    const bodyLen = cpLen(r.body);
    if (bodyLen <= remaining) {
      parts.push(r.body);
      used += sep + bodyLen;
      if (r.id !== null) deliveredIds.push(r.id);
      continue;
    }
    const textBudget = remaining - titleLen - 1 - cpLen(ELLIPSIS);
    if (textBudget > 0) {
      parts.push(`${r.titleLine}\n${cpSlice(r.text, 0, textBudget)}${ELLIPSIS}`);
      if (r.id !== null) deliveredIds.push(r.id);
    }
    break;
  }
  return { text: parts.join('\n\n'), deliveredIds };
}

/**
 * Render entries + corrections into the sanitized delivery block. Invalid-id
 * entries still render (the agent may act on them) but carry no marker, so
 * they never join the delivered-id bookkeeping — the ledger cannot track
 * them, and delivering an untracked id would break exactly-once.
 */
export function renderBlock(
  match: WisdomMatchResult,
  max = MAX_BLOCK_CHARS,
): RenderedBlock {
  const rendered: RenderedEntry[] = [];
  for (const entry of match.entries ?? []) {
    if (entry === null || typeof entry !== 'object') continue;
    const r = renderEntry(entry);
    if (r !== null) rendered.push(r);
  }
  for (const correction of match.corrections ?? []) {
    if (correction === null || typeof correction !== 'object') continue;
    const r = renderCorrection(correction);
    if (r !== null) rendered.push(r);
  }
  if (rendered.length === 0) return { text: '', deliveredIds: [] };

  const whole = rendered.map((r) => r.body).join('\n\n');
  if (cpLen(whole) > max) return fitEntries(rendered, max);
  const deliveredIds: string[] = [];
  for (const r of rendered) {
    if (r.id !== null && whole.includes(marker(r.id))) deliveredIds.push(r.id);
  }
  return { text: whole, deliveredIds };
}

/** Ids a match result claims to carry (valid ids only, ordered, unique). */
export function expectedIds(match: WisdomMatchResult): string[] {
  const ids: string[] = [];
  const push = (id: unknown) => {
    if (validId(id) && !ids.includes(id)) ids.push(id);
  };
  for (const entry of match.entries ?? []) push(entry?.id);
  for (const correction of match.corrections ?? []) {
    push(correction?.id);
    for (const s of Array.isArray(correction?.supersedes)
      ? correction.supersedes
      : []) {
      push(s);
    }
  }
  return ids;
}
