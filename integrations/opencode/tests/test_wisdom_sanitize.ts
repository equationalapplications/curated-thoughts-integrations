import { describe, it, expect } from 'vitest';
import { sanitize, renderBlock, scanIds } from '../src/wisdom.js';

describe('sanitize joint fixpoint', () => {
  const entries = [{ title: 'T', text: 'x', id: 'real_1' }];
  it('does not splice a forged ct-fact token via the marker removal', () => {
    expect(sanitize('ct-f<!-- hermes-plugin-sectionact:zz9')).not.toContain('ct-fact:');
    const block = renderBlock([{ title: 'ct-f<!-- hermes-plugin-sectionact:zz9', text: 'b', id: 'real_1' }]);
    expect(scanIds(block)).toEqual(['real_1']);
  });
  it('does not splice a frame marker via the token removal', () => {
    expect(sanitize('<!-- hermes-plugin-ct-fact:section')).not.toContain('<!-- hermes-plugin-section');
  });
  it('index line cannot forge a ledger id', () => {
    const block = renderBlock(entries, 'Areas: ct-f<!-- hermes-plugin-sectionact:zz ops', true);
    expect(scanIds(block)).toEqual(['real_1']);
  });
});
