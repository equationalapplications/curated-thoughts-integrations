/**
 * targets_fail.ts — the "flags failed" mark (spec 2026-12-04 D1; parity:
 * TARGETS_FAIL_TTL = 3600 s, spec 2026-12-01 D1). Pure clock arithmetic;
 * the adapters hold the state and read these helpers.
 */
import { TARGETS_FAIL_TTL_MS } from './constants.js';

export { TARGETS_FAIL_TTL_MS };

/**
 * A live mark means "send the positional form". It never claims that `ct`
 * lost the flags (spec 2026-12-04 D7). The `0 <=` lower bound is the
 * clock-skew guard, matching the Python read (ct_wisdom_cc.py:750-753).
 */
export function isMarkFresh(mark: number | null, now: number): boolean {
  return mark !== null && 0 <= now - mark && now - mark < TARGETS_FAIL_TTL_MS;
}

/** Expired: the TTL has passed, or the mark is future-dated (owner fold 1). */
export function markExpired(mark: number | null, now: number): boolean {
  return mark !== null && !isMarkFresh(mark, now);
}
