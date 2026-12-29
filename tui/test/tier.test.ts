// The layout tier a window's shape gets (src/ink/tier.ts), at the edges of
// each threshold and at the sizes the screen is tested at, and the width the
// transcript has in each.

import { describe, expect, it } from 'vitest';
import {
  NARROW_COLUMNS, SHORT_ROWS, SIDE_COLUMNS, STANDARD_COLUMNS, STANDARD_ROWS, TALL_ROWS, tierFor, TIERS, transcriptWidth, WIDE_COLUMNS,
} from '../src/ink/tier.js';

describe('tierFor', () => {
  it('has the thresholds the layout was designed for', () => {
    expect([NARROW_COLUMNS, TALL_ROWS, SHORT_ROWS, WIDE_COLUMNS, STANDARD_COLUMNS, STANDARD_ROWS]).toEqual([60, 40, 16, 160, 100, 30]);
    expect(TIERS).toEqual(['micro', 'tall-narrow', 'short-wide', 'compact', 'standard', 'wide']);
  });

  it.each([
    [59, 39, 'micro'], [59, 40, 'tall-narrow'], [60, 15, 'short-wide'], [60, 16, 'compact'],
    [99, 29, 'compact'], [100, 30, 'standard'], [100, 29, 'compact'], [99, 30, 'compact'],
    [159, 40, 'standard'], [160, 40, 'wide'], [160, 39, 'standard'],
    [40, 12, 'micro'], [80, 24, 'compact'], [120, 40, 'standard'], [300, 60, 'wide'], [50, 60, 'tall-narrow'], [200, 14, 'short-wide'],
    [200, 50, 'wide'], [1, 1, 'micro'], [500, 15, 'short-wide'], [59, 500, 'tall-narrow'],
  ] as const)('is %ix%i: %s', (columns, rows, tier) => {
    expect(tierFor(columns, rows)).toBe(tier);
  });

  it('tests narrow first: a window under 60 columns is never short-wide, however few rows it has', () => {
    expect(tierFor(59, 10)).toBe('micro');
    expect(tierFor(60, 10)).toBe('short-wide');
  });
});

describe('the transcript width', () => {
  it('is the whole window, less the side column in a standard or wide one', () => {
    expect(SIDE_COLUMNS).toEqual({ micro: 0, 'tall-narrow': 0, 'short-wide': 0, compact: 0, standard: 30, wide: 34 });
    expect(transcriptWidth(40, 12)).toBe(40);
    expect(transcriptWidth(80, 24)).toBe(80);
    expect(transcriptWidth(200, 14)).toBe(200);
    expect(transcriptWidth(50, 60)).toBe(50);
    expect(transcriptWidth(120, 40)).toBe(90);
    expect(transcriptWidth(300, 60)).toBe(266);
    expect(transcriptWidth(1, 1)).toBe(1);
  });
});
