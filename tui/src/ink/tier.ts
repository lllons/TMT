// Which layout the window's shape gets. Both axes count: a window can be wide
// and short (a split pane along the bottom), narrow and tall (a split pane at
// the side), or small both ways, and each is laid out for what it is rather
// than as a squeezed copy of the 80x24 one. Pure: the caller measures the
// window.
//
// What each tier draws is composeFrame's (src/ink/layout.ts); the header and
// the width the record is written at are the app's.

export const TIERS = ['micro', 'tall-narrow', 'short-wide', 'compact', 'standard', 'wide'] as const;
export type Tier = (typeof TIERS)[number];

/** Narrower than this is micro, or tall-narrow when tall enough. */
export const NARROW_COLUMNS = 60;
/** At least this many rows makes a narrow window tall-narrow. */
export const TALL_ROWS = 40;
/** Fewer rows than this is short-wide. */
export const SHORT_ROWS = 16;
/** At least this wide and `TALL_ROWS` tall is wide. */
export const WIDE_COLUMNS = 160;
/** At least this wide and `STANDARD_ROWS` tall is standard. */
export const STANDARD_COLUMNS = 100;
export const STANDARD_ROWS = 30;

/** The columns of the side column (its `╎` separator and the space after it included) in the tiers that have one. */
export const SIDE_COLUMNS: Readonly<Record<Tier, number>> = {
  micro: 0, 'tall-narrow': 0, 'short-wide': 0, compact: 0, standard: 30, wide: 34,
};

export function tierFor(columns: number, rows: number): Tier {
  if (columns < NARROW_COLUMNS) return rows >= TALL_ROWS ? 'tall-narrow' : 'micro';
  if (rows < SHORT_ROWS) return 'short-wide';
  if (columns >= WIDE_COLUMNS && rows >= TALL_ROWS) return 'wide';
  if (columns >= STANDARD_COLUMNS && rows >= STANDARD_ROWS) return 'standard';
  return 'compact';
}

/**
 * The columns the transcript has: the committed record and the live reply.
 * The whole window, less the side column where there is one; the record never
 * gets a side column of its own, it is only written at the width beside it.
 */
export function transcriptWidth(columns: number, rows: number): number {
  return Math.max(1, columns - SIDE_COLUMNS[tierFor(columns, rows)]);
}
