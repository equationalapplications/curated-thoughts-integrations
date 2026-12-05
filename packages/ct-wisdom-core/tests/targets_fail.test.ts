import { describe, expect, it } from 'vitest';
import { TARGETS_FAIL_TTL_MS, isMarkFresh, markExpired } from '../src/targets_fail.js';

describe('targets-fail mark clock arithmetic (spec 2026-12-04 D1)', () => {
  const t0 = 1_000_000;

  it('exposes the frozen TTL: one hour', () => {
    expect(TARGETS_FAIL_TTL_MS).toBe(3_600_000);
  });

  it('is fresh at zero age and just inside the TTL', () => {
    expect(isMarkFresh(t0, t0)).toBe(true);
    expect(isMarkFresh(t0, t0 + TARGETS_FAIL_TTL_MS - 1)).toBe(true);
  });

  it('is not fresh at the TTL or beyond', () => {
    expect(isMarkFresh(t0, t0 + TARGETS_FAIL_TTL_MS)).toBe(false);
    expect(isMarkFresh(t0, t0 + TARGETS_FAIL_TTL_MS + 60_000)).toBe(false);
  });

  it('rejects a negative age: a future-dated mark is never fresh (fold 1)', () => {
    expect(isMarkFresh(t0 + 5_000, t0)).toBe(false);
  });

  it('is expired at the TTL', () => {
    expect(markExpired(t0, t0 + TARGETS_FAIL_TTL_MS)).toBe(true);
    expect(markExpired(t0, t0 + TARGETS_FAIL_TTL_MS - 1)).toBe(false);
  });

  it('is expired when future-dated, so a wedged mark cannot survive (fold 1)', () => {
    expect(markExpired(t0 + 5_000, t0)).toBe(true);
  });

  it('a null mark is neither fresh nor expired', () => {
    expect(isMarkFresh(null, t0)).toBe(false);
    expect(markExpired(null, t0)).toBe(false);
  });
});
